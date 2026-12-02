"""발송 건이 **어느 물건에서 나갔나** — 당일 영수증 / 본인 재고 / 타 사용자 재고 (읽기 전용).

상품별 발송조회(/m/dispatch-search)가 쓴다. 새로 매칭하지 않는다 — 이미 남은 기록만 읽는다.
  정산 원장 settle_item  : 무엇으로 청구했나(source·receipt_date·stock_owner)
  재고 출고 inventory_moves : 누구 재고에서 빠졌나(owner·is_cross)
  영수증 receipt_items   : 그날 그 상품을 몇 개 얼마에 샀나
"""
KINDS = [
    ('receipt', '당일 영수증'),
    ('receipt_other', '다른 날 영수증'),
    ('cross', '타 사용자 재고'),
    ('own', '본인 재고'),
    ('stock', '재고(보유자 기록 없음)'),
    ('online', '온라인몰'),
    ('self', '본인 영수증(직접구매)'),
    ('manual', '금액 지정·직접'),
    ('none', '정산 기록 없음'),
]


def _chunks(ids, n=900):
    ids = list(ids)
    for i in range(0, len(ids), n):
        yield ids[i:i + n]


def _by_order(conn, table, user_col, order_nos):
    """{(사용자, 주문번호): [행]} — 컬럼이 덜 붙은 옛 DB도 있어 SELECT *로 읽는다."""
    out = {}
    for part in _chunks(order_nos):
        ph = ','.join('?' * len(part))
        for r in conn.execute(f"SELECT * FROM {table} WHERE order_no IN ({ph})", part):
            out.setdefault((str(r[user_col]), str(r['order_no'])), []).append(dict(r))
    return out


def _kind(item, username, day):
    src = str(item.get('source') or 'receipt')
    owner = str(item.get('stock_owner') or '')
    if src == 'online':
        return 'online'
    if src == 'self':
        return 'self'
    if owner:
        return 'own' if owner == username else 'cross'
    if src == 'receipt':
        return 'receipt' if str(item.get('receipt_date') or item.get('settle_date') or '')[:10] == day \
            else 'receipt_other'
    return 'stock' if src == 'stock' else 'manual'


def annotate(hits, names, conn):
    """발송 행마다 kinds(구분 목록)·detail(설명 목록)·warn(확인할 것)을 붙인다.

    한 주문을 나눠 보내면 정산도 날짜마다 따로 남는다. 그 발송일의 정산을 먼저 쓰고,
    없으면 다른 발송일의 몫이 아닌 정산(늦게 정산한 것)을 쓴다.
    """
    onos = sorted({str(h['order_no']) for h in hits})
    items = _by_order(conn, 'settle_item', 'username', onos)
    moves = _by_order(conn, 'inventory_moves', 'seller', onos)
    days = {}
    for h in hits:
        days.setdefault((h['username'], str(h['order_no'])), set()).add(
            str(h.get('dispatched_at') or '')[:10])
    for h in hits:
        u, day = h['username'], str(h.get('dispatched_at') or '')[:10]
        key = (u, str(h['order_no']))
        alls = items.get(key, [])
        its = [i for i in alls if str(i['settle_date'])[:10] == day] or \
              [i for i in alls if str(i['settle_date'])[:10] not in days[key]]
        mv = moves.get(key, [])
        kinds, detail, warn, buys = [], [], [], []

        def add(k):
            if k not in kinds:
                kinds.append(k)

        for i in its:
            k = _kind(i, u, day)
            o = str(i.get('stock_owner') or '')
            # 원장에 보유자가 안 적힌 재고 출고 — 재고 차감 기록에서 보유자를 찾는다
            if k in ('stock', 'manual') and mv:
                o = next((str(m['owner']) for m in mv if str(m['owner']) != u), str(mv[0]['owner']))
                k = 'own' if o == u else 'cross'
            add(k)
            amt = int(i.get('amount') or 0)
            txt = {'cross': f"{names.get(o, o)} 재고", 'own': '본인 재고'}.get(k, dict(KINDS)[k])
            detail.append(f"{txt} · {int(i.get('qty') or 1)}개 {amt:,}원 · 정산 {str(i['settle_date'])[5:10]}")
            if k in ('receipt', 'receipt_other'):
                buys.append((str(i.get('receipt_date') or i['settle_date'])[:10],
                             str(i.get('product_no') or '').strip()))
                if mv:
                    warn.append('영수증으로 정산됐는데 재고에서도 빠짐')
            if k == 'cross' and not mv:
                warn.append('타 사용자 재고로 정산됐는데 재고 차감 기록 없음')
        if not its:
            for m in mv:
                add('own' if str(m['owner']) == u else 'cross')
            if not mv:
                add('none')
        for m in mv:
            o = str(m['owner'])
            pl = int(m.get('surcharge') or 0)
            detail.append(f"재고 차감: {names.get(o, o)}{' (본인)' if o == u else ''} {int(m.get('qty') or 0)}개"
                          f" · 단가 {int(m.get('unit_cost') or 0):,}원" + (f" · 웃돈 {pl:,}원" if pl else ''))
        h['kinds'], h['detail'], h['warn'] = kinds, detail, sorted(set(warn))
        h['_buys'] = buys
    return hits


def add_receipt_lines(rows, conn):
    """화면에 나갈 행에만 — 그 영수증에서 그 상품을 몇 개 얼마에 샀는지 붙인다."""
    want = {b for r in rows for b in r.get('_buys') or [] if b[1]}
    got, has = {}, set()
    for part in _chunks(sorted({d for d, _ in want})):
        ph = ','.join('?' * len(part))
        for r in conn.execute("SELECT receipt_date, product_no, qty, unit_price FROM receipt_items "
                              f"WHERE receipt_date IN ({ph})", part):
            d, p = str(r['receipt_date'])[:10], str(r['product_no'] or '').strip()
            has.add(d)
            g = got.setdefault((d, p), {'qty': 0, 'price': 0})
            g['qty'] += int(r['qty'] or 0)
            g['price'] = int(r['unit_price'] or 0)
    for r in rows:
        out = []
        for d, p in dict.fromkeys(r.pop('_buys', None) or []):
            g = got.get((d, p))
            if g:
                out.append(f"{d[5:]} 영수증에서 총 {g['qty']}개 구매 · 단가 {g['price']:,}원")
            elif d in has and p:
                out.append(f"{d[5:]} 영수증에 이 상품번호({p}) 없음")
            else:
                out.append(f"{d[5:]} 저장된 영수증에서 확인 안 됨")
        r['receipt'] = out
    return rows
