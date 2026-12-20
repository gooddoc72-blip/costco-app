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
