"""쿠팡 Wing Open API 클라이언트.

인증: HMAC-SHA256 (CEA 방식)
주요 기능:
  - get_orders()       : 주문 목록 조회 (날짜 범위 + 상태 필터)
  - get_order_detail() : 개별 주문 상세
"""
import hmac
import hashlib
import time
import json
import requests
from datetime import datetime, timezone, timedelta


BASE_URL = "https://api-gateway.coupang.com"


# ── 인증 헬퍼 ──────────────────────────────────────────────────────────────

def _utc_datetime_str():
    """쿠팡 서명용 UTC datetime 문자열: YYMMDD'T'HHmmss'Z'"""
    now = datetime.now(timezone.utc)
    return now.strftime("%y%m%dT%H%M%SZ")


def _make_signature(secret_key: str, method: str, path: str,
                    query: str, dt_str: str) -> str:
    """HMAC-SHA256 서명 생성. (Coupang Wing: dt+method+path+query 순 단순 연결)"""
    message = dt_str + method + path + query
    return hmac.new(
        secret_key.encode("utf-8"),
        message.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def _auth_header(access_key: str, secret_key: str,
                 method: str, path: str, query: str = "") -> dict:
    """Authorization 헤더 딕셔너리 반환."""
    dt_str = _utc_datetime_str()
    sig = _make_signature(secret_key, method, path, query, dt_str)
    return {
        "Authorization": (
            f"CEA algorithm=HmacSHA256, access-key={access_key}, "
            f"signed-date={dt_str}, signature={sig}"
        ),
        "Content-Type": "application/json;charset=UTF-8",
        "X-MARKET": "KR",   # 일부 계정은 필수(없으면 400 BAD_REQUEST) — 한국 마켓 고정
    }


# ── 주문 조회 ──────────────────────────────────────────────────────────────

#: 쿠팡 판매수수료율(%). 정산예정금액 = 판매금액 × (1 − 이 값/100).
#  쿠팡 주문 API는 정산예정금액을 주지 않아 이 비율로 산정한다.
COUPANG_COMMISSION_RATE = 12.0


def get_orders(access_key: str, secret_key: str, vendor_id: str,
               status: str = "ACCEPT",
               days_back: int = 2,
               date_from: str = None,
               date_to: str = None):
    """쿠팡 주문 목록 조회.

    Args:
        status: ACCEPT(결제완료) | INSTRUCT(발주확인) | DEPARTURE(출고완료)
                DELIVERING(배송중) | FINAL_DELIVERY(배송완료)
                ALL → ACCEPT + INSTRUCT 두 번 호출
        days_back: date_from/to 미지정 시 최근 N일
        date_from / date_to: "yyyy-MM-dd" 형식 (우선 사용)

    Returns:
        (rows, error_msg)
        rows: [{'상품주문번호', '수취인명', '상품명', '옵션정보',
                '수량', '최종 상품별 총 주문금액', '배송비 합계',
                '제주/도서 추가배송비', '정산예정금액', '주문상태'}, ...]
    """
    if not (access_key and secret_key and vendor_id):
        return [], "쿠팡 API 키(Access Key / Secret Key / Vendor ID)를 설정에서 먼저 입력해주세요."

    today = datetime.now().strftime("%Y-%m-%d")
    d_to = date_to or today

    if date_from:
        # 수동 조회: 사용자 지정 날짜 기준, ACCEPT/INSTRUCT/DEPARTURE는 30일 연장 적용
        d_from_normal = date_from
        d_from_long   = (datetime.now() - timedelta(days=30)).strftime("%Y-%m-%d")
    else:
        # 자동 조회: 전체 상태 30일 기준
        d_from_normal = (datetime.now() - timedelta(days=days_back)).strftime("%Y-%m-%d")
        d_from_long   = (datetime.now() - timedelta(days=max(days_back, 30))).strftime("%Y-%m-%d")

    if status == "ALL":
        statuses = ["ACCEPT", "INSTRUCT", "DEPARTURE"]
    else:
        statuses = [status]

    all_pairs  = []   # [(unified_row, excel_row), ...]
    all_errors = []
    per_status = {}  # 진단 정보: {status: {"count", "error", "from", "to", "debug"}}
    for st in statuses:
        _d_from = d_from_long if st in ("ACCEPT", "INSTRUCT", "DEPARTURE") else d_from_normal
        rows, coupang_rows, err, debug_info = _fetch_orders_for_status(
            access_key, secret_key, vendor_id, st, _d_from, d_to
        )
        per_status[st] = {"count": len(rows), "error": err,
                          "from": _d_from, "to": d_to, "debug": debug_info}
        if err:
            all_errors.append(f"{st}: {err}")
        else:
            all_pairs.extend(zip(rows, coupang_rows))

    if not all_pairs and all_errors:
        return [], " | ".join(all_errors), per_status, []

    # 중복 제거 (상품주문번호 기준) — unified/excel 동시 처리
    seen = set()
    deduped = []
    deduped_coupang = []
    for u, c in all_pairs:
        key = u["상품주문번호"]
        if key not in seen:
            seen.add(key)
            deduped.append(u)
            deduped_coupang.append(c)

    # 번호 재정렬 (중복 제거 후 연속 번호 보장)
    for i, c in enumerate(deduped_coupang):
        c["번호"] = i + 1

    return deduped, None, per_status, deduped_coupang


def _fetch_orders_for_status(access_key, secret_key, vendor_id,
                              status, d_from, d_to):
    """단일 상태 주문 목록 페이지네이션 조회.
    Returns: (unified_rows, coupang_excel_rows, error_or_None, first_page_debug_or_None)
    """
    path = f"/v2/providers/openapi/apis/api/v4/vendors/{vendor_id}/ordersheets"
    rows = []
    coupang_rows = []
    next_token = None
    _first_debug = None

    while True:
        params = {
            "createdAtFrom": d_from,
            "createdAtTo":   d_to,
            "status":        status,
            "maxPerPage":    50,
        }
        if next_token:
            params["nextToken"] = next_token

        # PreparedRequest로 실제 전송 URL을 먼저 확정하고, 그 query로 서명
        from urllib.parse import urlparse
        _prep = requests.Request("GET", BASE_URL + path, params=params).prepare()
        _parsed = urlparse(_prep.url)
        query = _parsed.query  # requests가 정규화한 실제 query string
        headers = _auth_header(access_key, secret_key, "GET", path, query)

        try:
            resp = requests.get(_prep.url, headers=headers, timeout=30)
        except requests.exceptions.RequestException as e:
            return [], f"네트워크 오류: {e}", _first_debug

        if resp.status_code != 200:
            try:
                body = resp.json()
                msg = body.get("message") or body.get("errorMessage") or resp.text[:400]
            except Exception:
                msg = resp.text[:400]
            return [], [], f"API 오류 [{resp.status_code}]: {msg}", _first_debug

        body = resp.json()

        # 첫 응답 진단 정보 수집 (디버그용)
        if _first_debug is None:
            _data_sample = body.get("data")
            _first_order = (_data_sample[0] if isinstance(_data_sample, list) and _data_sample else {})
            _first_debug = {
                "code": body.get("code"),
                "message": body.get("message"),
                "data_type": type(_data_sample).__name__,
                "data_count": len(_data_sample) if isinstance(_data_sample, list) else "not-list",
                "first_order_keys": list(_first_order.keys()) if _first_order else [],
                "items_field": ("items" if "items" in _first_order
                                else "orderItems" if "orderItems" in _first_order
                                else "없음"),
                "raw_snippet": str(body)[:600],
            }

        if str(body.get("code", "")) != "200":
            return [], [], f"쿠팡 응답 오류: {body.get('message', body)}", _first_debug

        data = body.get("data") or []
        for order in data:
            seq = len(rows) + 1
            unified, excel = _parse_order_and_excel(order, seq)
            rows.extend(unified)
            coupang_rows.extend(excel)

        next_token = body.get("nextToken")
        if not next_token or not data:
            break

    return rows, coupang_rows, None, _first_debug


# 쿠팡 배송준비 리스트 엑셀 컬럼 순서 (Wing 어드민 다운로드 형식과 동일)
_COUPANG_EXCEL_COLS = [
    "번호", "묶음배송번호", "주문번호", "택배사", "운송장번호",
    "분리배송 Y/N", "분리배송 출고예정일", "주문시 출고예정일", "출고일(발송일)", "주문일",
    "등록상품명", "등록옵션명", "노출상품명(옵션명)", "노출상품ID", "옵션ID",
    "최초등록등록상품명/옵션명", "업체상품코드", "바코드",
    "결제액", "배송비구분", "배송비", "도서산간 추가배송비", "구매수(수량)", " ",
    "구매자", "구매자전화번호", "수취인이름", "수취인전화번호", "우편번호", "수취인 주소",
    "배송메세지", "상품별 추가메시지", "주문자 추가메시지", "배송완료일", "구매확정일자",
    "개인통관번호(PCCC)", "통관용수취인전화번호", "기타", "결제위치", "배송유형",
]


def _parse_order_and_excel(order: dict, seq_no: int) -> tuple:
    """주문 1건 → (unified_rows, coupang_excel_rows) 병렬 반환."""
    receiver  = order.get("receiver") or {}
    orderer   = order.get("orderer") or {}
    recv_name = receiver.get("name") or orderer.get("name") or "-"
    status    = order.get("status", "")
    order_ship = int(order.get("shippingPrice") or 0)

    items = (order.get("items")
             or order.get("orderItems")
             or order.get("orderItem")
             or [])

    # 주소 조합
    addr1     = receiver.get("addr1") or receiver.get("addr", "") or ""
    addr2     = receiver.get("addr2") or ""
    full_addr = (addr1 + (" " + addr2 if addr2 else "")).strip()

    # 전화번호 (안전번호 우선)
    recv_phone  = receiver.get("safeNumber") or receiver.get("phoneNumber") or ""
    buyer_phone = orderer.get("safeNumber") or orderer.get("phoneNumber") or ""

    # 주문일 포맷 (ISO → 공백 구분)
    ordered_at = order.get("orderedAt") or order.get("createdAt") or ""
    if ordered_at and "T" in str(ordered_at):
        ordered_at = str(ordered_at).replace("T", " ").rstrip("Z").strip()

    # 묶음배송번호 = shipmentBoxId (Wing 송장 일괄등록의 매칭 키).
    #   orderId로 채우면 Wing이 배송건을 찾지 못해 '택배사 등록 실패'가 된다.
    bundle_id = (order.get("shipmentBoxId")
                 or order.get("bundleShippingOrderId")
                 or order.get("shippingOrderId")
                 or order.get("orderId")
                 or "")

    unified_rows = []
    excel_rows   = []

    for item in items:
        # 취소 아이템 제외: ordersheets orderItems는 cancelType이 아니라
        #   canceled(bool) / cancelCount(int)로 취소를 표현한다.
        if item.get("canceled") is True:
            continue
        _cancel = str(item.get("cancelType") or "").strip().upper()
        if _cancel and _cancel != "NONE":
            continue

        # 옵션 주문수량: 쿠팡 응답 필드명은 shippingCount다.
        #   quantity 키는 응답에 없어 항상 None → 예전엔 수량이 무조건 1로 들어갔다.
        qty = int(item.get("shippingCount")
                  or item.get("quantity")
                  or item.get("orderCount")
                  or 0) or 1
        # 부분취소 수량이 shippingCount에 남아있는 응답 보정
        _qty_ordered = qty                       # orderPrice가 대응하는 원래 수량
        _cancel_cnt  = int(item.get("cancelCount") or 0)
        if _cancel_cnt > 0:
            if _cancel_cnt >= qty:
                continue                         # 전량 취소
            qty -= _cancel_cnt

        # 단가/합계: salesPrice=개당 판매단가, orderPrice=주문금액(단가×수량).
        #   계정/응답에 따라 orderPrice에 단가만 오는 경우가 있어 방어적으로 보정한다.
        unit_sales  = int(item.get("salesPrice") or 0)
        total_price = int(item.get("orderPrice") or 0)
        if unit_sales > 0:
            unit_price = unit_sales
        elif total_price > 0:
            # salesPrice가 없으면 orderPrice ÷ 원래수량으로 단가 역산
            unit_price = int(round(total_price / _qty_ordered)) if _qty_ordered else total_price
        else:
            unit_price = 0
        # 합계는 항상 (단가 × 실배송수량)으로 통일 — orderPrice에 단가만 오는 응답/부분취소 모두 대응
        total_price = unit_price * qty

        # 쿠팡은 주문 API에 실제 정산예정금액을 주지 않는다
        # (shippingCountPriceWithCommission은 배송비 관련 값이라 판매가와 무관한 숫자가 찍힘).
        # → 판매금액에서 수수료율(기본 12%)을 공제해 정산금액으로 산정한다.
        settlement = int(round(total_price * (1 - COUPANG_COMMISSION_RATE / 100.0)))
        # 배송비는 주문당 1회만 — idx가 아니라 '실제로 담긴 첫 행' 기준
        #   (첫 아이템이 취소건이면 idx==0 행이 사라져 배송비가 통째로 누락됐다)
        ship_fee   = order_ship if not unified_rows else 0

        item_name   = item.get("vendorItemName") or ""
        option_name = item.get("vendorOptionName") or item.get("optionName") or ""
        exposed_nm  = f"{item_name} ({option_name})" if option_name else item_name

        # 쿠팡 아이템 식별자: orderItemId가 없으면(대부분 None) vendorItemId 사용.
        #   발송처리(dispatch_orders) 상품주문번호 형식 orderId-itemId 에 쓰임. None 방지.
        _item_id = (str(item.get("orderItemId") or "").strip()
                    or str(item.get("vendorItemId") or "").strip())
        unified_rows.append({
            "상품주문번호": f"{order.get('orderId')}-{_item_id}",
            # 상품번호를 안 담아서 쿠팡 주문은 product_no가 통째로 비어 있었다.
            # 번호 브리지가 아예 못 걸려 영수증 정산이 이름 유사도에만 의존했다.
            # (clglobal0919는 8/20 이후 586건 중 580건이 번호 없음)
            "상품번호":     _item_id,
            "수취인명":     recv_name,
            # 고객 안내 문자용. '수취인연락처1'로 담으면 raw_json이 새로 기록돼
            # 송장 엑셀 출력이 달라지므로 다른 이름을 쓴다(order_contacts에만 저장).
            "고객연락처":   recv_phone,
            "출고예정일":   str(order.get("shippingDueDate") or item.get("plannedShippingDate")
                                or item.get("estimatedShippingDate") or "")[:10],
            "상품명":       item_name,
            "옵션정보":     item.get("externalVendorSkuCode") or "",
            "수량":         qty,
            "상품가격":     unit_price,   # 판매단가(salesPrice) — 네이버 unitPrice와 동일 의미
            "최종 상품별 총 주문금액": total_price,
            "배송비 합계":  ship_fee,
            "제주/도서 추가배송비": 0,
            "정산예정금액": settlement,
            "주문상태":     status,
            "플랫폼":       "쿠팡",
        })
        excel_rows.append({
            "번호":                    seq_no + len(excel_rows),
            "묶음배송번호":             bundle_id,
            "주문번호":                 order.get("orderId") or "",
            "택배사":                   "",
            "운송장번호":               "",
            "분리배송 Y/N":             "분리배송불가",
            "분리배송 출고예정일":       "",
            "주문시 출고예정일":         order.get("shippingDueDate") or "",
            "출고일(발송일)":           "",
            "주문일":                   ordered_at,
            "등록상품명":               item_name,
            "등록옵션명":               option_name,
            "노출상품명(옵션명)":        exposed_nm,
            "노출상품ID":               item.get("productId") or item.get("vendorId") or "",
            "옵션ID":                   item.get("vendorItemId") or item.get("orderItemId") or "",
            "최초등록등록상품명/옵션명": f"{item_name},{option_name}",
            "업체상품코드":              item.get("externalVendorSkuCode") or "",
            "바코드":                   item.get("barcode") or "",
            "결제액":                   total_price,
            "배송비구분":               "무료" if ship_fee == 0 else "유료",
            "배송비":                   ship_fee,
            "도서산간 추가배송비":       0,
            "구매수(수량)":             qty,
            " ":                       "",
            "구매자":                   orderer.get("name") or "",
            "구매자전화번호":           buyer_phone,
            "수취인이름":               recv_name,
            "수취인전화번호":           recv_phone,
            "우편번호":                 receiver.get("postCode") or receiver.get("zipCode") or "",
            "수취인 주소":              full_addr,
            "배송메세지":               receiver.get("message") or "",
            "상품별 추가메시지":         item.get("additionalMessage") or "",
            "주문자 추가메시지":         order.get("ordererMessage") or "",
            "배송완료일":               "",
            "구매확정일자":             "",
            "개인통관번호(PCCC)":       item.get("personalCustomsClearanceCode") or "",
            "통관용수취인전화번호":      "",
            "기타":                     "",
            "결제위치":                 order.get("deviceType") or order.get("ordererDeviceName") or "",
            "배송유형":                 "판매자 배송",
        })

    return unified_rows, excel_rows


def _parse_order(order: dict) -> list:
    """하위호환용 래퍼."""
    unified, _ = _parse_order_and_excel(order, 1)
    return unified


# ── 일괄 발송처리 ──────────────────────────────────────────────────────────

def _fetch_shipmentbox_map(access_key, secret_key, vendor_id, days=31):
    """최근 발송대상(상품준비중/결제완료) 주문에서 {orderId(str): shipmentBoxId} 매핑.
    송장업로드 API가 shipmentBoxId를 요구하므로 orderId로 역참조하기 위함."""
    from urllib.parse import urlparse
    d_to = datetime.now().strftime("%Y-%m-%d")
    d_from = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")
    m = {}
    for status in ("ACCEPT", "INSTRUCT"):
        next_token = None
        for _ in range(40):   # 페이지 상한(안전)
            path = f"/v2/providers/openapi/apis/api/v4/vendors/{vendor_id}/ordersheets"
            params = {"createdAtFrom": d_from, "createdAtTo": d_to,
                      "status": status, "maxPerPage": 50}
            if next_token:
                params["nextToken"] = next_token
            prep = requests.Request("GET", BASE_URL + path, params=params).prepare()
            q = urlparse(prep.url).query
            h = _auth_header(access_key, secret_key, "GET", path, q)
            try:
                r = requests.get(prep.url, headers=h, timeout=30)
                b = r.json() if r.content else {}
            except Exception:
                break
            for o in (b.get("data") or []):
                oid = str(o.get("orderId") or "")
                sb = o.get("shipmentBoxId")
                if oid and sb:
                    m[oid] = sb
            next_token = b.get("nextToken")
            if not next_token:
                break
    return m


def dispatch_orders(access_key: str, secret_key: str, vendor_id: str, ship_data: list):
    """쿠팡 Wing 일괄 발송처리.

    ship_data 항목 형식:
        {"productOrderId": "orderId-orderItemId", "courierCode": "CJ대한통운", "trackingNumber": "1234567890"}

    productOrderId는 {orderId}-{orderItemId} 형식으로, 쿠팡 주문 조회 시 생성되는
    상품주문번호를 그대로 사용하면 됩니다.

    Returns:
        ({"success": N, "fail": N, "fail_details": [...], "sent_count": N}, error_msg)
    """
    # 쿠팡 실제 수용 코드로 검증됨(2026-07): CJGLS/HANJIN/HDEXP/EPOST/KGB/KDEXP/DAESIN.
    #   (CJ_LOGISTICS·LOTTE·LOGEN·ILOGEN은 쿠팡에서 미지원)
    COURIER_MAP = {
        "CJ대한통운": "CJGLS", "CJGLS": "CJGLS", "CJ": "CJGLS", "CJ_LOGISTICS": "CJGLS",
        "한진택배":   "HANJIN", "HANJIN": "HANJIN",
        "롯데택배":   "HDEXP", "LOTTE": "HDEXP", "HDEXP": "HDEXP", "HYUNDAI": "HDEXP",
        "우체국택배": "EPOST", "EPOST": "EPOST",
        "로젠택배":   "KGB", "LOGEN": "KGB", "ILOGEN": "KGB", "KGB": "KGB",
        "경동택배":   "KDEXP", "KDEXP": "KDEXP",
        "대신택배":   "DAESIN", "DAESIN": "DAESIN",
    }

    total_success = 0
    total_fail = 0
    fail_details = []
    fail_items = []   # 구조화 실패 목록 (화면 표·엑셀용)
    success_order_ids = []

    # 송장업로드 API(orders/invoices)는 shipmentBoxId·orderId·vendorItemId를 요구.
    #   상품주문번호 = orderId-vendorItemId → orderId로 shipmentBoxId 역참조.
    box_map = _fetch_shipmentbox_map(access_key, secret_key, vendor_id)

    dtos = []          # 전송할 orderSheetInvoiceApplyDtos
    dto_poids = []     # dtos와 동일 순서의 상품주문번호(결과 매핑용)
    dto_boxes = []     # dtos와 동일 순서의 shipmentBoxId
    for item in ship_data:
        poid = str(item.get("productOrderId", "")).strip()
        tracking = str(item.get("trackingNumber", "")).replace("-", "").strip()
        input_courier = str(item.get("courierCode", "")).strip()
        courier_code = COURIER_MAP.get(input_courier, input_courier)

        if "-" not in poid:
            total_fail += 1
            fail_details.append(f"[건너뜀] {poid}: 상품주문번호 형식(주문번호-아이템번호)을 확인하세요.")
            fail_items.append({"상품주문번호": str(poid), "구분": "건너뜀",
                               "사유": "상품주문번호 형식(주문번호-아이템번호) 확인 필요"})
            continue
        order_id, vendor_item_id = poid.split("-", 1)
        box_id = box_map.get(str(order_id).strip())
        if not box_id:
            total_fail += 1
            fail_details.append(f"[실패] {poid}: 발송 가능한 주문(상품준비중)을 찾지 못했습니다 "
                                "(이미 발송됐거나 조회 범위 밖).")
            continue
        try:
            dtos.append({
                "shipmentBoxId": int(box_id),
                "orderId": int(order_id),
                "vendorItemId": int(vendor_item_id),
                "deliveryCompanyCode": courier_code,
                "invoiceNumber": str(tracking),
                "splitShipping": False,
                "preSplitShipped": False,
                "estimatedShippingDate": "",
            })
            dto_poids.append(poid)
            dto_boxes.append(str(box_id))
        except (TypeError, ValueError) as e:
            total_fail += 1
            fail_details.append(f"[실패] {poid}: 번호 변환 오류 {e}")
            fail_items.append({"상품주문번호": str(poid), "구분": "실패",
                               "사유": f"번호 변환 오류 {e}"})

    if dtos:
        # 송장업로드(상품준비중 → 배송): POST /orders/invoices (batch)
        path = f"/v2/providers/openapi/apis/api/v4/vendors/{vendor_id}/orders/invoices"
        headers = _auth_header(access_key, secret_key, "POST", path, "")
        req_body = {"vendorId": vendor_id, "orderSheetInvoiceApplyDtos": dtos}
        try:
            resp = requests.post(BASE_URL + path, headers=headers, json=req_body, timeout=30)
            try:
                rb = resp.json()
            except Exception:
                rb = {}
        except Exception as e:
            return {"success": total_success, "fail": total_fail + len(dtos),
                    "fail_details": fail_details + [f"[오류] 전송 실패: {e}"],
                    "sent_count": len(ship_data), "success_order_ids": success_order_ids}, None

        if resp.status_code != 200:
            _msg = (rb.get("message") if isinstance(rb, dict) else "") or resp.text[:300]
            for poid in dto_poids:
                fail_details.append(f"[실패] {poid}: [{resp.status_code}] {_msg}")
                fail_items.append({"상품주문번호": str(poid), "구분": "실패",
                                   "사유": f"[{resp.status_code}] {_msg}"})
            total_fail += len(dtos)
        else:
            # 응답 responseList(=data): shipmentBoxId별 succeed/resultMessage
            rlist = (rb.get("data") if isinstance(rb.get("data"), list) else None) \
                or rb.get("responseList") or []
            by_box = {}
            for rr in (rlist or []):
                if isinstance(rr, dict):
                    by_box[str(rr.get("shipmentBoxId"))] = rr
            for poid, box in zip(dto_poids, dto_boxes):
                rr = by_box.get(box)
                if rr is None:
                    # 개별 결과가 없으면 전체 code 200 = 성공 간주
                    if str(rb.get("code", "")) in ("200", ""):
                        total_success += 1
                        success_order_ids.append(poid)
                    else:
                        total_fail += 1
                        fail_details.append(f"[실패] {poid}: {str(rb)[:180]}")
                        fail_items.append({"상품주문번호": str(poid), "구분": "실패",
                                           "사유": str(rb)[:160]})
                    continue
                _ok = (rr.get("succeed") is True
                       or str(rr.get("resultCode", "")).upper() in ("SUCCESS", "PERMANENT_SUCCESS"))
                if _ok:
                    total_success += 1
                    success_order_ids.append(poid)
                else:
                    total_fail += 1
                    fail_details.append(f"[실패] {poid}: {rr.get('resultMessage') or rr}")
                    fail_items.append({"상품주문번호": str(poid), "구분": "실패",
                                       "사유": str(rr.get('resultMessage') or rr)[:160]})

    return {
        "success": total_success,
        "fail": total_fail,
        "fail_details": fail_details,
        "fail_items": fail_items,
        "sent_count": len(ship_data),
        "success_order_ids": success_order_ids,
    }, None


# ── 정산(매출내역) 조회 ────────────────────────────────────────────────────

def get_revenue_history(access_key: str, secret_key: str, vendor_id: str,
                        date_from: str, date_to: str):
    """쿠팡 매출/정산 내역 조회. 쿠팡 API는 '기간 1개월 미만'만 허용하므로
    범위를 27일 단위로 자동 분할해 조회·병합한다. Returns: (records, error).
    """
    from datetime import datetime as _dt, timedelta as _td
    try:
        _d0 = _dt.strptime(date_from, "%Y-%m-%d").date()
        _d1 = _dt.strptime(date_to, "%Y-%m-%d").date()
    except Exception:
        _d0 = _d1 = None
    if not _d0 or not _d1 or _d0 > _d1:
        return _fetch_revenue_chunk(access_key, secret_key, vendor_id, date_from, date_to)
    out, _cur = [], _d0
    while _cur <= _d1:
        _end = min(_cur + _td(days=26), _d1)  # 27일 구간(1개월 미만)
        recs, err = _fetch_revenue_chunk(
            access_key, secret_key, vendor_id,
            _cur.strftime("%Y-%m-%d"), _end.strftime("%Y-%m-%d"))
        if err:
            return out, err
        out.extend(recs)
        _cur = _end + _td(days=1)
    return out, None


def _fetch_revenue_chunk(access_key: str, secret_key: str, vendor_id: str,
                         date_from: str, date_to: str):
    """revenue-history 단일 구간(≤1개월) 페이지네이션 조회 — 매출인식일 기준.
    record(item 단위): order_id, vendor_item_id, product_id, product_name, sale_date,
      recognition_date, settlement_date, sale_amount, service_fee(수수료+VAT),
      settlement_amount, delivery_settlement, quantity.
    """
    from urllib.parse import urlparse
    path = "/v2/providers/openapi/apis/api/v1/revenue-history"
    out = []
    token = ""
    for _ in range(200):  # 페이지 한도(안전장치)
        params = {"vendorId": vendor_id, "recognitionDateFrom": date_from,
                  "recognitionDateTo": date_to, "maxPerPage": 50, "token": token}
        prep = requests.Request("GET", BASE_URL + path, params=params).prepare()
        query = urlparse(prep.url).query
        headers = _auth_header(access_key, secret_key, "GET", path, query)
        try:
            resp = requests.get(prep.url, headers=headers, timeout=30)
        except requests.exceptions.RequestException as e:
            return out, f"네트워크 오류: {e}"
        if resp.status_code != 200:
            return out, f"{resp.status_code}: {resp.text[:200]}"
        j = resp.json()
        data = j.get("data") or []
        for od in data:
            oid = str(od.get("orderId") or "")
            dfee = od.get("deliveryFee") or {}
            dfee_settle = int(dfee.get("settlementAmount") or 0)
            for it in (od.get("items") or []):
                out.append({
                    "order_id":           oid,
                    "vendor_item_id":     str(it.get("vendorItemId") or ""),
                    "product_id":         str(it.get("productId") or ""),
                    "product_name":       it.get("productName") or it.get("vendorItemName") or "",
                    "sale_date":          od.get("saleDate") or "",
                    "recognition_date":   od.get("recognitionDate") or "",
                    "settlement_date":    od.get("settlementDate") or "",
                    "final_settlement_date": od.get("finalSettlementDate") or "",
                    "sale_amount":        int(it.get("saleAmount") or 0),
                    "service_fee":        int(it.get("serviceFee") or 0) + int(it.get("serviceFeeVat") or 0),
                    "settlement_amount":  int(it.get("settlementAmount") or 0),
                    "delivery_settlement": dfee_settle,  # 주문당 1회만(아래에서 0 처리)
                    "quantity":           int(it.get("quantity") or 1),
                })
                dfee_settle = 0  # 배송비 정산은 주문당 1회만 반영
        token = j.get("nextToken") or ""
        if not j.get("hasNext") or not token:
            break
    return out, None


# ── 단순 API 연결 테스트 ───────────────────────────────────────────────────

def test_connection(access_key: str, secret_key: str, vendor_id: str):
    """API 키 유효성 확인. (오늘 날짜 주문 1건 조회 시도)

    Returns:
        (ok: bool, message: str)
    """
    today = datetime.now().strftime("%Y-%m-%d")
    rows, _, err, _ = _fetch_orders_for_status(
        access_key, secret_key, vendor_id, "ACCEPT", today, today
    )
    if err:
        if "[403]" in err or "[401]" in err or "IP" in err.upper():
            err += " → 쿠팡 Wing Open API 키의 IP 주소에 서버 IP 15.164.36.30 이 등록돼 있는지 확인하세요."
        return False, err
    return True, f"연결 성공 (오늘 ACCEPT 주문 {len(rows)}건 조회됨)"


# ── 상품 가격 조회/변경 (마켓플레이스 상품 API) ─────────────────────────────
#   ※ 주문/발송/정산과 별개인 '상품 관리' API. 가격 관리 기능(reprice)용.
#     아이템 식별자 = vendorItemId(옵션ID). 주문번호 'orderId-vendorItemId'에서 추출 가능.

def get_coupang_item_price(access_key: str, secret_key: str, vendor_id: str,
                           vendor_item_id) -> tuple:
    """쿠팡 아이템(옵션) 현재 판매가·재고 조회.
    GET .../marketplace/vendor-items/{vendorItemId}/inventories
    반환: (dict{salePrice:int, stock:int} | None, err)."""
    vi = str(vendor_item_id).strip()
    if not vi:
        return None, "vendorItemId 없음"
    path = f"/v2/providers/seller_api/apis/api/v1/marketplace/vendor-items/{vi}/inventories"
    headers = _auth_header(access_key, secret_key, "GET", path, "")
    try:
        resp = requests.get(BASE_URL + path, headers=headers, timeout=15)
        if resp.status_code != 200:
            try:
                _m = resp.json().get("message") or resp.text[:200]
            except Exception:
                _m = resp.text[:200]
            return None, f"[{resp.status_code}] {_m}"
        rb = resp.json()
        d = rb.get("data") if isinstance(rb, dict) else None
        d = d or {}
        return {"salePrice": int(d.get("salePrice") or 0),
                "stock": int(d.get("amountInStock") or 0)}, None
    except Exception as e:
        return None, str(e)


def update_coupang_price(access_key: str, secret_key: str, vendor_id: str,
                         vendor_item_id, new_price, force: bool = True) -> tuple:
    """쿠팡 아이템(옵션) 판매가 변경.
    PUT .../marketplace/vendor-items/{vendorItemId}/prices/{price}
    force=True → forceSalePriceUpdate=true 로 쿠팡 가격 변동률 제한 우회.
    반환: (ok: bool, err | None)."""
    vi = str(vendor_item_id).strip()
    try:
        pr = int(new_price)
    except (TypeError, ValueError):
        return False, "가격 변환 오류"
    if not vi or pr <= 0:
        return False, "vendorItemId/가격 오류"
    path = f"/v2/providers/seller_api/apis/api/v1/marketplace/vendor-items/{vi}/prices/{pr}"
    query = "forceSalePriceUpdate=true" if force else ""
    headers = _auth_header(access_key, secret_key, "PUT", path, query)
    url = BASE_URL + path + (("?" + query) if query else "")
    try:
        resp = requests.put(url, headers=headers, timeout=20)
        try:
            rb = resp.json()
        except Exception:
            rb = {}
        if resp.status_code == 200:
            code = str((rb or {}).get("code", "")).upper()
            if code in ("200", "SUCCESS", ""):
                return True, None
            return False, f"{code}: {(rb or {}).get('message') or resp.text[:200]}"
        _m = (rb or {}).get("message") if isinstance(rb, dict) else None
        return False, f"[{resp.status_code}] {_m or resp.text[:200]}"
    except Exception as e:
        return False, str(e)


# ── 상품 등록 (마켓플레이스 상품 API) ─────────────────────────────────────
#   상품등록 › 쿠팡(사진 등록에서 '쿠팡에도 등록')이 쓴다 — coupang_register_service.
#   공식 문서(developers.coupangcorp.com)는 자동 접근이 막혀 있어 경로·필드는 공개 구현 2곳과
#   대조해 맞췄다. 쿠팡 응답의 message를 그대로 돌려줘 틀린 필드는 화면에서 바로 보이게 한다.

def _call(access_key, secret_key, method, path, query="", body=None, timeout=30):
    """서명 호출 → (data, err). data는 응답 JSON의 'data'(없으면 응답 전체)."""
    headers = _auth_header(access_key, secret_key, method, path, query)
    url = BASE_URL + path + (("?" + query) if query else "")
    try:
        resp = requests.request(method, url, headers=headers, timeout=timeout,
                                data=(json.dumps(body, ensure_ascii=False).encode("utf-8")
                                      if body is not None else None))
        try:
            rb = resp.json()
        except Exception:
            rb = None
        code = str((rb or {}).get("code", "")).upper() if isinstance(rb, dict) else ""
        if resp.status_code == 200 and code in ("", "200", "SUCCESS"):
            return (rb.get("data", rb) if isinstance(rb, dict) else rb), None
        msg = (rb or {}).get("message") if isinstance(rb, dict) else None
        return None, f"[{resp.status_code}{' ' + code if code else ''}] {msg or resp.text[:300]}"
    except Exception as e:
        return None, str(e)


def predict_category(access_key, secret_key, product_name, brand=""):
    """카테고리 추천(쿠팡 공식 자동분류) → (displayCategoryCode, 이름, err)."""
    path = "/v2/providers/openapi/apis/api/v1/categorization/predict"
    d, err = _call(access_key, secret_key, "POST", path,
                   body={"productName": str(product_name)[:100], "brand": brand or ""})
    if err:
        return None, "", err
    d = d or {}
    if d.get("autoCategorizationPredictionResultType") != "SUCCESS" or not d.get("predictedCategoryId"):
        return None, "", f"카테고리 추천 실패: {d.get('comment') or d.get('autoCategorizationPredictionResultType')}"
    return int(d["predictedCategoryId"]), str(d.get("predictedCategoryName") or ""), None


def category_meta(access_key, secret_key, category_code):
    """카테고리 메타(고시정보·속성·인증) → (data, err). 경로가 두 가지로 알려져 있어 차례로 시도."""
    c = str(category_code).strip()
    last = None
    for path in (f"/v2/providers/seller_api/apis/api/v1/marketplace/meta/category-related-metas/display-category-codes/{c}",
                 f"/v2/providers/seller_api/apis/api/v1/marketplace/meta/categories/{c}/attributes"):
        d, err = _call(access_key, secret_key, "GET", path)
        if d and isinstance(d, dict) and (d.get("noticeCategories") or d.get("attributes")):
            return d, None
        last = err or "메타 응답이 비어 있음"
    return None, last


def outbound_places(access_key, secret_key):
    """출고지 목록 → ([{code, name, address}], err)."""
    path = "/v2/providers/marketplace_openapi/apis/api/v1/vendor/shipping-place/outbound"
    d, err = _call(access_key, secret_key, "GET", path, "pageNum=1&pageSize=50")
    if err:
        return [], err
    rows = (d.get("content") if isinstance(d, dict) else d) or []
    out = []
    for r in rows:
        addr = (r.get("placeAddresses") or [{}])[0] if isinstance(r.get("placeAddresses"), list) else {}
        out.append({"code": str(r.get("outboundShippingPlaceCode") or ""),
                     "name": str(r.get("shippingPlaceName") or ""),
                     "address": " ".join(x for x in [addr.get("returnAddress") or addr.get("address") or "",
                                                       addr.get("returnAddressDetail") or addr.get("addressDetail") or ""] if x),
                     "usable": r.get("usable", True)})
    return [x for x in out if x["code"]], None


def return_centers(access_key, secret_key, vendor_id):
    """반품지 목록 → ([{code, name, zip, address, detail, phone}], err). 상품 등록 본문에 주소까지 같이 넣어야 한다."""
    path = f"/v2/providers/openapi/apis/api/v4/vendors/{vendor_id}/returnShippingCenters"
    d, err = _call(access_key, secret_key, "GET", path, "pageNum=1&pageSize=50")
    if err:
        return [], err
    rows = (d.get("content") if isinstance(d, dict) else d) or []
    out = []
    for r in rows:
        a = (r.get("placeAddresses") or [{}])[0] if isinstance(r.get("placeAddresses"), list) else {}
        out.append({"code": str(r.get("returnCenterCode") or ""),
                     "name": str(r.get("shippingPlaceName") or ""),
                     "zip": str(a.get("returnZipCode") or ""),
                     "address": str(a.get("returnAddress") or ""),
                     "detail": str(a.get("returnAddressDetail") or ""),
                     "phone": str(a.get("companyContactNumber") or ""),
                     "usable": r.get("usable", True)})
    return [x for x in out if x["code"]], None


def create_product(access_key, secret_key, body):
    """상품 생성 → (sellerProductId, err). body.requested=False면 임시저장(Wing에서 확인 후 승인요청)."""
    path = "/v2/providers/seller_api/apis/api/v1/marketplace/seller-products"
    d, err = _call(access_key, secret_key, "POST", path, body=body, timeout=60)
    if err:
        return None, err
    return str(d if not isinstance(d, dict) else (d.get("sellerProductId") or d)), None
