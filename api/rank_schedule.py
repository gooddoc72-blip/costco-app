"""순위 자동 측정 예약 — 크롬 확장이 부른다(12/27).

GET  /api/ranks/schedule         → 코코비즈 화면에서 저장한 예약 {enabled, time, max_page, updated_at}
POST /api/ranks/schedule/status  ← 확장이 예약을 맞춘 뒤 지금 상태를 알린다
POST /api/ranks/schedule         ← 예약 저장(화면용, 본인 것)
확장은 Authorization: Bearer <sid> 로 부른다.
"""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

import rank_schedule as rs
from api.stock import require_login

router = APIRouter(prefix="/api/ranks/schedule", tags=["rank-schedule"])


@router.get("")
def get_schedule(user: dict = Depends(require_login)):
    return rs.get_schedule(user["username"])


class SchedReq(BaseModel):
    enabled: bool = False
    time: str = "09:00"
    max_page: int = 10


@router.post("")
def save_schedule(req: SchedReq, user: dict = Depends(require_login)):
    try:
        return rs.set_schedule(user["username"], req.enabled, req.time, req.max_page)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


class StatusReq(BaseModel):
    ext_version: str = ""
    enabled: bool = False
    time: str = ""
    max_page: Optional[int] = None
    next_run: str = ""
    last_run_date: str = ""
    applied_at: str = ""


@router.post("/status")
def report_status(req: StatusReq, user: dict = Depends(require_login)):
    return rs.record_status(user["username"], req.model_dump())
