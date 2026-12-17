"""정산된 품목 고치기 — 정산·청구 화면에서 바로 (재고 보유자 변경·영수증 품목·금액 지정).

예전에는 품목을 지우고 → 영수증 정산으로 가서 → 그날을 다시 매칭 → 정산 요청까지 해야
했고, 발송 때 본인 재고에서 빠진 건은 다시 매칭해도 본인 재고로 돌아왔다(발송 차감은
정산을 지워도 안 되돌아간다). 여기서는 **고른 주문만** 바꾼다.

한 트랜잭션 — 재고(inventory_*)·예치금(deposit_ledger)·원장(settle_item)이 모두 auth.db라
하나라도 안 되면 전부 취소된다:
  ① 이 주문이 뺀 재고를 **그 입고분으로** 되돌린다(발송 차감 포함 — 결제됨 표시 유지)
  ② 이 주문으로 적립한 예치금을 취소 행으로 되돌린다
  ③ 새 보유자 재고를 빼고(오래된 입고부터) ④ 남의 재고면 그 금액을 보유자에게 적립한다
  ⑤ 품목을 새 값으로 바꾼다
그 뒤 청구서와 주문 구입가를 다시 계산한다(둘 다 다시 불러도 같은 값).

고친 행은 메모가 PIN으로 시작한다. 영수증 정산을 다시 돌려도 자동매칭이 덮지 않게
pinned_rows()가 그 값을 미리보기에 다시 얹는다.
"""
import sqlite3

import db_settle as _ds
import db_deposit as _dep
import db_inventory as _inv

PIN = '✏️정산수정'
MODE_STOCK, MODE_RECEIPT, MODE_MANUAL = 'stock', 'receipt', 'manual'


class EditError(Exception):
    """고칠 수 없는 이유 — 화면에 그대로 보여 준다."""


def _i(v):
    try:
        return int(float(v or 0))
    except (TypeError, ValueError):
        return 0


def _prepare():
    """테이블 보장 — 트랜잭션 **밖에서** 한다(안에서 하면 중간에 커밋된다)."""
    c = _ds._conn()
    _ds.ensure(c)
    _dep.ensure(c)
    _inv._ensure_tables(c)
    c.commit()
    c.close()


def _product_of(item):
    """이 주문의 상품 레코드(소분·묶음 해석용). 없으면 None."""
    try:
        import receipt_settle as _rs
        m = _rs._naver_to_product_map(str(item['username']))
        return m.get(_rs._norm(item.get('naver_no'))) or m.get(_rs._norm(item.get('product_no')))
    except Exception:
        return None


def _is_self(username):
    try:
        import receipt_settle as _rs
        return bool(_rs.is_self_purchase(username))
    except Exception:
        return False


def _load(conn, item_id):
    r = conn.execute("SELECT * FROM settle_item WHERE id=?", (int(item_id),)).fetchone()
    if r is None:
        raise EditError("이 품목이 이미 지워졌습니다 — 화면을 새로고침하세요.")
    it = dict(r)
    u, o, d = str(it['username']), str(it['order_no'] or ''), str(it['settle_date'])
    src = str(it['source'] or '')
    if not o or o.split('-')[0] in ('STOCKIN', 'MEMO', 'ADD'):
        raise EditError("주문 없이 직접 청구한 줄입니다 — 삭제한 뒤 영수증 정산에서 다시 넣으세요.")
    if src == 'online':
        raise EditError("온라인몰 직배송 건입니다(택배비 제외와 묶여 있음) — 영수증 정산의 온라인몰 지정에서 푸세요.")
    if src == 'self':
        raise EditError("직접구매자 본인 영수증 건이라 여기서 바꾸지 않습니다.")
    inv = conn.execute("SELECT status FROM settle_invoice WHERE settle_date=? AND username=?",
                       (d, u)).fetchone()
    if inv is not None and str(inv['status']) == 'paid':
        raise EditError("입금완료된 날입니다 — 먼저 '입금완료 취소'를 누르세요.")
    if conn.execute("SELECT COUNT(*) FROM settle_item WHERE order_no=? AND id<>?",
                    (o, it['id'])).fetchone()[0]:
        raise EditError("한 주문이 여러 줄·여러 날짜로 나뉘어 정산돼 있어 재고를 나눠 되돌릴 수 없습니다.")
    return it


def _units(item, product_no):
    import settle_core as _sc
    return _sc._units_of(item['username'], product_no, item.get('product_name'), item.get('qty'))


def _step(conn, spec, by=''):
    """한 품목을 conn 위에서 바꾸고 결과(before/after·효과)를 돌려준다. 커밋은 부르는 쪽."""
    it = _load(conn, spec['id'])
    u, o, d = str(it['username']), str(it['order_no']), str(it['settle_date'])
    mode = spec['mode']
    eff = []                       # (종류, 사람, 값) — 화면 요약용

    # ── ① 이 주문이 뺀 재고 되돌리기 ──
    moves = [dict(m) for m in conn.execute("SELECT * FROM inventory_moves WHERE order_no=?", (o,))]
    credit = {}
    for r in conn.execute("SELECT DISTINCT username FROM deposit_ledger WHERE kind='stock_credit' "
                          "AND memo LIKE ?", (f"%[주문 {o}]%",)).fetchall():
        n = _dep._stock_credit_net(conn, r['username'], o)
        if n > 0:
            credit[str(r['username'])] = n
    for m in moves:
        if str(m['seller']) != u:
            raise EditError("이 주문번호의 재고 차감이 다른 판매자로 기록돼 있습니다 — 재고 조회에서 확인하세요.")
        if _i(m['is_cross']) and str(m['settle_status']) == 'SETTLED' and not credit.get(str(m['owner'])):
            raise EditError("관리자가 정산 장부에서 이미 지급을 마친 재고 건입니다 — 자동으로 바꾸지 않습니다.")
    for m in moves:
        lot = conn.execute("SELECT status, memo FROM inventory_lots WHERE id=?", (m['lot_id'],)).fetchone()
        if lot is None or str(lot['status']) not in ('ACTIVE', 'LOAN'):
            raise EditError("되돌릴 입고분이 취소·마감된 상태입니다 — 재고 관리에서 먼저 확인하세요.")
        conn.execute("DELETE FROM inventory_moves WHERE id=?", (m['id'],))
        # 장부에 없던 물건을 빌린 기록(LOAN)은 실제 재고가 아니다 — 남은 수량을 늘리지 않는다
        if str(lot['status']) == 'ACTIVE':
            conn.execute("UPDATE inventory_lots SET qty_left=qty_left+? WHERE id=?",
                         (_i(m['qty']), m['lot_id']))
            eff.append(('stock', str(m['owner']), _i(m['qty'])))
    # ── ② 적립 취소 ──
    for ow, n in credit.items():
        _dep._insert(conn, ow, _dep._today(), 'stock_credit', -n, settle_date=d,
                     memo=f"재고 판매 적립 취소(정산 수정) [주문 {o}]", by=by)
        eff.append(('dep', ow, -n))

    new = {'source': '', 'stock_owner': '', 'product_no': str(it['product_no'] or ''),
           'qty': 0, 'unit_price': 0, 'amount': 0, 'split_qty': _i(it['split_qty']) or 1,
           'pack': _i(it['pack']) or 1, 'receipt_date': str(it['receipt_date'] or d)}
    basis, takes, warn, what = 0, [], [], ''
    new_lots = set()
    want_amt = spec.get('amount')
    qty = max(1, _i(it['qty']))
    # 예전에 '일부만 재고'로 나눈 줄(영수증 줄에 보유자가 붙음)은 줄 수량이 영수증 몫뿐이다 —
    #   다시 고칠 때는 재고로 나간 몫을 더해 주문 전체 수량으로 되돌린다
    if str(it['source']) == 'receipt' and str(it['stock_owner'] or ''):
        qty += sum(_i(m['qty']) for m in moves)
    new['qty'] = qty

    if mode == MODE_STOCK:
        ow = str(spec.get('owner') or '').strip()
        pno = str(spec.get('stock_no') or it['product_no'] or '').strip()
        if spec.get('manual') and not pno:
            pno = f"BORROW-{o}"
        if not ow or not pno:
            raise EditError("재고 보유자와 상품번호가 필요합니다.")
        # 일부만 재고에서 나감(12/16) — k개는 재고, 나머지는 그날 영수증 품목
        k = _i(spec.get('stock_qty'))
        split = 0 < k < qty
        if split:
            import settle_core as _scu
            need = _scu._units_of(u, pno, it.get('product_name'), k)
        else:
            need = _units(it, pno)
        cross = ow != u
        left, unpaid = need, 0
        for l in conn.execute("SELECT * FROM inventory_lots WHERE owner=? AND product_no=? AND status='ACTIVE' "
                              "AND qty_left>0 ORDER BY received_at, id", (ow, pno)).fetchall():
            if left <= 0:
                break
            t = min(left, _i(l['qty_left']))
            c = _i(l['unit_cost'])
            sur = _inv.cross_surcharge_for(c, l['list_price']) * t if cross else 0
            takes.append((int(l['id']), t, c, sur))
            basis += c * t
            if not _i(l['paid']):
                unpaid += c * t
            left -= t
        if left > 0 and spec.get('manual'):
            # 수동 — 장부에 없는 물건. 모자란 만큼만 그 보유자 재고로 등록하고 바로 뺀다.
            #   보유자가 이미 사 둔 물건이므로 '결제됨'(따로 청구하지 않음).
            #   단가: 청구액을 적었으면 장부에서 나간 몫을 뺀 나머지, 아니면 이 품목의 팩단가.
            led = sum(t[1] * t[2] + t[3] for t in takes)
            if want_amt is not None and _i(want_amt) > 0:
                per = max(0, _i(want_amt) - led) // left
            else:
                per = _i(it['unit_price']) * (k if split else qty) // max(1, need)
            if cross and per <= 0:
                raise EditError("장부에 없는 재고라 단가를 모릅니다 — '청구액 직접 적기'로 금액을 적으세요.")
            import settle_core as _sc0
            lid = conn.execute(
                "INSERT INTO inventory_lots (deal_id, product_no, product_name, owner, unit_cost, split_qty, "
                "qty_in, qty_left, received_at, status, memo, created_at, list_price, paid) "
                "VALUES (0,?,?,?,?,1,?,?,?,'ACTIVE',?,?,?,1)",
                (pno, str(it['product_name'] or ''), ow, per, left, left, d,
                 f"{_sc0.BORROW_LOT_MEMO} · 정산수정 · 판매자 {u} · 주문 {o}", _inv._now(), per)).lastrowid
            takes.append((int(lid), left, per, 0))
            new_lots.add(int(lid))
            eff.append(('stock', ow, left))
            basis += per * left
            warn.append(f"장부에 없는 {left}개를 이 보유자 재고로 등록하고 바로 출고합니다(개당 {per:,}원)")
            left = 0
        if left > 0:
            raise EditError(f"보유자 재고가 모자랍니다 — 상품번호 {pno} {need}개 필요, {need - left}개 남음. '수동'을 켜면 모자란 수량을 등록하고 출고합니다.")
        auto = basis + sum(t[3] for t in takes) if cross else unpaid
        ramt, rq = 0, 0
        if split:
            cno, up = str(spec.get('costco_no') or '').strip(), _i(spec.get('unit_price'))
            if not cno or up <= 0:
                raise EditError("나머지 수량을 붙일 영수증 품목을 고르세요.")
            import receipt_settle as _rs
            sp, pk = _rs._split_pack(_product_of(it))
            sp, pk = max(1, _i(sp)), max(1, _i(pk))
            rq = qty - k
            ramt = (up // sp) * rq * pk
            have = _i(spec.get('receipt_qty')) * sp
            used = sum(max(1, _i(r['qty'])) * max(1, _i(r['pack'])) for r in conn.execute(
                "SELECT qty, pack FROM settle_item WHERE settle_date=? AND product_no=? AND source='receipt' "
                "AND id<>?", (d, cno, it['id'])))
            if have and used + rq * pk > have:
                warn.append(f"그날 영수증 수량 {have}개보다 많이 붙습니다(붙은 것 {used} + 이번 {rq * pk})")
            # 재고 몫 = 자동값, 청구액을 적었으면 영수증 몫을 뺀 나머지
            amt = auto if want_amt is None else max(0, _i(want_amt) - ramt)
            auto += ramt
        else:
            amt = auto if want_amt is None else _i(want_amt)
        if cross and amt <= 0:
            raise EditError("남의 재고인데 청구액이 0원입니다 — 금액을 직접 적으세요.")
        now = _inv._now()
        for lid, t, c, sur in takes:
            conn.execute(
                """INSERT INTO inventory_moves (lot_id, product_no, owner, seller, qty, unit_cost, is_cross,
                   surcharge, order_no, dispatched_at, platform, settle_status, settled_at, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,'settle',?,?,?)""",
                (lid, pno, ow, u, t, c, 1 if cross else 0, sur, o, d,
                 'SETTLED' if cross else 'NA', now if cross else '', now))
            conn.execute("UPDATE inventory_lots SET qty_left=qty_left-? WHERE id=?", (t, lid))
        eff.append(('stock', ow, -need))
        if cross:
            _dep._insert(conn, ow, _dep._today(), 'stock_credit', amt, settle_date=d, by=by,
                         memo=f"재고 판매 적립 · {str(it['product_name'] or '')[:30]} {qty}개 · 판매자 {u} · "
                              f"{d} 정산(수정) [주문 {o}]")
            eff.append(('dep', ow, amt))
        what = f"{ow} 재고" if cross else '본인 재고'
        if split:
            # 한 줄로 남긴다(같은 주문·같은 번호 두 줄은 원장 UNIQUE에 걸린다).
            #   영수증 소비는 rq개만 세도록 qty=rq, 재고는 위에서 k개를 뺐다.
            #   stock_owner가 있어 재고 자동정리가 '구입 후 발송'으로 보고 되돌리지 않는다.
            what = f"영수증 {cno} {rq}개 + {what} {k}개"
            amt += ramt
            new.update(source='receipt', stock_owner=ow, product_no=cno, qty=rq, unit_price=up,
                       amount=amt, split_qty=sp, pack=pk, receipt_date=d)
        else:
            new.update(source='stock', stock_owner=ow, product_no=pno, amount=amt,
                       unit_price=(amt if amt else basis) // qty)
        if want_amt is not None and amt != auto:
            warn.append(f"자동 계산 {auto:,}원과 다른 금액입니다")
    elif mode == MODE_RECEIPT:
        cno, up = str(spec.get('costco_no') or '').strip(), _i(spec.get('unit_price'))
        if not cno or up <= 0:
            raise EditError("단가가 있는 영수증 품목을 고르세요.")
        import receipt_settle as _rs
        sp, pk = _rs._split_pack(_product_of(it))
        sp, pk = max(1, _i(sp)), max(1, _i(pk))
        amt = (up // sp) * qty * pk if want_amt is None else _i(want_amt)
        if amt <= 0:
            raise EditError("청구액이 0원입니다.")
        what = f"영수증 {cno}"
        new.update(source='receipt', product_no=cno, unit_price=up, amount=amt,
                   split_qty=sp, pack=pk, receipt_date=d)
        # 산 것보다 많이 붙는지
        have = _i(spec.get('receipt_qty')) * sp
        used = sum(max(1, _i(r['qty'])) * max(1, _i(r['pack'])) for r in conn.execute(
            "SELECT qty, pack FROM settle_item WHERE settle_date=? AND product_no=? AND source='receipt' "
            "AND id<>?", (d, cno, it['id'])))
        if have and used + qty * pk > have:
            warn.append(f"그날 영수증 수량 {have}개보다 많이 붙습니다(붙은 것 {used} + 이번 {qty * pk})")
    elif mode == MODE_MANUAL:
        amt = _i(want_amt)
        if amt <= 0:
            raise EditError("청구할 금액을 적으세요.")
        what = '금액 지정'
        new.update(source='manual', amount=amt, unit_price=amt // qty, split_qty=1, pack=1)
        if moves:
            warn.append('빠졌던 재고는 되돌아갑니다 — 재고에서 나간 물건이면 재고 보유자 변경을 쓰세요')
    else:
        raise EditError("알 수 없는 처리입니다.")

    # 빌릴 때 그 자리에서 등록한 재고 — 다시 안 쓰였으면 지운다(없는 물건이 재고로 남지 않게)
    import settle_core as _sc
    # 일부만 쓰였으면(2개로 등록했는데 1개는 영수증 구입) 남은 수량만큼 등록 수량을 줄인다 —
    #   1회용 재고라 남은 몫은 실제로 없는 물건이다
    for l in conn.execute("SELECT id, owner, qty_left FROM inventory_lots WHERE memo LIKE ? AND qty_left>0 "
                          "AND qty_left<qty_in AND status='ACTIVE'",
                          (f"{_sc.BORROW_LOT_MEMO}%주문 {o}",)).fetchall():
        conn.execute("UPDATE inventory_lots SET qty_in=qty_in-qty_left, qty_left=0 WHERE id=?", (l['id'],))
        eff.append(('stock', str(l['owner']), -_i(l['qty_left'])))
    for l in conn.execute("SELECT id, owner, qty_in FROM inventory_lots WHERE memo LIKE ? AND qty_left=qty_in "
                          "AND id NOT IN (SELECT lot_id FROM inventory_moves)",
                          (f"{_sc.BORROW_LOT_MEMO}%주문 {o}",)).fetchall():
        conn.execute("DELETE FROM inventory_lots WHERE id=?", (l['id'],))
        eff.append(('stock', str(l['owner']), -_i(l['qty_in'])))

    old = (str(it['source']), str(it['stock_owner'] or ''), str(it['product_no'] or ''), _i(it['amount']),
           max(1, _i(it['qty'])))
    if old == (new['source'], new['stock_owner'], new['product_no'], new['amount'], new['qty']) and \
            {(m['lot_id'], _i(m['qty'])) for m in moves} == {(t[0], t[1]) for t in takes}:
        raise EditError("바뀌는 것이 없습니다.")
    note = str(spec.get('memo') or '').strip()
    memo = f"{PIN} {what}" + (f" · {note}" if note else '') + (f" ({by})" if by else '')
    proxy = 1 if _is_self(u) else _i(it.get('proxy'))
    conn.execute(
        "UPDATE settle_item SET source=?, stock_owner=?, product_no=?, qty=?, unit_price=?, amount=?, split_qty=?, "
        "pack=?, receipt_date=?, memo=?, proxy=?, created_by=? WHERE id=?",
        (new['source'], new['stock_owner'], new['product_no'], new['qty'], new['unit_price'], new['amount'],
         new['split_qty'], new['pack'], new['receipt_date'], memo, proxy,
         str(by or it['created_by'] or ''), it['id']))
    # 같은 사람에게 되돌렸다 다시 뺀 것은 합쳐서 순변화만 보여 준다
    net = {}
    for k, who, v in eff:
        net[(k, who)] = net.get((k, who), 0) + v
    net = {k: v for k, v in net.items() if v}
    return {'id': it['id'], 'username': u, 'order_no': o, 'settle_date': d,
            'name': str(it['product_name'] or ''), 'qty': qty, 'before': _i(it['amount']),
            'after': new['amount'], 'what': what, 'owner': new['stock_owner'], 'net': net, 'warn': warn,
            'cost': new['amount'] or basis,
            'sig': (old, tuple(sorted(new.items())),
                    tuple((('new',) + t[1:]) if t[0] in new_lots else t for t in takes),
                    tuple(sorted((m['lot_id'], _i(m['qty'])) for m in moves)), tuple(sorted(credit.items())))}


def _run(specs, by, commit, expect=None):
    _prepare()
    conn = _ds._conn()
    conn.isolation_level = None          # BEGIN/COMMIT을 직접 한다
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            out = []
            for s in specs:
                try:
                    out.append(_step(conn, s, by))
                except EditError as e:
                    if commit:
                        raise
                    out.append({'id': s['id'], 'err': str(e)})
            if commit and expect is not None and [r['sig'] for r in out] != expect:
                raise EditError("미리보기 뒤에 재고나 정산이 바뀌었습니다 — 다시 확인하고 저장하세요.")
            conn.execute("COMMIT" if commit else "ROLLBACK")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()
    return out


def preview(specs, by=''):
    """실제로 해 보고 되돌린다 — 여러 품목이 같은 재고를 나눠 쓰는 것까지 그대로 나온다.
    품목마다 결과 또는 {'id','err'}."""
    return _run(specs, by, commit=False)


def apply(specs, by='', expect=None):
    """저장. expect = preview가 돌려준 sig 목록 — 다르면 아무것도 바꾸지 않는다.
    실패하면 EditError(전부 취소됨)."""
    out = _run(specs, by, commit=True, expect=expect)
    for d, u in {(r['settle_date'], r['username']) for r in out}:
        _ds.recompute_invoice(d, u, created_by=by)
        # 예전에 저장해 둔 매칭 초안이 고친 값을 덮지 않게 뺀다(이제 pinned_rows가 대신한다)
        _ds.delete_draft_rows(d, [(r['username'], r['order_no']) for r in out
                                  if (r['settle_date'], r['username']) == (d, u)])
    try:
        import receipt_settle as _rs
        _rs.apply_receipt_settlement([{'username': r['username'], 'order_no': r['order_no'],
                                       'amount': r['cost']} for r in out if r['cost'] > 0])
    except Exception:
        pass
    try:
        from run_memo import clear as _c
        _c()
    except Exception:
        pass
    return out


def pinned_rows(settle_date):
    """그날 여기서 고친 품목을 매칭 행 모양으로 — 영수증 정산 미리보기가 다시 얹는다."""
    via = {'stock': 'stock', 'receipt': 'number', 'manual': 'manual'}
    try:
        conn = _ds._conn()
        try:
            its = [dict(r) for r in conn.execute(
                "SELECT * FROM settle_item WHERE settle_date=? AND memo LIKE ?",
                (str(settle_date), PIN + '%'))]
        finally:
            conn.close()
    except sqlite3.Error:
        return []
    out = []
    for r in its:
        amt, qty, ow = _i(r['amount']), max(1, _i(r['qty'])), str(r['stock_owner'] or '')
        out.append({
            'username': r['username'], 'order_no': r['order_no'], 'order_date': str(settle_date),
            'costco_no': r['product_no'], 'naver_no': r['naver_no'], 'product_name': r['product_name'],
            'recipient': r['recipient'], 'qty': qty, 'unit_price': _i(r['unit_price']), 'amount': amt,
            'prev_cost': _i(r['prev_cost']), 'via': via.get(str(r['source']), 'manual'),
            'split_qty': _i(r['split_qty']) or 1, 'pack': _i(r['pack']) or 1, 'memo': r['memo'],
            'receipt_date': r['receipt_date'], 'stock_owner': ow, 'loan_owner': '',
            'cost_basis': _i(r['unit_price']) * qty if (ow and ow == r['username'] and not amt) else 0,
            # 남의 재고는 이미 차감·청구·적립까지 끝났다 — 매칭을 끊으면 셋 다 되돌린다
            'borrow_done': bool(ow and ow != r['username']),
            'borrow_registered': bool(ow and ow != r['username']), '_edited': True})
    return out
