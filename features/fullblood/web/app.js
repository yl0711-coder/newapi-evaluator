(() => {
  const $ = id => document.getElementById(id);
  const el = (tag, text, cls) => Workbench.node(tag, text, cls);
  const api = (path, body) => Workbench.api('/api/fullblood/' + path,
    body ? {method:'POST', body:JSON.stringify(body)} : {});
  const beijing = t => new Date(t * 1000 + 8 * 3600000).toISOString();
  const day = t => beijing(t).slice(0,10), time = t => beijing(t).slice(11,16);
  const stamp = t => day(t) + ' ' + time(t);
  const questions = {'drawing-pelican':'鹈鹕', 'drawing-random':'随机', candy:'糖果'};
  const stateText = {generated:'已识别 SVG', correct:'答对', wrong:'答错', review:'待核', error:'请求异常',
    generation_failed:'生成失败',network_error:'网络错误',timeout:'请求超时',paused:'暂停',
    skipped:'未测', unknown:'结果未确认', queued:'等待中', retry:'等待重试', running:'检测中'};
  const reasonText = {interrupted:'巡查中断', paused:'目标已暂停或变更', target_changed:'渠道连接或模型映射已变更，请重新配置',
    recheck_failed:'复测任务异常', notice_failed:'复测通知异常',
    execution_failed:'执行异常', deadline:'本轮窗口已结束', network_error:'连接失败', timeout:'请求超时',
    invalid_response:'响应格式异常', empty_response:'没有可见回答', upstream_error:'上游返回错误',
    refused:'上游拒答', incomplete:'回答未完整结束', truncated:'输出截断', unexpected_output:'出现非文本调用',
    egress_denied:'出站策略拒绝', response_too_large:'响应超过大小上限', unsupported_encoding:'响应编码不受支持'};
  const issue = new Set(['wrong','review','unknown','error','skipped','generation_failed','timeout','network_error']);
  let data, currentArt = 'drawing-pelican', historyVersion = 0, dialogVersion = 0, configVersion = 0;
  let previous = '', loading = false, plan, submitting = false;
  function button(text, fn, cls='secondary') {
    const b = el('button', text, cls);
    b.type = 'button';
    b.onclick = fn;
    return b;
  }
  function warn(message='') {
    $('error').textContent = message;
    $('error').hidden = !message;
  }
  function explain(sample) {
    const reason = reasonText[sample.reason] || sample.reason.replace(/^http_/, 'HTTP ');
    const title = stateText[sample.state];
    if (sample.state === 'generated' && reason === '识别到 SVG') return title;
    return title + (reason && reason !== title && !title.includes(reason) ? ' · ' + reason : '');
  }
  function count(rows, states) {
    return rows.filter(s => states.includes(s.state)).length;
  }
  function ratio(rows, candy) {
    const hit = count(rows, candy ? ['correct'] : ['generated']);
    const total = hit + count(rows, candy ? ['wrong'] : ['review','generation_failed']);
    return {hit, total, value:total ? Math.round(hit * 100 / total) + '%' : '—'};
  }
  function renderSummary() {
    const rows = data.targets.flatMap(t => t.samples);
    const art = ratio(rows.filter(r => r.question_id !== 'candy'), false);
    const candy = ratio(rows.filter(r => r.question_id === 'candy'), true);
    const active = data.targets.filter(t => t.enabled);
    const stat = (title, value, note) => {
      const item = el('div','','stat');
      item.append(el('small',title),el('strong',value),el('span',note));
      return item;
    };
    $('summary').replaceChildren(
      stat('巡查中',active.length + ' / ' + data.targets.length,new Set(data.targets.map(t => t.channel_id)).size + ' 个渠道 · 按模型计'),
      stat('SVG 识别率',art.value,art.hit + ' / ' + art.total + ' 份绘图回答'),
      stat('糖果末行正确率',candy.value,candy.hit + ' / ' + candy.total + ' 份可判答案'),
      stat('请求异常',count(rows,['error','network_error','timeout']),count(rows,['unknown']) + ' 未确认 · ' + count(rows,['generation_failed']) + ' 生成失败'));
  }
  function identity(sample) {
    return [sample.name,sample.wire_model,sample.protocol].join(' · ');
  }
  const changed = (target,sample) => sample.name !== target.name || sample.protocol !== target.protocol ||
    sample.wire_model !== target.wire_model;
  function matches(target) {
    const term = $('search').value.trim().toLowerCase();
    if (term && ![target.channel_id,target.model,identity(target)].join(' ').toLowerCase().includes(term) &&
        !target.samples.some(s => identity(s).toLowerCase().includes(term))) return false;
    switch ($('filter').value) {
      case 'issue': return target.samples.some(s => issue.has(s.state));
      case 'wrong': return target.samples.some(s => s.state === 'wrong');
      case 'paused': return !target.enabled;
      default: return true;
    }
  }
  function drawTracks(target, times) {
    const root = el('div','','timeline');
    for (const [id,label] of Object.entries(questions)) {
      const samples = target.samples.filter(s => s.question_id === id);
      const byTime = new Map(samples.map(s => [s.slot,s]));
      const track = el('div','','track');
      const blocks = el('div','','blocks');
      blocks.style.setProperty('--slots', times.length);
      for (const slot of times) {
        const sample = byTime.get(slot);
        if (!sample) {
          const gap = el('i');
          gap.title = stamp(slot) + ' · 无记录';
          blocks.append(gap);
          continue;
        }
        const b = button('',() => showSample(sample.id),sample.state);
        b.title = stamp(slot) + ' · ' + label + ' · ' + explain(sample) + ' · ' + identity(sample);
        b.setAttribute('aria-label',b.title);
        b.dataset.sample = sample.id;
        blocks.append(b);
      }
      const result = ratio(samples,id === 'candy');
      const value = el('strong',result.value);
      value.title = (id === 'candy' ? '答对 / 可判' : '识别 / 有回答') + ' ' + result.hit + ' / ' + result.total;
      const head = el('div','','track-label');
      head.append(el('span',label),el('small',result.hit + '/' + result.total));
      track.append(head,blocks,value);
      root.append(track);
    }
    const axis = el('div','','axis');
    for (const i of new Set([0, Math.floor(times.length / 2), times.length - 1])) {
      axis.append(el('span',time(times[i])));
    }
    root.append(axis);
    return root;
  }
  async function thumbnail(host, sample) {
    if (!sample) { host.append(el('span','暂无画作','hint')); return; }
    const box = el('div');
    host.append(box,button(time(sample.slot) + ' · 放大查看',() => showSample(sample.id),'open-art'));
    try {
      const detail = await api('samples/' + sample.id);
      if (!host.isConnected || !box.isConnected) return;
      if (!detail.answer) { box.textContent = explain(detail); return; }
      const figure = DrawingPreview.mount(box,detail.answer,String(detail.id),detail);
      figure.querySelector('img').onclick = () => showSample(detail.id);
    } catch { box.textContent = '预览暂不可用'; }
  }
  function renderTargets() {
    if (!data) return;
    const root = $('channels');
    root.replaceChildren();
    const groups = new Map();
    const begin = Math.ceil(data.start / 1800) * 1800;
    const times = [];
    for (let t=begin; t<=data.end; t+=1800) times.push(t);
    if (!times.length) {
      const empty = el('section','','panel empty');
      empty.append(el('h2','这一天已没有保留的巡查时段'),
        el('p','请改选较新的日期或查看近 24 小时。','hint'));
      root.append(empty);
      return;
    }
    const visible = data.targets.filter(matches);
    if (!visible.length) {
      const empty = el('section','','panel empty');
      if (data.targets.length) empty.append(el('h2','没有符合条件的模型'),el('p','调整渠道名称或检测状态后再查看。','hint'));
      else empty.append(el('h2','还没有巡查计划'),el('p','从公共渠道选择模型，确认后从下一个整点或半点开始巡查。','hint'),
        button('选择渠道和模型',() => openSettings()));
      root.append(empty);
      return;
    }
    for (const target of visible) {
      if (!groups.has(target.channel_id)) {
        const group = el('section','','panel channel');
        const head = el('div','','channel-title');
        head.append(el('h2',target.name),el('small','渠道 #' + target.channel_id));
        group.append(head);
        root.append(group);
        groups.set(target.channel_id,group);
      }
      const row = el('article','','model'), info = el('div','','model-info');
      info.append(el('h3',target.model),el('span',target.protocol === 'responses' ? 'Responses · low' : target.protocol,'protocol'));
      if (target.wire_model !== target.model) info.append(el('p','映射至 ' + target.wire_model,'hint'));
      info.append(el('p',target.enabled ? '下次 ' + stamp(target.next_due) : '已暂停','hint'));
      if (target.samples.some(s => changed(target,s))) {
        info.append(el('p','含旧配置记录，比例按所选时段合计。查看色块可核对当时的渠道和型号。','hint'));
      }
      const last = target.samples.at(-1);
      if (last?.reason === 'target_changed') info.append(el('p','连接已变化，请重新配置','error'));
      info.append(button(target.enabled ? '暂停' : '恢复', e => changeTarget(target,e.currentTarget)));
      const art = el('div','','art');
      row.append(info,drawTracks(target,times),art);
      groups.get(target.channel_id).append(row);
      const sample = target.samples.filter(s => s.question_id === currentArt && ['generated','review'].includes(s.state)).at(-1);
      if (sample && changed(target,sample)) art.append(el('small','当时为 ' + identity(sample),'hint'));
      thumbnail(art,sample);
    }
  }

  async function refresh(force=false) {
    if (!force && (loading || document.hidden)) return;
    loading = true;
    const version = ++historyVersion;
    const date = $('date').value;
    try {
      const result = await api('history' + (date ? '?date=' + encodeURIComponent(date) : ''));
      if (version !== historyVersion) return;
      data = result;
      warn();
      $('date').min = day(Math.ceil((data.now - 7*86400) / 1800) * 1800);
      $('date').max = day(data.now);
      $('rolling').setAttribute('aria-pressed',String(!date));
      $('as-of').textContent = (date || '近 24 小时') + ' · ' + time(data.now) + ' 更新';
      const runner = data.scheduler;
      const active = data.targets.some(t => t.enabled);
      $('scheduler').textContent = !runner.started || data.now - runner.last_tick > 45 ? '调度心跳待确认' :
        runner.last_error ? '最近一轮 · ' + (reasonText[runner.last_error] || '异常') :
        runner.active ? '正在巡查' : active ? '自动巡查已启用' : '自动巡查未启用';
      const signature = JSON.stringify([date,Math.ceil(data.start / 1800),Math.floor(data.end / 1800),data.targets]);
      if (signature !== previous) {
        previous = signature;
        renderSummary();
        renderTargets();
      }
    } catch (e) {
      if (version === historyVersion) {
        warn('读取记录失败，已显示的内容可能过期。' + e.message);
        $('scheduler').textContent = '连接异常';
      }
    } finally { if (version === historyVersion) loading = false; }
  }

  async function showSample(id) {
    const version = ++dialogVersion, dialog = $('detail'), root = $('detail-body');
    $('detail-title').textContent = '检测记录';
    root.textContent = '正在读取记录…';
    if (!dialog.open) dialog.showModal();
    try {
      const sample = await api('samples/' + id);
      if (!dialog.open || version !== dialogVersion) return;
      $('detail-title').textContent = sample.name + ' · ' + questions[sample.question_id];
      const timing = sample.elapsed_ms == null ? '无耗时' : (sample.elapsed_ms / 1000).toFixed(2) + ' 秒';
      root.replaceChildren(el('strong', sample.wire_model + ' · ' + sample.protocol + ' · ' + stamp(sample.slot),'detail-name'),
        el('p',explain(sample) + ' · ' + sample.attempts + ' 次请求 · ' + timing,'hint'));
      if (sample.question_id !== 'candy' && sample.answer) {
        const picture = el('div');
        root.append(picture);
        DrawingPreview.mount(picture,sample.answer,String(sample.id),sample);
      }
      root.append(button('同轮同题对比',() => compare(sample),'secondary compare'));
      for (const [title,value] of [['当时的题目',sample.prompt],['原始回答',sample.answer || '尚未收到可见回答']]) {
        const section = el('details');
        section.open = title === '原始回答' && (sample.question_id === 'candy' || sample.state !== 'generated');
        section.append(el('summary',title),el('pre',value));
        root.append(section);
      }
    } catch(e) { if (version === dialogVersion) root.textContent = e.message; }
  }

  function compare(sample) {
    const root = $('detail-body');
    const version = ++dialogVersion;
    const rows = data.targets.flatMap(t => t.samples.filter(s => s.slot === sample.slot &&
      s.question_id === sample.question_id).map(s => ({target:t,sample:s})));
    // Pair the same model across channels before showing the other models.
    const selected = rows.find(row => row.sample.id === sample.id)?.target.model;
    rows.sort((a,b) => Number(b.target.model===selected)-Number(a.target.model===selected) ||
      a.target.model.localeCompare(b.target.model) || a.target.channel_id-b.target.channel_id);
    $('detail-title').textContent = questions[sample.question_id] + ' · 同题对比';
    const grid = el('div','','gallery');
    const more = button('继续加载',renderPage);
    root.replaceChildren(button('返回记录',() => showSample(sample.id)),el('p',stamp(sample.slot) +
      ' · ' + rows.length + ' 个模型记录。题面相同，随机题各自选取元素。','hint'),grid,more);
    function renderPage() {
      for (const {target,sample:item} of rows.splice(0,8)) {
        const tile = el('article');
        const box = el('div');
        tile.append(el('strong',item.name + ' · ' + target.model),
          el('p',item.wire_model + ' · ' + item.protocol + ' · ' + explain(item),'hint'),box,
          button('查看完整回答',() => showSample(item.id)));
        grid.append(tile);
        if (item.attempts) api('samples/' + item.id).then(detail => {
          if (version !== dialogVersion || !box.isConnected) return;
          if (detail.prompt !== sample.prompt) { box.textContent = '题面已变更，不能直接对比'; return; }
          if (!detail.answer) return;
          if (detail.question_id === 'candy') box.append(el('pre',detail.answer));
          else DrawingPreview.mount(box,detail.answer,String(detail.id),detail);
        }).catch(() => { box.textContent = '无法读取'; });
      }
      more.hidden = !rows.length;
    }
    renderPage();
  }

  function invalidate() {
    ++configVersion;
    plan = null;
    $('confirmation').hidden = true;
    $('confirm').checked = false;
    $('enable').disabled = true;
    $('setup-error').textContent = '';
  }
  function choices(id, items) {
    const root = $(id);
    root.replaceChildren();
    for (const [value,name,checked] of items) {
      const label = el('label','','check');
      const box = el('input');
      box.type = 'checkbox'; box.value = value; box.checked = checked;
      box.onchange = invalidate;
      label.append(box,el('span',name));
      root.append(label);
    }
    if (!items.length) root.append(el('p','没有可用渠道，请先在公共渠道中添加并启用。','hint'));
  }
  async function openSettings() {
    invalidate();
    const version = configVersion;
    if (!$('settings').open) $('settings').showModal();
    $('plan-title').textContent = '配置自动巡查';
    $('options').hidden = false;
    $('preview').disabled = true;
    $('pick-search').value = '';
    $('pick-channels').textContent = '正在读取渠道…';
    $('pick-models').replaceChildren();
    try {
      const meta = await api('meta');
      if (version !== configVersion) return;
      choices('pick-channels',meta.channels.map(c => [c.id,c.name + ' · #' + c.id + (c.status === 'online' ? ' · 上线' : ' · 已记录'),false]));
      choices('pick-models',meta.models.map(m => [m,m,meta.contract.models.includes(m)]));
      $('preview').disabled = false;
    } catch(e) { if (version === configVersion) $('setup-error').textContent = e.message; }
  }
  async function preview(params) {
    invalidate();
    const version = configVersion;
    try {
      const result = await api('preview',params);
      if (version !== configVersion) return;
      const cap = result.targets[0]?.drawing_max_output_tokens;
      if (!Number.isSafeInteger(cap) || cap < 1 || result.targets.some(t => t.drawing_max_output_tokens !== cap))
        throw new Error('绘图预算不一致，请刷新页面后重新预览。');
      plan = {...params, fingerprint:result.fingerprint, drawing_max_output_tokens:cap};
      const review = $('plan-review');
      const list = el('ul');
      for (const t of result.targets) {
        const action = {add:'新增',rebind:'更新绑定',keep:'保持运行',resume:'恢复'}[t.action];
        list.append(el('li',action + ' · ' + t.name + ' #' + t.channel_id + ' · ' + t.wire_model + ' · ' + t.protocol));
      }
      review.replaceChildren(el('strong','所选目标每轮 ' + result.first_requests + ' 次请求，不自动重试'),
        el('p','启用后每天增加 ' + result.additional_per_day + ' 次，所有已启用模型共 ' + result.total_per_day + ' 次。输入及输出均可能计费。'),
        el('p','本次确认的组合每幅图最多 ' + cap +
          ' 个输出 Token，糖果题最多 ' + result.candy_max_output_tokens + ' 个。每组合每天最多 ' +
          result.output_limit_per_target_per_day.toLocaleString('zh-CN') + ' 个输出 Token。'),
        el('p','每幅图最长 ' + result.drawing_timeout_seconds + ' 秒，糖果题最长 ' +
          result.timeout_seconds + ' 秒。窗口内按顺序执行，超窗的题目记为未测。'),
        el('p','预计从 ' + stamp(result.next_due) + ' 开始，每天 48 轮。未选中的计划保持原状。'),list);
      $('confirmation').hidden = false;
      $('confirm').focus();
    } catch(e) { if (version === configVersion) $('setup-error').textContent = e.message; }
  }
  async function changeTarget(target, control) {
    if (!target.enabled) {
      $('plan-title').textContent = '恢复自动巡查';
      $('options').hidden = true;
      $('settings').showModal();
      await preview({channel_ids:[target.channel_id],models:[target.model]});
      return;
    }
    control.disabled = true;
    try {
      await api('targets/' + target.id + '/pause',{revision:target.revision});
      await refresh(true);
    } catch(e) { warn(e.message); } finally { control.disabled = false; }
  }
  $('configure').onclick = $('reload').onclick = openSettings;
  $('pick-search').oninput = e => {
    for (const label of $('pick-channels').querySelectorAll('label'))
      label.hidden = !label.textContent.toLowerCase().includes(e.target.value.trim().toLowerCase());
  };
  $('preview').onclick = () => {
    const selected = id => [...$(id).querySelectorAll('input:checked')].map(e => e.value);
    const channel_ids = selected('pick-channels').map(Number), models = selected('pick-models');
    if (!channel_ids.length || !models.length) { $('setup-error').textContent = '请至少选择一个渠道和一个模型。'; return; }
    preview({channel_ids,models});
  };
  $('confirm').onchange = e => { $('enable').disabled = !e.target.checked || !plan || submitting; };
  $('enable').onclick = async () => {
    if (submitting || !plan || !$('confirm').checked) return;
    submitting = true;
    const version = configVersion;
    $('enable').disabled = true;
    try {
      await api('enable',{...plan,confirm_live:true});
      if (version === configVersion) $('settings').close();
      await refresh(true);
    } catch(e) {
      if (version === configVersion) {
        invalidate();
        $('setup-error').textContent = e.message + ' 请核对当前计划后重新预览。';
      }
    } finally { submitting = false; }
  };
  $('settings').onclose = invalidate;
  $('detail').onclose = () => { ++dialogVersion; $('detail-body').replaceChildren(); };
  for (const b of document.querySelectorAll('[data-close]')) b.onclick = () => b.closest('dialog').close();
  $('search').oninput = $('filter').onchange = renderTargets;
  $('date').onchange = () => refresh(true);
  $('rolling').onclick = () => { $('date').value = ''; refresh(true); };
  for (const b of document.querySelectorAll('[data-art]')) b.onclick = () => {
    currentArt = b.dataset.art;
    for (const item of document.querySelectorAll('[data-art]')) item.setAttribute('aria-pressed',String(item === b));
    renderTargets();
  };
  document.addEventListener('visibilitychange',() => { if (!document.hidden) refresh(); });
  refresh();
  setInterval(refresh,10000);
})();
