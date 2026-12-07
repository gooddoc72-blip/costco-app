/**
 * 바코드 스캔 API 클라이언트 — 파이썬 API(/api/scan/*)를 부른다.
 * 바코드 ↔ 상품 연결·조회·매장 가격 저장은 전부 파이썬(scan_service)이 한다.
 */
import { call } from './billing';

export interface ScanStock { mine: number; total: number; owners?: { owner: string; qty: number }[] }
export type ScanItem =
  | { found: false; code: string }
  | {
      found: true; code: string; product_no: string; name: string;
      cur_price: number; online_price: number; price_at: string; split_qty: number;
      image: string; label_barcode: string; barcodes: string[]; stock: ScanStock;
      /** 가격표 바코드에서 상품번호를 찾아 이번에 바코드를 자동 연결했다 */
      auto_linked?: boolean;
    };
export type ScanFound = Extract<ScanItem, { found: true }>;
/** 가격표 사진을 AI가 읽은 값 (사진으로 읽기) */
export interface TagRead { code: string; product_no: string; barcode: string; name: string; new_price: number; discount: number; sale_end: string;
  /** 같은 사진에서 바코드 무늬로 읽은 값(화면이 붙인다) — 저장 때 이 바코드를 상품에 연결 */
  scanned?: string }

const B = '/api/scan';
export const scan = {
  lookup: (code: string) => call<ScanItem>('GET', `${B}/lookup/${encodeURIComponent(code)}`),
  /** 바코드 무늬로 못 읽은 사진 → AI가 가격표 글자에서 상품번호·바코드 숫자를 읽는다 */
  photoCode: (name: string, content_b64: string) =>
    call<TagRead>('POST', `${B}/photo-code`, { name, content_b64 }),
  link: (barcode: string, product_no: string) => call<ScanItem>('POST', `${B}/link`, { barcode, product_no }),
  price: (p: { code: string; product_no: string; name: string; label_barcode: string;
               new_price: number; final_price?: number; discount?: number; sale_end?: string }) =>
    call<{ saved: number; same: number; batch: string; item: ScanItem }>('POST', `${B}/price`, p),
};
