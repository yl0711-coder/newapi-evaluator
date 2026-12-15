'use strict';
const $ = id => document.getElementById(id);
const tabId = Number(location.hash.slice(1));
let origin, kind, siteDocument, groups = [];
const show = message => { $('status').textContent=message; };
const stop = message => { throw new Error(message); };
const pending=[];
const evalOrigin='https://eval.nexusapi.link';
let evalTab, evalDocument, base;
// Run only in the authenticated Eval tab. No dynamic endpoint or update operation.
async function evalChannel(data) {
  if (location.origin!=='https://eval.nexusapi.link' || window!==top) return {error:true};
  try {
    const response=await fetch('/api/registry/channels',{
      method:data?'POST':'GET', credentials:'same-origin',cache:'no-store',redirect:'error',
      headers:{'Content-Type':'application/json'}, signal:AbortSignal.timeout(12000),
      ...(data?{body:JSON.stringify(data)}:{})
    });
    if(!response.ok) return {error:true};
    const body=await response.json();
    if(data) return Number.isSafeInteger(body.id) && body.name===data.name && body.base_url===data.base_url &&
      body.scope===data.scope && body.enabled && body.has_key && body.multiplier===data.multiplier && body.status==='online' ? {id:body.id} : {error:true};
    return {channels:body.channels.map(c=>({name:c.name,base:c.base_url,scope:c.scope}))};
  } catch { return {error:true}; }
}

async function invoke(id,documentId,func,args) {
  let payload;
  try {
    [payload]=await chrome.scripting.executeScript({
      target:documentId?{tabId:id,documentIds:[documentId]}:{tabId:id,frameIds:[0]},
      world:'ISOLATED',func,args
    });
  } catch { stop('页面已切换或权限失效。请核对上游与 Eval，勿盲目重复创建。'); }
  if(!payload?.result || !payload.documentId) stop('未收到页面确认，已停止。请检查两侧记录。');
  return payload;
}

function checkedBase() {
  let url;
  try { url=new URL($('base').value); } catch { stop('请填写有效的模型接口地址。'); }
  if(url.origin!==origin || url.username || url.password || url.search || url.hash)
    stop('接口地址必须与上游同源且不含凭据、查询参数或片段。');
  return url.href.replace(/\/+$/,'');
}

async function inventory() {
  if (!evalTab) {
    const tabs=(await chrome.tabs.query({url:evalOrigin+'/*'})).filter(t=>!t.discarded);
    if(!tabs.length) stop('请先打开下方 Eval 链接并登录，再手动同步。');
    evalTab=tabs[0].id;
  }
  const reply=await invoke(evalTab,evalDocument,evalChannel,[null]);
  if(!reply.result.channels) stop('未能读取 Eval，请检查登录状态。本次未提交渠道。');
  evalDocument=reply.documentId;
  return reply.result.channels;
}

async function visit(op,target={}) {
  const reply=await invoke(tabId,siteDocument,upstream,[op,origin,{...target,kind:kind||''}]);
  if(reply.result.error) {
    const prefix=reply.result.created?'上游已创建，未同步。':reply.result.submitted?'已提交，结果未确认。':'';
    stop(prefix+reply.result.error);
  }
  siteDocument=reply.documentId;
  return reply.result;
}

// Eval normalizes scopes with Python casefold. Keep the upstream spelling for selection.
const scopeOf = group => Array.from(group,c=>c.toUpperCase().toLowerCase()).join('');
function duplicates(channels,item) {
  return channels.some(c=>c.name===item.channel || (c.base===base && scopeOf(c.scope)===scopeOf(item.group)));
}
function update() {
  const count=groups.filter(g=>g.box.checked).length;
  $('agree').disabled=!count;
  $('count').textContent='已选 '+count+' 项';
  $('create').textContent=count?'在上游新建 '+count+' 个测试 Key':'在上游新建';
  $('create').disabled=!count || !$('agree').checked;
}
function render(entries) {
  $('groups').replaceChildren();
  groups=entries.map(item=>{
    const row=document.createElement('label');
    row.className='row';
    const box=document.createElement('input');
    box.type='checkbox';
    const name='Eval-Test-'+item.group+'-'+item.ratio+'x';
    const tooLong=kind==='New API' && new TextEncoder().encode(name).length>50;
    box.disabled=tooLong;
    const title=document.createElement('span');
    title.textContent=item.group+(item.provider?' · '+item.provider:'');
    const caption=document.createElement('small');
    const ambiguous=entries.some(other=>other!==item && scopeOf(other.group)===scopeOf(item.group));
    caption.textContent=name+(tooLong?' · 超出 New API 的 50 字节限制':ambiguous?' · 同名分组在同一接口地址只能同步一项':'');
    title.append(caption);
    box.onchange=()=>{ $('agree').checked=false; update(); };
    const rate=document.createElement('b');
    rate.textContent=item.ratio+'x';
    row.append(box,title,rate);
    $('groups').append(row);
    return {...item,box,name};
  });
  $('choices').hidden=false;
  update();
}
async function initialize() {
  $('scan').disabled=true;
  const tab=await chrome.tabs.get(tabId);
  origin=new URL(tab.url).origin;
  if(!origin.startsWith('https://') || origin===evalOrigin) stop('请在上游 HTTPS 密钥页点击扩展图标。');
  ({kind}=await visit('identify'));
  $('source').textContent=kind+' · '+origin;
  $('name').value=new URL(origin).hostname.slice(0,64);
  $('base').value=origin;
  $('scan').disabled=false;
}
$('scan').onclick=async()=>{
  $('scan').disabled=true;
  try {
    show('正在读取当前上游的可用分组…');
    const result=await visit('scan');
    render(result.groups);
    $('setup').hidden=true;
    show('每个勾选的分组将新建一把密钥。当前列表中已有同名密钥的分组将跳过。');
  } catch(e) { show(e.message); $('scan').disabled=false; }
};
$('agree').onchange=update;
$('create').onclick=async()=>{
  if($('create').disabled || !$('agree').checked) return;
  const selected=groups.filter(g=>g.box.checked && !g.box.disabled);
  if($('track').checked && !canRegister(selected)) {
    $('agree').checked=false;
    update();
    show('尚未新建。请检查登记信息，最多 100 组，仅限文字、数字与常用分隔符，不得含链接或凭据。');
    return;
  }
  for(const node of document.querySelectorAll('#choices input,#choices button')) node.disabled=true;
  $('choices').hidden=true;
  let completed=0, skipped=0;
  for(const {group,ratio,provider,name} of selected) {
    const line=document.createElement('li');
    $('results').append(line);
    show('请保持窗口开启，正在处理第 '+(completed+skipped+1)+' 项。');
    line.textContent=name+' · 正在新建';
    try {
      const result=await visit('create',{group,ratio,provider,name});
      if(result.duplicate) {
        line.textContent=name+' · 已有同名密钥，已跳过';
        skipped++;
        continue;
      }
      if(!result.key) stop('未确认新建结果，请检查上游列表。');
      pending.push({name,group,ratio,provider,key:result.key,uid:crypto.randomUUID().replaceAll('-','')});
      line.remove();
      completed++;
    } catch(e) {
      line.textContent=name+' · '+e.message;
      renderReview();
      show('已停止。其余分组未提交，不会自动重试或删除新 Key。');
      return;
    }
  }
  renderReview();
  show('完成。已在上游创建 '+completed+' 把测试密钥，跳过 '+skipped+' 项。');
};
initialize().catch(e=>show(e.message.startsWith('Cannot')?'请从上游密钥页重新打开扩展。':e.message));

// Secrets live only in this window. A fresh selection is required after testing.
function updateSync() {
  const count=pending.filter(item=>item.box.checked && !item.box.disabled).length;
  $('sync').disabled=!count || !!activeBatch;
  $('sync').textContent=count?'同步已通过的 '+count+' 个分组到 Eval':'同步到 Eval';
}
function renderReview() {
  if(!pending.length) return;
  for(const item of pending) {
    const row=document.createElement('label');
    row.className='row';
    const box=document.createElement('input');
    box.type='checkbox';
    box.onchange=updateSync;
    const label=document.createElement('span');
    label.textContent=item.group+' · '+item.ratio+'x'+(item.provider?' · '+item.provider:'');
    const caption=document.createElement('small');
    caption.textContent=item.name;
    label.append(caption);
    row.append(box,label);
    $('pending').append(row);
    Object.assign(item,{box,caption});
  }
  $('review').hidden=false;
  renderTargets();
  for(const id of ['name','base']) $(id).disabled=false;
  updateSync();
  if ($('track').checked) registerGroups();
}

$('sync').onclick=async()=>{
  if($('sync').disabled) return;
  const selected=pending.filter(item=>item.box.checked && !item.box.disabled && item.key);
  if(!selected.length) return;
  $('sync').disabled=true;
  $('testForm').disabled=true;
  $('name').disabled=$('base').disabled=true;
  for(const item of pending) item.box.disabled=true;
  evalTab=evalDocument=undefined;
  const notice=message=>{ $('notice').textContent=message; };
  try {
    const label=$('name').value.trim();
    if(!label) stop('请填写渠道名称前缀。');
    base=checkedBase();
    notice('正在核对 Eval 已有渠道…');
    for(const item of selected) {
      const {group,ratio}=item;
      const channel=label+' · '+group;
      if(scopeOf(group).length>80) stop('分组分类过长，请手动核对。');
      if(duplicates(await inventory(),{group,channel})) {
        item.caption.textContent=item.name+' · 已有同名渠道或分组，跳过';
        continue;
      }
      // Never repeat a POST whose outcome is unknown, even on a later click.
      const key=item.key;
      item.key='';
      item.caption.textContent=item.name+' · 请核对 Eval 是否已新增，勿重复提交';
      const reply=await invoke(evalTab,evalDocument,evalChannel,[{
        name:channel,base_url:base,api_key:key,scope:scopeOf(group),multiplier:ratio,
        status:'online',enabled:true
      }]);
      if(!reply.result.id) stop('Eval 未确认新增，请核对记录。其余分组未提交。');
      item.caption.textContent=item.name+' · 已新增渠道 #'+reply.result.id;
      if (tracked) {
        item.channelId=reply.result.id;
        await backfill(item);
      }
    }
    notice('本次同步结束，请查看各分组结果。');
  } catch(e) { notice(e.message); }
  finally {
    for(const item of pending) {
      item.box.checked=false;
      item.box.disabled=!item.key;
    }
    $('name').disabled=$('base').disabled=false;
    $('testForm').disabled=false;
    updateTest();
    updateSync();
  }
};
