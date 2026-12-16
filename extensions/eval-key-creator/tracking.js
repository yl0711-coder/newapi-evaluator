'use strict';
// All requests execute in an authenticated Eval document. The extension sends no key in these calls.
const collection=crypto.randomUUID().replaceAll('-','');
let tracked=false, decisions=[], deciding=false;

async function trackingRequest(op,id,data) {
  if(location.origin!=='https://eval.nexusapi.link' || window!==top) return {error:true};
  const paths={register:'ledger/groups'};
  if(/^[a-f0-9]{32}$/.test(id)) paths.backfill='ledger/groups/'+id+'/synced';
  if(Number.isSafeInteger(id) && id>0 && ['offer','decline','recheck'].includes(op)) paths[op]='admissions/'+id+'/'+op;
  if(!Object.hasOwn(paths,op)) return {error:true};
  try {
    const response=await fetch('/api/fullblood/'+paths[op],{
      method:op==='offer'?'GET':'POST',cache:'no-store',credentials:'same-origin',redirect:'error',
      headers:{'Content-Type':'application/json'},...(op==='offer'?{}:{body:JSON.stringify(data)}),
      signal:AbortSignal.timeout(15000)
    });
    if(!response.ok) return {error:true};
    const {registered,configured,channel_id,task_id,id:key,delivery,existing,fingerprint,needs_credentials,requests,max_requests,max_output_limit,trace_requests,drawing_max_output_tokens}=await response.json();
    return {registered,configured,channel_id,task_id,id:key,delivery,existing,fingerprint,needs_credentials,requests,max_requests,max_output_limit,trace_requests,drawing_max_output_tokens};
  } catch { return {error:true}; }
}
async function trackRequest(op,id='',body={}) {
  const tabs=await chrome.tabs.query({url:evalOrigin+'/*'});
  const tab=tabs.find(t=>!t.discarded);
  if(!tab) stop('请先打开 Eval 并登录。');
  const response=await invoke(tab.id,null,trackingRequest,[op,id,body]);
  if(response.result.error) stop('Eval 未确认，请核对台账和任务。');
  return response.result;
}
$('track').onchange=()=>{
  $('alias-label').hidden=!$('track').checked;
  $('agree').checked=false;
  update();
};
$('alias').oninput=()=>{ $('agree').checked=false; update(); };
function canRegister(selected) {
  const labels=[$('alias').value.trim(),...selected.flatMap(g=>[g.group,g.provider||''])];
  return selected.length<=100 && labels.every(value=>value.length<=80 &&
    /^[\p{L}\p{N}_ .()+·\-:/（）《》【】、，。＋—]*$/u.test(value) && !value.includes('://') &&
    !/^(?:sk-|bearer |token |cli_)|\bsk-[a-z0-9_-]{16,}|\bBearer\s+\S+|(?:api[_-]?key|access_token|password|authorization)\s*[:=]\s*\S+/i.test(value));
}
async function registerGroups() {
  $('tracking').hidden=false;
  $('retry-track').hidden=$('skip-track').hidden=true;
  const notice=$('tracking-notice');
  notice.textContent='正在登记全部新建分组，不发送密钥…';
  lockTest(true);
  try {
    const label=$('alias').value.trim();
    const groups=pending.map(item=>({uid:item.uid,group:item.group,multiplier:Number(item.ratio),provider:item.provider||''}));
    const fields=[origin,label,...groups.flatMap(g=>[g.group,g.provider])];
    if(pending.some(item=>item.key && fields.some(value=>value.includes(item.key))))
      stop('公开登记字段不能包含新建密钥。');
    const result=await trackRequest('register','',{origin,collection,label,confirm_register:true,groups});
    if(result.registered!==pending.length) stop('登记数量不一致。');
    tracked=true;
    notice.textContent='已登记 '+result.registered+' 个分组 · '+(result.configured?'进度将同步独立多维表':'飞书未配置，当前仅记录在 Eval');
    lockTest(false);
  } catch(e) {
    notice.textContent=e.message+' 可重试登记，不会再次创建 Key。';
    $('retry-track').hidden=$('skip-track').hidden=false;
  }
}
$('retry-track').onclick=registerGroups;
$('skip-track').onclick=()=>{
  $('retry-track').hidden=$('skip-track').hidden=true;
  $('tracking-notice').textContent='本次后续操作不关联台账。';
  lockTest(false);
};
async function backfill(item) {
  try {
    const result=await trackRequest('backfill',item.uid,{channel_id:item.channelId});
    if(result.channel_id!==item.channelId) throw new Error();
    item.linked=true;
    item.caption.textContent=item.name+' · 台账已回填渠道 #'+item.channelId;
  } catch {
    item.caption.textContent=item.name+' · 已新增 #'+item.channelId+'，台账回填未确认';
  }
  $('retry-link').hidden=!pending.some(item=>item.channelId && !item.linked);
}
$('retry-link').onclick=async()=>{
  $('retry-link').disabled=true;
  for(const item of pending) if(item.channelId && !item.linked) await backfill(item);
  $('retry-link').disabled=false;
};
function updateCost() {
  const selected=decisions.filter(d=>d.box.checked && !d.done && !d.box.disabled);
  const count=selected.length;
  const sum=field=>selected.reduce((n,d)=>n+d.offer[field],0);
  $('follow-count').textContent='选中 '+count+' 组，常规 '+sum('requests')+' 次请求，最多 '+
    sum('max_requests')+' 次、'+sum('max_output_limit')+' 个输出 Token。';
  $('follow-confirm').disabled=deciding || !count;
}
async function offerGroups(successful,items) {
  decisions=[];
  const dialog=$('follow-dialog'), list=$('follow-list');
  list.replaceChildren();
  $('follow-status').textContent='正在核对可复测的候选端…';
  $('follow-skip').disabled=true;
  $('follow-confirm').disabled=true;
  dialog.showModal();
  const offers=await Promise.all(successful.map(item=>trackRequest('offer',item.task).catch(()=>null)));
  for(const [index,item] of successful.entries()) {
    const offer=offers[index], label=document.createElement('label'), box=document.createElement('input');
    label.className='row';
    box.type='checkbox';
    const valid=offer && offer.task_id===item.task && !offer.needs_credentials && !offer.existing &&
      offer.drawing_max_output_tokens===32768 &&
      [offer.requests,offer.max_requests,offer.max_output_limit].every(n=>Number.isSafeInteger(n) && n>0);
    box.disabled=!valid;
    const msg=valid ? ({app:'飞书审核卡片',webhook:'飞书链接核验',none:'无飞书通知，仅在 Eval 查看'}[offer.delivery])
      : offer?.existing?'已预约 #'+offer.existing:'请在 Eval 核对或补充原 Key';
    const plan=valid ? (offer.trace_requests ? ' · 指纹＋两图' : ' · 指纹未收录，仅两图') : '';
    label.append(box,document.createTextNode(items[item.index].group+plan+' · '+msg));
    list.append(label);
    box.onchange=updateCost;
    decisions.push({offer,task:item.task,box,label,done:false});
  }
  $('follow-status').textContent='不勾选的分组不会复测。';
  $('follow-skip').disabled=false;
  updateCost();
}
async function resolveOffers(accept) {
  if(deciding || $('follow-skip').disabled) return;
  // Freeze the entire confirmation before the first asynchronous submission.
  const pendingChoices=decisions.filter(d=>!d.done);
  const approved=new Set(pendingChoices.filter(d=>accept && !d.box.disabled && d.box.checked));
  if(accept && !approved.size) return;
  deciding=true;
  $('follow-confirm').disabled=$('follow-skip').disabled=true;
  for(const choice of pendingChoices) choice.box.disabled=true;
  for(const choice of pendingChoices) {
    const {offer,task,label}=choice;
    if(approved.has(choice)) {
      try {
        const result=await trackRequest('recheck',task,{fingerprint:offer.fingerprint,confirm_live:true,
          drawing_max_output_tokens:offer.drawing_max_output_tokens,
          confirm_local:offer.delivery==='none'});
        if(result.task_id!==task || !Number.isSafeInteger(result.id)) throw new Error();
        const a=document.createElement('a');
        a.href=evalOrigin+'/fullblood/#recheck='+result.id; a.textContent='复测 #'+result.id;
        a.target='_blank'; a.rel='noopener noreferrer';
        $('outcomes').append(a,document.createTextNode(' '));
        label.append(document.createTextNode(' · 已预约'));
      } catch { continue; }
    } else {
      try { await trackRequest('decline',task); }
      catch { testNotice('未确认释放，服务端临时 Key 最多保留 30 分钟。'); }
    }
    choice.done=true;
  }
  deciding=false;
  $('follow-skip').disabled=false;
  const pendingRetry=pendingChoices.filter(d=>!d.done);
  if(pendingRetry.length) {
    for(const choice of pendingRetry) {
      choice.box.checked=approved.has(choice);
      choice.box.disabled=false;
    }
    $('follow-status').textContent='部分预约未确认。可按原任务重试，已预约的不会重复提交。';
    updateCost();
    return;
  }
  $('follow-dialog').close();
  decisions=[];
  finishBatch();
}
$('follow-dialog').oncancel=e=>{e.preventDefault();resolveOffers(false);};
$('follow-skip').onclick=()=>resolveOffers(false);
$('follow-confirm').onclick=()=>resolveOffers(true);
