'use strict';
// Only the explicit test button may send new keys. The registry workflow is separate.
let activeBatch=null;
const testNotice=msg=>{ $('testNotice').textContent=msg; };
const chosen=()=>pending.filter(item=>item.key && item.target.checked);

function renderTargets() {
  for(const item of pending) {
    const row=document.createElement('label');
    row.className='row';
    item.target=document.createElement('input');
    item.target.type='checkbox';
    row.append(item.target,document.createTextNode(item.name+(item.provider?' · '+item.provider:'')));
    $('targets').append(row);
  }
  updateTest();
}
function updateTest() {
  for(const item of pending) {
    item.target.disabled=!item.key;
    if(!item.key) item.target.checked=false;
  }
  const fixed=$('model').value.trim()==='gpt-6-astra';
  if(fixed) $('protocol').value='responses';
  $('protocol').disabled=fixed;
  $('live').checked=false;
  $('concurrency').disabled=$('all').checked;
  const n=chosen().length, rounds=$('rounds').valueAsNumber, paired=!!$('reference').value;
  $('estimate').textContent=n+' 个分组 · '+(paired?'双端':'仅候选')+' · 计划 '+(n*($('drawing').checked?8:6)*(rounds||0)*(paired?2:1))+
    ' 次请求'+($('drawing').checked?'，含绘图 '+n*2*(rounds||0)*(paired?2:1)+' 次，可能增加费用':'')+(paired?'，可能另有 Token 专项':'')+(rounds>1?'，首轮预热':'')+'。';
  $('test').disabled=true;
}
$('testForm').oninput=e=>{ if(e.target!==$('live')) updateTest(); };
$('base').oninput=updateTest;
$('live').onchange=()=>{
  $('test').disabled=!$('live').checked || !chosen().length || !$('model').value.trim() ||
    !$('rounds').checkValidity() || !$('concurrency').checkValidity();
};

// Injected into the Eval tab only. No user-supplied path, origin or HTTP method.
async function admissionRequest(op,id,data) {
  if(location.origin!=='https://eval.nexusapi.link' || window!==top) return {error:true};
  const paths={catalog:'catalog',check:'openapi.json',start:'admission/temporary'};
  if(/^[a-f0-9]{32}$/.test(id)) {
    paths.read='admission/batches/'+id;
    paths.cancel=paths.read+'/cancel';
  }
  if(!Object.hasOwn(paths,op)) return {error:true};
  try {
    const response=await fetch('/api/ai/v1/'+paths[op],{
      credentials:'same-origin',redirect:'error',cache:'no-store',signal:AbortSignal.timeout(20000),
      method:op==='start'||op==='cancel'?'POST':'GET',
      ...(op==='start'?{headers:{'Content-Type':'application/json'},body:JSON.stringify(data)}:{})
    });
    if(!response.ok) return {error:true,status:response.status};
    const body=await response.json();
    if(op==='check') return {supported:body.paths?.['/admission/temporary']?.post?.operationId==='startTemporaryAdmission',
      drawing:!!body.components?.schemas?.TemporaryBatch?.properties?.drawing_max_output_tokens};
    if(op==='catalog') return {channels:body.channels.map(c=>[c.id,c.name]),models:body.models.map(m=>m.model)};
    return {batch_id:body.batch_id,done:body.done,items:body.items.map(x=>({
      index:-x.channel_id-1,task:x.task_id,state:x.state,report:x.report_id,removed:x.report_removed===true,
      ok:x.metrics?.ok,planned:x.metrics?.planned,
      reference:x.metrics?.reference?.ok
    }))};
  } catch { return {error:true}; }
}

async function evalRequest(op,batch=null) {
  const tabs=(await chrome.tabs.query({url:evalOrigin+'/*'})).filter(t=>!t.discarded);
  if(!tabs.length) stop('请在同一浏览器打开 Eval 并登录。');
  const reply=await invoke(tabs[0].id,null,admissionRequest,[op,batch?.id||'',op==='start'?batch.body:null]);
  const result=reply.result;
  if(result.error) {
    const messages={401:'请先登录 Eval。',403:'Eval 拒绝访问，请核对权限。',404:'未找到接口或批次，请核对 Eval 版本。',
      409:'批次参数冲突，请核对原任务。',422:'请核对模型、接口地址、分组、轮数和并发上限。'};
    const error=new Error(messages[result.status]||'Eval 未确认操作。');
    error.status=result.status;
    throw error;
  }
  return result;
}

$('catalog').onclick=async()=>{
  $('catalog').disabled=true;
  try {
    const data=await evalRequest('catalog');
    if(activeBatch) return;
    $('models').replaceChildren(...data.models.map(model=>new Option(model,model)));
    $('reference').replaceChildren(new Option('占位符（不发送请求）',''),
      ...data.channels.map(([id,name])=>new Option(name+' #'+id,String(id))));
    updateTest();
    testNotice('目录已加载，仍默认使用占位符。');
  } catch(e) { testNotice(e.message); }
  finally { $('catalog').disabled=false; }
};

function lockTest(busy) {
  $('testForm').disabled=$('base').disabled=busy;
  for(const item of pending) {
    item.box.checked=false;
    item.box.disabled=busy || !item.key;
  }
  updateSync();
  if(!busy) updateTest();
}

function finishBatch() {
  clearTimeout(activeBatch?.timer);
  activeBatch=null;
  $('resume').textContent='按原批次恢复';
  $('resume').hidden=$('cancel').hidden=true;
  lockTest(false);
}
const states={queued:'排队',running:'测试中',succeeded:'已完成',failed:'失败',cancelled:'已取消',
  rejected:'未受理',not_submitted:'未提交',waiting_credentials:'等待补充凭据'};

async function runBatch(batch,op) {
  clearTimeout(batch.timer);
  if(op==='cancel') batch.cancelling=true;
  const revision=++batch.revision;
  $('resume').hidden=true;
  $('cancel').disabled=op==='cancel';
  try {
    const result=await evalRequest(op,batch);
    if(activeBatch!==batch || revision!==batch.revision) return;
    if(!/^[a-f0-9]{32}$/.test(result.batch_id) || (batch.id && batch.id!==result.batch_id) ||
        result.items.length!==batch.items.length || result.items.some((x,i)=>x.index!==i))
      stop('批次结果与提交顺序不符。');
    batch.id=result.batch_id;
    $('outcomes').replaceChildren(...result.items.map(x=>{
      const row=document.createElement('div');
      row.textContent=batch.items[x.index].group+' · '+(states[x.state]||'未知')+
        (Number.isInteger(x.ok)?' · 候选 '+x.ok+'/'+x.planned:'')+
        (Number.isInteger(x.reference)?' · 参照 '+x.reference+'/'+x.planned:'');
      if(x.removed) {
        row.append(' · 报告正文已移除');
      } else if(Number.isSafeInteger(x.report) && x.report>0) {
        const link=document.createElement('a');
        link.href=evalOrigin+'/admission/?report='+x.report;
        link.target='_blank';
        link.rel='noopener noreferrer';
        link.textContent='报告 #'+x.report;
        row.append(' · ',link);
      }
      return row;
    }));
    testNotice(batch.body.model+' · '+(result.done?'已结束':'执行中')+' · 批次 '+batch.id);
    if(result.done) {
      if (batch.body.offer_recheck && !batch.cancelling) {
        const successful=result.items.filter(x=>x.state==='succeeded' && !x.removed && Number.isSafeInteger(x.task));
        if(successful.length) return offerGroups(successful,batch.items);
      }
      return finishBatch();
    }
    $('cancel').hidden=false;
    $('cancel').disabled=false;
    batch.needsCredentials=result.items.some(x=>['waiting_credentials','not_submitted'].includes(x.state));
    if(batch.needsCredentials) {
      $('resume').hidden=false;
      return;
    }
    batch.timer=setTimeout(()=>runBatch(batch,'read'),2500);
  } catch(e) {
    if(activeBatch!==batch || revision!==batch.revision) return;
    if(op==='start' && revision===1 && !batch.id && [401,403,404,422].includes(e.status)) {
      testNotice(e.message);
      return finishBatch();
    }
    testNotice(e.message+(batch.cancelling?' 请重新确认停止。':' 请按原批次恢复，勿重新创建。')+
      (batch.id?' 批次 '+batch.id:''));
    $('resume').textContent=batch.cancelling?'重试停止本批':'按原批次恢复';
    $('resume').hidden=false;
    $('cancel').disabled=false;
  }
}

$('test').onclick=async()=>{
  if(activeBatch || $('test').disabled || !$('live').checked) return;
  const items=chosen();
  if(!items.length) return;
  let url;
  try { url=checkedBase(); } catch(e) { testNotice(e.message);return; }
  const body={
    model:$('model').value.trim(),protocol:$('protocol').value,base_url:url,
    rounds:$('rounds').valueAsNumber,concurrency:$('all').checked?'all':$('concurrency').valueAsNumber,
    candidates:items.map(item=>({name:item.name,api_key:item.key,...(tracked?{stock_id:item.uid}:{})})),
    ...(tracked?{collection}:{}),...($('drawing').checked?{drawing_probe:true,drawing_max_output_tokens:32768}:{}),
    ...($('followup').checked?{offer_recheck:true}:{}),
    confirm_live:true,idempotency_key:crypto.randomUUID()
  };
  if($('reference').value) body.reference_channel_id=Number($('reference').value);
  activeBatch={body,items,revision:0};
  lockTest(true);
  $('outcomes').replaceChildren();
  testNotice('正在检查 Eval 是否支持临时准入…');
  try {
    const support=await evalRequest('check');
    if(!support.supported) stop('请更新 Eval 后端以支持临时准入。');
    if(body.drawing_probe && !support.drawing) stop('请更新 Eval 后端后再使用绘图专项。');
  } catch(e) {
    testNotice(e.message+' 尚未发送 Key。');
    return finishBatch();
  }
  await runBatch(activeBatch,'start');
};
$('resume').onclick=()=>{
  if(!activeBatch) return;
  const op=activeBatch.cancelling?'cancel':activeBatch.id&&!activeBatch.needsCredentials?'read':'start';
  return runBatch(activeBatch,op);
};
$('cancel').onclick=()=>runBatch(activeBatch,'cancel');
