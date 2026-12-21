/**
 * 재고 조회 API 클라이언트 — 파이썬 API(/api/stock/*)를 부른다. 읽기 전용.
 * 계산은 전부 파이썬(stock_audit)이 한다.
 */
import { call } from './billing';

export interface StMove {
  id: number; lot_id: number; owner: string; seller: string; qty: number; unit_cost: number;
  surcharge: number; is_cross: number; order_no: string; date: string; created_at: string;
  platform: string; how: string; settle_status: string; product_name?: string; received_at?: string;
}
export interface StLot {
  id: number; owner: string; product_no: string; product_name: string; qty_in: number; qty_left: number;
  unit_cost: number; list_price: number; split_qty: number; received_at: string; created_at: string;
  status: string; paid: number; memo: string; age: number; moves: StMove[];
}
export interface StOwner {
  username: string; name: string; items: number; units: number; amount: number;
  unpaid_units: number; old_units: number; pending_credit: number; borrowed: number;
}
export interface StOverview {
  owners: StOwner[]; names: Record<string, string>;
  total: { units: number; amount: number; unpaid_units: number };
}
export interface StCard {
  username: string; name: string; names: Record<string, string>;
  summary: {
    items: number; units: number; amount: number; unpaid_units: number; old_units: number; in_units: number;
    out_by: { platform: string; how: string; qty: number }[];
  };
  lots: StLot[]; used_others: StMove[];
  credits: { tx_date: string; amount: number; memo: string; settle_date: string }[];
}
export interface StSearch {
  q: string; names: Record<string, string>; lots: StLot[]; moves: StMove[];
  settle: { settle_date: string; username: string; order_no: string; product_no: string; product_name: string;
    qty: number; amount: number; source: string; stock_owner: string; memo: string }[];
  deposits: { username: string; tx_date: string; kind: string; amount: number; memo: string }[];
  dispatch: { username: string; order_no: string; date: string; product_name: string; platform: string; status: string }[];
}
export interface StCheck {
  kind: string; level: 'high' | 'mid' | 'low'; title: string; detail: string; owner: string; owner_name: string;
  lot_ids: number[]; fix: string; rows: { order_no: string; date: string; product_name: string }[];
}
export interface StChecks { items: StCheck[]; counts: Record<string, number>; checked_at: string }
export interface StRecRow {
  id: number; created_at: string; username: string; order_no: string; action: 'restore' | 'consume';
  lot_id: number; product_no: string; product_name: string; qty: number; unit_cost: number;
  dispatched_at: string; reason: string; undone_at: string; undone_by: string;
}

// ── ➕ 수동 입고 · ↩️ 입고 취소 (stock_ops) ──
export interface StProduct {
  product_no: string; name: string; paid?: number; list?: number; receipt_date?: string;
  store?: number; owner?: string; online?: boolean; pno_from?: string; pno_guess?: boolean;
}
export interface StLotIn {
  name: string; pno: string; owner?: string; cost: number; list_price?: number;
  packs: number; split: number; date: string; kind: 'self' | 'bill' | 'old';
}
export interface StLotRow {
  id: number; received_at: string; owner: string; product_no: string; product_name: string;
  qty_in: number; qty_left: number; split_qty: number; packs: number; pack_cost: number;
  used: number; paid: number; source: string; can_delete: boolean;
}
export interface StOwnerItem { product_no: string; product_name: string; qty_left: number; unit_cost: number; list_price?: number; xfer_unit?: number }
export interface StXferIn { owner: string; pno: string; to: string; qty: number; unit: number; order_ref?: string; deduct: boolean }
export interface StLedgerMove { dispatched_at: string; order_no: string; product_name: string; qty: number; unit_cost: number; surcharge: number; amount: number; lot_received_at: string; platform: string }
export interface StLedgerRow { owner: string; seller: string; product_no: string; product_name: string; qty: number; surcharge: number; payable: number; moves: StLedgerMove[] }
export interface StXfer { key: string; amount: number; credited: number; deducted: number; deduct_error: string }
export interface StAdjIn {
  owner: string; pno: string; qty: number; reason: string; name?: string; cost?: number; split?: number;
  kind: 'fix' | 'self' | 'bill';
}
export interface StBorrow { id: number; date: string; product_no: string; product_name: string; sellers: string[]; orders: string[]; qty: number; suggest: string }
export interface StMerge { merged: number; units: number; short: string[]; skipped: string[] }
export interface StUndo { deleted: number; skipped: { id: number; reason: string }[]; unbilled: number; kept_paid: number[] }

const B = '/api/stock';
// 📢 공지 · 🏷 할인제품(대량구매) · ✅ 요청 승인·입고
export interface StNotice {
  id: number; title: string; body: string; level: string; pinned: number; active: number;
  ends_at: string; created_at: string; state: 'live' | 'expired' | 'hidden';
}
export interface StDealProduct { product_no: string; name: string; unit_price: number; split_qty: number; sale_price: number }
export interface StDeal {
  id: number; product_no: string; product_name: string; sale_price: number; normal_price: number;
  split_qty: number; total_limit: number; deadline: string; memo: string; status: string; created_at: string;
  req_total: number; approved_total: number; left: number | null; rate: number;
  mine?: { status: string; req_qty: number; approved_qty: number } | null;
}
export interface StDealReq {
  id: number; deal_id: number; username: string; req_qty: number; approved_qty: number; status: string;
  memo: string; requested_at: string; product_name: string | null;
}
export interface StDealIn { name: string; pno: string; sale: number; normal: number; split: number; limit: number; deadline: string; memo: string }

// 📥 고객 반품 (관리자) · ↩️ 내 반품 (판매자)
export interface StReturn {
  id: number; username: string; order_no: string; order_date: string; recipient: string; product_name: string;
  naver_no: string; costco_no: string; qty: number; split_qty: number; unit_cost: number; reason: string; memo: string;
  status: string; returned_at: string; store_req: number; restock_owner: string; refund_amount?: number;
  deposit_id: number; deposit_amount: number | null; done_at: string; done_by: string;
  purchase_total: number; age: number; credited: boolean; uncredited?: boolean; fill_price?: number;
}
export interface StRetHit {
  username: string; order_no: string; order_date: string; recipient: string; product_name: string; naver_no: string;
  qty: number; order_cost: number; unit_cost: number; store_price: number; costco_no: string;
  prev: { returned_at: string; qty: number; status: string }[];
}
export interface StRetSum { count: number; qty: number; amount: number }
export interface StRetRes { ok: number; errors: string[] }

// ⏳ 배정 대기 (관리자)
export interface StWaitRow {
  costco_no: string; name: string; units_in: number; units_used: number; units_assigned: number;
  units_returned: number; units_left: number; price: number; amount: number; split_qty: number;
}
export interface StWait { start: string; unapplied: { date: string; n: number }[]; rows: StWaitRow[]; lots_error: boolean; names: Record<string, string> }

export const stock = {
  me: () => call<{ username: string; is_admin: boolean }>('GET', `${B}/me`),
  overview: () => call<StOverview>('GET', `${B}/overview`),
  user: (u: string, empty = true) => call<StCard>('GET', `${B}/user/${encodeURIComponent(u)}?empty=${empty ? 1 : 0}`),
  search: (q: string) => call<StSearch>('GET', `${B}/search?q=${encodeURIComponent(q)}`),
  checks: (force = false) => call<StChecks>('GET', `${B}/checks?force=${force ? 1 : 0}`),
  // 재고 자동정리 — 이 화면에서 유일하게 장부를 바꾸는 곳(실행·되돌리기는 관리자)
  recHistory: (days = 60) => call<{ rows: StRecRow[]; start: string; labels: Record<string, string> }>('GET', `${B}/reconcile?days=${days}`),
  recRun: () => call<{ restored: number; consumed: number; error: string }>('POST', `${B}/reconcile/run`),
  recUndo: (id: number) => call<{ ok: boolean; msg: string }>('POST', `${B}/reconcile/${id}/undo`),
  // 수동 입고·입고 취소 — 장부를 바꾼다. 판매자는 본인 앞 '본인 구매'만, 본인이 넣은 입고만 취소.
  products: (q: string) => call<{ rows: StProduct[] }>('GET', `${B}/products?q=${encodeURIComponent(q)}`),
  users: () => call<{ rows: { username: string; name: string }[] }>('GET', `${B}/users`),
  lotAdd: (b: StLotIn) => call<{ lot_id: number; units: number; billed: number; bill_error: string }>('POST', `${B}/lots`, b),
  lots: (owner = '', date = '') => call<{ rows: StLotRow[]; dates: string[] }>('GET', `${B}/lots?owner=${encodeURIComponent(owner)}&date=${encodeURIComponent(date)}`),
  lotDelete: (ids: number[]) => call<StUndo>('POST', `${B}/lots/delete`, { ids }),
  lotPaid: (id: number, paid: boolean) => call<{ ok: boolean }>('POST', `${B}/lots/${id}/paid`, { paid }),
  // 🛠 수동 입출고(관리자) — +는 새 입고, −는 오래된 입고부터 뺀다. 사유 필수.
  ownerItems: (owner: string) => call<{ rows: StOwnerItem[] }>('GET', `${B}/owner-items?owner=${encodeURIComponent(owner)}`),
  adjust: (b: StAdjIn) => call<{ msg: string; billed: number; bill_error: string }>('POST', `${B}/adjust`, b),
  borrow: (owner: string) => call<{ rows: StBorrow[]; targets: StOwnerItem[] }>('GET', `${B}/borrow?owner=${encodeURIComponent(owner)}`),
  borrowMerge: (owner: string, items: { id: number; pno: string }[]) => call<StMerge>('POST', `${B}/borrow/merge`, { owner, items }),
  transfer: (b: StXferIn) => call<StXfer>('POST', `${B}/transfer`, b),
  ledger: () => call<{ rows: StLedgerRow[]; total: number; names: Record<string, string> }>('GET', `${B}/ledger`),
  ledgerSettle: (owner: string, seller: string, pno: string) => call<{ settled: number }>('POST', `${B}/ledger/settle`, { owner, seller, pno }),
  notices: () => call<{ rows: StNotice[]; levels: Record<string, [string, string]> }>('GET', `${B}/notices`),
  noticeAdd: (b: { title: string; body: string; level: string; pinned: boolean; ends_at: string }) => call<{ id: number }>('POST', `${B}/notices`, b),
  noticeActive: (id: number, active: boolean) => call<{ ok: boolean }>('POST', `${B}/notices/${id}/active`, { active }),
  noticeDelete: (id: number) => call<{ ok: boolean }>('POST', `${B}/notices/${id}/delete`),
  dealProducts: (q: string) => call<{ rows: StDealProduct[] }>('GET', `${B}/deal-products?q=${encodeURIComponent(q)}`),
  deals: () => call<{ rows: StDeal[]; pending?: StDealReq[]; ready?: StDeal[]; names?: Record<string, string>; mine?: StDealReq[] }>('GET', `${B}/deals`),
  dealAdd: (b: StDealIn) => call<{ id: number }>('POST', `${B}/deals`, b),
  dealStatus: (id: number, status: 'OPEN' | 'CLOSED') => call<{ ok: boolean }>('POST', `${B}/deals/${id}/status`, { status }),
  dealDelete: (id: number) => call<{ ok: boolean }>('POST', `${B}/deals/${id}/delete`),
  dealReceive: (id: number, date: string) => call<{ owners: number }>('POST', `${B}/deals/${id}/receive`, { date }),
  dealRequest: (id: number, qty: number) => call<{ ok: boolean }>('POST', `${B}/deals/${id}/request`, { qty }),
  requestDecide: (id: number, approve: boolean, qty: number) => call<{ ok: boolean }>('POST', `${B}/requests/${id}/decide`, { approve, qty }),
  returns: (view: string) => call<{ view: string; rows: StReturn[]; summary: Record<string, StRetSum>; labels: Record<string, string>; reasons: string[]; names: Record<string, string>; sellers: string[] }>('GET', `${B}/returns?view=${view}`),
  returnOrders: (u: string, kw: string, pn: string, dfrom: string, dto: string) => call<{ rows: StRetHit[] }>('GET', `${B}/returns/orders?u=${encodeURIComponent(u)}&kw=${encodeURIComponent(kw)}&pn=${encodeURIComponent(pn)}&dfrom=${dfrom}&dto=${dto}`),
  returnAdd: (b: Record<string, unknown>) => call<{ ok: number }>('POST', `${B}/returns`, b),
  returnUpdate: (changes: Record<string, unknown>[]) => call<StRetRes>('POST', `${B}/returns/update`, { changes }),
  returnFill: (ids: number[]) => call<StRetRes>('POST', `${B}/returns/fill-zero`, { ids }),
  returnRestock: (ids: number[], owner: string) => call<StRetRes>('POST', `${B}/returns/restock`, { ids, owner }),
  returnStore: (ids: number[], amounts: Record<number, number>) => call<{ ok: number; credited: { username: string; amount: number }[]; errors: string[] }>('POST', `${B}/returns/store`, { ids, amounts }),
  returnDelete: (ids: number[]) => call<{ deleted: number; skipped: number }>('POST', `${B}/returns/delete`, { ids }),
  returnCancel: (ids: number[]) => call<StRetRes>('POST', `${B}/returns/cancel`, { ids }),
  returnCredit: (ids: number[]) => call<{ ok: number; amount: number; errors: string[] }>('POST', `${B}/returns/credit`, { ids }),
  returnsMine: () => call<{ rows: StReturn[]; labels: Record<string, string> }>('GET', `${B}/returns/mine`),
  returnRequest: (ids: number[], on: boolean) => call<{ ok: number; skipped: number }>('POST', `${B}/returns/request`, { ids, on }),
  wait: () => call<StWait>('GET', `${B}/wait`),
  waitAssign: (owner: string, items: { costco_no: string; units: number }[], bill: boolean) => call<{ ok: number; billed: number; skipped: number; failed: string[]; date: string }>('POST', `${B}/wait/assign`, { owner, items, bill }),
  waitReturn: (items: { costco_no: string; units: number }[]) => call<{ ok: number }>('POST', `${B}/wait/return`, { items }),
  waitStart: (date: string) => call<{ start: string }>('POST', `${B}/wait/start`, { date }),
  waitReceipts: () => call<{ rows: { date: string; n: number }[]; word: string }>('GET', `${B}/wait/receipts`),
  waitReceiptsDelete: (dates: string[], confirm: string) => call<{ deleted: number }>('POST', `${B}/wait/receipts/delete`, { dates, confirm }),
};
