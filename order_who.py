"""받는 분 이름으로 '이 주문 누구 것인가' 찾기 — 읽기 전용.

수집된 주문(order_history)과 저장된 일별 주문(daily_orders)에서 수취인 이름으로 찾는다.
발송 기록(dispatch_log)이 있으면 발송일·송장을 같이 붙인다. 발송 안 된 주문도 나온다.
"""
from db_core import get_user_db


def _norm(s) -> str:
    return ''.join(str(s or '').split()).lower()


def _cols(conn, table: str) -> set:
    try:
        return {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    except Exception:
        return set()


def find_orders(username: str, recipient: str, date_from: str, date_to: str, limit: int = 300) -> list:
    """이 사용자의 주문 중 수취인 이름에 recipient가 들어간 건(띄어쓰기·대소문자 무시)."""
    key = _norm(recipient)
    if not key:
        return []
    conn = get_user_db(username)
    try:
        out = {}
        oh = _cols(conn, 'order_history')
        if {'recipient', 'order_no', 'order_date'} <= oh:
            st = 'status' if 'status' in oh else "''"
            for r in conn.execute(
                    f"SELECT order_no, order_date, recipient, product_name, option_info, qty, order_amount, {st} "
                    "FROM order_history WHERE substr(COALESCE(order_date,''),1,10) BETWEEN ? AND ? "
                    "AND REPLACE(LOWER(COALESCE(recipient,'')),' ','') LIKE ?",
                    (date_from, date_to, f'%{key}%')).fetchall():
                no = str(r[0] or '')
                out[no or f'oh{len(out)}'] = {
                    'order_no': no, 'order_date': str(r[1] or '')[:10], 'recipient': r[2] or '',
                    'product_name': r[3] or '', 'option_info': r[4] or '', 'qty': int(r[5] or 0),
                    'amount': int(r[6] or 0), 'status': r[7] or '', 'src': '수집'}
        do = _cols(conn, 'daily_orders')
        if {'recipient', 'order_date'} <= do:
            ono = 'order_no' if 'order_no' in do else "''"
            for r in conn.execute(
                    f"SELECT {ono}, order_date, recipient, product_name, qty, order_amount FROM daily_orders "
                    "WHERE substr(COALESCE(order_date,''),1,10) BETWEEN ? AND ? "
                    "AND REPLACE(LOWER(COALESCE(recipient,'')),' ','') LIKE ?",
                    (date_from, date_to, f'%{key}%')).fetchall():
                no = str(r[0] or '')
                if no and no in out:
                    continue
                out[no or f'do{len(out)}'] = {
                    'order_no': no, 'order_date': str(r[1] or '')[:10], 'recipient': r[2] or '',
                    'product_name': r[3] or '', 'option_info': '', 'qty': int(r[4] or 0),
                    'amount': int(r[5] or 0), 'status': '', 'src': '일별 주문'}
        rows = list(out.values())
        # 발송 기록 붙이기
        nos = [r['order_no'] for r in rows if r['order_no']]
        sent = {}
        if nos and {'order_no', 'dispatched_at'} <= _cols(conn, 'dispatch_log'):
            for i in range(0, len(nos), 500):
                part = nos[i:i + 500]
                for d in conn.execute(
                        "SELECT order_no, MAX(dispatched_at), MAX(COALESCE(tracking_no,'')) FROM dispatch_log "
                        f"WHERE order_no IN ({','.join('?' * len(part))}) GROUP BY order_no", part).fetchall():
                    sent[str(d[0])] = (str(d[1] or ''), str(d[2] or ''))
        for r in rows:
            d = sent.get(r['order_no'])
            r['dispatched_at'], r['tracking_no'] = d if d else ('', '')
        rows.sort(key=lambda r: r['order_date'], reverse=True)
        return rows[:limit]
    finally:
        conn.close()
