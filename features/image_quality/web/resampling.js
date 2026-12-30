'use strict';
// Analyze the workbench's already sanitized, non-interlaced PNG. Reading its scanlines
// avoids display scaling, canvas colour conversion and premultiplied alpha.
async function readPixels(file) {
  const input = new Uint8Array(await file.arrayBuffer());
  const view = new DataView(input.buffer);
  const width = view.getUint32(16), height = view.getUint32(20), count = width * height;
  if (view.getUint32(0) !== 0x89504e47 || view.getUint32(4) !== 0x0d0a1a0a ||
      view.getUint32(12) !== 0x49484452 || Math.max(width,height) > 16384 || count > 40000000) {
    return {reason:'unsupported'};
  }
  if (Math.min(width,height) < 32) return {reason:'too_small'};
  if (input[24] !== 8 || ![2,6].includes(input[25]) || input[28] !== 0) return {reason:'unsupported'};
  const channels = input[25] === 2 ? 3 : 4;
  const blocks = [];
  for (let pos = 8; pos + 12 <= input.length;) {
    const length = view.getUint32(pos);
    if (pos + length + 12 > input.length) throw Error();
    if (view.getUint32(pos+4) === 0x49444154) blocks.push(input.subarray(pos+8,pos+8+length));
    pos += length + 12;
  }
  const stream = new Blob(blocks).stream().pipeThrough(new DecompressionStream('deflate'));
  const reader = stream.getReader();
  const rgb = new Uint8Array(3 * count);
  let row = new Uint8Array(width*channels + 1), previous = new Uint8Array(row.length);
  let used = 0, offset = 0;
  try {
    while (true) {
      const {value,done} = await reader.read();
      if (done) break;
      for (let at = 0; at < value.length;) {
        if (offset >= count) throw Error();
        const n = Math.min(value.length-at,row.length-used);
        row.set(value.subarray(at,at+n),used);
        used += n;
        at += n;
        if (used < row.length) continue;
        const filter = row[0];
        if (filter > 4) throw Error();
        for (let i = 1; i < row.length; i++) {
          const left = i > channels ? row[i-channels] : 0, above = previous[i];
          if (filter === 1) row[i] += left;
          else if (filter === 2) row[i] += above;
          else if (filter === 3) row[i] += (left+above) >> 1;
          else if (filter === 4) {
            const corner = i > channels ? previous[i-channels] : 0;
            const a = Math.abs(above-corner), b = Math.abs(left-corner), c = Math.abs(left+above-2*corner);
            row[i] += a <= b && a <= c ? left : b <= c ? above : corner;
          }
        }
        for (let i = 1; i < row.length; i += channels) {
          if (channels === 4 && row[i+3] !== 255) return {reason:'transparent'};
          rgb[offset] = row[i];
          rgb[offset+count] = row[i+1];
          rgb[offset+2*count] = row[i+2];
          offset++;
        }
        [previous,row] = [row,previous];
        used = 0;
      }
    }
    if (offset !== count || used) throw Error();
    return {rgb,width,height};
  } finally {
    await reader.cancel();
  }
}

// Radix-2 FFT for the coarse search. Refine the maximum on the reference
// frequency grid (1/16 of one cycle over the actual, possibly odd, dimension).
function peak(signal, length) {
  const mean = signal.reduce((s,v) => s+v,0)/signal.length;
  if (!mean) return {grid:0, strength:0};
  const size = 2**Math.ceil(Math.log2(16*length));
  const re = new Float64Array(size), im = new Float64Array(size);
  for (let i = 0, j = 0; i < signal.length; i++) {
    signal[i] -= mean;
    re[j] = signal[i];
    let bit = size >> 1;
    while (bit && (j & bit)) {j ^= bit; bit >>= 1;}
    j |= bit;
  }
  for (let half = 1; half < size; half *= 2) {
    for (let j = 0; j < half; j++) {
      const c = Math.cos(Math.PI*j/half), s = Math.sin(Math.PI*j/half);
      for (let i = j; i < size; i += 2*half) {
        const k = i+half;
        const a = c*re[k] - s*im[k], b = s*re[k] + c*im[k];
        re[k] = re[i]-a;
        im[k] = im[i]-b;
        re[i] += a;
        im[i] += b;
      }
    }
  }
  const low = Math.floor(.08*16*length);
  let best = 0, bin = 0;
  for (let k = Math.ceil(low*size/(16*length)); k <= size/2; k++) {
    const power = re[k]**2 + im[k]**2;
    if (power > best) {best = power; bin = k;}
  }
  const center = Math.round(bin*16*length/size);
  let strength = 0, line = 0;
  for (let k = Math.max(low,center-2); k <= Math.min(8*length,center+2); k++) {
    let a = 0, b = 0;
    for (let i = 0; i < signal.length; i++) {
      const angle = Math.PI*k*i/(8*length);
      a += signal[i]*Math.cos(angle);
      b += signal[i]*Math.sin(angle);
    }
    const amplitude = Math.hypot(a,b)/(length*mean);
    if (amplitude > strength) {strength = amplitude; line = k;}
  }
  // Half-way cases use the nearest even integer, as in the reference.
  const grid = line%32 === 8 ? Math.floor(line/16) : Math.round(line/16);
  return {grid,strength};
}

function scan(green, width, height) {
  const horizontal = new Float64Array(width-2), vertical = new Float64Array(height-2);
  for (let y = 0; y < height; y++) {
    const row = y*width;
    for (let i = row+1; i < row+width-1; i++) {
      horizontal[i-row-1] += Math.abs(green[i-1] - 2*green[i] + green[i+1]);
    }
    if (!y || y === height-1) continue;
    let sum = 0;
    for (let i = row; i < row+width; i++) sum += Math.abs(green[i-width]-2*green[i]+green[i+width]);
    vertical[y-1] = sum;
  }
  return {x:peak(horizontal,width), y:peak(vertical,height)};
}

// Each row of the interpolation operator A has at most four nonzero weights.
// Factor its four-diagonal lower half of AᵀA once for all lines and channels.
function samplingAxis(n, output, linear) {
  const first = new Uint16Array(output);
  const weights = new Float64Array(output*4);
  const lower = new Float64Array(n*4);
  for (let i = 0; i < output; i++) {
    const center = (i+.5)*n/output-.5;
    const start = first[i] = Math.max(0, Math.min(n-4, Math.floor(center)-1));
    let sum = 0;
    for (let j = 0; j < 4; j++) {
      const d = Math.abs(center-start-j);
      const w = linear ? Math.max(1-d,0) : d < 1 ? (1.5*d-2.5)*d*d+1
        : d < 2 ? -.5*(d*d*d-5*d*d+8*d-4) : 0;
      weights[4*i+j] = w;
      sum += w;
    }
    for (let j = 0; j < 4; j++) {
      const w = weights[4*i+j] /= sum;
      for (let k = 0; k <= j; k++) lower[4*(start+j)+j-k] += w*weights[4*i+k];
    }
  }
  // Banded Cholesky. No width-by-width dense matrix or external solver.
  for (let i = 0; i < n; i++) {
    const begin = Math.max(0,i-3);
    for (let j = begin; j <= i; j++) {
      const pos = 4*i+i-j;
      let v = lower[pos];
      for (let k = begin; k < j; k++) v -= lower[4*i+i-k]*lower[4*j+j-k];
      if (i === j && !(v > 0)) throw Error();
      lower[pos] = i === j ? Math.sqrt(v) : v/lower[4*j];
    }
  }
  return {n,output,first,weights,lower,work:new Float64Array(n+6),small:new Uint8ClampedArray(n)};
}

function invert(axis, values, offset) {
  const {n,output,first,weights,lower,work,small} = axis;
  // Three zeroes at either end simplify substitution along the narrow band.
  work.fill(0);
  for (let i = 0; i < output; i++) {
    const p = first[i]+3, j = i*4, v = values[offset+i];
    work[p] += weights[j]*v;
    work[p+1] += weights[j+1]*v;
    work[p+2] += weights[j+2]*v;
    work[p+3] += weights[j+3]*v;
  }
  for (let i = 0; i < n; i++) {
    const j = i*4;
    work[i+3] = (work[i+3]-lower[j+1]*work[i+2]-lower[j+2]*work[i+1]-lower[j+3]*work[i])/lower[j];
  }
  for (let i = n-1; i >= 0; i--) {
    const j = 4*i;
    let v = work[i+3];
    if (i+1 < n) v -= lower[j+5]*work[i+4];
    if (i+2 < n) v -= lower[j+10]*work[i+5];
    if (i+3 < n) v -= lower[j+15]*work[i+6];
    work[i+3] = v/lower[j];
    small[i] = Math.floor(work[i+3]+.5);
  }
  return small;
}

function interpolate(axis, i, data, offset) {
  const p = offset+axis.first[i], w = axis.weights, j = i*4;
  const value = data[p]*w[j]+data[p+1]*w[j+1]+data[p+2]*w[j+2]+data[p+3]*w[j+3];
  return Math.min(255,Math.max(0,Math.floor(value+.5)));
}

function reconstruct(frame, w, h, kernel, scratch) {
  const {rgb,width,height} = frame, count = width*height;
  const ax = samplingAxis(w,width,kernel === 'linear');
  const ay = samplingAxis(h,height,kernel === 'linear');
  const {mid,column,different} = scratch;
  let identical = 0, near = 0, absolute = 0, pixels = count;
  different.fill(0);
  for (let channel = 0; channel < 3; channel++) {
    const origin = channel*count;
    for (let row = 0; row < height; row++) {
      mid.set(invert(ax,rgb,origin+row*width),row*w);
    }
    // Reverse the horizontal pass, reverse then replay the vertical pass in
    // place, and replay the horizontal pass directly into the comparison.
    for (let x = 0; x < w; x++) {
      for (let y = 0; y < height; y++) column[y] = mid[w*y+x];
      const recovered = invert(ay,column,0);
      for (let y = 0; y < height; y++) mid[w*y+x] = interpolate(ay,y,recovered,0);
    }
    for (let y = 0; y < height; y++) {
      for (let x = 0; x < width; x++) {
        const i = y*width+x;
        const error = Math.abs(rgb[origin+i]-interpolate(ax,x,mid,y*w));
        if (!error) identical++;
        else if (!different[i]) {different[i] = 1; pixels--;}
        if (error <= 1) near++;
        absolute += error;
      }
    }
  }
  const total = 3*count;
  return {width:w,height:h,kernel,exact_channels_pct:100*identical/total,within_one_pct:100*near/total,
    mae:absolute/total,exact_pixels_pct:100*pixels/count};
}

function analyze(frame, jpeg, progress) {
  const {width,height,rgb} = frame;
  const count = width*height;
  const peaks = scan(rgb.subarray(count,2*count),width,height);
  const base = {status:'inconclusive',peaks,rows:[]};
  const weak = Math.min(peaks.x.strength,peaks.y.strength) < .01;
  const x = peaks.x.grid, y = peaks.y.grid;
  if (!x || !y) return {...base,reason:jpeg ? 'lossy' : 'weak_peaks'};
  if (!weak && Math.min(x,y) < 4) return {...base,reason:'small_grid'};
  const scratch = {mid:new Uint8Array(count), column:new Uint8Array(height), different:new Uint8Array(count)};
  const rows = base.rows;
  function fit(w,h,kernel = 'cubic') {
    const existing = rows.find(r => r.width === w && r.height === h && r.kernel === kernel);
    if (existing) return existing;
    progress(rows.length+1);
    const row = reconstruct(frame,w,h,kernel,scratch);
    rows.push(row);
    return row;
  }
  // At integer enlargement factors the spectral peak may disappear. Keep two
  // fixed controls, without treating either as a detected source resolution.
  const direct = weak ? fit(Math.floor(width/2),Math.floor(height/2)) : fit(x,y);
  const alias = weak ? fit(Math.floor(width/4),Math.floor(height/4)) : fit(width-x,height-y);
  const target = alias.exact_channels_pct > direct.exact_channels_pct + 5
    ? alias : direct;
  const w = target.width, h = target.height;
  fit(w,h > 4 ? h-1 : h+1);
  fit(w+1 < width ? w+1 : w-1,h);
  fit(w,h,'linear');
  fit(Math.floor(width/2),Math.floor(height/2));
  base.candidate = rows.indexOf(target);
  const control = Math.max(...rows.filter(r => r !== target).map(r => r.exact_channels_pct));
  base.gap_pp = target.exact_channels_pct - control;
  // A conservative display rule, not a probability or a native-resolution test.
  if (jpeg) return {...base,reason:'lossy'};
  if (weak) return {...base,reason:'weak_peaks'};
  if (target.exact_channels_pct < 95 || target.exact_pixels_pct < 85 ||
      target.within_one_pct < 99.9 || target.mae > .055) return {...base,reason:'poor_fit'};
  if (base.gap_pp < 5) return {...base,reason:'ambiguous'};
  return {...base,status:'matched',reason:'distinct_fit'};
}

self.onmessage = async event => {
  try {
    const {file,jpeg} = event.data;
    const frame = await readPixels(file);
    const result = frame.reason ? {status:'unavailable',reason:frame.reason}
      : analyze(frame,jpeg,step => self.postMessage({step}));
    self.postMessage({result});
  } catch {
    self.postMessage({result:{status:'unavailable',reason:'worker_error'}});
  }
};
