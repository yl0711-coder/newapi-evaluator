/* Both report views use image mode. No model markup or script enters the workbench DOM. */
window.DrawingPreview = (() => {
  const NS = 'http://www.w3.org/2000/svg';
  const limit = 260000;
  function inert(source) {
    // A template has an inert owner document: parsing does not activate resource URLs.
    const template = document.createElement('template');
    template.innerHTML = source;
    return template.content;
  }

  function picture(markup) {
    if (typeof markup !== 'string' || markup.length > limit || !/<\/svg\s*>/i.test(markup)) return '';
    const tree = inert(markup);
    const svg = tree.querySelector('svg');
    if (!svg || svg.namespaceURI !== NS) return '';
    const outside = Array.from(tree.querySelectorAll('style')).filter(s => !s.closest('svg'));
    if (outside.length) {
      const styles = document.createElementNS(NS, 'style');
      styles.textContent = outside.map(s => s.textContent).join('\n');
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
    if (!svg.querySelector('path,circle,rect,line,polyline,polygon,ellipse,use,text')) return '';
    svg.removeAttribute('xmlns');
    svg.setAttributeNS('http://www.w3.org/2000/xmlns/', 'xmlns', NS);
    if (!svg.hasAttribute('viewBox')) {
      const w = parseFloat(svg.getAttribute('width')), h = parseFloat(svg.getAttribute('height'));
      if (w > 0 && h > 0 && Number.isFinite(w + h)) svg.setAttribute('viewBox', '0 0 ' + w + ' ' + h);
    }
    return new XMLSerializer().serializeToString(svg);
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

  function replay(source, seed) {
    const tree = inert(source);
    const scripts = [...tree.querySelectorAll('script')].filter(s => !s.src && !s.hasAttribute('src')
      && /^(?:module|(?:text|application)\/javascript)?$/i.test((s.getAttribute('type') || '').trim())).map(s => s.textContent);
    if (!scripts.length) return Promise.resolve(null);
    const convert = node => node.nodeType === 3 ? node.data : {
      tag:node.localName, attrs:Array.from(node.attributes || [], a => [a.name, a.value]),
      children:[...node.childNodes].filter(n => n.nodeType === 1 || n.nodeType === 3).map(convert)
    };
    tree.querySelectorAll('script,iframe,object,embed,img,link,meta').forEach(n => n.remove());
    const input = {scripts, seed, root:convert(tree)};
    return new Promise(resolve => {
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
          const markup = doc.innerHTML;
          size += markup.length;
          if (size > 3000000) break;
          frames.push(markup);
          if (!queue.size) break;
          for (let step=0; step<8; step++) {
            now += 16;
            for (const [i,t] of [...queue]) {
              if (t.due > now) continue;
              if (t.repeat) t.due += t.ms;
              else queue.delete(i);
              t.fn(now);
            }
          }
        }
        post(frames);
      } catch { post(null); }
    };
  }

  function enlarge(source, seed) {
    const modal = document.createElement('dialog');
    modal.className = 'drawing-zoom';
    modal.setAttribute('aria-label','放大预览');
    const top = document.createElement('div'), title = document.createElement('strong');
    top.className = 'dialog-heading';
    title.textContent = '画作预览';
    const close = document.createElement('button');
    close.type = 'button'; close.className = 'secondary'; close.textContent = '关闭预览';
    close.onclick = () => modal.close();
    top.append(title,close);
    const stage = document.createElement('div');
    modal.append(top,stage);
    modal.onclose = () => modal.remove();
    document.body.append(modal);
    modal.showModal();
    mount(stage,source,seed,false);
  }

  function mount(host, source, seed = '', zoomable = true) {
    const figure = document.createElement('figure');
    figure.className = 'drawing-preview';
    const img = document.createElement('img');
    img.alt = '';
    const label = document.createElement('figcaption');
    label.textContent = '正在读取画作';
    const pause = document.createElement('button');
    pause.type = 'button'; pause.className = 'secondary'; pause.textContent = '定格'; pause.hidden = true;
    const zoom = document.createElement('button');
    zoom.type = 'button'; zoom.className = 'secondary enlarge'; zoom.textContent = '放大'; zoom.hidden = true;
    if (zoomable) {
      img.onclick = zoom.onclick = () => enlarge(source,seed);
      img.style.cursor = 'zoom-in';
    }
    figure.append(img,label,pause,zoom);
    host.replaceChildren(figure);
    let stopped = false, didStart = false, timer, still;
    const frameURL = svg => 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(svg);
    const fail = () => {
      clearInterval(timer);
      img.hidden = pause.hidden = zoom.hidden = true;
      label.textContent = '无法安全预览，请查看回答代码';
      figure.dataset.motion = 'unknown';
    };
    async function start() {
      if (didStart || !figure.isConnected) return;
      didStart = true;
      try {
        if (!source || source.length > limit) return fail();
        const code = source.trim().replace(/^\x60\x60\x60(?:html|svg|xml)?\s*/i, '').replace(/\s*\x60\x60\x60$/, '');
        const scripted = /<script\b/i.test(code);
        const rendered = scripted ? await replay(code, seed || code) : null;
        if (!figure.isConnected) return;
        const frames = [...new Set(rendered || [])];
        const safe = new Map(frames.map(s => [s, picture(s)]));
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
