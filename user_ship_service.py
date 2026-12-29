"""모바일 송장등록 — 택배사 파일의 (주문번호, 송장번호)를 그 사용자 스토어에 발송처리.

관리자 대신 발송(dispatch_upload.ship_plan·ship_for_user)과 같은 함수로 보낸다:
네이버 '주문번호'→상품주문번호 변환, 쿠팡, 11번가·G마켓·옥션, 성공건 발송 기록(dispatch_log).
합배송(같은 주문·같은 주소의 미발송 네이버 주문)은 미리보기에서 보여 주고, 끈 건은 빼고 보낸다.
"""
import dispatch_upload as du


def _norm(rows):
    out, seen = [], set()
    for r in rows or []:
        o = du._norm_no(r.get('order_no'))
        t = ''.join(ch for ch in str(r.get('tracking_no') or '') if ch.isdigit())
        if not o or o in seen:
            continue
        seen.add(o)
        out.append({'order_no': o, 'tracking_no': t})
    return out


def _resolve_coupang(username, rows):
    """쿠팡 orderId만 들어온 줄 → order_history의 'orderId-vendorItemId'(PC 송장등록과 같다)."""
    if not any('-' not in r['order_no'] for r in rows):
        return rows
    from db import get_user_db
    full = {}
    try:
        conn = get_user_db(username)
        for (o,) in conn.execute("SELECT order_no FROM order_history WHERE order_no LIKE '%-%'"):
            o = str(o or '')
            if not o.endswith('-None'):
                full.setdefault(o.split('-')[0], o)
        conn.close()
    except Exception:
        pass
    for r in rows:
        if '-' not in r['order_no'] and r['order_no'] in full:
            r['order_no'] = full[r['order_no']]
    return rows


def _plan(username, rows):
    rs = _resolve_coupang(username, _norm(rows))
    p = du.ship_plan({username: rs}).get(username) or {
        'naver': [], 'coupang': [], 'market': [], 'done': 0, 'no_trk': 0,
        'keys': (False, False), 'market_ok': 0}
    comb = []
    try:
        sib = du.combined_siblings(username, [r['order_no'] for r in p['naver']])
    except Exception:
        sib = {}
    for r in p['naver']:
        for a in sib.get(str(r['order_no']), []):
            comb.append({'order_no': str(a['order_no']), 'with': str(r['order_no']),
                         'recipient': str(a.get('recipient') or ''),
                         'product_name': str(a.get('product_name') or ''),
                         'tracking_no': r['tracking_no']})
    return p, comb


def preview(username, rows):
    p, comb = _plan(username, rows)
    return {'naver': len(p['naver']), 'coupang': len(p['coupang']), 'market': len(p['market']),
            'market_ok': p['market_ok'], 'done': p['done'], 'no_trk': p['no_trk'],
            'naver_key': p['keys'][0], 'coupang_key': p['keys'][1], 'combined': comb,
            'sendable': len(p['naver']) * p['keys'][0] + len(p['coupang']) * p['keys'][1]
            + p['market_ok']}


def ship(username, rows, courier, dispatched_at, drop_combined=(), log=lambda m: None):
    if courier not in du._CP_COURIER:
        raise ValueError('택배사를 고르세요.')
    p, comb = _plan(username, rows)
    drop = {str(x) for x in drop_combined or []}
    p['naver'] = p['naver'] + [c for c in comb if c['order_no'] not in drop]
    log(f"네이버 {len(p['naver'])} · 쿠팡 {len(p['coupang'])} · 11번가·G마켓 {len(p['market'])}건 발송처리 중")
    r = du.ship_for_user(username, p, courier, str(dispatched_at), note='모바일 송장등록')
    return {'naver_ok': r['naver'][0], 'naver_fail': r['naver'][1],
            'coupang_ok': r['coupang'][0], 'coupang_fail': r['coupang'][1],
            'market_ok': r['market'][0], 'market_fail': r['market'][1],
            'done': p['done'], 'errors': r['errors'], 'fails': r['fails'][:100]}
