/**
 * 🎞 영상 → 움직이는 GIF (브라우저에서, 라이브러리 없이).
 * 상세페이지 이미지는 네이버에 '그림'으로만 들어가므로, 움직이는 장면은 GIF로 넣는다.
 * - 전체 프레임에서 뽑은 색으로 공용 팔레트(최대 255색, median-cut) → 프레임마다 같은 색표
 * - 앞 프레임과 거의 같은 픽셀은 투명(255)으로 → 크기를 크게 줄인다
 * - 디더링 없음(크기·깜빡임 줄이기)
 */

export interface GifOpt { start: number; seconds: number; fps: number; width: number }
export interface GifOut { url: string; bytes: number; w: number; h: number; frames: number }

/** 영상(blob URL)에서 start초부터 seconds초 동안 fps로 프레임을 뽑아 GIF로 */
export async function videoToGif(src: string, o: GifOpt, onMsg: (m: string) => void = () => {}): Promise<GifOut> {
  const v = document.createElement('video');
  v.muted = true; v.playsInline = true; v.preload = 'auto'; v.src = src;
  await new Promise<void>((ok, bad) => {
    v.onloadeddata = () => ok();
    v.onerror = () => bad(new Error('영상을 열지 못했습니다'));
  });
  const dur = v.duration || 0;
  const start = Math.max(0, Math.min(o.start, Math.max(0, dur - 0.5)));
  const end = Math.min(dur || start + o.seconds, start + o.seconds);
  const w = Math.min(o.width, v.videoWidth || o.width);
  const h = Math.round(w * (v.videoHeight || 9) / (v.videoWidth || 16) / 2) * 2;
  const cv = document.createElement('canvas'); cv.width = w; cv.height = h;
  const c = cv.getContext('2d', { willReadFrequently: true })!;
  const frames: Uint8ClampedArray[] = [];
  const n = Math.max(2, Math.round((end - start) * o.fps));
  for (let i = 0; i < n; i++) {
    const t = start + i / o.fps;
    await new Promise<void>((ok) => {
      const done = () => { v.removeEventListener('seeked', done); ok(); };
      v.addEventListener('seeked', done);
      v.currentTime = Math.min(t, Math.max(0, dur - 0.05));
    });
    c.drawImage(v, 0, 0, w, h);
    frames.push(c.getImageData(0, 0, w, h).data);
    onMsg(`장면 뽑는 중… ${i + 1}/${n}`);
  }
  v.removeAttribute('src'); v.load();
  onMsg('색 고르는 중…');
  await tick();
  const pal = palette(frames, 255);
  onMsg('GIF 만드는 중…');
  await tick();
  const bytes = encode(frames, w, h, pal, Math.round(100 / o.fps), onMsg);
  const blob = new Blob([bytes as BlobPart], { type: 'image/gif' });
  const url = await new Promise<string>((ok) => { const r = new FileReader(); r.onload = () => ok(String(r.result)); r.readAsDataURL(blob); });
  return { url, bytes: bytes.length, w, h, frames: frames.length };
}

const tick = () => new Promise(r => setTimeout(r, 0));

// ── 팔레트: median-cut ────────────────────────────────
function palette(frames: Uint8ClampedArray[], max: number): number[][] {
  const px: number[][] = [];
  const total = frames.length * (frames[0].length / 4);
  const step = Math.max(1, Math.floor(total / 60000));          // 6만 점 정도만 본다
  let k = 0;
  for (const f of frames) for (let p = 0; p < f.length; p += 4) { if (k++ % step === 0) px.push([f[p], f[p + 1], f[p + 2]]); }
  let boxes: number[][][] = [px];
  while (boxes.length < max) {
    let bi = -1, br = -1, bc = 0;
    boxes.forEach((b, i) => {
      if (b.length < 2) return;
      for (let ch = 0; ch < 3; ch++) {
        let lo = 255, hi = 0;
        for (const q of b) { if (q[ch] < lo) lo = q[ch]; if (q[ch] > hi) hi = q[ch]; }
        const r = (hi - lo) * Math.sqrt(b.length);
        if (r > br) { br = r; bi = i; bc = ch; }
      }
    });
    if (bi < 0 || br <= 0) break;
    const b = boxes[bi].sort((x, y) => x[bc] - y[bc]);
    const m = b.length >> 1;
    boxes.splice(bi, 1, b.slice(0, m), b.slice(m));
  }
  return boxes.filter(b => b.length).map(b => {
    const s = [0, 0, 0];
    for (const q of b) { s[0] += q[0]; s[1] += q[1]; s[2] += q[2]; }
    return s.map(x => Math.round(x / b.length));
  });
}

// ── GIF89a 인코더 ─────────────────────────────────────
const TRANSP = 255;

function encode(frames: Uint8ClampedArray[], w: number, h: number, pal: number[][], delayCs: number,
  onMsg: (m: string) => void): Uint8Array {
  const out = new Bytes();
  const cache = new Int16Array(32768).fill(-1);
  const near = (r: number, g: number, b: number) => {
    const key = ((r >> 3) << 10) | ((g >> 3) << 5) | (b >> 3);
    let i = cache[key];
    if (i >= 0) return i;
    let bd = 1e9;
    for (let j = 0; j < pal.length; j++) {
      const p = pal[j], d = (p[0] - r) ** 2 + (p[1] - g) ** 2 + (p[2] - b) ** 2;
      if (d < bd) { bd = d; i = j; }
    }
    cache[key] = i;
    return i;
  };
  out.str('GIF89a');
  out.u16(w); out.u16(h);
  out.byte(0xf7); out.byte(0); out.byte(0);                // 전역 색표 256색
  for (let j = 0; j < 256; j++) { const p = pal[j] || [0, 0, 0]; out.byte(p[0]); out.byte(p[1]); out.byte(p[2]); }
  out.byte(0x21); out.byte(0xff); out.byte(11); out.str('NETSCAPE2.0'); out.byte(3); out.byte(1); out.u16(0); out.byte(0);   // 무한 반복
  const shown = new Int16Array(w * h).fill(-1);             // 지금 화면에 보이는 색 번호
  const idx = new Uint8Array(w * h);
  const TH = 14 * 14 * 3;                                    // 이 정도 차이면 앞 프레임 그대로 둔다
  frames.forEach((f, fi) => {
    for (let p = 0, q = 0; p < idx.length; p++, q += 4) {
      const r = f[q], g = f[q + 1], b = f[q + 2];
      const s = shown[p];
      if (fi > 0 && s >= 0) {
        const c = pal[s];
        if ((c[0] - r) ** 2 + (c[1] - g) ** 2 + (c[2] - b) ** 2 < TH) { idx[p] = TRANSP; continue; }
      }
      const n = near(r, g, b);
      idx[p] = n; shown[p] = n;
    }
    out.byte(0x21); out.byte(0xf9); out.byte(4);
    out.byte(fi > 0 ? 0x05 : 0x04);                         // 그대로 두기(1) + (두 번째부터) 투명색
    out.u16(delayCs); out.byte(TRANSP); out.byte(0);
    out.byte(0x2c); out.u16(0); out.u16(0); out.u16(w); out.u16(h); out.byte(0);
    lzw(idx, 8, out);
    if (fi % 4 === 3) onMsg(`GIF 만드는 중… ${fi + 1}/${frames.length}`);
  });
  out.byte(0x3b);
  return out.done();
}

function lzw(px: Uint8Array, minCode: number, out: Bytes) {
  out.byte(minCode);
  const clear = 1 << minCode, eoi = clear + 1;
  let size = minCode + 1, next = eoi + 1;
  let dict = new Map<number, number>();
  const sub: number[] = [];
  let acc = 0, bits = 0;
  const put = (code: number) => {
    acc |= code << bits; bits += size;
    while (bits >= 8) { sub.push(acc & 255); acc >>>= 8; bits -= 8; if (sub.length === 255) flush(); }
  };
  const flush = () => { if (!sub.length) return; out.byte(sub.length); for (const b of sub) out.byte(b); sub.length = 0; };
  put(clear);
  let cur = px[0];
  for (let i = 1; i < px.length; i++) {
    const k = px[i];
    const key = (cur << 8) | k;
    const hit = dict.get(key);
    if (hit !== undefined) { cur = hit; continue; }
    put(cur);
    if (next < 4096) {
      dict.set(key, next++);
      if (next > (1 << size) && size < 12) size++;
    } else {
      put(clear);
      dict = new Map(); size = minCode + 1; next = eoi + 1;
    }
    cur = k;
  }
  put(cur); put(eoi);
  if (bits > 0) { sub.push(acc & 255); if (sub.length === 255) flush(); }
  flush();
  out.byte(0);
}

class Bytes {
  private a = new Uint8Array(1 << 20); private n = 0;
  byte(b: number) { if (this.n >= this.a.length) { const x = new Uint8Array(this.a.length * 2); x.set(this.a); this.a = x; } this.a[this.n++] = b & 255; }
  u16(v: number) { this.byte(v & 255); this.byte((v >> 8) & 255); }
  str(s: string) { for (let i = 0; i < s.length; i++) this.byte(s.charCodeAt(i)); }
  done() { return this.a.slice(0, this.n); }
}
