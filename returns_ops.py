"""고객 반품 — Streamlit 재고 관리(📥 고객 반품 / ↩️ 내 반품)와 Next.js /m/stock?tab=returns 가
같은 규칙을 쓰도록 화면 밖 계산을 모은다. 장부 변경은 전부 db_customer_return 이 한다.

- 주문 찾기: 판매자를 몰라도 상품명·수취인·주문번호·송장으로 전 판매자를 훑는다.
  상품명은 SQL LIKE가 아니라 정규화 토막 비교(축약어 '메이플시럽'도 맞게).
- 구입가: order_history.cost_price는 주문 한 줄 **합계** → 주문 수량으로 나눠 개당.
  정산 전 주문(0원)은 공용 DB 매장가로 채운다.
"""
from datetime import datetime, timedelta

import db_customer_return as cr

REASONS = ["단순변심", "파손·불량", "오배송", "배송지연", "기타"]


class OpError(ValueError):
    pass


def _i(v):
    try:
        return int(float(v or 0))
    except (TypeError, ValueError):
        return 0


def store_price_of(costco_no) -> int:
    c = str(costco_no or '').strip()
    if not c:
        return 0
    try:
        from db import get_shared_products
        for s in (get_shared_products() or []):
            if str(s.get('product_no') or '').strip() == c:
                return _i(s.get('store_price')) or _i(s.get('unit_price'))
    except Exception:
        pass
    return 0


def search_orders(usernames, keyword='', product_name='', date_from='', date_to='', limit=3000) -> list:
    from db import search_order_history
    from product_search import name_key, name_tokens
    q, tok = name_key(product_name), name_tokens(product_name)
    out = []
    for u in usernames or []:
        try:
            rows = search_order_history(u, keyword=keyword or '', date_from=date_from,
                                        date_to=date_to, limit=limit) or []
        except Exception:
            continue
        for r in rows:
            if q:
                k = name_key(r.get('product_name'))
                if q not in k and not all(t in k for t in tok):
                    continue
            r = dict(r)
            r['_u'] = u
            out.append(r)
    out.sort(key=lambda r: str(r.get('order_date') or ''), reverse=True)
    return out[:200]


def order_hit(h) -> dict:
    """검색 결과 한 줄 → 등록 폼 기본값(코스트코 번호·개당 구입가·이미 들어온 반품)."""
    u = str(h.get('_u') or '')
    try:
        from db import resolve_costco_no
        cno = resolve_costco_no(u, naver_no=str(h.get('product_no') or ''),
                                product_name=str(h.get('product_name') or '')) or ''
    except Exception:
        cno = ''
    oqty = max(1, _i(h.get('qty')) or 1)
    ocost = _i(h.get('cost_price'))
    sp = store_price_of(cno) if ocost <= 0 else 0
    return {
        'username': u, 'order_no': str(h.get('order_no') or ''), 'order_date': str(h.get('order_date') or ''),
        'recipient': str(h.get('recipient') or ''), 'product_name': str(h.get('product_name') or ''),
        'naver_no': str(h.get('product_no') or ''), 'qty': oqty, 'order_cost': ocost,
        'unit_cost': round(ocost / oqty) if ocost > 0 else sp, 'store_price': sp, 'costco_no': cno,
        'prev': [{'returned_at': p['returned_at'], 'qty': _i(p['qty']),
                  'status': cr.STATUS_LABEL.get(p['status'], p['status'])}
                 for p in cr.by_order(u, str(h.get('order_no') or ''))[:5]],
    }


def search(usernames, keyword='', product_name='', date_from='', date_to='') -> list:
    if not (str(keyword or '').strip() or str(product_name or '').strip()):
        return []
    if not date_from:
        date_from = (datetime.now() - timedelta(days=60)).strftime("%Y-%m-%d")
    if not date_to:
        date_to = datetime.now().strftime("%Y-%m-%d")
    return [order_hit(h) for h in search_orders(usernames, keyword, product_name, date_from, date_to)]


def add(*, username, order_no, order_date='', recipient='', product_name='', naver_no='',
        costco_no='', qty=1, unit_cost=0, returned_at='', reason='단순변심', memo='', by='') -> int:
    if not str(username or '').strip() or not str(order_no or '').strip():
        raise OpError('반품된 주문을 고르세요')
    if _i(qty) <= 0:
        raise OpError('반품 수량은 1개 이상')
    if reason not in REASONS:
        reason = '기타'
    res = cr.add([{
        'returned_at': returned_at or datetime.now().strftime("%Y-%m-%d"), 'username': username,
        'order_no': order_no, 'order_date': order_date, 'recipient': recipient,
        'product_name': product_name, 'naver_no': naver_no, 'costco_no': str(costco_no or '').strip(),
        'qty': _i(qty), 'split_qty': 1, 'unit_cost': max(0, _i(unit_cost)), 'reason': reason, 'memo': memo,
    }], created_by=by)
    if not res.get('ok'):
        raise OpError('등록하지 못했습니다 (판매자·수량 확인)')
    return res['ok']


def row_view(r) -> dict:
    """화면용 한 줄 — 구입가 합계·보관일·적립 여부를 붙인다."""
    d = dict(r)
    d['purchase_total'] = cr.purchase_total(r)
    try:
        d['age'] = (datetime.now() - datetime.strptime(str(r['returned_at'])[:10], "%Y-%m-%d")).days
    except Exception:
        d['age'] = 0
    d['credited'] = _i(r.get('deposit_id')) > 0
    return d


def admin_list(view='received') -> dict:
    if view not in cr.STATUS_LABEL:
        view = cr.OPEN
    rows = cr.list_returns(status=view, limit=500)
    if view == cr.OPEN:
        rows = sorted(rows, key=lambda r: -_i(r.get('store_req')))
    sm = cr.summary()
    unc = {int(r['id']) for r in cr.uncredited_store_returns()} if view == 'store_returned' else set()
    out = []
    for r in rows:
        d = row_view(r)
        d['uncredited'] = int(r['id']) in unc
        d['fill_price'] = store_price_of(r.get('costco_no')) if not _i(r.get('unit_cost')) else 0
        out.append(d)
    return {'view': view, 'rows': out, 'summary': sm, 'labels': cr.STATUS_LABEL, 'reasons': REASONS}


def fill_zero(ids, by='') -> dict:
    """구입가 0원 건을 매장가로 — 정리 대기, 적립 전 매장반품만."""
    ok, bad = 0, []
    for i in ids or []:
        r = cr.get(i)
        if not r or _i(r.get('unit_cost')):
            continue
        p = store_price_of(r.get('costco_no'))
        if p <= 0:
            bad.append(f"#{i} 매장가 없음")
            continue
        res = (cr.update_store_returned(i, by=by, unit_cost=p) if r['status'] == 'store_returned'
               else cr.update(i, by=by, unit_cost=p))
        if res.get('ok'):
            ok += 1
        else:
            bad.append(f"#{i} {res.get('msg')}")
    return {'ok': ok, 'errors': bad}


def update_many(changes, by='') -> dict:
    """[{id, qty?, unit_cost?, costco_no?, reason?, refund_amount?}] — 상태에 맞는 수정으로."""
    ok, bad = 0, []
    for c in changes or []:
        i = _i(c.get('id'))
        r = cr.get(i)
        if not r:
            bad.append(f"#{i} 없음")
            continue
        if r['status'] == cr.OPEN:
            f = {k: c[k] for k in ('qty', 'unit_cost', 'costco_no', 'reason') if c.get(k) is not None}
            if 'reason' in f and f['reason'] not in REASONS:
                f['reason'] = '기타'
            res = cr.update(i, by=by, **f)
        elif r['status'] == 'store_returned':
            res = cr.update_store_returned(i, by=by, unit_cost=c.get('unit_cost'),
                                           refund_amount=c.get('refund_amount'))
        else:
            res = {'ok': False, 'msg': '재고로 되돌린 건은 처리 취소 뒤 고치세요'}
        if res.get('ok'):
            ok += 1
        else:
            bad.append(f"#{i} {res.get('msg')}")
    return {'ok': ok, 'errors': bad}


def restock(ids, owner='', by='') -> dict:
    ok, bad = 0, []
    for i in ids or []:
        r = cr.get(i)
        if r and not str(r.get('costco_no') or '').strip():
            bad.append(f"#{i} 코스트코 번호 없음 — 먼저 넣으세요")
            continue
        res = cr.restock(i, owner=owner or '', by=by)
        if res.get('ok'):
            ok += 1
        else:
            bad.append(f"#{i} {res.get('msg')}")
    return {'ok': ok, 'errors': bad}


def store(ids, amounts, by='') -> dict:
    if not ids:
        raise OpError('정리할 반품을 고르세요')
    amt = {_i(k): max(0, _i(v)) for k, v in (amounts or {}).items()}
    res = cr.store_return([_i(i) for i in ids], by=by, amounts=amt)
    return {'ok': res['ok'], 'credited': res['credited'], 'errors': res['errors']}


def cancel(ids, by='') -> dict:
    ok, bad = 0, []
    for i in ids or []:
        res = cr.cancel(i, by=by)
        if res.get('ok'):
            ok += 1
        else:
            bad.append(f"#{i} {res.get('msg')}")
    return {'ok': ok, 'errors': bad}


def credit(ids, by='') -> dict:
    unc = {int(r['id']) for r in cr.uncredited_store_returns()}
    ok, amount, bad = 0, 0, []
    for i in ids or []:
        if _i(i) not in unc:
            bad.append(f"#{i} 이미 적립됐거나 환불액 0원")
            continue
        c = cr.credit_deposit(_i(i), by=by)
        if c.get('ok'):
            ok += 1
            amount += _i(c.get('amount'))
        else:
            bad.append(f"#{i} {c.get('msg')}")
    return {'ok': ok, 'amount': amount, 'errors': bad}


def mine(username) -> dict:
    """판매자 본인 반품 — 환불액은 안 보낸다(예전 묶음 처리는 합계라 건별 값이 아니다)."""
    rows = []
    for r in cr.list_returns(username=username, limit=500):
        d = row_view(r)
        d.pop('refund_amount', None)
        d['deposit_amount'] = _i(r.get('deposit_amount')) if d['credited'] else None
        rows.append(d)
    return {'rows': rows, 'labels': cr.STATUS_LABEL}
