"""영수증 정산 ① 발송 현황 — Next.js 새 화면(/m/receipt-settle)이 부른다.

Streamlit 영수증 정산 '1. 정산일 · 그날 발송건' 구역과 같은 일을 한다:
  - 사용자별 주문·발송 수(발송 기록이 있어야 영수증과 매칭된다)
  - 미발송 주문 — 🔄 네이버에서 발송정보 가져오기 / ✅ 발송됨으로 처리 / 🛒 온라인몰 직배송 지정
  - 🚚 발송된 건 보기 · 📅 발송 기록 날짜 옮기기
  - 🏪 직접구매 계정 발송건도 모으기(그 정산일만)
  - 🛒 지정된 온라인몰 건 확인 · 지정 취소

실제 쓰기는 전부 기존 함수(dispatch_sync · db_dispatch_log · db_online_purchase ·
receipt_settle)를 그대로 부른다. 여기서는 입력 검사와 화면용 모양만 만든다.
잘못된 입력은 ValueError — API가 400으로 바꾼다.
"""
from datetime import date, datetime

import receipt_settle as _rs
import db_online_purchase as _op


def _s(v):
    return str(v if v is not None else '').strip()


def _i(v, default=0):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    return default if f != f else int(f)


def _day(d):
    try:
        return str(date.fromisoformat(_s(d)[:10]))
    except ValueError:
        raise ValueError(f"날짜 형식이 아닙니다: {d}")


def _names():
    from db import get_all_users
    out = {}
    for u in get_all_users() or []:
        out[u['username']] = _s(u.get('display_name')) or u['username']
    return out


def _known(username):
    u = _s(username)
    if not u or u not in _names():
        raise ValueError(f"사용자를 찾을 수 없습니다: {username}")
    return u


def _drop_online(orders, username):
    """이미 온라인몰로 지정한 주문은 송장을 기다릴 이유가 없다 — 목록에서 뺀다."""
    try:
        done = _op.order_nos(username) or set()
    except Exception:
        return list(orders or []), 0
    keep = [o for o in (orders or []) if _s(o.get('order_no')) not in done]
    return keep, len(orders or []) - len(keep)


# ── 읽기 ──────────────────────────────────────────────────────
def overview(d):
    """그날 발송 현황 한 번에 — 표 · 직접구매 스위치 · 온라인몰 지정 목록."""
    d = _day(d)
    names = _names()
    try:
        sp = [u for u in _rs.matchable_users() if _rs.is_self_purchase(u)]
    except Exception:
        sp = []
    inc = d in _rs.include_self_dates()
    rows = []
    for c in (_rs.dispatch_coverage(d) or []):
        u = c['username']
        pend, dropped = [], 0
        if c.get('orders'):
            try:
                pend, dropped = _drop_online(_rs.undispatched_orders(u, d) or [], u)
            except Exception:
                pend = []
        rows.append({'username': u, 'name': names.get(u, u),
                     'orders': int(c.get('orders') or 0),
                     'dispatched': int(c.get('dispatched') or 0),
                     'pending': len(pend), 'online_dropped': dropped})
    now = datetime.now()
    try:
        marked = _op.get_by_date(d) or []
    except Exception:
        marked = []
    in_work = set()
    try:
        import receipt_settle_service as svc
        w = svc.load_work(d) or {}
        in_work = {(_s(r.get('username')), _s(r.get('order_no'))) for r in (w.get('rows') or [])}
    except Exception:
        pass
    online = [{'username': _s(m.get('username')), 'name': names.get(_s(m.get('username')), _s(m.get('username'))),
               'order_no': _s(m.get('order_no')), 'recipient': _s(m.get('recipient')),
               'product_name': _s(m.get('product_name')), 'qty': _i(m.get('qty'), 1),
               'unit_price': _i(m.get('unit_price')), 'amount': _i(m.get('amount')),
               'memo': _s(m.get('memo')),
               'in_work': (_s(m.get('username')), _s(m.get('order_no'))) in in_work}
              for m in marked]
    return {
        'date': d, 'rows': rows,
        'self_users': [{'username': u, 'name': names.get(u, u)} for u in sp],
        'include_self': inc,
        # 사용자들은 보통 오후 6~7시에 송장을 등록한다 — 그 전에 비어 있는 건 정상
        'early': d == now.strftime('%Y-%m-%d') and now.hour < 19,
        'online': online,
    }


def pending(username, d):
    """한 사람의 미발송 주문 — 온라인몰 단가 제안을 붙여서."""
    d, u = _day(d), _known(username)
    orders, dropped = _drop_online(_rs.undispatched_orders(u, d) or [], u)
    # 제안 함수는 username·naver_no 키로 찾는다 — 미발송 목록에는 둘 다 없어서 채워 준다
    q = [dict(o, username=u, naver_no=_s(o.get('product_no'))) for o in orders]
    try:
        sug = {_s(c.get('order_no')): c for c in (_rs.suggest_online_candidates(q) or [])}
    except Exception:
        sug = {}
    out = []
    for o in orders:
        g = sug.get(_s(o.get('order_no'))) or {}
        out.append({'order_no': _s(o.get('order_no')), 'recipient': _s(o.get('recipient')),
                    'product_name': _s(o.get('product_name')), 'qty': max(1, _i(o.get('qty'), 1)),
                    'costco_no': _s(o.get('costco_no')) or _s(g.get('costco_no')),
                    'product_no': _s(o.get('product_no')),
                    'online_price': _i(g.get('online_price')), 'store_price': _i(g.get('store_price'))})
    return {'username': u, 'date': d, 'rows': out, 'online_dropped': dropped}


def dispatched(username, d):
    """그날 그 사람 발송 기록."""
    from db import get_dispatched_orders_with_details
    d, u = _day(d), _known(username)
    out = []
    for x in (get_dispatched_orders_with_details(u, d) or []):
        pf = _s(x.get('platform'))
        out.append({'order_no': _s(x.get('order_no')), 'recipient': _s(x.get('recipient')),
                    'product_name': _s(x.get('product_name')), 'qty': max(1, _i(x.get('qty'), 1)),
                    'tracking_no': _s(x.get('tracking_no')), 'courier': _s(x.get('courier')),
                    'platform': '업로드' if pf == 'upload' else pf})
    return out


def dispatch_dates(username):
    from db import get_dispatch_dates
    return [str(x) for x in (get_dispatch_dates(_known(username), limit=30) or [])]


# ── 쓰기 ──────────────────────────────────────────────────────
def set_include_self(d, on):
    d = _day(d)
    _rs.set_include_self(d, bool(on))
    return {'include_self': d in _rs.include_self_dates()}


def pull_naver(d, usernames):
    """미발송 주문을 네이버에 조회해 실제로 나간 건만 발송 기록에 넣는다.

    usernames가 비면 그날 미발송이 있는 사람 전부.
    """
    import dispatch_sync as _dsync
    d = _day(d)
    names = _names()
    us = [_known(u) for u in (usernames or [])] or \
        [c['username'] for c in (_rs.dispatch_coverage(d) or []) if c.get('orders')]
    parts, left, saved_n = [], 0, 0
    for u in us:
        lst, _ = _drop_online(_rs.undispatched_orders(u, d) or [], u)
        if not lst:
            continue
        r = _dsync.pull_naver_dispatch(u, [o.get('order_no') for o in lst]) or {}
        if r.get('error'):
            parts.append(f"{names.get(u, u)}: ⚠️ {r['error']}")
            continue
        sv = r.get('saved') or {}
        left += len(r.get('not_shipped') or [])
        if sv:
            saved_n += sum(int(n or 0) for n in sv.values())
            parts.append(f"{names.get(u, u)} " + ", ".join(f"{dd} 발송 {nn}건" for dd, nn in sorted(sv.items())))
    return {'saved': saved_n, 'not_shipped': left, 'parts': parts}


def mark_dispatched(username, d, orders):
    """네이버에도 기록이 없지만 실제로 나간 주문 → 발송 기록(platform='manual')."""
    import dispatch_sync as _dsync
    d, u = _day(d), _known(username)
    rows = [{'order_no': _s(o.get('order_no')), 'recipient': _s(o.get('recipient')),
             'product_name': _s(o.get('product_name')), 'tracking_no': _s(o.get('tracking_no'))}
            for o in (orders or []) if _s(o.get('order_no'))]
    if not rows:
        raise ValueError("발송됨으로 처리할 주문을 고르세요.")
    # 그 사람 그날 미발송 목록에 있는 주문만 받는다 — 엉뚱한 번호로 발송 기록이 생기지 않게
    have = {_s(o.get('order_no')) for o in (_rs.undispatched_orders(u, d) or [])}
    bad = [r['order_no'] for r in rows if r['order_no'] not in have]
    if bad:
        raise ValueError(f"미발송 목록에 없는 주문입니다: {', '.join(bad[:5])}")
    return {'saved': int(_dsync.mark_dispatched(u, rows, d) or 0)}


def unmark_dispatched(username, d, order_nos):
    """잘못 들어간 발송 기록 빼기 — 실제로 안 나간 주문. 그날 그 사람 발송 기록에 있는 것만."""
    from db_dispatch_log import remove_dispatch
    d, u = _day(d), _known(username)
    onos = [_s(o) for o in (order_nos or []) if _s(o)]
    if not onos:
        raise ValueError("뺄 주문을 고르세요.")
    have = {r['order_no'] for r in dispatched(u, d)}
    bad = [o for o in onos if o not in have]
    if bad:
        raise ValueError(f"그날 발송 기록에 없는 주문입니다: {', '.join(bad[:5])}")
    return remove_dispatch(u, onos, d)


def online_mark(username, d, picks, by=''):
    """미발송 주문 중 코스트코 온라인몰 직배송 건 → 청구에 싣는다(택배비·포장비 없음).

    단가 0원은 받지 않는다 — 0원 행은 원장에 안 들어가 물건이 공짜로 나간다.
    """
    d, u = _day(d), _known(username)
    src = {r['order_no']: r for r in pending(u, d)['rows']}
    rows, bad, zero = [], [], []
    for p in (picks or []):
        ono = _s(p.get('order_no'))
        o = src.get(ono)
        if not o:
            bad.append(ono)
            continue
        up = _i(p.get('unit_price'))
        if up <= 0:
            zero.append(ono)
            continue
        rows.append({'username': u, 'order_no': ono, 'settle_date': d,
                     'costco_no': o['costco_no'], 'naver_no': o['product_no'],
                     'product_name': o['product_name'], 'recipient': o['recipient'],
                     'qty': max(1, _i(p.get('qty'), o['qty'])), 'unit_price': up,
                     'prev_cost': 0, 'memo': _s(p.get('memo'))})
    if bad:
        raise ValueError(f"미발송 목록에 없는 주문입니다: {', '.join(bad[:5])}")
    if zero:
        raise ValueError(f"단가가 0원인 주문이 있습니다 — 온라인 결제 단가를 넣으세요: {', '.join(zero[:5])}")
    if not rows:
        raise ValueError("온라인몰로 지정할 주문을 고르세요.")
    n = _op.mark(rows, created_by=_s(by))
    # 이미 매칭한 날이면 작업본에도 바로 얹는다(아니면 매칭할 때 복원 경로가 싣는다)
    added = _work_add_online(d, rows, by)
    return {'saved': int(n or 0), 'amount': sum(r['unit_price'] * r['qty'] for r in rows),
            'in_work': added}


def _work_add_online(d, rows, by):
    import receipt_settle_service as svc
    w = svc.load_work(d)
    if not w or not isinstance(w.get('rows'), list):
        return False
    have = {(_s(r.get('username')), _s(r.get('order_no'))) for r in w['rows']}
    new = [r for r in _rs.build_online_rows(rows, d)
           if (_s(r.get('username')), _s(r.get('order_no'))) not in have]
    if new:
        _rs.merge_matches(w, new, [])
        w['user_summary'] = _rs._summarize(w['rows'])
        svc.save_work(d, w, by)
    return True


def online_unmark(d, items, by=''):
    """온라인몰 지정 취소 — 알고 보니 매장에서 산 건. 작업본에서도 뺀다."""
    import receipt_settle_service as svc
    import db_settle as _ds
    d = _day(d)
    keys = {(_s(x.get('username')), _s(x.get('order_no'))) for x in (items or [])
            if _s(x.get('username')) and _s(x.get('order_no'))}
    if not keys:
        raise ValueError("취소할 주문을 고르세요.")
    n = 0
    by_u = {}
    for u, o in keys:
        by_u.setdefault(u, []).append(o)
    for u, nos in by_u.items():
        n += int(_op.unmark(u, nos) or 0)
    w = svc.load_work(d)
    if w and isinstance(w.get('rows'), list):
        w['rows'] = [r for r in w['rows']
                     if (_s(r.get('username')), _s(r.get('order_no'))) not in keys]
        w['user_summary'] = _rs._summarize(w['rows'])
        svc.save_work(d, w, by)
    try:
        _ds.delete_draft_rows(d, list(keys))
    except Exception:
        pass
    return {'removed': n}


def move_dates(username, order_nos, to_date, from_date):
    """발송 기록의 날짜만 옮긴다(새로 만들지 않으므로 택배비 이중청구 없음)."""
    from db import move_dispatch_date
    u = _known(username)
    to, fr = _day(to_date), _day(from_date)
    if to == fr:
        raise ValueError("같은 날짜로는 옮길 수 없습니다.")
    onos = [_s(o) for o in (order_nos or []) if _s(o)]
    if not onos:
        raise ValueError("옮길 주문을 고르세요.")
    r = move_dispatch_date(u, onos, to, from_date=fr) or {}
    return {'moved': int(r.get('moved') or 0), 'merged': int(r.get('merged') or 0)}
