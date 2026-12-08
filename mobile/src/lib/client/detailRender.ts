/**
 * 🎨 상세페이지 디자인 이미지 그리기 (기획안 B단계) — 휴대폰 브라우저 캔버스에서 860px JPEG를 만든다.
 *
 * html-to-image(화면 → SVG → 캔버스) 대신 캔버스에 직접 그린다:
 *  - 아이폰 사파리에서 foreignObject 캡처가 글꼴·사진을 빠뜨리는 문제가 없다.
 *  - 미리보기와 올라가는 이미지가 같은 그림이다(미리보기 = 그 JPEG).
 *  - 라이브러리 추가 없음.
 * 사진은 휴대폰에서 고른 원본 파일만 쓴다(다른 사이트 이미지는 캔버스를 '오염'시켜 저장이 막힌다 — 기획안 8장).
 *
 * 글자 크기는 기획안 §15 규칙으로 고정(860px이 휴대폰에서 약 0.45배):
 *   본문 30px↑ · 작은 글씨 26px↑ · 섹션 제목 48~56px · 헤드카피 64px↑
 */
import { withBase } from '@/lib/basePath';
import type { Plan, Section } from './ddesign';

export const W = 860;
const PAD = 64;
const CW = W - PAD * 2;            // 글 폭 732
const MAX_H = 1500;                // 장당 최대 높이(사파리 캔버스·용량) — 넘으면 잘라 여러 장
const SEC_PAD = 88;
export const SIZE = { h1: 68, h2: 52, sub: 34, body: 32, item: 32, small: 26 } as const;

export interface Theme {
  label: string; bg: string; bg2: string; fg: string; sub: string;
  accent: string; accent2: string; onAccent: string; card: string; line: string; radius: number;
}

export const THEMES: Record<string, Theme> = {
  fresh_food: { label: '신선', bg: '#ffffff', bg2: '#f2f9ef', fg: '#1d2b1f', sub: '#4d5c50', accent: '#2f9e44', accent2: '#f08c00', onAccent: '#ffffff', card: '#ffffff', line: '#dcebd8', radius: 28 },
  warm_food: { label: '따뜻한', bg: '#fbf6ee', bg2: '#f3e8d6', fg: '#3b2a1a', sub: '#6b5643', accent: '#b5651d', accent2: '#e8a33d', onAccent: '#ffffff', card: '#fffdf9', line: '#e8d8c0', radius: 24 },
  premium: { label: '프리미엄', bg: '#10172a', bg2: '#17213a', fg: '#f5f1e6', sub: '#c9c2ae', accent: '#c9a24b', accent2: '#e6cf8f', onAccent: '#10172a', card: '#1c2742', line: '#2e3a57', radius: 10 },
  clean_living: { label: '깨끗한', bg: '#ffffff', bg2: '#eef6fc', fg: '#14283a', sub: '#4a5e70', accent: '#1c7ed6', accent2: '#22b8cf', onAccent: '#ffffff', card: '#ffffff', line: '#d6e6f3', radius: 20 },
  family: { label: '가족', bg: '#fffaf5', bg2: '#fdeee8', fg: '#3a2e3f', sub: '#6c5f72', accent: '#e8598b', accent2: '#74c0fc', onAccent: '#ffffff', card: '#ffffff', line: '#f4dbe3', radius: 40 },
  beauty: { label: '뷰티', bg: '#fdf8f6', bg2: '#f6ebe7', fg: '#3d2c2c', sub: '#7a6262', accent: '#b86f6f', accent2: '#d6b29b', onAccent: '#ffffff', card: '#ffffff', line: '#ecd9d2', radius: 16 },
};

// ── 글꼴 (Pretendard, /m/fonts — 공개 라이선스 OFL) ──
const FAM = 'PretendardD';
const FONT = `${FAM}, "Apple SD Gothic Neo", "Malgun Gothic", "Noto Sans KR", sans-serif`;
let fontsP: Promise<boolean> | null = null;
/** 글꼴을 한 번만 받는다. 실패해도 시스템 글꼴로 그린다(false 반환). */
export function loadFonts(): Promise<boolean> {
  if (fontsP) return fontsP;
  fontsP = (async () => {
    if (typeof FontFace === 'undefined') return false;
    const r = await Promise.all(([['400', 'Regular'], ['700', 'Bold'], ['800', 'ExtraBold']] as const).map(async ([w, n]) => {
      try {
        const f = new FontFace(FAM, `url(${withBase(`/fonts/Pretendard-${n}.subset.woff2`)})`, { weight: w });
        await f.load(); document.fonts.add(f); return true;
      } catch { return false; }
    }));
    return r.every(Boolean);
  })();
  return fontsP;
}

// ── 사진 ──
export type Pic = HTMLCanvasElement;
const picCache = new WeakMap<File, Promise<Pic>>();
/** 휴대폰 사진 → 긴 변 1400px 캔버스(그릴 때마다 원본 12MP를 다시 풀지 않게). */
export function filePic(f: File, maxEdge = 1400): Promise<Pic> {
  const hit = picCache.get(f);
  if (hit) return hit;
  const p = (async () => {
    const url = URL.createObjectURL(f);
    try {
      const img = await new Promise<HTMLImageElement>((res, rej) => {
        const i = new Image();
        i.onload = () => res(i);
        i.onerror = () => rej(new Error(`${f.name}: 사진을 열 수 없습니다`));
        i.src = url;
      });
      const k = Math.min(1, maxEdge / Math.max(img.naturalWidth, img.naturalHeight));
      const c = document.createElement('canvas');
      c.width = Math.round(img.naturalWidth * k); c.height = Math.round(img.naturalHeight * k);
      c.getContext('2d')!.drawImage(img, 0, 0, c.width, c.height);
      return c;
    } finally { URL.revokeObjectURL(url); }
  })();
  picCache.set(f, p);
  return p;
}

const urlCache = new Map<string, Promise<Pic>>();
/** data URL(서버가 넘긴 연출사진) → 캔버스. 같은 사진은 한 번만 푼다. */
export function urlPic(src: string): Promise<Pic> {
  const hit = urlCache.get(src);
  if (hit) return hit;
  const p = new Promise<Pic>((res, rej) => {
    const i = new Image();
    i.onload = () => {
      const c = document.createElement('canvas');
      c.width = i.naturalWidth; c.height = i.naturalHeight;
      c.getContext('2d')!.drawImage(i, 0, 0);
      res(c);
    };
    i.onerror = () => rej(new Error('연출사진을 열 수 없습니다'));
    i.src = src;
  });
  if (urlCache.size > 12) urlCache.clear();
  urlCache.set(src, p);
  return p;
}

/** 제품 사진의 대표색(채도 있는 색 중 가장 많은 색상대) — 톤 팔레트의 보조색으로 섞는다. 못 찾으면 null. */
export function pickColor(p: Pic): string | null {
  const n = 32, c = document.createElement('canvas');
  c.width = n; c.height = n;
  const x = c.getContext('2d')!;
  x.drawImage(p, 0, 0, n, n);
  const d = x.getImageData(0, 0, n, n).data;
  const bins = Array.from({ length: 12 }, () => ({ w: 0, h: 0, s: 0 }));
  for (let i = 0; i < d.length; i += 4) {
    const [h, s, l] = hsl(d[i], d[i + 1], d[i + 2]);
    if (s < 0.3 || l < 0.18 || l > 0.85) continue;
    const b = bins[Math.floor(h / 30) % 12];
    b.w += s; b.h += h * s; b.s += s * s;
  }
  const top = bins.reduce((a, b) => (b.w > a.w ? b : a));
  if (top.w < 6) return null;                       // 채도 있는 픽셀이 너무 적으면(흰 포장 등) 섞지 않는다
  const h = Math.round(top.h / top.w), s = Math.min(0.75, top.s / top.w);
  return `hsl(${h} ${Math.round(s * 100)}% 48%)`;
}
function hsl(r: number, g: number, b: number): [number, number, number] {
  r /= 255; g /= 255; b /= 255;
  const mx = Math.max(r, g, b), mn = Math.min(r, g, b), l = (mx + mn) / 2;
  if (mx === mn) return [0, 0, l];
  const dd = mx - mn, s = l > 0.5 ? dd / (2 - mx - mn) : dd / (mx + mn);
  const h = mx === r ? (g - b) / dd + (g < b ? 6 : 0) : mx === g ? (b - r) / dd + 2 : (r - g) / dd + 4;
  return [h * 60, s, l];
}

// ── 그리기 도구 (재기 → 같은 함수로 그리기) ──
type Wt = 400 | 700 | 800;
interface TOpt { size: number; weight?: Wt; color: string; align?: 'left' | 'center'; x?: number; w?: number; lh?: number; balance?: boolean }

/**
 * 줄바꿈 단위로 묶는다 — '한 끼', '3분 끓여', '1개 더'처럼 짧은 말·숫자는 다음 말과 떨어지면 어색하다(12/7).
 * 한 글자 말(한·두·각·더·꼭·잘·안 등)이나 숫자로만 된 말은 뒤 말과 붙여 한 덩어리로 다룬다.
 */
function chunks(para: string): string[] {
  const ws = para.split(/\s+/).filter(Boolean);
  const out: string[] = [];
  const short = (s: string) => Array.from(s).length === 1 || /^[\d.,~%+x×-]+$/.test(s);
  for (let i = 0; i < ws.length; i++) {
    let w = ws[i], last = w;
    while (i + 1 < ws.length && short(last)) { last = ws[++i]; w = `${w} ${last}`; }
    out.push(w);
  }
  return out;
}

function wrap(c: CanvasRenderingContext2D, text: string, w: number): string[] {
  const out: string[] = [];
  for (const para of String(text).split('\n')) {
    let line = '';
    for (const word of chunks(para)) {
      const cand = line ? `${line} ${word}` : word;
      if (c.measureText(cand).width <= w) { line = cand; continue; }
      if (line) out.push(line);
      line = '';
      if (c.measureText(word).width <= w) { line = word; continue; }
      for (const ch of Array.from(word)) {          // 한 단어가 한 줄보다 길면 글자 단위로
        if (line && c.measureText(line + ch).width > w) { out.push(line); line = ch; } else line += ch;
      }
    }
    out.push(line);
  }
  while (out.length > 1 && !out[out.length - 1]) out.pop();
  return out;
}

class G {
  y = 0;
  constructor(public c: CanvasRenderingContext2D, public draw: boolean, public t: Theme) {}
  font(size: number, weight: Wt) { this.c.font = `${weight} ${size}px ${FONT}`; }
  text(s: string, o: TOpt) {
    s = (s || '').trim();
    if (!s) return;
    const w = o.w ?? CW, x = o.x ?? PAD, lh = Math.round(o.size * (o.lh ?? 1.45));
    this.font(o.size, o.weight ?? 400);
    let ls = wrap(this.c, s, w);
    if ((o.balance || o.align === 'center') && ls.length > 1) {   // 가운데 글: 마지막 줄에 한 단어만 남지 않게 줄 길이를 고르게
      let lo = w * 0.5, hi = w;
      for (let k = 0; k < 8; k++) {
        const mid = (lo + hi) / 2;
        if (wrap(this.c, s, mid).length > ls.length) lo = mid; else hi = mid;
      }
      ls = wrap(this.c, s, hi);
    }
    if (this.draw) {
      const c = this.c;
      c.fillStyle = o.color; c.textBaseline = 'middle';
      c.textAlign = o.align === 'center' ? 'center' : 'left';
      ls.forEach((l, i) => c.fillText(l, o.align === 'center' ? x + w / 2 : x, this.y + i * lh + lh / 2));
    }
    this.y += ls.length * lh;
  }
  width(s: string, size: number, weight: Wt) { this.font(size, weight); return this.c.measureText(s).width; }
  space(n: number) { this.y += n; }
  measure(fn: () => void): number {
    const d = this.draw, y = this.y;
    this.draw = false; fn();
    const h = this.y - y;
    this.y = y; this.draw = d;
    return h;
  }
  rr(x: number, y: number, w: number, h: number, r: number, fill?: string, stroke?: string) {
    if (!this.draw) return;
    const c = this.c;
    r = Math.min(r, w / 2, h / 2);
    c.beginPath();
    c.moveTo(x + r, y); c.arcTo(x + w, y, x + w, y + h, r); c.arcTo(x + w, y + h, x, y + h, r);
    c.arcTo(x, y + h, x, y, r); c.arcTo(x, y, x + w, y, r); c.closePath();
    if (fill) { c.fillStyle = fill; c.fill(); }
    if (stroke) { c.strokeStyle = stroke; c.lineWidth = 2; c.stroke(); }
  }
  /** 안쪽을 먼저 재서 상자(카드)를 깔고 그 위에 내용을 그린다. */
  box(x: number, w: number, pad: number, fill: string, fn: () => void, stroke?: string, r = this.t.radius) {
    const y0 = this.y;
    const h = this.measure(() => { this.y += pad; fn(); this.y += pad; });
    this.rr(x, y0, w, h, r, fill, stroke);
    this.y = y0 + pad; fn(); this.y = y0 + h;
  }
  pic(p: Pic, maxW: number, maxH: number, r = this.t.radius, x0 = PAD, w0 = CW) {
    const k = Math.min(maxW / p.width, maxH / p.height);
    const dw = Math.round(p.width * k), dh = Math.round(p.height * k);
    const x = x0 + (w0 - dw) / 2;
    if (this.draw) {
      const c = this.c;
      c.save();
      if (r) { this.rr(x, this.y, dw, dh, r); c.clip(); }
      c.drawImage(p, x, this.y, dw, dh);
      c.restore();
    }
    this.y += dh;
  }
  pill(s: string, bg: string, fg: string) {
    const tw = this.width(s, SIZE.small, 700), h = 56, w = tw + 48, x = (W - w) / 2;
    this.rr(x, this.y, w, h, h / 2, bg);
    if (this.draw) {
      this.c.fillStyle = fg; this.c.textAlign = 'center'; this.c.textBaseline = 'middle';
      this.c.fillText(s, W / 2, this.y + h / 2 + 1);
    }
    this.y += h;
  }
  bar() { this.rr((W - 56) / 2, this.y, 56, 6, 3, this.t.accent2); this.y += 6; }
  dot(cx: number, cy: number, r: number, fill: string) {
    if (!this.draw) return;
    this.c.beginPath(); this.c.arc(cx, cy, r, 0, Math.PI * 2); this.c.fillStyle = fill; this.c.fill();
  }
  check(cx: number, cy: number, r: number) {
    this.dot(cx, cy, r, this.t.accent);
    if (!this.draw) return;
    const c = this.c;
    c.beginPath(); c.moveTo(cx - r * 0.42, cy + r * 0.02); c.lineTo(cx - r * 0.1, cy + r * 0.34); c.lineTo(cx + r * 0.45, cy - r * 0.3);
    c.strokeStyle = this.t.onAccent; c.lineWidth = r * 0.22; c.lineCap = 'round'; c.lineJoin = 'round'; c.stroke();
  }
  num(cx: number, cy: number, r: number, s: string) {
    this.dot(cx, cy, r, this.t.accent);
    if (!this.draw) return;
    this.font(30, 800);
    this.c.fillStyle = this.t.onAccent; this.c.textAlign = 'center'; this.c.textBaseline = 'middle';
    this.c.fillText(s, cx, cy + 1);
  }
}

// ── 섹션 블록 ──
interface RC { plan: Plan; pics: Pic[]; next: () => Pic | undefined; scene: (s: Section) => Pic | undefined; step: (u?: string) => Pic | undefined }

/** 섹션 머리: (이미지 위 문구 → 작은 알약) · 제목 · 본문 */
function head(g: G, s: Section, opt: { body?: boolean } = {}) {
  const t = g.t;
  if (s.overlay) { g.pill(s.overlay, t.accent, t.onAccent); g.space(28); } else { g.bar(); g.space(28); }
  g.text(s.title, { size: SIZE.h2, weight: 800, color: t.fg, align: 'center', lh: 1.3, balance: true });
  if (opt.body !== false && s.body) { g.space(22); g.text(s.body, { size: SIZE.body, color: t.sub, align: 'center', lh: 1.6 }); }
}
/** 🪄 AI 연출사진(있을 때만) — 섹션 머리 아래, 사진 밑에 '연출 이미지' 표시 */
function sceneImg(g: G, s: Section, rc: RC) {
  const p = rc.scene(s);
  if (!p) return;
  g.space(40);
  g.pic(p, CW, 760);
  g.space(14);
  g.text('연출 이미지', { size: SIZE.small, color: g.t.sub, align: 'center' });
}
const items = (s: Section) => s.items.map(i => i.trim()).filter(Boolean);
/** 단계 칸 — 🍳 단계 사진 한 장(sheet)이 있으면 '사진 + 번호 + 글'을 한 장 카드로, 없으면 STEP 칸 목록 */
function stepBoxes(g: G, s: Section, rc: RC) {
  const t = g.t;
  const list = items(s);
  const sh = s.sheet, p = rc.step(sh?.img);
  g.space(48);
  if (sh && p) {
    const { cols, rows } = sh;
    const k = CW / p.width, dh = Math.round(p.height * k), y0 = g.y;
    g.pic(p, CW, dh + 1);
    const cw = CW / cols, ch = dh / rows;
    // 칸마다 왼쪽 위에 번호 동그라미
    list.slice(0, cols * rows).forEach((_, i) => {
      const cx = PAD + (i % cols) * cw + 34, cy = y0 + Math.floor(i / cols) * ch + 34;
      g.dot(cx, cy, 24, t.accent);
      if (g.draw) {
        g.c.font = `800 28px ${FONT}`; g.c.fillStyle = t.onAccent;
        g.c.textAlign = 'center'; g.c.textBaseline = 'middle';
        g.c.fillText(String(i + 1), cx, cy + 1);
      }
    });
    g.space(14);
    g.text('연출 이미지', { size: SIZE.small, color: t.sub, align: 'center' });
    g.space(28);
    if (rows === 1 && list.length <= cols) {
      // 한 줄이면 사진 칸 바로 아래에 같은 폭으로 글
      const y1 = g.y; let yMax = y1;
      list.forEach((it, i) => {
        g.y = y1;
        g.text(`${i + 1}`, { size: SIZE.small, weight: 800, color: t.accent, x: PAD + i * cw + 8, w: cw - 16, align: 'center' });
        g.space(6);
        g.text(it, { size: cols >= 3 ? 26 : SIZE.item, color: t.fg, x: PAD + i * cw + 8, w: cw - 16, align: 'center', lh: 1.45 });
        yMax = Math.max(yMax, g.y);
      });
      g.y = yMax;
    } else {
      g.box(PAD, CW, 28, t.card, () => list.forEach((it, i) => {
        if (i) g.space(16);
        g.text(`${i + 1}. ${it}`, { size: SIZE.item, color: t.fg, x: PAD + 36, w: CW - 72, lh: 1.5 });
      }), t.line);
    }
    return;
  }
  list.forEach((it, i) => {
    if (i) g.space(20);
    g.box(PAD, CW, 32, t.card, () => {
      g.text(`STEP ${i + 1}`, { size: SIZE.small, weight: 800, color: t.accent, x: PAD + 36, w: CW - 72 });
      g.space(8);
      g.text(it, { size: SIZE.item, color: t.fg, x: PAD + 36, w: CW - 72, lh: 1.5 });
    }, t.line);
  });
}
function split2(it: string): [string, string] {
  const m = it.match(/^(.{1,40}?)\s*(?:—|–|:|：|\s-\s)\s*(.+)$/);
  return m ? [m[1].trim(), m[2].trim()] : [it, ''];
}
function bullets(g: G, list: string[], size: number = SIZE.item) {
  const t = g.t;
  list.forEach((it, i) => {
    if (i) g.space(18);
    const y0 = g.y, lh = Math.round(size * 1.5);
    g.dot(PAD + 10, y0 + lh / 2, 7, t.accent);
    g.text(it, { size, color: t.fg, x: PAD + 36, w: CW - 36, lh: 1.5 });
  });
}

const BLOCKS: Record<string, (g: G, s: Section, rc: RC) => boolean> = {
  hero(g, s, rc) {
    const t = g.t, p = rc.pics[0];
    if (s.overlay) { g.pill(s.overlay, t.accent, t.onAccent); g.space(32); }
    g.text(rc.plan.headline || s.title, { size: SIZE.h1, weight: 800, color: t.fg, align: 'center', lh: 1.28, balance: true });
    if (rc.plan.subcopy) { g.space(22); g.text(rc.plan.subcopy, { size: SIZE.sub, color: t.sub, align: 'center', lh: 1.5 }); }
    if (p) { g.space(52); g.pic(p, CW, 780); }
    if (s.body) { g.space(40); g.text(s.body, { size: SIZE.body, color: t.fg, align: 'center', lh: 1.6 }); }
    if (items(s).length) {                  // 핵심 3줄 요약 — 첫 화면에서 바로 판단하게
      g.space(36);
      g.box(PAD, CW, 30, t.card, () => {
        items(s).slice(0, 4).forEach((it, i) => {
          if (i) g.space(16);
          const y0 = g.y, lh = Math.round(SIZE.item * 1.45);
          g.check(PAD + 30 + 20, y0 + lh / 2, 20);
          g.text(it, { size: SIZE.item, weight: 700, color: t.fg, x: PAD + 30 + 58, w: CW - 60 - 58 });
        });
      }, t.line);
    }
    return true;
  },
  empathy(g, s, rc) {
    const t = g.t;
    head(g, s);
    sceneImg(g, s, rc);
    g.space(48);
    items(s).forEach((it, i) => {
      if (i) g.space(18);
      g.box(PAD, CW, 30, t.card, () => {
        const y0 = g.y, lh = Math.round(SIZE.item * 1.45);
        g.check(PAD + 30 + 22, y0 + lh / 2, 22);
        g.text(it, { size: SIZE.item, weight: 700, color: t.fg, x: PAD + 30 + 64, w: CW - 60 - 64 });
      }, t.line);
    });
    return true;
  },
  /** 공감 도입 — 큰 질문 + 원인·해결 한 줄씩 */
  problem(g, s, rc) {
    const t = g.t;
    if (s.overlay) { g.pill(s.overlay, t.accent, t.onAccent); g.space(28); }
    g.text('Q.', { size: 64, weight: 800, color: t.accent, align: 'center' });
    g.space(12);
    g.text(s.title, { size: SIZE.h2, weight: 800, color: t.fg, align: 'center', lh: 1.35, balance: true });
    sceneImg(g, s, rc);
    if (s.body) {
      g.space(44);
      g.box(PAD, CW, 36, t.card, () => g.text(s.body, { size: SIZE.body, color: t.fg, align: 'center', lh: 1.65 }), t.accent);
    }
    if (items(s).length) { g.space(32); bullets(g, items(s)); }
    return true;
  },
  /** 이런 분께는 안 맞아요 — 정직한 비추천(반품 줄이기) */
  fit(g, s) {
    const t = g.t;
    g.bar(); g.space(24);
    g.text(s.title || '이런 분께는 맞지 않아요', { size: 46, weight: 800, color: t.fg, align: 'center', lh: 1.3, balance: true });
    if (s.body) { g.space(20); g.text(s.body, { size: 30, color: t.sub, align: 'center', lh: 1.6 }); }
    if (items(s).length) {
      g.space(36);
      g.box(PAD, CW, 32, t.card, () => {
        items(s).forEach((it, i) => {
          if (i) g.space(18);
          const y0 = g.y, lh = Math.round(30 * 1.5);
          g.dot(PAD + 32 + 14, y0 + lh / 2, 14, t.line);
          g.text(it, { size: 30, color: t.fg, x: PAD + 32 + 44, w: CW - 64 - 44, lh: 1.5 });
        });
      }, t.line);
    }
    return true;
  },
  /** 브랜드 이야기 (자체 브랜드만) */
  story(g, s, rc) {
    const t = g.t;
    head(g, s, { body: false });
    sceneImg(g, s, rc);
    if (s.body) { g.space(40); g.text(s.body, { size: SIZE.body, color: t.fg, align: 'center', lh: 1.75 }); }
    if (items(s).length) { g.space(32); bullets(g, items(s)); }
    return true;
  },
  features(g, s, rc) {
    const t = g.t;
    head(g, s);
    sceneImg(g, s, rc);
    g.space(48);
    items(s).forEach((it, i) => {
      if (i) g.space(22);
      const [a, b] = split2(it);
      g.box(PAD, CW, 36, t.card, () => {
        const y0 = g.y, lh = Math.round(36 * 1.35);
        g.num(PAD + 36 + 28, y0 + lh / 2, 28, String(i + 1));
        const x = PAD + 36 + 80, w = CW - 72 - 80;
        g.text(a, { size: 36, weight: 800, color: t.fg, x, w, lh: 1.35 });
        if (b) { g.space(10); g.text(b, { size: 30, color: t.sub, x, w, lh: 1.5 }); }
      }, t.line);
    });
    return true;
  },
  photo(g, s, rc) {
    const t = g.t, p = rc.next();
    head(g, s, { body: false });
    if (p) { g.space(44); g.pic(p, CW, 900); }
    if (s.body) { g.space(36); g.text(s.body, { size: SIZE.body, color: t.sub, align: 'center', lh: 1.6 }); }
    if (items(s).length) { g.space(32); bullets(g, items(s)); }
    return true;
  },
  lifestyle(g, s, rc) {                  // 🪄 AI 연출사진 — 만든 사진이 있을 때만(없으면 빠진다)
    const t = g.t, p = rc.scene(s);
    if (!p) return false;
    if (s.title || s.overlay) { head(g, s, { body: false }); g.space(44); }
    g.pic(p, CW, 900);
    g.space(14);
    g.text('연출 이미지', { size: SIZE.small, color: t.sub, align: 'center' });   // 실제와 다르게 보이는 표시·광고 방지
    if (s.body) { g.space(28); g.text(s.body, { size: SIZE.body, color: t.sub, align: 'center', lh: 1.6 }); }
    return true;
  },
  howto(g, s, rc) {
    head(g, s);
    sceneImg(g, s, rc);
    stepBoxes(g, s, rc);
    return true;
  },
  recipe(g, s, rc) {                     // 🍳 활용 레시피·활용법 — 단계별 이미지가 있으면 단계 칸마다 넣는다
    const t = g.t;
    head(g, { ...s, overlay: s.overlay || '추천 활용법' });
    sceneImg(g, s, rc);
    stepBoxes(g, s, rc);
    g.space(20);
    g.text('참고용 활용 예시입니다' + (s.sheet || rc.scene(s) ? ' · 연출 이미지' : ''),
      { size: SIZE.small, color: t.sub, align: 'center' });
    return true;
  },
  size(g, s, rc) {
    const t = g.t, p = rc.pics[0];
    head(g, s);
    if (p) { g.space(44); g.pic(p, 560, 560); }
    if (items(s).length) {
      g.space(40);
      g.box(PAD, CW, 32, t.card, () => bullets(g, items(s)), t.line);
    }
    return true;
  },
  spec(g, s) {
    const t = g.t;
    head(g, s);
    const rows = items(s);
    if (!rows.length) return true;
    g.space(44);
    g.box(PAD, CW, 12, t.card, () => {
      rows.forEach((it, i) => {
        const [a, b] = split2(it);
        g.space(24);
        if (b) {
          const kw = 220;
          const h = g.measure(() => g.text(b, { size: 30, color: t.fg, x: PAD + 40 + kw, w: CW - 80 - kw }));
          const yk = g.y;
          g.text(a, { size: 28, weight: 700, color: t.sub, x: PAD + 40, w: kw - 20 });
          g.y = yk;
          g.text(b, { size: 30, color: t.fg, x: PAD + 40 + kw, w: CW - 80 - kw });
          g.y = Math.max(g.y, yk + h);
        } else {
          g.text(a, { size: 30, color: t.fg, x: PAD + 40, w: CW - 80 });
        }
        g.space(24);
        if (i < rows.length - 1) g.rr(PAD + 32, g.y, CW - 64, 2, 0, t.line);
      });
    }, t.line);
    return true;
  },
  costco(g, s) {
    const t = g.t;
    g.box(28, W - 56, 48, t.card, () => {          // 글(PAD 안쪽)과 테두리 사이를 띄운다
      head(g, s);
      if (items(s).length) { g.space(32); bullets(g, items(s), 30); }
    }, t.accent);
    return true;
  },
  notice(g, s) {
    const t = g.t;
    g.bar(); g.space(24);
    g.text(s.title || '배송·교환 안내', { size: 48, weight: 800, color: t.fg, align: 'center', lh: 1.3 });
    if (s.body) { g.space(20); g.text(s.body, { size: 30, color: t.sub, align: 'center', lh: 1.6 }); }
    if (items(s).length) { g.space(32); g.box(PAD, CW, 32, t.card, () => bullets(g, items(s), 30), t.line); }
    return true;
  },
};
function generic(g: G, s: Section) {
  head(g, s);
  if (items(s).length) { g.space(32); bullets(g, items(s)); }
  return true;
}

function rgb(h: string) { const n = parseInt(h.slice(1), 16); return [(n >> 16) & 255, (n >> 8) & 255, n & 255]; }
function lum(h: string) { const [r, g, b] = rgb(h); return (0.299 * r + 0.587 * g + 0.114 * b) / 255; }
function shade(h: string, f: number) {
  return '#' + rgb(h).map(c => Math.max(0, Math.min(255, Math.round(c + 255 * f))).toString(16).padStart(2, '0')).join('');
}

export interface Rendered { type: string; title: string; jpeg: string; w: number; h: number }

/**
 * 기획안 → 섹션별 860px JPEG(data URL). 한 섹션이 1,500px을 넘으면 잘라 여러 장으로.
 * pics: 휴대폰 제품 사진(첫 장이 대표). mix: 제품 대표색을 보조색으로 섞을지.
 */
export interface KitColors { accent?: string; accent2?: string; bg?: string }

export async function renderDesign(plan: Plan, pics: Pic[], opt: { tone?: string; mix?: boolean; kit?: KitColors | null } = {}): Promise<Rendered[]> {
  await loadFonts();
  const base = THEMES[opt.tone || plan.tone] || THEMES.clean_living;
  const mc = opt.mix && pics[0] ? pickColor(pics[0]) : null;
  let t: Theme = mc ? { ...base, accent2: mc } : base;
  // 🏷 브랜드 키트 색이 있으면 톤 색보다 우선(E단계). 배경을 바꾸면 보조 배경도 같이 맞춘다.
  const k = opt.kit;
  if (k?.accent) t = { ...t, accent: k.accent, onAccent: lum(k.accent) > 0.6 ? '#1a1a1a' : '#ffffff' };
  if (k?.accent2) t = { ...t, accent2: k.accent2 };
  if (k?.bg) t = { ...t, bg: k.bg, bg2: shade(k.bg, lum(k.bg) > 0.5 ? -0.05 : 0.08) };
  let pi = 0;
  const scenes = new Map<string, Pic>();
  for (const s of plan.sections) if (s.image && !scenes.has(s.image)) scenes.set(s.image, await urlPic(s.image));
  for (const s of plan.sections) if (s.sheet?.img && !scenes.has(s.sheet.img)) scenes.set(s.sheet.img, await urlPic(s.sheet.img));
  const rc: RC = {
    plan, pics, scene: s => (s.image ? scenes.get(s.image) : undefined), step: u => (u ? scenes.get(u) : undefined),
    next: () => pics.length ? pics[pics.length > 1 ? 1 + (pi++ % (pics.length - 1)) : 0] : undefined,
  };
  const scratch = document.createElement('canvas').getContext('2d')!;
  const out: Rendered[] = [];
  let alt = 0;
  for (const s of plan.sections) {
    const fn = BLOCKS[s.type] || generic;
    const bg = s.type === 'hero' ? t.bg : s.type === 'notice' ? t.bg2 : (alt++ % 2 ? t.bg : t.bg2);
    // 1) 재기 (사진 순서도 같게 하려고 사진 카운터를 되돌린다)
    const pi0 = pi;
    const gm = new G(scratch, false, t);
    gm.y = SEC_PAD;
    if (!fn(gm, s, rc)) { pi = pi0; continue; }
    const h = Math.ceil(gm.y + SEC_PAD);
    pi = pi0;
    // 2) 그리기
    const cv = document.createElement('canvas');
    cv.width = W; cv.height = h;
    const c = cv.getContext('2d')!;
    c.fillStyle = bg; c.fillRect(0, 0, W, h);
    const g = new G(c, true, t);
    g.y = SEC_PAD;
    fn(g, s, rc);
    // 3) 길면 잘라서
    for (let y = 0; y < h; y += MAX_H) {
      const ph = Math.min(MAX_H, h - y);
      let piece = cv;
      if (h > MAX_H) {
        piece = document.createElement('canvas');
        piece.width = W; piece.height = ph;
        piece.getContext('2d')!.drawImage(cv, 0, y, W, ph, 0, 0, W, ph);
      }
      let q = 0.85, jpeg = piece.toDataURL('image/jpeg', q);
      while (jpeg.length > 700_000 && q > 0.6) { q -= 0.08; jpeg = piece.toDataURL('image/jpeg', q); }   // 장당 약 0.5MB 이하
      out.push({ type: s.type, title: s.title, jpeg, w: W, h: ph });
    }
    // 🎞 움직이는 GIF는 캔버스에 그리면 멈추므로 그대로 따로 한 장
    if (s.clip?.img) out.push({ type: s.type, title: s.title, jpeg: s.clip.img, w: s.clip.w, h: s.clip.h });
  }
  return out;
}

/** 이미지만으로는 검색·화면낭독기가 못 읽으니 핵심 글을 HTML 글자로도 남긴다(기획안 §4.6). */
export function designText(plan: Plan): string {
  const out = [plan.headline, plan.subcopy].map(x => (x || '').trim()).filter(Boolean);
  for (const s of plan.sections) {
    if ((s.type === 'problem' || s.type === 'story') && (s.title || s.body)) {
      out.push([s.title, s.body].map(x => (x || '').trim()).filter(Boolean).join('\n'));
    } else if (s.type === 'features' || s.type === 'empathy' || s.type === 'fit') {
      const it = s.items.map(x => x.trim()).filter(Boolean);
      if (it.length) out.push([s.title.trim(), ...it.map(x => `· ${x}`)].filter(Boolean).join('\n'));
    } else if (s.type === 'recipe') {
      const it = s.items.map(x => x.trim()).filter(Boolean);
      if (it.length) out.push([s.title.trim(), s.body.trim(), ...it.map((x, i) => `${i + 1}. ${x}`)].filter(Boolean).join('\n'));
    }
  }
  return out.join('\n\n');
}
