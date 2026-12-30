'use strict';
// Keep numeric image analysis separate from the paid request and its timeout.
const ImageResampling = (() => {
  const pending = [];
  const node = Workbench.node;
  const reasons = {
    distinct_fit:'双轴频峰明显，双三次重建比相邻尺寸和其他对照更吻合。',
    weak_peaks:'双轴频峰不够明显。整数倍对照即使吻合，也不能单独判定放大。',
    small_grid:'频峰对应的网格太小，无法可靠对照。',
    poor_fit:'候选网格没有充分重现图片细节。',
    ambiguous:'多种尺寸或算法得分接近，无法区分。',
    lossy:'上游返回 JPEG，压缩会影响像素对照。结果仅供参考。',
    transparent:'含透明像素，未对合成背景做推断。',
    unsupported:'仅支持不透明的 8 位 RGB 图片。',
    too_small:'图片短边不足 32 像素。',
    worker_error:'本地检测不可用，图片仍可查看和下载。',
    timeout:'本地检测超过两分钟，已停止。图片仍可下载。',
    cancelled:'已停止本地检测。图片仍可下载。',
  };
  let active;

  function render(box,result) {
    const {status,reason,peaks,rows,candidate} = result;
    const label = status === 'matched' ? '与双三次放大高度吻合'
      : status === 'inconclusive' ? (reason === 'lossy' ? 'JPEG · 证据不足' : '证据不足') : reason === 'cancelled' ? '已停止' : '未完成';
    const heading = node('div','','resampling-heading');
    heading.append(node('span','插值放大检测'),node('strong',label));
    box.dataset.state = status;
    box.replaceChildren(heading);
    const chosen = rows?.[candidate];
    if (chosen) {
      const metrics = node('div','','resampling-metrics');
      for (const [title,value] of [
        [status === 'matched' ? '候选网格' : '对照网格', chosen.width+' × '+chosen.height],
        ['通道一致',chosen.exact_channels_pct.toFixed(2)+'%'],
        ['整像素一致',chosen.exact_pixels_pct.toFixed(2)+'%'],
      ]) {
        const item = node('div');
        item.append(node('small',title),node('b',value));
        metrics.append(item);
      }
      box.append(metrics);
    }
    box.append(node('p',reasons[reason],'resampling-note'));
    if (!peaks) return;
    const details = node('details');
    const axis = p => p.grid+'（幅度 '+p.strength.toFixed(4)+'）';
    details.append(node('summary','查看检测依据'),
      node('p','横向频峰 '+axis(peaks.x)+'，纵向频峰 '+axis(peaks.y)+'。'));
    if (rows.length) {
      const table = node('table'), header = table.createTHead().insertRow();
      for (const title of ['候选网格','算法','通道一致','整像素一致','误差 ≤ 1','平均绝对误差']) {
        header.append(node('th',title));
      }
      const tbody = table.createTBody();
      for (const r of rows) {
        const tr = tbody.insertRow();
        if (r === chosen) tr.className = 'current-fit';
        for (const value of [r.width+' × '+r.height,r.kernel === 'cubic' ? '双三次' : '双线性',
          r.exact_channels_pct.toFixed(2)+'%',r.exact_pixels_pct.toFixed(2)+'%',
          r.within_one_pct.toFixed(4)+'%',r.mae.toFixed(5)]) tr.append(node('td',value));
      }
      const scroll = node('div','','resampling-table');
      scroll.tabIndex = 0;
      scroll.append(table);
      details.append(scroll);
    }
    details.append(node('p','按原尺寸 RGB 数值对照，先高后宽，逐步取整。通道一致率是重建比例，不代表判断概率。'),
      node('p','候选网格不能证明模型原始尺寸或处理方。证据不足也不能证明原生分辨率或排除 AI 超分。'));
    box.append(details);
  }

  function record(job,data) {
    job.box.dataset.state = data.status;
    job.metadata.resampling = {method:'bicubic-grid-v1',...data};
    job.evidence.textContent = JSON.stringify(job.metadata,null,2);
  }

  function finish(job,result) {
    if (active === job) {
      clearTimeout(job.timer);
      job.worker?.terminate();
      active = null;
    } else {
      const index = pending.indexOf(job);
      if (index < 0) return;
      pending.splice(index,1);
    }
    record(job,result);
    render(job.box,result);
    runNext();
  }

  function runNext() {
    if (active || !pending.length) return;
    const job = active = pending.shift();
    record(job,{status:'running'});
    job.text.textContent = '正在分析原图像素…';
    const failed = () => finish(job,{status:'unavailable',reason:'worker_error'});
    try {
      const worker = job.worker = new Worker('./assets/resampling.js');
      worker.onmessage = ({data}) => {
        if (active !== job) return;
        if (data.step) job.text.textContent = '正在重建第 '+data.step+' 组对照…';
        else finish(job,data.result);
      };
      worker.onerror = event => {event.preventDefault(); failed();};
      worker.onmessageerror = failed;
      job.timer = setTimeout(() => finish(job,{status:'unavailable',reason:'timeout'}),120000);
      worker.postMessage({file:job.file,jpeg:job.metadata.image.upstream_mime_type === 'image/jpeg'});
    } catch {failed();}
  }

  function enqueue(file,metadata,evidence) {
    const box = node('section','','resampling');
    box.setAttribute('aria-label','插值放大检测');
    box.setAttribute('aria-live','polite');
    const text = node('span','等待本地检测…');
    const stop = node('button','停止检测','secondary');
    stop.type = 'button';
    const job = {box,text,file,metadata,evidence};
    stop.addEventListener('click',() => finish(job,{status:'cancelled',reason:'cancelled'}));
    const heading = node('div','','resampling-heading');
    heading.append(text,stop);
    box.append(heading);
    record(job,{status:'queued'});
    pending.push(job);
    runNext();
    return box;
  }

  function clear() {
    pending.length = 0;
    if (!active) return;
    clearTimeout(active.timer);
    active.worker?.terminate();
    active = null;
  }

  return {enqueue,clear};
})();
