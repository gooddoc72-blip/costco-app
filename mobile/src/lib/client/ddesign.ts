/**
 * 🎨 상세페이지 기획안 API 클라이언트 — 파이썬 API(/api/nreg/design/*).
 * 사실표·프롬프트 조립·AI 호출·검사(금지어·사실표에 없는 숫자)는 전부 파이썬(detail_design)이 한다.
 * 작업 결과는 사진 등록과 같은 작업표(/api/nreg/job/{id})로 기다린다.
 */
import { call, getBlob } from './billing';
import { Img, Delivery } from './nreg';

export interface Fact { id: string; k: string; v: string; src: string }
export interface Section {
  type: string; title: string; body: string; items: string[];
  overlay: string; visual: string; facts: string[];
  image?: string;          // 🪄 AI 연출사진(data URL, lifestyle) — 화면에만 있고 검사·글로 보낼 때는 뺀다
  ref?: number;            // 연출사진 참고 사진(제품 사진 번호, 예: 포장 사용법 면) — 화면에만
  refData?: string;        // 📷 이 섹션에 따로 붙인 사진(data URL) — 글 읽기·연출 참고용, 화면에만
  sheet?: StepSheet;       // 🍳 단계 전체를 칸으로 나눈 AI 사진 1장 — 글은 그릴 때 얹는다. 화면에만
  clip?: Clip;             // 🎞 AI 영상에서 자른 움직이는 GIF — 이 섹션 바로 뒤에 한 장으로 넣는다. 화면에만
}
/** 🎞 움직이는 GIF(data URL) */
export interface Clip { img: string; w: number; h: number; kb: number }
/** 🍳 단계 사진 한 장 — cols×rows 칸, 앞에서부터 n칸이 단계(남는 칸은 완성 장면) */
export interface StepSheet { img: string; cols: number; rows: number; n: number }
export interface Plan {
  tone: string; target: string; headline: string; headline_alts: string[]; subcopy: string;
  sections: Section[]; missing: string[]; risk_notes: string[];
}
export interface Check { level: 'bad' | 'warn' | 'info'; where: string; msg: string }
export interface PlanResult {
  plan: Plan; checks: Check[]; facts: Fact[]; version: number; cat_key: string; provider: string;
  log_id: number | null; mode?: 'quick' | 'agency'; meeting?: Meeting[]; kit?: BrandKit | null;
}
/** 🏢 에이전시 모드 회의록 한 줄 (D단계) */
export interface Meeting { role: string; provider: string; out: Record<string, unknown> }
/** 🏷 브랜드 키트 (E단계, 관리자가 만든다) */
export interface BrandKit {
  id: string; name: string; story: string; voice: string; must: string[]; banned: string[];
  accent: string; accent2: string; bg: string;
}
export interface PerfItem {
  kind: 'design' | 'renewal'; date: string; origin_no: string; name: string; imgs: number;
  before: { orders: number; qty: number; amount: number }; after: { orders: number; qty: number; amount: number };
  after_days: number; per_day_before: number; per_day_after: number | null; change_pct: number | null; complete: boolean;
}
export interface DesignMeta {
  tones: Record<string, string>; sections: Record<string, string>;
  sources: Record<string, string>; categories: Record<string, string>; is_admin: boolean; kits?: BrandKit[];
}
export interface PromptLayers {
  role: string; common: string; story: string; tone_guide: string; scene: string;
  brief: string; artdir: string; review: string;   // 🏢 에이전시 모드 단계별 지시 (12/8)
  source: Record<string, string>; category: Record<string, string>;
}
export interface RenewalProduct {
  origin_no: string; name: string; sale: number; cat_full: string; brand: string; manufacturer: string;
  seller_code: string; photos: string[]; detail_html: string; detail_text: string; detail_imgs: string[];
  diagnosis: { level: 'bad' | 'warn' | 'info' | 'good'; msg: string }[];
  extra_facts: { k: string; v: string; src: string }[];
}
export interface RenewalBackup {
  id: number; created_at: string; origin_no: string; name: string; design_imgs: number;
  status: 'pending' | 'applied' | 'failed' | 'restored'; restored_at: string | null;
}
export interface PromptCfg { version: number; at: string; by: string; layers: PromptLayers; banned: string[] }

export interface PlanReq {
  image: Img; name: string; volume: string; brand: string; manufacturer: string; cat_full: string;
  sale_price: number; delivery: Delivery | null; spec_rows: string[][];
  extra_facts?: { k: string; v: string; src?: string }[]; source: string; extra: string;
  mode?: 'quick' | 'agency'; kit_id?: string;
}

const B = '/api/nreg/design';
/** 연출사진(수 MB)은 검사·글 만들기에 필요 없다 — 보낼 때 뺀다 */
const lean = (p: Plan): Plan => ({ ...p, sections: p.sections.map(({ image: _i, ref: _r, refData: _d, sheet: _st, clip: _cl, ...s }) => s) });
export const ddesign = {
  /** 🖼 디자인 이미지 1장(860px JPEG) → 네이버 이미지 주소. 등록 직전에 한 장씩. */
  upload: (jpeg_b64: string, i: number, ext = 'jpg') =>
    call<{ url: string }>('POST', `${B}/upload`, { image: { name: `design${i}.${ext}`, content_b64: jpeg_b64 } }),
  renewalLoad: (no: string) => call<RenewalProduct>('GET', `${B}/renewal/load/${encodeURIComponent(no)}`),
  renewalImg: (u: string) => call<{ data: string }>('GET', `${B}/renewal/img?u=${encodeURIComponent(u)}`),
  renewalApply: (b: { origin_no: string; design_imgs: string[]; design_text: string; keep_old: boolean; log_id: number | null; tone: string }) =>
    call<{ ok: boolean; backup_id: number; origin_no: string }>('POST', `${B}/renewal/apply`, b),
  renewalHistory: () => call<{ items: RenewalBackup[] }>('GET', `${B}/renewal/history`),
  renewalRestore: (id: number) => call<{ ok: boolean; origin_no: string }>('POST', `${B}/renewal/restore/${id}`),
  meta: () => call<DesignMeta>('GET', `${B}/meta`),
  plan: (r: PlanReq) => call<{ job: string }>('POST', `${B}/plan`, r),
  check: (plan: Plan, facts: Fact[], kit_id = '') => call<{ checks: Check[] }>('POST', `${B}/check`, { plan: lean(plan), facts, kit_id }),
  kits: () => call<{ kits: BrandKit[] }>('GET', `${B}/kits`),
  saveKit: (k: Partial<BrandKit>) => call<{ kit: BrandKit }>('POST', `${B}/kits`, k),
  deleteKit: (id: string) => call<{ ok: boolean }>('POST', `${B}/kits/${encodeURIComponent(id)}/delete`),
  performance: (days = 14) => call<{ days: number; items: PerfItem[] }>('GET', `${B}/performance?days=${days}`),
  text: (plan: Plan, facts: Fact[]) => call<{ text: string }>('POST', `${B}/text`, { plan: lean(plan), facts }),
  /** 🪄 연출사진 1장(약 55원) — 작업 id */
  scene: (image: Img, name: string, visual: string, tone: string, context = '', ref: Img | null = null) =>
    call<{ job: string }>('POST', `${B}/scene`, { image, name, visual, tone, context, ref }),
  /** 🎬 AI 영상 — 작업 id. 결과 {id, seconds, size_kb} */
  video: (b: { image: Img; name: string; scene: string; tone: string; duration: number; aspect: string; sound: string; kind?: string }) =>
    call<{ job: string }>('POST', `${B}/video`, b),
  videoBlob: (id: string) => getBlob(`${B}/video/${encodeURIComponent(id)}`),
  /** ✨ 섹션 본문 → '사진 연출 지시' 예시 문장 */
  visual: (b: { name: string; type: string; title: string; body: string; tone: string; ref: boolean }) =>
    call<{ visual: string }>('POST', `${B}/visual`, b),
  /** 📦 포장 사진(뒷면·옆면) → 즐기는 법·특징 사실 행 — 작업 id */
  pkg: (images: Img[]) => call<{ job: string }>('POST', `${B}/package`, { images }),
  /** 📷 섹션 사진 → 그 섹션 글 + 사실표 행 (작업) */
  sectionRead: (image: Img, name: string, type: string) =>
    call<{ job: string }>('POST', `${B}/section-read`, { image, name, type }),
  /** 🍳 레시피(식품)·활용법 아이디어 — 작업. 결과 {ideas: [{title, body, items, visual}]} */
  uses: (name: string, cat: string, facts: string[], count = 3) =>
    call<{ job: string }>('POST', `${B}/uses`, { name, cat, facts, count }),
  /** 🍳 단계 전체를 칸으로 나눈 연출사진 1장(약 55원) — 작업. 결과 {sheet, cols, rows, n} */
  steps: (image: Img, name: string, steps: string[], title: string, tone: string, ref: Img | null = null) =>
    call<{ job: string }>('POST', `${B}/steps`, { image, name, steps, title, tone, ref }),
  prompts: () => call<{ cfg: PromptCfg; default: PromptCfg; history: { version: number; at: string; by: string }[] }>('GET', `${B}/prompts`),
  save: (layers: PromptLayers, banned: string[]) => call<{ cfg: PromptCfg }>('POST', `${B}/prompts`, { layers, banned }),
  rollback: (v: number) => call<{ cfg: PromptCfg }>('POST', `${B}/prompts/rollback/${v}`),
  preview: (source: string, cat: string) =>
    call<{ system: string; user: string }>('GET', `${B}/prompts/preview?source=${source}&cat=${cat}`),
};
