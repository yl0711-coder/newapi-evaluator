const state = {
  inventory: [], channels: [], candidates: [], baselines: [], baselineIds: {}, schedules: [], runs: [], reportGroups: [],
  maxConcurrentProbes: 2, timetableMaxConcurrentProbes: 8, timetable: {modeltrace_times: [], nerfed_times: []}, timetableDefaults: null, previewGeneration: 0,
  reportView: "overview", reportDemo: false, reportData: null, reportGeneration: 0, realReportFilters: null,
};
const $ = (selector) => document.querySelector(selector);
const $$ = (selector) => [...document.querySelectorAll(selector)];

function text(tag, value, className = "") {
  const node = document.createElement(tag);
  node.textContent = value;
  if (className) node.className = className;
  return node;
}

function publicChannelLabel(channel = {}) {
  return Workbench.label({
    ...channel,
    id: channel.registry_channel_id ?? channel.id,
    name: channel.name ?? channel.channel_name,
    multiplier: channel.multiplier ?? channel.channel_multiplier,
  });
}

function multiplierGroupLabel(group = {}) {
  return group.group_label || `${group.group_family || group.scope || "未标注家族"} · ${Number(group.group_multiplier ?? group.multiplier ?? 1).toFixed(2).replace(/\.00$/, "")}x`;
}

function toast(message) {
  const node = $("#toast");
  node.textContent = message;
  node.classList.add("show");
  setTimeout(() => node.classList.remove("show"), 2200);
}

async function api(path, options = {}) {
  const response = await fetch(`.${path}`, {
    ...options,
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
  });
  if (!response.ok) {
    let detail = `请求失败（${response.status}）`;
    try {
      const value = (await response.json()).detail;
      detail = Array.isArray(value) ? value.map((item) => item.msg).join("；") : value || detail;
    } catch {}
    throw new Error(detail);
  }
  return response.json();
}

function formatDate(value) {
  if (!value) return "-";
  return new Intl.DateTimeFormat("zh-CN", { dateStyle: "medium", timeStyle: "medium" }).format(new Date(value * 1000));
}

function percent(value) { return Number.isFinite(value) ? `${(value * 100).toFixed(1)}%` : "-"; }

async function loadHealth() {
  try {
    const data = await api("/api/health");
    const okay = data.status === "ok";
    const configuredLimit = Number(data.scheduler.max_concurrent_probes);
    if (Number.isInteger(configuredLimit) && configuredLimit > 0) {
      state.maxConcurrentProbes = configuredLimit;
      $("#probe-concurrency-hint").textContent = `实际请求全局最多同时执行 ${configuredLimit} 个`;
    }
    $("#health-card").classList.toggle("bad", !okay);
    $("#health-label").textContent = okay ? "服务正常" : "服务降级";
    const scheduledFanout = Number(data.scheduled_integrity_executor?.timetable_max_concurrent_probes);
    if (Number.isInteger(scheduledFanout) && scheduledFanout > 0) state.timetableMaxConcurrentProbes = scheduledFanout;
    const fanoutText = Number.isInteger(scheduledFanout) ? ` · 定时倍率分组最多 ${scheduledFanout} 并发` : "";
    $("#health-detail").textContent = `${data.scheduler.active_runs} 个任务运行中 · 普通请求最多 ${state.maxConcurrentProbes} 并发${fanoutText}`;
    const scheduled = data.scheduled_integrity_executor ?? data.layered_executor;
    const fanout = Number(scheduled?.timetable_max_concurrent_probes);
    $("#layered-executor-status").textContent = scheduled?.enabled && scheduled?.running
      ? `定时采样已启用；能力题按倍率分组并发，最多同时 ${Number.isInteger(fanout) ? fanout : "-"} 个目标，暂停计划即可停止。`
      : "定时采样服务未运行；请检查服务状态，已保存的计划时刻不会自动补采。";
  } catch {
    $("#health-card").classList.add("bad");
    $("#health-label").textContent = "无法连接";
    $("#health-detail").textContent = "请检查服务状态";
    $("#layered-executor-status").textContent = "无法获取定时采样状态；请检查服务连接。";
  }
}

async function loadChannels() {
  state.channels = (await api("/api/channels")).channels;
  renderChannels();
}

async function loadInventory() {
  state.inventory = (await api("/api/channel-inventory")).inventory;
  const root = $("#inventory-list");
  if (!state.inventory.length) {
    root.replaceChildren(text("p", "资料库还没有渠道记录。", "empty"));
    return;
  }
  root.replaceChildren(...state.inventory.map((item) => {
    const card = text("article", "", "panel");
    card.append(text("h3", item.name));
    card.append(text("p", `${item.scope || "未分类"} · ${Number(item.multiplier).toFixed(2).replace(/\.00$/, "")}x`));
    card.append(text("p", `${item.base_url} · ${item.key_masked}`));
    return card;
  }));
}

function renderChannels() {
  const root = $("#channel-list");
  if (!state.channels.length) {
    root.replaceChildren(text("p", "还没有渠道，先添加一个需要巡检的模型端点。", "empty"));
    return;
  }
  root.replaceChildren(...state.channels.map((channel) => {
    const card = text("article", "", "panel");
    card.append(text("h3", channel.name));
    card.append(text("p", `${channel.model} · ${channel.protocol} · ${channel.enabled ? "已启用" : "已停用"}`));
    card.append(text("p", `${channel.base_url} · ${channel.key_masked}`));
    const actions = text("div", "", "actions");
    actions.append(action("编辑", () => openChannel(channel)));
    actions.append(action("删除", () => deleteChannel(channel), true));
    card.append(actions);
    return card;
  }));
}

function action(label, handler, danger = false) {
  const button = text("button", label, `text-button${danger ? " danger" : ""}`);
  button.type = "button";
  button.addEventListener("click", handler);
  return button;
}

async function openChannel(channel = null) {
  $("#channel-form").reset();
  $("#channel-id").value = channel?.id || "";
  $("#channel-title").textContent = channel ? "编辑渠道" : "新增渠道";
  $("#channel-name").value = channel?.name || "";
  $("#channel-model").value = channel?.model || "";
  $("#channel-protocol").value = channel?.protocol || "openai";
  $("#channel-enabled").checked = channel ? Boolean(channel.enabled) : true;
  await Workbench.picker($("#channel-registry"), channel?.registry_channel_id);
  $("#channel-error").textContent = "";
  $("#channel-dialog").showModal();
}

async function saveChannel(event) {
  event.preventDefault();
  const payload = {
    id: Number($("#channel-id").value) || null,
    name: $("#channel-name").value.trim(),
    registry_channel_id: Number($("#channel-registry").value),
    model: $("#channel-model").value.trim(),
    protocol: $("#channel-protocol").value,
    enabled: $("#channel-enabled").checked,
  };
  try {
    await api("/api/channels", { method: "POST", body: JSON.stringify(payload) });
    $("#channel-dialog").close();
    await Promise.all([loadChannels(), loadSchedules()]);
    toast("渠道已保存");
  } catch (error) { $("#channel-error").textContent = error.message; }
}

async function deleteChannel(channel) {
  if (!confirm(`删除渠道“${channel.name}”？历史记录会保留。`)) return;
  await api(`/api/channels/${channel.id}`, { method: "DELETE" });
  await Promise.all([loadChannels(), loadSchedules()]);
}

async function loadSchedules() {
  state.schedules = (await api("/api/schedules")).schedules;
  renderSchedules();
}

function renderSchedules() {
  const root = $("#schedule-list");
  if (!state.schedules.length) {
    root.replaceChildren(text("p", "还没有计划。创建后会按时区自动执行并保存历史。", "empty"));
    return;
  }
  root.replaceChildren(...state.schedules.map((schedule) => {
    const card = text("article", "", "panel");
    card.append(text("h3", schedule.name));
    if (schedule.plan_version === "layered-integrity-v3") {
      const c = schedule.layered_config, groupIds = c.group_ids || c.registry_channel_ids || [], n = groupIds.length;
      const targetCount = Object.keys(c.target_bindings || {}).length || n;
      const total = targetCount * 2 * c.modeltrace_times.length;
      const groupLabels = groupIds.map(id => {
        const meta = c.group_meta?.[String(id)] || {};
        const candidate = state.candidates.find(item => (item.registry_group_id || item.registry_channel_id) === id);
        const label = meta.group_label || candidate?.group_label || `${meta.family || candidate?.group_family || "未标注家族"} · ${Number(meta.multiplier ?? candidate?.group_multiplier ?? 1).toFixed(2).replace(/\.00$/, "")}x`;
        const families = meta.families || candidate?.group_families || [];
        return families.length ? `${label}（${families.join("、")}）` : label;
      });
      card.append(text("p", `每天 · ${n} 个倍率分组 · 能力题双轨同轮采样 · ${c.modeltrace_times.length} 个采样时刻`));
      if (groupLabels.length) card.append(text("p", `分组：${groupLabels.join("、")}`));
      card.append(text("p", `${schedule.timezone} · 首次 ${total} 次 · 倍率分组最多 ${state.timetableMaxConcurrentProbes} 并发 · 断联最多再重试三次 · 用户报告仅展示结论`));
    } else if (schedule.plan_version === "layered-integrity-v1") {
      const config = schedule.layered_config;
      const n = config.registry_channel_ids.length;
      card.append(text("p", `分层 v1 · ${n} 渠道 · 工作日 ${n * 7 + 195} / 非工作日 ${n * 7} 次上限 · Canary 192 独立能力项 · 无每日费用上限`));
      card.append(text("p", `探活 ${config.health_model}/${config.health_protocol} · 指纹 Astra 与 Sol · 未校准 · metadata 缺证`));
      card.append(text("p", `${schedule.timezone} · 分层请求在途最多 1 · 零补采 · 新报告不发送通知`));
    } else {
      const reportDelay = Number(schedule.notification_delay_seconds || 0) / 60;
      card.append(text("p", `${schedule.daily_times} · ${schedule.timezone} · ${schedule.rounds} 轮 · 请求全局最多 ${state.maxConcurrentProbes} 并发 · 开始后 ${reportDelay} 分钟发报告`));
      const speedRule = schedule.speed_threshold_mode === "adaptive"
        ? `P95 > 历史中位数 × ${schedule.speed_slow_ratio}（${schedule.speed_baseline_min_runs} 批后生效）`
        : schedule.speed_threshold_mode === "off" ? "不判定速度" : `P95 ≤ ${schedule.max_p95_ms} ms`;
      card.append(text("p", `成功率 ≥ ${percent(schedule.min_success_rate)} · 超时率 ≤ ${percent(schedule.max_timeout_rate)} · ${speedRule}`));
    }
    const names = schedule.channel_ids.map((id) => publicChannelLabel(state.channels.find((item) => item.id === id) || {id}));
    card.append(text("p", `渠道：${names.join("、")} · ${schedule.enabled ? "已启用" : "已停用"}`));
    const actions = text("div", "", "actions");
    actions.append(action("立即运行", () => runNow(schedule)));
    actions.append(action("编辑", () => openSchedule(schedule)));
    actions.append(action("删除", () => deleteSchedule(schedule), true));
    card.append(actions);
    return card;
  }));
}

function renderLegacyPicker(selected = []) {
  const root = $("#channel-picker");
  root.replaceChildren(...state.channels.map((channel) => {
    const label = text("label", "");
    const input = document.createElement("input");
    input.type = "checkbox";
    input.value = channel.id;
    input.checked = selected.includes(channel.id);
    label.append(input, document.createTextNode(`${publicChannelLabel(channel)} · ${channel.model}`));
    return label;
  }));
}

function renderChannelPicker(selected = [], registrySelected = [], targetSelected = []) {
  const version = $("#schedule-pack").value;
  const v2 = version === "layered-integrity-v3", layered = v2;
  $("#timetable-fields").hidden = !v2;
  for (const id of ["times","rounds","interval","notify-delay","concurrency","success","timeout","break","speed-mode","baseline-runs","slow-ratio","p95"]) $(`#schedule-${id}`).closest("label").hidden = layered;
  if (!layered) { renderLegacyPicker(selected); return; }
  const root = $("#channel-picker");
  state.selectedTargetKeys = new Set(targetSelected);
  const selectedKeys = state.selectedTargetKeys;
  const sourceGroups = new Map();
  for (const candidate of state.candidates) {
    const source = candidate.source_channel_name || candidate.name || "未命名渠道";
    if (!sourceGroups.has(source)) sourceGroups.set(source, []);
    sourceGroups.get(source).push(candidate);
  }
  root.replaceChildren(...[...sourceGroups.entries()].sort(([a], [b]) => a.localeCompare(b)).map(([source, candidates]) => {
    const sourcePanel = text("section", "", "panel channel-source-group");
    sourcePanel.append(text("h3", `上游渠道 · ${source}`));
    for (const channel of candidates.sort((a, b) => multiplierGroupLabel(a).localeCompare(multiplierGroupLabel(b)))) {
      const row = text("article", "", "channel-group-row");
      const label = text("label", "");
      const input = document.createElement("input"); input.type = "checkbox";
      const groupId = Number(channel.registry_group_id || channel.registry_channel_id);
      input.dataset.registry = groupId;
      input.dataset.group = "true";
      input.setAttribute("aria-label", `选择倍率分组 ${multiplierGroupLabel(channel)}`);
      const reason = !channel.enabled ? "registry_disabled" : channel.credential_status !== "available" ? `credential_${channel.credential_status}` : "";
      const targets = channel.models.filter(item => item.eligible);
      const eligible = !reason && targets.length > 0;
      input.checked = selectedKeys.size > 0 ? [...selectedKeys].some(key => key.startsWith(`${groupId}:`)) : registrySelected.includes(groupId);
      input.disabled = !eligible;
      label.append(input, document.createTextNode(`${multiplierGroupLabel(channel)} · ${channel.status} · 凭据 ${channel.credential_status} · ${channel.discovery_status}`));
      row.append(label);
      if (channel.group_families?.length) row.append(text("small", `所属家族：${channel.group_families.join("、")}`, "muted"));
      input.addEventListener("change", () => {
        renderUnifiedModelPicker();
        updateTimetablePreview();
      });
      if (!eligible) row.append(text("p", `不可执行：${reason || channel.models.filter(m => ["gpt-6-astra","gpt-6.1-sol"].includes(m.catalog_model)).map(m => m.reason).filter(Boolean).join(" / ") || "模型未登记"}；请核对公共渠道的已上线状态、启用、凭据及模型/协议映射`, "form-error"));
      sourcePanel.append(row);
    }
    return sourcePanel;
  }));
  if (!state.candidates.length) root.append(text("p", "公共库暂无候选渠道。先在公共渠道页新增，再刷新。"));
  renderUnifiedModelPicker();
  updateTimetablePreview();
}

function renderUnifiedModelPicker() {
  const root = $("#channel-picker");
  root.querySelector(".unified-model-picker")?.remove();
  const selectedGroups = new Set($$("#channel-picker input[data-group]:checked").map(input => Number(input.dataset.registry)));
  const families = new Map();
  for (const group of state.candidates) {
    const groupId = group.registry_group_id || group.registry_channel_id;
    if (!selectedGroups.has(groupId)) continue;
    const groupFamilies = group.group_families || group.models.map(model => model.family || model.catalog_model).filter(Boolean);
    for (const item of group.models.filter(model => model.eligible && groupFamilies.includes(model.family || model.catalog_model))) {
      const family = item.family || item.catalog_model || "未标注家族";
      if (!families.has(family)) families.set(family, new Map());
      families.get(family).set(`${item.model}:${item.protocol}`, item);
    }
  }
  const fieldset = text("fieldset", "", "panel unified-model-picker");
  fieldset.append(text("legend", "家族代表模型（自动选择）"));
  if (!families.size) {
    fieldset.append(text("p", "先选择倍率分组，再为每个模型家族选择一个统一模型。", "muted"));
    root.append(fieldset);
    return;
  }
  for (const [family, options] of [...families].sort(([a], [b]) => a.localeCompare(b))) {
    const label = text("label", "");
    label.append(document.createTextNode(`${family} 家族`));
    const select = document.createElement("select");
    select.dataset.family = family;
    const values = [...options.values()];
    let selected = state.timetableModels?.[family];
    if (!selected) {
      selected = values.find(item => [...state.selectedTargetKeys || []].some(key => key.endsWith(`:${item.model}:${item.protocol}`)));
    }
    if (!selected || !values.some(item => item.model === selected.model && item.protocol === selected.protocol)) selected = values[0];
    select.replaceChildren(...values.map(item => new Option(`${item.label || item.model} · ${item.model} / ${item.protocol}`, JSON.stringify(item))));
    select.value = JSON.stringify(selected);
    state.timetableModels = {...(state.timetableModels || {}), [family]: selected};
    select.addEventListener("change", () => {
      state.timetableModels[family] = JSON.parse(select.value);
      updateTimetablePreview();
    });
    label.append(select);
    fieldset.append(label);
  }
  root.append(fieldset);
}

function renderLayeredRun(root, run) {
  const summary = run.summary || {};
  root.append(text("p", `计划 ${summary.plan_version || "layered-integrity-v1"} · planned ${summary.planned ?? "-"} · attempted ${summary.attempted ?? 0} · valid ${summary.valid ?? 0} · invalid ${summary.invalid ?? 0} · unknown ${summary.unknown ?? 0} · skipped/not_run ${summary.not_run ?? 0}`));
  root.append(text("p", "普通 API 未校准；metadata 缺证；能力仅覆盖轮转 Astra。探活成功只覆盖所测模型/协议。"));
  root.append(text("p", `费用为配置价格估算，日账本：${JSON.stringify(summary.daily_usage || {})}`));
  const controls = text("div", "", "actions");
  if (["pending","running"].includes(run.status)) controls.append(action("取消", async () => { await api(`/api/runs/${run.id}/cancel`, {method:"POST"}); await showRun(run.id); }));
  if (["cancelled","incomplete","failed"].includes(run.status)) controls.append(action("安全恢复", async () => { try { await api(`/api/runs/${run.id}/resume`, {method:"POST"}); await showRun(run.id); } catch (error) { toast(error.message); } }));
  root.append(controls);
  for (const slot of run.slots || []) {
    const card = text("article", "", "panel"); const evidence = slot.summary || {}, score = evidence.score || {};
    const group = state.candidates.find((item) => (item.registry_group_id || item.registry_channel_id) === slot.registry_channel_id);
    card.append(text("h3", `${slot.slot} · ${multiplierGroupLabel(group || {group_family: slot.group_family, group_multiplier: slot.group_multiplier})} · 上游 ${slot.source_channel_name || group?.source_channel_name || group?.name || "未知"} · ${slot.model}/${slot.protocol}`));
    card.append(text("p", `费用估算 USD ${evidence.fees?.estimated_usd ?? "unknown"} · reasoning 用量见导出；不设每日金额上限`));
    const methodLabel = {modeltrace: "糖果题", nerfed: "算法策略题", canary: "Canary", health: "探活"}[slot.method] || slot.method;
    const planned = evidence.planned ?? (slot.method === "canary" ? 192 : 1);
    card.append(text("p", `${methodLabel} · ${slot.status}${slot.reason ? " · " + slot.reason : ""} · 计划 ${planned} · 尝试 ${evidence.attempted ?? 0} · 有效 ${evidence.valid ?? 0} · 无效 ${evidence.invalid ?? 0} · unknown ${evidence.unknown ?? 0} · not_run ${evidence.not_run ?? "未测"}`));
    if (slot.method === "canary") {
      card.append(text("p", `当前成绩 ${percent(score.score)}（${score.correct ?? 0}/${score.total ?? 192}）· ${score.status || "incomplete"} · baseline ${evidence.baseline_id ?? "未选定，能力未评估"}`));
      if (score.comparison) card.append(text("p", JSON.stringify(score.comparison)));
      if (slot.status === "completed" && evidence.attempted === 192) card.append(action("显式锁定可信 baseline", async () => {
        const label = prompt("为这份完整同条件结果填写 baseline 名称（不会自动提升当前结果）", `Run ${run.id}`);
        if (!label) return;
        try { const result = await api("/api/baselines", {method:"POST", body:JSON.stringify({slot_key:slot.slot_key,label})}); toast(`baseline #${result.id} 已锁定；编辑计划可显式选择`); } catch (error) { toast(error.message); }
      }));
    } else if (score.strategy_id?.startsWith("ability-")) {
      const correct = score.correct ?? Object.values(score.outcomes || {}).filter(Boolean).length;
      card.append(text("p", `能力题成绩 ${correct}/${planned} · ${score.status || "incomplete"} · baseline ${evidence.baseline_id ?? "未选定"}`));
      if (score.comparison) card.append(text("p", JSON.stringify(score.comparison)));
    } else if (score.source_verdict) card.append(text("p", `行为线索 ${score.source_verdict} · ${score.prediction || "证据不足"} · calibration unvalidated`));
    if (evidence.review_suggestion) card.append(text("p", `${evidence.incident_id} · ${evidence.review_suggestion}`));
    if (slot.registry_channel_id && slot.method !== "health") {
      for (const strategy of ["hlwy","kbf"]) {
        const link = text("a", `人工 ${strategy.toUpperCase()} 复核`);
        link.href = "/integrity/?" + new URLSearchParams({source_ref:`stability-run:${run.id}`, strategy, registry_channel_id:slot.registry_channel_id, model:slot.model, protocol:slot.protocol}); card.append(link, document.createTextNode(" "));
      }
    }
    root.append(card);
  }
}

function timetableGridTimes() { return Array.from({length: 144}, (_, i) => `${String(Math.floor(i / 6)).padStart(2, "0")}:${String(i % 6 * 10).padStart(2, "0")}`); }
function selectedTimetableTargets() {
  const result = [];
  for (const input of $$("#channel-picker input[data-group]:checked")) {
    const groupId = Number(input.dataset.registry);
    const group = state.candidates.find(item => (item.registry_group_id || item.registry_channel_id) === groupId);
    if (!group) continue;
    const families = new Set(group.group_families || group.models.filter(item => item.eligible).map(item => item.family || item.catalog_model || "未标注家族"));
    for (const family of families) {
      const entry = state.timetableModels?.[family];
      if (entry && group.models.some(item => item.eligible && item.model === entry.model && item.protocol === entry.protocol)) {
        result.push({registry_group_id: groupId, model_family: family, model: entry.model, protocol: entry.protocol, model_id: entry.model_id});
      }
    }
  }
  return result;
}
function renderTimetable() {
  const times = timetableGridTimes(), table = $("#timetable-grid");
  const head = document.createElement("thead"), header = document.createElement("tr");
  ["小时", ":00", ":10", ":20", ":30", ":40", ":50"].forEach(v => header.append(text("th", v))); head.append(header);
  const body = document.createElement("tbody");
  for (let hour = 0; hour < 24; hour++) {
    const row = document.createElement("tr"); row.append(text("th", String(hour).padStart(2, "0")));
    for (const clock of times.slice(hour * 6, hour * 6 + 6)) {
      const cell = document.createElement("td");
      for (const method of ["modeltrace"]) {
        const label = text("label", ""), input = document.createElement("input");
        input.type = "checkbox"; input.dataset.method = method; input.dataset.clock = clock;
        input.checked = state.timetable[method + "_times"].includes(clock);
        input.setAttribute("aria-label", `能力题双轨 ${clock}`);
        input.addEventListener("change", () => {
          const key = method + "_times", selected = new Set(state.timetable[key]);
          input.checked ? selected.add(clock) : selected.delete(clock);
          state.timetable.modeltrace_times = [...selected].sort(); state.timetable.nerfed_times = [...state.timetable.modeltrace_times]; updateTimetablePreview();
        });
        label.append(input, document.createTextNode("能力题")); cell.append(label, document.createElement("br"));
      }
      row.append(cell);
    }
    body.append(row);
  }
  table.replaceChildren(head, body);
  const tools = $("#timetable-tools"); tools.replaceChildren();
  for (const method of ["modeltrace"]) {
    const group = document.createElement("fieldset"); group.append(text("legend", "能力题双轨同步采样时刻"));
    const actions = text("div", "", "actions");
    const select = chosen => {state.timetable = {modeltrace_times: [...chosen], nerfed_times: [...chosen]}; renderTimetable(); updateTimetablePreview();};
    actions.append(action("全选", () => select([...times])), action("清空", () => select([])), action("恢复默认", () => select([...state.timetableDefaults.modeltrace_times])), action("仅整点", () => select(times.filter((_, i) => i % 6 === 0))));
    const start = document.createElement("select"), end = document.createElement("select");
    for (const clock of times) {start.add(new Option(clock, clock)); end.add(new Option(clock, clock));}
    start.value = "09:00"; end.value = "18:00";
    start.setAttribute("aria-label", `${method} 范围开始`); end.setAttribute("aria-label", `${method} 范围结束`);
    actions.append(start, end, action("加入范围", () => select([...new Set([...state.timetable[method + "_times"], ...times.filter(t => start.value <= end.value ? t >= start.value && t <= end.value : t >= start.value || t <= end.value)])].sort())));
    group.append(actions); tools.append(group);
  }
}
async function updateTimetablePreview() {
  if ($("#schedule-pack").value !== "layered-integrity-v3") return;
  const targets = selectedTimetableTargets(), generation = ++state.previewGeneration;
  if (!targets.length) {$("#timetable-preview").textContent = "选择渠道后显示每日请求量。"; return;}
  try {
    const p = await api("/api/timetable/preview", {method: "POST", body: JSON.stringify({name: "计划预览", daily_times: "00:00", timezone: $("#schedule-timezone").value, targets, plan_version: "layered-integrity-v3", layered_config: state.timetable})});
    if (generation !== state.previewGeneration) return;
    $("#timetable-preview").textContent = `${p.date} · ${p.channels} 个倍率分组 · ${p.targets} 个统一模型目标 · 每轮糖果题、算法策略题各 1 题 · 最多 ${state.timetableMaxConcurrentProbes} 个倍率分组并发 · 首次 ${p.initial_requests} 次，含断联重试最多 ${p.max_requests} 次${p.max_requests === 0 ? " · 未安排采样" : ""}`;
  } catch (error) {if (generation === state.previewGeneration) $("#timetable-preview").textContent = error.message;}
}
function reportMultiplier(item) {
  const legacy = item.canary || Object.hasOwn(item.method_multipliers || {}, "canary");
  const labels = {canary: "Canary", modeltrace: legacy ? "ModelTrace" : "糖果题", nerfed: "算法策略题", "nerfed-api": "Nerfed API"};
  const multipliers = Object.entries(item.method_multipliers || {}).sort(([a], [b]) => a.localeCompare(b));
  const fmt = value => value == null ? "未记录" : `${value}x`;
  const values = multipliers.map(([, value]) => value);
  if (new Set(values).size > 1) return multipliers.map(([method, value]) => `${labels[method] || method}: ${fmt(value)}`).join(" / ");
  return fmt(item.channel_multiplier ?? values[0]);
}
function reportMultiplierEvidence(item) {
  const basis = item.multiplier_basis || "用户配置的渠道倍率标记，未验证实际扣费";
  return text("small", `倍率 ${reportMultiplier(item)} · ${basis}`, "muted");
}
function appendCanaryReport(node, item, synthetic, allowBaseline = true) {
  node.append(text("p", item.canary.label));
  const paired = item.canary.score?.comparison?.overall;
  if (paired && item.canary.baseline_id && item.canary.score.status !== "invalid_comparison" && Number.isFinite(paired.baseline_accuracy) && Number.isFinite(paired.accuracy_loss)) {
    const loss = paired.accuracy_loss * 100;
    node.append(text("p", `基线 ${Math.round(paired.baseline_accuracy * 192)}/192 · ${loss >= 0 ? "下降" : "提高"} ${Math.abs(loss).toFixed(1)} 个百分点`));
  }
  if (allowBaseline && !synthetic && item.canary.status === "completed" && item.canary.attempted === 192 && item.canary.request_errors === 0) node.append(action("显式锁定可信 baseline", async () => {
    const label = prompt("为完整同条件结果填写可信 baseline 名称", `Run ${item.run_id}`); if (!label) return;
    try {const result = await api("/api/baselines", {method: "POST", body: JSON.stringify({slot_key: item.canary.slot_key, label})}); toast(`baseline #${result.id} 已锁定`);} catch(error) {toast(error.message);}
  }));
}
function reportEvidence(item, synthetic, period = false) {
  const details = document.createElement("details");
  details.append(text("summary", period ? "实际采样时段 / 证据" : "技术指标"));
  if (period) details.append(text("p", item.sampling_period), text("small", `${item.timezone} · ${item.channel_name} · ${synthetic ? "演示" : "Run"} ${item.run_id}`));
  details.append(text("pre", JSON.stringify({canary: item.canary, modeltrace: item.modeltrace, calibration_status: item.calibration_status, ...(synthetic ? {synthetic: true} : {})}, null, 2)));
  return details;
}
function recordIdentity(item) {return `${item.run_id}:${item.scheduled_at_utc}:${item.registry_channel_id}:${item.model || ""}:${item.protocol || ""}`;}
function renderTimetableOverview(root, data) {
  const channels = new Map(), times = new Map();
  for (const item of data.rows) {
    const groupId = item.registry_group_id || item.registry_channel_id;
    if (!channels.has(groupId)) channels.set(groupId, new Set());
    channels.get(groupId).add((item.source_channel_name || item.channel_name || "") + " · " + (item.group_label || `${item.group_family || "未标注家族"} · ${item.group_multiplier ?? item.channel_multiplier ?? "?"}x`));
    const key = `${item.date}:${item.timezone}:${item.scheduled_at_utc}`;
    if (!times.has(key)) times.set(key, {item, cells: new Map()});
    const cells = times.get(key).cells;
    if (!cells.has(groupId)) cells.set(groupId, []);
    cells.get(groupId).push(item);
  }
  const ids = [...channels.keys()].sort((a, b) => a - b), scroll = text("div", "", "local-scroll");
  const table = document.createElement("table"); table.className = "detail-table timetable-overview";
  table.style.minWidth = `${185 + ids.length * 260}px`;
  const head = document.createElement("thead"), h = document.createElement("tr"); h.append(text("th", "计划时刻（时区）"));
  for (const id of ids) h.append(text("th", [...channels.get(id)].join(" / ")));
  head.append(h); const body = document.createElement("tbody");
  for (const {item, cells} of [...times.values()].sort((a, b) => a.item.scheduled_at_utc - b.item.scheduled_at_utc || a.item.timezone.localeCompare(b.item.timezone))) {
    const tr = document.createElement("tr"), time = document.createElement("th"); time.scope = "row";
    const [date, clock] = item.scheduled_at.split("T");
    time.append(text("p", clock || item.scheduled_at), text("small", date), text("small", item.timezone)); tr.append(time);
    for (const id of ids) {
        const td = document.createElement("td"), records = cells.get(id) || [];
      if (!records.length) td.append(text("p", "无符合筛选的采样记录", "muted"));
      for (const record of records) {
        const cell = text("article", "", `timetable-cell state-${record.state}`); cell.dataset.record = recordIdentity(record);
        cell.append(text("strong", record.conclusion?.label || record.status), reportMultiplierEvidence(record));
        if (record.canary) cell.append(reportEvidence(record, data.synthetic, true));
        td.append(cell);
      }
      tr.append(td);
    }
    body.append(tr);
  }
  table.append(head, body); scroll.append(table); root.append(scroll);
}
function renderTimetableReport(root, data, run = null, view = "detail") {
  if (run) {
    const controls = text("div", "", "actions");
    if (["pending", "running"].includes(run.status)) controls.append(action("取消", async () => {await api(`/api/runs/${run.id}/cancel`, {method: "POST"}); await showRun(run.id);}));
    if (["cancelled", "incomplete", "failed"].includes(run.status)) controls.append(action("安全恢复", async () => {try {await api(`/api/runs/${run.id}/resume`, {method: "POST"}); await showRun(run.id);} catch(error) {toast(error.message);}}));
    root.append(controls);
  }
  if (data.empty_plans.length) root.append(text("p", "零时段计划：未安排采样，0 次请求。"));
  if (!data.rows.length) {root.append(text("p", "没有符合筛选的采样记录。", "empty")); return;}
  if (view === "overview") {renderTimetableOverview(root, data); return;}
  const scroll = text("div", "", "local-scroll"), table = document.createElement("table"); table.className = "detail-table";
  const head = document.createElement("thead"), h = document.createElement("tr");
  ["计划时刻（时区）", "渠道", "结论"].forEach(v => h.append(text("th", v))); head.append(h);
  const body = document.createElement("tbody");
  for (const item of data.rows) {
    const row = document.createElement("tr"); row.dataset.channel = item.registry_channel_id; row.dataset.record = recordIdentity(item);
    const time = document.createElement("td"); time.append(text("p", item.scheduled_at), text("p", item.sampling_period), text("small", `${item.timezone} · ${data.synthetic ? "演示" : "Run"} ${item.run_id}`));
    const channel = text("td", `${item.group_family || "未标注家族"} · ${item.group_multiplier ?? item.channel_multiplier ?? "?"}x · 上游 ${item.source_channel_name || item.channel_name || "未知"}`);
    channel.append(text("small", `${item.family || "未标注家族"} · ${item.model_label || item.model || "未知模型"} · ${item.model || "未知模型"}/${item.protocol || "未知协议"}`));
    channel.append(reportMultiplierEvidence(item));
    const decision = text("td", item.conclusion?.label || item.status);
    if (item.modeltrace?.question_result || item.nerfed?.question_result) {
      for (const [title, result] of [["糖果题", item.modeltrace], ["算法策略题", item.nerfed]]) {
        if (result) decision.append(text("p", title + " · " + result.label));
      }
    }
    if (item.round_card_status) {
      const delivery = {pending:"待发送",sending:"发送中",sent:"已送达",disabled:"未发送",failed_or_unconfirmed:"失败或送达未确认"};
      decision.append(text("small", "飞书轮报 · " + delivery[item.round_card_status]));
    }
    if (item.canary) {
      appendCanaryReport(decision, item, data.synthetic);
      decision.append(text("p", item.modeltrace.label), reportEvidence(item, data.synthetic));
    }
    row.append(time, channel, decision); body.append(row);
  }
  table.append(head, body); scroll.append(table); root.append(scroll);
}
function renderCurrentTimetableReport() {
  if (!state.reportData) return;
  const data = state.reportData;
  $("#report-counts").textContent = `${data.synthetic ? "合成演示 · " : ""}共 ${data.total} 行，显示 ${data.displayed} 行 · ${Object.entries(data.counts).map(([k, v]) => `${k} ${v}`).join(" / ")}${data.truncated ? " · 已达查询上限，请缩小日期/渠道范围" : ""}`;
  const root = $("#timetable-report"); root.replaceChildren(); renderTimetableReport(root, data, null, state.reportView);
  for (const button of $$("[data-report-view]")) button.setAttribute("aria-pressed", String(button.dataset.reportView === state.reportView));
}
async function loadTimetableReport(choices = false) {
  const generation = ++state.reportGeneration, demo = state.reportDemo;
  const params = new URLSearchParams({date: $("#report-date").value});
  if (!params.get("date")) return;
  const demoData = demo ? window.timetableDemoReport() : null;
  if (choices) {
    const all = demoData || await api(`/api/timetable/report?${params}`), channels = new Map();
    if (generation !== state.reportGeneration) return;
    all.rows.forEach(r => channels.set(r.registry_channel_id, {name: r.channel_name, multiplier: r.channel_multiplier}));
    const selected = $("#report-channel").value;
    $("#report-channel").replaceChildren(new Option("全部渠道", ""), ...[...channels].map(([id, channel]) => new Option(publicChannelLabel({...channel, id}), id)));
    $("#report-channel").value = channels.has(Number(selected)) ? selected : "";
  }
  if ($("#report-channel").value) params.set("channel_id", $("#report-channel").value);
  if ($("#report-anomalies").checked) params.set("anomalies_only", "true");
  let data;
  if (demo) {
    const rows = demoData.rows.filter(r => r.date === params.get("date") && (!params.has("channel_id") || r.registry_channel_id === Number(params.get("channel_id"))));
    const counts = {}; rows.forEach(r => counts[r.status] = (counts[r.status] || 0) + 1);
    const visible = params.has("anomalies_only") ? rows.filter(r => r.anomaly) : rows;
    data = {...demoData, rows: visible, total: rows.length, displayed: visible.length, counts};
  } else data = await api(`/api/timetable/report?${params}`);
  if (generation !== state.reportGeneration) return;
  state.reportData = data; renderCurrentTimetableReport();
}
async function toggleReportDemo() {
  if (!state.reportDemo) {
    state.realReportFilters = {date: $("#report-date").value, channel: $("#report-channel").value,
      channelLabel: $("#report-channel").selectedOptions[0]?.textContent, anomalies: $("#report-anomalies").checked};
    state.reportDemo = true; $("#report-date").value = "2026-10-08"; $("#report-channel").value = ""; $("#report-anomalies").checked = false;
  } else {
    state.reportDemo = false;
    $("#report-date").value = state.realReportFilters.date; $("#report-anomalies").checked = state.realReportFilters.anomalies;
    $("#report-channel").replaceChildren(new Option("全部渠道", ""));
    if (state.realReportFilters.channel) $("#report-channel").append(new Option(state.realReportFilters.channelLabel || `渠道 #${state.realReportFilters.channel}`, state.realReportFilters.channel));
    $("#report-channel").value = state.realReportFilters.channel;
  }
  state.reportGeneration++; state.reportData = null;
  $("#report-counts").textContent = "";
  $("#timetable-report").replaceChildren(text("p", state.reportDemo ? "正在加载合成演示…" : "正在加载真实报告…", "empty"));
  $("#report-demo-note").hidden = !state.reportDemo;
  $("#summary-stats").hidden = state.reportDemo; $("#run-list").hidden = state.reportDemo;
  $("#report-demo").textContent = state.reportDemo ? "返回真实报告" : "查看演示";
  $("#timetable-report-title").textContent = state.reportDemo ? "渠道采样报告 · 合成演示" : "渠道采样报告";
  try {await loadTimetableReport(true);} catch (error) {
    if (!state.reportData) {
      $("#report-counts").textContent = "报告加载失败";
      $("#timetable-report").replaceChildren(text("p", "报告加载失败，请刷新重试。", "empty"));
    }
    throw error;
  }
}

async function openSchedule(schedule = null) {
  $("#schedule-form").reset();
  $("#schedule-id").value = schedule?.id || "";
  $("#schedule-title").textContent = schedule ? "编辑计划" : "新增计划";
  $("#schedule-name").value = schedule?.name || "";
  $("#schedule-times").value = schedule?.daily_times || "10:30,14:00,18:00";
  $("#schedule-timezone").value = schedule?.timezone || "Asia/Shanghai";
  $("#schedule-rounds").value = schedule?.rounds ?? 3;
  $("#schedule-interval").value = schedule?.round_interval_seconds ?? 15;
  $("#schedule-notify-delay").value = Number(schedule?.notification_delay_seconds || 0) / 60;
  $("#schedule-concurrency").value = schedule?.max_concurrency ?? 3;
  $("#schedule-success").value = schedule?.min_success_rate ?? 0.95;
  $("#schedule-timeout").value = schedule?.max_timeout_rate ?? 0.05;
  $("#schedule-break").value = schedule?.max_stream_break_rate ?? 0;
  $("#schedule-speed-mode").value = schedule?.speed_threshold_mode || "adaptive";
  $("#schedule-baseline-runs").value = schedule?.speed_baseline_min_runs ?? 5;
  $("#schedule-slow-ratio").value = schedule?.speed_slow_ratio ?? 1.5;
  $("#schedule-p95").value = schedule?.max_p95_ms ?? 30000;
  $("#schedule-enabled").checked = schedule ? Boolean(schedule.enabled) : true;
  const [candidateData, baselineData, metaData] = await Promise.all([api("/api/candidates"), api("/api/baselines"), api("/api/meta")]);
  state.candidates = candidateData.candidates; state.baselines = baselineData.baselines;
  state.timetableDefaults = metaData.timetable_defaults;
  $("#schedule-pack").value = schedule?.plan_version || "layered-integrity-v3";
  const config = schedule?.layered_config || {};
  state.baselineIds = {...(config.baseline_ids ?? {})};
  state.timetable = {modeltrace_times: [...(config.modeltrace_times ?? state.timetableDefaults.modeltrace_times)], nerfed_times: [...(config.nerfed_times ?? config.modeltrace_times ?? state.timetableDefaults.nerfed_times)]};
  state.timetableModels = {};
  for (const key of Object.keys(config.target_bindings || {})) {
    const decoded = key.split(":");
    if (decoded.length < 3) continue;
    const model = decoded.slice(1, -1).join(":");
    const protocol = decoded.at(-1);
    const candidate = state.candidates.flatMap(group => group.models || []).find(item => item.model === model && item.protocol === protocol);
    const family = candidate?.family || candidate?.catalog_model;
    if (family && candidate) state.timetableModels[family] = candidate;
  }
  renderTimetable();
  const targetSelected = Object.keys(config.target_bindings || {});
  const selectedGroups = config.group_ids || config.registry_channel_ids || [];
  renderChannelPicker(schedule?.channel_ids || [], selectedGroups, targetSelected);
  $("#schedule-error").textContent = "";
  $("#schedule-dialog").showModal();
}

async function saveSchedule(event) {
  event.preventDefault();
  const payload = {
    id: Number($("#schedule-id").value) || null,
    name: $("#schedule-name").value.trim(),
    daily_times: $("#schedule-times").value.trim(),
    timezone: $("#schedule-timezone").value.trim(),
    channel_ids: $$("#channel-picker input:checked").map((item) => Number(item.value)),
    rounds: Number($("#schedule-rounds").value),
    round_interval_seconds: Number($("#schedule-interval").value),
    notification_delay_seconds: Math.round(Number($("#schedule-notify-delay").value) * 60),
    max_concurrency: Number($("#schedule-concurrency").value),
    min_success_rate: Number($("#schedule-success").value),
    max_timeout_rate: Number($("#schedule-timeout").value),
    max_stream_break_rate: Number($("#schedule-break").value),
    speed_threshold_mode: $("#schedule-speed-mode").value,
    speed_baseline_min_runs: Number($("#schedule-baseline-runs").value),
    speed_slow_ratio: Number($("#schedule-slow-ratio").value),
    max_p95_ms: Number($("#schedule-p95").value),
    enabled: $("#schedule-enabled").checked,
  };
  payload.plan_version = $("#schedule-pack").value;
  if (payload.plan_version === "layered-integrity-v3") {
    payload.channel_ids = [];
    payload.daily_times = "00:00";
    payload.targets = selectedTimetableTargets();
    payload.layered_config = {...state.timetable, reasoning_effort: "low"};
  }
  const submit = $("#schedule-form button[type=submit]"); submit.disabled = true;
  try {
    await api("/api/schedules", { method: "POST", body: JSON.stringify(payload) });
    $("#schedule-dialog").close();
    await Promise.all([loadSchedules(), loadRuns(), loadTimetableReport(true)]);
    toast("计划已保存");
  } catch (error) { $("#schedule-error").textContent = error.message; } finally { submit.disabled = false; }
}

async function runNow(schedule) {
  try {
    const data = await api(`/api/schedules/${schedule.id}/run`, { method: "POST" });
    toast(`任务 #${data.run_id} 已排队${data.scope ? "，执行当日时刻与依赖，不额外补量" : ""}`);
    document.querySelector('[data-view="overview"]').click();
    await loadRuns();
  } catch (error) { toast(error.message); }
}

async function deleteSchedule(schedule) {
  if (!confirm(`删除计划“${schedule.name}”？历史记录会保留。`)) return;
  await api(`/api/schedules/${schedule.id}`, { method: "DELETE" });
  await loadSchedules();
}

async function loadRuns() {
  state.runs = (await api("/api/runs")).runs;
  renderRuns();
}

function runBadge(run) {
  if (run.summary?.empty_plan) return ["未安排", ""];
  if (["layered-integrity-v2", "layered-integrity-v3"].includes(run.snapshot?.plan_version) || ["timetable-v2", "timetable-v3"].includes(run.source)) return [run.status === "running" ? "采样中" : run.status === "completed" ? "已完成采样" : "未完成 / 未测", run.status === "running" ? "running" : run.status === "completed" ? "" : "fail"];
  if (["pending", "running"].includes(run.status)) return [run.status === "pending" ? "等待" : "运行中", "running"];
  if (run.status !== "completed" || run.summary?.verdict === "fail") return ["异常", "fail"];
  return ["通过", ""];
}

function renderRuns() {
  const root = $("#run-list");
  const completedRuns = state.runs.filter((item) => item.status === "completed");
  const passed = completedRuns.filter((item) => item.summary?.verdict === "pass").length;
  const latest = completedRuns[0]?.summary || {};
  const stats = [
    ["运行总数", state.runs.length],
    ["通过批次", passed],
    ["最近成功率", percent(latest.pass_rate)],
    ["最近 P95", Number.isFinite(latest.p95_latency_ms) ? `${latest.p95_latency_ms} ms` : "-"],
  ];
  $("#summary-stats").replaceChildren(...stats.map(([label, value]) => {
    const node = text("div", "", "stat"); node.append(text("small", label), text("strong", String(value))); return node;
  }));
  if (!state.runs.length) { root.replaceChildren(text("p", "还没有运行记录。", "empty")); return; }
  root.replaceChildren(...state.runs.map((run) => {
    const [label, style] = runBadge(run);
    const node = text("article", "", "record");
    const title = text("div", ""); title.append(text("h3", run.schedule_name), text("p", `${run.source === "manual" ? "手动" : "定时"} · ${formatDate(run.scheduled_for)}`));
    const rates = text("div", ""); rates.append(text("p", "成功率"), text("strong", percent(run.summary?.pass_rate)));
    const latency = text("div", ""); latency.append(text("p", "P95"), text("strong", Number.isFinite(run.summary?.p95_latency_ms) ? `${run.summary.p95_latency_ms} ms` : "-"));
    const end = text("div", ""); end.append(text("span", label, `badge ${style}`), action("查看", () => showRun(run.id)));
    node.append(title, rates, latency, end);
    return node;
  }));
}

async function showRun(id) {
  const run = await api(`/api/runs/${id}`);
  const root = $("#run-detail");
  const summary = run.summary || {};
  root.replaceChildren(text("p", `${run.schedule_name} · ${formatDate(run.scheduled_for)} · ${run.status}`));
  const exportLink = text("a", "导出 JSON"); exportLink.href = `./api/runs/${id}/export`; root.append(exportLink);
  if (["layered-integrity-v2", "layered-integrity-v3"].includes(run.snapshot?.plan_version)) {
    renderTimetableReport(root, run.table_report, run);
    $("#run-dialog").showModal(); return;
  }
  if (run.snapshot?.plan_version === "layered-integrity-v1") {
    renderLayeredRun(root, run); $("#run-dialog").showModal(); return;
  }
  if (summary.reasons?.length) root.append(text("p", `结论：${summary.reasons.join("、")}`, "form-error"));
  const table = document.createElement("table"); table.className = "detail-table";
  const head = document.createElement("thead"); const headRow = document.createElement("tr");
  ["渠道", "轮", "测试", "状态", "耗时", "首包", "模型证据", "Usage"].forEach((item) => headRow.append(text("th", item))); head.append(headRow);
  const body = document.createElement("tbody");
  for (const item of run.results) {
    const row = document.createElement("tr");
    const actualModel = item.actual_model || "-";
    const modelEvidence = item.model_mismatch ? `不一致：${actualModel}` : actualModel;
    [item.channel_name, item.round_number, item.probe_id, item.status, item.latency_ms == null ? "-" : `${item.latency_ms} ms`, item.ttft_ms == null ? "-" : `${item.ttft_ms} ms`, modelEvidence, item.usage_complete ? "完整" : "缺失"].forEach((value) => row.append(text("td", String(value))));
    body.append(row);
  }
  table.append(head, body); root.append(table); $("#run-dialog").showModal();
}

async function loadFeishu() {
  const data = await api("/api/settings/feishu");
  $("#feishu-state").textContent = data.configured ? "已配置。留空保存可清除。" : "未配置时，测试结果只保存在本地。";
}

async function loadReportGroups() {
  state.reportGroups = (await api("/api/settings/report-groups")).groups;
  const root = $("#report-group-list");
  if (!state.reportGroups.length) {
    root.replaceChildren(text("p", "还没有报告分组。", "empty"));
    return;
  }
  root.replaceChildren(...state.reportGroups.map((group) => {
    const card = text("article", "", "panel");
    card.append(text("h3", `${group.family} · ${group.label}`));
    card.append(text("p", group.always_normal
      ? "免测 · 固定显示正常"
      : `公共渠道：${group.registry_channel_ids.map((id) => publicChannelLabel(state.candidates.find((item) => item.registry_channel_id === id) || state.channels.find((item) => item.registry_channel_id === id) || {id})).join("、")}`));
    return card;
  }));
}

async function saveFeishu(event) {
  event.preventDefault();
  try {
    await api("/api/settings/feishu", { method: "PUT", body: JSON.stringify({ webhook: $("#feishu-webhook").value.trim() }) });
    $("#feishu-webhook").value = ""; await loadFeishu(); toast("通知设置已保存");
  } catch (error) { toast(error.message); }
}

async function boot() {
  $$(".tab").forEach((button) => button.addEventListener("click", () => {
    $$(".tab").forEach((item) => item.classList.toggle("active", item === button));
    $$(".view").forEach((view) => view.classList.toggle("active", view.id === `view-${button.dataset.view}`));
  }));
  $$('[data-close]').forEach((button) => button.addEventListener("click", () => $(`#${button.dataset.close}`).close()));
  $("#new-channel").addEventListener("click", () => openChannel());
  $("#new-schedule").addEventListener("click", () => openSchedule().catch(error => toast(error.message)));
  $("#schedule-pack").addEventListener("change", () => renderChannelPicker());
  $("#schedule-timezone").addEventListener("change", updateTimetablePreview);
  $("#report-date").value = new Intl.DateTimeFormat("en-CA", {timeZone: "Asia/Shanghai", year: "numeric", month: "2-digit", day: "2-digit"}).format(new Date());
  $("#report-date").addEventListener("change", () => loadTimetableReport(true).catch(error => toast(error.message)));
  for (const id of ["report-channel", "report-anomalies"]) $(`#${id}`).addEventListener("change", () => loadTimetableReport().catch(error => toast(error.message)));
  for (const button of $$("[data-report-view]")) button.addEventListener("click", () => {state.reportView = button.dataset.reportView; renderCurrentTimetableReport();});
  $("#report-demo").addEventListener("click", () => toggleReportDemo().catch(error => toast(error.message)));
  $("#channel-form").addEventListener("submit", saveChannel);
  $("#schedule-form").addEventListener("submit", saveSchedule);
  $("#refresh-runs").addEventListener("click", () => state.reportDemo ? loadTimetableReport(true) : Promise.all([loadRuns(), loadTimetableReport(true)]));
  $("#feishu-form").addEventListener("submit", saveFeishu);
  $("#test-feishu").addEventListener("click", async () => { try { await api("/api/settings/feishu/test", { method: "POST" }); toast("测试通知已发送"); } catch (error) { toast(error.message); } });
  await loadHealth();
  await Promise.all([loadInventory(), loadChannels()]);
  await Promise.all([loadSchedules(), loadRuns(), loadFeishu(), loadReportGroups(), loadTimetableReport(true)]);
  const reportId = new URLSearchParams(location.search).get("run");
  if (reportId && /^\d+$/.test(reportId)) await showRun(Number(reportId));
  setInterval(() => { if (!state.reportDemo) {loadHealth(); loadRuns(); loadTimetableReport();} }, 10000);
}

boot().catch((error) => toast(error.message));
