"""재고 손으로 넣기·되돌리기 — Streamlit 재고 관리(➕ 수동 입고·↩️ 입고 취소)와
Next.js /m/stock 이 같은 규칙을 쓰도록 한 곳에 둔다.

규칙(Streamlit inventory_page._manual_stock_in / _user_lot_undo / receipt_settle_page._render_lot_undo 그대로):
- 입고 종류 self(본인이 직접 구매, 청구 없음) · bill(관리자가 대신 구매, 지금 청구) · old(나갈 때 청구)
  self·bill은 paid=1 — 본인 주문으로 나갈 때 다시 청구하지 않는다.
- 사용자는 본인 앞으로 self만 넣는다. memo=USER_LOT_MEMO 로 표시해 본인 입고 취소 목록을 만든다.
- 취소는 delete_lots — 판매에 쓰였거나 일부 차감된 입고는 지우지 않는다.
  지운 입고에 입고 청구(STOCKIN-)가 있었으면 함께 지운다(입금완료분은 남긴다).
"""
from datetime import datetime

import db_inventory as dbi

USER_LOT_MEMO = '사용자 직접 입고'      # pages_lib.inventory_page.USER_LOT_MEMO 와 같은 값
KINDS = ('self', 'bill', 'old')


class OpError(ValueError):
    pass


def lot_source(memo) -> str:
    """입고 memo → 사람이 읽는 출처 (receipt_settle_page._lot_source 와 같은 규칙)."""
    m = str(memo or '')
    if m.startswith('영수증정산'):
        return '🧾 영수증 정산'
    if '고객 반품 재입고' in m:
        return '📥 고객 반품'
    if m.startswith('관리자 수동 입고'):
        return '🛠 수동 입출고'
    if m.startswith(USER_LOT_MEMO):
        return '🙋 사용자 직접 입고'
    if m.startswith('대량구매') or '추천건' in m:
        return '🏷 대량구매'
    return '➕ 직접 입고' if not m else m[:16]


def manual_in(*, name, pno, owner, cost, packs, split=1, list_price=0,
              date='', kind='self', by='', self_only=False) -> dict:
    """재고 직접 입고. self_only=True면 사용자 본인 화면(보유자=by, kind=self 고정)."""
    name, pno = str(name or '').strip(), str(pno or '').strip()
    if self_only:
        owner, kind = by, 'self'
    owner = str(owner or '').strip()
    cost, packs, split = int(cost or 0), int(packs or 0), max(1, int(split or 1))
    if kind not in KINDS:
        raise OpError('입고 종류가 올바르지 않습니다')
    if not (name and pno and owner):
        raise OpError('상품명·상품번호' + ('를' if self_only else '·보유자를') + ' 채우세요.')
    if packs < 1:
        raise OpError('수량(팩)은 1 이상이어야 합니다')
    if self_only and cost <= 0:
        raise OpError('구입가(1팩)를 넣으세요 — 다른 판매자가 빌려 쓸 때 이 값으로 정산됩니다.')
    date = str(date or '')[:10] or datetime.now().strftime('%Y-%m-%d')
    try:
        datetime.strptime(date, '%Y-%m-%d')
    except ValueError:
        raise OpError('입고일 형식이 올바르지 않습니다')

    lid = dbi.add_lot(pno, name, owner, cost, packs, split_qty=split, received_at=date,
                      list_price=int(list_price or cost), paid=0 if kind == 'old' else 1,
                      memo=(USER_LOT_MEMO if self_only else ''))
    out = {'lot_id': lid, 'units': packs * split, 'billed': 0, 'bill_error': ''}
    if lid and kind == 'bill':
        try:
            import settle_core as sc
            out['billed'] = int(sc.bill_stock_intake(date, owner, [{
                'lot_id': lid, 'costco_no': pno, 'name': name, 'units': packs * split,
                'split_qty': split, 'pack_price': cost}], created_by=by) or 0)
        except Exception as e:                      # 입고는 됐다 — 청구 실패만 알린다
            out['bill_error'] = str(e)
    return out


def _row(l) -> dict:
    sq = max(1, int(l.get('split_qty') or 1))
    used = int(l.get('used') or 0)
    qi, ql = int(l.get('qty_in') or 0), int(l.get('qty_left') or 0)
    return {'id': int(l['id']), 'received_at': str(l.get('received_at') or ''),
            'owner': str(l.get('owner') or ''), 'product_no': str(l.get('product_no') or ''),
            'product_name': str(l.get('product_name') or ''),
            'qty_in': qi, 'qty_left': ql, 'split_qty': sq, 'packs': qi // sq,
            'pack_cost': int(l.get('unit_cost') or 0) * sq, 'used': used,
            'paid': int(l.get('paid') or 0), 'source': lot_source(l.get('memo')),
            'can_delete': (used == 0 and qi == ql)}


def list_lots(*, owner='', date='', mine_only_user='', limit=400) -> list:
    """입고 목록. mine_only_user가 있으면 그 사용자가 직접 넣은 입고만."""
    if mine_only_user:
        lots = [l for l in dbi.find_lots(owner=mine_only_user)
                if str(l.get('memo') or '').startswith(USER_LOT_MEMO)]
    else:
        lots = dbi.find_lots(date_from=date, date_to=date, owner=owner or None)
    return [_row(l) for l in lots[:max(1, int(limit))]]


def lot_dates(limit=60) -> list:
    """입고일 목록(최근 것부터) — 관리자 취소 화면의 날짜 고르기용."""
    seen = []
    for l in dbi.find_lots():
        d = str(l.get('received_at') or '')
        if d and d not in seen:
            seen.append(d)
            if len(seen) >= limit:
                break
    return seen


def undo_lots(ids, *, only_user='') -> dict:
    """입고 취소. only_user가 있으면 그 사용자가 직접 넣은 입고만 지운다."""
    ids = [int(i) for i in (ids or [])]
    if only_user:
        mine = {int(l['id']) for l in dbi.find_lots(owner=only_user)
                if str(l.get('memo') or '').startswith(USER_LOT_MEMO)}
        ids = [i for i in ids if i in mine]
    if not ids:
        raise OpError('취소할 입고를 고르세요')
    res = dbi.delete_lots(ids)
    ub = {}
    if res.get('deleted_ids') and not only_user:
        try:
            import settle_core as sc
            ub = sc.unbill_stock_intake(res['deleted_ids']) or {}
        except Exception:
            ub = {}
    return {'deleted': int(res.get('deleted') or 0), 'skipped': res.get('skipped') or [],
            'unbilled': int(ub.get('removed') or 0), 'kept_paid': list(ub.get('kept_paid') or [])}


def set_paid(lot_id, paid) -> bool:
    return bool(dbi.set_lot_paid(int(lot_id), 1 if paid else 0))
