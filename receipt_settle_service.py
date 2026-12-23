# -*- coding: utf-8 -*-
"""영수증 정산 — 화면과 떨어진 처리 함수 (Next.js 새 화면 /m/receipt-settle 이 쓴다).

Streamlit 화면은 매칭 결과(배치)와 사람이 고른 처리를 세션 메모리에 둬서, 서버가
다시 시작되거나 창을 닫으면 사라졌다. 여기서는 날짜별 **작업본**을 auth.db의
settle_work 표에 저장한다 — 다른 PC에서 열어도, 재시작해도 그대로 이어진다.

계산은 새로 만들지 않는다. Streamlit '🔎 당일 자동배치 미리보기'·배치 상세·정산 요청이
부르던 함수(receipt_settle·settle_core·db_settle·db_online_purchase)를 같은 순서로 부른다.
"""
import json
from datetime import datetime

import receipt_settle as _rs
import settle_core as _sc
import db_settle as _ds
import db_online_purchase as _op
from db_core import get_auth_db


# ── 작업본 저장 ────────────────────────────────────────────────
def _ensure(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS settle_work (
        settle_date TEXT PRIMARY KEY,
        data_json   TEXT NOT NULL,
        updated_by  TEXT DEFAULT '',
        updated_at  TEXT DEFAULT ''
    )""")


def load_work(d):
    conn = get_auth_db()
    try:
        _ensure(conn)
        r = conn.execute("SELECT data_json, updated_by, updated_at FROM settle_work WHERE settle_date=?",
                         (str(d),)).fetchone()
        if not r:
            return None
        w = json.loads(r[0])
        w['_updated_by'], w['_updated_at'] = r[1], r[2]
        return w
    finally:
        conn.close()


def save_work(d, alloc, by=''):
    data = {k: v for k, v in (alloc or {}).items() if not str(k).startswith('_updated')}
    conn = get_auth_db()
    try:
        _ensure(conn)
        conn.execute("INSERT OR REPLACE INTO settle_work (settle_date, data_json, updated_by, updated_at) "
                     "VALUES (?,?,?,?)",
                     (str(d), json.dumps(data, ensure_ascii=False, default=str), str(by or ''),
                      datetime.now().strftime('%Y-%m-%d %H:%M:%S')))
        conn.commit()
    finally:
        conn.close()


def clear_work(d):
    conn = get_auth_db()
    try:
        _ensure(conn)
        conn.execute("DELETE FROM settle_work WHERE settle_date=?", (str(d),))
        conn.commit()
    finally:
        conn.close()


def receipt_items(d):
    from db import get_receipt_items_by_date
    return get_receipt_items_by_date('', str(d)) or []


def _add_receipt_line(d, pno, name, qty, unit, by):
    """그날 영수증에 한 줄 더한다(판독 누락 직접 입력). 같은 번호가 이미 있으면 수량만 늘린다.

    표시용 이름에 [판독누락 추가]를 붙여 영수증 표에서 사람이 넣은 줄인 걸 알 수 있게 한다.
    ⚠️ 그날 영수증을 다시 올려 저장하면(날짜 통째 교체) 이 줄도 지워진다 — 다시 읽은
       영수증에 그 줄이 있으면 그게 맞는 것이고, 없으면 다시 매칭 때 예외로 돌아온다.
    """
    from db_stats import _receipt_conn
    d, pno, by = str(d)[:10], str(pno), str(by or '')
    conn = _receipt_conn()
    try:
        r = conn.execute("SELECT id FROM receipt_items WHERE receipt_date=? AND product_no=? "
                         "AND COALESCE(uploaded_by,'')=? AND unit_price=?",
                         (d, pno, by, int(unit))).fetchone()
        if r:
            conn.execute("UPDATE receipt_items SET qty=qty+? WHERE id=?", (int(qty), r[0]))
        else:
            conn.execute(
                "INSERT INTO receipt_items (receipt_date, product_no, product_name, qty, unit_price, "
                "discount, list_price, uploaded_by, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (d, pno, (str(name or '')[:60] + ' [판독누락 추가]').strip(), int(qty), int(unit),
                 0, int(unit), by, datetime.now().strftime('%Y-%m-%d %H:%M:%S')))
        conn.commit()
    finally:
        conn.close()


def _key(r):
    return (str(r.get('username') or ''), str(r.get('order_no') or ''))


def dispatched_keys(d):
    """그날 발송된 (사용자, 주문번호) — 매칭 뒤 새로 발송된 건을 찾는다."""
    from db_core import get_user_db
    out = set()
    for u in _rs.settle_users(str(d)):
        try:
            c = get_user_db(u)
            for (o,) in c.execute("SELECT order_no FROM dispatch_log WHERE dispatched_at LIKE ?",
                                  (str(d)[:10] + '%',)):
                out.add((u, str(o)))
            c.close()
        except Exception:
            continue
    return out


# ── 매칭 실행 (Streamlit '🔎 당일 자동배치 미리보기'와 같은 순서) ──────
def run_match(d, by='', carry_days=0):
    d = str(d)
    items = receipt_items(d)
    prev = load_work(d) or {}
    try:
        import dispatch_upload as _du
        for u in _rs.settle_users(d):
            _du.relink_no_orders(u, d)
    except Exception:
        pass
    pool = _rs.build_stock_pool(d, exclude_dates=[d])
    settled = _ds.settled_order_keys(exclude_date=d)
    try:
        settled = settled | (_op.keys_all() or set())
    except Exception:
        pass
    try:
        sqmap = _ds.settled_qty_map(exclude_date=d)
    except Exception:
        sqmap = None
    alloc = _rs.allocate_dispatched_to_receipt(items, d, stock_pool=pool, exclude_orders=settled,
                                               defer_stock=True, settled_qty=sqmap)
    # 사람이 정해 둔 처리(초안)를 다시 얹는다 — 고친 행은 자동매칭을 덮어쓴다
    sticky = []
    try:
        sticky = list(_ds.get_draft(d) or [])
    except Exception:
        pass
    # 정산·청구에서 품목을 고친 건 — 자동매칭이 되돌리지 않게 다시 얹는다
    import settle_edit as _se
    _seen = {_key(r) for r in sticky}
    sticky += [r for r in _se.pinned_rows(d) if _key(r) not in _seen]
    if sticky:
        edited = {_key(r): r for r in sticky if r.get('_edited')}
        for ar in alloc['rows']:
            if _key(ar) in edited:
                ar.update(edited[_key(ar)])
        have = {_key(r) for r in alloc['rows']}
        re_ = [r for r in sticky if _key(r) not in have]
        if re_:
            _rs.merge_matches(alloc, re_, [])
            alloc['_restored'] = len(re_)
    # 그날 표시해 둔 온라인몰 직배송 건
    try:
        onl = _op.get_by_date(d) or []
    except Exception:
        onl = []
    if onl:
        have2 = {_key(r) for r in alloc['rows']}
        orows = _rs.build_online_rows([o for o in onl if _key(o) not in have2], d)
        if orows:
            _rs.merge_matches(alloc, orows, [])
            alloc['_online_restored'] = len(orows)
    # 영수증보다 많이 붙은 자동 매칭 줄은 사람에게 묻지 않고 '영수증에 없는 발송건'으로 보낸다 —
    #   그날 산 수량을 넘은 몫은 그날 영수증으로 산 물건이 아니다. 아래 재고 이월이 먼저
    #   과거 구매분으로 메꿔 보고, 그래도 남으면 예외 목록에서 재고·금액을 정한다.
    try:
        n_cut = _auto_cut_overflow(alloc, items, d, {_key(r) for r in sticky})
        if n_cut:
            alloc['_auto_cut'] = n_cut
    except Exception:
        pass
    # 이미 정산한 날짜에 늦게 들어온 발송건 — 그 날짜를 다시 열지 않고 오늘 정산에 붙인다
    if carry_days:
        try:
            have = {_key(r) for r in alloc.get('rows') or []} | \
                   {_key(o) for o in alloc.get('unmatched_orders') or []}
            carry = _rs.carryover_unsettled(d, days=int(carry_days), exclude=have)
            if carry:
                alloc['unmatched_orders'] = list(alloc.get('unmatched_orders') or []) + carry
                alloc['_carried'] = len(carry)
        except Exception:
            pass
    # 🔁 추가 배송 — 이미 정산된 주문번호로 오늘 또 나간 상자(합배송 나중 상품 등)
    try:
        have = {_key(r) for r in alloc.get('rows') or []} | \
               {_key(o) for o in alloc.get('unmatched_orders') or []}
        ext = _rs.extra_shipments(d, exclude=have)
        if ext:
            alloc['unmatched_orders'] = list(alloc.get('unmatched_orders') or []) + ext
            alloc['_extra'] = len(ext)
    except Exception:
        pass
    # 남은 발송건(넘친 것·늦게 온 것 포함)을 과거 영수증의 미발송 구매분으로 메꾼다
    if pool:
        try:
            n = _rs.apply_stock_carry(alloc, pool)
            if n:
                alloc['_stock_carry'] = n
        except Exception:
            pass
    # 전에 사람이 정한 것 — 끊은 줄(재고에서 나감·끊기)과 '영수증가로 청구' 확인 — 은
    #   다시 매칭해도 그대로 둔다. 안 그러면 매칭을 다시 누를 때마다 처음으로 돌아갔다.
    _cut = {tuple(k.split('	', 1)): v for k, v in (prev.get('_cut') or {}).items()}
    if _cut:
        _unmatch(alloc, d, set(_cut), items, keep_draft=True)
        for o in alloc.get('unmatched_orders') or []:
            if _key(o) in _cut:
                o['_pre'] = _cut[_key(o)]
    alloc['_cut'] = prev.get('_cut') or {}
    alloc['_disp_keys'] = sorted(dispatched_keys(d))
    alloc['_ov_ok'] = prev.get('_ov_ok') or []
    alloc['_matched_at'] = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    alloc['user_summary'] = _rs._summarize(alloc['rows'])
    save_work(d, alloc, by)
    return alloc


# ── 배치 줄 처리 ───────────────────────────────────────────────
def _auto_cut_overflow(alloc, items, d, keep):
    """영수증 수량을 넘겨 붙은 자동 매칭 줄을 떼어 '영수증에 없는 발송건'으로 보낸다.

    receipt_overflow가 나중에 붙은 줄부터 초과분만큼 짚어 준다. 그중 **줄 전체가 초과분
    안에 드는 것**만 뗀다 — 일부만 넘는 줄은 떼면 영수증이 남아 버리므로 그대로 두고
    '확인 필요'로 남긴다. 사람이 정한 줄(keep: 초안)은 건드리지 않는다.
    반환: 뗀 줄 수
    """
    cut = set()
    for o in _rs.receipt_overflow(items, alloc.get('rows') or [], day=d):
        left = int(o.get('units_over') or 0)
        sq = max(1, int(o.get('split_qty') or 1))
        for r in o.get('orders') or []:
            if left <= 0:
                break
            u = int(round(int(r.get('qty') or 0) * int(r.get('pack') or 1) * sq
                          / max(1, int(r.get('split_qty') or 1))))
            if u <= left and _key(r) not in keep and not r.get('_edited'):
                cut.add(_key(r))
                left -= u
    if not cut:
        return 0
    _unmatch(alloc, d, cut, items, keep_draft=True)
    for o in alloc.get('unmatched_orders') or []:
        if _key(o) in cut:
            o['_pre'] = 'over'
    return len(cut)


def _unmatch(alloc, d, keys, items, keep_draft=False):
    """배치에서 떼어 '영수증에 없는 발송건'으로 되돌린다(Streamlit _unmatch_rows와 같은 일)."""
    drop = [r for r in alloc.get('rows', []) if _key(r) in keys]
    alloc['rows'] = [r for r in alloc.get('rows', []) if _key(r) not in keys]
    # 지정 즉시 처리한 빌려 출고 — 청구·재고 차감·적립을 함께 되돌린다
    _sc.uncommit_borrow(drop)
    if not keep_draft:
        try:
            _ds.delete_draft_rows(d, list(keys))
        except Exception:
            pass
    by_u = {}
    for r in drop:
        if str(r.get('via') or '') == 'online':
            by_u.setdefault(str(r.get('username') or ''), []).append(str(r.get('order_no') or ''))
    for u, nos in by_u.items():
        try:
            _op.unmark(u, nos)
        except Exception:
            pass
    have = {_key(o) for o in alloc.get('unmatched_orders', [])}
    for r in drop:
        if str(r.get('via') or '') == 'memo' or _key(r) in have:
            continue
        alloc.setdefault('unmatched_orders', []).append({
            'username': r.get('username', ''), 'order_no': r.get('order_no', ''),
            'order_date': r.get('order_date', ''), 'recipient': r.get('recipient', ''),
            'product_name': r.get('product_name', ''), 'naver_no': r.get('naver_no', ''),
            'qty': int(r.get('qty') or 1), 'prev_cost': int(r.get('prev_cost') or 0),
            'split_qty': max(1, int(r.get('split_qty') or 1)),
            'costco_no': str(r.get('costco_no') or ''),
        })
        have.add(_key(r))
    used = {str(r.get('costco_no') or '') for r in alloc['rows']}
    cur = {str(u['상품번호']) for u in alloc.get('unmatched_receipt', [])}
    for it in (items or []):
        c = _rs._norm(it.get('상품번호'))
        if not c or c in used or c in cur:
            continue
        alloc.setdefault('unmatched_receipt', []).append({
            '상품번호': c, '상품명': _rs._norm(it.get('상품명')),
            '단가': int(it.get('단가') or 0), '영수증수량': int(it.get('수량') or 1)})
        cur.add(c)
    alloc['user_summary'] = _rs._summarize(alloc['rows'])
    return len(drop)


def _receipt_opts(items, rows=None):
    """그날 영수증 품목(번호별 한 줄) — 매칭 수정·수동 매칭·관리자 추가가 고르는 목록.
    used = 그 번호에 이미 붙은 주문 수(온라인몰 제외) — 영수증 수량보다 많이 붙이는지 보게 한다."""
    used = {}
    for r in rows or []:
        c = _rs._norm(r.get('costco_no'))
        if c and str(r.get('via') or '') != 'online':
            used[c] = used.get(c, 0) + 1
    out, seen = [], set()
    for it in items or []:
        c = _rs._norm(it.get('상품번호'))
        if not c or c in seen:
            continue
        seen.add(c)
        out.append({'costco_no': c, 'name': _rs._norm(it.get('상품명')),
                    'price': int(float(it.get('단가') or 0)), 'qty': int(it.get('수량') or 1),
                    'used': used.get(c, 0)})
    return out


def _fix_row(d, r, a, items, by=''):
    """✏️ 매칭 수정(Streamlit _render_unmatch_panel과 같은 규칙) — 수량·묶음·코스트코번호·실단가·청구액.

    번호만 바꾸면 그 영수증 품목 실단가를 쓴다. 청구액을 따로 주지 않으면
    (실단가 ÷ 소분) × 수량 × 묶음으로 다시 계산한다. 번호는 그날 영수증 품목 중에서만
    (아니면 영수증 남은 수량 대조가 깨진다) — 지금 붙은 번호는 그대로 둘 수 있다.
    save_pack이면 그 사용자 상품DB 묶음 배수에 저장해 다음 주문부터 자동 적용.

    to_receipt: 재고 출고(via=stock·빌려 출고)로 붙은 줄을 **그날 영수증으로 산 것**으로 바꾼다.
      실제 재고가 없는데 '본인 재고'로 잡혀 영수증 품목이 배정 대기에 남던 것(12/22 김재호 MERCI).
      번호는 그날 영수증 품목이어야 하고, 보유자·빌려 출고 처리를 지운 뒤 영수증 실단가로 다시 계산한다.
      ⚠️ 발송 때 이미 차감된 재고 기록(inventory_moves)은 되돌리지 않는다 — 결과의 _stock_moved로 알린다.
    """
    opts = {o['costco_no']: o for o in _receipt_opts(items)}
    to_rcpt = bool(a.get('to_receipt'))
    if to_rcpt:
        if str(r.get('via') or '') not in ('stock',):
            raise ValueError('재고 출고로 붙은 줄만 영수증으로 바꿀 수 있습니다.')
        c0 = _rs._norm(a.get('costco_no')) if a.get('costco_no') is not None else str(r.get('costco_no') or '')
        if c0 not in opts:
            raise ValueError(f"그날 영수증에 {c0 or '(번호 없음)'} 품목이 없습니다 — 코스트코번호를 영수증 품목으로 고르세요.")
        if r.get('borrow_done'):
            _sc.uncommit_borrow([r])
        r.update({'via': 'receipt-fix', 'stock_owner': '', 'loan_owner': '', 'borrow_done': False, 'cost_basis': ''})
        if a.get('unit_price') is None:
            a = dict(a, unit_price=opts[c0]['price'])
        a = dict(a, costco_no=c0)
    old_c = str(r.get('costco_no') or '')
    old_u = int(r.get('unit_price') or 0)
    old_q, old_pk = int(r.get('qty') or 1), max(1, int(r.get('pack') or 1))
    q = max(1, int(a['qty'])) if a.get('qty') is not None else old_q
    pk = max(1, min(50, int(a['pack']))) if a.get('pack') is not None else old_pk
    c = _rs._norm(a.get('costco_no')) if a.get('costco_no') is not None else old_c
    if c and c != old_c and c not in opts:
        raise ValueError(f"그날 영수증에 없는 상품번호입니다: {c}")
    u = max(0, int(a['unit_price'])) if a.get('unit_price') is not None else old_u
    if c != old_c and u == old_u and c in opts:
        u = opts[c]['price']
    split = max(1, int(r.get('split_qty') or 1))
    changed = (q, pk, c, u) != (old_q, old_pk, old_c, old_u) or to_rcpt
    if a.get('amount') is not None:
        amt = max(0, int(a['amount']))
    elif changed:
        amt = (u // split) * q * pk
    else:
        amt = int(r.get('amount') or 0)
    r.update({'qty': q, 'pack': pk, 'costco_no': c, 'unit_price': u, 'amount': amt, '_edited': True,
              'memo': str(r.get('memo') or '') or '관리자 수정'})
    if c and c != old_c and opts.get(c, {}).get('name'):
        r['memo'] = f"관리자 수정 → {opts[c]['name'][:20]}"
    if pk != old_pk:
        r['memo'] = f"묶음 {pk}팩/주문 (관리자 수정)"
    if to_rcpt:
        r['memo'] = '재고 출고 → 그날 영수증으로 (관리자)'
    if a.get('memo') is not None:
        r['memo'] = str(a['memo'])
    if a.get('save_pack'):
        try:
            from db import set_pack_multiplier
            un = str(r.get('username') or '')
            pm = _rs._naver_to_product_map(un)
            prod = pm.get(_rs._norm(r.get('naver_no'))) or pm.get(_rs._norm(c))
            if prod and prod.get('id'):
                set_pack_multiplier(un, prod['id'], pk)
                r['_pack_saved'] = True
        except Exception:
            pass
    # 이미 처리한 빌려 출고 — 바뀐 수량·금액으로 다시 처리(청구·차감·적립)
    if r.get('borrow_done') and not to_rcpt:
        _sc.uncommit_borrow([r])
        _sc.commit_borrow(d, [r], by=by)


def _add_rows(d, alloc, new_rows, by):
    """새 배치행을 작업본에 얹고 초안에도 남긴다(다시 매칭해도 유지). 끊어 둔 표시는 지운다."""
    _rs.merge_matches(alloc, new_rows, [])
    try:
        _ds.upsert_draft_rows(d, new_rows, created_by=by)
    except Exception:
        pass
    cm = dict(alloc.get('_cut') or {})
    for r in new_rows:
        cm.pop('\t'.join(_key(r)), None)
    alloc['_cut'] = cm
    alloc['user_summary'] = _rs._summarize(alloc['rows'])
    save_work(d, alloc, by)


def manual_match(d, picks, by=''):
    """🔗 수동 매칭 — 영수증에 없는 발송건에 그날 영수증 품목을 골라 잇는다(그 실단가로).

    picks: [{username, order_no, costco_no, qty?, amount?}] — amount를 안 주면
    (실단가 ÷ 소분) × 수량 × 묶음(그 사용자 상품DB 기준).
    """
    d = str(d)
    alloc = load_work(d)
    if not alloc:
        raise ValueError('먼저 매칭을 실행하세요.')
    items = receipt_items(d)
    opts = {o['costco_no']: o for o in _receipt_opts(items)}
    un = {_key(o): o for o in alloc.get('unmatched_orders') or []}
    pmc, new = {}, []
    for p in picks or []:
        k = (str(p.get('username') or ''), str(p.get('order_no') or ''))
        o = un.get(k)
        if not o:
            raise ValueError(f"영수증에 없는 발송건 목록에 없는 주문입니다: {k[1]}")
        c = _rs._norm(p.get('costco_no'))
        m = opts.get(c)
        if not m:
            raise ValueError(f"그날 영수증에 없는 상품번호입니다: {c or '(비어 있음)'}")
        if k[0] not in pmc:
            try:
                pmc[k[0]] = _rs._naver_to_product_map(k[0])
            except Exception:
                pmc[k[0]] = {}
        prod = pmc[k[0]].get(_rs._norm(o.get('naver_no'))) or pmc[k[0]].get(c)
        split, pack = _rs._split_pack(prod) if prod else (max(1, int(o.get('split_qty') or 1)), 1)
        q = max(1, int(p.get('qty') or o.get('qty') or 1))
        amt = int(p.get('amount') or 0)
        if amt <= 0:
            amt = (m['price'] // max(1, split)) * q * max(1, pack)
        new.append({'username': k[0], 'order_no': k[1], 'order_date': o.get('order_date', '') or d,
                    'costco_no': c, 'naver_no': o.get('naver_no', ''),
                    'product_name': o.get('product_name', ''), 'recipient': o.get('recipient', ''),
                    'qty': q, 'unit_price': m['price'], 'amount': amt,
                    'prev_cost': int(o.get('prev_cost') or 0), 'via': 'manual',
                    'split_qty': max(1, split), 'pack': max(1, pack),
                    'memo': f"수동 매칭 → {m['name'][:20]}", '_edited': True,
                    # 사람이 확인한 짝 — 정산 때 제품DB의 틀린 코스트코번호도 이걸로 고친다
                    'confirmed': True})
    if not new:
        raise ValueError('이을 주문을 고르세요.')
    _add_rows(d, alloc, new, by)
    return {'added': len(new), 'amount': sum(r['amount'] for r in new)}


def admin_add(d, username, costco_no='', name='', qty=1, amount=0, memo='', by=''):
    """➕ 관리자 항목 추가 — 주문 목록에 없는 청구(교환 재발송·누락분·대신 산 물건).

    영수증 품목을 고르면 그 품목 남은 수량에서 빠지고(MEMO 행 규칙), 안 고르면 금액만 청구.
    잘못 넣었으면 배치 상세에서 ✂️ 끊기.
    """
    from db import get_all_users
    d = str(d)
    alloc = load_work(d)
    if not alloc:
        raise ValueError('먼저 매칭을 실행하세요.')
    u = str(username or '').strip()
    if u not in {x['username'] for x in get_all_users() or []}:
        raise ValueError('사용자를 고르세요.')
    opts = {o['costco_no']: o for o in _receipt_opts(receipt_items(d))}
    c = _rs._norm(costco_no)
    if c and c not in opts:
        raise ValueError(f"그날 영수증에 없는 상품번호입니다: {c}")
    q = max(1, int(qty or 1))
    nm = str(name or '').strip() or (opts[c]['name'] if c else '')
    amt = int(amount or 0) or ((opts[c]['price'] * q) if c else 0)
    if not nm or amt <= 0:
        raise ValueError('상품명(또는 영수증 품목)과 0보다 큰 청구액이 필요합니다.')
    stamp = datetime.now().strftime('%H%M%S%f')[:10]
    memo = str(memo or '').strip() or '관리자 추가'
    if c:
        rows = _rs.build_memo_rows([{'username': u, 'costco_no': c, 'product_name': nm,
                                     'unit_price': amt // q, 'qty': q, 'memo': memo}], d)
        for r in rows:
            r['amount'] = amt
            r['order_no'] += '-' + stamp
    else:
        rows = [{'username': u, 'order_no': f'ADD-{d}-{stamp}', 'order_date': d, 'costco_no': '',
                 'naver_no': '', 'product_name': nm, 'qty': q, 'unit_price': amt, 'amount': amt,
                 'prev_cost': 0, 'via': 'memo', 'memo': memo, 'split_qty': 1, 'pack': 1}]
    if not rows:
        raise ValueError('항목을 만들지 못했습니다.')
    for r in rows:
        r['_edited'] = True
    _add_rows(d, alloc, rows, by)
    return {'added': len(rows), 'amount': amt, 'name': nm}


def row_actions(d, actions, by=''):
    """actions: [{username, order_no, action: ok|unok|stock|cut|edit, qty?, amount?, memo?}]"""
    d = str(d)
    alloc = load_work(d)
    if not alloc:
        raise ValueError('먼저 매칭을 실행하세요.')
    items = receipt_items(d)
    ok = {tuple(k) for k in alloc.get('_ov_ok') or []}
    cut, pre, edits = set(), {}, []
    for a in actions or []:
        k = (str(a.get('username') or ''), str(a.get('order_no') or ''))
        act = str(a.get('action') or '')
        if act == 'ok':
            ok.add(k)
        elif act == 'unok':
            ok.discard(k)
        elif act in ('stock', 'cut'):
            ok.discard(k)
            cut.add(k)
            if act == 'stock':
                pre[k] = 'stock'
        elif act == 'edit':
            for r in alloc['rows']:
                if _key(r) == k:
                    if a.get('qty') is not None:
                        r['qty'] = max(1, int(a['qty']))
                    if a.get('amount') is not None:
                        r['amount'] = max(0, int(a['amount']))
                        r['unit_price'] = r['amount']
                    if a.get('memo') is not None:
                        r['memo'] = str(a['memo'])
                    r['_edited'] = True
                    # 이미 처리한 빌려 출고 — 바뀐 수량·금액으로 다시 처리(청구·차감·적립)
                    if r.get('borrow_done'):
                        _sc.uncommit_borrow([r])
                        _sc.commit_borrow(d, [r], by=by)
                    edits.append(dict(r))
        elif act == 'fix':
            for r in alloc['rows']:
                if _key(r) == k:
                    _fix_row(d, r, a, items, by)
                    edits.append(dict(r))
    n_cut = _unmatch(alloc, d, cut, items) if cut else 0
    _cm = dict(alloc.get('_cut') or {})
    for k in cut:
        _cm['	'.join(k)] = pre.get(k, 'cut')
    alloc['_cut'] = _cm
    for o in alloc.get('unmatched_orders') or []:
        if _key(o) in pre:
            o['_pre'] = pre[_key(o)]
    if edits:
        try:
            _ds.upsert_draft_rows(d, edits, created_by=by)
        except Exception:
            pass
    alloc['_ov_ok'] = sorted(ok)
    alloc['user_summary'] = _rs._summarize(alloc['rows'])
    save_work(d, alloc, by)
    return {'cut': n_cut, 'edited': len(edits), 'ok': len(ok)}


# ── 화면에 보낼 내용 ───────────────────────────────────────────
def money_flow(items, alloc, d):
    """💰 영수증 돈은 어디로 / 청구 돈은 어디서 (Streamlit 대조 패널과 같은 셈)."""
    r_total = 0
    for it in items or []:
        try:
            r_total += int(float(it.get('단가') or 0)) * max(1, int(it.get('수량') or 1))
        except (TypeError, ValueError):
            continue
    rows = alloc.get('rows') or []
    goods = sum(int(r.get('amount') or 0) for r in rows)
    onl = self_stk = other_stk = manual = 0
    owners = {}
    for r in rows:
        v, amt = str(r.get('via') or ''), int(r.get('amount') or 0)
        u = str(r.get('username') or '')
        ow = str(r.get('stock_owner') or r.get('loan_owner') or '').strip()
        if v == 'online':
            onl += amt
        elif v == 'stock':
            if ow and ow != u:
                other_stk += amt
                owners[ow] = owners.get(ow, 0) + amt
            else:
                self_stk += amt
        elif v == 'manual':
            manual += amt
    rcpt_bill = goods - onl - self_stk - other_stk - manual
    try:
        import db_inventory as _inv
        stock_in = sum(int(l.get('unit_cost') or 0) * int(l.get('qty_in') or 0)
                       for l in _inv.find_receipt_lots(str(d), str(d)))
    except Exception:
        stock_in = 0
    try:
        import db_receipt_return as _rr
        ret = int((_rr.day_total(str(d)) or {}).get('amount') or 0)
    except Exception:
        ret = 0
    return {
        'receipt_total': r_total, 'receipt_bill': rcpt_bill, 'stock_in': stock_in,
        'returned': ret, 'undecided': r_total - rcpt_bill - stock_in - ret,
        'bill_total': goods, 'self_stock': self_stk, 'other_stock': other_stk,
        'manual': manual, 'online': onl,
        'owners': [{'username': o, 'amount': a} for o, a in sorted(owners.items(), key=lambda kv: -kv[1])],
    }


VIA_LABEL = {
    'order': '주문 코스트코번호', 'shopping': '장보기 목록', 'shopping-name': '장보기 상품명',
    'number': '제품DB 번호', 'name': '상품명 유사', 'stock': '재고 출고', 'online': '온라인몰',
    'manual': '직접 입력(영수증 없음)', 'memo': '배정 청구', 'ai': 'AI 매칭',
    'receipt-fix': '재고→영수증(관리자)',
}


def view(d):
    d = str(d)
    from db import get_all_users
    names = {u['username']: (str(u.get('display_name') or '').strip() or u['username'])
             for u in get_all_users()}
    items = receipt_items(d)
    alloc = load_work(d)
    out = {'date': d, 'receipt_count': len(items), 'matched': bool(alloc), 'names': names}
    if not alloc:
        return out
    rows = alloc.get('rows') or []
    ok = {tuple(k) for k in alloc.get('_ov_ok') or []}
    flag = {}
    try:
        for o in _rs.receipt_overflow(items, rows, day=d):
            for r in o['orders']:
                flag[_key(r)] = f"영수증 {o['units_in']} · 주문 {o['units_used']}"
    except Exception:
        pass
    list_by = {_rs._norm(x.get('상품번호')): int(x.get('정가단가') or x.get('단가') or 0) for x in items}
    out_rows = []
    for r in rows:
        k = _key(r)
        out_rows.append({
            'username': k[0], 'name': names.get(k[0], k[0]), 'order_no': k[1],
            'order_date': str(r.get('order_date') or ''), 'product_name': str(r.get('product_name') or ''),
            'costco_no': str(r.get('costco_no') or ''), 'qty': int(r.get('qty') or 1),
            'unit_price': int(r.get('unit_price') or 0), 'list_price': list_by.get(_rs._norm(r.get('costco_no')), 0),
            'amount': int(r.get('amount') or 0), 'prev_cost': int(r.get('prev_cost') or 0),
            'via': str(r.get('via') or ''), 'via_label': VIA_LABEL.get(str(r.get('via') or ''), str(r.get('via') or '')),
            'memo': str(r.get('memo') or ''), 'stock_owner': str(r.get('stock_owner') or r.get('loan_owner') or ''),
            'edited': bool(r.get('_edited')), 'flag': flag.get(k, ''), 'ok': k in ok,
            'pack': max(1, int(r.get('pack') or 1)), 'split_qty': max(1, int(r.get('split_qty') or 1)),
        })
    out_rows.sort(key=lambda x: (x['flag'] == '' or x['ok'], x['name'], x['order_no']))
    users = {}
    for r in out_rows:
        u = users.setdefault(r['username'], {'username': r['username'], 'name': r['name'],
                                             'count': 0, 'amount': 0, 'unmatched': 0})
        u['count'] += 1
        u['amount'] += r['amount']
    um = []
    for o in alloc.get('unmatched_orders') or []:
        u = str(o.get('username') or '')
        users.setdefault(u, {'username': u, 'name': names.get(u, u), 'count': 0, 'amount': 0, 'unmatched': 0})
        users[u]['unmatched'] += 1
        um.append({'username': u, 'name': names.get(u, u), 'order_no': str(o.get('order_no') or ''),
                   'recipient': str(o.get('recipient') or ''), 'product_name': str(o.get('product_name') or ''),
                   'qty': int(o.get('qty') or 1), 'carried_from': str(o.get('carried_from') or ''),
                   'pre': str(o.get('_pre') or '')})
    paid = []
    try:
        for inv in _ds.list_invoices(d) or []:
            if str(inv.get('status') or '') == 'paid':
                paid.append({'username': inv['username'], 'name': names.get(inv['username'], inv['username']),
                             'amount': int(inv.get('paid_amount') or inv.get('total_amount') or 0)})
    except Exception:
        pass
    try:
        late = sorted(dispatched_keys(d) - {tuple(k) for k in alloc.get('_disp_keys') or []})
    except Exception:
        late = []
    undecided = [r for r in out_rows if r['flag'] and not r['ok']]
    # 영수증 없이 직접 입력했는데 그날 영수증에 같은 번호가 있다 — 이중 청구 의심
    _rnos = {_rs._norm(x.get('상품번호')) for x in items if _rs._norm(x.get('상품번호'))}
    out['manual_dup'] = [{'username': _key(r)[0], 'name': names.get(_key(r)[0], _key(r)[0]),
                          'order_no': _key(r)[1], 'product_name': str(r.get('product_name') or ''),
                          'costco_no': str(r.get('manual_no') or ''), 'amount': int(r.get('amount') or 0)}
                         for r in rows if str(r.get('via') or '') == 'manual'
                         and str(r.get('manual_no') or '') in _rnos]
    out.update({
        'receipt_changed': alloc.get('_receipt_changed', ''),
        'matched_at': alloc.get('_matched_at', ''), 'updated_at': alloc.get('_updated_at', ''),
        'updated_by': alloc.get('_updated_by', ''),
        'rows': out_rows, 'users': sorted(users.values(), key=lambda x: -x['amount']),
        'unmatched_orders': um,
        'unmatched_receipt': [{'costco_no': str(x.get('상품번호') or ''), 'name': str(x.get('상품명') or ''),
                               'price': int(x.get('단가') or 0), 'qty': int(x.get('영수증수량') or 1)}
                              for x in alloc.get('unmatched_receipt') or []],
        'money': money_flow(items, alloc, d),
        'receipt_opts': _receipt_opts(items, rows),
        'paid_invoices': paid,
        'late_dispatch': [{'username': u, 'name': names.get(u, u), 'order_no': o} for u, o in late],
        'undecided': len(undecided),
        'total': sum(r['amount'] for r in out_rows),
        'notes': {k: alloc.get(k) for k in ('_restored', '_online_restored', '_stock_carry', '_carried', '_auto_cut') if alloc.get(k)},
    })
    try:
        out['unmatched_detail'] = unmatched_view(alloc, items, names)
    except Exception as e:
        out['unmatched_detail'] = {'orders': [], 'owners': [], 'error': str(e)[:200]}
    try:
        out['assign'] = assign_view(alloc, items, d, names)
    except Exception as e:
        out['assign'] = {'rows': [], 'error': f'남은 품목을 계산하지 못했습니다: {str(e)[:200]}'}
    return out


# ── 2단계 ① 영수증에 없는 발송건 — 무엇이었는지 정한다 ─────────────────
#   Streamlit _render_unmatched_panel과 같은 규칙이다(재고 보유자 자동 추천, 자동 금액,
#   장부에 없는 남의 물건 빌려 보냄, 후보 연결, 청구 안 함). 화면 코드 안에 있던 셈을
#   여기로 옮겨 새 화면이 같은 결과를 내게 한다.
def _n(s):
    return str(s or '').strip()


def _stock_book():
    """({상품번호: {보유자: {qty, cost, list}}}, 이름 찾기 후보 목록)"""
    import db_inventory as _inv
    stock, names = {}, []
    for sr in (_inv.get_stock_summary() or []):
        pn = _n(sr.get('product_no'))
        if not pn:
            continue
        stock.setdefault(pn, {})[str(sr.get('owner') or '')] = {
            'qty': int(sr.get('qty_left') or 0), 'cost': int(sr.get('unit_cost') or 0),
            'list': int(sr.get('list_price') or 0)}
        names.append({'_pn': pn, 'name': str(sr.get('product_name') or '')})
    # 다 쓴 입고분 이름까지 본다 — 같은 상품이 입고마다 다른 이름으로 들어온다
    try:
        c = _inv._conn()
        names += [{'_pn': _n(r['product_no']), 'name': str(r['product_name'] or ''), 'owner': str(r['owner'] or '')}
                  for r in c.execute("SELECT DISTINCT product_no, product_name, owner FROM inventory_lots "
                                     "WHERE status='ACTIVE' AND TRIM(COALESCE(product_no,''))<>''")]
        c.close()
    except Exception:
        pass
    seen, cands = set(), []
    for x in names:
        if (x['_pn'], x['name']) not in seen:
            seen.add((x['_pn'], x['name']))
            cands.append(x)
    return stock, cands


class _Unmatched:
    """미분류 발송건 처리에 필요한 재고·영수증 정보를 한 번 읽어 둔다."""

    def __init__(self, alloc, items):
        import db_inventory as _inv
        self.inv = _inv
        self.stock, self.cands = _stock_book()
        self.price_by = {}
        for it in items or []:
            c = _rs._norm(it.get('상품번호'))
            if c:
                try:
                    self.price_by[c] = int(float(it.get('단가') or 0))
                except (TypeError, ValueError):
                    pass
        self.left_r = [(_rs._norm(x.get('상품번호')), str(x.get('상품명') or ''))
                       for x in (alloc.get('unmatched_receipt') or []) if _rs._norm(x.get('상품번호'))]
        self._last = None
        self._db = None

    def _load_prices(self):
        """직접 입력 단가를 미리 채울 값 — 최근 영수증 단가·상품DB 매장가(한 번만 읽는다)."""
        if self._last is not None:
            return
        self._last, self._db = {}, {}
        try:
            from db_stats import get_recent_receipt_items
            for it in get_recent_receipt_items('', days=180) or []:     # 최신 날짜부터
                c = _rs._norm(it.get('상품번호'))
                if c and c not in self._last and int(it.get('단가') or 0) > 0:
                    self._last[c] = (int(it['단가']), str(it.get('receipt_date') or '')[:10])
        except Exception:
            pass
        try:
            from db_products import get_shared_products
            for p in get_shared_products() or []:
                c = _rs._norm(p.get('product_no'))
                if c and int(p.get('store_price') or 0) > 0:
                    self._db[c] = int(p['store_price'])
        except Exception:
            pass

    def guess(self, o, cno):
        """✏️ 직접 입력의 기본값 — (코스트코 번호, 팩 단가, 출처). 못 찾으면 단가 0.

        순서: 그날 영수증 → 최근 영수증(180일) → 상품DB 매장가. 사람이 보고 고친다.
        """
        nos = [c for c in (_rs._norm(o.get('costco_no')), _rs._norm(cno)) if c]
        for c in nos:
            if self.price_by.get(c):
                return c, self.price_by[c], '오늘 영수증'
        self._load_prices()
        for c in nos:
            if c in self._last:
                p, dt = self._last[c]
                return c, p, f'{dt[5:]} 영수증'
        for c in nos:
            if self._db.get(c):
                return c, self._db[c], '상품DB 매장가'
        return (nos[0] if nos else ''), 0, ''

    def stock_pn(self, o):
        """이 주문이 쓸 재고 상품번호 — 번호가 없으면 판매자 본인 입고분 이름부터 찾는다."""
        c = _rs._norm(o.get('costco_no'))
        if c and c in self.stock:
            return c
        nm, me = str(o.get('product_name') or ''), str(o.get('username') or '')
        for pool in ([x for x in self.cands if x.get('owner') == me], self.cands):
            if not pool:
                continue
            try:
                b, _ = _rs.best_name_match(nm, pool)
            except Exception:
                b = None
            if b:
                return b['_pn']
        return c

    def owner_pn(self, o, owner):
        """고른 보유자의 재고 중 이 주문 상품명과 맞는 것의 상품번호(없으면 '').
        주문 번호로 그 사람 재고가 안 보이면 빌려 출고(BORROW 새 재고)로 빠져 실제 재고가
        안 줄었다 — 그 사람 재고를 이름으로 찾아 거기서 뺀다."""
        pool = [x for x in self.cands
                if ((self.stock.get(x['_pn']) or {}).get(owner) or {}).get('qty', 0) > 0]
        if not owner or not pool:
            return ''
        try:
            b, _ = _rs.best_name_match(str(o.get('product_name') or ''), pool)
        except Exception:
            b = None
        return b['_pn'] if b else ''

    def auto_owner(self, cno, me):
        h = self.stock.get(cno) or {}
        if (h.get(me) or {}).get('qty', 0) > 0:
            return me
        return max(h, key=lambda k: h[k]['qty']) if h else ''

    def auto_amount(self, o, cno, owner, qty):
        """본인 재고: 아직 안 낸 몫만 · 남의 재고: 할인가로 산 것 +1,000원, 정상가면 산 값."""
        v = (self.stock.get(cno) or {}).get(owner) or {}
        c = int(v.get('cost') or 0)
        if not owner or not c:
            return 0
        if owner == str(o.get('username') or ''):
            try:
                return int(self.inv.own_unpaid_units(owner, cno, qty, order_no=str(o.get('order_no') or ''))
                           .get('unpaid_amount') or 0)
            except Exception:
                return c * qty
        return (c + self.inv.cross_surcharge_for(c, v.get('list'))) * qty

    def candidate(self, o):
        """그날 영수증에 남은 품목 중 이름이 비슷한 것(영문·한글 표기 차이) — 사람이 보고 고른다."""
        from services import name_score
        best = (0.0, '', '')
        for c, nm in self.left_r:
            try:
                s = name_score(str(o.get('product_name') or ''), nm)[0]
            except Exception:
                s = 0.0
            if s > best[0]:
                best = (s, c, nm)
        return best if best[0] >= 0.3 else (0.0, '', '')


def unmatched_view(alloc, items, names):
    """영수증에 없는 발송건 — 건마다 재고 현황·자동 보유자·자동 금액·같은 물건 후보."""
    un = list(alloc.get('unmatched_orders') or [])
    if not un:
        return {'orders': [], 'owners': []}
    U = _Unmatched(alloc, items)
    out = []
    for o in un:
        cno = U.stock_pn(o)
        me = str(o.get('username') or '')
        qty = int(o.get('qty') or 1)
        own = U.auto_owner(cno, me)
        cand = U.candidate(o)
        have = U.stock.get(cno) or {}
        g_no, g_pack, g_src = U.guess(o, cno)
        sq = max(1, int(o.get('split_qty') or 1))
        out.append({
            # ✏️ 직접 입력 기본값 — 주문 1개 단가(묶음을 나눠 판 상품이면 팩 단가 ÷ 나눔 수)
            'guess_no': g_no, 'guess_unit': g_pack // sq if g_pack else 0, 'guess_src': g_src,
            'split_qty': sq,
            'username': me, 'name': names.get(me, me), 'order_no': str(o.get('order_no') or ''),
            'recipient': str(o.get('recipient') or ''), 'product_name': str(o.get('product_name') or ''),
            'qty': qty, 'carried_from': str(o.get('carried_from') or ''), 'pre': str(o.get('_pre') or ''),
            'extra': (str(o.get('first_dispatch') or '-') if o.get('extra') else ''),
            'stock_no': cno, 'auto_owner': own, 'auto_amount': U.auto_amount(o, cno, own, qty),
            'stock': [{'owner': ow, 'name': names.get(ow, ow), 'qty': v['qty'], 'cost': v['cost']}
                      for ow, v in sorted(have.items(), key=lambda kv: -kv[1]['qty'])],
            'receipt_price': U.price_by.get(_rs._norm(o.get('costco_no')), 0),
            'candidate': ({'costco_no': cand[1], 'name': cand[2], 'price': U.price_by.get(cand[1], 0)}
                          if cand[1] else None),
        })
    holders = sorted({ow for v in U.stock.values() for ow in v})
    try:
        from db import get_all_users
        active = [u['username'] for u in get_all_users() if (u.get('status') or 'active') == 'active']
    except Exception:
        active = []
    owners = ([{'username': u, 'name': names.get(u, u), 'in_ledger': True} for u in holders]
              + [{'username': u, 'name': names.get(u, u), 'in_ledger': False}
                 for u in sorted(set(active) - set(holders), key=lambda u: names.get(u, u))])
    return {'orders': out, 'owners': owners}


def apply_unmatched(d, decisions, by=''):
    """decisions: [{username, order_no, how: stock|amount|link|skip, owner?, qty?, amount?, memo?}]

    반환: {added, amount, skipped, zero, no_ledger:[상품명], loans}
    금액 0원으로 남는 건은 넣지 않는다(0원 청구는 그대로 손실) — 본인 결제된 재고는 예외.
    """
    d = str(d)
    alloc = load_work(d)
    if not alloc:
        raise ValueError('먼저 매칭을 실행하세요.')
    items = receipt_items(d)
    U = _Unmatched(alloc, items)
    un = {_key(o): o for o in alloc.get('unmatched_orders') or []}
    new_rows, skip_keys, zero, no_ledger = [], [], 0, []
    for a in decisions or []:
        k = (str(a.get('username') or ''), str(a.get('order_no') or ''))
        o = un.get(k)
        how = str(a.get('how') or '')
        if not o or how not in ('stock', 'amount', 'receipt', 'link', 'skip'):
            continue
        if how == 'skip':
            skip_keys.append(k)
            continue
        o = dict(o)
        qty = max(1, int(a.get('qty') or o.get('qty') or 1))
        o['qty'] = qty
        memo = str(a.get('memo') or '').strip()
        amt = max(0, int(a.get('amount') or 0))
        me = k[0]
        if how == 'receipt':
            # ✏️ 직접 입력 · 영수증 판독 누락 — 영수증엔 찍혀 있는데 AI가 못 읽은 줄.
            #   그날 영수증에 그 줄을 더하고 이 주문을 거기에 붙인다. 그래야 영수증 합계에도
            #   들어가 '영수증 = 청구 + 재고' 검증이 그대로 맞는다.
            cc = _rs._norm(a.get('costco_no')) or U.guess(o, U.stock_pn(o))[0]
            if not cc or amt <= 0:
                zero += 1
                continue
            sq = max(1, int(o.get('split_qty') or 1))
            pack_price = int(round(amt / qty)) * sq
            packs = -(-qty // sq)
            _add_receipt_line(d, cc, str(o.get('product_name') or ''), packs, pack_price, by)
            items.append({'상품번호': cc, '상품명': str(o.get('product_name') or ''),
                          '수량': packs, '단가': pack_price})
            U.price_by[cc] = pack_price
            lr = _rs.build_manual_rows([{'order': o, 'costco_no': cc, 'unit_price': pack_price,
                                         'via': 'number'}])[0]
            lr['amount'] = amt
            lr['memo'] = memo or '영수증 판독 누락 · 영수증에 줄 추가'
            lr['confirmed'] = True
            new_rows.append(lr)
            continue
        if how == 'link':
            _, cc, cnm = U.candidate(o)
            if not cc or not U.price_by.get(cc):
                zero += 1
                continue
            lr = _rs.build_manual_rows([{'order': o, 'costco_no': cc, 'unit_price': U.price_by[cc], 'via': 'name'}])[0]
            lr['memo'] = memo or f'후보 연결 · {cnm}'
            lr['confirmed'] = True
            new_rows.append(lr)
            continue
        cno = U.stock_pn(o)
        stk_owner, loan, cost_basis = '', False, 0
        if how == 'stock':
            own = str(a.get('owner') or '') or U.auto_owner(cno, me)
            have = U.stock.get(cno) or {}
            if own and own not in have:
                alt = U.owner_pn(o, own)
                if alt:
                    cno, have = alt, (U.stock.get(alt) or {})
            cost = int((have.get(own) or {}).get('cost') or 0)
            cross = bool(own and own != me)
            in_ledger = bool(own and own in have)
            own_paid = False
            if not amt:
                if own and not cross:
                    try:
                        ou = U.inv.own_unpaid_units(own, cno, qty, order_no=k[1])
                    except Exception:
                        ou = {'unpaid_units': qty, 'unpaid_amount': cost * qty, 'paid_units': 0}
                    amt = int(ou.get('unpaid_amount') or 0)
                    cost_basis = cost * qty
                    own_paid = int(ou.get('paid_units') or 0) > 0
                elif in_ledger or not own:
                    amt = U.auto_amount(o, cno, own, qty) if own else 0
                else:
                    amt = 0      # 장부에 그 사람 재고가 없다 — 금액을 적어야 한다
            # 본인 재고인데 장부에 없다 — 이미 자기 돈으로 산 물건, 0원으로 남긴다
            own_free = bool(own and not cross and not in_ledger and amt <= 0)
            if amt <= 0 and not own_paid and not own_free:
                zero += 1
                continue
            loan = bool(cross and not in_ledger and amt > 0)
            if not memo and loan:
                memo = f"빌린 재고 · {own} 재고로 등록 후 출고 — {own} 예치금 {amt:,}원 적립"
            if not memo:
                sur = U.inv.cross_surcharge_for(cost, (have.get(own) or {}).get('list')) if cross else 0
                memo = ('재고 출고' + (f' · {own} 재고' if own else '')
                        + ((f' · 할인 재고 +{sur:,}원' if sur else ' · 정상가 재고') if cross else '')
                        + (' · 본인 재고(결제됨) — 청구 없음' if own_paid and not amt
                           else (' · 본인 재고 일부 결제됨' if own_paid else ''))
                        + (' · 본인 재고(장부에 없음) — 청구 없음' if own_free else ''))
            via = 'stock'
            stk_owner = own if (own and (own in have or own_paid or own_free)) else ''
            if not stk_owner and not loan:
                no_ledger.append(str(o.get('product_name') or '')[:20])
        else:
            if amt <= 0:
                zero += 1
                continue
            via = 'manual'
            memo = memo or '영수증 없음 · 직접 입력'
        new_rows.append({
            'username': me, 'order_no': o.get('order_no', ''), 'order_date': o.get('order_date', '') or d,
            'costco_no': (str(cno or '') if stk_owner
                          else (str(cno or '') or str(o.get('costco_no') or ''))
                          if via == 'stock' else str(o.get('costco_no') or '')),
            'naver_no': o.get('naver_no', ''), 'product_name': o.get('product_name', ''),
            'qty': qty, 'unit_price': amt, 'amount': amt, 'prev_cost': int(o.get('prev_cost') or 0),
            'via': via, 'split_qty': 1, 'pack': 1, 'memo': memo, 'stock_owner': stk_owner,
            'loan_owner': (str(a.get('owner') or '') if loan else ''), 'cost_basis': cost_basis,
            # 영수증 없이 직접 입력한 건의 상품번호 — 나중에 그날 영수증에 같은 번호가
            #   나오면 '이중 청구 의심'으로 알린다(costco_no엔 넣지 않는다: 재고 계산에 쓰임)
            'manual_no': (_rs._norm(a.get('costco_no')) if via == 'manual' else '')})
    if skip_keys:
        _rs.dismiss_carry(skip_keys, note=f'{d} 영수증 정산에서 청구 안 함')
        sk = set(skip_keys)
        alloc['unmatched_orders'] = [o for o in alloc.get('unmatched_orders') or [] if _key(o) not in sk]
    borrow = {'done': 0, 'credited': 0, 'registered': 0, 'short': []}
    if new_rows:
        # 빌려 출고는 지정 즉시 — 빌려준 사람 재고 차감·빌린 사람 청구·빌려준 사람 적립
        try:
            borrow = _sc.commit_borrow(d, new_rows, by=by)
        except Exception as e:
            borrow['error'] = str(e)[:120]
        _rs.merge_matches(alloc, new_rows, [])
        try:
            _ds.upsert_draft_rows(d, new_rows, created_by=by)
        except Exception:
            pass
        # 끊어 둔 줄(_cut)이면 표시를 지운다 — 남겨 두면 다시 매칭할 때 또 끊겨 이 처리가 사라진다
        cm = dict(alloc.get('_cut') or {})
        for r in new_rows:
            cm.pop('\t'.join(_key(r)), None)
        alloc['_cut'] = cm
    alloc['user_summary'] = _rs._summarize(alloc['rows'])
    save_work(d, alloc, by)
    return {'added': len(new_rows), 'amount': sum(int(r['amount']) for r in new_rows),
            'skipped': len(skip_keys), 'zero': zero, 'no_ledger': no_ledger,
            'loans': borrow.get('registered', 0), 'borrowed': borrow.get('done', 0),
            'credited': borrow.get('credited', 0),
            'borrow_amount': sum(int(r['amount']) for r in new_rows if r.get('borrow_done')),
            'borrow_short': borrow.get('short') or [], 'borrow_error': borrow.get('error', ''),
            'borrow_paid_blocked': borrow.get('paid_blocked') or []}


# ── 2단계 ② 남은 영수증 품목 — 누구에게 청구 / 누구 재고로 / 반품요청 ─────────
def assign_view(alloc, items, d, names):
    """Streamlit _build_assign_rows와 같은 목록 — 주문 못 찾은 품목 + 팔고 남은 수량(팩 단위).

    그날 이미 재고로 넣은 수량과 반품요청한 수량은 뺀다. 입고 이력을 못 읽으면 목록을
    열지 않는다 — 이미 넣은 재고가 한 번 더 들어간다.
    """
    lefts = _sc.leftovers(items, alloc.get('rows') or [], str(d))
    if not lefts:
        return {'rows': [], 'error': ''}
    lots = _rs.receipt_lot_units(str(d), start=str(d))
    if lots.get('_error'):
        return {'rows': [], 'error': '재고 입고 이력을 읽지 못해 배정 목록을 열 수 없습니다 — 이대로 배정하면 '
                                     '이미 넣은 재고가 한 번 더 들어갑니다. 잠시 뒤 다시 여세요.'}
    try:
        import db_receipt_return as _rr
        rets = _rr.units_by_date(str(d))
    except Exception:
        rets = {}
    price_by, list_by = {}, {}
    for it in items or []:
        c = _rs._norm(it.get('상품번호'))
        if c:
            try:
                price_by[c] = int(float(it.get('단가') or 0))
            except (TypeError, ValueError):
                price_by[c] = 0
            list_by[c] = int(it.get('정가단가') or it.get('단가') or 0)
    out = []
    for l in lefts:
        c = str(l['costco_no'])
        sq = max(1, int(l.get('split_qty') or 1))
        units = int(l.get('units_left') or 0) - int(lots.get(c, 0) or 0) - int(rets.get(c, 0) or 0)
        packs = units // sq
        if packs <= 0:
            continue
        ow = str(l.get('owner') or '')
        out.append({'costco_no': c, 'name': str(l.get('name') or ''),
                    'price': price_by.get(c, int(l.get('unit_price') or 0)), 'list_price': list_by.get(c, 0),
                    'receipt_qty': int(l.get('qty_receipt') or 0), 'packs_left': packs, 'split_qty': sq,
                    'kind': '주문없음' if int(l.get('units_used') or 0) <= 0 else '팔고남음',
                    'requester': ow, 'requester_name': names.get(ow, ow) if ow else ''})
    out.sort(key=lambda r: (-r['packs_left'] * r['price'], r['name']))
    return {'rows': out, 'error': ''}


def apply_assign(d, mode, username, picks, bill_stock=True, by=''):
    """mode: bill(그 사람에게 청구) | stock(그 사람 재고로 입고) | return(반품요청)
    picks: [{costco_no, packs, memo?}] — 수량은 남은 팩 수를 넘지 못한다."""
    d = str(d)
    alloc = load_work(d)
    if not alloc:
        raise ValueError('먼저 매칭을 실행하세요.')
    if mode not in ('bill', 'stock', 'return'):
        raise ValueError('mode는 bill·stock·return 중 하나')
    if mode != 'return' and not username:
        raise ValueError('받을 사용자를 고르세요.')
    items = receipt_items(d)
    av = assign_view(alloc, items, d, {})
    if av['error']:
        raise ValueError(av['error'])
    src = {r['costco_no']: r for r in av['rows']}
    sel = []
    for p in picks or []:
        r = src.get(str(p.get('costco_no') or ''))
        q = int(p.get('packs') or 0)
        if not r or q <= 0:
            continue
        if q > r['packs_left']:
            raise ValueError(f"{r['name']}: 남은 {r['packs_left']}팩보다 많이 배정할 수 없습니다.")
        sel.append((r, q, str(p.get('memo') or '').strip()))
    if not sel:
        raise ValueError('배정할 품목이 없습니다.')
    if mode == 'bill':
        new = _rs.build_memo_rows([{'username': username, 'costco_no': r['costco_no'], 'product_name': r['name'],
                                    'unit_price': r['price'], 'qty': q, 'memo': m} for r, q, m in sel], d)
        if not new:
            raise ValueError('청구 줄을 만들지 못했습니다(사용자·상품번호 확인).')
        _rs.merge_matches(alloc, new, [])
        try:
            _ds.upsert_draft_rows(d, new, created_by=by)
        except Exception:
            pass
        alloc['user_summary'] = _rs._summarize(alloc['rows'])
        save_work(d, alloc, by)
        return {'mode': mode, 'count': len(new), 'amount': sum(int(x.get('amount') or 0) for x in new)}
    if mode == 'stock':
        res = _sc.receive_leftovers(d, [{
            'costco_no': r['costco_no'], 'name': r['name'], 'unit_price': r['price'], 'list_price': r['list_price'],
            'split_qty': r['split_qty'], 'units_left': q * r['split_qty'], 'owner': username} for r, q, m in sel],
            bill=bool(bill_stock), created_by=by)
        return {'mode': mode, 'count': int(res.get('ok') or 0), 'amount': int(res.get('billed') or 0),
                'skipped': int(res.get('skipped') or 0), 'failed': res.get('failed') or [],
                'dupe': res.get('dupe') or []}
    import db_receipt_return as _rr
    res = _rr.add(d, [{'costco_no': r['costco_no'], 'name': r['name'], 'qty': q, 'split_qty': r['split_qty'],
                       'unit_price': r['price'], 'list_price': r['list_price'], 'reason': m} for r, q, m in sel],
                  created_by=by)
    return {'mode': mode, 'count': int(res.get('ok') or 0), 'amount': sum(r['price'] * q for r, q, m in sel)}


# ── 3단계 영수증 올리기 — 읽기(저장 안 함) → 사람이 표에서 확인·수정 → 저장 ──────
#   읽는 즉시 저장하면 판독이 틀린 값이 사람이 보기 전에 재고·가격DB에 들어간다
#   (9/8 KS그릭요거트 수량 64로 읽혀 895,360원이 재고로 잡힘). Streamlit과 같은 규칙이다.
def _to_rows(items):
    out = []
    for p in items or []:
        try:
            up = int(float(p.get('단가') or 0))
        except (TypeError, ValueError):
            up = 0
        out.append({'receipt_date': str(p.get('receipt_date') or '')[:10], 'costco_no': _n(p.get('상품번호')),
                    'name': _n(p.get('상품명')), 'qty': max(1, int(p.get('수량') or 1)),
                    'list_price': int(p.get('정가단가') or up or 0), 'discount': int(p.get('할인') or 0),
                    'unit_price': up})
    return out


def parse_files(files, log=None, fresh=False):
    """files: [(파일이름, bytes)] → {'rows', 'fails'} — 저장하지 않는다.

    파일마다 따로 읽어 진행을 알리고, 끝에 같은 상품 줄을 합친다(PDF와 사진을 같이 올려도
    같은 품목이 두 번 들어가지 않게 — 화면과 같은 merge_receipt_lines).
    """
    from auto_settle import _as_file, _PDF, _IMG
    items, fails, photos, sigs, notes = [], [], [], [], []
    files = list(files or [])
    for i, (name, data) in enumerate(files, 1):
        ext = '.' + name.rpartition('.')[2].lower()
        if ext not in _PDF + _IMG:
            fails.append((name, 'PDF·사진(jpg·png·webp·heic)만 읽습니다'))
            continue
        f = _as_file(name, data)
        if ext in _IMG:
            photos.append(f)          # 사진은 모아서 한 번에 — 동시에 읽는다(11/11)
            continue
        if log:
            log(f'{i}/{len(files)} {name} 읽는 중')
        got, fl = _rs.parse_receipt_uploads([f], [], None, use_cache=not fresh, notes_out=notes)
        items += got
        fails += fl
    if photos:
        if log:
            log(f'사진 {len(photos)}장 동시에 읽는 중' + (' (저장해 둔 결과 안 씀)' if fresh else ''))
        import time as _t
        _t0 = _t.time()
        got, fl = _rs.parse_receipt_uploads([], photos, None, use_cache=not fresh, sigs_out=sigs,
                                            notes_out=notes)
        items += got
        fails += fl
        if log:
            log(f'사진 판독 {int(_t.time() - _t0)}초')
    merged = list(_rs.merge_receipt_lines(items).values())
    # receipts: 이번에 읽은 사진 영수증 키 'date|time|total|txn|승인|회원' — 화면이 따로 올린
    # 영수증끼리 같은 것인지 가린다(같은 시각·같은 금액 요거트 영수증 2장이 하나로 덮어써지던 것, 11/12)
    return {'rows': _to_rows(merged), 'fails': [{'file': a, 'error': b} for a, b in fails],
            'receipts': sigs, 'notes': notes}


def receipt_dates(limit=30):
    """영수증이 저장된 최근 날짜들 — 지난 영수증을 불러와 확인·수정할 때. [{date, count}]"""
    from db import receipt_dates_with_items
    return [{'date': str(a), 'count': int(b)} for a, b in (receipt_dates_with_items(limit=int(limit)) or [])]


def saved_receipt(d):
    return _to_rows(receipt_items(d))


def _clean_rows(d, rows):
    """표 → 저장할 영수증 줄. 정가·할인·수량을 고쳤으면 실단가를 다시 계산하고,
    날짜를 못 읽은 줄은 같이 올린 영수증의 날짜(하나일 때) 또는 정산 날짜로 채운다."""
    import re as _re
    out = []
    for r in rows or []:
        cno = _n(r.get('costco_no'))
        up = max(0, int(r.get('unit_price') or 0))
        if not (cno and up > 0):
            continue
        lp, dc, q = max(0, int(r.get('list_price') or 0)), max(0, int(r.get('discount') or 0)), max(1, int(r.get('qty') or 1))
        if lp > 0 and (dc or lp * q != up * q):
            calc = max(0, lp * q - dc) // q
            if calc > 0:
                up = calc
        rd = str(r.get('receipt_date') or '')[:10]
        out.append({'상품번호': cno, '상품명': _n(r.get('name')), '수량': q, '단가': up, '정가단가': lp or up,
                    '할인': dc, 'receipt_date': rd if _re.match(r'^\d{4}-\d{2}-\d{2}$', rd) else ''})
    known = sorted({x['receipt_date'] for x in out if x['receipt_date']})
    fill = known[0] if len(known) == 1 else str(d)
    filled = 0
    for x in out:
        if not x['receipt_date']:
            x['receipt_date'] = fill
            filled += 1
    return out, fill, filled


def check_receipt(d, rows):
    """저장 전 점검 — 판독이 의심스러운 줄(수량·금액 이상), 날짜 채움."""
    items, fill, filled = _clean_rows(d, rows)
    odd = _rs.receipt_outliers(items)
    return {'count': len(items), 'dropped': len(rows or []) - len(items), 'filled': filled, 'fill_date': fill,
            'dates': sorted({x['receipt_date'] for x in items}),
            'qty': sum(x['수량'] for x in items), 'amount': sum(x['단가'] * x['수량'] for x in items),
            'outliers': [{'name': o['상품명'], 'qty': o['수량'], 'unit_price': o['단가'], 'amount': o['금액'],
                          'why': o['이유']} for o in odd]}


def save_receipt(d, rows, by=''):
    """그 날짜(들) 영수증을 통째로 교체 저장한다 — receipt_items + 공유DB 매장가.

    하루 영수증이 여러 장이면 한 번에 같이 올려야 한다(나눠 저장하면 나중 것이 앞 것을 지운다).
    저장 뒤 매칭은 다시 해야 한다 — 작업본에 '영수증 바뀜'을 표시한다.
    """
    items, fill, filled = _clean_rows(d, rows)
    if not items:
        raise ValueError('저장할 줄이 없습니다 — 상품번호와 실단가가 있는 줄만 저장됩니다.')
    s, u, rm, pn, detail = _rs.persist_receipt(by, items)
    if detail.get('error'):
        raise ValueError('영수증 저장 실패: ' + str(detail['error']))
    w = load_work(d)
    if w:
        w['_receipt_changed'] = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        save_work(d, w, by)
    return {'count': len(items), 'new': s, 'updated': u, 'removed': rm, 'priced': pn,
            'price_skip': len(detail.get('skip') or []), 'filled': filled, 'fill_date': fill,
            # 품목별 가격DB 결과 — '반영 N종' 숫자만으로는 저장됐는지 확인할 수 없다
            # (같은 값이면 가격 이력에도 안 남아 안 된 것처럼 보인다)
            'price_rows': [{'costco_no': str(x.get('상품번호') or ''), 'name': str(x.get('상품명') or ''),
                            'prev': int(x.get('이전가') or 0), 'price': int(x.get('저장가') or 0),
                            'result': str(x.get('결과') or '')} for x in (detail.get('rows') or [])],
            'price_skips': [{'name': str(a), 'why': str(b)} for a, b in (detail.get('skip') or [])],
            'dates': sorted({x['receipt_date'] for x in items})}


def delete_receipt(d, by=''):
    """그 날짜에 저장된 영수증을 지운다 — 잘못 저장한 것(두 번 읽어 수량이 두 배 등)을
    처음부터 다시 올리기 위해. Streamlit 영수증 정산의 날짜별 삭제와 같은 범위다.
    가격DB에 들어간 매장가는 그대로 둔다(다시 저장하면 그 값으로 갱신된다).
    반환: {'deleted': 지운 줄 수}"""
    from db import delete_receipt_items_by_date
    n = int(delete_receipt_items_by_date('', str(d)) or 0)
    w = load_work(d)
    if w and n:
        w['_receipt_changed'] = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        save_work(d, w, by)
    return {'deleted': n}


# ── 정산 요청 ─────────────────────────────────────────────────
def finalize(d, by='', replace=False):
    d = str(d)
    alloc = load_work(d)
    if not alloc:
        raise ValueError('먼저 매칭을 실행하세요.')
    v = view(d)
    if v.get('undecided'):
        raise ValueError(f"영수증보다 많이 나간 주문 {v['undecided']}건을 먼저 정하세요(배치 상세의 처리).")
    rows = alloc.get('rows') or []
    if not rows:
        raise ValueError('정산할 배치가 없습니다.')
    res = _sc.finalize(d, rows, created_by=by, replace=bool(replace))
    try:
        _ds.clear_draft(d)
    except Exception:
        pass
    clear_work(d)
    return {
        'saved': res.get('saved', 0), 'applied': res.get('applied', 0),
        'users': len(res.get('totals') or {}), 'total': sum((res.get('totals') or {}).values()),
        'dropped': len(res.get('dropped') or []),
        'learned': (res.get('learned') or {}).get('filled', 0),
        'stock': {k: (v if not isinstance(v, list) else len(v)) for k, v in (res.get('stock') or {}).items()},
    }
