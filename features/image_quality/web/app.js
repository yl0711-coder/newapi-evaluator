'use strict';
(() => {
  const $ = selector => document.querySelector(selector);
  const samples = [];
  const protocols = {
    'openai-images': {name:'GPT Images', base:'https://api.openai.com/v1', path:'/v1/images/generations'},
    gemini: {name:'Gemini', base:'https://generativelanguage.googleapis.com/v1beta', path:'/v1beta/models/{model}:generateContent'},
  };
  const errors = {
    timeout_result_unknown: '等待超时，上游处理状态未确认。请先核对渠道用量，再决定是否重试。',
    connection_failed: '连接失败，请检查地址、网络及工作台出站白名单。',
    incomplete_response: '响应传输中断，已接收的数据不足以解析图片。',
    authentication_failed: '接口拒绝鉴权，请检查 Key 和渠道权限。',
    rate_limited: '接口限流，本次没有自动重试。',
    redirect_rejected: '接口返回重定向，已停止请求，请填写最终接口地址。',
    upstream_http_error: '接口返回 HTTP 错误，请结合状态码向渠道方核对。',
    upstream_error: '接口返回了错误对象。',
    invalid_json: '接口返回内容不是有效的 JSON。',
    invalid_response: '接口返回结构不符合生图协议。',
    unexpected_stream_response: '接口返回了流式响应；本次生图请求需要一个完整的 JSON 图片结果。',
    missing_image: '未取得唯一的图片结果，请查看响应证据中的返回字段。',
    image_url_only: '上游只返回图片链接。本次未授权读取，已停止。再次生成可能重复计费。',
    image_url_rejected: '图片链接未通过安全检查。仅允许公网 HTTPS 地址，不接受内网或携带调用凭据的地址。',
    image_download_failed: '上游已返回链接，但读取图片失败。没有重定向或重试。',
    image_download_timeout: '上游已返回链接，读取图片超时。',
    invalid_image: '图片数据无效或不完整。',
    generation_blocked: '上游报告生成被拦截，未取得可用图片。',
    generation_incomplete: '上游未正常结束本次生成，未采用返回的图片。',
    unexpected_image_format: '图片格式与接口声明不符或暂不支持。',
    unsupported_png_features: '图片的位深、色彩参数或动画格式暂不支持，无法保真处理。',
    unsupported_jpeg_features: 'JPEG 使用了暂不支持的色彩模式或配置文件。',
  };
  const limitInputs = {max_edge:'max-edge', max_megapixels:'max-megapixels', max_image_mib:'max-image-mib'};
  const channels = [];
  const workspace = $('#workspace');
  const blankPanel = $('.composer').cloneNode(true);
  const limit = 6;
  let options, nextChannel = 1, nextSample = 1;

  function refresh() {
    const multi = channels.length > 1;
    const running = channels.filter(c => c.controller).length;
    const available = limit - samples.length;
    workspace.classList.toggle('multi', multi);
    workspace.style.setProperty('--columns', [3,5,6].includes(channels.length) ? '3' : '2');
    $('#channel-options').hidden = $('#batch-controls').hidden = !multi;
    $('#add-channel').disabled = !options || channels.length >= limit;
    $('#channel-count').textContent = channels.length + ' / ' + limit + ' 个渠道';
    $('#sample-count').textContent = samples.length + ' / ' + limit;
    $('#empty-state').hidden = samples.length > 0;
    $('#clear').disabled = running > 0 || samples.length === 0;
    const landscape = samples.length > 0 && samples.every(s => s.ratio > 1);
    $('#samples').classList.toggle('landscape',landscape);
    if (landscape) {
      $('#samples').style.setProperty('--frame-ratio',String(Math.min(2.5,...samples.map(s => s.ratio))));
    }
    $('#compare').hidden = samples.filter(s => s.url).length < 2;
    $('#compare').disabled = running > 0;
    $('#generate-all').disabled = running > 0 || available < channels.length;
    $('#generate-all').textContent = '同时生成 ' + channels.length + ' 个样本';
    $('#cancel-all').hidden = !running;
    $('#batch-status').textContent = running ? running + ' 个渠道正在等待结果。停止等待不会撤回已提交的请求。'
      : available < channels.length ? '本轮剩余 ' + available + ' 个位置。请单独生成或导出后清空本轮。'
      : '每个渠道各发送 1 次生图请求，分别计费。结果按渠道顺序排列。';
    for (const channel of channels) {
      const {fields,element,number,controller} = channel;
      element.querySelector('h2').textContent = multi ? '渠道 ' + number + ' · 创建样本' : '创建一个样本';
      element.querySelector('.remove-channel').disabled = Boolean(controller);
      fields.generate.disabled = !options || Boolean(controller) || !available;
      fields.cancel.hidden = !controller;
    }
  }

  function resetConfirmation(fields, clearKey = false) {
    fields['confirm-live'].checked = fields['fetch-image-url'].checked = false;
    if (clearKey) fields['api-key'].value = '';
  }

  function syncPrompt(from) {
    for (const {fields} of channels) {
      if (fields === from || fields.prompt.value === from.prompt.value) continue;
      fields.prompt.value = from.prompt.value;
      resetConfirmation(fields);
    }
  }

  function createChannel(element, copy) {
    const number = nextChannel++;
    element.dataset.channel = number;
    const fields = {};
    for (const node of element.querySelectorAll('[id]')) {
      fields[node.id] = node;
      if (number > 1) node.id = 'channel-' + number + '-' + node.id;
    }
    fields['base-url'].setAttribute('aria-describedby', fields['address-hint'].id);
    element.querySelector('label[for="base-url"]').htmlFor = fields['base-url'].id;
    const form = fields['image-form'], preset = fields['model-preset'], custom = fields.model;
    const drafts = new Map();
    const channel = {fields, form, element, number, controller:null, applyOptions, drafts};
    channels.push(channel);
    let protocol = copy ? copy.form.elements.protocol.value : form.elements.protocol.value;
    form.elements.protocol.value = protocol;
    fields['model-mode'].disabled = true;
    resetConfirmation(fields,true);

    function showModelInput(manual) {
      const hasOptions = preset.options.length > 0;
      manual = manual || !hasOptions;
      preset.hidden = preset.disabled = manual;
      custom.hidden = custom.disabled = !manual;
      fields['model-label'].htmlFor = manual ? custom.id : preset.id;
      fields['model-mode'].hidden = !hasOptions;
      fields['model-mode'].textContent = manual ? '选择预设' : '手动填写';
      custom.placeholder = protocol === 'gemini' ? '输入 Gemini 模型 ID' : '输入 GPT 生图模型 ID';
    }

    function showAddressHint() {
      const exact = fields['exact-url'].checked, api = protocols[protocol];
      fields['base-url'].placeholder = exact ? new URL(api.base).origin + api.path : api.base;
      fields['address-hint'].textContent = exact
        ? (protocol === 'gemini' ? '在路径中用 {model} 代入所选模型，例如 ' + api.path : '请填完整的 POST 地址，路径由你指定。')
        : '可填根地址、版本前缀或完整接口。根地址默认补全 ' + api.path;
    }

    function showProtocol(restoreAddress) {
      const gemini = protocol === 'gemini', saved = drafts.get(protocol);
      fields['gpt-options'].hidden = gemini;
      fields['gemini-options'].hidden = !gemini;
      if (restoreAddress) {
        fields['base-url'].value = saved?.address || '';
        fields['exact-url'].checked = saved?.exact || false;
      }
      showAddressHint();
      if (!options) return;
      preset.replaceChildren(...(options.models[protocol] || []).map(id => new Option(id, id)));
      if (saved?.preset) preset.value = saved.preset;
      custom.value = saved?.custom || '';
      showModelInput(saved?.manual);
    }

    function resetLimits() {
      for (const [key,id] of Object.entries(limitInputs)) {
        fields[id].value = options?.decode_limits?.[key] ?? '';
      }
    }

    function applyOptions() {
      for (const ratio of options.aspect_ratios) fields['aspect-ratio'].append(new Option(ratio, ratio));
      for (const size of options.image_sizes) fields['image-size'].append(new Option(size, size));
      fields['model-mode'].disabled = false;
      showProtocol(false);
      resetLimits();
      if (!preset.options.length) fields['form-error'].textContent = '预设暂时无法加载，请手动填写模型 ID。';
      if (copy) {
        // Only copy comparison conditions. Addresses, keys and consent start empty.
        for (const id of ['model-preset','model','prompt','size','quality','aspect-ratio','image-size',
                          'timeout',...Object.values(limitInputs)]) fields[id].value = copy.fields[id].value;
        showModelInput(!copy.fields.model.hidden);
        copy = null;
      }
    }

    form.addEventListener('input', event => {
      const target = event.target;
      if (target === fields['fetch-image-url']) fields['confirm-live'].checked = false;
      else if (target !== fields['confirm-live']) resetConfirmation(fields,target === fields['base-url']);
      if (target === fields.prompt && $('#sync-prompt').checked) syncPrompt(fields);
    });
    element.querySelector('.protocols').addEventListener('change', event => {
      drafts.set(protocol,{address:fields['base-url'].value, exact:fields['exact-url'].checked,
        preset:preset.value, custom:custom.value, manual:!custom.hidden});
      protocol = event.target.value;
      resetConfirmation(fields,true);
      showProtocol(true);
    });
    fields['model-mode'].addEventListener('click', () => {
      resetConfirmation(fields);
      showModelInput(custom.hidden);
      (custom.hidden ? preset : custom).focus();
    });
    fields['exact-url'].addEventListener('change',showAddressHint);
    fields['official-url'].addEventListener('click', () => {
      resetConfirmation(fields,true);
      fields['base-url'].value = protocols[protocol].base;
      fields['exact-url'].checked = false;
      showAddressHint();
      fields['api-key'].focus();
    });
    fields['reset-limits'].addEventListener('click', () => {resetLimits(); resetConfirmation(fields);});
    fields['decode-settings'].addEventListener('invalid', () => {fields['decode-settings'].open = true;}, true);
    form.addEventListener('submit', event => {
      event.preventDefault();
      if (!fields.generate.disabled && form.reportValidity()) submit(channel);
    });
    fields.cancel.addEventListener('click', () => channel.controller?.abort());
    const remove = element.querySelector('.remove-channel');
    remove.hidden = number === 1;
    remove.setAttribute('aria-label','移除渠道 ' + number);
    remove.addEventListener('click', () => {
      if (channel.controller || number === 1) return;
      resetConfirmation(fields,true);
      drafts.clear();
      channels.splice(channels.indexOf(channel),1);
      element.remove();
      refresh();
      $('#add-channel').focus();
    });
    if (options) applyOptions();
    else showProtocol(false);
    refresh();
    return channel;
  }

  async function start() {
    const first = createChannel($('.composer'));
    try {
      options = await Workbench.api('./api/options');
    } catch {
      options = {models:{},aspect_ratios:[],image_sizes:[]};
    }
    first.applyOptions();
    refresh();
  }

  function explainFailure(report) {
    const {diagnostics:d, settings, error_code:code} = report;
    const limits = settings.decode_limits;
    if (code === 'image_size_limit') {
      const bound = d.exceeded_limit === 'max_edge' ? '长边上限 ' + limits.max_edge + ' 像素'
        : '总像素上限 ' + limits.max_megapixels * 100 + ' 万像素';
      return '原图 ' + d.image_width + ' × ' + d.image_height + ' 超过' + bound + '。可在高清图片设置中调整。';
    }
    if (code === 'image_too_large' || code === 'image_download_too_large') {
      return '原图超过 ' + limits.max_image_mib + ' MiB，可在高清图片设置中调整。';
    }
    if (code === 'response_too_large') {
      return '响应超过 ' + (settings.max_response_bytes / 1048576).toFixed(1) + ' MiB，已停止接收。可调高原图文件上限。';
    }
    return errors[code] || '响应处理失败。';
  }

  function pngBytes(encoded) {
    if (Uint8Array.fromBase64) return Uint8Array.fromBase64(encoded);
    const raw = atob(encoded), bytes = new Uint8Array(raw.length);
    for (let i=0; i<raw.length; i++) bytes[i] = raw.charCodeAt(i);
    return bytes;
  }
  function appendMetric(grid, label, value) {
    const item = Workbench.node('div', '');
    item.append(Workbench.node('small', label), Workbench.node('span', value ?? '未返回'));
    grid.append(item);
  }
  function renderSample(report,sample) {
    const image = report.image;
    const metadata = {...report, channel_number:sample.channel, scores: {prompt_adherence:null, composition:null, detail:null}};
    const evidence = Workbench.node('pre', '');
    if (image) {
      const {b64_json, ...imageMetadata} = image;
      metadata.image = imageMetadata;
    }
    const card = Workbench.node('article', '', 'sample-card');
    card.dataset.sourceChannel = sample.channel;
    if (sample.element.classList.contains('start-row')) card.classList.add('start-row');
    const heading = Workbench.node('h3', '渠道 ' + sample.channel + ' · 样本 ' + String(sample.number).padStart(2, '0'));
    heading.append(Workbench.node('span', protocols[report.settings.protocol].name, 'badge'));
    const caption = Workbench.node('div', '', 'sample-caption');
    const model = Workbench.node('div',report.settings.model,'hint');
    caption.append(heading, model);
    if (image) {
      sample.ratio = image.width/image.height;
      model.append(Workbench.node('span',image.width + ' × ' + image.height,'actual-size'));
      const bytes = pngBytes(image.b64_json);
      const file = new Blob([bytes], {type:'image/png'});
      sample.url = URL.createObjectURL(file);
      const preview = document.createElement('img');
      preview.className = 'sample-image'; preview.src = sample.url;
      preview.alt = '生图质量样本 ' + sample.number;
      const full = Workbench.node('a', '', 'open-image');
      full.href = sample.url;
      full.target = '_blank';
      full.rel = 'noopener noreferrer';
      full.title = '在新标签页查看原尺寸';
      full.append(preview);
      card.append(full);
      if (typeof ImageResampling !== 'undefined') {
        caption.append(ImageResampling.enqueue(file,metadata,evidence));
      } else {
        metadata.resampling = {status:'unavailable',reason:'worker_error'};
        caption.append(Workbench.node('p','插值放大检测未加载，图片仍可下载。','hint'));
      }
    } else {
      card.classList.add('failed');
      card.append(Workbench.node('div', '本次未得到有效图片', 'failure-art'));
    }
    card.append(caption);
    const body = Workbench.node('div', '', 'sample-body');
    if (report.error_code) body.append(Workbench.node('p', explainFailure(report), 'error'));
    const grid = Workbench.node('div', '', 'metric-grid');
    appendMetric(grid, '请求模型', report.settings.model);
    appendMetric(grid, '返回模型（自报）', report.returned_model);
    appendMetric(grid, '服务端总耗时', report.total_seconds == null ? null : report.total_seconds + ' 秒');
    appendMetric(grid, 'HTTP 状态', report.http_status);
    if (report.status !== 'success' && report.diagnostics) {
      const phases = {requesting:'等待上游响应', receiving_body:'接收响应数据', validating_json:'解析图片结果',
        fetching_image:'读取图片链接', processing_image:'校验图片', completed:'已完成'};
      appendMetric(grid, '停止阶段', phases[report.diagnostics.phase] || '未知');
      appendMetric(grid, '已接收数据', (report.diagnostics.received_bytes / 1024).toFixed(1) + ' KiB');
    }
    if (report.image_source) appendMetric(grid, '图片来源', report.image_source);
    if (image) {
      appendMetric(grid, '原图格式', image.upstream_mime_type);
      appendMetric(grid, '实际尺寸', image.width + ' × ' + image.height);
    }
    if (report.diagnostics.media_http_status != null) appendMetric(grid, '图片 HTTP 状态', report.diagnostics.media_http_status);
    if (report.upstream?.size) appendMetric(grid, '上游自报尺寸', report.upstream.size);
    if (report.upstream?.finish_reason) appendMetric(grid, '结束原因', report.upstream.finish_reason);
    if (report.settings.protocol === 'gemini') {
      appendMetric(grid, '请求宽高比', report.settings.aspect_ratio || '模型默认');
      appendMetric(grid, '请求分辨率', report.settings.image_size || '模型默认');
    } else {
      appendMetric(grid, '请求尺寸', report.settings.size);
      appendMetric(grid, '质量参数', report.settings.quality);
    }
    body.append(grid);
    if (report.upstream?.fields.length) {
      body.append(Workbench.node('p', '上游返回字段  ' + report.upstream.fields.join('、'), 'hint'));
    }
    body.append(Workbench.node('p', '连接指纹 ' + report.settings.endpoint_fingerprint.slice(0,12) +
      ' · 请求指纹 ' + report.request_fingerprint.slice(0,12), 'hint'));
    if (report.size_matches === false) body.append(Workbench.node('p', '实际尺寸与请求尺寸不同。', 'error'));
    if (image) {
      const ratings = Workbench.node('div', '', 'ratings');
      for (const [key, name] of [['prompt_adherence','提示词遵循'],['composition','构图'],['detail','细节']]) {
        const label = Workbench.node('label', name);
        const select = document.createElement('select');
        select.setAttribute('aria-label', '样本 ' + sample.number + ' ' + name);
        select.append(new Option('待评', ''));
        for (let score=1; score<=5; score++) select.append(new Option(score + ' 分', String(score)));
        select.addEventListener('change', () => {
          metadata.scores[key] = select.value ? Number(select.value) : null;
          evidence.textContent = JSON.stringify(metadata, null, 2);
        });
        label.append(select); ratings.append(label);
      }
      body.append(ratings, Workbench.node('p', '人工评分从 1 分到 5 分，仅用于比较画面。', 'hint'));
    }
    const details = document.createElement('details');
    evidence.textContent = JSON.stringify(metadata, null, 2);
    details.append(Workbench.node('summary', '响应证据'), evidence);
    body.append(details);
    const actions = Workbench.node('div', '', 'actions');
    if (sample.url) {
      const download = Workbench.node('a', '下载 PNG', 'button secondary');
      download.href = sample.url; download.download = 'image-quality-' + report.sample_id + '.png';
      actions.append(download);
    }
    const exportButton = Workbench.node('button', '导出指标', 'secondary');
    exportButton.type = 'button';
    exportButton.addEventListener('click', () => Workbench.download(metadata, 'image-quality-' + report.sample_id + '.json'));
    actions.append(exportButton); body.append(actions); card.append(body); sample.element.replaceWith(card);
    sample.element = card;
  }
  function readPayload({fields:f,form}) {
    const protocol = form.elements.protocol.value;
    const decode_limits = {};
    for (const [key,id] of Object.entries(limitInputs)) {
      if (f[id].value !== '') decode_limits[key] = Number(f[id].value);
    }
    const payload = {
      base_url:f['base-url'].value.trim(), api_key:f['api-key'].value, prompt:f.prompt.value,
      protocol, url_mode:f['exact-url'].checked ? 'exact' : 'auto', fetch_image_url:f['fetch-image-url'].checked,
      model:f.model.hidden ? f['model-preset'].value : f.model.value.trim(),
      timeout_seconds:Number(f.timeout.value), confirm_live:f['confirm-live'].checked, decode_limits,
    };
    if (protocol === 'gemini') {
      payload.aspect_ratio = f['aspect-ratio'].value || null;
      payload.image_size = f['image-size'].value || null;
    } else {
      payload.size = f.size.value;
      payload.quality = f.quality.value;
    }
    return payload;
  }

  async function submit(channel, startRow = false) {
    if (channel.controller || samples.length >= limit) return;
    const {fields,number} = channel;
    let payload = readPayload(channel);
    if (!payload.confirm_live) return;
    const controller = new AbortController(), started = performance.now();
    channel.controller = controller;
    // Allocate the position synchronously so slower channels keep their place.
    const pending = Workbench.node('article','渠道 ' + number + ' · 正在生成…','pending-sample');
    if (startRow) pending.classList.add('start-row');
    const sample = {number:nextSample++,channel:number,element:pending,url:null};
    samples.push(sample);
    $('#samples').append(pending);
    resetConfirmation(fields,true);
    fields['form-error'].textContent = '';
    const update = () => {
      fields['run-status'].textContent = '正在生成 · 已等待 ' + Math.floor((performance.now()-started)/1000) + ' 秒';
    };
    const timer = setInterval(update,1000);
    update();
    refresh();
    try {
      const request = fetch('./api/generate', {
        method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload), signal:controller.signal,
      });
      payload = null;
      const response = await request;
      const report = await response.json();
      if (!response.ok) {
        const detail = Array.isArray(report.detail) ? report.detail.map(item=>item.msg).join('，') : report.detail;
        throw new Error(detail || '工作台请求失败（' + response.status + '）');
      }
      if (controller.signal.aborted) throw new DOMException('Cancelled','AbortError');
      renderSample(report,sample);
      fields['run-status'].textContent = report.status === 'success' ? '本次生图完成。' : '本次未成功，请查看样本中的诊断信息。';
    } catch (error) {
      if (sample.url) URL.revokeObjectURL(sample.url);
      pending.remove();
      const index = samples.indexOf(sample);
      if (index >= 0) samples.splice(index,1);
      fields['run-status'].textContent = '';
      fields['form-error'].textContent = error.name === 'AbortError'
        ? '已停止本地等待，上游可能继续处理，请核对用量后再重试。'
        : '未完成，' + (error instanceof SyntaxError ? '工作台返回内容不完整。' : error.message);
    } finally {
      payload = null;
      clearInterval(timer);
      channel.controller = null;
      refresh();
    }
  }

  function showImagesOnly(enabled) {
    workspace.classList.toggle('photos-only',enabled);
    $('#compare').setAttribute('aria-pressed',String(enabled));
    $('#compare').textContent = enabled ? '返回详情' : '只看图片';
  }

  function clearSamples() {
    if (typeof ImageResampling !== 'undefined') ImageResampling.clear();
    for (const sample of samples) if (sample.url) URL.revokeObjectURL(sample.url);
    samples.length = 0;
    nextSample = 1;
    $('#samples').replaceChildren();
    showImagesOnly(false);
    refresh();
  }

  $('#add-channel').addEventListener('click', () => {
    if (!options || channels.length >= limit) return;
    showImagesOnly(false);
    const element = blankPanel.cloneNode(true);
    const added = createChannel(element,channels[0]);
    $('#composers').append(element);
    added.fields['base-url'].focus({preventScroll:true});
    element.scrollIntoView({block:'nearest'});
  });
  $('#sync-prompt').addEventListener('change', event => {
    if (event.target.checked) syncPrompt(channels[0].fields);
  });
  $('#generate-all').addEventListener('click', () => {
    if ($('#generate-all').disabled || !channels.every(c => c.form.reportValidity())) return;
    channels.forEach((c,index) => submit(c,index === 0));
    $('.comparison').scrollIntoView({block:'start'});
  });
  $('#cancel-all').addEventListener('click', () => {
    for (const channel of channels) channel.controller?.abort();
  });
  $('#compare').addEventListener('click', () => {
    showImagesOnly(!workspace.classList.contains('photos-only'));
    $('.comparison').scrollIntoView({block:'start'});
  });
  $('#clear').addEventListener('click',clearSamples);
  window.addEventListener('pagehide', () => {
    for (const {fields,controller,drafts} of channels) {
      controller?.abort();
      resetConfirmation(fields,true);
      drafts.clear();
    }
    clearSamples();
  });
  start();
})();
