/* Persist only pending job numbers in this tab. Every paid action still needs a fresh confirmation. */
window.RecheckOffer = (() => {
  const $ = id => document.getElementById(id);
  const modal = $('recheck-offer'), storage = 'eval.pendingRechecks';
  let available = false, current, busy = false, selected, pending = new Set();
  try { pending = new Set(JSON.parse(sessionStorage.getItem(storage) || '[]').filter(Number.isSafeInteger)); } catch {}
  function persist() {
    try { sessionStorage.setItem(storage, JSON.stringify([...pending].slice(-100))); } catch {}
  }
  const api = (id, op, body) => Workbench.api('/api/fullblood/admissions/' + id + '/' + op,
    body ? {method:'POST',body:JSON.stringify(body)} : {});
  const links = new Map();
  function eligible(job) {
    return available && job?.state === 'succeeded' && job.single_side !== 'reference' &&
      job.report && !job.report_removed;
  }
  function showNotice(task, message) {
    if (selected?.id === task && eligible(selected)) $('recheck-link').textContent = message;
  }
  function link(task, id) {
    links.set(task, id);
    if (links.size > 100) links.delete(links.keys().next().value);
    if (selected?.id !== task || !eligible(selected)) return;
    const a = Workbench.node('a','查看绘图复测 #' + id);
    a.href = '/fullblood/#recheck=' + id;
    $('recheck-link').replaceChildren(a);
  }
  function select(job) {
    const changed = selected?.id !== job?.id;
    const valid = eligible(job);
    if (changed || !valid) $('recheck-link').replaceChildren();
    selected = job;
    $('ask-recheck').hidden = !valid;
    if (job?.report_removed) links.delete(job.id);
    if (valid && links.has(job.id) && !$('recheck-link').firstChild) link(job.id, links.get(job.id));
  }
  async function ask(id, automatic = false) {
    if (!available || busy || modal.open || current) return;
    busy = true;
    try {
      const offer = await api(id,'offer');
      pending.delete(id); persist();
      if (offer.task_id !== id) throw new Error('复测任务编号不一致，请刷新。');
      if (offer.existing) return link(id, offer.existing);
      if (offer.drawing_max_output_tokens !== 32768) throw new Error('复测预算已变化，请更新页面后再确认。');
      if (!automatic && (selected?.id !== id || !eligible(selected))) return;
      current = offer;
      $('recheck-target').textContent = '任务 #' + id + ' · ' + offer.model + ' · ' + offer.protocol +
        (offer.registry_id ? ' · 公共渠道 #' + offer.registry_id : ' · 临时密钥仅保留到复测结束，服务重启需补原 Key');
      $('recheck-trace').textContent = offer.trace_requests
        ? '先用 ModelTrace v6 采集 3 份指纹样本，每份最多 2048 个输出 Token。断线或超时每份最多重试 ' +
          offer.trace_retries + ' 次。严格判定偏离时停止绘图，证据不足继续绘图。指纹无法认证身份。'
        : 'ModelTrace v6 暂未收录该型号或协议，仅复测两道绘图题。';
      $('recheck-cost').textContent = '常规 ' + offer.requests + ' 次请求，最多 ' + offer.max_requests +
        ' 次、' + offer.max_output_limit + ' 个输出 Token。每次请求都可能计费。';
      $('recheck-delivery').textContent = {none:'飞书未就绪。确认后只在满血检测页查看，不发送通知。',
        app:'飞书将发送摘要和核验卡片，指定审核人可直接审核。',
        webhook:'飞书将发送摘要，打开卡片链接登录工作台核验。'}[offer.delivery];
      $('recheck-secret').hidden = !offer.needs_credentials;
      $('recheck-key').value = '';
      $('recheck-error').textContent = '';
      $('recheck-accept').checked = false;
      $('schedule-recheck').disabled = true;
      modal.showModal();
    } catch(e) { showNotice(id, e.message); pending.delete(id); persist(); }
    finally { busy = false; }
  }
  $('ask-recheck').onclick = () => { if (selected) ask(selected.id); };
  $('recheck-accept').onchange = e => { $('schedule-recheck').disabled = !e.target.checked || busy; };
  modal.oncancel = e => { if (busy) e.preventDefault(); };
  modal.onclose = () => {
    $('recheck-key').value = '';
    const task = current?.task_id;
    if (task) api(task,'decline',{}).catch(() => {
      showNotice(task, '未确认释放，临时 Key 最多保留 30 分钟。');
    });
    current = null;
  };
  $('skip-recheck').onclick = () => { if (!busy) modal.close(); };
  $('schedule-recheck').onclick = async () => {
    if (!current || busy || !$('recheck-accept').checked) return;
    const key = $('recheck-key').value;
    if (current.needs_credentials && !key) { $('recheck-error').textContent = '请补充原 Key'; return; }
    $('recheck-key').value = '';
    busy = $('schedule-recheck').disabled = true;
    try {
      const item = await api(current.task_id,'recheck',{fingerprint:current.fingerprint,confirm_live:true,
        drawing_max_output_tokens:current.drawing_max_output_tokens,
        confirm_local:current.delivery === 'none',...(key ? {api_key:key} : {})});
      if (item.task_id !== current.task_id) throw new Error('预约结果与任务不一致，请刷新核对。');
      link(item.task_id, item.id);
      current = null;
      modal.close();
    } catch(e) {
      $('recheck-error').textContent = e.message;
      $('recheck-accept').checked = false;
    } finally { busy = false; }
  };
  Workbench.api('/api/platform').then(data => {
    available = data.features.some(f => f.id === 'fullblood');
    $('offer-option').hidden = !available;
    select(selected);
  }).catch(() => {});
  return {select, remember(id) { pending.add(id); persist(); }, check(jobs) {
    if (!available || modal.open || busy) return;
    for (const job of jobs) {
      if (!pending.has(job.id)) continue;
      if (job.state === 'succeeded') { ask(job.id, true); break; }
      if (['cancelled','failed'].includes(job.state)) { pending.delete(job.id); persist(); }
    }
  }};
})();
