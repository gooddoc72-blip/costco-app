/** 상품별 발송조회 API 클라이언트 — 파이썬 API(/api/dsearch). 읽기 전용. */
import { call } from './billing';

export interface DsSum { n: number; qty: number; first: string; last: string }
export interface DsSeller extends DsSum { username: string; name: string }
export interface DsProduct extends DsSum {
  key: string; costco_no: string; name: string; by: { name: string; qty: number }[];
}
export interface DsRow {
  dispatched_at: string; order_no: string; tracking_no: string; courier: string; recipient: string;
  product_name: string; option_info: string; qty: number; costco_no: string; username: string; name: string;
  kinds: string[]; detail: string[]; warn: string[]; receipt: string[];
}
export interface DsResult {
  q: string; date_from: string; date_to: string; total: number; qty: number; n_products: number;
  sellers: DsSeller[]; products: DsProduct[]; rows: DsRow[];
  kinds: { key: string; label: string; n: number }[]; n_all: number; kind: string;
  names: Record<string, string>; errors: string[]; cut: string[];
}
export const dsearch = (q: string, from: string, to: string, username: string, kind = '', recipient = '') =>
  call<DsResult>('GET', `/api/dsearch?${new URLSearchParams({ q, date_from: from, date_to: to, username, kind, recipient })}`);

export interface OwRow {
  order_no: string; order_date: string; recipient: string; product_name: string; option_info: string;
  qty: number; amount: number; status: string; src: string; dispatched_at: string; tracking_no: string;
  username: string; name: string;
}
export interface OwResult {
  recipient: string; date_from: string; date_to: string; total: number;
  sellers: { username: string; name: string; n: number; sent: number }[]; rows: OwRow[]; errors: string[];
}
export const orderWho = (recipient: string, from: string, to: string) =>
  call<OwResult>('GET', `/api/dsearch/orders?${new URLSearchParams({ recipient, date_from: from, date_to: to })}`);
