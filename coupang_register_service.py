"""🟠 쿠팡 상품 등록 — 상품등록 › 사진 등록에서 '쿠팡에도 등록'을 켜면 네이버 등록 뒤에 부른다.

흐름: 카테고리 추천(쿠팡 공식) → 카테고리 메타(고시정보·필수 속성) → 본문 조립(build_body) → 상품 생성.
- 사진·상세 HTML은 네이버에 올린 것을 그대로 쓴다(쿠팡이 주소에서 가져간다).
- 기본은 임시저장(requested=False): Wing에서 확인하고 승인요청한다. 설정에서 바로 승인요청으로 바꿀 수 있다.
- 쿠팡이 실패해도 네이버 등록은 그대로다(호출하는 쪽이 경고로만 보여 준다).

설정(사용자 app 설정, JSON 'coupang_reg_preset'):
  vendor_user_id(Wing 로그인 ID) · outbound_code(출고지) · return_code(반품지) ·
  ship_days(기준출고일) · request_approval(바로 승인요청) · return_charge(반품배송비)
"""
import json
import re
from datetime import datetime

import coupang_api

PRESET_KEY = 'coupang_reg_preset'
DEFAULTS = {'vendor_user_id': '', 'outbound_code': '', 'return_code': '', 'ship_days': 2,
            'request_approval': False, 'return_charge': 0}


def _keys(s):
    return (str(s.get('coupang_access_key') or '').strip(), str(s.get('coupang_secret_key') or '').strip(),
            str(s.get('coupang_vendor_id') or '').strip())


def preset(s):
    try:
        p = json.loads(s.get(PRESET_KEY) or '{}')
    except Exception:
        p = {}
    out = dict(DEFAULTS)
    out.update({k: p[k] for k in DEFAULTS if k in p and p[k] not in (None,)})
    out['ship_days'] = max(1, min(20, int(out.get('ship_days') or 2)))
    out['return_charge'] = max(0, int(out.get('return_charge') or 0))
    out['request_approval'] = bool(out.get('request_approval'))
    return out


def save_preset(username, val):
    from db_products import get_all_settings, set_setting
    cur = preset(get_all_settings(username) or {})
    cur.update({k: v for k, v in (val or {}).items() if k in DEFAULTS})
    p = preset({PRESET_KEY: json.dumps(cur)})
    set_setting(username, PRESET_KEY, json.dumps(p, ensure_ascii=False))
    return p


def setup(username):
    """화면용: 연결 여부·저장된 설정·출고지/반품지 목록(쿠팡에서 바로 조회). 키 값은 내보내지 않는다."""
    from db_products import get_all_settings
    s = get_all_settings(username) or {}
    ak, sk, vid = _keys(s)
    out = {'connected': bool(ak and sk and vid), 'preset': preset(s), 'outbound': [], 'returns': [], 'errors': []}
    if not out['connected']:
        return out
    ob, e1 = coupang_api.outbound_places(ak, sk)
    rc, e2 = coupang_api.return_centers(ak, sk, vid)
    out['outbound'], out['returns'] = ob, rc
    out['errors'] = [x for x in [e1 and f'출고지 조회: {e1}', e2 and f'반품지 조회: {e2}'] if x]
    return out


# ── 본문 조립 (순수 함수 — 로컬 시험 대상) ───────────────────────────────
_VOL = re.compile(r'(\d+(?:\.\d+)?)\s*(kg|g|ml|mL|l|L|개입|개|매|팩|병|캔|봉|포)')


def _attr_value(a, volume, qty_unit='개'):
    """필수 속성 하나에 넣을 값 — 아는 것만(수량·용량·중량). 모르면 None."""
    n = str(a.get('attributeTypeName') or '')
    units = [str(u) for u in (a.get('usableUnits') or [])]
    basic = str(a.get('basicUnit') or '')
    if '수량' in n:
        u = basic if basic and basic != '없음' else qty_unit
        return f'1{u}'
    m = _VOL.search(volume or '')
    if m and any(k in n for k in ('용량', '중량', '무게')):
        v, u = m.group(1), m.group(2)
        cand = [u, u.lower(), u.upper()]
        ok = next((x for x in cand if x in units), None) if units else u
        return f'{v}{ok}' if ok else None
    return None


def build_attributes(meta, volume):
    """메타의 필수(MANDATORY)·구매옵션(EXPOSED) 속성 → (attributes, 못 채운 필수 이름)."""
    out, missing = [], []
    for a in (meta or {}).get('attributes') or []:
        req = a.get('required') == 'MANDATORY'
        exposed = a.get('exposed') == 'EXPOSED'
        if not (req or exposed):
            continue
        v = _attr_value(a, volume)
        if v:
            item = {'attributeTypeName': a['attributeTypeName'], 'attributeValueName': v}
            if not exposed:
                item['exposed'] = 'NONE'
            out.append(item)
        elif req:
            missing.append(str(a.get('attributeTypeName')))
    return out, missing


def build_notices(meta, spec_rows=None, phone='', name=''):
    """고시정보: 메타의 첫 고시 분류(기타 재화는 마지막 수단)의 필수 칸 — 표시사항에 있으면 그 값, 없으면 '상세페이지 참조'."""
    cats = (meta or {}).get('noticeCategories') or []
    if not cats:
        return []
    cat = next((c for c in cats if c.get('noticeCategoryName') != '기타 재화'), cats[0])
    rows = {str(k).strip(): str(v).strip() for k, v in (spec_rows or []) if str(k).strip() and str(v).strip()}

    def find(detail):
        for k, v in rows.items():
            if k and (k in detail or detail.split('(')[0].strip() in k):
                return v[:200]
        if '전화' in detail and phone:
            return phone
        if name and ('제품명' in detail or '품명' in detail):
            return name[:200]
        return '상세페이지 참조'
    return [{'noticeCategoryName': cat['noticeCategoryName'], 'noticeCategoryDetailName': d['noticeCategoryDetailName'],
             'content': find(d['noticeCategoryDetailName'])}
            for d in cat.get('noticeCategoryDetailNames') or [] if d.get('required') == 'MANDATORY']


def build_body(f, vendor_id, p, rc, meta, category_code, images, detail_html):
    """f: 화면 값(name, sale_price, brand, manufacturer, barcode, costco_no, model_name, volume,
    spec_rows, tags, customer_ship, delivery(네이버 배송 설정)). p: preset. rc: 반품지 dict.
    반환 (body, 경고 목록)."""
    warn = []
    name = str(f.get('name') or '').strip()[:100]
    sale = int(f.get('sale_price') or 0)
    sale = (sale // 10) * 10                            # 쿠팡 가격은 10원 단위
    dlv = f.get('delivery') or {}
    cship = int(f.get('customer_ship') or 0)
    attrs, miss = build_attributes(meta, f.get('volume') or '')
    if miss:
        warn.append('필수 속성을 못 채움: ' + ', '.join(miss) + ' (Wing에서 입력)')
    bc = ''.join(ch for ch in str(f.get('barcode') or '') if ch.isdigit())
    good_bc = len(bc) in (8, 12, 13, 14)
    imgs = [{'imageOrder': i, 'imageType': 'REPRESENTATION' if i == 0 else 'DETAIL', 'vendorPath': u}
            for i, u in enumerate(images[:10])]
    certs = [{'certificationType': 'NOT_REQUIRED', 'certificationCode': ''}]
    item = {
        'itemName': (str(f.get('volume') or '').strip() or '단품')[:150],
        'originalPrice': sale, 'salePrice': sale,
        'maximumBuyCount': 999, 'maximumBuyForPerson': 0, 'maximumBuyForPersonPeriod': 1,
        'outboundShippingTimeDay': int(p.get('ship_days') or 2),
        'unitCount': 1, 'adultOnly': 'EVERYONE', 'taxType': 'TAX',
        'parallelImported': 'NOT_PARALLEL_IMPORTED', 'overseasPurchased': 'NOT_OVERSEAS_PURCHASED',
        'pccNeeded': False,
        'externalVendorSku': str(f.get('costco_no') or '')[:50],
        'barcode': bc if good_bc else '', 'emptyBarcode': not good_bc,
        'emptyBarcodeReason': '' if good_bc else '상품확인불가_바코드없음사유',
        'modelNo': str(f.get('model_name') or f.get('costco_no') or '')[:50],
        'certifications': certs,
        'searchTags': [str(t.get('text') if isinstance(t, dict) else t)[:20] for t in (f.get('tags') or [])][:20],
        'images': imgs,
        'notices': build_notices(meta, f.get('spec_rows'), rc.get('phone') or '', name),
        'attributes': attrs,
        'contents': [{'contentsType': 'TEXT', 'contentDetails': [{'content': detail_html, 'detailType': 'TEXT'}]}],
        'offerCondition': 'NEW', 'offerDescription': '',
    }
    ret_charge = int(p.get('return_charge') or dlv.get('return_fee') or 0)
    body = {
        'displayCategoryCode': int(category_code),
        'sellerProductName': name, 'displayProductName': name,
        'vendorId': vendor_id,
        'saleStartedAt': datetime.now().strftime('%Y-%m-%dT%H:%M:%S'), 'saleEndedAt': '2099-01-01T23:59:59',
        'brand': str(f.get('brand') or '').strip() or '기타',
        'generalProductName': name,
        'deliveryMethod': 'SEQUENCIAL',
        'deliveryCompanyCode': str(dlv.get('company') or 'CJGLS'),
        'deliveryChargeType': 'NOT_FREE' if cship > 0 else 'FREE',
        'deliveryCharge': cship if cship > 0 else 0,
        'freeShipOverAmount': 0,
        'deliveryChargeOnReturn': ret_charge,
        'remoteAreaDeliverable': 'N', 'unionDeliveryType': 'UNION_DELIVERY',
        'returnCenterCode': rc.get('code', ''), 'returnChargeName': rc.get('name', ''),
        'companyContactNumber': rc.get('phone', ''), 'returnZipCode': rc.get('zip', ''),
        'returnAddress': rc.get('address', ''), 'returnAddressDetail': rc.get('detail', ''),
        'returnCharge': ret_charge,
        'outboundShippingPlaceCode': int(p['outbound_code']) if str(p.get('outbound_code') or '').isdigit() else p.get('outbound_code'),
        'vendorUserId': p.get('vendor_user_id', ''),
        'requested': bool(p.get('request_approval')),
        'items': [item],
    }
    if not good_bc and not item['modelNo']:
        warn.append('바코드·모델번호가 모두 없음 — 쿠팡이 거절할 수 있음')
    return body, warn


# ── 등록 ────────────────────────────────────────────────────────────────
def register(username, f, images, detail_html, log=None):
    """반환 {ok, product_id, category, requested, warnings} 또는 {ok: False, error, warnings}. 예외를 내지 않는다."""
    log = log or (lambda m: None)
    from db_products import get_all_settings
    s = get_all_settings(username) or {}
    ak, sk, vid = _keys(s)
    if not (ak and sk and vid):
        return {'ok': False, 'error': '쿠팡 API 키(액세스·시크릿·업체코드)가 없습니다', 'warnings': []}
    p = preset(s)
    if not (p['vendor_user_id'] and p['outbound_code'] and p['return_code']):
        return {'ok': False, 'error': '쿠팡 등록 설정(Wing ID·출고지·반품지)을 먼저 저장하세요', 'warnings': []}
    if not images:
        return {'ok': False, 'error': '사진 주소가 없습니다', 'warnings': []}
    log('쿠팡: 카테고리 찾는 중…')
    code, cname, err = coupang_api.predict_category(ak, sk, f.get('name') or '', f.get('brand') or '')
    if not code:
        return {'ok': False, 'error': err, 'warnings': []}
    meta, err = coupang_api.category_meta(ak, sk, code)
    if not meta:
        return {'ok': False, 'error': f'카테고리 정보 조회 실패: {err}', 'category': cname, 'warnings': []}
    rcs, err = coupang_api.return_centers(ak, sk, vid)
    rc = next((r for r in rcs if r['code'] == str(p['return_code'])), None)
    if not rc:
        return {'ok': False, 'error': f'저장된 반품지({p["return_code"]})를 쿠팡에서 찾지 못했습니다 {err or ""}'.strip(),
                'warnings': []}
    body, warn = build_body(f, vid, p, rc, meta, code, images, detail_html)
    log('쿠팡: 상품 등록 중…')
    pid, err = coupang_api.create_product(ak, sk, body)
    if not pid:
        return {'ok': False, 'error': err, 'category': cname, 'warnings': warn}
    return {'ok': True, 'product_id': pid, 'category': cname, 'requested': body['requested'], 'warnings': warn}
