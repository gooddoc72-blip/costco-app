"""11번가 · G마켓/옥션(ESM) 주문 조회 — 주문 수집(order_collect_service)이 부른다.

돌려주는 행은 네이버 수집 행과 같은 열 이름(상품주문번호·수취인명·상품명·수량·…·통합배송지)을 쓴다.
그래야 process_and_save_orders·송장 엑셀·영수증 정산이 그대로 받는다.

상품주문번호 앞머리로 채널을 가른다(쿠팡처럼 '-'를 쓰면 쿠팡으로 잘못 처리되므로 '_'를 쓴다):
  11ST_{주문번호}_{주문순번} · GM_{주문번호} · AU_{주문번호}

근거
  · ESM: etapi.gmarket.com 공식 문서(주문조회 /67, API 가이드 JWT) — 2026-12 확인.
    POST https://sa2.esmplus.com/shipping/v1/Order/RequestOrders, 5초에 1번, 31일 이내.
  · 11번가: 공식 문서가 로그인 뒤에만 보여 확인 못 함. 널리 쓰이는 규격
    GET https://api.11st.co.kr/rest/ordservices/complete/{yyyyMMddHHmm}/{yyyyMMddHHmm}
    (헤더 openapikey, EUC-KR XML, 한 번에 7일)으로 짰다 — 첫 실제 키로 필드를 맞출 것.
"""
import base64
import hashlib
import hmac
import json
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta

import requests

PREFIX = {'st11': '11ST_', 'gmarket': 'GM_', 'auction': 'AU_'}
PLATFORM_NAME = {'st11': '11번가', 'gmarket': 'G마켓', 'auction': '옥션'}


def platform_of(order_no):
    """상품주문번호 → 'st11' | 'gmarket' | 'auction' | None(네이버·쿠팡 등)."""
    o = str(order_no or '')
    for k, p in PREFIX.items():
        if o.startswith(p):
            return k
    return None


def _int(v, d=0):
    try:
        return int(round(float(str(v).replace(',', '').strip() or 0)))
    except (TypeError, ValueError):
        return d


def _row(platform, ono, group_no, *, product_no, name, option, qty, unit, total, ship, extra_ship,
         settle, recv, recv_tel, recv_tel2, buyer, buyer_tel, zipcode, addr1, addr2, memo,
         paid_at, ordered_at, status):
    return {
        '상품주문번호': ono, '주문번호': str(group_no or ''), '판매채널': PLATFORM_NAME[platform],
        '플랫폼': PLATFORM_NAME[platform],
        '상품번호': str(product_no or ''), '상품명': name or '', '옵션정보': option or '',
        '수량': qty, '상품가격': unit, '최종 상품별 총 주문금액': total, '최초 상품별 총 주문금액': total,
        '배송비 합계': ship, '제주/도서 추가배송비': extra_ship, '정산예정금액': settle,
        '수취인명': recv or '-', '수취인연락처1': recv_tel or '', '수취인연락처2': recv_tel2 or '',
        '고객연락처': recv_tel or recv_tel2 or '',
        '구매자명': buyer or '', '구매자연락처': buyer_tel or '',
        '우편번호': zipcode or '', '기본배송지': addr1 or '', '상세배송지': addr2 or '',
        '통합배송지': f"{addr1 or ''} {addr2 or ''}".strip(), '배송메세지': memo or '',
        '결제일': paid_at or '', '주문일시': ordered_at or '', '주문상태': status,
    }


# ── 11번가 ──────────────────────────────────────────────────
ST11_BASE = 'https://api.11st.co.kr/rest'


def _st11_get(api_key, path, timeout=30):
    r = requests.get(ST11_BASE + path, headers={'openapikey': api_key}, timeout=timeout)
    if r.status_code != 200:
        raise RuntimeError(f"11번가 응답 {r.status_code}: {r.text[:200]}")
    raw = r.content
    m = re.search(rb'encoding="([^"]+)"', raw[:100])
    enc = (m.group(1).decode() if m else 'utf-8').lower()
    text = raw.decode('cp949' if enc in ('euc-kr', 'euckr', 'ks_c_5601-1987') else enc, errors='replace')
    text = re.sub(r'^\s*<\?xml[^>]*\?>', '', text)
    return ET.fromstring(text)


def _local(tag):
    return tag.rsplit('}', 1)[-1].split(':')[-1]


def _st11_orders(root):
    """XML → [{필드: 값}] — 네임스페이스(ns2:)를 떼고 <order> 아래 단순 필드만 읽는다."""
    out = []
    for el in root.iter():
        if _local(el.tag) == 'order':
            out.append({_local(c.tag): (c.text or '').strip() for c in el})
    msg = ''
    for el in root.iter():
        if _local(el.tag) in ('result_text', 'resultText', 'message'):
            msg = (el.text or '').strip()
    return out, msg


def _st11_dt(s):
    s = str(s or '').strip()
    m = re.match(r'(\d{4})\D?(\d{2})\D?(\d{2})\D?(\d{2})?\D?(\d{2})?\D?(\d{2})?', s)
    if not m:
        return s
    y, mo, d, h, mi, se = m.groups()
    return f"{y}-{mo}-{d} {h or '00'}:{mi or '00'}:{se or '00'}"


def st11_get_orders(api_key, date_from, date_to, fee_rate=13.0, log=lambda m: None):
    """결제완료(발주확인 전) 주문 → (rows, err). 한 번에 7일씩 나눠 부른다."""
    if not api_key:
        return [], '11번가 오픈API 키를 설정에서 먼저 입력하세요.'
    start = datetime.strptime(str(date_from)[:10], '%Y-%m-%d')
    end = datetime.strptime(str(date_to)[:10], '%Y-%m-%d') + timedelta(days=1) - timedelta(minutes=1)
    rows, errs, seen_ship = [], [], set()
    cur = start
    while cur <= end:
        nxt = min(cur + timedelta(days=7) - timedelta(minutes=1), end)
        path = f"/ordservices/complete/{cur:%Y%m%d%H%M}/{nxt:%Y%m%d%H%M}"
        try:
            orders, msg = _st11_orders(_st11_get(api_key, path))
        except Exception as e:
            errs.append(f"{cur:%m/%d}~{nxt:%m/%d}: {e}")
            orders, msg = [], ''
        log(f"11번가 {cur:%m/%d}~{nxt:%m/%d}: {len(orders)}건" + (f" ({msg})" if msg and not orders else ''))
        for o in orders:
            ord_no, seq = o.get('ordNo', ''), o.get('ordPrdSeq', '') or '1'
            if not ord_no:
                continue
            qty = _int(o.get('ordQty'), 1) or 1
            unit = _int(o.get('selPrc'))
            total = _int(o.get('ordAmt')) or unit * qty
            # 판매자 할인은 정산에서 빠진다
            total -= _int(o.get('lstSellerDscPrc') or o.get('sellerDscPrc'))
            dlv_key = o.get('dlvNo') or ord_no
            ship = 0 if dlv_key in seen_ship else _int(o.get('dlvCst'))
            seen_ship.add(dlv_key)
            rows.append(_row(
                'st11', f"11ST_{ord_no}_{seq}", ord_no,
                product_no=o.get('prdNo'), name=o.get('prdNm'), option=o.get('slctPrdOptNm'),
                qty=qty, unit=unit, total=total, ship=ship, extra_ship=_int(o.get('bmDlvCst')),
                settle=int(round(total * (1 - float(fee_rate or 0) / 100.0))),
                recv=o.get('rcvrNm'), recv_tel=o.get('rcvrPrtblNo'), recv_tel2=o.get('rcvrTlphn'),
                buyer=o.get('ordNm'), buyer_tel=o.get('ordPrtblTel'), zipcode=o.get('rcvrMailNo'),
                addr1=o.get('rcvrBaseAddr'), addr2=o.get('rcvrDtlsAddr'), memo=o.get('ordDlvReqCont'),
                paid_at=_st11_dt(o.get('ordStlEndDt')), ordered_at=_st11_dt(o.get('ordDt')),
                status='결제완료'))
            rows[-1]['배송비 묶음번호'] = str(o.get('dlvNo') or '')   # 발송처리에 쓴다
        cur = nxt + timedelta(minutes=1)
    if errs and not rows:
        return [], ' | '.join(errs)
    return rows, (' | '.join(errs) if errs else None)


# ── G마켓·옥션 (ESM Trading API) ─────────────────────────────
ESM_ORDERS_URL = 'https://sa2.esmplus.com/shipping/v1/Order/RequestOrders'


def _b64u(b):
    return base64.urlsafe_b64encode(b).rstrip(b'=').decode()


def esm_token(master_id, secret_key, gmarket_id='', auction_id=''):
    """ESM JWT(HS256) — header kid=마스터ID, payload ssi='A:옥션ID,G:지마켓ID', aud=sa.esmplus.com."""
    ssi = ','.join(x for x in ((f"A:{auction_id}" if auction_id else ''),
                               (f"G:{gmarket_id}" if gmarket_id else '')) if x)
    head = {'alg': 'HS256', 'typ': 'JWT', 'kid': master_id}
    body = {'iss': 'cocobiz.shop', 'sub': 'sell', 'aud': 'sa.esmplus.com', 'iat': int(time.time()), 'ssi': ssi}
    msg = _b64u(json.dumps(head, separators=(',', ':')).encode()) + '.' + \
        _b64u(json.dumps(body, separators=(',', ':')).encode())
    sig = hmac.new(secret_key.encode(), msg.encode(), hashlib.sha256).digest()
    return msg + '.' + _b64u(sig)


def _g(o, *names, d=''):
    """대소문자 섞인 필드 이름(문서도 BuyerID/BuyerId로 섞여 있다) 둘 다 받는다."""
    low = {str(k).lower(): v for k, v in o.items()}
    for n in names:
        v = low.get(n.lower())
        if v not in (None, ''):
            return v
    return d


def _esm_dt(s):
    s = str(s or '').replace('T', ' ')
    return s[:19]


def _esm_option(o):
    parts = []
    for key in ('ItemOptionSelectList', 'ItemOptionAdditionList'):
        for it in (_g(o, key, d=[]) or []):
            v = str(_g(it, 'ItemOptionValue') or '').strip()
            if v:
                parts.append(v)
    return ' / '.join(parts)


def _esm_call(token, body, timeout=30):
    r = requests.post(ESM_ORDERS_URL, json=body, timeout=timeout,
                      headers={'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'})
    try:
        js = r.json()
    except ValueError:
        raise RuntimeError(f"ESM 응답 {r.status_code}: {r.text[:200]}")
    if r.status_code != 200:
        st = (js or {}).get('status') or {}
        raise RuntimeError(f"ESM 응답 {r.status_code}: {st.get('message') or js}")
    if _int(_g(js, 'ResultCode', d=0)) != 0:
        raise RuntimeError(f"ESM 오류 {_g(js, 'ResultCode')}: {_g(js, 'Message')}")
    return _g(js, 'Data', d={}) or {}


def esm_get_orders(master_id, secret_key, gmarket_id, auction_id, date_from, date_to,
                   order_status=1, log=lambda m: None):
    """G마켓·옥션 결제완료 주문 → (rows, err).

    order_status 1=결제완료(주문확인 전) · 2=배송준비중(주문확인 후). 결제완료일 기준, 31일씩,
    1000건씩 페이지. 같은 조회는 5초에 1번만 된다.
    """
    if not (master_id and secret_key and (gmarket_id or auction_id)):
        return [], 'ESM 마스터ID·Secret Key·G마켓/옥션 판매자ID를 설정에서 먼저 입력하세요.'
    token = esm_token(master_id, secret_key, gmarket_id, auction_id)
    start = datetime.strptime(str(date_from)[:10], '%Y-%m-%d')
    end = datetime.strptime(str(date_to)[:10], '%Y-%m-%d')
    sites = [(2, 'gmarket')] if gmarket_id else []
    sites += [(1, 'auction')] if auction_id else []
    statuses = [order_status] if order_status else [1, 2]
    rows, errs, seen, calls = [], [], set(), 0
    for site_type, plat in sites:
        for stt in statuses:
            cur = start
            while cur <= end:
                nxt = min(cur + timedelta(days=30), end)
                page = 1
                while True:
                    if calls:
                        time.sleep(5.2)          # 5초에 1번
                    calls += 1
                    body = {'siteType': site_type, 'orderStatus': stt, 'requestDateType': 2,
                            'requestDateFrom': f"{cur:%Y-%m-%d}", 'requestDateTo': f"{nxt:%Y-%m-%d}",
                            'pageIndex': page, 'pageSize': 1000}
                    try:
                        data = _esm_call(token, body)
                    except Exception as e:
                        errs.append(f"{PLATFORM_NAME[plat]} {cur:%m/%d}~{nxt:%m/%d}: {e}")
                        break
                    items = _g(data, 'RequestOrders', d=[]) or []
                    total_cnt = _int(_g(data, 'TotalCount', d=0))
                    log(f"{PLATFORM_NAME[plat]} {cur:%m/%d}~{nxt:%m/%d} (상태 {stt}) {page}쪽: {len(items)}건")
                    for o in items:
                        ono = str(_g(o, 'OrderNo') or '')
                        if not ono or ono in seen:
                            continue
                        seen.add(ono)
                        qty = _int(_g(o, 'ContrAmount', d=1), 1) or 1
                        unit = _int(_g(o, 'SalePrice'))
                        total = _int(_g(o, 'OrderAmount')) or unit * qty
                        total += _int(_g(o, 'OptSelPrice')) + _int(_g(o, 'OptAddPrice'))
                        total -= _int(_g(o, 'SellerDiscountPrice'))
                        settle = _int(_g(o, 'SettlementPrice'))
                        if settle <= 0:              # 정산예정금액이 비면 수수료 13%로 어림
                            settle = int(round(total * 0.87))
                        rows.append(_row(
                            plat, f"{PREFIX[plat]}{ono}", _g(o, 'PayNo') or ono,
                            product_no=_g(o, 'SiteGoodsNo') or _g(o, 'OutGoodsNo'),
                            name=_g(o, 'GoodsName'), option=_esm_option(o),
                            qty=qty, unit=unit, total=total, ship=_int(_g(o, 'ShippingFee')),
                            extra_ship=_int(_g(o, 'JejuAddDeliveryFee')) + _int(_g(o, 'BackwoodsAddDeliveryFee')),
                            settle=settle,
                            recv=_g(o, 'ReceiverName'), recv_tel=_g(o, 'HpNo'), recv_tel2=_g(o, 'TelNo'),
                            buyer=_g(o, 'BuyerName'), buyer_tel=_g(o, 'BuyerMobileTel') or _g(o, 'BuyerTel'),
                            zipcode=_g(o, 'ZipCode'), addr1=_g(o, 'DelFrontAddress'),
                            addr2=_g(o, 'DelBackAddress'), memo=_g(o, 'DelMemo'),
                            paid_at=_esm_dt(_g(o, 'PayDate')), ordered_at=_esm_dt(_g(o, 'OrderDate')),
                            status='결제완료' if _int(_g(o, 'OrderStatus', d=stt)) == 1 else '발주확인'))
                    if not items or page * 1000 >= total_cnt:
                        break
                    page += 1
                cur = nxt + timedelta(days=1)
    if errs and not rows:
        return [], ' | '.join(errs)
    return rows, (' | '.join(errs) if errs else None)



# ── 송장 등록(발송처리) ─────────────────────────────────────
#   ESM: 공식 문서 확인(2026-12) — 주문확인 POST /shipping/v1/Order/OrderCheck/{OrderNo}
#        → 발송처리 POST /shipping/v1/Delivery/ShippingInfo
#        {OrderNo, ShippingDate(2일 이내), DeliveryCompanyCode, InvoiceNo}.
#        택배사 코드는 /item/v1/shipping/delivery-company 목록(CJ대한통운 10013).
#   11번가: 공식 문서 미확인 — 널리 쓰이는 규격(발주확인 reqpackaging → 발송처리
#        reqdelivery, 배송번호 dlvNo 단위). 첫 실제 키로 맞출 것.
ESM_BASE = 'https://sa2.esmplus.com/shipping/v1'
ESM_COURIER = {'CJ대한통운': 10013, '롯데택배': 10008, '한진택배': 10007, '우체국택배': 10005,
               '로젠택배': 10003, '경동택배': 10016}
ST11_COURIER = {'CJ대한통운': '00034'}      # 11번가 코드는 CJ만 넣었다(다른 택배사 코드 미확인)


def _res():
    return {'success': 0, 'fail': 0, 'fail_items': [], 'success_order_ids': []}


def _fail(res, ono, why):
    res['fail'] += 1
    res['fail_items'].append({'상품주문번호': ono, '사유': str(why)[:200]})


def _esm_post(token, url, body=None, timeout=30):
    """→ (ResultCode, Message). 통신 오류는 (-1, 내용)."""
    try:
        r = requests.post(url, json=body if body is not None else {}, timeout=timeout,
                          headers={'Authorization': f'Bearer {token}',
                                   'Content-Type': 'application/json'})
        js = r.json()
    except Exception as e:
        return -1, f'{e}'
    if r.status_code != 200 and _g(js, 'ResultCode', d=None) is None:
        st = (js or {}).get('status') or {}
        return -1, f"응답 {r.status_code}: {st.get('message') or js}"
    return _int(_g(js, 'ResultCode', d=0)), str(_g(js, 'Message') or '')


def esm_ship(master_id, secret_key, gmarket_id, auction_id, items, courier, log=lambda m: None):
    """G마켓·옥션 발송처리. items: [{'order_no': 'GM_…'|'AU_…', 'tracking_no'}]."""
    res = _res()
    code = ESM_COURIER.get(courier)
    if not code:
        for it in items:
            _fail(res, it['order_no'], f'G마켓·옥션에 없는 택배사: {courier}')
        return res, None
    if not (master_id and secret_key and (gmarket_id or auction_id)):
        return res, 'ESM 마스터ID·Secret Key·판매자ID가 설정에 없습니다.'
    token = esm_token(master_id, secret_key, gmarket_id, auction_id)
    now = datetime.now().strftime('%Y-%m-%dT%H:%M:%S')
    for it in items:
        ono = str(it['order_no'])
        raw = ono.split('_', 1)[-1]
        trk = re.sub(r'\D', '', str(it.get('tracking_no') or ''))
        if not raw.isdigit() or not trk:
            _fail(res, ono, '주문번호 또는 송장번호가 비었습니다')
            continue
        c, m = _esm_post(token, f'{ESM_BASE}/Order/OrderCheck/{raw}')
        if c != 0 and '이미' not in m:               # 이미 주문확인된 건은 그대로 진행
            _fail(res, ono, f'주문확인 실패({c}): {m}')
            continue
        c, m = _esm_post(token, f'{ESM_BASE}/Delivery/ShippingInfo',
                         {'OrderNo': int(raw), 'ShippingDate': now,
                          'DeliveryCompanyCode': code, 'InvoiceNo': trk})
        if c == 0:
            res['success'] += 1
            res['success_order_ids'].append(ono)
        else:
            _fail(res, ono, f'발송처리 실패({c}): {m}')
        log(f'ESM {ono}: {"성공" if c == 0 else m}')
    return res, None


def _st11_result(root):
    code, msg = '', ''
    for el in root.iter():
        t = _local(el.tag)
        if t in ('result_code', 'resultCode'):
            code = (el.text or '').strip()
        elif t in ('result_text', 'resultText', 'message'):
            msg = (el.text or '').strip()
    return code, msg


def st11_ship(api_key, items, courier, dlv_nos, log=lambda m: None):
    """11번가 발송처리. items: [{'order_no': '11ST_주문_순번', 'tracking_no'}],
    dlv_nos: {order_no: 배송번호(dlvNo)} — 주문 수집 때 '배송비 묶음번호'에 남긴 값."""
    res = _res()
    code = ST11_COURIER.get(courier)
    if not code:
        for it in items:
            _fail(res, it['order_no'], f'11번가는 지금 CJ대한통운만 됩니다({courier})')
        return res, None
    if not api_key:
        return res, '11번가 오픈API 키가 설정에 없습니다.'
    by_dlv = {}
    for it in items:
        ono = str(it['order_no'])
        parts = ono.split('_')
        trk = re.sub(r'\D', '', str(it.get('tracking_no') or ''))
        dlv = str((dlv_nos or {}).get(ono) or '')
        if len(parts) < 3 or not trk:
            _fail(res, ono, '주문번호 또는 송장번호가 비었습니다')
            continue
        if not dlv:
            _fail(res, ono, '배송번호(dlvNo)가 없습니다 — 주문을 다시 수집한 뒤 보내세요')
            continue
        by_dlv.setdefault((dlv, trk), []).append((ono, parts[1], parts[2]))
    send_dt = datetime.now().strftime('%Y%m%d%H%M')
    for (dlv, trk), lst in by_dlv.items():
        bad = None
        for ono, ord_no, seq in lst:                 # 발주확인(이미 됐으면 오류여도 계속)
            try:
                c, m = _st11_result(_st11_get(
                    api_key, f'/ordservices/reqpackaging/{ord_no}/{seq}/N/null/{dlv}'))
                log(f'11번가 발주확인 {ono}: {c} {m}')
            except Exception as e:
                bad = f'발주확인 오류: {e}'
        try:
            c, m = _st11_result(_st11_get(
                api_key, f'/ordservices/reqdelivery/{send_dt}/01/{code}/{trk}/{dlv}'))
        except Exception as e:
            c, m = 'ERR', str(e)
        ok = c in ('0', '00', '000')
        for ono, _, _ in lst:
            if ok:
                res['success'] += 1
                res['success_order_ids'].append(ono)
            else:
                _fail(res, ono, f'발송처리 실패({c}): {m}' + (f' / {bad}' if bad else ''))
        log(f'11번가 발송 {dlv}: {c} {m}')
    return res, None


def market_keys(settings):
    """설정 → (11번가 키 | None, (ESM 마스터, Secret, G마켓ID, 옥션ID) | None)."""
    s = settings or {}
    st = (s.get('st11_api_key') or '').strip() or None
    esm = tuple((s.get(k) or '').strip() for k in
                ('esm_master_id', 'esm_api_key', 'esm_gmarket_id', 'esm_auction_id'))
    return st, (esm if esm[0] and esm[1] and (esm[2] or esm[3]) else None)


def ship_market(username, items, courier, log=lambda m: None):
    """한 사용자의 11번가·G마켓·옥션 주문을 그 사람 키로 발송처리.

    items: [{'order_no', 'tracking_no'}] — 다른 채널 번호는 무시한다.
    반환: (res, errors) — res는 네이버·쿠팡 발송 결과와 같은 모양
    {'success','fail','fail_items','success_order_ids'}."""
    from db import get_all_settings, get_user_db
    st_key, esm = market_keys(get_all_settings(username) or {})
    st_items = [i for i in items if platform_of(i.get('order_no')) == 'st11']
    esm_items = [i for i in items if platform_of(i.get('order_no')) in ('gmarket', 'auction')]
    total, errs = _res(), []

    def _merge(r):
        for k in ('success', 'fail'):
            total[k] += r[k]
        total['fail_items'] += r['fail_items']
        total['success_order_ids'] += r['success_order_ids']

    if st_items:
        if not st_key:
            errs.append(f'11번가 키 없음 — {len(st_items)}건 못 보냄')
        else:
            dlv = {}
            try:
                conn = get_user_db(username)
                nos = [i['order_no'] for i in st_items]
                for o, rj in conn.execute(
                        "SELECT order_no, raw_json FROM order_history WHERE order_no IN (%s)"
                        % ','.join('?' * len(nos)), nos):
                    try:
                        dlv[o] = str(json.loads(rj or '{}').get('배송비 묶음번호') or '')
                    except ValueError:
                        pass
                conn.close()
            except Exception:
                pass
            r, e = st11_ship(st_key, st_items, courier, dlv, log)
            _merge(r)
            if e:
                errs.append(f'11번가: {e}')
    if esm_items:
        if not esm:
            errs.append(f'G마켓·옥션 키 없음 — {len(esm_items)}건 못 보냄')
        else:
            r, e = esm_ship(*esm, esm_items, courier, log)
            _merge(r)
            if e:
                errs.append(f'G마켓·옥션: {e}')
    return total, errs
