# -*- coding: utf-8 -*-
"""정산·청구 엑셀 — 사용자별 청구 엑셀을 만드는 한 곳.

Streamlit '정산·청구 › 사용자별'과 새 화면(/m/billing)이 같은 파일을 내려야 한다.
화면마다 따로 만들면 시트·열이 갈라진다(예치금 시트가 한쪽에만 있던 일).
시트: 청구내역 · 구매내역 · 예치금 · 빌려 쓴 것 · 빌려준 것
"""
import io
from datetime import date

import db_settle as _ds
import db_deposit as _dep

ST_LABEL = {'draft': '⚪ 청구 전', 'billed': '🟡 청구됨', 'paid': '🟢 입금완료'}
DEP_MEMO = '예치금 차감'


def _i(v):
    try:
        return int(float(v or 0))
    except (TypeError, ValueError):
        return 0


def receipt_price_map(items):
    """{(영수증날짜, 코스트코번호): 영수증 줄} — 정가·할인은 영수증 쪽에만 있다."""
    from db import get_receipt_items_by_date
    out = {}
    for rd in {str(it.get('receipt_date') or '') for it in (items or [])}:
        if not rd:
            continue
        try:
            for ri in (get_receipt_items_by_date('', rd) or []):
                out[(rd, str(ri.get('상품번호') or ''))] = ri
        except Exception:
            continue
    return out


def invoice_rows(username, f, t):
    """청구내역 시트 — 날짜별 청구서."""
    invs = sorted(_ds.list_invoices(f, t, username=username) or [],
                  key=lambda i: str(i['settle_date']))
    out = []
    for i in invs:
        d = str(i['settle_date'])
        dep = (i['status'] == 'paid' and bool(_dep.deducted_map(d).get(username)))
        out.append({
            '날짜': d, '상태': ST_LABEL.get(i['status'], i['status']),
            '품목': _i(i['item_count']), '청구액(물건값)': _i(i['total_amount']),
            '입금액': _i(i['paid_amount']),
            '결제': '💳 예치금' if dep else ('🏦 계좌입금' if i['status'] == 'paid' else ''),
            '청구일시': str(i.get('billed_at') or '')[:16],
            '입금일시': str(i.get('paid_at') or '')[:16], '메모': str(i.get('memo') or ''),
        })
    return out, invs


def purchase_rows(username, f, t):
    """구매내역 시트 — 기간 품목 전체(정가·할인 포함)."""
    items = _ds.get_items_range(f, t, username=username) or []
    rmap = receipt_price_map(items)
    out = []
    for it in items:
        ri = rmap.get((str(it.get('receipt_date') or ''), str(it.get('product_no') or ''))) or {}
        lst, paid = _i(ri.get('정가단가')), _i(ri.get('단가'))
        out.append({
            '날짜': it['settle_date'],
            '근거': _ds.SOURCE_LABEL.get(it['source'], it['source']),
            '상품명': it['product_name'], '코스트코번호': it['product_no'],
            '수량': _i(it['qty']) or 1, '정가': lst,
            '할인(팩당)': max(0, lst - paid) if (lst and paid) else 0,
            '팩단가': _i(it['unit_price']), '금액': _i(it['amount']),
            '주문번호': it['order_no'], '영수증날짜': str(it.get('receipt_date') or ''),
        })
    return out


def deposit_rows(username, f, t, billed_invs=None):
    """예치금 시트 — 통장처럼 오래된 순, 그 줄까지의 누적 잔액. 미입금 청구는 잔액 없이 끼운다."""
    allr = sorted(_dep.ledger(username=username, limit=10000) or [],
                  key=lambda x: (str(x['tx_date'])[:10], int(x['id'])))
    if not allr:
        return []
    run, bal_at = 0, {}
    for r in allr:
        run += _i(r['amount'])
        bal_at[int(r['id'])] = run

    def what(r):
        k = r['kind']
        if k == 'charge':
            return '💳 예치금 입금'
        if k == 'spend':
            return f"🛒 {r.get('settle_date') or str(r['tx_date'])[:10]} 구매분 예치금에서 차감"
        return _dep.KIND_LABEL.get(k, k)
    rows = []
    for r in allr:
        d = str(r['tx_date'])[:10]
        if not (f <= d <= t):
            continue
        a = _i(r['amount'])
        rows.append({'날짜': d, '내용': what(r), '들어온 돈': a if a > 0 else None,
                     '나간 돈': -a if a < 0 else None, '예치금 잔액': bal_at[int(r['id'])],
                     '메모': r.get('memo') or '', '처리자': r.get('created_by') or '',
                     '_k': (d, 0, int(r['id']))})
    for i in (billed_invs or []):
        sd = str(i['settle_date'])
        rows.append({'날짜': sd,
                     '내용': f"🟡 {sd} 구매 {_i(i['item_count'])}품목 — 미입금 (예치금에서 안 뺌)",
                     '들어온 돈': None, '나간 돈': _i(i['total_amount']), '예치금 잔액': None,
                     '메모': '잔액에 반영 안 됨 — 입금하거나 예치금에서 빼야 함', '처리자': '',
                     '_k': (sd, 1, 0)})
    rows.sort(key=lambda x: x['_k'])
    for x in rows:
        x.pop('_k', None)
    return rows


CROSS_COLS = ['정산일', '판매자(빌려 쓴 사람)', '재고 보유자(빌려준 사람)', '품목', '수량',
              '판매자 청구액', '보유자 적립액', '차이', '주문번호']


def cross_rows(users, f, t, names):
    """(빌려 쓴 것, 빌려준 것) 시트 행. users=None이면 전체를 빌려 쓴 것 하나로."""
    rows = _dep.stock_credits_range(f, t)
    nm = lambda x: names.get(x, x) if x else ''

    def row(r):
        return {'정산일': r['date'], '판매자(빌려 쓴 사람)': nm(r['seller']),
                '재고 보유자(빌려준 사람)': nm(r['owner']), '품목': r['product'],
                '수량': r['qty'], '판매자 청구액': r['billed'], '보유자 적립액': r['net'],
                '차이': r['billed'] - r['net'], '주문번호': r['order_no']}
    if users is None:
        return [row(r) for r in rows if r['seller'] != r['owner']], []
    us = set(users)
    return ([row(r) for r in rows if r['seller'] in us and r['owner'] != r['seller']],
            [row(r) for r in rows if r['owner'] in us and r['seller'] != r['owner']])


def user_excel(username, f, t, names):
    """사용자별 엑셀 bytes와 시트별 건수."""
    import pandas as pd
    inv, invs = invoice_rows(username, f, t)
    buy = purchase_rows(username, f, t)
    dep = deposit_rows(username, f, t, [i for i in invs if i['status'] == 'billed'])
    bor, lent = cross_rows([username], f, t, names)
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine='openpyxl') as xw:
        pd.DataFrame(inv).to_excel(xw, index=False, sheet_name='청구내역')
        pd.DataFrame(buy).to_excel(xw, index=False, sheet_name='구매내역')
        if dep:
            pd.DataFrame(dep).to_excel(xw, index=False, sheet_name='예치금')
        pd.DataFrame(bor, columns=CROSS_COLS).to_excel(xw, index=False, sheet_name='빌려 쓴 것')
        pd.DataFrame(lent, columns=CROSS_COLS).to_excel(xw, index=False, sheet_name='빌려준 것')
    return buf.getvalue(), {'청구내역': len(inv), '구매내역': len(buy), '예치금': len(dep),
                            '빌려 쓴 것': len(bor), '빌려준 것': len(lent)}
