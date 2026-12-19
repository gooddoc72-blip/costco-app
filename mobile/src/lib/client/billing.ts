/**
 * 정산·청구 API 클라이언트 — 파이썬 API(/api/billing/*)를 부른다.
 *
 * ⚠️ withBase를 쓰지 않는다. /m 아래 Next 라우트가 아니라 nginx가 /api/ 를
 *    FastAPI로 넘긴다. 돈 계산은 전부 파이썬(db_settle·db_deposit) 쪽에 있다 —
 *    여기서 금액을 다시 계산하지 않는다.
 *
 * 로그인: /m 로그인 쿠키(sid)를 그대로 쓰고, Streamlit에서 ?sid=로 넘어오면
 *    그 토큰을 Bearer로 보낸다(Streamlit 로그인 그대로 이어서 쓰기).
 */
import { withBase } from '@/lib/basePath';

const TOKEN_KEY = 'billing_sid';

function token(): string {
  if (typeof window === 'undefined') return '';
  const q = new URLSearchParams(window.location.search).get('sid');
  if (q) {
    try { sessionStorage.setItem(TOKEN_KEY, q); } catch { /* 저장 못 해도 이번 요청은 된다 */ }
    return q;
  }
  try { return sessionStorage.getItem(TOKEN_KEY) || ''; } catch { return ''; }
}

export class ApiError extends Error {
  status: number;
  constructor(status: number, msg: string) { super(msg); this.status = status; }
}

export async function call<T>(method: 'GET' | 'POST', path: string, body?: unknown): Promise<T> {
  const t = token();
  const res = await fetch(path, {
    method,
    credentials: 'include',
    cache: 'no-store',
    headers: {
      ...(body !== undefined ? { 'Content-Type': 'application/json' } : {}),
      ...(t ? { Authorization: `Bearer ${t}` } : {}),
    },
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  if (res.status === 401 && typeof window !== 'undefined') {
    window.location.href = withBase('/login');
    throw new ApiError(401, '로그인이 필요합니다');
  }
  if (!res.ok) {
    const e = await res.json().catch(() => ({}));
    throw new ApiError(res.status, (e && (e.detail || e.error)) || `${res.status} ${res.statusText}`);
  }
  return res.json();
}

/** 파일을 Blob으로(영상 미리보기 등) — call과 같은 로그인. */
export async function getBlob(path: string): Promise<Blob> {
  const t = token();
  const res = await fetch(path, { credentials: 'include', cache: 'no-store', headers: t ? { Authorization: `Bearer ${t}` } : {} });
  if (!res.ok) {
    const e = await res.json().catch(() => ({}));
    throw new ApiError(res.status, (e && (e.detail || e.error)) || `${res.status} ${res.statusText}`);
  }
  return res.blob();
}

/** 파일 받기(엑셀 등) — call과 같은 로그인으로 받아 브라우저 다운로드로 넘긴다. */
export async function download(path: string, fallbackName: string): Promise<void> {
  const t = token();
  const res = await fetch(path, {
    credentials: 'include', cache: 'no-store',
    headers: t ? { Authorization: `Bearer ${t}` } : {},
  });
  if (!res.ok) {
    const e = await res.json().catch(() => ({}));
    throw new ApiError(res.status, (e && (e.detail || e.error)) || `${res.status} ${res.statusText}`);
  }
  const cd = res.headers.get('content-disposition') || '';
  const m = /filename\*=UTF-8''([^;]+)/i.exec(cd);
  const name = m ? decodeURIComponent(m[1]) : fallbackName;
  const url = URL.createObjectURL(await res.blob());
  const a = document.createElement('a');
  a.href = url; a.download = name;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

// ── 타입 ──
export type Status = 'draft' | 'billed' | 'paid';

export interface DayRow {
  username: string; name: string; status: Status;
  item_count: number; total_amount: number; paid_amount: number;
  pay_method: '' | 'deposit' | 'account'; deducted: number; balance: number;
  billed_at: string; paid_at: string; memo: string;
}
export interface DayResp {
  date: string;
  rows: DayRow[];
  summary: { total: number; users: number; draft: number; draft_n: number;
             billed: number; billed_n: number; paid: number; paid_n: number; deposit_n: number };
  recent: { date: string; users: number; total: number; paid: number }[];
}
export interface Item {
  id: number; source: string; product_name: string; product_no: string; qty: number;
  list_price: number; discount_per_pack: number; unit_price: number; amount: number;
  order_no: string; memo: string;
}
export interface StockCredit {
  order_no: string; amount: number; product_name: string; qty: number; buyer: string; buyer_name: string;
}
/** 청구서 아래 '돈 정리' — 파이썬 원장 값을 모은 것(화면에서 새로 계산하지 않는다). */
export interface DayMoney {
  total: number; status: string; deposit_paid: number; account_paid: number; left: number;
  credits: StockCredit[]; credit_sum: number; day_net: number; balance_now: number;
}
export interface ItemsResp { date: string; items: Item[]; goods_total: number; invoice_total: number; status: string; money?: DayMoney }

export interface DepRow {
  username: string; name: string; charged: number; spent: number; adjusted: number;
  returned: number; stock_sold: number; balance: number; billed: number; other_paid: number; last_charge: string;
}
/** 그날 남의 재고를 쓴 주문 → 보유자 적립(billed=판매자 청구, net=지금 적립) */
export interface DayCredit {
  date: string; owner: string; owner_name: string; seller: string; seller_name: string;
  order_no: string; product: string; qty: number; billed: number; net: number;
}
export interface EditOptions {
  holders: { owner: string; name: string; qty_left: number; unit_cost: number }[];
  receipt: { costco_no: string; name: string; qty: number; price: number }[];
  users: { username: string; name: string }[];
}
export interface EditSpec {
  id: number; mode: 'stock' | 'receipt' | 'manual'; owner?: string; amount?: number | null; manual?: boolean;
  stock_no?: string; stock_qty?: number; costco_no?: string; unit_price?: number; receipt_qty?: number; memo?: string;
}
export interface EditResult {
  id: number; err?: string; name?: string; what?: string; owner?: string; before?: number; after?: number;
  warn?: string[]; net?: { kind: string; who: string; v: number }[]; sig?: string;
}
export interface ReceiptOriginal {
  receipts: { receipt_date: string; rows: { product_no: string; name: string; qty: number; mine: number;
    list_price: number; discount: number; unit_price: number; amount: number }[] }[];
}
export interface MonthRow { username: string; name: string; total: number; paid: number; unpaid: number; days: number; ship: number }
export interface OnlineRow {
  settle_date: string; username: string; name: string; order_no: string; recipient: string;
  product_name: string; qty: number; unit_price: number; amount: number; memo: string;
}
export interface MonthResp { ym: string; rows: MonthRow[]; online: OnlineRow[]; online_actual: number }
export interface MonthUser {
  username: string; name: string;
  days: { settle_date: string; status: string; pay: 'deposit' | 'account' | 'unpaid' | 'draft'; item_count: number;
    total: number; paid_amount: number; ship: number; billed_at: string; paid_at: string }[];
  deposit: { charged: number; spent: number; account: number; net: number; balance: number };
  ledger: { tx_date: string; kind: string; amount: number; settle_date: string; memo: string; by: string }[];
  items: { settle_date: string; source: string; product_name: string; product_no: string; qty: number;
    unit_price: number; amount: number; order_no: string }[];
}
export interface HistoryDate {
  settle_date: string; users: number; total: number; billed: number; paid: number;
  invoices: { username: string; name: string; status: string; item_count: number; total: number }[];
  basis: { name: string; by: Record<string, { n: number; amount: number }> }[];
}
export interface CreditOrder { order_no: string; memo: string; net: number; billed: number | null; rows: number; last_date: string }
export interface ReconRow { date: string; status: Status; amount: number; paid_at: string }
export interface DepResp { rows: DepRow[]; totals: Record<string, number> }
export interface DepHistRow {
  id: number; date: string; kind: string; kind_label: string; amount: number;
  balance: number; settle_date: string; memo: string; by: string;
}
export interface DepHistResp {
  username: string; name: string; balance: number;
  period: { charged: number; spent: number; adjusted: number }; rows: DepHistRow[];
}
export interface UnpaidRow { username: string; name: string; days: number; amount: number; oldest: string; newest: string }

export interface UserInvRow {
  date: string; status: Status; item_count: number; total_amount: number; paid_amount: number;
  pay_method: '' | 'deposit' | 'account'; billed_at: string; paid_at: string; memo: string;
  /** 그날 예치금 차감 직후 잔액(통장 순서 누적) — 예치금으로 낸 날만 */
  bal_after: number | null;
  /** 그날 넣은 예치금 */
  charged_that_day: number;
}
/** 빌려 쓴 것(who=빌려준 사람) / 빌려준 것(who=빌려 쓴 사람) */
export interface CrossRow {
  date: string; who: string; name: string; product: string; qty: number;
  billed: number; net: number; order_no: string;
}
export interface UserResp {
  username: string; name: string; date_from: string; date_to: string; rows: UserInvRow[];
  balance: number;
  is_dep_user: boolean;
  /** 기간과 상관없는 전체 미입금 청구 */
  unpaid_all: number;
  /** 보내야 할 돈(+) / 남는 예치금(−) = 전체 미입금 − 예치금 잔액 */
  owe: number;
  charged_period: number;
  borrowed: CrossRow[];
  lent: CrossRow[];
  summary: { total: number; draft: number; billed: number; billed_n: number; paid: number };
}

// ── 호출 ──
const B = '/api/billing';
export const billing = {
  day: (d: string) => call<DayResp>('GET', `${B}/day/${d}`),
  items: (d: string, u: string) => call<ItemsResp>('GET', `${B}/day/${d}/items/${encodeURIComponent(u)}`),
  bill: (d: string, usernames: string[]) =>
    call<{ billed: number; amount: number }>('POST', `${B}/day/${d}/bill`, { usernames }),
  paid: (d: string, rows: { username: string; paid_amount?: number; memo?: string }[]) =>
    call<{ paid: number }>('POST', `${B}/day/${d}/paid`, { rows }),
  unpay: (d: string, username: string) =>
    call<{ ok: boolean; deposit_refunded: { balance: number } | null }>('POST', `${B}/day/${d}/unpay`, { username }),
  deduct: (d: string, usernames: string[]) =>
    call<{ deducted: { username: string; amount: number }[]; amount: number }>('POST', `${B}/day/${d}/deduct`, { usernames }),
  dayCredits: (d: string) => call<{ rows: DayCredit[] }>('GET', `${B}/day/${d}/stock-credits`),
  resetDrafts: (d: string) => call<{ deleted: number; kept: string[] }>('POST', `${B}/day/${d}/reset-drafts`),
  itemsDelete: (d: string, u: string, ids: number[]) =>
    call<{ deleted: number }>('POST', `${B}/day/${d}/items/${encodeURIComponent(u)}/delete`, { ids }),
  editOptions: (d: string, u: string, productNos: string[]) =>
    call<EditOptions>('GET', `${B}/day/${d}/edit-options/${encodeURIComponent(u)}?product_nos=${encodeURIComponent(productNos.join(','))}`),
  editPreview: (d: string, u: string, specs: EditSpec[]) =>
    call<{ rows: EditResult[] }>('POST', `${B}/day/${d}/items/${encodeURIComponent(u)}/edit/preview`, { specs }),
  editApply: (d: string, u: string, specs: EditSpec[], expect: string[]) =>
    call<{ rows: EditResult[]; change: number }>('POST', `${B}/day/${d}/items/${encodeURIComponent(u)}/edit/apply`, { specs, expect }),
  receiptOriginal: (d: string, u: string) =>
    call<ReceiptOriginal>('GET', `${B}/day/${d}/receipt-original/${encodeURIComponent(u)}`),
  month: (ym: string) => call<MonthResp>('GET', `${B}/month/${ym}`),
  monthOnlineActual: (ym: string, amount: number) => call<{ ok: boolean }>('POST', `${B}/month/${ym}/online-actual`, { amount }),
  monthUser: (ym: string, u: string) => call<MonthUser>('GET', `${B}/month/${ym}/user/${encodeURIComponent(u)}`),
  history: () => call<{ dates: HistoryDate[] }>('GET', `${B}/history`),
  historyCancel: (d: string) => call<{ deleted: number; kept: string[] }>('POST', `${B}/history/${d}/cancel`),
  historyCleanup: () => call<{ removed: number; checked: number }>('POST', `${B}/history/cleanup-orphans`),
  deposits: () => call<DepResp>('GET', `${B}/deposits`),
  depositHistory: (u: string, from = '', to = '') =>
    call<DepHistResp>('GET', `${B}/deposits/${encodeURIComponent(u)}?date_from=${from}&date_to=${to}`),
  depositExcel: (u = '', from = '', to = '') =>
    download(`${B}/deposits-export?username=${encodeURIComponent(u)}&date_from=${from}&date_to=${to}`,
      `예치금내역_${u || '전체'}.xlsx`),
  charge: (username: string, amount: number, tx_date: string, memo: string, again = false) =>
    call<{ ok: boolean; balance: number }>('POST', `${B}/deposits/charge`, { username, amount, tx_date, memo, again }),
  adjust: (username: string, amount: number, memo: string) =>
    call<{ ok: boolean; balance: number }>('POST', `${B}/deposits/adjust`, { username, amount, memo }),
  deleteEntry: (id: number) => call<{ ok: boolean; msg: string }>('POST', `${B}/deposits/delete`, { id }),
  creditOrders: (u: string) =>
    call<{ rows: CreditOrder[] }>('GET', `${B}/deposits/${encodeURIComponent(u)}/stock-credits`),
  creditFix: (u: string, order_no: string, target: number, reason: string) =>
    call<{ ok: boolean; diff: number; balance: number }>('POST', `${B}/deposits/${encodeURIComponent(u)}/stock-credit`,
      { order_no, target, reason }),
  recon: (u: string) => call<{ rows: ReconRow[] }>('GET', `${B}/deposits/${encodeURIComponent(u)}/recon`),
  unpaid: () => call<{ rows: UnpaidRow[]; total: number }>('GET', `${B}/unpaid`),
  users: () => call<{ rows: { username: string; name: string }[] }>('GET', `${B}/users`),
  user: (u: string, from = '', to = '') =>
    call<UserResp>('GET', `${B}/user/${encodeURIComponent(u)}?date_from=${from}&date_to=${to}`),
  userPaid: (u: string, rows: { date: string; paid_amount?: number; memo?: string }[]) =>
    call<{ paid: number; amount: number; skipped: string[] }>('POST', `${B}/user/${encodeURIComponent(u)}/paid`, { rows }),
  userDeduct: (u: string, dates: string[]) =>
    call<{ deducted: number; amount: number; skipped: string[]; balance: number }>(
      'POST', `${B}/user/${encodeURIComponent(u)}/deduct`, { dates }),
  userExcel: (u: string, from: string, to: string) =>
    download(`${B}/user/${encodeURIComponent(u)}/export?date_from=${from}&date_to=${to}`,
      `청구_${u}_${from}_${to}.xlsx`),
  unpaidDetail: (u: string) =>
    call<{ rows: { date: string; amount: number; items: number; billed_at: string }[] }>('GET', `${B}/unpaid/${encodeURIComponent(u)}`),
};
