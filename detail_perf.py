"""📈 상세페이지 성과 (기획안 F단계) — 디자인으로 등록·리뉴얼한 상품의 전후 주문 비교.

근거
- 언제 무엇을 바꿨나: auth.db detail_design_log(registered_at·origin_no) + detail_renewal_backup(applied).
- 얼마나 팔렸나: 사용자 DB order_history. 주문의 product_no는 채널상품번호라 원상품번호와 다르다 —
  raw_json의 '원상품번호'로 맞춘다(raw_json이 비어 있는 옛 주문은 상품명이 같을 때만 센다).
같은 길이의 창(기본 14일)으로 바꾸기 전·후를 비교한다. 후 창이 아직 다 안 찼으면 하루 평균으로 비교한다.
주의: 계절·가격·광고·재고가 함께 바뀌므로 '디자인 효과'를 증명하지는 않는다 — 참고 지표.
"""
import json
from datetime import datetime, timedelta

from db_core import get_auth_db, get_user_db


def _events(username):
    conn = get_auth_db()
    out = []
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(detail_design_log)")}
        if 'registered_at' in cols:
            for r in conn.execute(
                    "SELECT id, registered_at, origin_no, product_name, design_imgs, tone_used FROM detail_design_log"
                    " WHERE username=? AND COALESCE(registered_at,'')<>'' AND COALESCE(origin_no,'')<>''"
                    " ORDER BY registered_at DESC LIMIT 200", (username,)):
                out.append({'log_id': r[0], 'at': r[1], 'origin_no': r[2], 'name': r[3] or '',
                            'imgs': r[4] or 0, 'tone': r[5] or '', 'kind': 'design'})
        has = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='detail_renewal_backup'").fetchone()
        if has:
            for r in conn.execute(
                    "SELECT id, created_at, origin_no, product_name, design_imgs, log_id FROM detail_renewal_backup"
                    " WHERE username=? AND status IN ('applied','restored') ORDER BY id DESC LIMIT 200", (username,)):
                out.append({'backup_id': r[0], 'at': r[1], 'origin_no': r[2], 'name': r[3] or '',
                            'imgs': r[4] or 0, 'log_id': r[5], 'kind': 'renewal'})
    finally:
        conn.close()
    # 리뉴얼은 detail_design_log에도 registered_at이 찍힌다(mark_registered) — 같은 기획안이면 리뉴얼 쪽만 남긴다
    ren_logs = {e['log_id'] for e in out if e['kind'] == 'renewal' and e.get('log_id')}
    return [e for e in out if not (e['kind'] == 'design' and e['log_id'] in ren_logs)]


def _orders(username, origin_no, name):
    """원상품번호(또는 raw_json 없는 옛 주문은 같은 상품명) 주문 → [(date, qty, amount)]."""
    conn = get_user_db(username)
    rows = []
    try:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='order_history'").fetchone():
            return []
        q = conn.execute(
            "SELECT order_date, qty, order_amount, raw_json, product_name, status FROM order_history"
            " WHERE raw_json LIKE ? OR (COALESCE(raw_json,'')='' AND product_name=?)",
            (f'%{origin_no}%', name or '\x00'))
        for d, qty, amt, raw, pn, st in q:
            if raw:
                try:
                    if str(json.loads(raw).get('원상품번호', '')).strip() != str(origin_no):
                        continue
                except Exception:
                    continue
            if any(x in str(st or '') for x in ('취소', '반품')):
                continue
            rows.append((str(d or '')[:10], int(qty or 0), int(amt or 0)))
    finally:
        conn.close()
    return rows


def _win(rows, a, b):
    sel = [r for r in rows if a <= r[0] < b]
    return {'orders': len(sel), 'qty': sum(r[1] for r in sel), 'amount': sum(r[2] for r in sel)}


def report(username, days=14, today=None):
    today = today or datetime.now().date()
    items = []
    for e in _events(username):
        try:
            d0 = datetime.strptime(e['at'][:10], '%Y-%m-%d').date()
        except Exception:
            continue
        rows = _orders(username, e['origin_no'], e['name'])
        after_days = max(0, min(days, (today - d0).days))
        b = _win(rows, (d0 - timedelta(days=days)).isoformat(), d0.isoformat())
        a = _win(rows, d0.isoformat(), (d0 + timedelta(days=after_days)).isoformat()) if after_days else \
            {'orders': 0, 'qty': 0, 'amount': 0}
        per_b = b['qty'] / days
        per_a = a['qty'] / after_days if after_days else None
        change = None
        if per_a is not None and per_b > 0:
            change = round((per_a - per_b) / per_b * 100)
        items.append({**e, 'date': d0.isoformat(), 'before': b, 'after': a, 'after_days': after_days,
                      'per_day_before': round(per_b, 2), 'per_day_after': None if per_a is None else round(per_a, 2),
                      'change_pct': change, 'complete': after_days >= days})
    return {'days': days, 'items': items}
