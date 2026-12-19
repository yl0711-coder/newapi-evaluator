/* Art uses image mode. The optional page view is a scriptless, isolated reconstruction. */
window.DrawingPreview = (() => {
  const NS = 'http://www.w3.org/2000/svg';
  const limit = 260000;
  function inert(source) {
    // A template has an inert owner document: parsing does not activate resource URLs.
    const template = document.createElement('template');
    template.innerHTML = source;
    return template.content;
  }

  function area(svg) {
    const box = (svg.getAttribute('viewBox') || '').trim().split(/[\s,]+/).map(Number);
    const length = (key, i) => {
      const value = (svg.style.getPropertyValue(key) || svg.getAttribute(key) || '').trim();
      return /^(?:\d+(?:\.\d+)?|\.\d+)(?:px)?$/i.test(value) ? parseFloat(value)
        : box.length === 4 ? box[i] : NaN;
    };
    const width = length('width',2), height = length('height',3);
    if (width <= 0 || height <= 0) return 0;
    return Number.isFinite(width * height) ? Math.min(width * height, 1e9) : null;
  }

  function hidden(node) {
    for (let depth = 0; node; node = node.parentElement) {
      if (++depth > 80 || node.hasAttribute('hidden') ||
          (node.style?.display || node.getAttribute('display')) === 'none' ||
          (node.style?.visibility || node.getAttribute('visibility')) === 'hidden') return true;
    }
    return false;
  }

  function mainCanvas(tree) {
    // Rank only outer canvases, never a nested component, sprite sheet or toolbar icon.
    // Select before testing for shapes: an empty script canvas must not fall back to a logo.
    let best, score = -1;
    for (const svg of tree.querySelectorAll('svg')) {
      // viewBox describes coordinates, not the displayed size. A tiny CSS badge may use a
      // larger coordinate system than the entire drawing. Never promote page chrome to art.
      if (svg.namespaceURI !== NS || svg.parentElement?.closest('svg') ||
          svg.closest('header,footer,button,nav,form,template,iframe,object,[role="banner"],[role="toolbar"],[role="navigation"],[role="button"],.logo,.avatar,.icon,.brand,.toolbar') ||
          hidden(svg)) continue;
      const size = area(svg);
      const names = [svg.id,svg.getAttribute('class'),svg.parentElement?.id,svg.parentElement?.getAttribute('class')].join(' ');
      if (size === 0 || /(?:^|[\s_-])(?:logo|icon|brand|avatar|toolbar|sprite)(?:[\s_-]|$)/i.test(names)) continue;
      if (svg.querySelector('defs,symbol') &&
          ![...svg.children].some(n => !n.matches('defs,symbol,title,desc,metadata,style'))) continue;
      const artwork = /(?:^|[\s_-])(?:art|canvas|scene|stage|illustration|drawing)(?:[\s_-]|$)/i.test(names);
      const rank = (size ?? 128 * 128) + (artwork || svg.closest('main,[role="main"]') ? 1e9 : 0);
      if (rank > score) { best = svg; score = rank; }
    }
    return best;
  }

  function svgImage(svg, css) {
    if (css) {
      const styles = document.createElementNS(NS, 'style');
      styles.textContent = css;
      svg.prepend(styles);
    }
    const nodes = [svg, ...svg.querySelectorAll('*')];
    if (nodes.length > 5000) return '';
    for (const n of nodes) {
      if (n.localName === 'style' && /@import|url\(\s*['"]?[^#'")\s]/i.test(n.textContent)) {
        n.remove();
        continue;
      }
      if (n.namespaceURI !== NS || /^(script|foreignObject|iframe|object|embed|audio|video|link|image|handler|a|styleSheet)$/i.test(n.localName)
          || /^(on|href|xlink:href|src|xml:base)/i.test(n.getAttribute('attributeName') || '')) {
        n.remove();
        continue;
      }
      for (const a of [...n.attributes]) {
        if (/^on|^(base|src|srcset|target)$/i.test(a.localName)
            || (a.localName === 'href' && !a.value.startsWith('#'))
            || /@import|url\(\s*['"]?[^#'")\s]/i.test(a.value)) n.removeAttributeNode(a);
      }
    }
    if (![...svg.querySelectorAll('path,circle,rect,line,polyline,polygon,ellipse,use,text')]
      .some(n => !n.closest('defs,symbol,clipPath,mask,pattern,marker') && !hidden(n))) return '';
    svg.removeAttribute('xmlns');
    svg.setAttributeNS('http://www.w3.org/2000/xmlns/', 'xmlns', NS);
    if (!svg.hasAttribute('viewBox')) {
      const w = parseFloat(svg.getAttribute('width')), h = parseFloat(svg.getAttribute('height'));
      if (w > 0 && h > 0 && Number.isFinite(w + h)) svg.setAttribute('viewBox', '0 0 ' + w + ' ' + h);
    }
    return new XMLSerializer().serializeToString(svg);
  }

  const frameURL = svg => 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(svg);
  const sharedStyles = tree => [...tree.querySelectorAll('style')].filter(s => !s.closest('svg'))
    .map(s => s.textContent).join('\n');
  function picture(markup) {
    if (typeof markup !== 'string' || markup.length > limit || !/<\/svg\s*>/i.test(markup)) return '';
    const tree = inert(markup);
    if (tree.querySelectorAll('*').length > 5000) return '';
    const svg = mainCanvas(tree);
    return svg ? svgImage(svg, sharedStyles(tree)) : '';
  }

  // No source HTML is passed directly to srcdoc. Keep only passive layout, text, inline CSS
  // and isolated SVG images. Drop navigation, form fields, nested documents and resource hints.
  const pageTags = new Set(('main header footer nav section article aside div span p strong em b i small ' +
    'h1 h2 h3 h4 h5 h6 br hr ul ol li dl dt dd pre code blockquote figure figcaption table thead tbody ' +
    'tfoot tr th td a label button details summary time mark sub sup style').split(' '));
  function pageStyle(css) {
    // SVG roots become images. Rewrite type selectors only, never declaration values or text.
    const sheet = new CSSStyleSheet();
    sheet.replaceSync(css);
    const remap = (rules, depth = 0) => {
      if (depth > 32) throw Error('style depth');
      for (const rule of rules) {
        if (rule.type === CSSRule.STYLE_RULE)
          rule.selectorText = rule.selectorText.replace(/(^|[\s,>+~(])svg(?![\w-])/gi,'$1img');
        if (rule.cssRules) remap(rule.cssRules, depth+1);
      }
    };
    remap(sheet.cssRules);
    // Keep raw-text elements in the same parsing context on serialization.
    return Array.from(sheet.cssRules,r => r.cssText).join('\n').replaceAll('<','\\3c ');
  }
  function pageSnapshot(markup, original) {
    const tree = inert(markup);
    if (tree.querySelectorAll('*').length > 5000) return '';
    const css = sharedStyles(tree);
    const html = 'http://www.w3.org/1999/xhtml';
    let remaining = 1000000;
    const clean = (root, depth) => {
      if (depth > 80) throw Error('layout depth');
      for (const node of [...root.children]) {
        const tag = node.localName;
        if (node.namespaceURI === NS && tag === 'svg') {
          const size = area(node);
          const img = tree.ownerDocument.createElement('img');
          for (const a of ['id','class','style','width','height']) {
            if (node.hasAttribute(a)) img.setAttribute(a,node.getAttribute(a));
          }
          if (css.length > remaining) throw Error('style budget');
          const svg = size !== 0 && !hidden(node) && svgImage(node,css);
          if (!svg) { node.remove(); continue; }
          const url = frameURL(svg);
          remaining -= url.length;
          if (remaining < 0) throw Error('image budget');
          img.setAttribute('src',url);
          img.alt = 'SVG';
          node.replaceWith(img);
          continue;
        }
        if (node.namespaceURI !== html || !pageTags.has(tag)) { node.remove(); continue; }
        for (const a of [...node.attributes]) {
          if (!/^(class|id|style|lang|dir|colspan|rowspan|open|hidden)$/.test(a.name)) node.removeAttributeNode(a);
        }
        if (tag === 'button') node.disabled = true;
        if (tag === 'style') node.textContent = pageStyle(node.textContent);
        else clean(node,depth + 1);
      }
    };
    clean(tree,0);
    if (!tree.childElementCount && !tree.textContent.trim()) return '';
    // A template fragment drops body attributes. Read them from an equally inert page and
    // copy only layout attributes, including when the displayed frame came from the worker.
    const source = tree.ownerDocument.createElement('html');
    source.innerHTML = original;
    const body = tree.ownerDocument.createElement('body');
    const sourceBody = source.querySelector(':scope > body');
    for (const attr of ['id','class','style','lang','dir']) {
      if (sourceBody?.hasAttribute(attr)) body.setAttribute(attr,sourceBody.getAttribute(attr));
    }
    body.append(tree);
    const result = body.outerHTML;
    if (result.length > 1300000) return '';
    return '<!doctype html><html><head><meta charset="utf-8">' +
      '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; script-src \'none\'; ' +
      'style-src \'unsafe-inline\'; img-src data:; connect-src \'none\'; frame-src \'none\'; ' +
      'base-uri \'none\'; form-action \'none\'"><meta name="referrer" content="no-referrer">' +
      '<style>body{overflow-wrap:anywhere}:where(img){max-width:100%;object-fit:contain}:where(img:not([width])){height:auto}</style></head>' +
      result + '</html>';
  }

  // This trusted relay runs only inside an opaque sandbox. The worker has no browsing context,
  // navigation, workbench origin, cookies, or network. Its only output is untrusted text.
  function relay() {
    addEventListener('message', event => {
      if (event.source !== parent || !event.ports[0]) return;
      const port = event.ports[0];
      const url = URL.createObjectURL(new Blob([event.data.worker], {type:'text/javascript'}));
      const worker = new Worker(url);
      const finish = frames => {
        worker.terminate();
        URL.revokeObjectURL(url);
        port.postMessage(frames);
        port.close();
      };
      worker.onerror = e => { e.preventDefault(); finish(null); };
      worker.onmessage = e => finish(e.data);
      worker.postMessage(event.data.input);
      setTimeout(() => worker.terminate(), 1800);
    }, {once:true});
  }

  async function replay(source, seed) {
    // The browser implicitly closes a trailing raw-text element at EOF. If our appended
    // comment becomes script content, even a valid earlier script must not trigger replay.
    const end = '<!--eval-drawing-end-->';
    const tree = inert(source + end);
    if (tree.querySelectorAll('*').length > 5000) return {issue:'网页元素过多，无法安全还原脚本。'};
    const blocks = [...tree.querySelectorAll('script')];
    if (blocks.some(s => s.textContent.endsWith(end) || s.lastChild?.nodeType === 8 &&
        s.lastChild.data === 'eval-drawing-end')) return {issue:'绘图脚本未闭合，已跳过播放。'};
    const scripts = blocks.filter(s => !s.src && !s.hasAttribute('src')
      && /^(?:module|(?:text|application)\/javascript)?$/i.test((s.getAttribute('type') || '').trim())).map(s => s.textContent);
    if (!scripts.length) return {};
    const convert = node => node.nodeType === 3 ? node.data : {
      tag:node.localName, attrs:Array.from(node.attributes || [], a => [a.name, a.value]),
      children:[...node.childNodes].filter(n => n.nodeType === 1 || n.nodeType === 3).map(convert)
    };
    tree.querySelectorAll('script,iframe,object,embed,img,link,meta').forEach(n => n.remove());
    const input = {scripts, seed, root:convert(tree)};
    const frames = await new Promise(resolve => {
      const frame = document.createElement('iframe');
      frame.hidden = true;
      frame.setAttribute('sandbox', 'allow-scripts');
      frame.referrerPolicy = 'no-referrer';
      const pipe = new MessageChannel();
      let done = false;
      const finish = frames => {
        if (done) return;
        done = true;
        clearTimeout(timer);
        pipe.port1.close();
        frame.remove();
        resolve(frames);
      };
      const timer = setTimeout(() => finish(null), 2400);
      pipe.port1.onmessage = ({data}) => {
        const valid = Array.isArray(data) && data.length <= 30
          && data.every(s => typeof s === 'string' && s.length <= limit)
          && data.reduce((size, s) => size + s.length, 0) <= 3000000;
        finish(valid ? data : null);
      };
      frame.onload = () => frame.contentWindow.postMessage({
        worker:'(' + sceneWorker.toString() + ')()', input
      }, '*', [pipe.port2]);
      // Only constant trusted code goes in srcdoc. Model code crosses via structured clone.
      frame.srcdoc = '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; ' +
        'script-src \'unsafe-inline\' \'unsafe-eval\'; worker-src blob:; connect-src \'none\'; ' +
        'base-uri \'none\'; form-action \'none\'"><script>(' + relay.toString() + ')()<\/script>';
      document.body.append(frame);
    });
    return {frames};
  }

  // A small SVG-only document for script-generated shapes. It deliberately offers no browser
  // APIs. Unsupported layout or third-party scripts fall back to the original static SVG.
  function sceneWorker() {
    self.onmessage = ({data}) => {
      const post = self.postMessage.bind(self);
      // CSP and the opaque origin are the security boundary. Remove unused capabilities too.
      for (const name of ['Worker','SharedWorker','BroadcastChannel','WebSocket','WebTransport',
          'EventSource','fetch','importScripts','XMLHttpRequest','indexedDB','caches','postMessage']) {
        try { Object.defineProperty(self,name,{value:undefined}); } catch {}
      }
      try {
        const escape = s => String(s).replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('"', '&quot;');
        const listeners = [];
        class Shape {
          constructor(tag, attrs = [], children = []) {
            this.tagName = tag;
            this.attrs = new Map(attrs);
            this.childNodes = children.map(c => typeof c === 'string' ? escape(c) : new Shape(c.tag, c.attrs, c.children));
            this.style = {setProperty(k,v){ this[k] = v; }};
            this.classList = {add:(...args) => this.setAttribute('class', [this.getAttribute('class'), ...args].join(' ').trim())};
          }
          get id() { return this.getAttribute('id'); }
          set id(value) { this.setAttribute('id', value); }
          get children() { return this.childNodes.filter(c => c instanceof Shape); }
          get innerHTML() { return this.childNodes.map(n => typeof n === 'string' ? n : n.outerHTML).join(''); }
          set innerHTML(value) { this.childNodes = [String(value)]; }
          set textContent(value) { this.innerHTML = escape(value); }
          get outerHTML() {
            const tag = this.tagName;
            if (!tag) return this.innerHTML;
            const attrs = new Map(this.attrs);
            const css = Object.keys(this.style).filter(k => k !== 'setProperty').map(k =>
              k.replace(/[A-Z]/g, c => '-' + c.toLowerCase()) + ':' + this.style[k]).join(';');
            if (css) attrs.set('style', (attrs.get('style') || '') + ';' + css);
            return '<' + tag + [...attrs].map(([k,v]) => ' ' + k + '="' + escape(v) + '"').join('')
              + '>' + this.innerHTML + '</' + tag + '>';
          }
          setAttribute(k,v) { this.attrs.set(k, String(v)); }
          setAttributeNS(ns,k,v) { this.setAttribute(k,v); }
          getAttribute(k) { return this.attrs.get(k) ?? null; }
          removeAttribute(k) { this.attrs.delete(k); }
          appendChild(n) { this.childNodes.push(n); return n; }
          // Generators clear a layer, then replace it with one or more SVG nodes.
          // String arguments are text, even if they look like SVG markup.
          replaceChildren(...nodes) {
            this.childNodes = nodes.map(n => n instanceof Shape ? n : escape(n));
          }
          append(...nodes) { this.childNodes.push(...nodes); }
          prepend(...nodes) { this.childNodes.unshift(...nodes); }
          insertAdjacentHTML(where, html) { where === 'afterbegin' ? this.prepend(html) : this.append(html); }
          querySelectorAll(selector) {
            const matches = n => selector[0] === '#' ? n.id === selector.slice(1) : selector[0] === '.'
              ? (n.getAttribute('class') || '').split(/\s+/).includes(selector.slice(1)) : n.tagName === selector;
            return this.children.flatMap(n => [...(matches(n) ? [n] : []), ...n.querySelectorAll(selector)]);
          }
          querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
          addEventListener(name, fn) { if (['DOMContentLoaded','load'].includes(name)) listeners.push(fn); }
        }
        const doc = new Shape('body', [], data.root.children);
        doc.body = doc.documentElement = doc;
        doc.createElement = tag => new Shape(tag);
        doc.createElementNS = (ns, tag) => new Shape(tag);
        doc.getElementById = id => doc.querySelector('#' + id);
        let seed = 5381, now = 0, id = 0;
        for (const c of data.seed) seed = (seed * 33) ^ c.charCodeAt(0);
        Math.random = () => ((seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0) / 4294967296);
        const queue = new Map();
        const schedule = (fn, delay, repeat=false) => {
          const ms = Math.max(16, Number(delay) || 16);
          queue.set(++id, {fn, ms, repeat, due:now + ms});
          return id;
        };
        Object.assign(self, {document:doc, window:self, innerWidth:960, innerHeight:640,
          addEventListener:doc.addEventListener, requestAnimationFrame:fn => schedule(fn, 16),
          setTimeout:schedule, setInterval:(fn,ms) => schedule(fn,ms,true),
          clearTimeout:i => queue.delete(i), clearInterval:i => queue.delete(i), cancelAnimationFrame:i => queue.delete(i)});
        const run = new Function('performance', data.scripts.join('\n;\n'));
        run.call(self, {now:() => now});
        if (typeof self.onload === 'function') listeners.push(self.onload);
        listeners.forEach(fn => fn());
        const frames = [];
        let size = 0;
        for (let frame=0; frame<25; frame++) {
          // Run the first requestAnimationFrame before capturing the first paint.
          // Otherwise a one-off drawing callback looks like a looping blank frame.
          const steps = frame === 0 ? 1 : 8;
          for (let step=0; step<steps && queue.size; step++) {
            now += 16;
            for (const [i,t] of [...queue]) {
              if (t.due > now) continue;
              if (t.repeat) t.due += t.ms;
              else queue.delete(i);
              t.fn(now);
            }
          }
          const markup = doc.innerHTML;
          size += markup.length;
          if (size > 3000000) break;
          frames.push(markup);
          if (!queue.size) break;
        }
        post(frames);
      } catch { post(null); }
    };
  }

  function dialog(heading) {
    const modal = document.createElement('dialog');
    modal.className = 'drawing-zoom';
    modal.setAttribute('aria-label',heading);
    const top = document.createElement('div'), title = document.createElement('strong');
    top.className = 'dialog-heading';
    title.textContent = heading;
    const close = document.createElement('button');
    close.type = 'button'; close.className = 'secondary'; close.textContent = '关闭预览';
    close.onclick = () => modal.close();
    top.append(title,close);
    const stage = document.createElement('div');
    modal.append(top,stage);
    modal.onclose = () => modal.remove();
    document.body.append(modal);
    modal.showModal();
    return stage;
  }

  function showPage(markup, message, original = markup) {
    const stage = dialog('网页预览');
    const note = document.createElement('p');
    note.className = 'hint';
    note.textContent = message + '只读预览，外链和交互脚本已禁用。';
    stage.append(note);
    try {
      const page = pageSnapshot(markup, original);
      if (!page) throw Error('no page');
      const frame = document.createElement('iframe');
      frame.setAttribute('sandbox','');
      frame.referrerPolicy = 'no-referrer';
      frame.className = 'drawing-page';
      frame.title = '模型返回的网页布局';
      frame.srcdoc = page;
      stage.append(frame);
    } catch {
      note.textContent = message + '无法安全还原网页，请查看回答代码。';
    }
  }

  function completionWarning(evidence) {
    const {status, state, reason, error_category: category} = evidence;
    if (status === 'truncated' || reason === 'truncated') {
      const cap = evidence.max_output_tokens ?? evidence.max_tokens;
      return '输出截断，画作未完成。' +
        (Number.isSafeInteger(cap) && cap > 0 ? '本次输出上限 ' + cap + ' 个 Token。' : '');
    }
    if (evidence.pending || ['running','queued','sending'].includes(status))
      return '回答尚未结束，暂不播放画作。';
    if (category === 'total_timeout') return '绘图请求超过总时限，未收到完整回答。';
    if (status === 'timeout' || state === 'timeout' || reason === 'timeout' ||
        ['timeout','read_timeout','connect_timeout','pool_timeout'].includes(category))
      return '绘图请求超时，未收到完整回答。';
    if (status === 'protocol_error' || category === 'protocol_error')
      return '响应协议异常，无法确认回答是否完整。';
    if (status === 'incomplete_stream' || category === 'stream_interrupted')
      return '响应流未正常结束，画作可能不完整。';
    if (status === 'incomplete_response') return '上游标记回答未完成。';
    // Patrol and rechecks also record incomplete when the stop reason is missing.
    if (reason === 'incomplete') return '未确认回答正常结束，画作可能不完整。';
    if (status === 'empty' || reason === 'empty_response') return '上游未返回可见的回答正文。';
    if (status === 'unrecognized' || reason === 'invalid_response') return '未识别到有效的响应格式。';
    if (status === 'refused' || reason === 'refused') return '上游拒答或中止了生成。';
    if (reason === '脚本结构不完整' || reason === 'SVG 结构不完整') return reason + '，无法播放完整画作。';
    if (state === 'generation_failed') return '画作生成失败，仅供查看返回内容。';
    if (status === 'error' || status === 'upstream_error' || state === 'network_error' || state === 'error')
      return '绘图请求失败，未收到完整回答。';
    if (evidence.ok === false || evidence.protocol_completed === false || evidence.transport_completed === false ||
        (status && status !== 'completed') || (state && !['generated','review'].includes(state)))
      return '未确认回答完整，画作可能不完整。';
    return '';
  }

  function mount(host, source, seed = '', evidence = {}, zoomable = true) {
    const figure = document.createElement('figure');
    figure.className = 'drawing-preview';
    const img = document.createElement('img');
    img.alt = '';
    const label = document.createElement('span');
    label.textContent = '正在读取画作';
    const pause = document.createElement('button');
    pause.type = 'button'; pause.className = 'secondary'; pause.textContent = '定格'; pause.hidden = true;
    const zoom = document.createElement('button');
    zoom.type = 'button'; zoom.className = 'secondary enlarge'; zoom.textContent = '放大'; zoom.hidden = true;
    const page = document.createElement('button');
    page.type = 'button'; page.className = 'secondary view-page'; page.textContent = '网页预览'; page.hidden = true;
    const warning = completionWarning(evidence)
      + (evidence.content_truncated ? '回答超过本地保存上限，仅保留前 20 万字符。' : '');
    function warn(message) {
      const notice = document.createElement('p');
      notice.className = 'drawing-warning';
      notice.textContent = message;
      figure.prepend(notice);
    }
    if (warning) warn(warning);
    if (zoomable) {
      img.onclick = zoom.onclick = () => mount(dialog('画作预览'),source,seed,evidence,false);
      img.style.cursor = 'zoom-in';
    }
    const controls = document.createElement('figcaption');
    controls.className = 'drawing-controls';
    controls.append(label,pause,zoom,page);
    figure.append(img,controls);
    host.replaceChildren(figure);
    let stopped = false, didStart = false, timer, still;
    const fail = () => {
      clearInterval(timer);
      img.hidden = pause.hidden = zoom.hidden = true;
      label.textContent = !page.hidden ? '未能还原主画布' : '无法安全预览，请查看回答代码';
      figure.dataset.motion = 'unknown';
    };
    async function start() {
      if (didStart || !figure.isConnected) return;
      didStart = true;
      try {
        if (warning && !source?.trim()) {
          img.hidden = true;
          label.textContent = '没有可预览的回答正文';
          figure.dataset.motion = 'incomplete';
          return;
        }
        if (!source || source.length > limit) return fail();
        const code = source.trim().replace(/^\x60\x60\x60(?:html|svg|xml)?\s*/i, '').replace(/\s*\x60\x60\x60$/, '');
        const scripted = /<script\b/i.test(code);
        const hasPage = /<(?:html|body|main|header|section|div|article|figure|p|h[1-6]|table|ul|ol|button|canvas)\b/i.test(code);
        // Never offer the unpainted shell while a complete answer is still rendering.
        function offerPage(markup, message) {
          if (!hasPage) return;
          page.onclick = () => showPage(markup, message, code);
          page.hidden = false;
        }
        const fragment = scripted ? '未运行绘图脚本，可能只显示按钮或背景。' : '仅显示已返回的网页片段。';
        if (warning) {
          img.hidden = true;
          label.textContent = hasPage ? fragment : '请查看已返回的回答代码';
          page.textContent = '查看网页片段';
          offerPage(code, warning + fragment);
          figure.dataset.motion = 'incomplete';
          return;
        }
        const {frames:rendered, issue} = scripted ? await replay(code, seed || code) : {};
        if (!figure.isConnected) return;
        const frames = [...new Set(rendered || [])];
        const safe = new Map(frames.map(s => [s, picture(s)]));
        const firstPaint = frames.find(s => safe.get(s));
        const fallback = scripted && !firstPaint;
        const explanation = fallback ? (issue || '未能还原绘图脚本。') + '静态内容可能只有按钮或背景。' : '';
        if (explanation) warn(explanation);
        if (issue) page.textContent = '查看网页片段';
        offerPage(firstPaint || code, firstPaint ? '使用隔离采样的首个可见画面。' : explanation);
        const active = (rendered || []).map(s => safe.get(s)).filter(Boolean);
        const svg = active[0] || picture(code);
        if (!svg) return fail();
        const scriptMotion = active.some(frame => frame !== svg);
        const declared = /<animate(?:Transform|Motion)?\b|<set\b|@(?:-webkit-)?keyframes\b|\banimation(?:-name)?\s*:/i.test(svg);
        const urls = scriptMotion ? active.map(frameURL) : [frameURL(svg)];
        let index = 0;
        img.src = urls[0];
        await img.decode();
        if (!figure.isConnected) return;
        img.alt = '模型返回的 SVG 画作';
        zoom.hidden = !zoomable;
        const motion = scriptMotion || declared;
        figure.dataset.motion = motion ? 'animated' : 'static';
        label.textContent = (scriptMotion ? '脚本动画 · 采样' : declared ? 'SVG 动画' : '静态 SVG')
          + (scripted && !active.length ? ' · 脚本未还原' : '');
        if (scriptMotion) {
          timer = setInterval(() => {
            if (!figure.isConnected) return clearInterval(timer);
            if (!stopped && !document.hidden) img.src = urls[++index % urls.length];
          }, 128);
        }
        if (motion) {
          pause.hidden = false;
          pause.onclick = () => {
            if (!stopped) {
              const canvas = document.createElement('canvas');
              canvas.width = 960;
              canvas.height = Math.min(1500, Math.max(100, Math.round(960 * img.naturalHeight / img.naturalWidth)));
              const ctx = canvas.getContext('2d');
              ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
              still = img.src;
              img.src = canvas.toDataURL();
            } else img.src = still;
            stopped = !stopped;
            pause.textContent = stopped ? '播放' : '定格';
          };
        }
      } catch { fail(); }
    }
    if ('IntersectionObserver' in window) {
      const observer = new IntersectionObserver(entries => {
        if (!entries.some(entry => entry.isIntersecting)) return;
        observer.disconnect();
        start();
      });
      observer.observe(figure);
    } else queueMicrotask(start);
    return figure;
  }

  return {mount};
})();
