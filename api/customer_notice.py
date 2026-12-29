"""고객 안내 문자 대상 API — PC용 '주문 문자 발송기'가 부른다.

로그인한 본인 주문만 돌려준다(관리자도 남의 주문은 못 본다). 고객 연락처가 나가므로
응답에는 문자에 필요한 값만 담고 캐시를 막는다.
"""
import json
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Response

import db
from api.stock import require_login
from notice_texts import get_texts

router = APIRouter(prefix="/api/notice", tags=["customer-notice"])

_CLOSED = ("CANCELED", "CANCELED_BY_NOPAYMENT", "CANCEL_NOPAY", "RETURNED", "EXCHANGED",
           "취소완료", "반품완료", "교환완료", "미결제취소")


def _row(r):
    try:
        raw = json.loads(r.get("raw_json") or "{}")
    except ValueError:
        raw = {}
    ono = str(r.get("order_no") or "")
    return {
        "order_no": ono,
        "platform": ("st11" if ono.startswith("11ST_") else "gmarket" if ono.startswith("GM_")
                     else "auction" if ono.startswith("AU_") else "coupang" if "-" in ono else "naver"),
        "recipient": r.get("recipient") or raw.get("수취인명") or "",
        "phone": str(raw.get("수취인연락처1") or raw.get("수취인연락처2") or ""),
        "product_name": r.get("product_name") or "", "qty": int(r.get("qty") or 1),
    }


def _delivery(r, x, info, date):
    """배송 구분(today|normal|unknown)·발송기한·지연 여부를 x에 넣는다.

    당일발송은 그날 안 나가면, 나머지는 발송기한 당일까지 안 나가면 지연이다.
    구분도 기한도 모르면 late는 None — 문자 발송기가 저절로 보내지 않는다.
    """
    d = info.get(x["order_no"]) or {}
    try:
        due = d.get("due") or str(json.loads(r.get("raw_json") or "{}").get("발송기한") or "")[:10]
    except ValueError:
        due = ""
    code = d.get("code") or ""
    ordered = str(r.get("ordered_at") or r.get("order_date") or "")[:10]
    today = code in ("TODAY", "TODAY_ARRIVAL") or (code == "OPTION_TODAY" and due and due <= ordered)
    x["delivery"] = "today" if today else ("normal" if code or x["platform"] == "coupang" else "unknown")
    x["due"] = due
    x["late"] = True if today else (due <= date if due else None)
    return x


def _before_cutoff(r, date, cutoff_hour):
    """그날 발송했어야 할 주문인가. 주문시각을 모르면 수집시각으로, 둘 다 모르면 안내하지 않는다."""
    ts = str(r.get("ordered_at") or "")
    if len(ts) < 16:
        ts = str(r.get("created_at") or "")
    if len(ts) < 16:
        return False
    limit = f"{date} {cutoff_hour:02d}:00" if cutoff_hour is not None else f"{date} 24:00"
    return ts[:16].replace("T", " ") < limit


@router.post("/sync")
def sync(user: dict = Depends(require_login)):
    """발송상태 동기화(주문 수집 화면과 같은 함수). 진행은 /api/oc/job/{job}으로 본다.

    /api/oc/sync는 네이버 키가 없으면 거절해 쿠팡만 하는 판매자가 쓸 수 없다.
    """
    from api.orders_collect import _start
    from services import sync_active_order_status
    u = user["username"]

    def run(_log):
        s = db.get_all_settings(u)
        naver = [r for r in db.get_active_orders(u) if "-" not in str(r.get("order_no"))]
        key = s.get("api_client_id") and s.get("api_client_secret")
        if naver and not key:
            raise ValueError("코코비즈 설정에서 네이버 API 키를 먼저 등록하세요.")
        r = sync_active_order_status(u, s.get("api_client_id"), s.get("api_client_secret")) or {}
        if r.get("error"):
            raise ValueError(str(r["error"]))
        return {k: int(r.get(k) or 0) for k in ("checked", "updated", "cleared")}
    return _start(user, run)


@router.get("/texts")
def texts(response: Response, user: dict = Depends(require_login)):
    """코코비즈에 저장한 안내 문구."""
    response.headers["Cache-Control"] = "no-store"
    return {"templates": get_texts(user["username"])}


@router.get("/orders")
def orders(date: str, response: Response, user: dict = Depends(require_login)):
    """date에 발송 처리된 주문과, 그날 나갔어야 하지만 아직 미발송인 주문."""
    try:
        if datetime.strptime(date, "%Y-%m-%d").strftime("%Y-%m-%d") != date:
            raise ValueError
    except ValueError:
        raise HTTPException(status_code=400, detail="date는 YYYY-MM-DD 형식입니다")
    from services import get_order_cutoff_hour
    response.headers["Cache-Control"] = "no-store"
    u = user["username"]
    log = db.get_dispatch_log_by_date(u, date)
    active = db.get_active_orders(u)
    cutoff = get_order_cutoff_hour(u)
    conn = db.get_user_db(u)
    try:
        hist, sent = {}, set()
        nos = [str(d["order_no"]) for d in log]
        for i in range(0, len(nos), 900):
            part = nos[i:i + 900]
            for r in conn.execute(f"SELECT * FROM order_history WHERE order_no IN ({','.join('?' * len(part))})", part):
                hist[str(r["order_no"])] = dict(r)
        act = [str(r["order_no"]) for r in active]
        for i in range(0, len(act), 900):
            part = act[i:i + 900]
            sent |= {str(r["order_no"]) for r in conn.execute(
                f"SELECT order_no FROM dispatch_log WHERE order_no IN ({','.join('?' * len(part))})", part)}
    finally:
        conn.close()
    shipped = []
    for d in log:
        h = hist.get(str(d["order_no"]), {})
        if h.get("status") in _CLOSED:
            continue
        base = {**h, "order_no": d["order_no"], "recipient": h.get("recipient") or d.get("recipient"),
                "product_name": h.get("product_name") or d.get("product_name")}
        shipped.append({**_row(base), "tracking_no": d.get("tracking_no") or "", "courier": d.get("courier") or ""})
    info = db.get_order_delivery(u)
    unshipped = [_delivery(r, _row(r), info, date) for r in active
                 if str(r["order_no"]) not in sent and _before_cutoff(r, date, cutoff)]
    missing = [x for x in shipped + unshipped if not x["phone"]]
    contacts = db.get_order_contacts(u, [x["order_no"] for x in missing])
    for x in missing:
        x["phone"] = contacts.get(x["order_no"], "")
    return {"date": date, "cutoff_hour": cutoff, "dispatch_count": len(log),
            "last_dispatch_at": max((str(d.get("created_at") or "") for d in log), default=""),
            "shipped": shipped, "unshipped": unshipped, "templates": get_texts(u)}
