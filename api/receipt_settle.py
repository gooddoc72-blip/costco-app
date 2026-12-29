"""영수증 정산 API — Next.js 새 화면(/m/receipt-settle)이 부른다.

처리는 전부 receipt_settle_service(→ 기존 receipt_settle·settle_core 함수)가 한다.
여기서는 로그인 확인과 입력 검사만 한다.

영수증 판독(특히 사진 AI 판독)은 한 장에 수십 초 걸려 nginx 대기 시간(60초)을 넘길 수 있다 —
트렌드 조사처럼 뒤에서 돌리고 화면은 /receipt/parse/{job}으로 진행을 본다. 파일은 base64로
받는다(api/auto_settle과 같은 이유).
"""
import base64
import threading
import uuid
from datetime import date, datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

import receipt_settle_service as svc
from api.billing import require_admin

router = APIRouter(prefix="/api/rsettle", tags=["receipt-settle"])

_JOBS = {}          # 판독 작업 — {job: {running, lines, result, error, started}}
_JOBS_MAX = 20


def _d(s: str) -> str:
    try:
        return str(date.fromisoformat(str(s)[:10]))
    except ValueError:
        raise HTTPException(status_code=400, detail=f"날짜 형식이 아닙니다: {s}")


class MatchReq(BaseModel):
    carry_days: int = 0


class RowAction(BaseModel):
    username: str
    order_no: str
    action: str                 # ok | unok | stock | cut | edit | fix
    qty: int | None = None
    amount: int | None = None
    memo: str | None = None
    pack: int | None = None            # fix — 묶음(주문 1건이 쓴 영수증 팩 수)
    costco_no: str | None = None       # fix — 그날 영수증 품목 번호로 바꾸기
    unit_price: int | None = None      # fix — 실단가(팩)
    save_pack: bool = False            # fix — 묶음을 상품DB에도 저장
    to_receipt: bool = False           # fix — 재고 출고 줄을 그날 영수증으로 산 것으로 바꾸기


class RowsReq(BaseModel):
    actions: list[RowAction]


class FinalizeReq(BaseModel):
    replace: bool = False


class UnmatchedDecision(BaseModel):
    username: str
    order_no: str
    how: str                    # stock | amount(영수증 없음 직접 입력) | receipt(판독 누락) | link | skip
    owner: str = ''
    costco_no: str = ''         # 직접 입력 — 상품번호(판독 누락이면 영수증에 이 번호로 줄 추가)
    qty: int | None = None
    amount: int | None = None
    memo: str = ''


class UnmatchedReq(BaseModel):
    decisions: list[UnmatchedDecision]


class AssignPick(BaseModel):
    costco_no: str
    packs: int
    memo: str = ''


class AssignReq(BaseModel):
    mode: str                   # bill | stock | return
    username: str = ''
    bill_stock: bool = True
    picks: list[AssignPick]


def _dump(m):
    return m.model_dump() if hasattr(m, 'model_dump') else m.dict()


class UpFile(BaseModel):
    name: str
    content_b64: str


class ParseReq(BaseModel):
    files: list[UpFile]
    fresh: bool = False         # 🔄 다시 판독 — 저장해 둔 판독 결과를 쓰지 않는다


class ReceiptRow(BaseModel):
    receipt_date: str = ''
    costco_no: str = ''
    name: str = ''
    qty: int = 1
    list_price: int = 0
    discount: int = 0
    unit_price: int = 0


class ReceiptReq(BaseModel):
    rows: list[ReceiptRow]


@router.get("/receipt/dates")
def receipt_dates(admin: dict = Depends(require_admin)):
    """영수증이 저장된 최근 30개 날짜 — 지난 영수증 불러오기."""
    return {'dates': svc.receipt_dates(30)}


@router.get("/day/{d}/receipt")
def receipt_get(d: str, admin: dict = Depends(require_admin)):
    """그 날짜에 저장된 영수증 줄 — 다시 열어 고치거나 확인할 때."""
    return {'rows': svc.saved_receipt(_d(d))}


@router.post("/receipt/parse")
def receipt_parse(req: ParseReq, admin: dict = Depends(require_admin)):
    """영수증 PDF·사진 판독 시작 — 저장하지 않는다. 결과는 /receipt/parse/{job}."""
    files = []
    for f in req.files:
        try:
            files.append((f.name, base64.b64decode(f.content_b64)))
        except Exception:
            raise HTTPException(status_code=400, detail=f"{f.name}: base64가 아닙니다")
    if not files:
        raise HTTPException(status_code=400, detail="파일이 없습니다")
    return {'job': _start_job(lambda log: svc.parse_files(files, log=log, fresh=req.fresh), admin)}


def _start_job(fn, admin):
    """오래 걸리는 일을 뒤에서 돌린다 — fn(log) 의 반환값이 result. 반환: 작업 번호"""
    job = uuid.uuid4().hex[:12]
    st = {'running': True, 'lines': [], 'result': None, 'error': '', 'started': datetime.now().strftime('%H:%M:%S')}
    _JOBS[job] = st
    for old in list(_JOBS)[:-_JOBS_MAX]:
        _JOBS.pop(old, None)

    def _go():
        try:
            import ai_service
            ai_service.set_current_user(admin['username'])   # 새 스레드 — AI 사용량 귀속
            st['result'] = fn(lambda m: st['lines'].append(m))
        except Exception as e:
            st['error'] = str(e)
        finally:
            st['running'] = False
    threading.Thread(target=_go, daemon=True).start()
    return job


@router.get("/receipt/parse/{job}")
@router.get("/job/{job}")
def job_status(job: str, admin: dict = Depends(require_admin)):
    st = _JOBS.get(job)
    if not st:
        raise HTTPException(status_code=404, detail="작업이 없습니다(서버가 다시 시작됐을 수 있습니다 — 다시 하세요)")
    return st


# ── 발송 파일 (누락 발송건) ─────────────────────────────────────
class DispatchSaveReq(BaseModel):
    date: str
    skip_existing: bool = True
    use_row_date: bool = True
    move_wrong_date: bool = True
    drop_combined: list = []         # 합배송 중 같이 안 나간 'username|order_no'


class UnknownAssign(BaseModel):
    idx: int
    username: str
    qty: int | None = None


class DispatchUnknownReq(DispatchSaveReq):
    assign: list[UnknownAssign]


class ManualRow(BaseModel):
    username: str
    order_no: str = ''
    tracking_no: str = ''
    recipient: str = ''
    product_name: str = ''
    qty: int = 1
    courier: str = ''


class ManualReq(BaseModel):
    date: str
    rows: list[ManualRow]


class ShipReq(BaseModel):
    date: str
    users: list[str]
    courier: str
    agree: bool = False


def _dsvc():
    import dispatch_service
    return dispatch_service


@router.post("/dispatch/preview")
def dispatch_preview(req: ParseReq, admin: dict = Depends(require_admin)):
    """발송 파일(엑셀·CSV) → 주문번호로 사용자 분류. 저장하지 않는다."""
    files = []
    for f in req.files:
        try:
            files.append((f.name, base64.b64decode(f.content_b64)))
        except Exception:
            raise HTTPException(status_code=400, detail=f"{f.name}: base64가 아닙니다")
    ds = _dsvc()
    p = ds.preview(files)
    if p.get('token'):
        p['summary'] = ds.summary(p['token'], p.get('default_date') or str(date.today()))
    p['couriers'] = ds.COURIERS
    return p


@router.get("/dispatch/{token}/summary")
def dispatch_summary(token: str, the_date: str = Query('', alias='date'), admin: dict = Depends(require_admin)):
    try:
        return _dsvc().summary(token, _d(the_date) if the_date else str(date.today()))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/dispatch/{token}/save")
def dispatch_save(token: str, req: DispatchSaveReq, admin: dict = Depends(require_admin)):
    try:
        return _dsvc().save(token, _d(req.date), req.skip_existing, req.use_row_date, req.move_wrong_date,
                            drop=[str(x) for x in (req.drop_combined or [])])
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/dispatch/{token}/unknown")
def dispatch_unknown(token: str, req: DispatchUnknownReq, admin: dict = Depends(require_admin)):
    try:
        return _dsvc().save_unknown(token, _d(req.date), [_dump(a) for a in req.assign],
                                    req.skip_existing, req.use_row_date, req.move_wrong_date)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/dispatch/manual")
def dispatch_manual(req: ManualReq, admin: dict = Depends(require_admin)):
    try:
        return _dsvc().manual(_d(req.date), [_dump(r) for r in req.rows])
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/dispatch/{token}/ship")
def dispatch_ship(token: str, req: ShipReq, admin: dict = Depends(require_admin)):
    """고른 사용자 스토어에 대신 발송처리 — 고객에게 발송 알림이 가고 되돌릴 수 없다. agree 필수."""
    if not req.agree:
        raise HTTPException(status_code=400, detail="되돌릴 수 없음을 확인해야 발송처리합니다.")
    if not req.users:
        raise HTTPException(status_code=400, detail="사용자를 고르세요.")
    ds = _dsvc()
    try:
        ds._get(token)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    dd = _d(req.date)
    return {'job': _start_job(lambda log: ds.ship(token, req.users, req.courier, dd, log=log), admin)}


@router.post("/day/{d}/receipt/check")
def receipt_check(d: str, req: ReceiptReq, admin: dict = Depends(require_admin)):
    """저장 전 점검 — 의심스러운 줄(수량·금액), 날짜를 채울 줄."""
    return svc.check_receipt(_d(d), [_dump(r) for r in req.rows])


@router.post("/day/{d}/receipt/save")
def receipt_save(d: str, req: ReceiptReq, admin: dict = Depends(require_admin)):
    """영수증 저장 — 그 날짜(들)를 통째로 교체. 저장 뒤 다시 매칭해야 반영된다."""
    try:
        return svc.save_receipt(_d(d), [_dump(r) for r in req.rows], by=admin['username'])
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/day/{d}/receipt/delete")
def receipt_delete(d: str, admin: dict = Depends(require_admin)):
    """그 날짜 저장된 영수증 삭제 — 다시 올려 저장하고 다시 매칭해야 한다."""
    return svc.delete_receipt(_d(d), by=admin['username'])


@router.get("/day/{d}")
def day(d: str, admin: dict = Depends(require_admin)):
    return svc.view(_d(d))


@router.post("/day/{d}/match")
def match(d: str, req: MatchReq, admin: dict = Depends(require_admin)):
    ds = _d(d)
    svc.run_match(ds, by=admin['username'], carry_days=max(0, min(30, req.carry_days)))
    return svc.view(ds)


@router.post("/day/{d}/rows")
def rows(d: str, req: RowsReq, admin: dict = Depends(require_admin)):
    ds = _d(d)
    try:
        r = svc.row_actions(ds, [a.model_dump() if hasattr(a, 'model_dump') else a.dict()
                                 for a in req.actions], by=admin['username'])
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {'result': r, **svc.view(ds)}


@router.post("/day/{d}/unmatched")
def unmatched(d: str, req: UnmatchedReq, admin: dict = Depends(require_admin)):
    """영수증에 없는 발송건 처리 — 재고 출고(보유자)·금액 지정·후보 연결·청구 안 함."""
    ds = _d(d)
    try:
        r = svc.apply_unmatched(ds, [_dump(x) for x in req.decisions], by=admin['username'])
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {'result': r, **svc.view(ds)}


@router.post("/day/{d}/assign")
def assign(d: str, req: AssignReq, admin: dict = Depends(require_admin)):
    """남은 영수증 품목 — 그 사람에게 청구·그 사람 재고로 입고·반품요청."""
    ds = _d(d)
    try:
        r = svc.apply_assign(ds, req.mode, req.username, [_dump(x) for x in req.picks],
                             bill_stock=req.bill_stock, by=admin['username'])
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {'result': r, **svc.view(ds)}


@router.post("/day/{d}/finalize")
def finalize(d: str, req: FinalizeReq, admin: dict = Depends(require_admin)):
    ds = _d(d)
    try:
        return svc.finalize(ds, by=admin['username'], replace=req.replace)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


# ── ① 발송 현황 (rsettle_dispatch_ops) ─────────────────────────
import rsettle_dispatch_ops as _dops


def _dop(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


class OnOffReq(BaseModel):
    on: bool


class UsersReq(BaseModel):
    usernames: list[str] = []


class DoneOrder(BaseModel):
    order_no: str
    recipient: str = ''
    product_name: str = ''
    tracking_no: str = ''


class MarkDoneReq(BaseModel):
    username: str
    orders: list[DoneOrder]


class OnlinePick(BaseModel):
    order_no: str
    qty: int = 1
    unit_price: int = 0
    memo: str = ''


class OnlineMarkReq(BaseModel):
    username: str
    picks: list[OnlinePick]


class OnlineKey(BaseModel):
    username: str
    order_no: str


class OnlineUnmarkReq(BaseModel):
    items: list[OnlineKey]


class MoveReq(BaseModel):
    username: str
    order_nos: list[str]
    from_date: str
    to_date: str


@router.get("/day/{d}/dispatch")
def disp_overview(d: str, admin: dict = Depends(require_admin)):
    return _dop(_dops.overview, d)


@router.get("/day/{d}/dispatch/pending")
def disp_pending(d: str, username: str = Query(...), admin: dict = Depends(require_admin)):
    return _dop(_dops.pending, username, d)


@router.get("/day/{d}/dispatch/sent")
def disp_sent(d: str, username: str = Query(...), admin: dict = Depends(require_admin)):
    return {'rows': _dop(_dops.dispatched, username, d)}


@router.get("/dispatch-dates")
def disp_dates(username: str = Query(...), admin: dict = Depends(require_admin)):
    return {'dates': _dop(_dops.dispatch_dates, username)}


@router.post("/day/{d}/include-self")
def disp_include_self(d: str, req: OnOffReq, admin: dict = Depends(require_admin)):
    return _dop(_dops.set_include_self, d, req.on)


@router.post("/day/{d}/dispatch/pull")
def disp_pull(d: str, req: UsersReq, admin: dict = Depends(require_admin)):
    return _dop(_dops.pull_naver, d, req.usernames)


@router.post("/day/{d}/dispatch/mark")
def disp_mark(d: str, req: MarkDoneReq, admin: dict = Depends(require_admin)):
    return _dop(_dops.mark_dispatched, req.username, d, [_dump(o) for o in req.orders])


class UnmarkReq(BaseModel):
    username: str
    order_nos: list


@router.post("/day/{d}/dispatch/unmark")
def disp_unmark(d: str, req: UnmarkReq, admin: dict = Depends(require_admin)):
    """잘못 들어간 발송 기록 빼기(실제로 안 나간 주문) — 그 발송이 뺀 재고도 되돌린다."""
    return _dop(_dops.unmark_dispatched, req.username, d, [str(o) for o in req.order_nos])


@router.post("/day/{d}/online/mark")
def online_mark(d: str, req: OnlineMarkReq, admin: dict = Depends(require_admin)):
    return _dop(_dops.online_mark, req.username, d, [_dump(p) for p in req.picks],
                by=admin['username'])


@router.post("/day/{d}/online/unmark")
def online_unmark(d: str, req: OnlineUnmarkReq, admin: dict = Depends(require_admin)):
    return _dop(_dops.online_unmark, d, [_dump(x) for x in req.items], by=admin['username'])


@router.post("/dispatch/move")
def disp_move(req: MoveReq, admin: dict = Depends(require_admin)):
    return _dop(_dops.move_dates, req.username, req.order_nos, req.to_date, req.from_date)


# ── ↩️ 반품요청 (rsettle_extra_ops) ─────────────────────────────
import rsettle_extra_ops as _xops


class IdsReq(BaseModel):
    ids: list[int]


@router.get("/day/{d}/returns")
def ret_list(d: str, admin: dict = Depends(require_admin)):
    return _dop(_xops.returns, d)


@router.post("/day/{d}/returns/done")
def ret_done(d: str, req: IdsReq, admin: dict = Depends(require_admin)):
    r = _dop(_xops.returns_done, req.ids, by=admin['username'])
    return {**r, **_dop(_xops.returns, d)}


@router.post("/day/{d}/returns/cancel")
def ret_cancel(d: str, req: IdsReq, admin: dict = Depends(require_admin)):
    r = _dop(_xops.returns_cancel, d, req.ids)
    return {**r, **_dop(_xops.returns, d)}


# ── ✏️ 매칭 수정 확장 — 수동 매칭 · 관리자 항목 추가 ─────────────────
class ManualPick(BaseModel):
    username: str
    order_no: str
    costco_no: str
    qty: int = 1
    amount: int = 0


class ManualReq(BaseModel):
    picks: list[ManualPick]


class AdminAddReq(BaseModel):
    username: str
    costco_no: str = ''
    name: str = ''
    qty: int = 1
    amount: int = 0
    memo: str = ''


@router.post("/day/{d}/manual-match")
def manual_match(d: str, req: ManualReq, admin: dict = Depends(require_admin)):
    ds = _d(d)
    r = _dop(svc.manual_match, ds, [_dump(p) for p in req.picks], by=admin['username'])
    return {'result': r, **svc.view(ds)}


@router.post("/day/{d}/admin-add")
def admin_add(d: str, req: AdminAddReq, admin: dict = Depends(require_admin)):
    ds = _d(d)
    r = _dop(svc.admin_add, ds, req.username, req.costco_no, req.name, req.qty, req.amount, req.memo,
             by=admin['username'])
    return {'result': r, **svc.view(ds)}


@router.get("/day/{d}/finalize/preview")
def finalize_preview(d: str, admin: dict = Depends(require_admin)):
    return _dop(_xops.finalize_preview, d)
