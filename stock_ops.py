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


# ── 🛠 수동 입출고 (receipt_settle_page._render_manual_stock 규칙) ──
ADJ_KINDS = ('fix', 'self', 'bill')   # fix=수량 정정(나갈 때 청구) · self=본인 구매 · bill=대신 구매·지금 청구


def owner_items(owner) -> list:
    """보유자가 가진 상품(남은 것만) — 수동 입출고에서 고르는 목록."""
    return [{'product_no': str(r.get('product_no') or ''), 'product_name': str(r.get('product_name') or ''),
             'qty_left': int(r.get('qty_left') or 0), 'unit_cost': int(r.get('unit_cost') or 0),
             'list_price': int(r.get('list_price') or 0),
             'xfer_unit': int(r.get('unit_cost') or 0) + int(dbi.cross_surcharge_for(r.get('unit_cost'), r.get('list_price')) or 0)}
            for r in dbi.get_stock_summary(owner=str(owner or '')) or []]


def adjust(*, owner, pno, qty, reason, by='', name='', cost=0, split=1, kind='fix') -> dict:
    """실물과 장부가 다를 때 ± 조정. +는 새 입고(lot), −는 오래된 입고부터 뺀다(ADJ- 이동 기록).

    기존 상품을 고르면 cost는 1개 원가·split=1(이미 소분 단위로 들어가 있다),
    새 상품이면 cost는 1팩 가격·split=소분수.
    """
    qty = int(qty or 0)
    if kind not in ADJ_KINDS:
        raise OpError('입고 종류가 올바르지 않습니다')
    if not str(reason or '').strip():
        raise OpError('조정 사유를 입력하세요.')
    r = dbi.adjust_stock(str(owner or '').strip(), str(pno or '').strip(), qty, str(reason).strip(),
                         by=by, product_name=str(name or ''), unit_cost=int(cost or 0),
                         split_qty=max(1, int(split or 1)),
                         paid=1 if (qty > 0 and kind != 'fix') else 0)
    if not r.get('ok'):
        raise OpError(r.get('msg') or '조정 실패')
    out = {'msg': r.get('msg', ''), 'billed': 0, 'bill_error': ''}
    if qty > 0 and kind == 'bill' and r.get('lot_id'):
        try:
            import settle_core as sc
            out['billed'] = int(sc.bill_stock_intake(datetime.now().strftime('%Y-%m-%d'), owner, [{
                'lot_id': r['lot_id'], 'costco_no': str(pno).strip(), 'name': str(name or ''),
                'units': qty, 'split_qty': max(1, int(split or 1)), 'pack_price': int(cost or 0)}],
                created_by=by) or 0)
        except Exception as e:
            out['bill_error'] = str(e)
    return out

# ── 🔁 빌려 출고 옮기기 (inventory_page._borrow_merge 규칙) ──
def borrow_list(owner) -> dict:
    """보유자의 '빌려 출고'로 따로 등록돼 뺀 1회용 재고 + 옮길 실제 재고 후보(이름이 맞는 것 추천)."""
    owner = str(owner or '').strip()
    real = [it for it in owner_items(owner) if not it['product_no'].startswith('BORROW-')]
    try:
        import receipt_settle as _rs
        cands = [{'_pn': it['product_no'], 'name': it['product_name']} for it in real]
    except Exception:
        _rs, cands = None, []
    rows = []
    for b in dbi.get_borrow_lots(owner):
        sug = ''
        if _rs and cands:
            try:
                bm, _ = _rs.best_name_match(str(b.get('product_name') or ''), cands)
                sug = str(bm['_pn']) if bm else ''
            except Exception:
                sug = ''
        if sug == str(b.get('product_no') or ''):
            sug = ''
        mv = b.get('moves') or []
        rows.append({'id': int(b['id']), 'date': str(b.get('received_at') or '')[:10],
                     'product_no': str(b.get('product_no') or ''),
                     'product_name': str(b.get('product_name') or ''),
                     'sellers': sorted({str(m.get('seller') or '') for m in mv}),
                     'orders': [str(m.get('order_no') or '') for m in mv],
                     'qty': sum(int(m.get('qty') or 0) for m in mv), 'suggest': sug})
    return {'rows': rows, 'targets': real}


def borrow_merge(*, owner, items, by='') -> dict:
    """items=[{id, pno}] — 고른 실제 재고(pno)별로 묶어 merge_borrow_lots를 부른다."""
    groups = {}
    for it in items or []:
        pno = str(it.get('pno') or '').strip()
        if not pno or pno.startswith('BORROW-'):
            raise OpError('옮길 실제 재고를 고르세요')
        groups.setdefault(pno, []).append(int(it['id']))
    if not groups:
        raise OpError('옮길 기록을 고르세요')
    out = {'merged': 0, 'units': 0, 'short': [], 'skipped': []}
    for pno, ids in groups.items():
        r = dbi.merge_borrow_lots(str(owner or '').strip(), pno, ids, by=by)
        for k in ('merged', 'units'):
            out[k] += int(r.get(k) or 0)
        out['short'] += list(r.get('short') or [])
        out['skipped'] += list(r.get('skipped') or [])
    return out


# ── 🔁 재고 넘기기 (inventory_page._stock_transfer 규칙) ──
def transfer(*, owner, pno, to, qty, unit, order_ref='', deduct=True, by='', label=None) -> dict:
    """보유자 재고를 다른 판매자가 가져가 보냈을 때 — 보유자 재고를 빼고, 보유자 예치금에
    '재고 판매 적립', deduct면 가져간 판매자 예치금에서 뺀다. 금액 = 1개 금액 × 수량
    (기본값은 할인가로 산 재고면 할인가+1,000원, 정상가면 산 값 — xfer_unit)."""
    import db_deposit as dep
    owner, pno, to = str(owner or '').strip(), str(pno or '').strip(), str(to or '').strip()
    qty, unit = int(qty or 0), int(unit or 0)
    if not owner or not pno:
        raise OpError('보유자와 상품을 고르세요')
    if not to or to == owner:
        raise OpError('가져간 판매자를 고르세요 (보유자 본인은 안 됩니다)')
    if qty <= 0 or unit <= 0:
        raise OpError('수량과 1개 금액을 확인하세요')
    item = next((it for it in owner_items(owner) if it['product_no'] == pno), None)
    if not item:
        raise OpError('그 보유자에게 이 상품 재고가 없습니다')
    if qty > item['qty_left']:
        raise OpError(f"남은 재고 {item['qty_left']}개보다 많이 넘길 수 없습니다")
    who = label or (lambda u: u)
    now = datetime.now()
    key = f"XFER-{now.strftime('%Y%m%d%H%M%S')}"
    r = dbi.consume_for_sale(to, pno, qty, key, dispatched_at=now.strftime('%Y-%m-%d'),
                             platform='transfer', owner=owner)
    if not r.get('consumed'):
        raise OpError('재고를 빼지 못했습니다 — 남은 수량을 확인하세요.')
    try:
        c = dbi._conn()
        c.execute("UPDATE inventory_moves SET settle_status='SETTLED', settled_at=? WHERE order_no=?",
                  (now.strftime('%Y-%m-%d %H:%M:%S'), key))
        c.commit()
        c.close()
    except Exception:
        pass
    amt = unit * qty
    pname = item['product_name'][:30]
    ref = str(order_ref or '').strip()
    dep.stock_credit(owner, amt, key, f"재고 넘기기 · {pname} {qty}개 → {who(to)}"
                     + (f" · 주문 {ref}" if ref else ""), by=by)
    out = {'key': key, 'amount': amt, 'credited': amt, 'deducted': 0, 'deduct_error': ''}
    if deduct:
        d = dep.adjust(to, -amt, f"재고 넘겨받음 · {pname} {qty}개 ← {who(owner)}"
                       + (f" · 주문 {ref}" if ref else "") + f" [{key}]", by=by)
        if d.get('ok'):
            out['deducted'] = amt
        else:
            out['deduct_error'] = str(d.get('msg') or '판매자 예치금 차감 실패')
    return out


# ── 💳 타인 재고 판매 정산 장부 (inventory_page._admin_settlement 규칙) ──
def ledger_list() -> dict:
    """판매자에게 받아 보유자에게 줄 것(PENDING) — 보유자×판매자×상품 한 줄 + 차감 건별 내역.
    금액 = 구입가 × 수량 + 웃돈. 영수증 정산에서 확정된 건은 보유자 예치금에 자동 적립되고 닫힌다."""
    rows = []
    for r in dbi.get_cross_settlement_summary('PENDING') or []:
        mv = dbi.get_cross_moves(r['owner'], r['seller'], r['product_no']) or []
        rows.append({
            'owner': str(r['owner']), 'seller': str(r['seller']), 'product_no': str(r['product_no'] or ''),
            'product_name': next((str(m['product_name']) for m in mv if m.get('product_name')), ''),
            'qty': int(r['qty'] or 0), 'surcharge': int(r['surcharge'] or 0), 'payable': int(r['payable'] or 0),
            'moves': [{'dispatched_at': str(m.get('dispatched_at') or '')[:16], 'order_no': str(m.get('order_no') or ''),
                       'product_name': str(m.get('product_name') or ''), 'qty': int(m.get('qty') or 0),
                       'unit_cost': int(m.get('unit_cost') or 0), 'surcharge': int(m.get('surcharge') or 0),
                       'amount': int(m.get('unit_cost') or 0) * int(m.get('qty') or 0) + int(m.get('surcharge') or 0),
                       'lot_received_at': str(m.get('lot_received_at') or '')[:10],
                       'platform': str(m.get('platform') or '')} for m in mv],
        })
    return {'rows': rows, 'total': sum(r['payable'] for r in rows)}


def ledger_settle(owner, seller, pno) -> int:
    """정산완료 — 그 보유자×판매자×상품의 PENDING 차감을 SETTLED로."""
    if not str(owner or '').strip() or not str(seller or '').strip():
        raise OpError('보유자와 판매자가 필요합니다')
    return dbi.mark_cross_settled(str(owner).strip(), str(seller).strip(), str(pno or '').strip() or None)
