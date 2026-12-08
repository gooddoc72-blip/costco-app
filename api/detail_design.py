"""상세페이지 기획안 API — /api/nreg/design/* (사진 등록 화면 ③ 단계 + 관리자 프롬프트 관리).

api/naver_reg.py의 router 아래에 붙는다(작업표 _JOBS·/api/nreg/job/{id}를 같이 쓴다).
기획안 생성은 AI 호출이라 백그라운드 작업, 검사·프롬프트 관리는 바로 응답.
"""
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

import detail_design as dd
from api.stock import require_login

router = APIRouter(prefix="/design", tags=["detail-design"])


def _admin(user):
    if not user.get("is_admin"):
        raise HTTPException(status_code=403, detail="관리자 전용")


class PlanReq(BaseModel):
    image: dict                        # {name, content_b64} — 대표 사진
    name: str
    volume: str = ""
    brand: str = ""
    manufacturer: str = ""
    cat_full: str = ""
    sale_price: int = 0
    delivery: Optional[dict] = None
    spec_rows: Optional[List[List[str]]] = None
    extra_facts: Optional[List[dict]] = None
    source: str = "costco"
    extra: str = ""                    # 화면의 '추가 요청' (예: 캠핑용으로 강조)
    mode: str = "quick"                # quick(AI 1회) | agency(리서처·기획·검수·수정, D단계)
    kit_id: str = ""                   # 브랜드 키트(E단계)


@router.post("/plan")
def plan(req: PlanReq, user: dict = Depends(require_login)):
    from api.naver_reg import _start, _bytes, Img
    b, mt = _bytes(Img(**req.image))
    f = req.model_dump(exclude={'image', 'source', 'extra', 'mode', 'kit_id'})
    mode = 'agency' if req.mode == 'agency' else 'quick'
    u = user["username"]

    def fn(log):
        import ai_service
        ai_service.set_current_user(u)          # 새 스레드 — AI 사용량 귀속
        try:
            return dd.generate(u, b, mt, f, source=req.source, extra=req.extra, log=log,
                               mode=mode, kit_id=req.kit_id)
        except ValueError as e:
            raise RuntimeError(str(e))
    return _start(user, 'plan', fn)


class CheckReq(BaseModel):
    plan: dict
    facts: List[dict]
    kit_id: str = ""


@router.post("/check")
def check(req: CheckReq, user: dict = Depends(require_login)):
    """화면에서 고친 기획안을 다시 검사(금지어·사실표에 없는 숫자·글자 수)."""
    cfg = dd.get_cfg()
    p = dd.normalize(req.plan, 'living')
    p['tone'] = req.plan.get('tone') if req.plan.get('tone') in dd.TONES else p['tone']
    kit = dd.get_kit(req.kit_id) or {}
    return {'checks': dd.check(p, req.facts, cfg['banned'] + kit.get('banned', []))}


@router.post("/text")
def text(req: CheckReq, user: dict = Depends(require_login)):
    """기획안 → 상세설명 글 (B단계 디자인 이미지 전까지 등록에 쓰는 길)."""
    return {'text': dd.plan_to_text(req.plan)}


class SceneReq(BaseModel):
    image: dict                        # 제품 사진(대표)
    name: str
    visual: str = ""                   # 섹션의 '사진 연출 지시'
    tone: str = ""
    context: str = ""                  # 섹션 제목·본문(장면의 근거)
    ref: Optional[dict] = None         # 참고 사진(포장 사용법 그림 등)


@router.post("/scene")
def scene(req: SceneReq, user: dict = Depends(require_login)):
    """🪄 연출사진 1장 (Gemini 이미지, 약 55원) — 백그라운드 작업."""
    from api.naver_reg import _start, _bytes, Img
    b, mt = _bytes(Img(**req.image))
    ref = _bytes(Img(**req.ref)) if req.ref else None
    u = user["username"]

    def fn(log):
        import ai_service
        ai_service.set_current_user(u)          # 새 스레드 — AI 사용량 귀속
        try:
            return dd.make_scene(u, b, mt, req.name, req.visual, req.tone, log=log,
                                 context=req.context, ref=ref)
        except ValueError as e:
            raise RuntimeError(str(e))
    return _start(user, 'scene', fn)


class VideoReq(BaseModel):
    image: dict                        # 시작 사진(대표 사진 또는 연출사진)
    name: str
    scene: str = ""
    tone: str = ""
    duration: int = 8                  # 3~15초
    aspect: str = "16:9"               # 16:9 | 9:16
    sound: str = "music"               # music | ambient | none
    kind: str = ""                     # '' 일반 | cook 🍳 조리 과정(장면에 단계를 순서대로)


@router.post("/video")
def video(req: VideoReq, user: dict = Depends(require_login)):
    """🎬 AI 영상 (Gemini Omni Flash, 720p 약 $0.07/초) — 백그라운드 작업. 결과는 서버에 하루 보관."""
    from api.naver_reg import _start, _bytes, Img
    b, mt = _bytes(Img(**req.image))
    u = user["username"]

    def fn(log):
        import ai_service
        ai_service.set_current_user(u)
        try:
            return dd.make_video(u, b, mt, req.name, req.scene, req.tone, req.duration, req.aspect,
                                 req.sound, log=log, kind=req.kind)
        except ValueError as e:
            raise RuntimeError(str(e))
    return _start(user, 'video', fn)


@router.get("/video/{vid}")
def video_file(vid: str, user: dict = Depends(require_login)):
    from fastapi.responses import FileResponse
    p = dd.video_path(user["username"], vid)
    if not p:
        raise HTTPException(status_code=404, detail='영상을 찾지 못했습니다 (서버에는 하루만 보관합니다)')
    return FileResponse(p, media_type='video/mp4', filename=f'{vid}.mp4')


class VisualReq(BaseModel):
    name: str
    type: str = ""
    title: str = ""
    body: str = ""
    tone: str = ""
    ref: bool = False


@router.post("/visual")
def visual(req: VisualReq, user: dict = Depends(require_login)):
    """✨ 섹션 본문 → '사진 연출 지시' 예시 문장 (글 AI 1회)."""
    import ai_service
    ai_service.set_current_user(user["username"])
    try:
        return {'visual': dd.suggest_visual(user["username"], req.name, req.type, req.title, req.body,
                                            req.tone, 'ref' if req.ref else '')}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


class PackageReq(BaseModel):
    images: List[dict]                 # 포장 뒷면·옆면 사진 (최대 4장)


@router.post("/package")
def package(req: PackageReq, user: dict = Depends(require_login)):
    """📦 포장 사진 → 즐기는 법·특징 사실 행 (사진마다 비전 AI 1회) — 백그라운드 작업."""
    from api.naver_reg import _start, _bytes, Img
    if not req.images:
        raise HTTPException(status_code=400, detail='포장 사진을 골라 주세요')
    imgs = [_bytes(Img(**x)) for x in req.images[:4]]
    u = user["username"]

    def fn(log):
        import ai_service
        ai_service.set_current_user(u)
        try:
            return dd.read_package(u, imgs, log=log)
        except ValueError as e:
            raise RuntimeError(str(e))
    return _start(user, 'package', fn)


class SectionReadReq(BaseModel):
    image: dict                        # 섹션에 붙인 사진(포장의 조리법·주의사항 면 등)
    name: str = ""
    type: str = "howto"


@router.post("/section-read")
def section_read(req: SectionReadReq, user: dict = Depends(require_login)):
    """📷 사진 → 이 섹션 글(제목·본문·항목·연출 지시) + 사실표 행. 비전 AI 1회 — 백그라운드 작업."""
    from api.naver_reg import _start, _bytes, Img
    b, mt = _bytes(Img(**req.image))
    u = user["username"]

    def fn(log):
        import ai_service
        ai_service.set_current_user(u)
        log('사진에서 글 읽는 중… (AI)')
        try:
            return dd.read_section(u, b, mt, req.name, req.type)
        except ValueError as e:
            raise RuntimeError(str(e))
    return _start(user, 'section', fn)


class UsesReq(BaseModel):
    name: str
    cat: str = ""                      # 기획안의 cat_key (food면 레시피, 그 외 활용법)
    facts: List[str] = []
    count: int = 3


@router.post("/uses")
def uses(req: UsesReq, user: dict = Depends(require_login)):
    """🍳 레시피(식품)·활용법 아이디어 — 글 AI 1회(몇 원) — 백그라운드 작업."""
    from api.naver_reg import _start
    u = user["username"]

    def fn(log):
        import ai_service
        ai_service.set_current_user(u)
        log('레시피·활용법 만드는 중… (AI)')
        try:
            return dd.suggest_uses(u, req.name, req.cat, req.facts, req.count)
        except ValueError as e:
            raise RuntimeError(str(e))
    return _start(user, 'uses', fn)


class StepsReq(BaseModel):
    image: dict                        # 제품 사진(대표)
    name: str
    steps: List[str]
    title: str = ""
    tone: str = ""
    ref: Optional[dict] = None         # 포장의 조리법 면 사진 등


@router.post("/steps")
def steps(req: StepsReq, user: dict = Depends(require_login)):
    """🍳 단계 전체를 칸으로 나눈 연출사진 1장(약 55원) — 글은 화면이 얹는다. 백그라운드 작업."""
    from api.naver_reg import _start, _bytes, Img
    b, mt = _bytes(Img(**req.image))
    ref = _bytes(Img(**req.ref)) if req.ref else None
    u = user["username"]

    def fn(log):
        import ai_service
        ai_service.set_current_user(u)
        try:
            return dd.make_step_sheet(u, b, mt, req.name, req.steps, req.tone, ref=ref, title=req.title, log=log)
        except ValueError as e:
            raise RuntimeError(str(e))
    return _start(user, 'steps', fn)


class UploadReq(BaseModel):
    image: dict                        # {name, content_b64} — 화면이 그린 860px 디자인 이미지 1장


@router.post("/upload")
def upload(req: UploadReq, user: dict = Depends(require_login)):
    """🖼 디자인 이미지 1장 → 네이버 이미지 서버(본인 스토어 키). 등록 직전에 화면이 한 장씩 부른다.
    상세용이라 정사각 자르기 없이 원본 그대로(square=False) 올린다."""
    import os
    import tempfile
    import naver_api
    import photo_register_service as prs
    from api.naver_reg import _bytes, Img
    b, _mt = _bytes(Img(**req.image))
    is_gif = b[:4] == b'GIF8'               # 🎞 영상에서 자른 움직이는 GIF — 재인코딩 없이 그대로
    if len(b) > (6_000_000 if is_gif else 3_000_000):
        raise HTTPException(status_code=400, detail='디자인 이미지가 너무 큽니다 (GIF 6MB · 그림 3MB 초과)')
    s, _ak, _gk = prs._keys(user["username"])
    api_id, api_secret = s.get('api_client_id', ''), s.get('api_client_secret', '')
    if not (api_id and api_secret):
        raise HTTPException(status_code=400, detail='네이버 커머스 API 키가 없습니다 (설정에서 먼저 넣어 주세요)')
    fd, tp = tempfile.mkstemp(suffix='.gif' if is_gif else '.jpg')
    os.close(fd)
    try:
        with open(tp, 'wb') as w:
            w.write(b)
        u, e = naver_api.upload_product_image(api_id, api_secret, tp, square=False)
    finally:
        try:
            os.remove(tp)
        except Exception:
            pass
    if not u:
        raise HTTPException(status_code=502, detail=f'디자인 이미지 업로드 실패: {e or "네이버 응답 없음"}')
    return {'url': u}


# ── 🔁 기존 상세페이지 리뉴얼 (G단계) ──
@router.get("/renewal/load/{product_no}")
def renewal_load(product_no: str, user: dict = Depends(require_login)):
    import detail_renewal as dr
    try:
        return dr.load(user["username"], product_no)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/renewal/img")
def renewal_img(u: str, user: dict = Depends(require_login)):
    """네이버 사진 → data URL (화면 캔버스는 다른 사이트 사진을 못 쓴다)."""
    import base64
    import detail_renewal as dr
    try:
        b, mt = dr.fetch_image(u)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {'data': f"data:{mt};base64,{base64.b64encode(b).decode()}"}


class RenewReq(BaseModel):
    origin_no: str
    design_imgs: List[str]
    design_text: str = ""
    keep_old: bool = True
    log_id: Optional[int] = None
    tone: str = ""


@router.post("/renewal/apply")
def renewal_apply(req: RenewReq, user: dict = Depends(require_login)):
    import detail_renewal as dr
    try:
        return dr.apply(user["username"], req.origin_no, req.design_imgs, req.design_text,
                        req.keep_old, req.log_id, req.tone)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/renewal/history")
def renewal_history(user: dict = Depends(require_login)):
    import detail_renewal as dr
    return {'items': dr.history(user["username"])}


@router.post("/renewal/restore/{backup_id}")
def renewal_restore(backup_id: int, user: dict = Depends(require_login)):
    import detail_renewal as dr
    try:
        return dr.restore(user["username"], backup_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/meta")
def meta(user: dict = Depends(require_login)):
    return {'tones': dd.TONES, 'sections': dd.SECTION_TYPES, 'sources': dd.SOURCES,
            'categories': dd.CATEGORIES, 'is_admin': bool(user.get("is_admin")), 'kits': dd.list_kits()}


# ── 🏷 브랜드 키트 (E단계) — 목록은 누구나(선택용), 저장·삭제는 관리자 ──
@router.get("/kits")
def kits(user: dict = Depends(require_login)):
    return {'kits': dd.list_kits()}


@router.post("/kits")
def save_kit(kit: dict, user: dict = Depends(require_login)):
    _admin(user)
    try:
        return {'kit': dd.save_kit(kit)}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/kits/{kit_id}/delete")
def delete_kit(kit_id: str, user: dict = Depends(require_login)):
    _admin(user)
    dd.delete_kit(kit_id)
    return {'ok': True}


# ── 📈 성과 (F단계) — 디자인 등록·리뉴얼 전후 주문 비교 ──
@router.get("/performance")
def performance(days: int = 14, user: dict = Depends(require_login)):
    import detail_perf
    return detail_perf.report(user["username"], max(3, min(int(days), 60)))


# ── 관리자: 프롬프트 층·금지어·버전 ──
@router.get("/prompts")
def prompts(user: dict = Depends(require_login)):
    _admin(user)
    return {'cfg': dd.get_cfg(), 'default': dd.DEFAULT_CFG,
            'history': [{'version': h.get('version'), 'at': h.get('at'), 'by': h.get('by')}
                        for h in dd.history()]}


class SaveReq(BaseModel):
    layers: dict
    banned: List[str]


@router.post("/prompts")
def save_prompts(req: SaveReq, user: dict = Depends(require_login)):
    _admin(user)
    return {'cfg': dd.save_cfg(req.model_dump(), user["username"])}


@router.post("/prompts/rollback/{version}")
def rollback(version: int, user: dict = Depends(require_login)):
    _admin(user)
    try:
        return {'cfg': dd.rollback(version, user["username"])}
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.get("/prompts/preview")
def preview(source: str = "costco", cat: str = "food", user: dict = Depends(require_login)):
    """조립된 프롬프트 미리보기 — 예시 사실표로(관리자 확인용, AI 호출 없음)."""
    _admin(user)
    facts = dd.build_facts({'name': '(예시) 상품명', 'volume': '1kg', 'cat_full': '식품>예시',
                            'spec_rows': [['원재료명', '(예시)'], ['보관방법', '(예시)']]})
    system, usr = dd.build_prompt(dd.get_cfg(), source, cat, facts)
    return {'system': system, 'user': usr}
