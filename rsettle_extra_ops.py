"""영수증 정산 새 화면(/m/receipt-settle) — Streamlit에만 있던 나머지 손잡이들.

↩️ 반품요청: 잘못 산 물건(청구에도 재고에도 안 들어감)을 매장에 돌려줬는지 챙긴다.
  - 반품완료: 매장에 돌려주고 환불까지 확인
  - 요청 취소: 반품할 물건이 아니었을 때 — 지우면 그 수량이 배정 대기·구입재고로 돌아온다

잘못된 입력은 ValueError — API가 400으로 바꾼다.
"""
from datetime import date

import db_receipt_return as _rr


def _s(v):
    return str(v if v is not None else '').strip()


def _i(v, default=0):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return default


def _day(d):
    try:
        return str(date.fromisoformat(_s(d)[:10]))
    except ValueError:
        raise ValueError(f"날짜 형식이 아닙니다: {d}")


def _ret_row(r, older=False):
    st_ = _s(r.get('status'))
    return {'id': _i(r.get('id')), 'settle_date': _s(r.get('settle_date')),
            'costco_no': _s(r.get('costco_no')), 'product_name': _s(r.get('product_name')),
            'qty': _i(r.get('qty')), 'unit_price': _i(r.get('unit_price')), 'amount': _i(r.get('amount')),
            'reason': _s(r.get('reason')), 'status': st_,
            'status_label': _rr.STATUS_LABEL.get(st_, st_), 'older': older,
            'created_by': _s(r.get('created_by')), 'done_at': _s(r.get('done_at'))}


def returns(d):
    """그날 반품요청 + 아직 매장에 안 가져간 지난 요청(기한 넘기면 손실)."""
    d = _day(d)
    rows = [_ret_row(r) for r in (_rr.by_date(d) or [])]
    older = [_ret_row(r, True) for r in (_rr.pending() or []) if _s(r.get('settle_date')) != d]
    return {'rows': rows, 'older': older}


def _pick(ids):
    ids = sorted({_i(x) for x in (ids or []) if _i(x) > 0})
    if not ids:
        raise ValueError("반품요청을 고르세요.")
    return ids


def returns_done(ids, by=''):
    ids = _pick(ids)
    return {'done': int(_rr.mark_done(ids, by=_s(by)) or 0)}


def returns_cancel(d, ids):
    """요청 취소 — 아직 '반품요청' 상태인 것만. 이미 돌려준(반품완료) 것을 지우면
    매장에 없는 물건이 배정 대기로 되살아난다."""
    ids = _pick(ids)
    _day(d)
    conn = _rr._conn()
    _rr.ensure(conn)
    try:
        allr = {_i(r['id']): dict(r) for r in conn.execute(
            "SELECT id, status FROM receipt_return WHERE id IN (%s)" % ",".join("?" * len(ids)), ids)}
    finally:
        conn.close()
    bad = [i for i in ids if i not in allr]
    done = [i for i in ids if i in allr and _s(allr[i].get('status')) != 'requested']
    if bad:
        raise ValueError(f"찾을 수 없는 반품요청입니다: {bad[:5]}")
    if done:
        raise ValueError("이미 반품완료된 건은 취소할 수 없습니다 — 매장에 돌려준 물건이 재고로 되살아납니다.")
    return {'removed': int(_rr.cancel(ids) or 0)}


# ── ④ 확정 미리보기 · 정산 방식 · 안 끝낸 날 ───────────────────────────
def finalize_preview(d):
    """확정 전에 보는 것 — Streamlit '정산 미리보기'·'정산 방식'과 같은 내용.

    users: 사용자별 청구액(물건값만)·발송건수·그중 온라인몰·미처리 발송건
      (택배비·포장비는 별도 청구라 여기 싣지 않는다 — 발송건수는 참고용)
    gone: '♻️ 통째 교체'로 정산하면 청구에서 빠지는 기존 품목(이번 배치에 없는 주문).
      이번 배치에 안 나오는 사용자는 교체해도 건드리지 않는다.
    already: 그 날짜에 이미 정산된 품목 수·금액(다시 정산하는 날인지 알아보게)
    open_days: 매칭만 하고 확정 안 한 다른 날(작업본이 남은 날).
    """
    import receipt_settle_service as svc
    import settle_core as _sc
    import db_settle as _ds
    d = _day(d)
    from db import get_all_users
    names = {u['username']: (_s(u.get('display_name')) or u['username']) for u in get_all_users() or []}
    w = svc.load_work(d) or {}
    rows = w.get('rows') or []
    goods, onl, batch = {}, {}, {}
    for r in rows:
        u = _s(r.get('username'))
        goods[u] = goods.get(u, 0) + _i(r.get('amount'))
        batch.setdefault(u, set()).add(_s(r.get('order_no')))
        if _s(r.get('via')) == 'online':
            onl[u] = onl.get(u, 0) + _i(r.get('amount'))
    um = {}
    for o in w.get('unmatched_orders') or []:
        if not o.get('carried_from'):
            u = _s(o.get('username'))
            um[u] = um.get(u, 0) + 1
    try:
        fees = _sc.fees_for_users(sorted(set(goods) | set(um)), d) or {}
    except Exception:
        fees = {}
    users = [{'username': u, 'name': names.get(u, u), 'goods': goods.get(u, 0),
              'ship_count': _i((fees.get(u) or {}).get('ship_count')), 'online': onl.get(u, 0),
              'unhandled': um.get(u, 0)}
             for u in sorted(set(goods) | set(um), key=lambda x: -goods.get(x, 0))]
    gone, already = [], {'count': 0, 'amount': 0}
    try:
        for it in _ds.get_items(d) or []:
            already['count'] += 1
            already['amount'] += _i(it.get('amount'))
            u = _s(it.get('username'))
            if u in batch and _s(it.get('order_no')) not in batch[u]:
                gone.append({'username': u, 'name': names.get(u, u), 'order_no': _s(it.get('order_no')),
                             'product_name': _s(it.get('product_name')), 'amount': _i(it.get('amount'))})
    except Exception:
        pass
    return {'users': users, 'total': sum(goods.values()), 'gone': gone,
            'gone_amount': sum(g['amount'] for g in gone), 'already': already,
            'open_days': open_days(exclude=d)}


def open_days(exclude=''):
    """매칭만 하고 확정 안 한 날 — 작업본(settle_work)이 남은 날짜. 확정하면 작업본이 지워진다."""
    import json
    from db_core import get_auth_db
    import receipt_settle_service as svc
    conn = get_auth_db()
    try:
        svc._ensure(conn)
        out = []
        for r in conn.execute("SELECT settle_date, data_json, updated_by, updated_at FROM settle_work "
                              "ORDER BY settle_date DESC LIMIT 30"):
            if _s(r[0]) == _s(exclude):
                continue
            try:
                w = json.loads(r[1])
            except Exception:
                w = {}
            out.append({'date': _s(r[0]), 'rows': len(w.get('rows') or []),
                        'amount': sum(_i(x.get('amount')) for x in (w.get('rows') or [])),
                        'unmatched': len(w.get('unmatched_orders') or []),
                        'updated_at': _s(r[3]), 'updated_by': _s(r[2])})
        return out
    finally:
        conn.close()
