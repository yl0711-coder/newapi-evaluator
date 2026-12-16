'use strict';
// Run the unpacked extension in a new browser profile. Replace only fixture origins
// and grant the two fixture tabs explicitly in lieu of a toolbar gesture.
const fs=require('node:fs'),path=require('node:path'),os=require('node:os'),assert=require('node:assert/strict');
const {chromium}=require(process.env.PLAYWRIGHT_MODULE||'playwright');
const root=path.resolve(__dirname,'..'), target=path.resolve(os.tmpdir());
assert(!target.startsWith(root+path.sep) && target!==root);
const temp=fs.mkdtempSync(path.join(target,'edge-create-')),ext=path.join(temp,'unpacked');
fs.cpSync(path.join(root,'extensions/eval-key-creator'),ext,{recursive:true});
for(const f of ['manifest.json','panel.html','panel.js','admission.js','tracking.js']){
  const file=path.join(ext,f);
  fs.writeFileSync(file,fs.readFileSync(file,'utf8').replaceAll('eval.nexusapi.link','eval.invalid'));
}
const manifest=JSON.parse(fs.readFileSync(path.join(ext,'manifest.json')));
assert.deepEqual(manifest.permissions,['activeTab','scripting']);
assert.deepEqual(manifest.host_permissions,['https://eval.invalid/*']);
manifest.host_permissions.push('https://new.invalid/*','https://sub.invalid/*');
fs.writeFileSync(path.join(ext,'manifest.json'),JSON.stringify(manifest));
const source=fs.readFileSync(path.join(root,'tests/fixtures/edge_key_site.js'),'utf8');
const writes=[],records=[],batches=[],tracking=[];
let supported=false, releaseChoice, holdChoice, firstAttempt=true;
const batchId='b'.repeat(32);
const batchResponse=state=>({batch_id:batchId,done:state!=='running',
  items:batches.at(-1).candidates.map((c,i)=>({channel_id:-(i+1),task_id:101+i,state,
    ...(state==='succeeded'?{report_id:42+i,metrics:{planned:6,ok:6}}:
        state==='cancelled'?{report_id:9+i,report_removed:true}:{})}))});
// Exercise the real normalization, encryption and public response with synthetic inputs.
function insert(data) {
  const script = `
import json,sys
from pathlib import Path
from shared.registry import Registry
r=Registry(Path(sys.argv[1]))
data=json.load(sys.stdin)
row=r.save(data)
assert r.get(row['id'],secret=True)['api_key']==data['api_key']
print(json.dumps(row))`;
  const result=require('node:child_process').spawnSync(process.env.PYTHON_EXECUTABLE||'python3',
    ['-B','-c',script,path.join(temp,'registry')],{cwd:root,input:JSON.stringify(data),encoding:'utf8'});
  assert.equal(result.status,0);
  const channel=JSON.parse(result.stdout);
  assert(!('api_key' in channel) && channel.has_key);
  return channel;
}
let phase='launch',mockRequests=0,broken=false,reads=0;
(async()=>{
  const browser=await chromium.launchPersistentContext(path.join(temp,'profile'),{
    channel:process.env.PLAYWRIGHT_CHANNEL||'chromium',headless:true,
    args:['--disable-extensions-except='+ext,'--load-extension='+ext,'--host-resolver-rules=MAP * ~NOTFOUND','--no-proxy-server']
  });
  try {
    const sw=browser.serviceWorkers()[0]||await browser.waitForEvent('serviceworker',{timeout:10000});
    const id=new URL(sw.url()).hostname;
    await browser.route('**/*',async route=>{
      const req=route.request(), url=new URL(req.url());
      if(url.protocol==='chrome-extension:')return route.continue();
      if(!['eval.invalid','new.invalid','sub.invalid'].includes(url.hostname))return route.abort();
      mockRequests++;
      if(url.hostname==='eval.invalid' && url.pathname.startsWith('/api/fullblood/')){
        const op=url.pathname.split('/').at(-1), body=req.method()==='POST'?req.postDataJSON():null;
        const task=Number(url.pathname.split('/').at(-2));
        tracking.push({op,body,task});
        if(op==='groups')return route.fulfill({json:{registered:body.groups.length,configured:true}});
        if(op==='offer')return route.fulfill({json:{task_id:task,delivery:'app',fingerprint:'f'.repeat(64),requests:5,max_requests:11,max_output_limit:83968,trace_requests:3,drawing_max_output_tokens:32768}});
        if(op==='recheck'){
          if(phase==='frozen-choice' && task===101 && firstAttempt){
            firstAttempt=false;
            await holdChoice;
            return route.fulfill({status:409,json:{}});
          }
          return route.fulfill({json:{task_id:task,id:task-84}});
        }
        if(op==='decline')return route.fulfill({json:{task_id:task}});
        if(op==='synced')return route.fulfill({json:{channel_id:body.channel_id}});
        return route.abort();
      }
      if(url.hostname==='eval.invalid' && url.pathname.startsWith('/api/ai/v1/')){
        const action=url.pathname.slice('/api/ai/v1/'.length);
        if(action==='openapi.json' && req.method()==='GET')return route.fulfill({json:{
          components:phase==='old-backend'?{}:{schemas:{TemporaryBatch:{properties:{drawing_max_output_tokens:{}}}}},
          paths:supported?
          {'/admission/temporary':{post:{operationId:'startTemporaryAdmission'}}}:{}}});
        if(action==='catalog' && req.method()==='GET')return route.fulfill({json:{
          channels:[{id:15,name:'Reference'}],models:[{model:'sample'}]}});
        if(action==='admission/temporary' && req.method()==='POST'){
          if(phase.endsWith('expired'))return route.fulfill({status:401,json:{}});
          batches.push(req.postDataJSON());
          if(phase.endsWith('timeout'))return route.abort();
          return route.fulfill({status:202,json:batchResponse('running')});
        }
        if(action==='admission/batches/'+batchId && req.method()==='GET' && phase.endsWith('-poll-failed'))
          return route.abort();
        if(action==='admission/batches/'+batchId && req.method()==='GET')
          return route.fulfill({json:batchResponse('succeeded')});
        if(action==='admission/batches/'+batchId+'/cancel' && phase.endsWith('cancel-timeout'))return route.abort();
        if(action==='admission/batches/'+batchId+'/cancel' && req.method()==='POST')
          return route.fulfill({json:batchResponse('cancelled')});
        writes.push('unexpected');return route.abort();
      }
      if(url.hostname==='eval.invalid' && url.pathname==='/api/registry/channels'){
        if(req.method()==='GET'){reads++;return route.fulfill({json:{channels:records.map(({api_key,...c})=>c)}});}
        writes.push(req.method());
        if(broken)return route.fulfill({status:409,json:{detail:'conflict'}});
        const data=req.postDataJSON();
        const channel=insert(data);
        records.push({...channel,api_key:data.api_key});
        return route.fulfill({json:channel});
      }
      if(req.method()!=='GET')writes.push('unexpected');
      return route.fulfill({contentType:'text/html; charset=utf-8',body:url.hostname==='eval.invalid'?'<title>Eval</title>':
        '<button id=open></button><table><tbody><tr id=old><td><span class=font-medium>Existing</span></td><td><button>edit</button></td></tr></tbody></table><script>'+source+'</script>'});
    });

    const site=await browser.newPage(), panel=await browser.newPage();
    panel.setDefaultTimeout(7500);
    async function open(system){
      await site.goto('https://'+system+'.invalid/keys?case='+encodeURIComponent(phase));
      const tab=await sw.evaluate(async host=>(await chrome.tabs.query({url:'https://'+host+'.invalid/*'}))[0].id,system);
      await panel.goto('chrome-extension://'+id+'/panel.html#'+tab);
      await panel.reload();
      await panel.locator('#scan').click();
    }
    async function start(count=1){
      for(let i=0;i<count;i++)await panel.locator('#groups input:enabled').nth(i).check();
      await panel.locator('#agree').check();
      await panel.locator('#create').click();
      await panel.waitForFunction(()=>/完成。|已停止。/.test(document.querySelector('#status').textContent));
    }
    async function sync(...indexes){
      for(const i of indexes)await panel.locator('#pending input').nth(i).check();
      await panel.locator('#sync').click();
      await panel.waitForFunction(()=>!document.querySelector('#base').disabled);
      assert.equal(await panel.locator('#pending input:checked').count(),0);
    }
    for(const system of ['new','sub']){
      const initialReads=reads,initialWrites=writes.length;
      phase=system+'-multi';await open(system);
      const n=system==='new'?2:3;
      await start(n);
      const state=await site.evaluate(()=>actions);
      assert.equal(state.oldTouched,0);assert.equal(state.created.length,n);
      assert.equal(state.revealed,n);
      assert.equal(state.custom,0);
      assert.equal(new Set(state.created.map(t=>t.key)).size,n);
      assert.equal(await panel.locator('#pending input').count(),n);
      assert.equal(await panel.locator('#pending input:checked').count(),0);
      assert(await panel.locator('#sync').isDisabled());
      for(const {name,key,selection} of state.created){
        assert.equal(name,'Eval-Test-'+selection+'-0.8x');
        assert(!(await panel.locator('body').textContent()).includes(key));
      }
      phase=system+'-no-eval';
      await sync(1);
      assert.equal(reads,initialReads);
      assert.equal(writes.length,initialWrites);
      const targetPage=await browser.newPage();await targetPage.goto('https://eval.invalid/');
      phase=system+'-unsupported';
      const previous=batches.length;
      supported=false;
      assert.equal(await panel.locator('#reference').inputValue(),'');
      await panel.locator('#targets input').nth(1).check();
      await panel.locator('#model').fill('sample');
      await panel.locator('#all').check();
      assert(await panel.locator('#test').isDisabled());
      await panel.locator('#live').check();
      await panel.locator('#test').click();
      await panel.getByText('尚未发送 Key。',{exact:false}).waitFor();
      assert.equal(batches.length,previous);
      supported=true;
      phase=system+'-timeout';
      await panel.locator('#live').check();
      await panel.locator('#test').click();
      await panel.locator('#resume').waitFor();
      const request=batches.at(-1);
      assert.equal(request.candidates.length,1);
      assert(request.candidates[0].api_key===state.created[1].key);
      assert(!('reference_channel_id' in request));
      assert(request.confirm_live && request.concurrency==='all' && request.rounds===2);
      assert.equal(request.base_url,'https://'+system+'.invalid');
      phase=system+'-expired';
      await panel.locator('#resume').click();
      await panel.getByText(/请先登录 Eval/).waitFor();
      assert(await panel.locator('#test').isDisabled());
      phase=system+'-poll-failed';
      await panel.locator('#resume').click();
      await panel.locator('#cancel').waitFor();
      await panel.locator('#resume').waitFor();
      const submitted=batches.length;
      phase=system+'-resume-read';
      await panel.locator('#resume').click();
      await panel.getByText(/报告 #42/).waitFor();
      assert.equal(batches.length,submitted,'known batch recovery must not resend keys on a read timeout');
      assert.equal(await panel.locator('#outcomes a').getAttribute('href'),'https://eval.invalid/admission/?report=42');
      assert(JSON.stringify(request)===JSON.stringify(batches.at(-1)));
      assert.equal(await panel.locator('#pending input:checked').count(),0);
      phase=system+'-paired';
      await panel.locator('#catalog').click();
      await panel.locator('#reference').selectOption('15');
      await panel.locator('#targets input').first().check();
      await panel.locator('#live').check();
      await panel.locator('#test').click();
      await panel.locator('#cancel').waitFor();
      phase=system+'-cancel-timeout';
      await panel.locator('#cancel').click();
      await panel.getByText('重试停止本批').waitFor();
      phase=system+'-cancel-retry';
      await panel.locator('#resume').click();
      await panel.getByText(/已取消/).first().waitFor();
      assert.equal(await panel.locator('#outcomes a').count(),0);
      assert.match(await panel.locator('#outcomes').innerText(),/报告正文已移除/);
      assert.equal(batches.at(-1).reference_channel_id,15);
      assert.equal(batches.at(-1).candidates.length,2);
      assert.equal(batches.length,previous+3);
      assert.equal(await panel.locator('#pending input:checked').count(),0);
      assert.equal(writes.length,initialWrites);
      assert.equal(reads,initialReads);
      assert.equal(records.length,0);
      for(const row of state.created)assert(!(await panel.locator('body').textContent()).includes(row.key));
      phase=system+'-subset';
      await sync(1);
      assert.equal(records.length,1);
      assert.equal(records[0].api_key===state.created[1].key,true);
      assert.equal(records[0].scope,state.created[1].selection.toLowerCase());
      assert(records[0].status==='online' && records[0].multiplier===.8);
      assert(await panel.locator('#pending input').nth(1).isDisabled());
      assert.equal(await site.evaluate(()=>actions.created.length),n);
      assert.equal(reads,initialReads+1);
      phase=system+'-duplicate';
      records.push({name:'other',base_url:'https://'+system+'.invalid',scope:'alpha'});
      await sync(0);
      assert.equal(writes.length,initialWrites+1);
      assert.match(await panel.locator('#pending').innerText(),/跳过/);
      records.pop();
      phase=system+'-remaining';
      await sync(...(n===3?[0,2]:[0]));
      assert.equal(records.length,n);
      for(const {key,selection} of state.created)
        assert(records.some(c=>c.api_key===key && c.scope===selection.toLowerCase()));
      assert.equal(await panel.locator('#pending input:enabled').count(),0);
      assert.equal(await site.evaluate(()=>actions.oldTouched),0);
      records.length=0;
      for(const scenario of ['wrong','changed','edit','lookalike','conflict','mismatch','narrow']){
        const before=writes.length, prior=reads;
        phase=system+'-'+scenario;await open(system);
        await panel.locator('#groups input').first().waitFor();
        await site.evaluate(prop=>{window[prop]=true},scenario);
        if(scenario==='narrow')await site.setViewportSize({width:540,height:720});
        await start(2);
        const metrics=await site.evaluate(()=>[actions.created.length,actions.oldTouched]);
        assert.equal(metrics[0],scenario==='conflict'?2:['wrong','mismatch'].includes(scenario)?1:0);
        assert.equal(metrics[1],0);
        assert.equal(writes.length,before);
        assert.equal(reads,prior);
        if(scenario==='conflict'){
          broken=true;
          await sync(0,1);
          assert.equal(writes.length,before+1);
          assert(await panel.locator('#pending input').first().isDisabled());
          assert(await panel.locator('#pending input').last().isEnabled());
          broken=false;
        }else assert.equal(await panel.locator('#pending input').count(),0);
        assert.equal(records.length,0);
        if(scenario==='narrow')await site.setViewportSize({width:1280,height:720});
      }
      for(const check of system==='sub'?['page','order','stale']:['page']){
        phase=system+'-'+check;
        await open(system);
        await panel.locator('#groups input').first().waitFor();
        await site.evaluate(test=>{
          if(test==='stale')window.stale=true;
          else if(test==='order')document.querySelector('th').ariaSort='ascending';
          else if(document.querySelector('nav'))document.querySelector('nav button').textContent='2';
          else history.replaceState(null,'','?page=2');
        },check);
        await start(1);
        const guard=await site.evaluate(()=>actions);
        assert.equal(guard.created.length,check==='stale'?1:0);
        assert.equal(guard.oldTouched+guard.revealed,0);
        assert.equal(await panel.locator('#pending input').count(),0);
      }
      if(system==='sub') for(const empty of [true,false]){
        phase=empty?'sub-empty':'sub-loading';
        await open(system);
        await panel.locator('#groups input').first().waitFor();
        await site.evaluate(empty=>{
          window.empty=empty;
          document.querySelector('nav').remove();
          document.querySelector('tbody').innerHTML=empty?
            '<tr><td colspan="3"><div class="empty-state"><button>创建密钥</button></div></td></tr>':
            '<tr><td><div class="animate-pulse"></div></td></tr>';
        },empty);
        await start(1);
        assert.equal(await site.evaluate(()=>actions.created.length),empty?1:0);
        assert.equal(await panel.locator('#pending input').count(),empty?1:0);
      }
      phase=system+'-existing-name';
      await open(system);
      await site.locator('#old .font-medium').evaluate(el=>{el.textContent='Eval-Test-Alpha-0.8x'});
      const before=writes.length, prior=reads;
      await start(2);
      const after=await site.evaluate(()=>actions);
      assert.equal(after.oldTouched,0);
      assert.deepEqual(after.created.map(c=>c.name),['Eval-Test-第二组-0.8x']);
      assert.match(await panel.locator('#results').innerText(),/同名密钥，已跳过/);
      assert.equal(await panel.locator('#pending input').count(),1);
      assert.equal(writes.length,before);
      assert.equal(reads,prior);
      await targetPage.close();
    }
    assert(writes.length===7 && writes.every(m=>m==='POST'));
    assert.equal(tracking.length,0);
    phase='new-tracked';records.length=0; supported=true;
    const evalPage=await browser.newPage(); await evalPage.goto('https://eval.invalid/');
    await open('new');
    await panel.locator('#track').check();
    await panel.locator('#alias').fill('https://fixture.invalid');
    await panel.locator('#groups input:enabled').first().check();
    await panel.locator('#agree').check();
    await panel.locator('#create').click();
    await panel.getByText(/尚未新建。请检查登记信息/).waitFor();
    assert.equal(await site.evaluate(()=>actions.created.length),0);
    assert.equal(tracking.length,0);
    assert(!await panel.locator('#agree').isChecked());
    await panel.locator('#alias').fill('示例渠道');
    await start(2);
    await panel.getByText(/已登记 2 个分组/).waitFor();
    const inventory=tracking[0].body;
    assert.equal(inventory.groups.length,2);
    assert.deepEqual(Object.keys(inventory.groups[0]).sort(),['group','multiplier','provider','uid']);
    assert.equal(inventory.label,'示例渠道');
    await panel.locator('#targets input').first().check();
    await panel.locator('#model').fill('sample');
    await panel.locator('#drawing').check();
    await panel.locator('#followup').check();
    assert.match(await panel.locator('#estimate').innerText(),/16 次请求，含绘图 4 次/);
    phase='old-backend';
    const beforeOld=batches.length;
    await panel.locator('#live').check(); await panel.locator('#test').click();
    await panel.getByText(/更新 Eval 后端后再使用绘图专项.*尚未发送 Key/).waitFor();
    assert.equal(batches.length,beforeOld);
    phase='new-tracked';
    await panel.locator('#live').check(); await panel.locator('#test').click();
    await panel.locator('#follow-list input:enabled').waitFor();
    assert.equal(batches.at(-1).candidates.length,1);
    assert.equal(batches.at(-1).collection,inventory.collection);
    assert.equal(batches.at(-1).candidates[0].stock_id,inventory.groups[0].uid);
    assert(batches.at(-1).drawing_probe && batches.at(-1).offer_recheck);
    assert.equal(batches.at(-1).drawing_max_output_tokens,32768);
    assert(await panel.locator('#follow-confirm').isDisabled());
    await panel.locator('#follow-list input').first().check();
    assert.match(await panel.locator('#follow-count').innerText(),/常规 5 次请求，最多 11 次、83968/);
    await panel.locator('#follow-confirm').click();
    await panel.getByText('复测 #17').waitFor();
    assert.equal(tracking.find(x=>x.op==='recheck').body.drawing_max_output_tokens,32768);
    phase='frozen-choice';
    holdChoice=new Promise(resolve=>{releaseChoice=resolve});
    for(const box of await panel.locator('#targets input').all())await box.check();
    await panel.locator('#live').check();
    await panel.locator('#test').click();
    const choices=panel.locator('#follow-list input');
    await panel.locator('#follow-list input:enabled').nth(1).waitFor();
    await choices.first().check();
    const submitting=evalPage.waitForRequest(r=>new URL(r.url()).pathname.endsWith('/101/recheck'),{timeout:6000});
    await panel.locator('#follow-confirm').click();
    await submitting;
    try{
      assert.equal(await panel.locator('#follow-list input:disabled').count(),2);
      assert(await panel.locator('#follow-skip').isDisabled());
      assert(await panel.locator('#follow-confirm').isDisabled());
      await choices.nth(1).evaluate(el=>{el.checked=true;el.dispatchEvent(new Event('change'))});
    }finally{releaseChoice()}
    await panel.getByText(/部分预约未确认/).waitFor();
    assert(await choices.first().isEnabled() && await choices.first().isChecked());
    assert(await choices.nth(1).isDisabled());
    assert.deepEqual(tracking.slice(-2).map(x=>[x.task,x.op]),[[101,'recheck'],[102,'decline']]);
    await panel.locator('#follow-confirm').click();
    await panel.locator('#follow-dialog').waitFor({state:'hidden'});
    assert.deepEqual(tracking.filter(x=>x.op==='recheck').map(x=>x.task),[101,101,101]);
    assert.equal(records.length,0);
    assert.equal(await panel.locator('#pending input:checked').count(),0);
    await sync(0);
    assert.equal(records.length,1);
    assert.deepEqual(tracking.map(x=>x.op),['groups','offer','recheck','offer','offer','recheck','decline','recheck','synced']);
    assert.equal(tracking.at(-1).body.channel_id,records[0].id);
    for(const secret of (await site.evaluate(()=>actions.created.map(t=>t.key))))assert(!JSON.stringify(tracking).includes(secret));
    assert.equal(writes.length,8);
    await evalPage.close();
    console.log(JSON.stringify({status:'passed',checks:78,mockRequests,real_upstream_tested:false}));
  }finally{await browser.close()}
})().catch(err=>{console.error(JSON.stringify({status:'failed',phase,error:err.name,line:err.stack?.match(/edge_key_ui.cjs:(\d+)/)?.[1]}));process.exitCode=1});
