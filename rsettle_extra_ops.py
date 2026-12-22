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
