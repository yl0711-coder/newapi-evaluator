const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const http = require('node:http');
const net = require('node:net');
const {spawn,execFileSync} = require('node:child_process');
const {chromium} = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const root = path.resolve(__dirname, '..');
const evidenceRoot = fs.realpathSync(process.env.UI_EVIDENCE_ROOT || os.tmpdir());
assert.ok(evidenceRoot !== root && !evidenceRoot.startsWith(root + path.sep),'Browser evidence belongs outside source');
const data = fs.mkdtempSync(path.join(evidenceRoot, 'workbench-ui-'));
const python = process.env.PYTHON_EXECUTABLE || path.join(root,'.venv','bin','python');
const requests = [];
const heldImageResponses = new Set();
let openEndedImages = 0;
let app, appExit, appError, browser, logs = '', phase = 'startup';
const startupFailure = () => Object.assign(new Error('owned_ui_server_start_failed'),{code:'OWNED_UI_START_FAILED'});
let rejectFixture;
const fixtureFailure = new Promise((resolve,reject)=>{rejectFixture=reject;});
let finishFirstChannel, concurrentJpeg, concurrentPng;
let firstChannelArrived;
const firstChannelReady = new Promise(resolve=>{firstChannelArrived=resolve;});
async function serveFixture(req, res) {
  try {
  const parts = []; for await (const chunk of req) parts.push(chunk);
  const body = JSON.parse(Buffer.concat(parts)); requests.push({key:req.headers.authorization, body, path:req.url});
  if (body.prompt === 'Synthetic concurrent comparison.') {
    assert.equal(req.socket.localPort,upstream.address().port);
    assert.equal(req.url,'/v1/images/generations');
    assert.equal(req.headers.authorization,'Bearer synthetic-image-first');
    assert.equal(body.model,'gpt-image-2');
    assert.ok(!('decode_limits' in body));
    // This channel cannot finish until the second channel is already displayed.
    finishFirstChannel = () => {
      res.writeHead(200,{'Content-Type':'application/json'});
      res.end(JSON.stringify({data:[{b64_json:concurrentPng}]}));
    };
    firstChannelArrived();
    return;
  }
  if (req.socket.localPort === secondUpstream.address().port) {
    assert.equal(req.url,'/v1beta/models/gemini-3.1-flash-image:generateContent');
    assert.equal(req.headers['x-goog-api-key'],'synthetic-image-second');
    assert.equal(req.headers.authorization,undefined);
    assert.equal(body.contents[0].parts[0].text,'Synthetic concurrent comparison.');
    assert.deepEqual(Object.keys(body).sort(),['contents','generationConfig']);
    res.writeHead(200,{'Content-Type':'application/json'});
    res.end(JSON.stringify({candidates:[{finishReason:'STOP',content:{parts:[
      {inlineData:{mimeType:'image/jpeg',data:concurrentJpeg}}
    ]}}],modelVersion:'gemini-3.1-flash-image'}));
    return;
  }
  if (req.url === '/relay/render') {
    assert.equal(req.method,'POST');
    assert.equal(req.headers.authorization,'Bearer synthetic-image-key');
    assert.equal(req.headers['x-goog-api-key'],undefined);
    assert.equal(body.model,'relay/image-next:1');
    assert.equal(body.size,'3840x2160');
    assert.ok(!('generationConfig' in body));
    res.writeHead(200,{'Content-Type':'application/json'});
    res.end(JSON.stringify({data:[{url:'https://127.0.0.1/synthetic-signed-image',revised_prompt:'private-rewrite'}]}));
    return;
  }
  if (req.url.endsWith(':generateContent')) {
    assert.equal(req.method,'POST');
    assert.equal(req.headers.authorization,undefined);
    assert.equal(req.headers['x-goog-api-key'],'synthetic-image-google');
    assert.deepEqual(Object.keys(body).sort(),['contents','generationConfig']);
    assert.deepEqual(body.generationConfig,{responseModalities:['TEXT','IMAGE'],imageConfig:{aspectRatio:'16:9',imageSize:'4K'}});
    assert.equal(body.contents[0].parts[0].text,'Synthetic image fixture with geometric shapes.');
    const image = JSON.parse(fs.readFileSync(path.join(root,'tests/fixtures/image_quality/response.json')));
    res.writeHead(200,{'Content-Type':'application/json'});
    res.end(JSON.stringify({candidates:[{finishReason:'STOP',content:{parts:[
      {text:'synthetic-private-caption'}, {inlineData:{mimeType:'image/png',data:image.data[0].b64_json}}
    ]}}],modelVersion:'synthetic-gemini-returned',usageMetadata:{promptTokenCount:0,totalTokenCount:12}}));
    return;
  }
  if (req.url.endsWith('/responses')) {
    assert.equal(body.model,'gpt-6-astra'); assert.equal(body.max_output_tokens,4096);
    assert.equal(body.reasoning.effort,'low'); assert.equal(body.store,false);
    assert.ok(!('max_tokens' in body) && !('max_completion_tokens' in body) && !('messages' in body));
    if (!body.stream) {
      res.writeHead(200,{'Content-Type':'application/json'});
      res.end(JSON.stringify({status:'completed',model:body.model,output:[{type:'message',content:[{type:'output_text',text:'Synthetic Astra answer'}]}],
        usage:{input_tokens:12,output_tokens:42,output_tokens_details:{reasoning_tokens:40}}})); return;
    }
    res.writeHead(200,{'Content-Type':'text/event-stream'});
    const values=[{type:'response.created',response:{model:body.model,status:'in_progress'}},
      {type:'response.output_text.delta',delta:'Synthetic Astra '},{type:'response.output_text.delta',delta:'answer'},
      {type:'response.completed',response:{status:'completed',model:body.model,
        usage:{input_tokens:12,output_tokens:42,output_tokens_details:{reasoning_tokens:40}}}}];
    res.end(values.map(value=>'data: '+JSON.stringify(value)+'\n\n').join('')); return;
  }
  if (req.url.endsWith('/images/generations')) {
    if (req.headers.authorization === 'Bearer synthetic-image-rejected') {
      res.writeHead(401, {'Content-Type':'application/json'});
      res.end(JSON.stringify({error:{message:'synthetic rejected credential'}})); return;
    }
    const image = fs.readFileSync(path.join(root,'tests/fixtures/image_quality/response.json'));
    if (body.prompt === 'Synthetic image fixture with geometric shapes.') {
      res.writeHead(200, {'Content-Type':'application/json','x-request-id':'synthetic-image-request'});
      res.write(image);
      openEndedImages++;
      heldImageResponses.add(res);
      res.on('close',()=>heldImageResponses.delete(res));
      return;
    }
    const finish = () => {res.writeHead(200, {'Content-Type':'application/json','x-request-id':'synthetic-image-request'}); res.end(image);};
    if (body.prompt === 'Synthetic delayed image fixture.') {
      const timer = setTimeout(finish, 5000); res.on('close',()=>clearTimeout(timer));
    } else finish();
    return;
  }
  if (body.stream) {
    res.writeHead(200, {'Content-Type':'text/event-stream'});
    res.write('data: ' + JSON.stringify({model:body.model,choices:[{delta:{content:'Test answer '},finish_reason:null}]}) + '\n\n');
    res.end('data: ' + JSON.stringify({model:body.model,choices:[{delta:{content:'391'},finish_reason:'stop'}],usage:{prompt_tokens:10,prompt_tokens_details:{cached_tokens:4},completion_tokens:6}}) + '\n\ndata: [DONE]\n\n');
  } else {
    res.writeHead(200, {'Content-Type':'application/json'});
    res.end(JSON.stringify({choices:[{message:{content:'391',reasoning_content:'Visible reasoning for this fixture.'},finish_reason:'stop'}],usage:{prompt_tokens:10,completion_tokens:8}}));
  }
  } catch(error) {res.destroy();rejectFixture(error);}
}
const upstream = http.createServer(serveFixture);
const secondUpstream = http.createServer(serveFixture);

Promise.race([fixtureFailure,(async () => {
  await new Promise(resolve => upstream.listen(0,'127.0.0.1',resolve));
  await new Promise(resolve => secondUpstream.listen(0,'127.0.0.1',resolve));
  const upstreamUrl = `http://127.0.0.1:${upstream.address().port}/v1`;
  // Avoid colliding with an existing local Eval instance. Keep explicit port
  // overrides strict so that a busy port still fails before any client request.
  const requestedPort = Number(process.env.UI_TEST_PORT || 0);
  const portCheck = net.createServer();
  await new Promise((resolve,reject)=>{portCheck.once('error',reject);portCheck.listen(requestedPort,'127.0.0.1',resolve);});
  const appPort = portCheck.address().port, base = `http://127.0.0.1:${appPort}`;
  await new Promise(resolve=>portCheck.close(resolve));
  const appEnv = Object.fromEntries(['PATH','HOME','LANG','LC_ALL','SYSTEMROOT'].filter(name=>process.env[name]).map(name=>[name,process.env[name]]));
  Object.assign(appEnv,{TMPDIR:data,PYTHONDONTWRITEBYTECODE:'1',PLATFORM_DATA_DIR:data,RELAY_LAB_DATA_DIR:path.join(data,'relay-lab'),
    PLATFORM_EGRESS_ALLOWLIST:'127.0.0.1',PLATFORM_USERNAME:'',PLATFORM_PASSWORD:''});
  app = spawn(python,['-B','run.py','--port',String(appPort)],{cwd:root,env:appEnv,stdio:['ignore','pipe','pipe']});
  app.stdout.resume();
  appExit = new Promise(resolve=>{app.once('exit',resolve);app.once('error',error=>{appError=error;resolve();});});
  app.stderr.on('data',chunk=>logs+=chunk.toString());
  let ready = false;
  for (let i=0; i<100; i++) {
    if(appError || app.exitCode!==null || app.signalCode!==null) throw startupFailure();
    try { const r = await fetch(base+'/api/health'); if(r.ok) {ready=true;break;} } catch {}
    await new Promise(resolve=>setTimeout(resolve,100));
  }
  if(!ready || appError || app.exitCode!==null || app.signalCode!==null) throw startupFailure();
  browser = await chromium.launch({headless:true, ...(process.env.PLAYWRIGHT_CHANNEL ? {channel:process.env.PLAYWRIGHT_CHANNEL} : {})});
  const page = await browser.newPage({viewport:{width:1440,height:1000}});
  const errors = []; page.on('pageerror',e=>errors.push(e.message));
  await page.goto(base+'/');
  await page.locator('#features a').nth(11).waitFor();
  assert.deepEqual(await page.locator('#features a').evaluateAll(cards=>cards.map(card=>card.getAttribute('href'))),
    ['/admission/protocol/','/admission/','/stability/','/reasoning/','/capacity/','/diagnosis/','/image-quality/','/volcengine-admission/','/fullblood/','/integrity/','/daily-checks/','/channel-monitor/','/token-usage/']);
  await page.locator('#features a[href="/admission/protocol/"]').click();
  await page.getByText('先获取或输入模型，再预览并开始检测。',{exact:true}).waitFor();
  assert.equal(await page.locator('.platform-nav a[aria-current="page"]').textContent(),'模型与协议检测');
  await page.locator('.platform-nav').getByRole('link',{name:'模型测试工作台',exact:true}).click();
  await page.locator('#features a[href="/diagnosis/"]').click();
  await page.getByText('准备就绪。',{exact:false}).waitFor();
  await page.goto(base+'/');
  await page.locator('#features a[href="/image-quality/"]').click();
  await page.locator('#prompt').waitFor();
  await page.goto(base+'/');
  await page.locator('#features a[href="/volcengine-admission/"]').click();
  await page.waitForFunction(()=>document.querySelectorAll('.model-card').length===11);
  assert.equal(await page.locator('.platform-nav a[aria-current="page"]').textContent(),'火山新 Key 验收');
  await page.goto(base+'/');
  await page.locator('#features a[href="/channel-monitor/"]').click();
  await page.locator('#instance-form').waitFor();
  assert.equal(await page.locator('.platform-nav a[aria-current="page"]').textContent(),'渠道自动启停');
  assert.equal((await (await fetch(base+'/api/channel-monitor/meta')).json()).executor.plan.enabled,false);
  assert.equal(requests.length,0,'Opening channel monitoring never sends model requests');
  await page.goto(base+'/');
  await page.locator('#features a').nth(11).waitFor();
  await page.screenshot({path:path.join(data,'workbench-home-desktop.png'),fullPage:true});
  await page.setViewportSize({width:390,height:844});
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth+2),false);
  await page.screenshot({path:path.join(data,'workbench-home-mobile.png'),fullPage:true});
  await page.setViewportSize({width:1440,height:1000});
  await page.goto(base+'/channels/'); await page.locator('#add').click();
  await page.locator('#url').fill(upstreamUrl); await page.locator('#name').fill('UI reference');
  await page.locator('#key').fill('ui-saved-reference-key'); await page.locator('#multiplier').fill('0.7');
  await page.locator('#state').selectOption('online');
  await page.locator('#save').click(); await page.locator('#editor').waitFor({state:'hidden'});
  await page.getByRole('button',{name:'编辑',exact:true}).click(); assert.equal(await page.locator('#key').inputValue(),'');
  await page.locator('#note').fill('Edited from browser'); await page.locator('#save').click(); await page.locator('#editor').waitFor({state:'hidden'});
  const channels = await (await fetch(base+'/api/registry/channels')).json(); assert.equal(channels.channels.length,1); assert.equal(channels.channels[0].status,'online');
  assert.ok(!JSON.stringify(channels).includes('ui-saved-reference-key'));
  const channelId = channels.channels[0].id;
  const catalog = await fetch(base+'/api/model-coverage/models',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({model:'demo-model',label:'Synthetic demo model',family:'synthetic',protocol:'openai'})});
  assert.ok(catalog.ok,'Synthetic model is registered for trusted Token comparisons');
  for (const [model,protocol] of [['demo-model','openai'],['gpt-6-astra','responses']]) {
    const binding = await fetch(base+'/api/token-usage/bindings',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({model,protocol,reference_channel_id:channelId,confirm_trusted:true})});
    assert.ok(binding.ok,'Token reference trust is configured explicitly');
  }
  assert.equal(requests.length,0,'Catalog and trusted binding configuration never sends tests');
  async function submitAdmission() {
    const accepted = page.waitForResponse(response=>new URL(response.url()).pathname==='/admission/api/jobs' && response.request().method()==='POST');
    await page.locator('#start').click();
    const response=await accepted; assert.equal(response.status(),202);
    const created=await response.json(); assert.ok(Number.isInteger(created.id)); return created.id;
  }
  phase = 'admission';
  await page.goto(base+'/admission/'); await page.locator('#candidate-import').fill(JSON.stringify({base_url:upstreamUrl,api_key:'ui-ephemeral-candidate-key'}));
  await page.locator('#extract').click(); await page.waitForFunction(()=>document.querySelector('#candidate-import').value==='');
  await page.locator('#candidate-model').fill('demo-model'); await page.locator('#reference-model').fill('demo-model');
  await page.locator('#reference-id').selectOption(String(channelId));
  const admissionJob = await submitAdmission();
  await page.waitForFunction(id=>{const text=document.querySelector('#run-status').textContent;return text.includes(`任务 #${id} ·`) && text.includes('已完成');},admissionJob,{timeout:40000});
  assert.equal(await page.locator('#summary-cards .summary-card').count(),9);
  assert.ok((await page.locator('#summary-cards .summary-card').filter({hasText:'缓存命中率'}).textContent()).includes('候选 40.0% · 参照 40.0%'));
  const cacheSummary = await page.locator('#summary-cards .summary-card').filter({hasText:'缓存命中率'}).textContent();
  assert.ok(cacheSummary.includes('请求复用：候选 100.0% · 参照 100.0%'));
  assert.ok(cacheSummary.includes('计入/观测：候选 6/6 · 参照 6/6'));
  assert.ok(cacheSummary.includes('写入占比：候选 未提供 · 参照 未提供'));
  assert.equal(await page.locator('#pair-summary tr').count(),6);
  assert.equal(await page.locator('#results .evidence-card').count(),12);
  assert.ok(!(await page.locator('#headline').textContent()).includes('测试进行中'));
  const historyPanel = page.locator('#report-history-panel'), historySummary = historyPanel.locator('summary');
  assert.equal(await historyPanel.getAttribute('open'),null); await historySummary.click();
  await page.locator('#report-history article').waitFor({state:'visible'});
  await historySummary.click(); await page.locator('#report-history article').waitFor({state:'hidden'});
  const tokenRequest = item => (typeof item.body.input === 'string' ? item.body.input : item.body.messages?.at(-1)?.content || '').startsWith('Read the synthetic inventory below. Reply only OK.\nrecord-0000:');
  assert.equal(requests.length,26); assert.equal(requests.filter(x=>x.key==='Bearer ui-ephemeral-candidate-key').length,13);
  assert.equal(requests.filter(x=>x.key==='Bearer ui-saved-reference-key').length,13);
  assert.equal(requests.filter(tokenRequest).length,2,'Token专项发送一次双端题对');
  assert.equal(requests.filter(item=>!tokenRequest(item)).length,24,'默认六题两轮双端仍发送24次');
  assert.equal((await (await fetch(base+'/api/registry/channels')).json()).channels.length,1);
  const admissionReports = await (await fetch(base+'/admission/api/reports')).json(); assert.equal(admissionReports.reports.length,1);
  assert.ok(!JSON.stringify(admissionReports).includes('ui-ephemeral-candidate-key')); assert.ok(!JSON.stringify(admissionReports).includes('ui-saved-reference-key'));
  const downloadPromise = page.waitForEvent('download'); await page.locator('#export-json').click();
  const download = await downloadPromise; const report = fs.readFileSync(await download.path(),'utf8');
  assert.ok(!report.includes('ui-ephemeral-candidate-key')); assert.ok(!report.includes('ui-saved-reference-key'));
  assert.ok(report.includes('cache_hit_rate')); assert.ok(report.includes('0.4'));
  const ordinaryPromise = page.waitForEvent('download'); await page.locator('#export-html').click();
  const ordinaryDownload = await ordinaryPromise; const ordinary = fs.readFileSync(await ordinaryDownload.path(),'utf8');
  assert.ok(!ordinary.includes('Test answer 391')); assert.ok(!ordinary.includes(upstreamUrl));
  assert.ok(ordinary.includes('缓存命中率')); assert.ok(ordinary.includes('候选 40.0% · 参照 40.0%'));
  assert.ok(ordinary.includes('请求复用：候选 100.0% · 参照 100.0%'));
  assert.ok(ordinary.includes('计入/观测：候选 6/6 · 参照 6/6'));
  assert.ok(ordinary.includes('写入占比：候选 未提供 · 参照 未提供'));
  await page.screenshot({path:path.join(data,'admission-desktop.png'),fullPage:true});
  await page.goto(base+'/reasoning/'); await page.locator('#channel_id').selectOption(String(channelId)); await page.locator('#model').fill('demo-model');
  await page.locator('#start_btn').click(); await page.locator('#results').waitFor({state:'visible'}); assert.equal(requests.length,31);
  assert.equal(await page.locator('#details .result-card').count(),5);
  await page.screenshot({path:path.join(data,'reasoning-desktop.png'),fullPage:true});
  await page.goto(base+'/stability/'); await page.locator('[data-view="channels"]').click(); await page.locator('#new-channel').click();
  await page.locator('#channel-name').fill('UI scheduled target'); await page.locator('#channel-registry').selectOption(String(channelId)); await page.locator('#channel-model').fill('demo-model');
  await page.locator('#channel-form button[type="submit"]').click(); await page.locator('#channel-dialog').waitFor({state:'hidden'});
  assert.equal((await (await fetch(base+'/stability/api/channels')).json()).channels.length,1);
  assert.equal((await (await fetch(base+'/stability/api/schedules')).json()).schedules.length,0); assert.equal(requests.length,31);
  await page.screenshot({path:path.join(data,'stability-desktop.png'),fullPage:true});
  phase = 'admission_astra';
  await page.goto(base+'/admission/');
  await page.locator('#preset option[value="gpt-6-astra"]').waitFor({state:'attached'});
  await page.locator('#preset').selectOption('gpt-6-astra');
  for (const side of ['candidate','reference']) {
    assert.equal(await page.locator(`#${side}-protocol`).inputValue(),'responses');
    assert.equal(await page.locator(`#${side}-protocol`).isDisabled(),true);
  }
  await page.locator('#candidate-model').fill('demo-model');
  assert.equal(await page.locator('#candidate-protocol').isEnabled(),true);
  await page.locator('#candidate-model').fill('gpt-6-astra');
  assert.equal(await page.locator('#candidate-protocol').isDisabled(),true);
  await page.locator('#candidate-url').fill(upstreamUrl+'/responses');
  await page.locator('#candidate-name').fill('UI Astra candidate');
  await page.locator('#candidate-key').fill('ui-ephemeral-astra-key');
  await page.locator('#reference-id').selectOption(String(channelId));
  await page.locator('#rounds').selectOption('1');
  const astraJob = await submitAdmission();
  await page.waitForFunction(id=>{
    const text=document.querySelector('#run-status').textContent;
    return document.querySelector('#stop').dataset.jobId===String(id) && text.includes(`任务 #${id} ·`) && text.includes('已完成');
  },astraJob,{timeout:30000});
  const astraTask=await (await fetch(base+`/admission/api/jobs/${astraJob}`)).json();
  assert.equal(astraTask.status,'succeeded');
  assert.ok((await page.locator('#run-status').textContent()).includes(astraTask.candidate.name));
  assert.ok((await page.locator('#run-status').textContent()).includes(astraTask.reference.name));
  const astraCalls=requests.filter(item=>item.body.model==='gpt-6-astra');
  assert.equal(astraCalls.length,14); assert.ok(astraCalls.every(item=>item.path==='/v1/responses'));
  assert.equal(astraCalls.filter(tokenRequest).length,2,'Astra adds two specialized Token requests');
  assert.equal(astraCalls.filter(item=>!tokenRequest(item)).length,12,'Astra retains twelve six-question requests');
  assert.ok(JSON.stringify(astraCalls.filter(tokenRequest)[0].body)===JSON.stringify(astraCalls.filter(tokenRequest)[1].body),
    'Token comparison uses identical input, model, protocol and generation settings');
  assert.equal(await page.locator('#pair-summary tr').count(),6);
  const astraJsonEvent=page.waitForEvent('download'); await page.locator('#export-json').click();
  const astraJson=JSON.parse(fs.readFileSync(await (await astraJsonEvent).path(),'utf8'));
  assert.equal(astraJson.candidate.protocol,'responses'); assert.equal(astraJson.reference.protocol,'responses');
  assert.ok(astraJson.measurements.every(item=>item.ok && item.reasoning_tokens===40 && item.max_output_tokens===4096 && !item.speed_data_valid));
  assert.ok(!JSON.stringify(astraJson).includes('ui-ephemeral-astra-key'));
  assert.equal(astraJson.token_usage.conclusion,'normal');
  assert.equal(astraJson.token_usage.requests_sent,2);
  const astraHtmlEvent=page.waitForEvent('download'); await page.locator('#export-technical-html').click();
  const astraHtml=fs.readFileSync(await (await astraHtmlEvent).path(),'utf8');
  assert.ok(astraHtml.includes('推理 Token') && astraHtml.includes('4096') && astraHtml.includes('Synthetic Astra answer'));
  assert.ok(astraHtml.includes('实际输出 Token：42') && astraHtml.includes('最大输出 Token（含推理）：4096'));
  const astraOrdinaryEvent=page.waitForEvent('download'); await page.locator('#export-html').click();
  const astraOrdinary=fs.readFileSync(await (await astraOrdinaryEvent).path(),'utf8');
  assert.ok(!astraOrdinary.includes('Synthetic Astra answer'));
  await page.setViewportSize({width:390,height:844});
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth+2),false);
  await page.screenshot({path:path.join(data,'admission-astra-mobile.png'),fullPage:true});
  await page.setViewportSize({width:1440,height:1000});
  await page.screenshot({path:path.join(data,'admission-astra-desktop.png'),fullPage:true});
  phase = 'admission_cancel';
  await page.locator('#candidate-key').fill('ui-ephemeral-astra-key');
  const cancelJob = await submitAdmission();
  await page.waitForFunction(id=>document.querySelector('#run-status').textContent.includes(`任务 #${id} · `),cancelJob);
  await page.locator('#stop').waitFor({state:'visible'}); await page.locator('#stop').click();
  await page.waitForFunction(id=>{const text=document.querySelector('#run-status').textContent;return text.includes(`任务 #${id} ·`) && text.includes('已停止');},cancelJob);
  assert.equal(await page.locator('#candidate-protocol').isDisabled(),true);
  phase = 'capacity_and_image';
  await page.goto(base+'/capacity/'); await page.locator('.platform-nav').waitFor();
  assert.equal(await page.locator('.platform-nav a[aria-current="page"]').textContent(),'\u4e2d\u8f6c\u7ad9\u6781\u9650\u6d4b\u8bd5');
  await page.locator('#preset').selectOption('quick'); await page.locator('#preset').dispatchEvent('change');
  await page.locator('#test-form button[type="submit"]').click();
  await page.waitForFunction(()=>document.querySelector('#result-status').textContent==='\u5df2\u5b8c\u6210',{},{timeout:40000});
  assert.equal(await page.locator('#downloads').getAttribute('hidden'),null);
  assert.ok(await page.locator('#history .history-card').count()>=1);
  await page.screenshot({path:path.join(data,'capacity-desktop.png'),fullPage:true});
  await page.goto(base+'/image-quality/'); await page.locator('.platform-nav').waitFor();
  phase = 'image_default';
  await page.waitForFunction(()=>document.querySelector('#model-preset').options.length>1);
  assert.equal(await page.locator('#model-preset').inputValue(),'gpt-image-2');
  assert.equal(await page.locator('#gemini-options').isVisible(),false);
  assert.equal(await page.locator('#fetch-image-url').isChecked(),false);
  await page.locator('#base-url').fill(upstreamUrl);
  await page.locator('#api-key').fill('synthetic-image-key');
  await page.locator('#prompt').fill('Synthetic image fixture with geometric shapes.');
  const imageCallsBefore = requests.length;
  await page.locator('#generate').click();
  assert.equal(requests.length,imageCallsBefore);
  await page.locator('#confirm-live').check(); await page.locator('#generate').click();
  await page.waitForFunction(()=>document.querySelectorAll('.sample-card').length===1);
  await page.locator('.sample-image').evaluate(img=>img.decode());
  assert.equal(await page.locator('.sample-image').evaluate(img=>img.naturalWidth),64);
  assert.equal(openEndedImages,1);
  await page.getByText('服务端总耗时', {exact:true}).waitFor();
  assert.equal(await page.locator('#api-key').inputValue(),'');
  assert.equal(await page.locator('#confirm-live').isChecked(),false);
  assert.equal(requests.at(-1).body.model,'gpt-image-2');
  assert.equal(requests.at(-1).body.n,1);
  await page.getByLabel('样本 1 构图').selectOption('4');
  const imageReportPromise = page.waitForEvent('download');
  await page.getByRole('button',{name:'导出指标',exact:true}).click();
  const imageReport = JSON.parse(fs.readFileSync(await (await imageReportPromise).path(),'utf8'));
  assert.equal(imageReport.scores.composition,4);
  assert.equal(imageReport.image_source,'b64_json');
  assert.equal('b64_json' in imageReport.image,false);
  for (const forbidden of ['synthetic-image-key','Synthetic image fixture',upstreamUrl,'"b64_json":','iVBORw0KGgo']) {
    assert.ok(!JSON.stringify(imageReport).includes(forbidden));
  }
  const imageDownloadPromise = page.waitForEvent('download');
  await page.getByRole('link',{name:'下载 PNG',exact:true}).click();
  const imageBytes = fs.readFileSync(await (await imageDownloadPromise).path());
  assert.equal(imageBytes.subarray(0,8).toString('hex'),'89504e470d0a1a0a');
  await page.locator('#api-key').fill('synthetic-image-rejected');
  await page.locator('#confirm-live').check(); await page.locator('#generate').click();
  await page.waitForFunction(()=>document.querySelectorAll('.sample-card').length===2);
  assert.match(await page.locator('.sample-card').last().textContent(),/接口拒绝鉴权/);
  phase = 'image_custom_gpt';
  const localOrigin = new URL(upstreamUrl).origin;
  const sendImage = async (count, key, fetchLink=false) => {
    await page.locator('#api-key').fill(key);
    if (fetchLink) await page.locator('#fetch-image-url').check();
    await page.locator('#confirm-live').check();
    await page.locator('#generate').click();
    await page.waitForFunction(n=>document.querySelectorAll('.sample-card').length===n,count);
    assert.equal(await page.locator('#api-key').inputValue(),'');
    assert.equal(await page.locator('#fetch-image-url').isChecked(),false);
    assert.equal(await page.locator('#confirm-live').isChecked(),false);
  };
  await page.locator('#model-preset').selectOption('gpt-image-2.5-sunburst');
  await page.locator('#model-mode').click();
  await page.locator('#model').fill('relay/image-next:1');
  await page.locator('#size').selectOption('3840x2160');
  await page.locator('#base-url').fill(localOrigin+'/relay/render');
  await page.locator('#exact-url').check();
  await sendImage(3,'synthetic-image-key');
  assert.equal(requests.at(-1).path,'/relay/render');
  assert.match(await page.locator('.sample-card').last().textContent(),/只返回图片链接/);
  assert.doesNotMatch(await page.locator('.sample-card').last().textContent(),/synthetic-signed-image|private-rewrite/);
  phase = 'image_gemini';
  await page.locator('#api-key').fill('synthetic-image-key');
  await page.locator('#fetch-image-url').check();
  await page.locator('#confirm-live').check();
  await page.locator('input[name=protocol][value=gemini]').check();
  for (const id of ['#base-url','#api-key']) assert.equal(await page.locator(id).inputValue(),'');
  for (const id of ['#exact-url','#confirm-live','#fetch-image-url']) assert.equal(await page.locator(id).isChecked(),false);
  assert.equal(await page.locator('#gpt-options').isVisible(),false);
  assert.equal(await page.locator('#gemini-options').isVisible(),true);
  await page.locator('#official-url').click();
  assert.equal(await page.locator('#base-url').inputValue(),'https://generativelanguage.googleapis.com/v1beta');
  await page.locator('#base-url').fill(localOrigin);
  await page.locator('#model-preset').selectOption('gemini-3-pro-image');
  await page.locator('#aspect-ratio').selectOption('16:9');
  await page.locator('#image-size').selectOption('4K');
  assert.equal(requests.length,imageCallsBefore+3);
  await sendImage(4,'synthetic-image-google',true);
  assert.equal(requests.at(-1).path,'/v1beta/models/gemini-3-pro-image:generateContent');
  const lastImage = page.locator('.sample-card').last();
  await lastImage.locator('img').evaluate(img=>img.decode());
  assert.match(await lastImage.textContent(),/synthetic-gemini-returned/);
  assert.match(await lastImage.textContent(),/inlineData/);
  assert.doesNotMatch(await lastImage.textContent(),/synthetic-private-caption|synthetic-image-google|Synthetic image fixture/);
  phase = 'image_gemini_template';
  await page.locator('#confirm-live').check();
  await page.locator('#model-mode').click();
  assert.equal(await page.locator('#confirm-live').isChecked(),false);
  await page.locator('#model').fill('models/new-image-v9');
  await page.locator('#exact-url').check();
  await page.locator('#base-url').fill(localOrigin+'/custom/{model}:generateContent');
  await sendImage(5,'synthetic-image-google');
  assert.equal(requests.at(-1).path,'/custom/new-image-v9:generateContent');
  assert.equal(requests.length,imageCallsBefore+5);
  assert.match(await lastImage.textContent(),/new-image-v9/);
  const masked = [page.locator('#base-url'),page.locator('#prompt'),page.locator('#api-key')];
  const captureImages = async (width,name) => {
    // Capture one full-height viewport. Some Chromium builds repeat the first
    // screen when a masked fullPage screenshot is tiled after a resize.
    await page.setViewportSize({width,height:1000});
    await page.evaluate(()=>document.fonts.ready);
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth+2),false);
    const height = await page.evaluate(()=>document.documentElement.scrollHeight);
    await page.setViewportSize({width,height});
    await page.evaluate(()=>window.scrollTo(0,0));
    assert.ok(await lastImage.evaluate(card=>card.getBoundingClientRect().bottom<=innerHeight+1));
    await page.screenshot({path:path.join(data,name),mask:masked,maskColor:'#dae4df',animations:'disabled'});
    await page.setViewportSize({width,height:1000});
  };
  for (const width of [390,900,1440]) {
    await captureImages(width,'image-quality-gemini-'+width+'.png');
  }
  phase = 'image_cancel';
  await page.locator('input[name=protocol][value=openai-images]').check();
  assert.equal(await page.locator('#model').inputValue(),'relay/image-next:1');
  assert.equal(await page.locator('#base-url').inputValue(),localOrigin+'/relay/render');
  assert.equal(await page.locator('#exact-url').isChecked(),true);
  await page.locator('#model-mode').click();
  assert.equal(await page.locator('#model-preset').inputValue(),'gpt-image-2.5-sunburst');
  await page.locator('#exact-url').uncheck();
  await page.locator('#base-url').fill(upstreamUrl);
  await page.locator('#api-key').fill('synthetic-image-key');
  await page.locator('#prompt').fill('Synthetic delayed image fixture.');
  await page.locator('#confirm-live').check(); await page.locator('#generate').click();
  await page.locator('#cancel').click();
  await page.waitForFunction(()=>document.querySelector('#form-error').textContent.includes('停止本地等待'));
  assert.equal(await page.locator('#generate').isEnabled(),true);
  await captureImages(1440,'image-quality-errors.png');
  await page.locator('#clear').click(); assert.equal(await page.locator('.sample-card').count(),0);
  await page.reload(); assert.equal(await page.locator('#api-key').inputValue(),'');
  phase = 'image_parallel_channels';
  // Synthetic same-scene controls. Pillow enlarges only the first, using two
  // separate passes so neither the worker nor its math creates its own oracle.
  [concurrentPng,concurrentJpeg] = JSON.parse(execFileSync(python,['-B','-c',`
import base64, io, json
import numpy as np
from PIL import Image
def scene(w,h):
    y,x = np.ogrid[:h,:w]
    x,y = x/w,y/h
    sky = np.zeros((h,w,3)) + [215,141,100] + (1-y[...,None])*[30,76,67]
    sky[((x-.67)*w/h)**2 + (y-.38)**2 < .17**2] = [255,241,188]
    for i,c in enumerate(([166,100,75],[101,94,73],[36,88,82],[18,54,55])):
        ridge = .52+i*.115 + .09*np.sin(6*x+i*2) + .038*np.cos(18*x+i) + .007*np.cos(91*x-i)
        sky[y>ridge] = c
    grain = np.random.default_rng(17).normal(0,5,(h,w,1))
    return Image.fromarray(np.clip(sky+grain,0,255).astype('uint8'))
def encode(im,fmt):
    out = io.BytesIO()
    im.save(out,format=fmt)
    return base64.b64encode(out.getvalue()).decode()
first = scene(418,235).resize((418,540),Image.Resampling.BICUBIC).resize((960,540),Image.Resampling.BICUBIC)
print(json.dumps([encode(first,"PNG"),encode(scene(961,541),"JPEG")]))
`],{timeout:10000,maxBuffer:2*1024*1024}));
  const secondOrigin = 'http://127.0.0.1:'+secondUpstream.address().port;
  const firstPanel = page.locator('.composer[data-channel="1"]');
  const secondPanel = page.locator('.composer[data-channel="2"]');
  const dualStart = requests.length;
  await page.locator('#base-url').fill(upstreamUrl);
  await page.locator('#prompt').fill('Synthetic concurrent comparison.');
  await page.locator('#api-key').fill('synthetic-image-first');
  await page.locator('#decode-settings summary').click();
  assert.equal(await page.locator('#max-edge').inputValue(),'12288');
  await page.locator('#max-edge').fill('14000');
  await page.locator('#max-megapixels').fill('32');
  await page.locator('#max-image-mib').fill('110');
  await page.locator('#decode-settings summary').click();
  await page.locator('#confirm-live').check();
  await page.locator('#add-channel').click();
  assert.equal(await secondPanel.locator('textarea').inputValue(),'Synthetic concurrent comparison.');
  assert.equal(await page.locator('#channel-2-max-edge').inputValue(),'14000');
  assert.equal(await page.locator('#channel-2-confirm-live').isChecked(),false);
  assert.equal(await page.locator('#channel-2-api-key').inputValue(),'');
  assert.equal(await page.locator('#channel-2-base-url').inputValue(),'');
  await secondPanel.locator('input[value=gemini]').check();
  assert.equal(await firstPanel.locator('input[value=openai-images]').isChecked(),true);
  await page.locator('#channel-2-base-url').fill(secondOrigin);
  await page.locator('#channel-2-api-key').fill('synthetic-image-second');
  await page.locator('#generate-all').click();
  assert.equal(requests.length,dualStart);
  assert.equal(await page.locator('#confirm-live').isChecked(),true);
  await secondPanel.locator('textarea').fill('Synthetic changed comparison.');
  assert.equal(await firstPanel.locator('textarea').inputValue(),'Synthetic changed comparison.');
  assert.equal(await page.locator('#confirm-live').isChecked(),false);
  await firstPanel.locator('textarea').fill('Synthetic concurrent comparison.');
  await page.locator('#confirm-live').check();
  await page.locator('#channel-2-confirm-live').check();
  await page.locator('#generate-all').click();
  await page.locator('.sample-card[data-source-channel="2"] img').waitFor({timeout:10000});
  await Promise.race([firstChannelReady, new Promise((_,reject)=>setTimeout(()=>reject(new Error('first_channel_missing')),5000).unref())]);
  assert.equal(await page.locator('#samples > .pending-sample:first-child').count(),1);
  assert.equal(requests.length,dualStart+2);
  assert.equal(await page.locator('#generate-all').isDisabled(),true);
  assert.equal(await page.locator('#clear').isDisabled(),true);
  for (const panel of [firstPanel,secondPanel]) {
    assert.equal(await panel.locator('input[type=password]').inputValue(),'');
    assert.equal(await panel.locator('input[type=checkbox]:checked').count(),0);
  }
  finishFirstChannel();
  await page.locator('.sample-card[data-source-channel="1"] img').waitFor();
  await page.locator('.sample-image').evaluateAll(imgs=>Promise.all(imgs.map(img=>img.decode())));
  assert.deepEqual(await page.locator('#samples .sample-card').evaluateAll(cards=>cards.map(c=>c.dataset.sourceChannel)),['1','2']);
  assert.deepEqual(await page.locator('.sample-image').evaluateAll(imgs=>imgs.map(img=>img.naturalWidth)),[960,961]);
  await page.locator('[data-source-channel="1"] .resampling[data-state="matched"]').waitFor({timeout:20000});
  await page.locator('[data-source-channel="2"] .resampling[data-state="inconclusive"]').waitFor({timeout:20000});
  assert.equal(requests.length,dualStart+2);
  const dualReport = JSON.parse(await page.locator('.sample-card pre').first().textContent());
  const check = dualReport.resampling, fit = check.rows[check.candidate];
  assert.equal(check.method,'bicubic-grid-v1');
  assert.deepEqual([check.peaks.x.grid,check.peaks.y.grid,fit.width,fit.height],[418,235,418,235]);
  assert.ok(fit.exact_channels_pct > 97 && fit.exact_pixels_pct > 92);
  assert.ok(fit.within_one_pct > 99.9 && fit.mae < .04 && check.gap_pp > 5);
  assert.ok(check.rows.some(r=>r.kernel==='linear' && r.width===418 && r.height===235));
  assert.ok(check.rows.some(r=>r.width===418 && r.height===234));
  assert.ok(check.rows.some(r=>r.width===419 && r.height===235));
  assert.equal(JSON.parse(await page.locator('.sample-card pre').last().textContent()).resampling.reason,'lossy');
  const checkDetails = page.locator('.resampling details').first();
  await checkDetails.locator('summary').click();
  assert.equal(await checkDetails.locator('tbody tr').count(),check.rows.length);
  await page.setViewportSize({width:390,height:900});
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
  await checkDetails.locator('summary').click();
  const metricDownload = page.waitForEvent('download');
  await page.locator('.sample-card').first().getByRole('button',{name:'导出指标'}).click();
  const exported = fs.readFileSync(await (await metricDownload).path(),'utf8');
  assert.deepEqual(JSON.parse(exported).resampling,check);
  assert.doesNotMatch(exported,/synthetic-image-first|Synthetic concurrent|iVBORw0KGgo|127\.0\.0\.1/);
  assert.deepEqual(dualReport.settings.decode_limits,{max_edge:14000,max_megapixels:32,max_image_mib:110});
  assert.equal(dualReport.channel_number,1);
  assert.equal(await page.locator('.sample-card.failed').count(),0);
  masked.splice(0,masked.length,page.locator('.composer input[type=url],.composer textarea,.composer input[type=password]'));
  await captureImages(1440,'image-quality-desktop.png');
  await captureImages(900,'image-quality-pair-900.png');
  await captureImages(390,'image-quality-pair-390.png');
  await page.locator('#compare').click();
  for (const width of [390,900,1440]) {
    await page.setViewportSize({width,height:1000});
    assert.equal(await page.locator('.composer').first().isVisible(),false);
    const boxes = await page.locator('.sample-image').evaluateAll(imgs=>imgs.map(img=>img.getBoundingClientRect().toJSON()));
    assert.ok(Math.abs(boxes[0].top-boxes[1].top)<=2 && boxes[0].right<=boxes[1].left && boxes[1].right<=width);
    assert.ok(Math.abs(boxes[0].height-boxes[1].height)<2 && boxes[0].height<boxes[0].width*.6);
    assert.equal(await page.locator('.resampling-heading:visible').count(),2);
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
    await page.locator('.comparison').screenshot({path:path.join(data,'image-quality-comparison-'+width+'.png')});
  }
  await page.locator('#compare').click();
  await page.locator('#sync-prompt').uncheck();
  await firstPanel.locator('textarea').fill('Synthetic delayed image fixture.');
  assert.equal(await secondPanel.locator('textarea').inputValue(),'Synthetic concurrent comparison.');
  await page.locator('#api-key').fill('synthetic-image-key');
  await page.locator('#channel-2-api-key').fill('synthetic-image-second');
  await page.locator('#confirm-live').check();
  await page.locator('#channel-2-confirm-live').check();
  await page.locator('#generate-all').click();
  await page.locator('.sample-card[data-source-channel="2"]').nth(1).waitFor();
  await page.locator('#cancel').click();
  await page.waitForFunction(()=>document.querySelector('#form-error').textContent.includes('停止本地等待'));
  assert.equal(await page.locator('.sample-image').count(),3);
  assert.equal(await page.locator('.pending-sample').count(),0);
  await secondPanel.locator('.remove-channel').click();
  assert.equal(await page.locator('.composer').count(),1);
  assert.equal(await page.locator('.sample-image').count(),3);
  await page.locator('#clear').click();
  assert.equal(await page.locator('.resampling').count(),0);
  phase = 'image_local_analysis';
  const beforeAnalysis = requests.length;
  const local = await page.evaluate(async () => {
    const canvas = document.createElement('canvas');
    canvas.width = canvas.height = 96;
    const png = () => new Promise(resolve=>canvas.toBlob(resolve));
    const transparent = await png(), ctx = canvas.getContext('2d');
    ctx.fillStyle = '#808080'; ctx.fillRect(0,0,96,96);
    const flat = await png();
    canvas.width = 31;
    const tiny = await png();
    function enqueue(file) {
      const metadata = {image:{upstream_mime_type:'image/png'}};
      const box = ImageResampling.enqueue(file,metadata,document.createElement('pre'));
      return {metadata,box};
    }
    const running = enqueue(flat), queued = enqueue(flat);
    const wasQueued = queued.metadata.resampling.status === 'queued';
    queued.box.querySelector('button').click();
    running.box.querySelector('button').click();
    const discarded = enqueue(flat);
    ImageResampling.clear();
    const checks = [flat,transparent,tiny,new Blob(['invalid'])].map(enqueue);
    for (let i=0; i<200 && checks.some(c=>!c.metadata.resampling.reason); i++) {
      await new Promise(resolve=>setTimeout(resolve,25));
    }
    return {wasQueued,late:!!discarded.metadata.resampling.reason,
      reasons:[running,queued,...checks].map(c=>c.metadata.resampling.reason)};
  });
  assert.deepEqual(local,{wasQueued:true,late:false,
    reasons:['cancelled','cancelled','weak_peaks','transparent','too_small','worker_error']});
  assert.equal(requests.length,beforeAnalysis);
  for (let i=0;i<5;i++) await page.locator('#add-channel').click();
  assert.equal(await page.locator('#add-channel').isDisabled(),true);
  assert.equal(await page.locator('.composer').count(),6);
  assert.equal(await page.evaluate(()=>new Set([...document.querySelectorAll('[id]')].map(el=>el.id)).size===document.querySelectorAll('[id]').length),true);
  phase = 'shared_theme_responsive';
  for (const width of [390,900,1440,1920]) {
    let theme;
    for (const url of ['/','/channels/','/admission/protocol/','/admission/','/reasoning/','/stability/','/capacity/','/diagnosis/','/image-quality/','/volcengine-admission/','/fullblood/','/daily-checks/','/channel-monitor/','/token-usage/']) {
      phase = `shared_theme_responsive:${url}:${width}`;
      await page.setViewportSize({width,height:1000}); await page.goto(base+url); await page.locator('.platform-nav').waitFor();
      const appearance = await page.evaluate(() => {
        const body=getComputedStyle(document.body), heading=getComputedStyle(document.querySelector('h1'));
        return {font:body.fontFamily,background:body.backgroundColor,ink:body.color,
          headingFont:heading.fontFamily,headingSize:heading.fontSize};
      });
      if (!theme) theme=appearance;
      assert.deepEqual(appearance,theme,`Shared page theme: ${url} at ${width}px`);
      const overflow = await page.evaluate(()=>({overflow:document.documentElement.scrollWidth>window.innerWidth+2,width:document.documentElement.scrollWidth,
        elements:[...document.querySelectorAll('*')].filter(element=>element.getBoundingClientRect().right>window.innerWidth+2).sort((a,b)=>b.getBoundingClientRect().right-a.getBoundingClientRect().right).slice(0,12).map(element=>`${element.tagName.toLowerCase()}${element.id?'#'+element.id:''}${element.className&&typeof element.className==='string'?'.'+element.className.trim().replace(/\s+/g,'.'):''}:${Math.round(element.getBoundingClientRect().right)}`)}));
      await page.screenshot({path:path.join(data,(url.replaceAll('/','')||'home')+`-${width}.png`),fullPage:true,animations:'disabled'});
      assert.equal(overflow.overflow,false,`Mobile overflow: ${url} (${overflow.width}px; ${overflow.elements.join(', ')})`);
    }
  }
  await page.setViewportSize({width:390,height:844});
  await page.goto(base+'/stability/');
  await page.locator('[data-view="schedules"]').click(); await page.locator('#new-schedule').click();
  await page.locator('#schedule-dialog').waitFor({state:'visible'});
  assert.equal(await page.locator('#schedule-dialog').evaluate(el=>el.scrollWidth>el.clientWidth+2),false,'Schedule form fits mobile dialog');
  await page.locator('[data-close="schedule-dialog"]').last().click();
  await page.goto(base+'/capacity/');
  await page.waitForFunction(()=>document.querySelector('#connection').textContent.includes('已连接'));
  for (const width of [390,800,900]) {
    await page.setViewportSize({width,height:1000});
    for (const mode of ['faders','mixed_burst']) {
      await page.locator('#load-mode').selectOption(mode);
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth+2),false,`Capacity ${mode} at ${width}px`);
      if(mode==='faders') {
        for(const profile of ['short','medium','long']) {
          const range=page.locator(`#fader-${profile}`);
          await range.focus(); await page.keyboard.press('ArrowRight');
          assert.equal(await range.inputValue(),'1');
          assert.equal(await page.locator(`#fader-${profile}-number`).inputValue(),'1');
          await page.keyboard.press('ArrowLeft');
        }
      }
      await page.screenshot({path:path.join(data,`capacity-${mode}-${width}.png`),fullPage:true,animations:'disabled'});
    }
  }
  const environment=page.locator('input[name="environment"][value="mock"]');
  await environment.focus(); await page.keyboard.press('ArrowRight');
  assert.equal(await page.locator('input[name="environment"][value="live"]').isChecked(),true);
  assert.equal(await page.locator('input[name="environment"][value="live"] + span').evaluate(el=>getComputedStyle(el).outlineStyle),'solid');
  await page.keyboard.press('ArrowLeft');
  assert.equal(await environment.isChecked(),true);
  await page.locator('#preset').selectOption('mixed_burst');
  for (const [index,profile] of ['short','medium','long'].entries()) {
    await page.locator(`#burst-${profile}-count`).fill('1');
    await page.locator(`#burst-${profile}-limit`).fill(String([64,128,256][index]));
  }
  await page.locator('#burst-capacity').fill('2');
  await page.locator('#test-form button[type="submit"]').click();
  await page.waitForFunction(()=>document.querySelector('#result-status').textContent==='已完成',{},{timeout:40000});
  for (const width of [390,800,900]) {
    await page.setViewportSize({width,height:1000});
    await page.locator('#burst-panel').waitFor({state:'visible'});
    assert.equal(await page.locator('#burst-rows tr').count(),3);
    assert.equal(await page.locator('#burst-chart svg').isVisible(),true);
    assert.equal(await page.locator('#downloads a').first().evaluate(el=>getComputedStyle(el).color),
      await page.locator('.platform-nav a[aria-current="page"]').evaluate(el=>getComputedStyle(el).color),
      'Result downloads use the shared action color');
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth+2),false,`Capacity batch results at ${width}px`);
    await page.screenshot({path:path.join(data,`capacity-batch-result-${width}.png`),fullPage:true,animations:'disabled'});
  }
  assert.deepEqual(errors,[]);
  const result = {status:'passed',mockRequests:requests.length,artifacts:data,checks:'frontend channel CRUD, ephemeral admission, trusted Token comparison, job-bound report export/cancel, reasoning, explicit targets, integrated capacity Mock, image-quality confirmation/generation/export/cancel, desktop/mobile'};
  fs.writeFileSync(path.join(data,'result.json'),JSON.stringify(result,null,2)); console.log(JSON.stringify(result));
})()]).catch(error=>{
  let errorCode='owned_browser_operation_failed';
  if(error.code==='EADDRINUSE') errorCode='ui_port_in_use';
  else if(error.code==='OWNED_UI_START_FAILED') errorCode='owned_ui_server_start_failed';
  else if(error instanceof assert.AssertionError) errorCode='browser_assertion_failed';
  const result={status:'failed',phase,error_name:error.name,error:errorCode,mockRequests:requests.length,stderrBytes:Buffer.byteLength(logs),artifacts:data};
  fs.writeFileSync(path.join(data,'result.json'),JSON.stringify(result,null,2)); console.error(JSON.stringify(result));process.exitCode=1;
}).finally(async()=>{
  if(browser) await browser.close();
  if(app) {
    if(!appError && app.exitCode===null && app.signalCode===null) app.kill('SIGTERM');
    let cleanupTimer;
    const ended = await Promise.race([appExit.then(()=>true),new Promise(resolve=>{cleanupTimer=setTimeout(()=>resolve(false),5000);})]);
    clearTimeout(cleanupTimer);
    if(!ended) {app.kill('SIGKILL');await appExit;console.error('Owned UI server exceeded cleanup budget');process.exitCode=1;}
  }
  for (const response of heldImageResponses) response.destroy();
  upstream.closeAllConnections();
  if(upstream.listening) await new Promise(resolve=>upstream.close(resolve));
  secondUpstream.closeAllConnections();
  if(secondUpstream.listening) await new Promise(resolve=>secondUpstream.close(resolve));
});
