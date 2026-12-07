"""바코드 스캔 API — Next.js 새 화면(/m/scan)이 부른다. 계산은 scan_service가 한다.

조회·바코드 연결은 로그인한 사용자 누구나(포장·출고 때도 쓴다).
이미 다른 상품에 붙은 바코드를 바꾸는 일과 매장 가격 저장은 관리자만.
"""
from typing import List

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

import scan_service as ss
from api.stock import require_login

router = APIRouter(prefix="/api/scan", tags=["scan"])


@router.get("/lookup/{code}")
def lookup(code: str, user: dict = Depends(require_login)):
    return ss.lookup(code, user["username"], bool(user.get("is_admin")))


class PhotoReq(BaseModel):
    name: str = ""
    content_b64: str


@router.post("/photo-code")
def photo_code(req: PhotoReq, user: dict = Depends(require_login)):
    """바코드 무늬로 못 읽은 사진 — AI 가격표 판독으로 상품번호·바코드 숫자만 읽는다(저장 안 함)."""
    import price_tag_service as pts
    import ai_service
    ai_service.set_current_user(user["username"])      # AI 사용량 귀속(청구·한도)
    r = pts.read(req.content_b64, req.name)
    if not r.get('ok'):
        raise HTTPException(status_code=422, detail=r.get('error') or '사진에서 번호를 못 읽었습니다')
    pno, bc = str(r.get('product_no') or ''), str(r.get('barcode') or '')
    if not (pno or bc):
        raise HTTPException(status_code=422, detail='사진에서 상품번호·바코드를 못 읽었습니다')
    # 가격·바코드도 같이 넘긴다 — 화면이 '등록' 한 번으로 상품번호·매장 바코드·정가를 저장하게(12/7)
    return {'code': pno or bc, 'product_no': pno, 'barcode': bc, 'name': str(r.get('tag_name') or r.get('name') or ''),
            'new_price': int(r.get('new_price') or 0), 'discount': int(r.get('discount') or 0),
            'sale_end': str(r.get('sale_end') or '')}


class LinkReq(BaseModel):
    barcode: str
    product_no: str


@router.post("/link")
def link(req: LinkReq, user: dict = Depends(require_login)):
    try:
        ss.link(req.barcode, req.product_no, user["username"], bool(user.get("is_admin")))
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return ss.lookup(req.barcode, user["username"], bool(user.get("is_admin")))


class PriceReq(BaseModel):
    code: str = ""
    product_no: str
    name: str = ""
    label_barcode: str = ""
    new_price: int
    final_price: int = 0
    discount: int = 0
    sale_end: str = ""


@router.post("/price")
def price(req: PriceReq, user: dict = Depends(require_login)):
    if not user.get("is_admin"):
        raise HTTPException(status_code=403, detail="매장 가격 저장은 관리자만 할 수 있습니다")
    if req.new_price <= 0:
        raise HTTPException(status_code=400, detail="가격을 넣어 주세요")
    r = ss.save_price(user["username"], req.model_dump(), code=req.code)
    return {**r, 'item': ss.lookup(req.code or req.product_no, user["username"], True)}


# ── 바코드 점검 (관리자) — 매장 바코드 칸에 섞인 상품 바코드 등 정리 ──
def _admin(user):
    if not user.get("is_admin"):
        raise HTTPException(status_code=403, detail="관리자만 쓸 수 있습니다")


@router.get("/barcode-audit")
def barcode_audit(user: dict = Depends(require_login)):
    """읽기 전용 점검 — 아무것도 고치지 않는다."""
    _admin(user)
    import barcode_core as bc
    return bc.audit()


class FixItem(BaseModel):
    action: str          # to_box | clear | to_store
    product_no: str
    barcode: str


class FixReq(BaseModel):
    items: List[FixItem]


@router.post("/barcode-fix")
def barcode_fix(req: FixReq, user: dict = Depends(require_login)):
    _admin(user)
    import barcode_core as bc
    return bc.audit_fix(user["username"], [i.model_dump() for i in req.items])
