'use strict';
const assert=require('node:assert/strict'), fs=require('node:fs'),path=require('node:path'),net=require('node:net');
const {spawn,spawnSync}=require('node:child_process');
const {chromium}=require(process.env.PLAYWRIGHT_MODULE||'playwright');
const root=fs.realpathSync(path.join(__dirname,'..')), target=process.env.EVAL_TEST_ARTIFACT_ROOT;
if(!target || !path.isAbsolute(target))throw Error('External test root required');
const parent=fs.realpathSync(target);
if(parent===root || parent.startsWith(root+path.sep) || root.startsWith(parent+path.sep))throw Error('Overlapping test root');
const data=fs.mkdtempSync(path.join(parent,'fullblood-ui-'));
const delay=ms=>new Promise(resolve=>setTimeout(resolve,ms));
const python=process.env.PYTHON_EXECUTABLE||'python3';
let app, exit, browser, page, mockRequests=0, phase='start', failed, requestsBlocked=0;
const errors=[], pixels={};
const timeout=setTimeout(()=>{failed='timeout';app?.kill('SIGTERM');browser?.close().catch(()=>{});},175000);
async function screenshot(name,options={}) {
  // Exercise original text in memory only, including in diagnostic captures.
  const mask = page.locator('pre:visible,textarea:visible,input[type=password]:visible,#candidate-url:visible,#candidate-key:visible');
  await page.screenshot({path:path.join(data,name+'.png'),...options,mask:[mask],maskColor:'#d9e6de'});
}
async function animation(figure,name) {
  await figure.scrollIntoViewIfNeeded();
  const image=figure.locator('img');
  await image.waitFor();
  // A page-layout button can appear before the worker has returned a frame.
  await figure.and(figure.page().locator('[data-motion]')).waitFor();
  assert.equal(await figure.getAttribute('data-motion'),'animated');
  const snap=async n=>image.screenshot({path:path.join(data,name+'-'+n+'.png'),animations:'allow'});
  const measure=(from,to,threshold)=>{
    const check=spawnSync(python,['-B','-c',
      'from PIL import Image,ImageChops; import sys; a,b=[Image.open(f).convert("RGB") for f in sys.argv[1:3]]; assert a.size==b.size; d=ImageChops.difference(a,b); t=int(sys.argv[3]); print(sum(max(px)>t for px in d.get_flattened_data()))',
      ...[from,to].map(n=>path.join(data,name+'-'+n+'.png')),String(threshold)],{encoding:'utf8'});
    assert.equal(check.status,0);
    return Number(check.stdout.trim());
  };
  await snap(1);
  await delay(380);
  await snap(2);
  pixels[name]=measure(1,2,14);
  assert.ok(pixels[name]>12);
  const pause=figure.getByRole('button',{name:'定格'});
  await pause.click();
  await figure.getByRole('button',{name:'播放'}).waitFor();
  await image.evaluate(img=>img.decode());
  const frozen=await image.evaluate(img=>img.src);
  assert(frozen.startsWith('data:image/png'));
  await snap('paused');
  await delay(320);
  await snap('paused-again');
  assert(await image.evaluate((img,src)=>img.src===src,frozen));
  // Chromium can round antialiasing by one 8-bit step after compositor promotion.
  assert.equal(measure('paused','paused-again',1),0);
  await figure.getByRole('button',{name:'播放'}).click();
  await delay(350);
  await snap('resumed');
  assert(await image.evaluate(img=>img.src.startsWith('data:image/svg+xml')));
  assert.ok(measure('paused','resumed',14)>12);
}
(async()=>{
  const portCheck=net.createServer();
  await new Promise(resolve=>portCheck.listen(0,'127.0.0.1',resolve));
  const port=portCheck.address().port;
  await new Promise(resolve=>portCheck.close(resolve));
  const base='http://127.0.0.1:'+port;
  const env=Object.fromEntries(Object.entries(process.env).filter(([k])=>['PATH','HOME','LANG','TMPDIR'].includes(k)));
  app=spawn(python,['-B','tests/fixtures/fullblood_app.py',String(port)],{cwd:root,env:{
    ...env,PLATFORM_DATA_DIR:data,RELAY_LAB_DATA_DIR:data,PLATFORM_EGRESS_ALLOWLIST:'127.0.0.1',PYTHONDONTWRITEBYTECODE:'1'
  },stdio:'ignore'});
  exit=new Promise(resolve=>{app.once('exit',resolve);app.once('error',resolve);});
  const request=async (url,body)=>{
    const response=await fetch(base+url,body?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}:{});
    assert(response.ok);
    return response.json();
  };
  const state=()=>request('/fixture/state');
  let ready=false;
  for(let i=0;i<100;i++) {
    if (app.exitCode!=null) break;
    try { if((await fetch(base+'/api/health')).ok) {ready=true;break;} } catch {}
    await delay(100);
  }
  assert.ok(ready);
  browser=await chromium.launch({headless:true,...(process.env.PLAYWRIGHT_CHANNEL?{channel:process.env.PLAYWRIGHT_CHANNEL}:{}),
    args:['--no-proxy-server','--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1']});
  const context=await browser.newContext({viewport:{width:1440,height:1000},locale:'zh-CN',timezoneId:'Asia/Shanghai'});
  page=await context.newPage();
  page.setDefaultTimeout(9000);
  page.on('pageerror',e=>errors.push(e.name));
  await page.context().route('**/*',async route=>{
    const u=new URL(route.request().url());
    if(u.origin===base && !u.pathname.startsWith('/fixture/blocked') || ['blob:','data:'].includes(u.protocol))return route.continue();
    requestsBlocked++;
    return route.abort();
  });
  const $=s=>page.locator(s);
  const byText=(name,root=page)=>root.getByRole('button',{name,exact:true});
  const resize=async width=>{
    await page.setViewportSize({width,height:width===390?844:1000});
    await delay(180);
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'no horizontal overflow');
  };
  const readyArt=async selector=>{
    for(const art of await $(selector).all()){
      await art.scrollIntoViewIfNeeded();
      await art.locator('figcaption').filter({hasText:/动画/}).waitFor();
      assert.equal(await art.getAttribute('data-motion'),'animated');
    }
  };
  phase='navigation';
  await page.goto(base+'/');
  await $('#features a[href="/fullblood/"]').click();
  await $('#channels .empty').waitFor();
  assert.equal((await state()).mockRequests,0);
  phase='preview';
  await $('#configure').click();
  await $('#pick-channels input').nth(0).check();
  await $('#pick-channels input').nth(1).check();
  assert.equal(await $('#pick-models input:checked').count(),2);
  await $('#preview').click();
  await $('#confirmation').waitFor();
  assert((await $('#plan-review').innerText()).includes('576'));
  assert.match(await $('#plan-review').innerText(), /32768.*8192.*3,538,944/);
  assert(await $('#enable').isDisabled());
  assert.equal((await state()).mockRequests,0);
  await $('#enable').scrollIntoViewIfNeeded();
  await screenshot('budget');
  await $('#confirm').check();
  await $('#enable').click();
  await $('#settings').waitFor({state:'hidden'});
  await $('.model').nth(3).waitFor();
  assert.equal((await state()).mockRequests,0);
  phase='run';
  const initial=await request('/fixture/advance/patrol',{});
  assert.deepEqual(initial.counts,{pelican:4,random:4,candy:4,other:0,trace:0});
  await request('/fixture/history',{});
  await page.reload();
  await $('.model').nth(3).waitFor();
  assert.equal(await $('.channel').count(),2);
  assert.equal(await $('.track').count(),12);
  assert.deepEqual(await $('.blocks').evaluateAll(list=>[...new Set(list.map(x=>x.children.length))]),[48]);
  phase='pelican-thumbnail';
  const first=$('.model').first();
  await animation(first.locator('.drawing-preview'),'smil-thumb');
  await readyArt('.model .drawing-preview');
  await page.evaluate(()=>window.scrollTo(0,0));
  await screenshot('patrol-1440',{fullPage:true});
  await first.locator('.blocks').first().locator('button').last().click();
  phase='pelican-detail';
  await animation($('#detail .drawing-preview'),'smil-detail');
  await $('#detail .enlarge').click();
  await animation($('.drawing-zoom .drawing-preview'),'smil-zoom');
  await screenshot('pelican-zoom');
  await byText('关闭预览').click();
  await $('#detail .compare').click();
  await $('#detail .gallery .drawing-preview').nth(3).waitFor();
  await readyArt('#detail .gallery .drawing-preview');
  await $('#detail').evaluate(e=>e.scrollTop=0);
  const titles=await $('#detail .gallery article strong').allTextContents();
  assert(titles[0].includes('海风') && titles[1].includes('白桦'));
  assert.equal(titles[0].split(' · ').at(-1),titles[1].split(' · ').at(-1));
  await screenshot('comparison');
  await $('#detail [data-close]').click();
  phase='script-animation';
  await $('[data-art="drawing-random"]').click();
  await animation(first.locator('.drawing-preview'),'script-thumb');
  await first.locator('.open-art').click();
  await animation($('#detail .drawing-preview'),'script-detail');
  const checkPage = async (button) => {
    await button.click();
    const frame = page.frameLocator('.drawing-page');
    await frame.locator('main img').waitFor();
    assert.equal(await $('.drawing-page').getAttribute('sandbox'),'');
    assert.equal(await frame.locator('header').innerText(),'合成飞行展');
    assert.equal(await frame.locator('main').evaluate(e => getComputedStyle(e).backgroundColor),'rgb(238, 247, 243)');
    assert(await frame.locator('main img').evaluate(async img=>{
      await img.decode();
      return img.naturalWidth===480 && decodeURIComponent(img.src).includes('id="craft"');
    }));
    assert.equal(await frame.locator('script,iframe,svg').count(),0);
    assert(await frame.locator('button').isDisabled());
    if (phase==='script-animation') {
      await $('.drawing-zoom').screenshot({path:path.join(data,'html-preview.png')});
    }
    await page.keyboard.press('Escape');
    await $('.drawing-page').waitFor({state:'detached'});
  };
  await checkPage($('#detail .view-page'));
  await $('#detail .enlarge').click();
  await animation($('.drawing-zoom .drawing-preview'),'script-zoom');
  await screenshot('random-zoom');
  await page.keyboard.press('Escape');await $('#detail [data-close]').click();
  phase='candy';
  await first.locator('.blocks').last().locator('button').last().click();
  await $('#detail details[open] pre').waitFor();
  assert((await $('#detail details[open] pre').innerText()).includes('论证'));
  await $('#detail summary').first().click();
  assert((await $('#detail details').first().locator('pre').innerText()).trim().length>0);
  for(const summary of await $('#detail details summary').all()) await summary.click();
  assert.equal(await $('#detail pre:visible').count(),0);
  await screenshot('candy-answer');
  await $('#detail [data-close]').click();
  for(const width of [900,390]){
    phase='responsive-'+width;
    await resize(width);
    await readyArt('.model .drawing-preview');
    await page.evaluate(()=>window.scrollTo(0,0));
    await screenshot('patrol-'+width,{fullPage:true});
  }
  await resize(1440);
  phase='filter-and-pause';
  await $('#search').fill('白桦');assert.equal(await $('.channel').count(),1);
  await $('#search').fill('');
  const yesterday=new Date((initial.now+28800-86400)*1000).toISOString().slice(0,10);
  await $('#date').fill(yesterday);
  await page.waitForFunction(()=>document.querySelector('#rolling').getAttribute('aria-pressed')==='false');
  await $('#rolling').click();
  await page.waitForFunction(()=>document.querySelector('#rolling').getAttribute('aria-pressed')==='true');
  phase='date-expiry-and-rebind';
  const historyURL=base+'/api/fullblood/history*';
  const snapshot=await request('/api/fullblood/history');
  const before=snapshot.targets[0], saved=before.samples.at(-1);
  const late=initial.now+8*3600+45*60;
  const simulateHistory=route=>{
    if(new URL(route.request().url()).searchParams.has('date')){
      return route.fulfill({json:{...snapshot,now:late,start:late-7*86400,end:late-7*86400+899,targets:[]}});
    }
    return route.fulfill({json:{...snapshot,targets:[{...before,name:'合成改名',wire_model:'new-mapping',protocol:'openai'},
      ...snapshot.targets.slice(1)]}});
  };
  await page.route(historyURL,simulateHistory);
  await $('#date').fill(yesterday);
  await $('#channels .empty').getByText(/已没有保留的巡查时段/).waitFor();
  assert.equal(await $('#date').getAttribute('min'),new Date((initial.now+28800-6*86400)*1000).toISOString().slice(0,10));
  await $('#rolling').click();
  await first.getByText(/含旧配置记录/).waitFor();
  assert((await first.locator('.art small').innerText()).includes(saved.wire_model));
  const oldBlock=first.locator('.blocks').first().locator('button').last();
  assert((await oldBlock.getAttribute('title')).includes(saved.name+' · '+saved.wire_model+' · '+saved.protocol));
  await oldBlock.click();
  await $('#detail .compare').click();
  const gallery=$('#detail .gallery article').first();
  assert((await gallery.locator('strong').innerText()).startsWith(saved.name));
  assert((await gallery.locator('p').innerText()).includes(saved.wire_model+' · '+saved.protocol));
  await $('#detail [data-close]').click();
  await page.unroute(historyURL,simulateHistory);
  await $('#rolling').click();
  await first.getByText(/含旧配置记录/).waitFor({state:'hidden'});
  await byText('暂停').first().click();await byText('恢复').click();
  await $('#confirm').check();await $('#enable').click();
  await $('#settings').waitFor({state:'hidden'});await byText('暂停').nth(3).waitFor();
  for(let i=4;i>0;i--){
    await byText('暂停').first().click();
    await page.waitForFunction(n=>[...document.querySelectorAll('.model-info button')].filter(b=>b.textContent==='暂停').length===n,i-1);
  }
  assert.equal((await state()).mockRequests,12);
  phase='isolation';
  await page.evaluate(base=>{
    const holder=document.createElement('div');holder.id='hostile';document.body.prepend(holder);
    const src='<svg xmlns="http://www.w3.org/2000/svg" onload="top.bad=1"><circle r="9"/>'+
      '<image href="https://outside.invalid/pixel"/><foreignObject><iframe src="'+base+'/fixture/blocked"></iframe></foreignObject>'+
      '<style>@import "https://outside.invalid/style";</style></svg>'+
      '<script>try{parent.document.body.textContent="bad"}catch{};try{fetch("'+base+'/fixture/blocked")}catch{};'+
      'try{fetch("https://outside.invalid/no")}catch{};try{importScripts("https://outside.invalid/test")}catch{};</script>';
    DrawingPreview.mount(holder,src);
  },base);
  await $('#hostile').scrollIntoViewIfNeeded();
  await $('#hostile [data-motion=static]').waitFor();
  assert(await page.evaluate(()=>!window.bad && !document.querySelector('#hostile svg') &&
    !/onload|<script|<image|<iframe|outside\.invalid/i.test(decodeURIComponent(document.querySelector('#hostile img').src))));
  assert.equal(requestsBlocked,0);
  phase='replace-drawing-layers';
  // The background alone is a valid image. Check both foreground colors after the
  // script clears stale art and installs separate SVG references in the same group.
  const layeredArt='<main><svg viewBox="0 0 200 120" width="200" height="120">'+
    '<defs><circle id="upper" cx="100" cy="33" r="18" fill="#cb3247"/>'+
    '<rect id="lower" x="51" y="64" width="98" height="40" fill="#22805e"/></defs>'+
    '<rect width="200" height="120" fill="white"/><g id="layers"><circle cx="12" cy="12" r="8"/></g>'+
    '<g id="discard"><rect width="200" height="120"/></g></svg></main><button>换一组</button>'+
    '<script>const ref = id => {const n=document.createElementNS("http://www.w3.org/2000/svg","use");'+
    'n.setAttribute("href","#"+id);return n};document.getElementById("discard").replaceChildren();'+
    'document.getElementById("layers").replaceChildren(ref("lower"),ref("upper"),'+
    '\'<rect width="200" height="120" fill="black"/>\');</script>';
  const deferredArt=layeredArt.replace('<script>', '<script>requestAnimationFrame(()=>{')
    .replace('</script>', '});</script>');
  async function checkLayers(image) {
    await image.waitFor();
    const colors=await image.evaluate(async img=>{
      await img.decode();
      const canvas=document.createElement('canvas');canvas.width=200;canvas.height=120;
      const ctx=canvas.getContext('2d');ctx.drawImage(img,0,0,200,120);
      return [[100,33],[100,84],[12,12]].map(([x,y])=>Array.from(ctx.getImageData(x,y,1,1).data));
    });
    assert.deepEqual(colors,[[203,50,71,255],[34,128,94,255],[255,255,255,255]]);
  }
  for(const [id,source] of [['layers-art',layeredArt],['layers-first-frame',deferredArt]]){
    phase=id;
    await page.evaluate(({id,source})=>{
      const box=document.createElement('div');box.id=id;document.body.prepend(box);
      DrawingPreview.mount(box,source);
    },{id,source});
    const layers=$('#'+id);
    await layers.scrollIntoViewIfNeeded();
    await layers.locator('[data-motion]').waitFor();
    await layers.locator('.view-page').click();
    const layerPage=page.frameLocator('.drawing-page');
    await checkLayers(layerPage.locator('main img'));
    assert(await layerPage.locator('button').isDisabled());
    assert.equal(await layerPage.locator('script,svg').count(),0);
    await byText('关闭预览').click();
    // A single initialization callback must not loop between the background and the drawing.
    assert.equal(await layers.locator('.drawing-preview').getAttribute('data-motion'),'static');
    await checkLayers(layers.locator('img'));
    await layers.locator('.enlarge').click();
    await checkLayers($('.drawing-zoom [data-motion=static] img'));
    await byText('关闭预览').click();
  }
  phase='page-isolation';
  await page.evaluate(base=>{
    const create = (id,source,status={})=>{
      const host=document.createElement('div');
      host.id=id; document.body.prepend(host); DrawingPreview.mount(host,source,id,status);
    };
    const badge='<header><svg viewBox="0 0 30 30"><circle r="9"/></svg></header>';
    const scene='<main><svg viewBox="0 0 720 450"><g id="scene"></g></svg></main>';
    const partial=badge+scene+'<script>document.getElementById("scene").innerHTML="';
    create('partial-art',partial,{status:'truncated',max_output_tokens:8192});
    create('empty-scene',partial);
    create('canvas-only',badge+'<main><canvas width="800" height="600"></canvas></main>');
    create('local-cut',badge+scene,{status:'completed',content_truncated:true});
    create('late-scene',badge+scene+'<script>requestAnimationFrame(()=>{document.getElementById("scene").innerHTML='+
      '\'<circle cx="40" cy="40" r="20"/>\'})</script>');
    create('page-only','<html><head><meta http-equiv="refresh" content="0;url='+base+'/fixture/blocked">'+
      '<style>@import "'+base+'/fixture/blocked"; p{color:#304050;background:url(https://outside.invalid/l)}</style></head>'+
      '<body onload="parent.bad=1"><p>隔离布局</p><iframe src="'+base+'/fixture/blocked"></iframe>'+
      '<a href="'+base+'/fixture/blocked" target="_top">禁止跳转</a><form action="/fixture/blocked"><input></form>'+
      '<img src="'+base+'/fixture/blocked"><button onclick="top.bad=1">按钮</button>'+
      '<script>try {parent.bad=1}catch{};throw Error("unsupported")</script></body></html>');
    create('static-art',badge+'<main><svg viewBox="0 0 320 180"><rect width="320" height="180"/></svg></main>'+
      '<button><svg width="640" height="640"><circle r="1"/></svg></button>',{raw_response_truncated:true});
    const large='<svg id="small" viewBox="0 0 1024 1024"><circle cx="512" cy="512" r="500"/></svg>';
    const main='<main><svg id="art" viewBox="0 0 640 420"><rect width="640" height="420"/></svg></main>';
    const decorated='<style>header svg{width:24px;height:24px}</style><header>'+large+'</header>';
    const defs='<svg viewBox="0 0 2000 2000"><defs><circle r="400"/></defs></svg>';
    create('header-css','<body style="background:#114455" class="demo" onload="bad=1">'+decorated+main+
      '<script>document.getElementById("art").setAttribute("data-frame","1")</script></body>');
    create('inline-css','<header>'+large.replace('<svg ','<svg style="width:24px;height:24px" ')+'</header>'+main);
    create('hidden-art','<div style="display: none">'+large+'</div>'+main);
    create('with-sprite',defs+main);
    create('sprite-only',defs);
    create('badge-only',decorated);
    create('badge-canvas',decorated+'<canvas></canvas>');
    create('hidden-only','<section style="display:none">'+main+'</section>');
    const script=main+'<script>document.getElementById("art").setAttribute("data-started","yes")</script>';
    create('refused',script,{state:'generation_failed',reason:'refused'});
    create('invalid-shape',script,{state:'generation_failed',reason:'SVG 结构不完整'});
    create('pending',script,{pending:true});
    create('timed-out',partial,{ok:false,status:'error',error_category:'total_timeout',max_output_tokens:32768});
    create('stream-lost',script,{ok:false,status:'error',error_category:'stream_interrupted'});
    create('explicit-incomplete',script,{ok:false,status:'incomplete_response',max_output_tokens:32768});
    create('unconfirmed-end',script,{state:'generation_failed',reason:'incomplete',max_tokens:32768});
    create('blank-answer','   ',{ok:false,status:'empty'});
    const tail='<script>document.getElementById("art").setAttribute("data-started","yes")';
    for (const [name,first] of [['lone',''],['two','<script>let n=1</script>'],
        ['json','<script type="application/json">{}</script>'],['comment','<!-- </script> -->']])
      create('unclosed-'+name,main+first+tail,{ok:true,status:'completed'});
    create('inline-html','<main><svg viewBox="0 0 300 200"><rect id="box" width=280 height=180 fill=blue />'+
      '<text>A&nbsp;B</text><use xlink:href="#box"/></svg></main>',{state:'review'});
  },base);
  for(const id of ['header-css','inline-css','hidden-art','with-sprite']) {
    await $('#'+id).scrollIntoViewIfNeeded();
    await $('#'+id+' [data-motion=static]').waitFor();
    assert(await $('#'+id+' img').evaluate(i=>decodeURIComponent(i.src).includes('id="art"')));
  }
  await $('#header-css .view-page').click();
  const layout=page.frameLocator('.drawing-page');
  await layout.locator('header img').waitFor();
  assert.deepEqual(await layout.locator('header img').evaluate(i=>[i.width,i.height]),[24,24]);
  assert.equal(await layout.locator('body.demo').evaluate(e=>getComputedStyle(e).backgroundColor),'rgb(17, 68, 85)');
  assert.equal(await layout.locator('[onload],script').count(),0);
  assert(await layout.locator('main img').evaluate(i=>decodeURIComponent(i.src).includes('data-frame="1"')));
  await byText('关闭预览').click();
  await $('#inline-html').scrollIntoViewIfNeeded();
  await $('#inline-html [data-motion=static]').waitFor();
  assert(await $('#inline-html img').evaluate(i=>{
    const bitmap=document.createElement('canvas'), ctx=bitmap.getContext('2d');
    ctx.drawImage(i,0,0,300,150);
    return ctx.getImageData(140,70,1,1).data.join(',')==='0,0,255,255';
  }));
  for(const type of ['lone','two','json','comment']){
    const host=$('#unclosed-'+type);
    await host.scrollIntoViewIfNeeded();
    await host.locator('[data-motion=static]').waitFor();
    assert.match(await host.innerText(),/脚本未还原/);
    assert.match(await host.locator('.drawing-warning').innerText(),/脚本未闭合/);
    assert.equal(await host.locator('.view-page').innerText(),'查看网页片段');
    assert.doesNotMatch(await host.innerText(),/输出截断|输出上限/);
    assert(!await host.locator('img').evaluate(i=>decodeURIComponent(i.src).includes('data-started')));
  }
  for(const id of ['sprite-only','badge-only','badge-canvas','hidden-only','refused','invalid-shape','pending']) {
    await $('#'+id).scrollIntoViewIfNeeded();
    const incomplete=['refused','invalid-shape','pending'].includes(id);
    await $('#'+id+' [data-motion='+(incomplete?'incomplete':'unknown')+']').waitFor();
    assert.equal(await $('#'+id+' img').getAttribute('src'),null);
    if(incomplete) assert.equal(await $('#'+id+' .drawing-warning').count(),1);
  }
  await $('#static-art').scrollIntoViewIfNeeded();
  await $('#static-art [data-motion=static]').waitFor();
  assert(await $('#static-art img').evaluate(i=>decodeURIComponent(i.src).includes('0 0 320 180')));
  assert.equal(await $('#static-art .drawing-warning').count(),0);
  await $('#late-scene').scrollIntoViewIfNeeded();
  await $('#late-scene [data-motion=static]').waitFor();
  await $('#late-scene .view-page').click();
  await page.frameLocator('.drawing-page').locator('main img').waitFor();
  await byText('关闭预览').click();
  await $('#local-cut').scrollIntoViewIfNeeded();
  await $('#local-cut [data-motion=incomplete]').waitFor();
  const localMessage=await $('#local-cut .drawing-warning').innerText();
  assert.match(localMessage,/本地保存上限/);
  assert.doesNotMatch(localMessage,/输出截断/);
  assert(await $('#local-cut img').isHidden());
  await $('#blank-answer').scrollIntoViewIfNeeded();
  await $('#blank-answer [data-motion=incomplete]').waitFor();
  assert.match(await $('#blank-answer .drawing-warning').innerText(),/未返回可见的回答正文/);
  assert(await $('#blank-answer .view-page').isHidden());
  for(const [id,reason] of [['timed-out',/超过总时限/],['stream-lost',/响应流未正常结束/],
      ['explicit-incomplete',/上游标记回答未完成/],['unconfirmed-end',/未确认回答正常结束/]]){
    const host=$('#'+id);
    await host.scrollIntoViewIfNeeded();
    await host.locator('[data-motion=incomplete]').waitFor();
    assert.match(await host.locator('.drawing-warning').innerText(),reason);
    assert.doesNotMatch(await host.innerText(),/输出截断|输出上限/);
    if(id==='unconfirmed-end')assert.doesNotMatch(await host.innerText(),/上游标记/);
    assert.equal(await host.locator('img').getAttribute('src'),null);
    await host.locator('.view-page').click();
    assert.match(await $('.drawing-zoom .hint').innerText(),reason);
    if(id==='unconfirmed-end')assert.doesNotMatch(await $('.drawing-zoom .hint').innerText(),/上游标记/);
    assert.match(await $('.drawing-zoom .hint').innerText(),/按钮或背景/);
    const fragment=page.frameLocator('.drawing-page');
    const picture=fragment.locator(id==='timed-out'?'header img':'main img');
    await picture.waitFor();
    assert(!await picture.evaluate(img=>decodeURIComponent(img.src).includes('data-started')));
    assert.equal(await fragment.locator('script').count(),0);
    await byText('关闭预览').click();
  }
  await $('#canvas-only').scrollIntoViewIfNeeded();
  await $('#canvas-only [data-motion=unknown]').waitFor();
  assert(await $('#canvas-only img').isHidden());
  await $('#empty-scene').scrollIntoViewIfNeeded();
  await $('#empty-scene [data-motion=unknown]').waitFor();
  assert(await $('#empty-scene img').isHidden());
  await $('#partial-art').scrollIntoViewIfNeeded();
  await $('#partial-art [data-motion=incomplete]').waitFor();
  assert.match(await $('#partial-art .drawing-warning').innerText(),/输出截断，画作未完成.*8192/);
  assert(await $('#partial-art img').isHidden());
  assert(await $('#partial-art .enlarge').isHidden());
  await $('#partial-art .view-page').click();
  await page.frameLocator('.drawing-page').locator('header img').waitFor();
  assert.match(await $('.drawing-zoom .hint').innerText(), /截断.*8192.*按钮或背景/);
  await byText('关闭预览').click();
  await $('#page-only').scrollIntoViewIfNeeded();
  await $('#page-only .view-page').click();
  assert.match(await $('.drawing-zoom .hint').innerText(),/未能还原绘图脚本/);
  const isolated=page.frameLocator('.drawing-page');
  await isolated.getByText('隔离布局').waitFor();
  assert.equal(await isolated.locator('p').evaluate(e=>getComputedStyle(e).color),'rgb(48, 64, 80)');
  assert.equal(await isolated.locator('script,iframe,input,form,img,[href],[src],[onclick],meta[http-equiv=refresh]').count(),0);
  assert.equal(await $('.drawing-page').getAttribute('sandbox'),'');
  await isolated.locator('a').click();
  for (const width of [390,900,1440]) {
    await resize(width);
    assert(await $('.drawing-page').evaluate(e=>e.getBoundingClientRect().right <= innerWidth));
  }
  assert(!await page.evaluate(()=>window.bad));
  assert.equal(requestsBlocked,0);
  await byText('关闭预览').click();
  await $('.drawing-page').waitFor({state:'detached'});
  phase='css-animation';
  await page.evaluate(()=>{
    const host=document.createElement('div');
    host.id='css-art';host.style.width='300px';document.body.prepend(host);
    DrawingPreview.mount(host,'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 240 160">'+
      '<style>@keyframes shift { from {transform: translateX(0)} to {transform: translateX(175px)} }'+
      'circle {animation: shift 1.9s linear infinite}</style><circle cx="30" cy="80" r="22" fill="#007766"/></svg>');
  });
  await animation($('#css-art .drawing-preview'),'css-thumbnail');
  phase='admission-input';
  await page.goto(base+'/admission/');
  assert(!(await $('#drawing-probe').isChecked()));
  await $('#candidate-url').fill(base+'/mock/v1');await $('#candidate-name').fill('准入示例 · 合成候选');
  await $('#candidate-key').fill('synthetic-ephemeral-003');
  for(const id of ['candidate','reference']){
    await $('#'+id+'-model').fill('gpt-6.2-sol');
    await $('#'+id+'-protocol').selectOption('openai');
  }
  await $('#reference-id').selectOption('2');await $('#rounds').selectOption('1');
  await $('#drawing-probe').check();await $('#offer-recheck').check();
  assert((await $('#drawing-budget').innerText()).includes('增加 4 次请求'));
  assert((await $('#drawing-budget').innerText()).includes('32768'));
  await screenshot('admission-options');
  const created=page.waitForResponse(r=>r.url().endsWith('/admission/api/jobs') && r.request().method()==='POST');
  await $('#start').click();
  assert.equal((await created).status(),202);
  assert.equal((await created).request().postDataJSON().drawing_max_output_tokens,32768);
  phase='admission-finished';
  await $('#recheck-offer').waitFor({timeout:25000});
  assert.equal(await $('#candidate-key').inputValue(),'');
  assert.equal((await state()).mockRequests,28);
  assert.equal(await $('#pair-summary tr').count(),8);
  assert(await $('#schedule-recheck').isDisabled());
  assert.match(await $('#recheck-cost').innerText(),/常规 5 次请求，最多 11 次、83968/);
  assert.match(await $('#recheck-trace').innerText(),/ModelTrace v6/);
  await screenshot('recheck-offer');
  await $('#recheck-accept').check();await $('#schedule-recheck').click();
  await $('#recheck-link a').waitFor();
  phase='admission-art';
  const art=$('#results .drawing-preview');
  assert.equal(await art.count(),4);
  await art.nth(2).scrollIntoViewIfNeeded();
  await checkPage(art.nth(2).locator('.view-page'));
  await animation(art.first(),'admission-static-track');
  await art.first().locator('.enlarge').click();
  await $('.drawing-zoom').waitFor();
  await byText('关闭预览').click();
  await art.first().evaluate(e=>{
    const section=e.closest('details');
    const parent=section || e.closest('article') || e.parentElement.parentElement.parentElement;
    for(const details of parent.querySelectorAll('details[open]'))details.open=false;
    e.scrollIntoView({block:'center'});
  });
  await screenshot('admission-pictures');
  assert.equal((await state()).mockRequests,28);
  phase='drawing-exports';
  async function downloaded(id){
    const [file]=await Promise.all([page.waitForEvent('download'),$('#'+id).click()]);
    const content=await file.createReadStream();
    const chunks=[];
    for await(const chunk of content)chunks.push(chunk);
    await file.delete();
    const raw=Buffer.concat(chunks).toString('utf8');
    assert(!raw.includes('synthetic-ephemeral-003'));
    return raw;
  }
  const summary=await downloaded('export-html');
  assert(!/127\.0\.0\.1|<svg|&lt;svg|requestAnimationFrame/.test(summary));
  const technical=await downloaded('export-technical-html');
  assert(technical.includes('&lt;svg') && technical.includes('requestAnimationFrame'));
  assert(!/<(?:svg|script|iframe)\b/i.test(technical));
  const json=JSON.parse(await downloaded('export-json'));
  assert.equal(json.pairs.length,8);
  assert.equal(json.responses.filter(r=>r.question_id.startsWith('drawing-') && r.content.includes('<svg')).length,4);
  const history=await request('/admission/api/reports/'+json.id);
  assert.equal(history.run_id,json.run_id);
  assert.equal(history.questions.length,8);
  phase='historical-incomplete';
  const previousPage=await context.newPage();
  previousPage.setDefaultTimeout(9000);
  previousPage.on('pageerror',e=>errors.push(e.name));
  try {
    await previousPage.route('**/admission/api/reports/'+json.id, route=>{
      const archived=structuredClone(history);
      const row=archived.measurements.find(v=>v.question_id==='drawing-random' && v.side==='candidate');
      Object.assign(row,{ok:false,status:'truncated',response_status:'incomplete',finish_reason:'max_output_tokens',
        output_tokens:8192,max_output_tokens:8192});
      const answer=archived.responses.find(v=>v.question_id===row.question_id && v.side===row.side);
      answer.content=answer.content.slice(0,answer.content.indexOf('function fly')+7);
      archived.status='running';
      archived.measurements=archived.measurements.filter(m=>m.question_id!==row.question_id || m.side!=='reference');
      return route.fulfill({json:archived});
    });
    await previousPage.goto(base+'/admission/?report='+json.id);
    const missing=previousPage.locator('#results [data-side=reference] .drawing-warning');
    await missing.scrollIntoViewIfNeeded();
    assert.match(await missing.innerText(),/尚未结束/);
    await missing.locator('..').locator('img[hidden]').waitFor({state:'attached'});
    assert.equal(await missing.locator('..').locator('img').getAttribute('src'),null);
    const notice=previousPage.locator('#results [data-side=candidate] .drawing-warning');
    await notice.scrollIntoViewIfNeeded({timeout:7000});
    assert.equal(await notice.count(),1);
    assert.match(await notice.innerText(),/输出截断，画作未完成.*8192/);
    const card=notice.locator('..');
    await card.locator('img[hidden]').waitFor({state:'attached',timeout:4000});
    assert.equal(await card.locator('img').getAttribute('src'),null);
    await card.screenshot({path:path.join(data,'partial-preview.png')});
    await card.locator('.view-page').click();
    await previousPage.frameLocator('.drawing-page').locator('main img').waitFor({timeout:4000});
    await previousPage.keyboard.press('Escape');
    phase='historical-drawing-layers';
    const reportURL='**/admission/api/reports/'+json.id;
    await previousPage.unroute(reportURL);
    let empty=false;
    await previousPage.route(reportURL, route=>{
      const archived=structuredClone(history);
      for(const side of ['candidate','reference']){
        const find=v=>v.question_id==='drawing-random' && v.side===side;
        const m=archived.measurements.find(find),answer=archived.responses.find(find);
        answer.content=layeredArt;
        if(side==='reference'){
          if(empty)answer.content='';
          Object.assign(m,{ok:false,status:empty?'error':'protocol_error',
            error_category:empty?'total_timeout':'protocol_error',protocol_completed:false});
        }
      }
      return route.fulfill({json:archived});
    });
    const randomCard=previousPage.locator('#results .evidence-card').filter({
      has: previousPage.locator('[data-side=candidate] .answer-response pre').filter({hasText:layeredArt})
    });
    const preview=side=>randomCard.locator('[data-side='+side+'] .drawing-preview');
    await previousPage.reload();
    const good=preview('candidate'),bad=preview('reference');
    await good.scrollIntoViewIfNeeded();
    await good.and(previousPage.locator('[data-motion=static]')).waitFor();
    await checkLayers(good.locator('img'));
    assert.equal(await good.locator('.drawing-warning').count(),0);
    await bad.scrollIntoViewIfNeeded();
    assert.match(await bad.locator('.drawing-warning').innerText(),/协议异常/);
    assert.doesNotMatch(await bad.innerText(),/输出截断|超时/);
    await bad.locator('.view-page').click();
    const fragment=previousPage.frameLocator('.drawing-page');
    await fragment.locator('main img').waitFor();
    assert(await fragment.locator('button').isDisabled());
    assert.equal(await fragment.locator('script').count(),0);
    assert.match(await previousPage.locator('.drawing-zoom .hint').innerText(),/协议异常.*按钮或背景/);
    assert(!await fragment.locator('main img').evaluate(img=>decodeURIComponent(img.src).includes('href="#upper"')));
    await previousPage.keyboard.press('Escape');
    empty=true;
    await previousPage.reload();
    await bad.scrollIntoViewIfNeeded();
    await bad.locator('img[hidden]').waitFor({state:'attached'});
    assert.match(await bad.innerText(),/没有可预览的回答正文/);
    assert.match(await bad.locator('.drawing-warning').innerText(),/超过总时限/);
    assert(!await bad.locator('.view-page').isVisible());
    assert.equal((await state()).mockRequests,28);
  } finally { await previousPage.close(); }
  phase='task-bound-offer';
  const task=(await (await created).json()).id;
  assert(Number.isSafeInteger(task));
  const originalLink=await $('#recheck-link a').getAttribute('href');
  const switched=await page.evaluate(async task=>{
    const a={id:task,state:'succeeded',report:{}}, b={...a,id:task+100};
    const view=window.RecheckOffer, link=document.getElementById('recheck-link');
    const results=[];
    view.select(b); results.push(!link.firstChild);
    view.select(a); results.push(!!link.firstChild);
    view.select(null); results.push(!link.firstChild && document.getElementById('ask-recheck').hidden);
    const remote=Workbench.api;
    try {
      let release;
      Workbench.api=()=>new Promise(resolve=>{release=resolve});
      view.select(a);
      document.getElementById('ask-recheck').click();
      view.select(b);
      release({task_id:a.id,existing:999});
      await Promise.resolve();
      results.push(!link.firstChild && !document.getElementById('recheck-offer').open);
      view.select({...a,report_removed:true});
      results.push(!link.firstChild && document.getElementById('ask-recheck').hidden);
    } finally { Workbench.api=remote; view.select(a); }
    return results;
  },task);
  assert.deepEqual(switched,[true,true,true,true,true]);
  await $('#ask-recheck').click();
  await $('#recheck-link a').waitFor();
  assert.equal(await $('#recheck-link a').getAttribute('href'),originalLink);
  phase='scheduled-followup';
  await $('#recheck-link a').click();
  await $('#review-body').getByText(/已预约/).waitFor();
  const done=await request('/fixture/advance/follow',{});
  assert.deepEqual(done.counts,{pelican:7,random:7,candy:4,other:12,trace:3});
  assert.equal(done.notifications,1);
  await byText('刷新记录').click();
  await byText('审核通过').waitFor();
  await $('#review-body .drawing-preview[data-motion=animated]').nth(1).waitFor();
  await $('.trace-panel[data-verdict="inconclusive"] summary').click();
  assert.match(await $('.trace-panel').innerText(),/有效样本 3\/3 · 3 次请求 · 未达到严格判据/);
  assert.equal(await $('#review-body article').getByText('未确认',{exact:true}).count(),0);
  await screenshot('review');
  await $('.trace-panel summary').click();
  await byText('审核通过').click();
  await $('#review-body').getByText(/审核结果 · 通过/).waitFor();
  await $('#review-dialog [data-close]').click();
  assert.equal((await request('/api/registry/channels')).channels.length,2);
  phase='ledger';
  const registration=await request('/api/fullblood/ledger/groups',{origin:'https://synthetic.invalid',label:'初次核验',
    groups:['默认分组','夜间分组','专用分组'].map((group,i)=>({group,uid:String(i+1).repeat(32),multiplier:0.8+i/10})),
    collection:'a'.repeat(32),confirm_register:true});
  assert.equal(registration.registered,3);
  await byText('测试台账').click();
  await $('#ledger-table tbody tr').nth(2).waitFor();
  await $('#ledger-filter').selectOption('untested');
  await $('#ledger-search').fill('专用');
  await page.waitForFunction(()=>document.querySelectorAll('#ledger-table tbody tr').length===1);
  await $('#ledger-search').fill('');
  await $('#ledger-table tbody tr').nth(2).waitFor();
  await byText('逐次明细').click();
  await $('#ledger-table .empty').waitFor();
  await byText('渠道进度').click();
  await $('#ledger-filter').selectOption('');
  await $('#ledger-table tbody tr').nth(2).waitFor();
  await screenshot('untested');
  phase='group-admission';
  await request('/fixture/temporary',{});
  const stock='1'.repeat(32), secret='synthetic-temporary-group-701';
  const batch=await request('/api/ai/v1/admission/temporary',{
    collection:'a'.repeat(32),base_url:'https://synthetic.invalid/v1',model:'synthetic-demo',
    protocol:'openai',rounds:1,confirm_live:true,offer_recheck:true,drawing_probe:true,drawing_max_output_tokens:32768,
    candidates:[{stock_id:stock,name:'Eval-Test-默认分组-0.8x',api_key:secret},
      {stock_id:'2'.repeat(32),name:'Eval-Test-夜间分组-0.9x',api_key:'synthetic-temporary-group-702'}],
    idempotency_key:'synthetic-group-browser'});
  let complete;
  for(let i=0;i<100;i++){
    complete=await request('/api/ai/v1/admission/batches/'+batch.batch_id);
    if(complete.done)break;
    await delay(120);
  }
  assert.deepEqual(complete.counts,{succeeded:2});
  mockRequests=(await state()).mockRequests;
  assert.equal(mockRequests,49);
  const pathForTask='/api/fullblood/admissions/'+complete.items[0].task_id;
  const offer=await request(pathForTask+'/offer');
  assert.equal(offer.needs_credentials,false);
  assert.equal(offer.trace_requests,0);
  assert.equal(offer.max_requests,2);
  assert.equal(offer.drawing_max_output_tokens,32768);
  const scheduled=await request(pathForTask+'/recheck',{confirm_live:true,fingerprint:offer.fingerprint,
    drawing_max_output_tokens:offer.drawing_max_output_tokens});
  await request('/api/fullblood/admissions/'+complete.items[1].task_id+'/decline',{});
  const final=await request('/fixture/advance/follow',{});
  assert.equal(final.notifications,2);
  assert.equal(final.mockRequests,51);
  phase='group-review';
  await page.goto(base+'/fullblood/#recheck='+scheduled.id);
  await byText('审核通过').click();
  await $('#review-body').getByText(/审核结果 · 通过/).waitFor();
  await $('#review-dialog [data-close]').click();
  assert.equal((await request('/api/registry/channels')).channels.length,2);
  await byText('测试台账').click();
  const approvals=page.waitForResponse(r=>r.url().includes('/fullblood/ledger?') && new URL(r.url()).searchParams.get('scope')==='approved');
  await $('#ledger-filter').selectOption('approved');
  assert.equal((await (await approvals).json()).rows.length,1);
  await page.waitForFunction(()=>document.querySelectorAll('#ledger-table tbody tr').length===1);
  await $('#ledger-table tbody tr').getByText('默认分组',{exact:false}).waitFor();
  assert.equal(await $('#ledger-table tbody tr').count(),1);
  await screenshot('approved');
  phase='manual-sync';
  const channel=await request('/api/registry/channels',{name:'合成手选渠道',base_url:'https://synthetic.invalid/v1',
    scope:'默认分组',api_key:secret,multiplier:0.8,status:'online'});
  const synced=await request('/api/fullblood/ledger/groups/'+stock+'/synced',{channel_id:channel.id});
  assert.equal(synced.channel_id,3);
  await $('#ledger-filter').selectOption('');
  await $('#ledger-table').getByText('已同步 #3').waitFor();
  const grid=await $('#ledger-table').innerText();
  assert(grid.includes('未测') && grid.includes('通过') && grid.includes('8/8') && !grid.includes(secret));
  assert.equal(await $('#ledger-table tbody tr').count(),3);
  await screenshot('ledger');
  for(const width of [390,900,1440]){
    await resize(width);
    await screenshot('ledger-'+width);
  }
  await byText('逐次明细').click();
  await page.waitForFunction(()=>document.querySelectorAll('#ledger-table tbody tr').length===2);
  assert((await $('#ledger-table').innerText()).includes('已同步 #3'));
  await screenshot('ledger-details');
  phase='historical-art';
  await $('#ledger-table a').first().click();
  await $('#results .drawing-preview').nth(1).waitFor();
  assert.equal(await $('#results .drawing-preview').count(),2);
  assert.equal(await $('#pair-summary tr').count(),8);
  assert.equal(await $('#recheck-offer').isVisible(),false);
  mockRequests=(await state()).mockRequests;
  assert.equal(mockRequests,51);
  assert.deepEqual(errors,[]);
  assert.equal(requestsBlocked,0);
  phase='complete';
})().catch(e=>{
  failed={type:e.name,line:e.stack?.match(/fullblood_ui.cjs:(\d+)/)?.[1]};
}).finally(async()=>{
  if(failed && page)await screenshot('diagnostic').catch(()=>{});
  if(browser)await browser.close().catch(()=>{failed=failed||'browser cleanup';});
  if(app) {
    if(app.exitCode===null)app.kill('SIGTERM');
    const stopped=await Promise.race([exit.then(()=>true),delay(6000).then(()=>false)]);
    if(!stopped){app.kill('SIGKILL');failed=failed||'fixture cleanup';}
  }
  clearTimeout(timeout);
  console.log(JSON.stringify({status:failed?'failed':'passed',phase,failed,mockRequests,requestsBlocked,errors,pixels,evidence:data}));
  if(failed)process.exitCode=1;
});
