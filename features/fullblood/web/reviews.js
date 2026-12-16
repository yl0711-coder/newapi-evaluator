/* Separate one-shot follow-ups and long-lived, credential-free extension records. */
(() => {
  const $ = id => document.getElementById(id);
  const el = (tag,text,cls) => Workbench.node(tag,text,cls);
  const api = (path,data) => Workbench.api('/api/fullblood/'+path,
    data ? {method:'POST',body:JSON.stringify(data)} : {});
  const stamp = epoch => epoch ? new Date((epoch + 28800)*1000).toISOString().slice(0,16).replace('T',' ') : '—';
  const labels = {
    match:'行为相符',mismatch:'指纹偏离，已停图',unsupported:'未收录，无法判定',sampling:'采样中',inconclusive:'无法判定',
    not_sent:'未发送',invalid_sample:'样本格式或数量不符', valid:'有效', low_confidence:'未达到严格判据',scoring_error:'评分不可用',
    insufficient_samples:'独立样本不足',deadline:'超出采样窗口',refused:'拒答',incomplete:'未正常结束',truncated:'输出截断',
    empty_response:'空回复',invalid_response:'格式异常',egress_denied:'出站策略拒绝',unsupported_encoding:'不支持的编码',
    response_too_large:'响应过大',upstream_error:'上游错误',unexpected_output:'存在非预期输出',interrupted:'请求中断',
    scheduled:'已预约', waiting_credentials:'待补原 Key', running:'进行中', queued:'排队中', generated:'已生成，待核画质',
    review:'待核验', generation_failed:'生成失败', network_error:'网络错误', timeout:'请求超时', error:'请求异常',
    skipped:'未测', expired:'已过期', completed:'已结束', unknown:'结果未确认', target_changed:'连接已变更',
    cancelled:'已取消', pending:'待审核', pass:'通过', concern:'存疑', reject:'不通过', untested:'未测',
    succeeded:'已完成', failed:'失败', not_submitted:'未提交', rejected:'未受理'
  };
  const notices = {sent:'飞书已送达',waiting:'待复测结束',pending:'待发飞书',sending:'飞书发送中',
    disabled:'未发通知',unknown:'飞书发送结果未确认',failed:'飞书投递失败',destination_changed:'通知配置已变化，未发送'};
  const label = value => labels[value] || '—';
  const reason = value => labels[value] || (/^http_\d{3}$/.test(value) ? value.replace(/^http_/,'HTTP ') : '未确认');
  function traceSection(mt) {
    const panel = el('section','','trace-panel');
    panel.dataset.verdict = mt.state;
    panel.append(el('strong','ModelTrace v6 · ' + label(mt.state)));
    if (!mt.expected) {
      panel.append(el('p','该型号或协议不在指纹库范围内，本次只安排两道绘图题。','hint'));
      return panel;
    }
    const details = el('details');
    details.append(el('summary',mt.expected + (mt.predicted ? ' → ' + mt.predicted : '') +
      ' · 有效样本 ' + mt.valid + '/3 · ' + mt.requests + ' 次请求' + (mt.reason ? ' · ' + reason(mt.reason) : '')));
    for (const [i,sample] of mt.samples.entries()) {
      const attempts = sample.attempts.map(a => (a.sent ? '' : '未发出 · ') + reason(a.status) +
        (a.elapsed_ms == null ? '' : ' ' + (a.elapsed_ms/1000).toFixed(1) + ' 秒'));
      details.append(el('p','样本 ' + (i+1) + ' · ' + (attempts.join(' → ') || label(sample.state)),'hint'));
    }
    details.append(el('p','只对 3 份有效样本做严格判定。行为相似度不能证明模型身份，网络故障不计为偏离。','hint'));
    panel.append(details);
    return panel;
  }
  const button = (text,fn,primary=false) => {
    const control = el('button',text,primary ? '' : 'secondary');
    control.type = 'button';
    control.onclick = fn;
    return control;
  };
  const dialog = $('review-dialog'), root = $('review-body');
  let view = 'patrol', kind = 'summary', pageGeneration = 0, detailGeneration = 0;
  let rows = [], checks = [], busy = false, searchTimer;
  function error(message='') {
    $('review-error').hidden = !message;
    $('review-error').textContent = message;
  }
  function showList() {
    const list = $('check-list');
    list.replaceChildren();
    if (!checks.length) list.append(el('p','还没有复测记录。准入完成后，可在所选任务或扩展中预约。','empty'));
    for (const item of checks) {
      const row = el('article','','check-row');
      const title = el('div');
      title.append(el('strong',item.name + ' · ' + item.model),el('p','复测 #' + item.id + ' · 预约 ' + stamp(item.due),'hint'));
      const result = el('div');
      result.append(el('strong',label(item.state) + (item.review ? ' · ' + label(item.review) : '')),
        el('p',item.results.map(x => x.title + ' ' + label(x.state)).join(' / '),'hint'));
      if (item.trace) result.append(el('p','ModelTrace v6 · ' + label(item.trace.state),'hint'));
      row.append(title,result,el('span',notices[item.notice],'hint'),button('查看核验',() => open(item.id)));
      list.append(row);
    }
  }
  function table() {
    const titles = ['渠道与分组','模型','准入','复测','人工审核','同步'];
    const grid = el('table'), head = el('thead'), line = el('tr'), body = el('tbody');
    for (const title of titles) line.append(el('th',title));
    head.append(line);
    for (const r of rows) {
      const tr = el('tr');
      const cell = (title,note) => {
        const td = el('td');
        td.append(el('span',title));
        if (note) td.append(el('small',note));
        tr.append(td);
        return td;
      };
      cell(r.channel,[r.group_name,r.provider,r.multiplier+'×'].filter(Boolean).join(' · '));
      cell(r.model || '待选模型',r.protocol && r.protocol + ' · ' + r.rounds + ' 轮' + (r.drawings ? ' · 绘图' : ''));
      const admission = cell(label(r.state) + (r.ok != null ? ' · ' + r.ok + '/' + r.planned : ''),stamp(r.tested_at || r.created_at));
      if (r.report_id && !r.report_removed) {
        const link = el('a','报告 #' + r.report_id);
        link.href = '/admission/?report=' + r.report_id;
        admission.append(link);
      } else if (r.report_removed) admission.append(el('small','报告已移除'));
      const retry = cell(label(r.recheck),r.due && stamp(r.due));
      if (r.trace_state) retry.append(el('small','指纹 · ' + label(r.trace_state)));
      if (r.recheck_id && r.recheck_available) retry.append(button('核验 #' + r.recheck_id,() => open(r.recheck_id)));
      else if (r.recheck_id) retry.append(el('small','画作已过期'));
      cell(label(r.review),r.reviewed && r.reviewer + ' · ' + stamp(r.reviewed));
      cell(r.channel_id ? '已同步 #' + r.channel_id : '未同步',r.synced && stamp(r.synced));
      body.append(tr);
    }
    grid.append(head,body);
    $('ledger-table').replaceChildren(rows.length ? grid : el('p','没有符合条件的登记。','empty'));
  }
  async function load(older=false) {
    if (view === 'patrol') return;
    const generation = ++pageGeneration;
    try {
      if (view === 'checks') {
        const data = await api('rechecks' + (older && checks.length ? '?before=' + checks.at(-1).id : ''));
        if (generation !== pageGeneration) return;
        checks = older ? checks.concat(data.items) : data.items;
        $('notice-mode').textContent = {app:'飞书应用卡片 · 仅指定审核人可在卡片上反馈',
          webhook:'飞书群机器人 · 点击卡片进入工作台核验',none:'飞书尚未配置，预约时需确认仅在工作台查看。'}[data.delivery];
        $('more-checks').hidden = data.items.length < 100;
        showList();
      } else {
        const params = new URLSearchParams({kind, q:$('ledger-search').value.trim(), scope:$('ledger-filter').value});
        if (older && rows.length) params.set('before',rows.at(-1).row_id);
        const data = await api('ledger?' + params);
        if (generation !== pageGeneration) return;
        rows = older ? rows.concat(data.rows) : data.rows;
        const c = data.counts;
        $('ledger-status').textContent = data.configured
          ? '独立多维表 · 已写入 ' + (c.sent||0) + ' 行 · 待写入 ' + ((c.pending||0)+(c.sending||0)) +
            ' 行 · 写入异常 ' + (c.failed||0) + ' 行 · 需核对目标 ' + (c.unbound||0) + ' 行'
          : '当前仅在 Eval 记录。独立多维表未配置，不会写入旧表。';
        $('more-records').hidden = data.rows.length < 100;
        table();
      }
      error();
    } catch(e) { if (generation === pageGeneration) error(e.message); }
  }

  function select(next) {
    ++pageGeneration;
    view = next;
    error();
    for (const b of document.querySelectorAll('[data-view]')) {
      const active = next === b.dataset.view;
      b.setAttribute('aria-pressed',String(active));
      $(b.dataset.view).hidden = !active;
    }
    load();
  }
  function open(id) {
    if (location.hash === '#recheck=' + id) show(id);
    else location.hash = 'recheck=' + id;
  }
  function route() {
    const match = location.hash.match(/^#recheck=([1-9]\d{0,17})$/);
    if (match) {
      select('checks');
      show(match[1]);
    } else {
      if (dialog.open) dialog.close();
      select(['#checks','#records'].includes(location.hash) ? location.hash.slice(1) : 'patrol');
    }
  }
  async function show(id) {
    const generation = ++detailGeneration;
    if (!dialog.open) dialog.showModal();
    $('review-title').textContent = '复测 #' + id;
    $('review-failure').textContent = '';
    root.textContent = '读取中…';
    const path = 'rechecks/' + id;
    async function act(op,data={}) {
      if (busy || generation !== detailGeneration) return;
      busy = true;
      try {
        await api(path + '/' + op,data);
        if (generation === detailGeneration) { await show(id); load(); }
      } catch (e) { if (generation === detailGeneration) $('review-failure').textContent = e.message; }
      finally { busy = false; }
    }
    try {
      const item = await api(path);
      if (!dialog.open || generation !== detailGeneration) return;
      $('review-title').textContent = item.name + ' · ' + item.model;
      root.replaceChildren(el('strong','复测 #' + id + ' · ' + label(item.state) + ' · ' + notices[item.notice]),
        el('p','准入 #' + item.task_id + ' · ' + item.protocol + ' · 预约 ' + stamp(item.due) +
          ' · 北京时间。超出 ' + item.window_seconds/60 + ' 分钟窗口不再发起请求。','hint'));
      if (item.trace) root.append(traceSection(item.trace));
      const gallery = el('div','','gallery');
      for (const part of item.results) {
        const article = el('article'), ms = part.elapsed_ms == null ? '' : ' · ' + (part.elapsed_ms/1000).toFixed(2) + ' 秒';
        article.append(el('h3',part.title),el('p',label(part.state) + ms + ' · ' + part.attempts + ' 次请求','hint'));
        if (part.reason && part.reason !== '识别到 SVG' && part.reason !== part.state) {
          const message = ['review','generation_failed'].includes(part.state) && /[\u4e00-\u9fff]/.test(part.reason)
            ? part.reason : reason(part.reason);
          article.append(el('p', message, 'hint'));
        }
        if (part.answer) {
          const host = el('div');
          article.append(host);
          DrawingPreview.mount(host,part.answer,id+part.id,part);
        }
        for (const [title,text] of [['原题',part.prompt],['模型原始回答',part.answer || '未收到可见回答']]) {
          const details = el('details');
          details.append(el('summary',title),el('pre',text)); article.append(details);
        }
        gallery.append(article);
      }
      root.append(gallery);
      const actions = el('div','','actions');
      if (!item.finished) {
        if (item.state === 'waiting_credentials') {
          const key = el('input'); key.type='password'; key.autocomplete='off'; key.placeholder='补充原候选 Key';
          key.setAttribute('aria-label',key.placeholder);
          actions.append(key,button('补充原 Key',() => {
            const secret=key.value; key.value='';
            if (secret) act('credentials',{api_key:secret});
          }));
        }
        actions.append(button('刷新记录',() => show(id)),button('取消复测',() => act('cancel')));
      } else if (item.review === 'pending') {
        const canPass = item.results.every(r => ['generated','review'].includes(r.state));
        root.append(el('p',(canPass ? '请核对画作结构、骑乘关系和动画。' : '缺少可核验画作，无法标为通过。') +
          '审核仅记录结果，不会同步或上线。','hint'));
        for (const [verdict,text] of [['pass','审核通过'],['concern','存疑'],['reject','不通过']]) {
          const control = button(text,() => act('review',{verdict}),verdict==='pass');
          control.disabled = verdict==='pass' && !canPass;
          actions.append(control);
        }
      } else if (item.review) {
        root.append(el('p','审核结果 · ' + label(item.review) + ' · ' + item.reviewer + ' · ' + stamp(item.reviewed)));
      }
      root.append(actions);
    } catch(e) { if (generation === detailGeneration) root.textContent=e.message; }
  }
  dialog.onclose = () => {
    ++detailGeneration;
    root.replaceChildren();
    if (location.hash.startsWith('#recheck=')) history.replaceState(null,'','#checks');
  };
  for (const b of document.querySelectorAll('[data-view]')) b.onclick = () => { location.hash = b.dataset.view; };
  for (const b of document.querySelectorAll('[data-kind]')) b.onclick = () => {
    kind = b.dataset.kind;
    for (const choice of document.querySelectorAll('[data-kind]')) choice.setAttribute('aria-pressed',String(choice === b));
    load();
  };
  $('refresh-records').onclick = $('refresh-checks').onclick = $('ledger-filter').onchange = () => load();
  $('more-records').onclick = $('more-checks').onclick = () => load(true);
  $('ledger-search').oninput = () => { clearTimeout(searchTimer); searchTimer = setTimeout(load,200); };
  window.addEventListener('hashchange',route);
  route();
  setInterval(() => {
    if (!dialog.open && !document.hidden && (view==='checks' ? checks : rows).length<=100) load();
  },15000);
})();
