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


# ── 📢 공지 · 🏷 할인제품(대량구매) · ✅ 요청 승인·입고 ─────────────────
# Streamlit inventory_page._admin_notices / _admin_deals / _admin_requests /
# _user_notices / _user_requests 와 같은 규칙.
def notice_list() -> list:
    import db_notices as dn
    today = datetime.now().strftime("%Y-%m-%d")
    out = []
    for n in dn.get_notices(active_only=False, limit=50):
        exp = bool(n.get('ends_at')) and n['ends_at'] < today
        n['state'] = 'live' if (n.get('active') and not exp) else ('expired' if exp else 'hidden')
        out.append(n)
    return out


def notice_add(*, title, body='', level='info', pinned=False, ends_at='', by='') -> int:
    import db_notices as dn
    if not str(title or '').strip():
        raise OpError('제목을 입력하세요')
    if level not in dn.LEVELS:
        level = 'info'
    if ends_at:
        try:
            datetime.strptime(str(ends_at), "%Y-%m-%d")
        except ValueError:
            raise OpError('표시 종료일 형식이 잘못됐습니다')
    return dn.create_notice(str(title), str(body or ''), level=level, pinned=bool(pinned),
                            ends_at=str(ends_at or ''), created_by=by)


def notice_active(nid, active) -> bool:
    import db_notices as dn
    return dn.set_notice_active(int(nid), bool(active))


def notice_delete(nid) -> bool:
    import db_notices as dn
    return dn.delete_notice(int(nid))


def deal_products(username, kw) -> list:
    """할인제품 등록용 제품 검색 — 공유 제품DB + 내 판매가 (inventory_page._search_products)."""
    from db import get_shared_products, get_all_products
    kw = str(kw or '').strip().lower()
    if not kw:
        return []
    try:
        shared = get_shared_products() or []
    except Exception:
        shared = []
    try:
        mine = get_all_products(username) or []
    except Exception:
        mine = []
    sale = {}
    for p in mine:
        pn = str(p.get('product_no') or '').strip()
        if pn and int(p.get('sale_price') or 0) > 0:
            sale.setdefault(pn, int(p['sale_price']))
    out = []
    for s in shared:
        name = str(s.get('costco_name') or '')
        pn = str(s.get('product_no') or '').strip()
        if not pn or (kw not in name.lower() and kw not in pn.lower()):
            continue
        out.append({'product_no': pn, 'name': name, 'unit_price': int(s.get('unit_price') or 0),
                    'split_qty': max(1, int(s.get('split_qty') or 1)), 'sale_price': sale.get(pn, 0)})
        if len(out) >= 50:
            break
    return out


def deal_list(*, status=None, username='') -> list:
    """추천건 + 요청/승인 합계 + 잔여 + (username이면) 그 사람 요청."""
    mine = {r['deal_id']: r for r in dbi.get_bulk_requests(username=username)} if username else {}
    out = []
    for d in dbi.get_bulk_deals(status=status, limit=50):
        s = dbi.get_deal_request_summary(d['id'])
        lim = int(d.get('total_limit') or 0)
        d['req_total'] = int(s.get('req_total') or 0)
        d['approved_total'] = int(s.get('approved_total') or 0)
        d['left'] = max(0, lim - d['approved_total']) if lim else None
        n, sp = int(d.get('normal_price') or 0), int(d.get('sale_price') or 0)
        d['rate'] = round((1 - sp / n) * 100) if n > sp > 0 else 0
        if username:
            g = mine.get(d['id'])
            d['mine'] = ({'status': g['status'], 'req_qty': int(g['req_qty'] or 0),
                          'approved_qty': int(g['approved_qty'] or 0)} if g else None)
        out.append(d)
    return out


def deal_add(*, name, pno, sale, normal=0, split=1, limit=0, deadline='', memo='', by='') -> int:
    if not str(name or '').strip():
        raise OpError('상품을 고르세요')
    sale, normal = int(sale or 0), int(normal or 0)
    if sale <= 0:
        raise OpError('할인금액을 입력하세요')
    if normal and sale >= normal:
        raise OpError(f'할인금액({sale:,}원)이 기존 판매금액({normal:,}원)보다 싸야 합니다')
    if deadline:
        try:
            datetime.strptime(str(deadline), "%Y-%m-%d")
        except ValueError:
            raise OpError('마감일 형식이 잘못됐습니다')
    did = dbi.create_bulk_deal(str(name).strip(), sale, product_no=str(pno or '').strip(),
                               normal_price=normal, split_qty=max(1, int(split or 1)),
                               total_limit=max(0, int(limit or 0)), deadline=str(deadline or ''),
                               memo=str(memo or ''), created_by=by)
    if not did:
        raise OpError('등록하지 못했습니다')
    return did


def deal_status(did, status) -> bool:
    if status not in ('OPEN', 'CLOSED'):
        raise OpError('상태가 잘못됐습니다')
    return dbi.set_deal_status(int(did), status)


def deal_delete(did) -> bool:
    if not dbi.delete_bulk_deal(int(did)):
        raise OpError('이미 입고된 재고가 있어 삭제할 수 없습니다')
    return True


def request_add(*, deal_id, username, qty) -> bool:
    """사용자 요청. 진행 중(OPEN)인 추천건에만, 승인된 요청은 못 바꾼다."""
    qty = int(qty or 0)
    if qty <= 0:
        raise OpError('수량을 입력하세요')
    d = dbi.get_bulk_deal(int(deal_id))
    if not d or d.get('status') != 'OPEN':
        raise OpError('마감됐거나 없는 추천건입니다')
    got = [r for r in dbi.get_bulk_requests(deal_id=int(deal_id), username=username)]
    if got and got[0]['status'] == 'APPROVED':
        raise OpError('이미 승인된 요청은 바꿀 수 없습니다. 관리자에게 문의하세요')
    return dbi.request_bulk_purchase(int(deal_id), username, qty)


def request_list(*, username='', status=None) -> list:
    return dbi.get_bulk_requests(username=username or None, status=status)


def request_decide(*, req_id, approve, qty=0, by='') -> bool:
    if approve and int(qty or 0) <= 0:
        raise OpError('승인 수량을 1 이상으로 넣으세요 (안 줄 거면 거절)')
    return dbi.decide_bulk_request(int(req_id), bool(approve), int(qty or 0), decided_by=by)


def receive_ready() -> list:
    """입고할 추천건 — 승인된 요청이 있고 아직 입고 안 한 것."""
    return [d for d in deal_list() if d['status'] in ('OPEN', 'CLOSED') and d['approved_total'] > 0]


def deal_receive(did, date='') -> int:
    if date:
        try:
            datetime.strptime(str(date), "%Y-%m-%d")
        except ValueError:
            raise OpError('입고일 형식이 잘못됐습니다')
    n = dbi.receive_deal_lots(int(did), received_at=str(date or ''))
    if not n:
        raise OpError('이미 입고 처리된 추천건입니다')
    return n


# ── ✏️ 내가 넣은 재고 고치기 · ↩️ 반품 요청 / 본인 직접 반품 (판매자) ─────────
def _rr_conn():
    conn = dbi._conn()
    dbi._ensure_tables(conn)
    conn.execute("""CREATE TABLE IF NOT EXISTS stock_return_requests (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        owner TEXT NOT NULL, lot_id INTEGER NOT NULL, product_no TEXT DEFAULT '',
        product_name TEXT DEFAULT '', qty INTEGER NOT NULL, memo TEXT DEFAULT '',
        status TEXT DEFAULT 'PENDING', requested_at TEXT NOT NULL,
        decided_at TEXT DEFAULT '', decided_by TEXT DEFAULT '')""")
    return conn


def _lot(conn, lot_id):
    r = conn.execute("SELECT * FROM inventory_lots WHERE id=?", (int(lot_id),)).fetchone()
    return dict(r) if r else None


def my_editable_lots(owner) -> list:
    """판매자가 바로 고칠 수 있는 재고 = 본인이 직접 넣은 입고(본인 구매)만."""
    return [l for l in dbi.get_inventory_lots(owner=owner, only_active=False)
            if str(l.get('status') or '') == 'ACTIVE'
            and str(l.get('memo') or '').startswith(USER_LOT_MEMO)]


def my_lot_edit(*, owner, lot_id, qty_left, unit_cost, list_price, reason) -> str:
    """본인 입고 한 건 고치기 — 남은 수량은 줄이기만(늘리려면 새로 입고), 구입가·정가는 1개 기준."""
    reason = str(reason or '').strip()
    if not reason:
        raise OpError('고치는 사유를 적으세요')
    conn = dbi._conn()
    try:
        lot = _lot(conn, lot_id)
    finally:
        conn.close()
    if (not lot or lot['owner'] != owner or str(lot.get('status')) != 'ACTIVE'
            or not str(lot.get('memo') or '').startswith(USER_LOT_MEMO)):
        raise OpError('본인이 직접 넣은 재고만 고칠 수 있습니다 — 나머지는 관리자에게 요청하세요')
    cur, new = int(lot['qty_left'] or 0), int(qty_left)
    if new < 0:
        raise OpError('남은 수량은 0 이상이어야 합니다')
    if new > cur:
        raise OpError(f'남은 수량은 줄이기만 됩니다(지금 {cur}개). 늘리려면 ➕ 내 재고 입고로 새로 넣으세요')
    done = []
    if new < cur:
        r = dbi.adjust_stock(owner, str(lot['product_no']), -(cur - new),
                             f"본인 재고 수정 · {reason}", by=owner, only_lot=int(lot_id))
        if not r.get('ok'):
            raise OpError(r.get('msg') or '수량을 줄이지 못했습니다')
        done.append(f'남은 수량 {cur}→{new}개')
    uc, lp = max(0, int(unit_cost or 0)), max(0, int(list_price or 0))
    if uc != int(lot['unit_cost'] or 0) or lp != int(lot.get('list_price') or 0):
        conn = dbi._conn()
        try:
            conn.execute("UPDATE inventory_lots SET unit_cost=?, list_price=?, memo=memo||? WHERE id=?",
                         (uc, lp, f" · 가격수정 {datetime.now():%m/%d} {reason}", int(lot_id)))
            conn.commit()
        finally:
            conn.close()
        done.append(f'구입가 {uc:,}원 · 정가 {lp:,}원')
    if not done:
        raise OpError('바뀐 것이 없습니다')
    return ' · '.join(done)


def return_requests(*, status='PENDING', owner=None) -> list:
    conn = _rr_conn()
    try:
        sql = "SELECT * FROM stock_return_requests WHERE 1=1"
        p = []
        if status:
            sql += " AND status=?"; p.append(status)
        if owner:
            sql += " AND owner=?"; p.append(owner)
        return [dict(r) for r in conn.execute(sql + " ORDER BY id DESC LIMIT 300", p).fetchall()]
    finally:
        conn.close()


def _check_items(conn, owner, items):
    out = []
    for it in items or []:
        lot = _lot(conn, it.get('lot_id'))
        q = int(it.get('qty') or 0)
        if not lot or lot['owner'] != owner or str(lot.get('status')) != 'ACTIVE':
            raise OpError('본인 재고만 고를 수 있습니다')
        if q <= 0 or q > int(lot['qty_left'] or 0):
            raise OpError(f"{str(lot['product_name'])[:20]}: 반품 수량은 1~{lot['qty_left']}개")
        out.append((lot, q))
    if not out:
        raise OpError('반품할 재고를 고르세요')
    return out


def return_request(*, owner, items, memo='') -> int:
    """관리자에게 매장 반품 요청. 같은 입고에 대기 중 요청이 있으면 수량만 바꾼다."""
    conn = _rr_conn()
    try:
        picks = _check_items(conn, owner, items)
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        for lot, q in picks:
            ex = conn.execute("SELECT id FROM stock_return_requests WHERE lot_id=? AND status='PENDING'",
                              (lot['id'],)).fetchone()
            if ex:
                conn.execute("UPDATE stock_return_requests SET qty=?, memo=?, requested_at=? WHERE id=?",
                             (q, str(memo or ''), now, ex['id']))
            else:
                conn.execute("""INSERT INTO stock_return_requests
                    (owner, lot_id, product_no, product_name, qty, memo, requested_at)
                    VALUES (?,?,?,?,?,?,?)""",
                    (owner, lot['id'], lot['product_no'], lot['product_name'], q, str(memo or ''), now))
        conn.commit()
        return len(picks)
    finally:
        conn.close()


def return_close(ids, status, by='') -> int:
    if status not in ('DONE', 'REJECTED'):
        raise OpError('상태가 잘못됐습니다')
    ids = [int(i) for i in ids or []]
    if not ids:
        return 0
    conn = _rr_conn()
    try:
        n = conn.execute(f"UPDATE stock_return_requests SET status=?, decided_at=?, decided_by=? "
                         f"WHERE status='PENDING' AND id IN ({','.join('?' * len(ids))})",
                         [status, datetime.now().strftime("%Y-%m-%d %H:%M:%S"), by, *ids]).rowcount
        conn.commit()
        return n
    finally:
        conn.close()


def return_self(*, owner, items, memo='') -> dict:
    """본인이 매장에 직접 반품 — 환불은 본인이 받으므로 재고에서만 뺀다.
    보유자가 값을 낸(결제된) 재고만. 결제 안 된 재고는 관리자 돈이라 요청으로만."""
    conn = _rr_conn()
    try:
        picks = _check_items(conn, owner, items)
    finally:
        conn.close()
    bad = [str(l['product_name'])[:20] for l, _ in picks if not int(l.get('paid') or 0)]
    if bad:
        raise OpError('아직 값을 내지 않은 재고(관리자 돈)는 직접 반품할 수 없습니다 — 반품 요청으로 보내세요: '
                      + ', '.join(bad))
    done, units = 0, 0
    for lot, q in picks:
        r = dbi.adjust_stock(owner, str(lot['product_no']), -q,
                             "본인 직접 매장반품" + (f" · {memo}" if str(memo or '').strip() else ''),
                             by=owner, only_lot=int(lot['id']))
        if not r.get('ok'):
            raise OpError(f"{str(lot['product_name'])[:20]}: {r.get('msg')}")
        done += 1
        units += q
        conn = _rr_conn()
        try:
            conn.execute("UPDATE stock_return_requests SET status='DONE', decided_at=?, decided_by=? "
                         "WHERE lot_id=? AND status='PENDING'",
                         (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), owner + '(본인 반품)', lot['id']))
            conn.commit()
        finally:
            conn.close()
    return {'lots': done, 'units': units}
