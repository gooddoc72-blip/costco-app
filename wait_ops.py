"""⏳ 배정 대기 — 영수증으로 샀는데 아직 주문에도 안 붙고 누구 재고로도 안 넘긴 물건.

Streamlit receipt_settle_page._render_wait_pool / _render_wait_assign / _render_wait_reset 와
Next.js /m/stock?tab=wait 가 같은 규칙을 쓰도록 모은다.

- 배정 대기는 저장된 표가 아니라 영수증에서 매번 계산하는 값(get_stock_status)이다.
- 줄이는 길: 사용자에게 배정(그 사람 재고로 입고, 선택 시 구매비용 청구) · 반품요청(잘못 산 것) ·
  기준일 옮기기(과거분을 계산에서 뺌, 데이터는 남음) · 영수증 삭제(되돌릴 수 없음).
- 수량은 소분 단위. 배정·반품요청 수량은 서버에서 지금 남은 수량으로 다시 확인한다.
"""
from datetime import date, datetime

DELETE_WORD = '영수증삭제'


class OpError(ValueError):
    pass


def _i(v):
    try:
        return int(float(v or 0))
    except (TypeError, ValueError):
        return 0


def status() -> dict:
    import receipt_settle as rs
    sd = rs.get_settle_start_date()
    try:
        rows = rs.get_stock_status() or []
    except Exception as e:
        raise OpError(f'재고 조회 실패: {e}')
    try:
        unap = [{'date': d, 'n': n} for d, n in (rs.unapplied_receipt_dates() or [])[:6]]
    except Exception:
        unap = []
    out = [{
        'costco_no': str(r.get('costco_no') or ''), 'name': str(r.get('name') or ''),
        'units_in': _i(r.get('units_in')), 'units_used': _i(r.get('units_used')),
        'units_assigned': _i(r.get('units_assigned')), 'units_returned': _i(r.get('units_returned')),
        'units_left': _i(r.get('units_left')), 'price': _i(r.get('price')), 'amount': _i(r.get('amount')),
        'split_qty': max(1, _i(r.get('split_qty')) or 1),
    } for r in rows]
    return {'start': sd or '', 'unapplied': unap, 'rows': out,
            'lots_error': any(r.get('lots_error') for r in rows)}


def _picks(items) -> list:
    """[{costco_no, units}] → 지금 남은 수량 안인지 확인하고 원본 값(이름·단가·소분)을 붙인다."""
    left = {r['costco_no']: r for r in status()['rows'] if r['units_left'] > 0}
    out, over = [], []
    for it in items or []:
        c, q = str(it.get('costco_no') or ''), _i(it.get('units'))
        if q <= 0:
            continue
        src = left.get(c)
        if not src:
            over.append(f'{c}: 배정 대기에 없음')
            continue
        if q > src['units_left']:
            over.append(f"{src['name'][:20]} ({q} > {src['units_left']})")
            continue
        out.append({**src, 'units': q})
    if over:
        raise OpError('남은수량보다 많거나 없는 품목 — ' + ' · '.join(over[:5]))
    if not out:
        raise OpError('배정할 품목과 수량을 고르세요')
    return out


def assign(*, owner, items, bill=True, by='') -> dict:
    import settle_core as sc
    if not str(owner or '').strip():
        raise OpError('배정할 사용자를 고르세요')
    picks = [{'costco_no': p['costco_no'], 'name': p['name'], 'unit_price': p['price'],
              'split_qty': p['split_qty'], 'units_left': p['units'], 'owner': owner}
             for p in _picks(items)]
    res = sc.receive_leftovers(str(date.today()), picks, bill=bool(bill), created_by=by)
    return {'ok': _i(res.get('ok')), 'billed': _i(res.get('billed')), 'skipped': _i(res.get('skipped')),
            'failed': list(res.get('failed') or [])[:5], 'date': str(date.today())}


def return_request(*, items, by='') -> int:
    import db_receipt_return as rr
    rp = [{'costco_no': p['costco_no'], 'name': p['name'], 'split_qty': p['split_qty'],
           'qty': p['units'] // max(1, p['split_qty']), 'units': p['units'], 'unit_price': p['price'],
           'amount': int(p['price'] / max(1, p['split_qty']) * p['units']),
           'reason': '배정 대기에서 반품요청'} for p in _picks(items)]
    res = rr.add(str(date.today()), rp, created_by=by)
    return _i(res.get('ok'))


def set_start(d) -> str:
    from db import set_global_setting
    try:
        datetime.strptime(str(d), "%Y-%m-%d")
    except ValueError:
        raise OpError('날짜 형식이 잘못됐습니다')
    set_global_setting("settle_start_date", str(d))
    return str(d)


def receipt_dates() -> list:
    from db import receipt_dates_with_items
    return [{'date': d, 'n': n} for d, n in (receipt_dates_with_items(limit=60) or [])]


def delete_receipts(dates, confirm) -> int:
    from db import delete_receipt_items_by_date
    if str(confirm or '').strip() != DELETE_WORD:
        raise OpError(f'확인 칸에 {DELETE_WORD} 라고 입력하세요')
    if not dates:
        raise OpError('지울 영수증 날짜를 고르세요')
    n = 0
    for d in dates:
        try:
            n += delete_receipt_items_by_date('', str(d)) or 0
        except Exception:
            continue
    return n
