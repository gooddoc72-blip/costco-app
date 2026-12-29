"""상품별 발송조회 API — 새 화면 /m/dispatch-search가 부른다. 관리자 전용, 읽기 전용.

'이 상품 누가 언제 몇 개 보냈나'를 전체 판매자 × 기간에서 찾는다.
발송 = dispatch_log(송장 등록·발송 파일). 온라인몰 직배송은 발송 기록이 없어 나오지 않는다.
"""
from datetime import date, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from api.billing import require_admin, _names
import dispatch_source as dsrc
from db_core import get_auth_db
from db_dispatch_log import search_dispatched
from order_who import find_orders

router = APIRouter(prefix="/api/dsearch", tags=["dispatch-search"])

MAX_DAYS = 400      # 한 번에 보는 최대 기간
SCAN = 20000        # 판매자 한 명에게서 읽는 최대 건수(합계 계산용)
SHOW = 500          # 건별 목록으로 내려보내는 최대 건수


def summarize(hits: list, names: dict) -> dict:
    """발송 행(각 행에 username 포함) → 상품별·판매자별 합계.

    한 주문을 나눠 보내면 날짜마다 행이 생기지만 qty는 주문 전체 수량이라,
    수량은 (판매자, 주문번호)마다 한 번만 센다.
    """
    sellers, products = {}, {}
    seen = set()
    for h in hits:
        key = (h['username'], h['order_no'])
        first = key not in seen
        seen.add(key)
        cno = str(h.get('costco_no') or '').strip()
        pk = cno or str(h.get('product_name') or '').strip()
        d = str(h.get('dispatched_at') or '')[:10]
        s = sellers.setdefault(h['username'], {'n': 0, 'qty': 0, 'first': d, 'last': d})
        p = products.setdefault(pk, {'costco_no': cno, 'name': str(h.get('product_name') or ''),
                                     'n': 0, 'qty': 0, 'first': d, 'last': d, 'by': {}})
        q = int(h.get('qty') or 1) if first else 0
        for t in (s, p):
            t['n'] += 1
            t['qty'] += q
            t['first'] = min(t['first'], d)
            t['last'] = max(t['last'], d)
        p['by'][h['username']] = p['by'].get(h['username'], 0) + q
    return {
        'sellers': sorted(({'username': u, 'name': names.get(u, u), **v}
                           for u, v in sellers.items()), key=lambda x: (-x['qty'], -x['n'])),
        'products': sorted(({**v, 'key': k,
                             'by': [{'name': names.get(u, u), 'qty': q} for u, q in
                                    sorted(v['by'].items(), key=lambda x: -x[1])]}
                            for k, v in products.items()), key=lambda x: (-x['qty'], -x['n'])),
        'qty': sum(v['qty'] for v in sellers.values()),
    }


@router.get("")
def search(q: str = Query("", max_length=80), date_from: Optional[date] = None,
           date_to: Optional[date] = None, username: str = "",
           kind: str = "", recipient: str = Query("", max_length=40), _: dict = Depends(require_admin)):
    d2 = date_to or date.today()
    d1 = date_from or (d2 - timedelta(days=30))
    if d1 > d2:
        raise HTTPException(status_code=400, detail="시작일이 종료일보다 늦습니다")
    if (d2 - d1).days > MAX_DAYS:
        raise HTTPException(status_code=400, detail=f"한 번에 {MAX_DAYS}일까지 조회합니다")
    names = _names()
    if username and username not in names:
        raise HTTPException(status_code=404, detail="없는 판매자")
    hits, errors, cut = [], [], []
    for u in ([username] if username else list(names)):
        try:
            rows = search_dispatched(u, q.split(), str(d1), str(d2), limit=SCAN + 1, recipient=recipient)
        except Exception as e:
            errors.append(f"{names.get(u, u)}: {e}")
            continue
        if len(rows) > SCAN:
            rows = rows[:SCAN]
            cut.append(names.get(u, u))
        for r in rows:
            r['username'] = u
            r['name'] = names.get(u, u)
        hits += rows
    hits.sort(key=lambda r: str(r.get('dispatched_at') or ''), reverse=True)
    conn = get_auth_db(row=True)
    try:
        # 어느 물건에서 나갔나(당일 영수증·본인 재고·타 사용자 재고…). 구분별 건수는 거르기 전에 센다.
        dsrc.annotate(hits, names, conn)
        kinds = [{'key': k, 'label': lb, 'n': sum(1 for h in hits if k in h['kinds'])}
                 for k, lb in dsrc.KINDS]
        kinds.append({'key': 'warn', 'label': '⚠️ 확인 필요', 'n': sum(1 for h in hits if h['warn'])})
        kinds = [k for k in kinds if k['n'] or k['key'] == kind]
        n_all = len(hits)
        if kind:
            hits = [h for h in hits if (h['warn'] if kind == 'warn' else kind in h['kinds'])]
        rows = dsrc.add_receipt_lines(hits[:SHOW], conn)
    finally:
        conn.close()
    out = summarize(hits, names)
    out['n_products'] = len(out['products'])
    out['products'] = out['products'][:200]
    return {**out, 'q': q, 'recipient': recipient, 'date_from': str(d1), 'date_to': str(d2), 'total': len(hits),
            'rows': rows, 'kinds': kinds, 'n_all': n_all, 'kind': kind, 'names': names, 'errors': errors, 'cut': cut}


@router.get("/orders")
def orders_by_recipient(recipient: str = Query(..., min_length=1, max_length=40),
                        date_from: Optional[date] = None, date_to: Optional[date] = None,
                        _: dict = Depends(require_admin)):
    """받는 분 이름으로 '이 주문 누구 것인가' — 발송 안 된 주문 포함, 전체 판매자."""
    d2 = date_to or date.today()
    d1 = date_from or (d2 - timedelta(days=60))
    if d1 > d2:
        raise HTTPException(status_code=400, detail="시작일이 종료일보다 늦습니다")
    if (d2 - d1).days > MAX_DAYS:
        raise HTTPException(status_code=400, detail=f"한 번에 {MAX_DAYS}일까지 조회합니다")
    if not ''.join(recipient.split()):
        raise HTTPException(status_code=400, detail="받는 분 이름을 넣어 주세요")
    names = _names()
    rows, errors = [], []
    for u in names:
        try:
            found = find_orders(u, recipient, str(d1), str(d2))
        except Exception as e:
            errors.append(f"{names.get(u, u)}: {e}")
            continue
        for r in found:
            r['username'] = u
            r['name'] = names.get(u, u)
        rows += found
    rows.sort(key=lambda r: r['order_date'], reverse=True)
    sellers = {}
    for r in rows:
        s = sellers.setdefault(r['username'], {'username': r['username'], 'name': r['name'], 'n': 0, 'sent': 0})
        s['n'] += 1
        s['sent'] += 1 if r['dispatched_at'] else 0
    return {'recipient': recipient, 'date_from': str(d1), 'date_to': str(d2), 'total': len(rows),
            'sellers': sorted(sellers.values(), key=lambda s: -s['n']), 'rows': rows[:1000], 'errors': errors}
