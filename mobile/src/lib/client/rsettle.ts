/**
 * 영수증 정산 API 클라이언트 — 파이썬 API(/api/rsettle/*)를 부른다.
 * 매칭·금액 계산·정산은 전부 파이썬(receipt_settle_service)이 한다.
 * 작업본은 서버 DB에 저장돼 새로고침·재시작에도 남는다.
 */
import { call } from './billing';

export interface RsRow {
  username: string; name: string; order_no: string; order_date: string;
  product_name: string; costco_no: string; qty: number; unit_price: number; list_price: number;
  amount: number; prev_cost: number; via: string; via_label: string; memo: string;
  stock_owner: string; edited: boolean; flag: string; ok: boolean;
  /** 묶음(주문 1건이 쓴 영수증 팩 수) · 소분 */
  pack?: number; split_qty?: number;
}
export interface RsReceiptOpt { costco_no: string; name: string; price: number; qty: number; used: number }
export interface RsUser { username: string; name: string; count: number; amount: number; unmatched: number }
export interface RsUnmatched {
  username: string; name: string; order_no: string; recipient: string; product_name: string;
  qty: number; carried_from: string; pre: string;
}
export interface RsMoney {
  receipt_total: number; receipt_bill: number; stock_in: number; returned: number; undecided: number;
  bill_total: number; self_stock: number; other_stock: number; manual: number; online: number;
  owners: { username: string; amount: number }[];
}
export interface RsView {
  date: string; receipt_count: number; matched: boolean; names: Record<string, string>;
  matched_at?: string; updated_at?: string; updated_by?: string;
  rows?: RsRow[]; users?: RsUser[]; unmatched_orders?: RsUnmatched[];
  unmatched_receipt?: { costco_no: string; name: string; price: number; qty: number }[];
  money?: RsMoney; paid_invoices?: { username: string; name: string; amount: number }[];
  late_dispatch?: { username: string; name: string; order_no: string }[];
  undecided?: number; total?: number; notes?: Record<string, number>; receipt_changed?: string;
  unmatched_detail?: { orders: RsUnmatchedDetail[]; owners: RsOwner[]; error?: string };
  assign?: { rows: RsAssignRow[]; error: string };
  receipt_opts?: RsReceiptOpt[];
  manual_dup?: { username: string; name: string; order_no: string; product_name: string; costco_no: string; amount: number }[];
}
export interface RsUnmatchedDetail {
  username: string; name: string; order_no: string; recipient: string; product_name: string;
  qty: number; carried_from: string; pre: string; stock_no: string;
  /** 🔁 추가 배송이면 처음 보낸 날짜(이미 정산된 주문번호로 또 나간 상자) */
  extra?: string;
  auto_owner: string; auto_amount: number; receipt_price: number;
  stock: { owner: string; name: string; qty: number; cost: number }[];
  candidate: { costco_no: string; name: string; price: number } | null;
  guess_no: string; guess_unit: number; guess_src: string; split_qty: number;
}
export interface RsOwner { username: string; name: string; in_ledger: boolean }
export interface RsAssignRow {
  costco_no: string; name: string; price: number; list_price: number; receipt_qty: number;
  packs_left: number; split_qty: number; kind: string; requester: string; requester_name: string;
}
export interface UnmatchedDecision {
  username: string; order_no: string; how: 'stock' | 'amount' | 'receipt' | 'link' | 'skip';
  owner?: string; qty?: number; amount?: number; memo?: string; costco_no?: string;
}
export interface ReceiptRow {
  receipt_date: string; costco_no: string; name: string; qty: number;
  list_price: number; discount: number; unit_price: number;
}
export interface ParseJob { running: boolean; lines: string[]; error: string; started: string;
  result: { rows: ReceiptRow[]; fails: { file: string; error: string }[];
            /** 읽은 사진 영수증 키 'date|time|total|txn|승인|회원' — 따로 올린 영수증끼리 같은지 가린다 */
            receipts?: string[];
            /** 사람이 볼 알림 — snap: 자동 교정 · discount: 품목에 못 붙인 할인 · info: 회전·보정 등 */
            notes?: ReceiptNote[] } | null }
export interface ReceiptNote { kind: 'snap' | 'discount' | 'info'; file: string; text: string }
export interface PriceRow { costco_no: string; name: string; prev: number; price: number; result: string }
export interface ReceiptSaved {
  count: number; new: number; updated: number; removed: number; priced: number; price_skip: number;
  filled: number; fill_date: string; dates: string[];
  price_rows?: PriceRow[]; price_skips?: { name: string; why: string }[];
}
export interface ReceiptCheck {
  count: number; dropped: number; filled: number; fill_date: string; dates: string[]; qty: number; amount: number;
  outliers: { name: string; qty: number; unit_price: number; amount: number; why: string }[];
}
export interface RowAction {
  username: string; order_no: string; action: 'ok' | 'unok' | 'stock' | 'cut' | 'edit' | 'fix';
  qty?: number; amount?: number; memo?: string;
  pack?: number; costco_no?: string; unit_price?: number; save_pack?: boolean;
  /** fix — 재고 출고 줄을 그날 영수증으로 산 것으로 바꾸기 */
  to_receipt?: boolean;
}
export interface FinalizeRes {
  saved: number; applied: number; users: number; total: number; dropped: number; learned: number;
  stock: Record<string, number>;
}

const B = '/api/rsettle';
export const rsettle = {
  day: (d: string) => call<RsView>('GET', `${B}/day/${d}`),
  match: (d: string, carry_days = 0) => call<RsView>('POST', `${B}/day/${d}/match`, { carry_days }),
  rows: (d: string, actions: RowAction[]) =>
    call<RsView & { result: { cut: number; edited: number; ok: number } }>('POST', `${B}/day/${d}/rows`, { actions }),
  finalize: (d: string, replace: boolean) => call<FinalizeRes>('POST', `${B}/day/${d}/finalize`, { replace }),
  unmatched: (d: string, decisions: UnmatchedDecision[]) =>
    call<RsView & { result: { added: number; amount: number; skipped: number; zero: number; no_ledger: string[]; loans: number; borrowed: number; credited: number; borrow_amount: number; borrow_short: { order_no: string; name: string; owner: string; short: number }[]; borrow_error: string; borrow_paid_blocked: string[] } }>(
      'POST', `${B}/day/${d}/unmatched`, { decisions }),
  assign: (d: string, mode: 'bill' | 'stock' | 'return', username: string, picks: { costco_no: string; packs: number; memo?: string }[], bill_stock = true) =>
    call<RsView & { result: { mode: string; count: number; amount: number; skipped?: number; failed?: string[]; dupe?: { name: string; owner: string; have: number }[] } }>(
      'POST', `${B}/day/${d}/assign`, { mode, username, picks, bill_stock }),
  receipt: (d: string) => call<{ rows: ReceiptRow[] }>('GET', `${B}/day/${d}/receipt`),
  receiptDates: () => call<{ dates: { date: string; count: number }[] }>('GET', `${B}/receipt/dates`),
  parseStart: (files: { name: string; content_b64: string }[], fresh = false) => call<{ job: string }>('POST', `${B}/receipt/parse`, { files, fresh }),
  parseStatus: (job: string) => call<ParseJob>('GET', `${B}/receipt/parse/${job}`),
  receiptCheck: (d: string, rows: ReceiptRow[]) => call<ReceiptCheck>('POST', `${B}/day/${d}/receipt/check`, { rows }),
  receiptSave: (d: string, rows: ReceiptRow[]) =>
    call<ReceiptSaved>('POST', `${B}/day/${d}/receipt/save`, { rows }),
  manualMatch: (d: string, picks: { username: string; order_no: string; costco_no: string; qty: number; amount?: number }[]) =>
    call<RsView & { result: { added: number; amount: number } }>('POST', `${B}/day/${d}/manual-match`, { picks }),
  adminAdd: (d: string, x: { username: string; costco_no?: string; name?: string; qty: number; amount?: number; memo?: string }) =>
    call<RsView & { result: { added: number; amount: number; name: string } }>('POST', `${B}/day/${d}/admin-add`, x),
  receiptDelete: (d: string) => call<{ deleted: number }>('POST', `${B}/day/${d}/receipt/delete`, {}),
};

// ── 발송 파일 ──
export interface DispUnknown { idx: number; row: number; order_no: string; recipient: string; product_name: string;
  qty: number; tracking_no: string; dispatched_at: string; sender: string; why: string; pre: string }
export interface DispShip { username: string; naver: number; coupang: number; market?: number; done: number; no_trk: number;
  naver_key: boolean; coupang_key: boolean; state: string; sendable: number }
export interface DispSummary { users: { username: string; count: number; same: number; other: number; new: number }[];
  other_dates: { date: string; count: number }[]; total: number; new_total: number; ship: DispShip[] }
export interface DispPreview {
  token: string; error?: string; files: { file: string; rows: number }[]; bad: { file: string; error: string }[];
  notes?: string[]; columns?: Record<string, string>; dates?: { date: string; count: number }[]; default_date?: string;
  dup_owner?: number; external?: number; already_saved?: number;
  combined?: { username: string; with: string; order_no: string; recipient: string; product_name: string; tracking_no: string }[];
  not_shipped?: { username: string; order_no: string; recipient: string; product_name: string; tracking_no: string; why: string }[];
  unknown?: DispUnknown[]; summary?: DispSummary; couriers?: string[];
}
export interface DispSaveRes { saved: Record<string, number>; total: number; skipped: number; moved?: number; bad?: number;
  detail: Record<string, string>[] }
export interface ShipRes { [u: string]: { naver_ok: number; naver_fail: number; coupang_ok: number; coupang_fail: number;
  market_ok?: number; market_fail?: number;
  errors: string[]; fails: Record<string, string>[] } }
export interface Job<T> { running: boolean; lines: string[]; error: string; started: string; result: T | null }

export const dispatch = {
  preview: (files: { name: string; content_b64: string }[]) => call<DispPreview>('POST', `${B}/dispatch/preview`, { files }),
  summary: (token: string, date: string) => call<DispSummary>('GET', `${B}/dispatch/${token}/summary?date=${date}`),
  save: (token: string, date: string, o: { skip_existing: boolean; use_row_date: boolean; move_wrong_date: boolean; drop_combined?: string[] }) =>
    call<DispSaveRes>('POST', `${B}/dispatch/${token}/save`, { date, ...o }),
  unknown: (token: string, date: string, assign: { idx: number; username: string; qty?: number }[],
    o: { skip_existing: boolean; use_row_date: boolean; move_wrong_date: boolean }) =>
    call<DispSaveRes>('POST', `${B}/dispatch/${token}/unknown`, { date, assign, ...o }),
  manual: (date: string, rows: { username: string; order_no?: string; tracking_no?: string; recipient?: string; product_name?: string; qty?: number; courier?: string }[]) =>
    call<DispSaveRes>('POST', `${B}/dispatch/manual`, { date, rows }),
  ship: (token: string, date: string, users: string[], courier: string) =>
    call<{ job: string }>('POST', `${B}/dispatch/${token}/ship`, { date, users, courier, agree: true }),
  job: <T,>(job: string) => call<Job<T>>('GET', `${B}/job/${job}`),
};

/** 파일 → base64 (data: 머리 없이) */
export function fileToB64(f: File): Promise<string> {
  return new Promise((ok, bad) => {
    const r = new FileReader();
    r.onload = () => ok(String(r.result).split(',')[1] || '');
    r.onerror = () => bad(r.error);
    r.readAsDataURL(f);
  });
}

// ── ① 발송 현황 (rsettle_dispatch_ops) ──
export interface DcRow { username: string; name: string; orders: number; dispatched: number; pending: number; online_dropped: number }
export interface DcOnline { username: string; name: string; order_no: string; recipient: string; product_name: string;
  qty: number; unit_price: number; amount: number; memo: string; in_work: boolean }
export interface DcView { date: string; rows: DcRow[]; self_users: { username: string; name: string }[];
  include_self: boolean; early: boolean; online: DcOnline[] }
export interface DcPending { order_no: string; recipient: string; product_name: string; qty: number;
  costco_no: string; product_no: string; online_price: number; store_price: number }
export interface DcSent { order_no: string; recipient: string; product_name: string; qty: number;
  tracking_no: string; courier: string; platform: string }

export const dcov = {
  view: (d: string) => call<DcView>('GET', `${B}/day/${d}/dispatch`),
  pending: (d: string, u: string) =>
    call<{ rows: DcPending[]; online_dropped: number }>('GET', `${B}/day/${d}/dispatch/pending?username=${encodeURIComponent(u)}`),
  sent: (d: string, u: string) => call<{ rows: DcSent[] }>('GET', `${B}/day/${d}/dispatch/sent?username=${encodeURIComponent(u)}`),
  unmark: (d: string, username: string, order_nos: string[]) =>
    call<{ removed: number; stock_restored: number }>('POST', `${B}/day/${d}/dispatch/unmark`, { username, order_nos }),
  dates: (u: string) => call<{ dates: string[] }>('GET', `${B}/dispatch-dates?username=${encodeURIComponent(u)}`),
  includeSelf: (d: string, on: boolean) => call<{ include_self: boolean }>('POST', `${B}/day/${d}/include-self`, { on }),
  pull: (d: string, usernames: string[]) =>
    call<{ saved: number; not_shipped: number; parts: string[] }>('POST', `${B}/day/${d}/dispatch/pull`, { usernames }),
  mark: (d: string, username: string, orders: { order_no: string; recipient?: string; product_name?: string; tracking_no?: string }[]) =>
    call<{ saved: number }>('POST', `${B}/day/${d}/dispatch/mark`, { username, orders }),
  onlineMark: (d: string, username: string, picks: { order_no: string; qty: number; unit_price: number; memo?: string }[]) =>
    call<{ saved: number; amount: number; in_work: boolean }>('POST', `${B}/day/${d}/online/mark`, { username, picks }),
  onlineUnmark: (d: string, items: { username: string; order_no: string }[]) =>
    call<{ removed: number }>('POST', `${B}/day/${d}/online/unmark`, { items }),
  move: (username: string, order_nos: string[], from_date: string, to_date: string) =>
    call<{ moved: number; merged: number }>('POST', `${B}/dispatch/move`, { username, order_nos, from_date, to_date }),
};

/** 표 → CSV 내려받기(엑셀에서 한글이 깨지지 않게 BOM) */
export function downloadCsv(name: string, rows: Record<string, unknown>[]) {
  if (!rows.length) return;
  const cols = Object.keys(rows[0]);
  const esc = (v: unknown) => { const s = String(v ?? ''); return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s; };
  const txt = '\ufeff' + [cols.join(','), ...rows.map(r => cols.map(c => esc(r[c])).join(','))].join('\n');
  const a = document.createElement('a');
  a.href = URL.createObjectURL(new Blob([txt], { type: 'text/csv' }));
  a.download = name; a.click(); URL.revokeObjectURL(a.href);
}

// ── ↩️ 반품요청 ──
export interface RtRow { id: number; settle_date: string; costco_no: string; product_name: string; qty: number;
  unit_price: number; amount: number; reason: string; status: string; status_label: string; older: boolean }
export interface RtView { rows: RtRow[]; older: RtRow[] }
export const rret = {
  list: (d: string) => call<RtView>('GET', `${B}/day/${d}/returns`),
  done: (d: string, ids: number[]) => call<RtView & { done: number }>('POST', `${B}/day/${d}/returns/done`, { ids }),
  cancel: (d: string, ids: number[]) => call<RtView & { removed: number }>('POST', `${B}/day/${d}/returns/cancel`, { ids }),
};

// ── ④ 확정 미리보기 ──
export interface FzPreview {
  users: { username: string; name: string; goods: number; ship_count: number; online: number; unhandled: number }[];
  total: number; gone: { username: string; name: string; order_no: string; product_name: string; amount: number }[];
  gone_amount: number; already: { count: number; amount: number };
  open_days: { date: string; rows: number; amount: number; unmatched: number; updated_at: string; updated_by: string }[];
}
export const rfz = {
  preview: (d: string) => call<FzPreview>('GET', `${B}/day/${d}/finalize/preview`),
};
