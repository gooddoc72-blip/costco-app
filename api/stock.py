"""재고 조회 API — Next.js 새 화면(/m/stock)이 부른다. 읽기 전용(재고 자동정리 실행·되돌리기만 예외).

계산은 stock_audit가 한다. 사용자별 현황·검색·이상 점검은 관리자 전용,
재고 카드는 관리자 또는 본인.
"""
from fastapi import APIRouter, Depends, HTTPException, Query, Request

import stock_audit as sa
import stock_reconcile as srec
from api.billing import require_admin, _token
from db import get_session_user, get_user_info

router = APIRouter(prefix="/api/stock", tags=["stock"])


def require_login(request: Request) -> dict:
    username = get_session_user(_token(request))
    if not username:
        raise HTTPException(status_code=401, detail="로그인이 필요합니다")
    return get_user_info(username) or {"username": username, "is_admin": 0}


@router.get("/me")
def me(user: dict = Depends(require_login)):
    return {"username": user["username"], "is_admin": bool(user.get("is_admin"))}


@router.get("/overview")
def overview(_: dict = Depends(require_admin)):
    return sa.overview()


@router.get("/user/{username}")
def user_card(username: str, empty: int = 1, user: dict = Depends(require_login)):
    if not user.get("is_admin") and user["username"] != username:
        raise HTTPException(status_code=403, detail="본인 재고만 볼 수 있습니다")
    return sa.user_card(username, include_empty=bool(empty))


@router.get("/search")
def search(q: str = Query("", max_length=80), _: dict = Depends(require_admin)):
    return sa.search(q)


@router.get("/checks")
def checks(force: int = 0, _: dict = Depends(require_admin)):
    return sa.checks(force=bool(force))


# ── 재고 자동정리 (stock_reconcile) — 여기만 장부를 바꾼다 ──
@router.get("/reconcile")
def reconcile_history(username: str = "", days: int = 60, user: dict = Depends(require_login)):
    if not user.get("is_admin"):
        username = user["username"]          # 판매자는 본인 내역만
    return {"rows": srec.history(username=username, days=max(1, min(int(days), 365))),
            "start": srec.START, "labels": srec.ACTION_LABEL}


@router.post("/reconcile/run")
def reconcile_run(_: dict = Depends(require_admin)):
    r = srec.run()
    return {"restored": r.get("restored", 0), "consumed": r.get("consumed", 0), "error": r.get("error", "")}


@router.post("/reconcile/{log_id}/undo")
def reconcile_undo(log_id: int, user: dict = Depends(require_admin)):
    ok, msg = srec.undo(log_id, by=user["username"])
    if not ok:
        raise HTTPException(status_code=400, detail=msg)
    return {"ok": True, "msg": msg}


# ── ➕ 수동 입고 · ↩️ 입고 취소 (stock_ops) — 규칙은 Streamlit 재고 관리와 같다 ──
from pydantic import BaseModel  # noqa: E402

import stock_ops as so  # noqa: E402


def _op(fn, *a, **k):
    try:
        return fn(*a, **k)
    except so.OpError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/products")
def products(q: str = Query("", max_length=80), user: dict = Depends(require_login)):
    """입고할 상품 찾기 — 영수증 구매이력·가격DB·제품DB. 판매자는 본인 제품DB만."""
    if not q.strip():
        return {"rows": []}
    from product_search import search_products
    only = None if user.get("is_admin") else user["username"]
    return {"rows": search_products(q, only_owner=only)[:40]}


@router.get("/users")
def users(_: dict = Depends(require_admin)):
    from db import get_all_users
    return {"rows": [{"username": u["username"], "name": u.get("display_name") or u["username"]}
                     for u in get_all_users() if u.get("status", "active") == "active"]}


class LotIn(BaseModel):
    name: str
    pno: str
    owner: str = ""
    cost: int = 0
    list_price: int = 0
    packs: int = 1
    split: int = 1
    date: str = ""
    kind: str = "self"


@router.post("/lots")
def lot_add(body: LotIn, user: dict = Depends(require_login)):
    admin = bool(user.get("is_admin"))
    return _op(so.manual_in, name=body.name, pno=body.pno, owner=body.owner, cost=body.cost,
               packs=body.packs, split=body.split, list_price=body.list_price, date=body.date,
               kind=body.kind, by=user["username"], self_only=not admin)


@router.get("/lots")
def lot_list(owner: str = "", date: str = "", user: dict = Depends(require_login)):
    if not user.get("is_admin"):
        return {"rows": so.list_lots(mine_only_user=user["username"]), "dates": []}
    return {"rows": so.list_lots(owner=owner, date=date), "dates": so.lot_dates()}


class Ids(BaseModel):
    ids: list[int]


@router.post("/lots/delete")
def lot_delete(body: Ids, user: dict = Depends(require_login)):
    only = "" if user.get("is_admin") else user["username"]
    return _op(so.undo_lots, body.ids, only_user=only)


class Paid(BaseModel):
    paid: bool


@router.post("/lots/{lot_id}/paid")
def lot_paid(lot_id: int, body: Paid, _: dict = Depends(require_admin)):
    return {"ok": so.set_paid(lot_id, body.paid)}


# ── 🛠 수동 입출고 (관리자) ──
@router.get("/owner-items")
def owner_items(owner: str, _: dict = Depends(require_admin)):
    return {"rows": so.owner_items(owner)}


class AdjIn(BaseModel):
    owner: str
    pno: str
    qty: int
    reason: str
    name: str = ""
    cost: int = 0
    split: int = 1
    kind: str = "fix"


@router.post("/adjust")
def adjust(body: AdjIn, user: dict = Depends(require_admin)):
    return _op(so.adjust, owner=body.owner, pno=body.pno, qty=body.qty, reason=body.reason,
               by=user["username"], name=body.name, cost=body.cost, split=body.split, kind=body.kind)


# ── 🔁 빌려 출고 옮기기 (관리자) ──
@router.get("/borrow")
def borrow_list(owner: str, _: dict = Depends(require_admin)):
    return so.borrow_list(owner)


class BorrowItem(BaseModel):
    id: int
    pno: str


class BorrowIn(BaseModel):
    owner: str
    items: list[BorrowItem]


@router.post("/borrow/merge")
def borrow_merge(body: BorrowIn, user: dict = Depends(require_admin)):
    return _op(so.borrow_merge, owner=body.owner, items=[i.dict() for i in body.items], by=user["username"])


# ── 🔁 재고 넘기기 (관리자) ──
class XferIn(BaseModel):
    owner: str
    pno: str
    to: str
    qty: int
    unit: int
    order_ref: str = ""
    deduct: bool = True


@router.post("/transfer")
def transfer(body: XferIn, user: dict = Depends(require_admin)):
    try:
        from db import get_all_users
        nm = {u["username"]: str(u.get("display_name") or "").strip() for u in get_all_users()}
    except Exception:
        nm = {}
    label = lambda u: f"{nm[u]} ({u})" if nm.get(u) and nm[u] != u else u
    return _op(so.transfer, owner=body.owner, pno=body.pno, to=body.to, qty=body.qty, unit=body.unit,
               order_ref=body.order_ref, deduct=body.deduct, by=user["username"], label=label)


# ── 💳 타인 재고 판매 정산 장부 (관리자) ──
@router.get("/ledger")
def ledger(_: dict = Depends(require_admin)):
    try:
        from db import get_all_users
        nm = {u["username"]: str(u.get("display_name") or "").strip() or u["username"] for u in get_all_users()}
    except Exception:
        nm = {}
    return {**so.ledger_list(), "names": nm}


class LedgerKey(BaseModel):
    owner: str
    seller: str
    pno: str = ""


@router.post("/ledger/settle")
def ledger_settle(body: LedgerKey, _: dict = Depends(require_admin)):
    return {"settled": _op(so.ledger_settle, body.owner, body.seller, body.pno)}


# ── 📢 공지 · 🏷 할인제품 · ✅ 요청 승인·입고 ──
def _names() -> dict:
    try:
        from db import get_all_users
        return {u["username"]: str(u.get("display_name") or "").strip() or u["username"] for u in get_all_users()}
    except Exception:
        return {}


@router.get("/notices")
def notices(_: dict = Depends(require_admin)):
    import db_notices as dn
    return {"rows": so.notice_list(), "levels": {k: list(v) for k, v in dn.LEVELS.items()}}


class NoticeIn(BaseModel):
    title: str
    body: str = ""
    level: str = "info"
    pinned: bool = False
    ends_at: str = ""


@router.post("/notices")
def notice_add(body: NoticeIn, user: dict = Depends(require_admin)):
    return {"id": _op(so.notice_add, title=body.title, body=body.body, level=body.level,
                      pinned=body.pinned, ends_at=body.ends_at, by=user["username"])}


class ActiveIn(BaseModel):
    active: bool


@router.post("/notices/{nid}/active")
def notice_active(nid: int, body: ActiveIn, _: dict = Depends(require_admin)):
    return {"ok": so.notice_active(nid, body.active)}


@router.post("/notices/{nid}/delete")
def notice_delete(nid: int, _: dict = Depends(require_admin)):
    return {"ok": so.notice_delete(nid)}


@router.get("/deal-products")
def deal_products(q: str = Query("", max_length=80), user: dict = Depends(require_admin)):
    return {"rows": so.deal_products(user["username"], q)}


@router.get("/deals")
def deals(user: dict = Depends(require_login)):
    """관리자: 전체 추천건 + 승인 대기 요청 + 입고할 건. 판매자: 진행 중 추천건 + 내 요청."""
    if user.get("is_admin"):
        return {"rows": so.deal_list(), "pending": so.request_list(status="PENDING"),
                "ready": so.receive_ready(), "names": _names()}
    return {"rows": so.deal_list(status="OPEN", username=user["username"]),
            "mine": so.request_list(username=user["username"])}


class DealIn(BaseModel):
    name: str
    pno: str = ""
    sale: int
    normal: int = 0
    split: int = 1
    limit: int = 0
    deadline: str = ""
    memo: str = ""


@router.post("/deals")
def deal_add(body: DealIn, user: dict = Depends(require_admin)):
    return {"id": _op(so.deal_add, name=body.name, pno=body.pno, sale=body.sale, normal=body.normal,
                      split=body.split, limit=body.limit, deadline=body.deadline, memo=body.memo,
                      by=user["username"])}


class StatusIn(BaseModel):
    status: str


@router.post("/deals/{did}/status")
def deal_status(did: int, body: StatusIn, _: dict = Depends(require_admin)):
    return {"ok": _op(so.deal_status, did, body.status)}


@router.post("/deals/{did}/delete")
def deal_delete(did: int, _: dict = Depends(require_admin)):
    return {"ok": _op(so.deal_delete, did)}


class DateIn(BaseModel):
    date: str = ""


@router.post("/deals/{did}/receive")
def deal_receive(did: int, body: DateIn, _: dict = Depends(require_admin)):
    return {"owners": _op(so.deal_receive, did, body.date)}


class ReqIn(BaseModel):
    qty: int


@router.post("/deals/{did}/request")
def deal_request(did: int, body: ReqIn, user: dict = Depends(require_login)):
    return {"ok": _op(so.request_add, deal_id=did, username=user["username"], qty=body.qty)}


class DecideIn(BaseModel):
    approve: bool
    qty: int = 0


@router.post("/requests/{rid}/decide")
def request_decide(rid: int, body: DecideIn, user: dict = Depends(require_admin)):
    return {"ok": _op(so.request_decide, req_id=rid, approve=body.approve, qty=body.qty, by=user["username"])}


# ── 📥 고객 반품 (관리자) · ↩️ 내 반품 (판매자) — 규칙은 returns_ops / db_customer_return ──
import returns_ops as ro  # noqa: E402


def _rop(fn, *a, **k):
    try:
        return fn(*a, **k)
    except ro.OpError as e:
        raise HTTPException(status_code=400, detail=str(e))


def _sellers() -> list:
    from db import get_all_users
    return [u["username"] for u in get_all_users() if not u.get("is_admin")]


@router.get("/returns")
def returns_list(view: str = "received", _: dict = Depends(require_admin)):
    return {**ro.admin_list(view), "names": _names(), "sellers": _sellers()}


@router.get("/returns/orders")
def returns_orders(u: str = "", kw: str = Query("", max_length=80), pn: str = Query("", max_length=80),
                   dfrom: str = "", dto: str = "", _: dict = Depends(require_admin)):
    scope = [u] if u else _sellers()
    return {"rows": ro.search(scope, kw, pn, dfrom, dto)}


class ReturnIn(BaseModel):
    username: str
    order_no: str
    order_date: str = ""
    recipient: str = ""
    product_name: str = ""
    naver_no: str = ""
    costco_no: str = ""
    qty: int = 1
    unit_cost: int = 0
    returned_at: str = ""
    reason: str = "단순변심"
    memo: str = ""


@router.post("/returns")
def returns_add(body: ReturnIn, user: dict = Depends(require_admin)):
    return {"ok": _rop(ro.add, **body.dict(), by=user["username"])}


class IdsIn(BaseModel):
    ids: list


class ChangesIn(BaseModel):
    changes: list


class RestockIn(BaseModel):
    ids: list
    owner: str = ""


class StoreIn(BaseModel):
    ids: list
    amounts: dict = {}


@router.post("/returns/update")
def returns_update(body: ChangesIn, user: dict = Depends(require_admin)):
    return ro.update_many(body.changes, by=user["username"])


@router.post("/returns/fill-zero")
def returns_fill(body: IdsIn, user: dict = Depends(require_admin)):
    return ro.fill_zero(body.ids, by=user["username"])


@router.post("/returns/restock")
def returns_restock(body: RestockIn, user: dict = Depends(require_admin)):
    return ro.restock(body.ids, owner=body.owner, by=user["username"])


@router.post("/returns/store")
def returns_store(body: StoreIn, user: dict = Depends(require_admin)):
    return _rop(ro.store, body.ids, body.amounts, by=user["username"])


@router.post("/returns/delete")
def returns_delete(body: IdsIn, _: dict = Depends(require_admin)):
    res = ro.cr.delete(body.ids)
    return {"deleted": res.get("deleted", 0), "skipped": len(res.get("skipped") or [])}


@router.post("/returns/cancel")
def returns_cancel(body: IdsIn, user: dict = Depends(require_admin)):
    return ro.cancel(body.ids, by=user["username"])


@router.post("/returns/credit")
def returns_credit(body: IdsIn, user: dict = Depends(require_admin)):
    return ro.credit(body.ids, by=user["username"])


@router.get("/returns/mine")
def returns_mine(user: dict = Depends(require_login)):
    return ro.mine(user["username"])


class ReqOnIn(BaseModel):
    ids: list
    on: bool = True


@router.post("/returns/request")
def returns_request(body: ReqOnIn, user: dict = Depends(require_login)):
    res = ro.cr.set_store_request(body.ids, user["username"], on=body.on, by=user["username"])
    return {"ok": res.get("ok", 0), "skipped": res.get("skipped", 0)}


# ── ⏳ 배정 대기 (관리자) — 규칙은 wait_ops ──
import wait_ops as wo  # noqa: E402


def _wop(fn, *a, **k):
    try:
        return fn(*a, **k)
    except wo.OpError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/wait")
def wait_status(_: dict = Depends(require_admin)):
    return {**_wop(wo.status), "names": _names()}


class WaitItemsIn(BaseModel):
    items: list


class WaitAssignIn(BaseModel):
    owner: str
    items: list
    bill: bool = True


@router.post("/wait/assign")
def wait_assign(body: WaitAssignIn, user: dict = Depends(require_admin)):
    return _wop(wo.assign, owner=body.owner, items=body.items, bill=body.bill, by=user["username"])


@router.post("/wait/return")
def wait_return(body: WaitItemsIn, user: dict = Depends(require_admin)):
    return {"ok": _wop(wo.return_request, items=body.items, by=user["username"])}


@router.post("/wait/start")
def wait_start(body: DateIn, _: dict = Depends(require_admin)):
    return {"start": _wop(wo.set_start, body.date)}


@router.get("/wait/receipts")
def wait_receipts(_: dict = Depends(require_admin)):
    return {"rows": wo.receipt_dates(), "word": wo.DELETE_WORD}


class WaitDelIn(BaseModel):
    dates: list
    confirm: str = ""


@router.post("/wait/receipts/delete")
def wait_receipts_delete(body: WaitDelIn, _: dict = Depends(require_admin)):
    return {"deleted": _wop(wo.delete_receipts, body.dates, body.confirm)}
