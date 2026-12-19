"""정산·청구 API — Streamlit '정산·청구' 화면을 새 화면(/m/billing)으로 옮기는 백엔드.

계산과 저장은 **기존 파이썬 함수를 그대로** 부른다(db_settle·db_deposit). 같은 돈
계산을 화면 쪽(TypeScript)에 다시 짜면 두 곳의 금액이 갈라진다 — 모바일 영수증
'매입가 반영'이 영수증 기록을 안 남겨 PC와 어긋난 일이 그 예다.

여기서 하는 일은 Streamlit 화면(pages_lib/settle_billing_page.py)의 버튼과 1:1이다.
  · 일별: 정산리스트 · 품목 내역 · 청구 · 입금완료 · 입금완료 취소 · 예치금 차감
  · 예치금: 잔액 현황 · 판매자별 내역(누적 잔액) · 예치 등록
  · 미입금자
관리자 전용.
"""
import re
from datetime import date, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

import db_settle as _ds
import db_deposit as _dep
from db import get_session_user, get_user_info, get_all_users, get_receipt_items_by_date

router = APIRouter(prefix="/api/billing", tags=["billing"])

#: Streamlit 화면과 같은 표시 — 예치금으로 결제된 청구서 메모
DEP_MEMO = '예치금 차감'


def _token(request: Request) -> str:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return request.cookies.get("sid") or request.query_params.get("sid") or ""


def require_admin(request: Request) -> dict:
    username = get_session_user(_token(request))
    if not username:
        raise HTTPException(status_code=401, detail="로그인이 필요합니다")
    info = get_user_info(username) or {"username": username, "is_admin": 0}
    if not info.get("is_admin"):
        raise HTTPException(status_code=403, detail="관리자 전용")
    return info


def _names() -> dict:
    return {u['username']: (u.get('display_name') or u['username']) for u in get_all_users()}


def _i(v) -> int:
    try:
        return int(float(v or 0))
    except (TypeError, ValueError):
        return 0


def _check_date(d: str) -> str:
    try:
        return str(date.fromisoformat(str(d)[:10]))
    except ValueError:
        raise HTTPException(status_code=400, detail=f"날짜 형식이 아닙니다: {d}")


# ── 일별 ─────────────────────────────────────────────────────
@router.get("/day/{settle_date}")
def day(settle_date: str, admin: dict = Depends(require_admin)):
    """그날 정산리스트 — 사람별 청구서 + 예치금 잔액·차감 여부 + 합계."""
    ds = _check_date(settle_date)
    names = _names()
    invs = _ds.list_invoices(ds) or []
    bal = _dep.balances()
    ded = _dep.deducted_map(ds)
    rows = [{
        'username': i['username'], 'name': names.get(i['username'], i['username']),
        'status': i['status'], 'item_count': _i(i['item_count']),
        'total_amount': _i(i['total_amount']), 'paid_amount': _i(i['paid_amount']),
        'pay_method': ('deposit' if i['username'] in ded
                       else ('account' if i['status'] == 'paid' else '')),
        'deducted': _i(ded.get(i['username'])),
        'balance': _i(bal.get(i['username'], 0)),
        'billed_at': str(i.get('billed_at') or '')[:16],
        'paid_at': str(i.get('paid_at') or '')[:16],
        'memo': str(i.get('memo') or ''),
    } for i in invs]
    _sum = lambda st, k='total_amount': sum(r[k] for r in rows if r['status'] == st)
    return {
        'date': ds,
        'rows': rows,
        'summary': {
            'total': sum(r['total_amount'] for r in rows), 'users': len(rows),
            'draft': _sum('draft'), 'draft_n': sum(r['status'] == 'draft' for r in rows),
            'billed': _sum('billed'), 'billed_n': sum(r['status'] == 'billed' for r in rows),
            'paid': _sum('paid', 'paid_amount'), 'paid_n': sum(r['status'] == 'paid' for r in rows),
            'deposit_n': len(ded),
        },
        'recent': [{'date': r['settle_date'], 'users': _i(r['users']), 'total': _i(r['total']),
                    'paid': _i(r.get('paid'))} for r in (_ds.settled_dates(limit=14) or [])],
    }


def _receipt_price_map(items):
    """{(영수증날짜, 코스트코번호): 영수증 줄} — 정가·할인 표시용(Streamlit과 같은 규칙)."""
    out = {}
    for rd in {str(it.get('receipt_date') or '') for it in (items or [])}:
        if not rd:
            continue
        try:
            for ri in (get_receipt_items_by_date('', rd) or []):
                out[(rd, str(ri.get('상품번호') or ''))] = ri
        except Exception:
            continue
    return out


@router.get("/day/{settle_date}/items/{username}")
def day_items(settle_date: str, username: str, admin: dict = Depends(require_admin)):
    """청구 근거 — 그 사람 그날 품목(정가·팩당 할인 포함)."""
    ds = _check_date(settle_date)
    items = _ds.get_items(ds, username=username) or []
    rmap = _receipt_price_map(items)
    out = []
    for it in items:
        ri = rmap.get((str(it.get('receipt_date') or ''), str(it.get('product_no') or ''))) or {}
        lp, pu = _i(ri.get('정가단가')), _i(ri.get('단가'))
        out.append({
            'id': _i(it['id']),
            'source': _ds.SOURCE_LABEL.get(it['source'], it['source']),
            'product_name': str(it['product_name'] or ''),
            'product_no': str(it['product_no'] or ''),
            'qty': _i(it['qty']) or 1,
            'list_price': lp,
            'discount_per_pack': max(0, lp - pu) if (lp and pu) else 0,
            'unit_price': _i(it['unit_price']), 'amount': _i(it['amount']),
            'order_no': str(it['order_no'] or ''), 'memo': str(it.get('memo') or ''),
        })
    inv = _ds.get_invoice(ds, username) or {}
    return {'date': ds, 'username': username, 'items': out,
            'goods_total': sum(r['amount'] for r in out),
            'invoice_total': _i(inv.get('total_amount')),
            'status': inv.get('status') or '',
            'money': _day_money(ds, username, inv)}


_ORDER_RE = re.compile(r"\[주문 ([^\]]+)\]")
_DATE_RE = re.compile(r"(\d{4}-\d{2}-\d{2})")
_CREDIT_RE = re.compile(r"·\s*(.+?)\s+(\d+)개\s*·\s*판매자\s+(\S+)")


def _stock_credits_by_day(username: str) -> dict:
    """{정산일: [{order_no, product_name, qty, buyer, amount}]} — 내 재고를 남이 써서 받은 돈.

    원장에는 주문 1건이 '적립 → 정산 취소(−) → 보정 재적립'처럼 여러 줄로 남는다.
    주문번호로 묶어 **남은 합**만 본다(0이면 결국 안 받은 것).
    어느 날 정산분인지: 정산일 칸 → 없으면 메모의 날짜(보정 줄) → 없으면 기록일.
    """
    rows = [r for r in (_dep.ledger(username=username, limit=5000) or [])
            if r.get('kind') == 'stock_credit']
    rows.sort(key=lambda x: (str(x['tx_date']), int(x['id'])))
    by_order = {}
    for r in rows:
        m = _ORDER_RE.search(str(r.get('memo') or ''))
        if not m:
            continue
        o = by_order.setdefault(m.group(1).strip(), {'amount': 0, 'last': None})
        o['amount'] += _i(r['amount'])
        if _i(r['amount']) > 0:
            o['last'] = r
    out = {}
    for ono, o in by_order.items():
        r = o['last']
        if o['amount'] <= 0 or r is None:
            continue
        memo = str(r.get('memo') or '')
        d = str(r.get('settle_date') or '')[:10]
        if not d:
            md = _DATE_RE.search(_ORDER_RE.sub('', memo))
            d = md.group(1) if md else str(r['tx_date'])[:10]
        mc = _CREDIT_RE.search(memo)
        out.setdefault(d, []).append({
            'order_no': ono, 'amount': o['amount'],
            'product_name': mc.group(1).strip() if mc else '',
            'qty': int(mc.group(2)) if mc else 1,
            'buyer': mc.group(3).strip() if mc else '',
        })
    return out


def _day_money(ds: str, username: str, inv: dict) -> dict:
    """청구서 아래 '돈 정리' — 이 날 낸 돈 · 내 재고 판매 적립 · 이날 결과 · 지금 잔액.

    계산은 원장 값을 그대로 모으기만 한다(새 금액을 만들지 않는다).
    """
    total = _i(inv.get('total_amount'))
    status = str(inv.get('status') or '')
    dep = _i(_dep.deducted_map(ds).get(username))
    acct = _i(inv.get('paid_amount')) if (status == 'paid' and not dep) else 0
    try:
        credits = _stock_credits_by_day(username).get(ds, [])
    except Exception:
        credits = []
    names = _names()
    for c in credits:
        c['buyer_name'] = names.get(c['buyer'], c['buyer'])
    credit_sum = sum(c['amount'] for c in credits)
    return {
        'total': total, 'status': status,
        'deposit_paid': dep, 'account_paid': acct,
        'left': max(0, total - dep - acct) if status != 'draft' else total,
        'credits': credits, 'credit_sum': credit_sum,
        'day_net': credit_sum - dep,
        'balance_now': _i(_dep.balances().get(username, 0)),
    }


# ── 일별: 재고 보유자 적립 · 청구 전 초기화 · 품목 고치기/빼기 · 영수증 원본 ──
@router.get("/day/{settle_date}/stock-credits")
def day_stock_credits(settle_date: str, admin: dict = Depends(require_admin)):
    """그날 남의 재고를 쓴(빌려 출고 포함) 주문 → 보유자 적립 현황. 청구액과 적립액이 다르면 확인 대상."""
    ds = _check_date(settle_date)
    names = _names()
    rows = _dep.stock_credits_for_day(ds) or []
    return {'rows': [{**r, 'owner_name': names.get(r['owner'], r['owner']),
                      'seller_name': names.get(r['seller'], r['seller'])} for r in rows]}


@router.post("/day/{settle_date}/reset-drafts")
def reset_drafts(settle_date: str, admin: dict = Depends(require_admin)):
    """청구 전(draft) 정산만 지운다 — 청구됨·입금완료는 남긴다(사용자가 이미 본 금액)."""
    ds = _check_date(settle_date)
    n, kept = _ds.delete_settlement(ds, only_status=('draft',))
    names = _names()
    return {'deleted': _i(n), 'kept': [names.get(u, u) for u in (kept or [])]}


class ItemIdsReq(BaseModel):
    ids: list[int]


def _items_of(ds: str, username: str, ids) -> list:
    """그 날짜·그 사람 품목인지 확인하고 돌려준다 — 다른 날 품목 id가 섞여 들어오지 않게."""
    mine = {int(it['id']): it for it in (_ds.get_items(ds, username=username) or [])}
    bad = [i for i in ids if int(i) not in mine]
    if bad:
        raise HTTPException(status_code=400, detail=f"이 날짜·판매자의 품목이 아닙니다: {bad}")
    return [mine[int(i)] for i in ids]


@router.post("/day/{settle_date}/items/{username}/delete")
def items_delete(settle_date: str, username: str, req: ItemIdsReq, admin: dict = Depends(require_admin)):
    """🗑 청구에서 빼기 — 그 주문은 영수증 정산에서 다시 매칭 대상이 된다."""
    ds = _check_date(settle_date)
    if not req.ids:
        raise HTTPException(status_code=400, detail="품목을 고르세요")
    _items_of(ds, username, req.ids)
    n = _ds.delete_items_by_id([int(i) for i in req.ids])
    return {'deleted': _i(n)}


@router.get("/day/{settle_date}/edit-options/{username}")
def edit_options(settle_date: str, username: str, product_nos: str = '',
                 admin: dict = Depends(require_admin)):
    """고치기 선택지 — 그 상품번호 재고 보유자(남은 수량·구입가) · 그날 영수증 품목."""
    ds = _check_date(settle_date)
    names = _names()
    nos = {x.strip() for x in product_nos.split(',') if x.strip()}
    have = {}
    try:
        import db_inventory as _inv
        for r in (_inv.get_stock_summary() or []):
            if str(r['product_no']) in nos:
                a = have.setdefault(str(r['owner']), {'qty_left': 0, 'unit_cost': 0})
                a['qty_left'] += _i(r['qty_left'])
                a['unit_cost'] = max(a['unit_cost'], _i(r['unit_cost']))
    except Exception:
        pass
    rc = {}
    for r in (get_receipt_items_by_date(username, ds) or []):
        c = str(r.get('상품번호') or '').strip()
        if c and _i(r.get('단가')) > 0:
            a = rc.setdefault(c, {'costco_no': c, 'name': str(r.get('상품명') or ''), 'qty': 0,
                                  'price': _i(r['단가'])})
            a['qty'] += _i(r.get('수량')) or 1
    holders = sorted(({'owner': o, 'name': names.get(o, o), **v} for o, v in have.items()),
                     key=lambda x: -x['qty_left'])
    return {'holders': holders, 'receipt': list(rc.values()),
            'users': sorted(({'username': u, 'name': n} for u, n in names.items()),
                            key=lambda x: x['name'])}


class EditSpec(BaseModel):
    id: int
    mode: str                         # stock | receipt | manual
    owner: str = ''
    amount: Optional[int] = None
    manual: bool = False
    stock_no: str = ''
    stock_qty: Optional[int] = None   # 일부만 재고에서 나감
    costco_no: str = ''
    unit_price: Optional[int] = None
    receipt_qty: Optional[int] = None
    memo: str = ''


class EditReq(BaseModel):
    specs: list[EditSpec]
    expect: Optional[list[str]] = None


def _spec_dicts(ds: str, username: str, specs: list) -> list:
    """화면 요청 → settle_edit spec(Streamlit과 같은 모양). 쓰지 않는 키는 넣지 않는다."""
    _items_of(ds, username, [s.id for s in specs])
    out = []
    for s in specs:
        if s.mode == 'stock':
            d = {'id': s.id, 'mode': 'stock', 'owner': s.owner, 'amount': s.amount,
                 'manual': bool(s.manual), 'stock_no': s.stock_no}
            if s.stock_qty is not None:
                d.update(stock_qty=int(s.stock_qty), costco_no=s.costco_no,
                         unit_price=_i(s.unit_price), receipt_qty=_i(s.receipt_qty))
        elif s.mode == 'receipt':
            d = {'id': s.id, 'mode': 'receipt', 'costco_no': s.costco_no,
                 'unit_price': _i(s.unit_price), 'receipt_qty': _i(s.receipt_qty)}
        elif s.mode == 'manual':
            d = {'id': s.id, 'mode': 'manual', 'amount': _i(s.amount), 'memo': s.memo}
        else:
            raise HTTPException(status_code=400, detail=f"모르는 처리: {s.mode}")
        out.append(d)
    return out


class _Sig:
    """미리보기 sig(중첩 튜플)를 화면에 문자열로 보냈다가 그대로 비교한다 — 그 사이 재고·정산이
    바뀌었으면 apply가 아무것도 바꾸지 않는다(Streamlit과 같은 안전장치)."""
    def __init__(self, s): self.s = s
    def __eq__(self, other): return repr(other) == self.s
    def __ne__(self, other): return not self.__eq__(other)
    __hash__ = None


def _edit_out(res: list) -> list:
    out = []
    for r in res:
        if r.get('err'):
            out.append({'id': r['id'], 'err': r['err']})
            continue
        out.append({'id': r['id'], 'name': r['name'], 'what': r['what'], 'owner': r['owner'],
                    'before': _i(r['before']), 'after': _i(r['after']), 'warn': list(r.get('warn') or []),
                    'net': [{'kind': k[0], 'who': k[1], 'v': _i(v)} for k, v in (r.get('net') or {}).items()],
                    'sig': repr(r['sig'])})
    return out


@router.post("/day/{settle_date}/items/{username}/edit/preview")
def edit_preview(settle_date: str, username: str, req: EditReq, admin: dict = Depends(require_admin)):
    """고치기 미리보기 — 실제로 해 보고 되돌린 값이라 저장 결과와 같다."""
    import settle_edit as _se
    ds = _check_date(settle_date)
    return {'rows': _edit_out(_se.preview(_spec_dicts(ds, username, req.specs), by=admin['username']))}


@router.post("/day/{settle_date}/items/{username}/edit/apply")
def edit_apply(settle_date: str, username: str, req: EditReq, admin: dict = Depends(require_admin)):
    """고치기 저장 — 전부 되거나 전부 안 된다. 미리보기 뒤에 바뀌었으면 409."""
    import settle_edit as _se
    ds = _check_date(settle_date)
    specs = _spec_dicts(ds, username, req.specs)
    try:
        res = _se.apply(specs, by=admin['username'],
                        expect=[_Sig(x) for x in req.expect] if req.expect is not None else None)
    except _se.EditError as e:
        raise HTTPException(status_code=409, detail=f"저장하지 않았습니다 — {e}")
    return {'rows': _edit_out(res),
            'change': sum(_i(r['after']) - _i(r['before']) for r in res)}


@router.get("/day/{settle_date}/receipt-original/{username}")
def receipt_original(settle_date: str, username: str, admin: dict = Depends(require_admin)):
    """그날 영수증 원본 전체 — 이 사람 청구에 붙은 품목은 mine 수량이 있다."""
    ds = _check_date(settle_date)
    items = _ds.get_items(ds, username=username) or []
    rdates = sorted({str(it.get('receipt_date') or '') for it in items if it.get('receipt_date')}) or [ds]
    mine = {}
    for it in items:
        k = (str(it.get('receipt_date') or ds), str(it.get('product_no') or ''))
        mine[k] = mine.get(k, 0) + (_i(it.get('qty')) or 1)
    out = []
    for rd in rdates:
        rows = []
        for r in (get_receipt_items_by_date('', rd) or []):
            no = str(r.get('상품번호') or '')
            rows.append({'product_no': no, 'name': str(r.get('상품명') or ''),
                         'qty': _i(r.get('수량')), 'mine': mine.get((rd, no), 0),
                         'list_price': _i(r.get('정가단가')), 'discount': _i(r.get('할인')),
                         'unit_price': _i(r.get('단가')),
                         'amount': _i(r.get('단가')) * _i(r.get('수량'))})
        rows.sort(key=lambda x: not x['mine'])
        out.append({'receipt_date': rd, 'rows': rows})
    return {'receipts': out}


# ── 📆 월별 정리 · 📚 정산 이력 ──
def _check_ym(ym: str) -> tuple:
    import calendar
    if not re.fullmatch(r"\d{4}-\d{2}", ym or '') or not 1 <= int(ym[5:7]) <= 12:
        raise HTTPException(status_code=400, detail="년월 형식이 올바르지 않습니다 (예: 2026-09)")
    last = calendar.monthrange(int(ym[:4]), int(ym[5:7]))[1]
    return '%s-01' % ym, '%s-%02d' % (ym, last), last


def _ship_counts(users: list, ym: str, last: int) -> dict:
    """{(user, date): 발송건} — 택배비 청구와 같은 기준(주문번호 중복 제거·온라인몰 제외)."""
    out = {}
    try:
        import settle_core as _sc
        for d in range(1, last + 1):
            dt = '%s-%02d' % (ym, d)
            for u, f in (_sc.fees_for_users(users, dt) or {}).items():
                c = _i(f.get('ship_count'))
                if c:
                    out[(u, dt)] = c
    except Exception:
        pass
    return out


@router.get("/month/{ym}")
def month(ym: str, admin: dict = Depends(require_admin)):
    """그달 판매자별 청구·입금·발송건 + 온라인몰 직배송(카드 명세서와 맞춰 보는 자리)."""
    f, t, last = _check_ym(ym)
    names = _names()
    summ = _ds.monthly_summary(ym) or {}
    ship = _ship_counts(list(summ), ym, last)
    rows = [{'username': u, 'name': names.get(u, u), 'total': _i(e['total']), 'paid': _i(e['paid']),
             'unpaid': _i(e['unpaid']), 'days': _i(e['days']),
             'ship': sum(v for (uu, _d), v in ship.items() if uu == u)}
            for u, e in sorted(summ.items(), key=lambda kv: -kv[1]['total'])]
    online = []
    try:
        import db_online_purchase as _op
        for r in sorted(_op.list_range(f, t) or [], key=lambda x: (str(x.get('settle_date') or ''), str(x.get('username') or ''))):
            u = str(r.get('username') or '')
            online.append({'settle_date': str(r.get('settle_date') or ''), 'username': u, 'name': names.get(u, u),
                           'order_no': str(r.get('order_no') or ''), 'recipient': str(r.get('recipient') or ''),
                           'product_name': str(r.get('product_name') or ''), 'qty': _i(r.get('qty')) or 1,
                           'unit_price': _i(r.get('unit_price')), 'amount': _i(r.get('amount')),
                           'memo': str(r.get('memo') or '')})
    except Exception:
        pass
    from db import get_global_setting
    try:
        actual = int(float(get_global_setting('online_actual_%s' % ym) or 0))
    except (TypeError, ValueError):
        actual = 0
    return {'ym': ym, 'rows': rows, 'online': online, 'online_actual': actual}


class AmountReq(BaseModel):
    amount: int


@router.post("/month/{ym}/online-actual")
def month_online_actual(ym: str, req: AmountReq, admin: dict = Depends(require_admin)):
    """실제 온라인몰 결제액(카드 명세서 합계)을 적어 둔다 — 차액이 늘 보이게."""
    _check_ym(ym)
    from db import set_global_setting
    set_global_setting('online_actual_%s' % ym, str(max(0, int(req.amount))))
    return {'ok': True}


@router.get("/month/{ym}/user/{username}")
def month_user(ym: str, username: str, admin: dict = Depends(require_admin)):
    """한 판매자의 그달 — 일별 청구·결제수단 · 예치금 흐름 · 품목."""
    f, t, last = _check_ym(ym)
    invs = _ds.list_invoices(f, t, username=username) or []
    try:
        spd = set(_dep.spend_dates(username) or [])
    except Exception:
        spd = set()
    ship = _ship_counts([username], ym, last) if invs else {}

    def pay(i):
        d = str(i['settle_date'])
        if d in spd:
            return 'deposit'
        if i['status'] == 'paid':
            return 'account'
        return 'unpaid' if i['status'] == 'billed' else 'draft'
    days = [{'settle_date': str(i['settle_date']), 'status': i['status'], 'pay': pay(i),
             'item_count': _i(i['item_count']), 'total': _i(i['total_amount']), 'paid_amount': _i(i['paid_amount']),
             'ship': ship.get((username, str(i['settle_date'])), 0),
             'billed_at': str(i['billed_at'] or '')[:16], 'paid_at': str(i['paid_at'] or '')[:16]}
            for i in sorted(invs, key=lambda x: str(x['settle_date']))]
    try:
        mt = _dep.totals(date_from=f, date_to=t, username=username)
    except Exception:
        mt = {'charged': 0, 'spent': 0, 'net': 0}
    try:
        bal = _dep.balance(username)
    except Exception:
        bal = 0
    acct = sum(_i(i['paid_amount']) for i in invs if i['status'] == 'paid' and str(i['settle_date']) not in spd)
    try:
        lg = _dep.ledger(username=username, date_from=f, date_to=t) or []
    except Exception:
        lg = []
    ledger = [{'tx_date': str(r['tx_date']), 'kind': _dep.KIND_LABEL.get(r['kind'], r['kind']), 'amount': _i(r['amount']),
               'settle_date': str(r['settle_date'] or ''), 'memo': str(r['memo'] or ''), 'by': str(r['created_by'] or '')}
              for r in sorted(lg, key=lambda x: (str(x['tx_date']), int(x['id'])))]
    items = [{'settle_date': str(it['settle_date']), 'source': _ds.SOURCE_LABEL.get(it['source'], it['source']),
              'product_name': str(it['product_name'] or ''), 'product_no': str(it['product_no'] or ''),
              'qty': _i(it['qty']) or 1, 'unit_price': _i(it['unit_price']), 'amount': _i(it['amount']),
              'order_no': str(it['order_no'] or '')}
             for it in (_ds.get_items_range(f, t, username=username) or [])]
    return {'username': username, 'name': _names().get(username, username), 'days': days,
            'deposit': {'charged': _i(mt.get('charged')), 'spent': _i(mt.get('spent')), 'account': acct,
                        'net': _i(mt.get('net')), 'balance': _i(bal)},
            'ledger': ledger, 'items': items}


@router.get("/history")
def history(admin: dict = Depends(require_admin)):
    """정산 이력(최근 30일) — 날짜별 청구서와 청구 근거(영수증·재고·수동) 분해."""
    names = _names()
    out = []
    for b in (_ds.settled_dates(limit=30) or []):
        d = str(b['settle_date'])
        invs = [{'username': i['username'], 'name': names.get(i['username'], i['username']),
                 'status': i['status'], 'item_count': _i(i['item_count']), 'total': _i(i['total_amount'])}
                for i in (_ds.list_invoices(d) or [])]
        basis = {}
        for it in (_ds.get_items(d) or []):
            e = basis.setdefault(it['username'], {})
            k = _ds.SOURCE_LABEL.get(it['source'], it['source'])
            c = e.setdefault(k, [0, 0])
            c[0] += 1
            c[1] += _i(it['amount'])
        out.append({'settle_date': d, 'users': _i(b['users']), 'total': _i(b['total']),
                    'billed': _i(b['billed']), 'paid': _i(b['paid']), 'invoices': invs,
                    'basis': [{'name': names.get(u, u), 'by': {k: {'n': v[0], 'amount': v[1]} for k, v in e.items()}}
                              for u, e in sorted(basis.items())]})
    return {'dates': out}


@router.post("/history/{settle_date}/cancel")
def history_cancel(settle_date: str, admin: dict = Depends(require_admin)):
    """이 날짜 정산 취소 — 품목·청구서를 지운다. 입금완료 사용자는 남는다."""
    ds = _check_date(settle_date)
    n, kept = _ds.delete_settlement(ds)
    names = _names()
    return {'deleted': _i(n), 'kept': [names.get(u, u) for u in (kept or [])]}


@router.post("/history/cleanup-orphans")
def history_cleanup(admin: dict = Depends(require_admin)):
    """사용자가 지운(이제 없는) 주문을 정산 내역에서 정리."""
    from receipt_settle import cleanup_orphan_settlements
    r = cleanup_orphan_settlements() or {}
    return {'removed': _i(r.get('removed')), 'checked': _i(r.get('checked'))}


class BillReq(BaseModel):
    usernames: list[str]


@router.post("/day/{settle_date}/bill")
def bill(settle_date: str, req: BillReq, admin: dict = Depends(require_admin)):
    """청구 — 청구 전(draft)인 사람만 청구됨으로. 0원은 Streamlit처럼 제외."""
    ds = _check_date(settle_date)
    draft = {i['username']: _i(i['total_amount'])
             for i in (_ds.list_invoices(ds) or []) if i['status'] == 'draft'}
    targets = [u for u in req.usernames if draft.get(u, 0) > 0]
    if not targets:
        raise HTTPException(status_code=400, detail="청구할 대상이 없습니다(청구 전·0원 초과만)")
    n = _ds.mark_billed(ds, usernames=targets, by=admin['username'])
    return {'billed': n, 'amount': sum(draft[u] for u in targets)}


class PaidRow(BaseModel):
    username: str
    paid_amount: Optional[int] = None
    memo: str = ''


class PaidReq(BaseModel):
    rows: list[PaidRow]


@router.post("/day/{settle_date}/paid")
def paid(settle_date: str, req: PaidReq, admin: dict = Depends(require_admin)):
    """입금완료 — 청구됨(billed)인 사람만. 금액이 다르면 부분 입금."""
    ds = _check_date(settle_date)
    billed = {i['username']: _i(i['total_amount'])
              for i in (_ds.list_invoices(ds) or []) if i['status'] == 'billed'}
    done = []
    for r in req.rows:
        if r.username not in billed:
            continue
        amt = billed[r.username] if r.paid_amount is None else max(0, int(r.paid_amount))
        _ds.mark_paid(ds, r.username, paid_amount=amt, memo=r.memo or '')
        done.append(r.username)
    if not done:
        raise HTTPException(status_code=400, detail="입금 처리할 청구가 없습니다(청구됨 상태만)")
    return {'paid': len(done)}


class UnpayReq(BaseModel):
    username: str


@router.post("/day/{settle_date}/unpay")
def unpay(settle_date: str, req: UnpayReq, admin: dict = Depends(require_admin)):
    """입금완료 취소 — 청구서와 예치금을 **반드시 함께** 되돌린다(Streamlit _unpay와 같음)."""
    ds = _check_date(settle_date)
    inv = _ds.get_invoice(ds, req.username)
    if not inv or inv.get('status') != 'paid':
        raise HTTPException(status_code=400, detail="입금완료 상태가 아닙니다")
    was_dep = bool(_dep.deducted_map(ds).get(req.username))
    _ds.unmark_paid(ds, req.username)
    refunded = None
    if was_dep:
        r = _dep.undo_deduct(ds, req.username, by=admin['username'])
        refunded = {'balance': _i(r.get('balance'))}
    return {'ok': True, 'deposit_refunded': refunded}


class DeductReq(BaseModel):
    usernames: list[str]


@router.post("/day/{settle_date}/deduct")
def deduct(settle_date: str, req: DeductReq, admin: dict = Depends(require_admin)):
    """예치금 차감 — 청구(없으면 함께) → 차감 → 입금완료(메모 '예치금 차감'). Streamlit과 같은 순서."""
    ds = _check_date(settle_date)
    invs = {i['username']: i for i in (_ds.list_invoices(ds) or [])}
    already = _dep.deducted_map(ds)
    done, skipped = [], []
    for u in req.usernames:
        i = invs.get(u)
        amt = _i((i or {}).get('total_amount'))
        if not i or i['status'] == 'paid' or amt <= 0 or already.get(u):
            skipped.append(u)
            continue
        _ds.mark_billed(ds, usernames=[u], by=admin['username'])
        _dep.deduct(ds, u, amt, by=admin['username'])
        _ds.mark_paid(ds, u, paid_amount=amt, memo=DEP_MEMO)
        done.append({'username': u, 'amount': amt})
    if not done:
        raise HTTPException(status_code=400, detail="차감할 청구가 없습니다")
    return {'deducted': done, 'skipped': skipped,
            'amount': sum(d['amount'] for d in done)}


# ── 사용자별 — 한 사람의 여러 날치를 한 번에 ─────────────────
#   입금은 사람 단위로 여러 날치를 한 번에 보내는 일이 많다. 날짜별로만 보면
#   그 사람의 미입금 날짜를 하루씩 찾아다니며 처리해야 한다(Streamlit _tab_user).
@router.get("/user/{username}")
def user_invoices(username: str, date_from: str = '', date_to: str = '',
                  admin: dict = Depends(require_admin)):
    """한 사람의 기간 청구서(날짜별) + 상태별 합계 + 예치금 잔액."""
    t = _check_date(date_to) if date_to else str(date.today())
    f = _check_date(date_from) if date_from else str(date.fromisoformat(t) - timedelta(days=29))
    invs = sorted(_ds.list_invoices(f, t, username=username) or [],
                  key=lambda i: str(i['settle_date']))
    rows, deps = [], {}
    for i in invs:
        d = str(i['settle_date'])
        if i['status'] == 'paid' and d not in deps:
            deps[d] = _dep.deducted_map(d)
        rows.append({
            'date': d, 'status': i['status'], 'item_count': _i(i['item_count']),
            'total_amount': _i(i['total_amount']), 'paid_amount': _i(i['paid_amount']),
            'pay_method': ('deposit' if username in deps.get(d, {})
                           else ('account' if i['status'] == 'paid' else '')),
            'billed_at': str(i.get('billed_at') or '')[:16],
            'paid_at': str(i.get('paid_at') or '')[:16], 'memo': str(i.get('memo') or ''),
        })
    _s = lambda st, k='total_amount': sum(r[k] for r in rows if r['status'] == st)
    # 예치금 원장 — 날짜별 예치 입금 · 그날 차감 직후 잔액(통장 순서 누적). Streamlit _tab_user와 같다.
    run, bal_after, chg_day = 0, {}, {}
    for lr in sorted(_dep.ledger(username=username, limit=10000) or [],
                     key=lambda x: (str(x['tx_date'])[:10], int(x['id']))):
        run += _i(lr['amount'])
        if lr['kind'] == 'spend' and lr.get('settle_date'):
            bal_after[str(lr['settle_date'])] = run
        if lr['kind'] == 'charge':
            k = str(lr['tx_date'])[:10]
            chg_day[k] = chg_day.get(k, 0) + _i(lr['amount'])
    for r in rows:
        r['bal_after'] = bal_after.get(r['date']) if r['pay_method'] == 'deposit' else None
        r['charged_that_day'] = chg_day.get(r['date'], 0)
    _bals = _dep.balances()
    balance = _i(_bals.get(username, 0))
    # 결론 한 줄 — 기간과 상관없이 전체 미입금 − 예치금 잔액 = 보내야 할 돈(+) / 남는 예치금(−)
    unpaid_all = sum(_i(i['total_amount']) for i in
                     (_ds.list_invoices('2000-01-01', str(date.today()), username=username,
                                        status='billed') or []))
    names = _names()
    bor, lent = _dep.stock_cross_for_user(username, f, t)
    _x = lambda r, who: {'date': r['date'], 'who': who, 'name': names.get(r[who], r[who]),
                         'product': r['product'], 'qty': r['qty'], 'billed': r['billed'],
                         'net': r['net'], 'order_no': r['order_no']}
    return {
        'username': username, 'name': names.get(username, username),
        'date_from': f, 'date_to': t, 'rows': rows,
        'balance': balance,
        'is_dep_user': username in _bals,
        'unpaid_all': unpaid_all, 'owe': unpaid_all - balance,
        'charged_period': sum(v for k, v in chg_day.items() if f <= k <= t),
        'borrowed': [_x(r, 'owner') for r in bor],
        'lent': [_x(r, 'seller') for r in lent],
        'summary': {'total': sum(r['total_amount'] for r in rows),
                    'draft': _s('draft'), 'billed': _s('billed'),
                    'billed_n': sum(r['status'] == 'billed' for r in rows),
                    'paid': _s('paid', 'paid_amount')},
    }


class UserPaidRow(BaseModel):
    date: str
    paid_amount: Optional[int] = None
    memo: str = ''


class UserPaidReq(BaseModel):
    rows: list[UserPaidRow]


@router.post("/user/{username}/paid")
def user_paid(username: str, req: UserPaidReq, admin: dict = Depends(require_admin)):
    """여러 날치 입금완료 — 청구됨(billed)인 날만. 금액이 다르면 부분 입금."""
    done, skipped = [], []
    for r in req.rows:
        d = _check_date(r.date)
        inv = _ds.get_invoice(d, username)
        if not inv or inv.get('status') != 'billed':
            skipped.append(d)
            continue
        amt = _i(inv['total_amount']) if r.paid_amount is None else max(0, int(r.paid_amount))
        _ds.mark_paid(d, username, paid_amount=amt, memo=r.memo or '')
        done.append({'date': d, 'amount': amt})
    if not done:
        raise HTTPException(status_code=400, detail="입금 처리할 청구가 없습니다(청구됨 상태만)")
    return {'paid': len(done), 'amount': sum(x['amount'] for x in done), 'skipped': skipped}


class UserDeductReq(BaseModel):
    dates: list[str]


@router.post("/user/{username}/deduct")
def user_deduct(username: str, req: UserDeductReq, admin: dict = Depends(require_admin)):
    """여러 날치를 예치금에서 차감 — 나중에 넣은 예치금으로 밀린 청구를 뺀다(Streamlit 11/27).
    날짜마다 청구(필요하면) → 차감 → 입금완료(예치금 차감). 이미 입금완료·차감된 날은 건너뛴다."""
    done, skipped = [], []
    for d in req.dates:
        ds = _check_date(d)
        inv = _ds.get_invoice(ds, username)
        amt = _i((inv or {}).get('total_amount'))
        if not inv or inv.get('status') == 'paid' or amt <= 0 or _dep.deducted_map(ds).get(username):
            skipped.append(ds)
            continue
        _ds.mark_billed(ds, usernames=[username], by=admin['username'])
        _dep.deduct(ds, username, amt, by=admin['username'])
        _ds.mark_paid(ds, username, paid_amount=amt, memo=DEP_MEMO)
        done.append({'date': ds, 'amount': amt})
    if not done:
        raise HTTPException(status_code=400, detail="차감할 청구가 없습니다")
    return {'deducted': len(done), 'amount': sum(x['amount'] for x in done),
            'skipped': skipped, 'balance': _i(_dep.balance(username))}


@router.get("/user/{username}/export")
def user_export(username: str, date_from: str = '', date_to: str = '',
                admin: dict = Depends(require_admin)):
    """사용자별 엑셀 — 청구내역 · 구매내역 · 예치금 · 빌려 쓴 것 · 빌려준 것 (Streamlit과 같은 시트)."""
    from urllib.parse import quote
    from fastapi.responses import Response
    import billing_export as _bx
    t = _check_date(date_to) if date_to else str(date.today())
    f = _check_date(date_from) if date_from else str(date.fromisoformat(t) - timedelta(days=29))
    data, _counts = _bx.user_excel(username, f, t, _names())
    fname = f"청구_{username}_{f}_{t}.xlsx"
    return Response(data,
                    media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(fname)}"})


@router.get("/users")
def users(admin: dict = Depends(require_admin)):
    """판매자 목록(이름순) — 사용자별 화면의 선택칸."""
    return {'rows': sorted([{'username': u, 'name': n} for u, n in _names().items()],
                           key=lambda x: x['name'])}


# ── 예치금 ───────────────────────────────────────────────────
@router.get("/deposits")
def deposits(admin: dict = Depends(require_admin)):
    """예치금 잔액 현황 — 사람별 입금·차감·조정·적립·잔액 + 청구 합계."""
    names = _names()
    bal, sm, tt = _dep.balances(), _dep.summaries(), _dep.totals()
    try:
        inv = _ds.totals_by_user()
    except Exception:
        inv = {}
    rows = []
    for u in names:
        s = sm.get(u) or {}
        billed = _i((inv.get(u) or {}).get('billed'))
        rows.append({
            'username': u, 'name': names[u],
            'charged': _i(s.get('charged')), 'spent': _i(s.get('spent')),
            'adjusted': _i(s.get('adjusted')), 'returned': _i(s.get('returned')),
            'stock_sold': _i(s.get('stock_sold')),
            'balance': _i(bal.get(u, 0)), 'billed': billed,
            'other_paid': billed - _i(s.get('spent')),
            'last_charge': str(s.get('last_charge') or ''),
        })
    rows.sort(key=lambda r: r['balance'])
    totals = {k: _i(v) for k, v in tt.items() if not isinstance(v, dict)}
    totals['stock_sold'] = _i((tt.get('by_kind') or {}).get('stock_credit'))
    # 잔액 식이 닫히는지 — 안 닫히면 원장에 예상 못 한 종류의 행이 있다(Streamlit과 같은 검사)
    totals['gap'] = (totals.get('charged', 0) - totals.get('spent', 0) + totals.get('adjusted', 0)
                     + totals.get('returned', 0) - totals.get('net', 0))
    return {'rows': rows, 'totals': totals, 'kind_label': _dep.KIND_LABEL}


@router.get("/deposits/{username}")
def deposit_history(username: str, date_from: str = '', date_to: str = '',
                    admin: dict = Depends(require_admin)):
    """한 사람의 예치금 내역 — 그때그때 누적 잔액 포함(기간과 무관하게 처음부터 누적)."""
    allr = _dep.ledger(username=username, limit=5000) or []
    asc = sorted(allr, key=lambda x: (str(x['tx_date']), int(x['id'])))
    run, bal_at = 0, {}
    for r in asc:
        run += _i(r['amount'])
        bal_at[int(r['id'])] = run
    f = str(date_from or '2000-01-01')[:10]
    t = str(date_to or date.today())[:10]
    inn = [r for r in asc if f <= str(r['tx_date'])[:10] <= t]
    sumk = lambda k: sum(_i(r['amount']) for r in inn if r['kind'] == k)
    return {
        'username': username, 'name': _names().get(username, username),
        'balance': run,
        'period': {'charged': sumk('charge'), 'spent': -sumk('spend'),
                   'adjusted': sumk('adjust') + sumk('return_credit')},
        'rows': [{'id': int(r['id']), 'date': str(r['tx_date'])[:10],
                  'kind': r['kind'], 'kind_label': _dep.KIND_LABEL.get(r['kind'], r['kind']),
                  'amount': _i(r['amount']), 'balance': bal_at.get(int(r['id']), 0),
                  'settle_date': r.get('settle_date') or '', 'memo': r.get('memo') or '',
                  'by': r.get('created_by') or ''} for r in reversed(inn)],
    }


@router.get("/deposits-export")
def deposit_export(username: str = '', date_from: str = '', date_to: str = '',
                   admin: dict = Depends(require_admin)):
    """예치금 내역 엑셀 — 통장과 맞춰 볼 때 쓴다. username을 비우면 전체.
    한 사람이면 그때그때 누적 잔액(처음부터)도 붙인다."""
    import io
    from urllib.parse import quote
    import pandas as pd
    from fastapi.responses import Response
    names = _names()
    f = _check_date(date_from) if date_from else '2000-01-01'
    t = _check_date(date_to) if date_to else str(date.today())
    allr = _dep.ledger(username=username or None, limit=100000) or []
    asc = sorted(allr, key=lambda x: (str(x['tx_date']), int(x['id'])))
    run, bal_at = {}, {}
    for r in asc:
        run[r['username']] = run.get(r['username'], 0) + _i(r['amount'])
        bal_at[int(r['id'])] = run[r['username']]
    rows = [{'날짜': str(r['tx_date'])[:10], '판매자': names.get(r['username'], r['username']),
             '아이디': r['username'], '구분': _dep.KIND_LABEL.get(r['kind'], r['kind']),
             '금액': _i(r['amount']), '잔액(누적)': bal_at.get(int(r['id']), 0),
             '정산일': r.get('settle_date') or '', '메모': r.get('memo') or '',
             '처리자': r.get('created_by') or '', '등록시각': str(r.get('created_at') or '')[:16]}
            for r in asc if f <= str(r['tx_date'])[:10] <= t]
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine='openpyxl') as xw:
        pd.DataFrame(rows, columns=['날짜', '판매자', '아이디', '구분', '금액', '잔액(누적)',
                                    '정산일', '메모', '처리자', '등록시각']
                     ).to_excel(xw, index=False, sheet_name='예치금 내역')
    fname = f"예치금내역_{username or '전체'}_{f if date_from else '처음'}_{t}.xlsx"
    return Response(buf.getvalue(),
                    media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(fname)}"})


class ChargeReq(BaseModel):
    username: str
    amount: int
    tx_date: Optional[str] = None
    memo: str = ''
    #: 같은 날 같은 금액 예치가 이미 있어도 등록(실제로 두 번 입금된 경우)
    again: bool = False


@router.post("/deposits/charge")
def deposit_charge(req: ChargeReq, admin: dict = Depends(require_admin)):
    """예치 등록 — 판매자가 보낸 돈. 같은 날 같은 금액이 이미 있으면 막는다(두 번 누름 방지)."""
    if req.username not in _names():
        raise HTTPException(status_code=400, detail="없는 판매자입니다")
    _d = _check_date(req.tx_date) if req.tx_date else str(date.today())
    same = [r for r in (_dep.ledger(username=req.username, date_from=_d, date_to=_d) or [])
            if r['kind'] == 'charge' and _i(r['amount']) == int(req.amount)]
    if same and not req.again:
        raise HTTPException(status_code=409, detail=(
            f"{_d} {int(req.amount):,}원 예치가 이미 있습니다(등록 {str(same[0].get('created_at') or '')[:16]}) "
            "— 등록하지 않았습니다. 실제로 두 번 입금됐으면 '한 번 더 등록'을 켜고 다시 누르세요."))
    r = _dep.charge(req.username, int(req.amount),
                    tx_date=_check_date(req.tx_date) if req.tx_date else None,
                    memo=req.memo, by=admin['username'])
    if not r.get('ok'):
        raise HTTPException(status_code=400, detail=r.get('msg') or '예치 등록 실패')
    return {'ok': True, 'balance': _i(r.get('balance'))}


class AdjustReq(BaseModel):
    username: str
    amount: int
    memo: str


@router.post("/deposits/adjust")
def deposit_adjust(req: AdjustReq, admin: dict = Depends(require_admin)):
    """수동 조정 — 오입금·과입금 바로잡기. 사유 필수(db_deposit.adjust가 검사)."""
    if req.username not in _names():
        raise HTTPException(status_code=400, detail="판매자를 고르세요")
    r = _dep.adjust(req.username, int(req.amount), req.memo, by=admin['username'])
    if not r.get('ok'):
        raise HTTPException(status_code=400, detail=r.get('msg') or '조정 실패')
    return {'ok': True, 'balance': _i(r.get('balance'))}


class DeleteReq(BaseModel):
    id: int


@router.post("/deposits/delete")
def deposit_delete(req: DeleteReq, admin: dict = Depends(require_admin)):
    """원장 한 줄 삭제 — 잘못 올린 예치·조정만(차감 관련 행은 db_deposit이 막는다)."""
    ok, msg = _dep.delete_entry(int(req.id))
    if not ok:
        raise HTTPException(status_code=400, detail=msg)
    return {'ok': True, 'msg': msg}


@router.get("/deposits/{username}/stock-credits")
def stock_credits(username: str, admin: dict = Depends(require_admin)):
    """재고 판매 적립 — 주문별 지금 적립 합과 그 주문 청구액(바로잡기 화면)."""
    return {'rows': [{'order_no': o['order_no'], 'memo': o.get('memo') or '', 'net': _i(o['net']),
                      'billed': (None if o.get('billed') is None else _i(o['billed'])),
                      'rows': _i(o.get('rows')), 'last_date': str(o.get('last_date') or '')}
                     for o in (_dep.stock_credit_orders(username) or [])]}


class CreditFixReq(BaseModel):
    order_no: str
    target: int
    reason: str


@router.post("/deposits/{username}/stock-credit")
def stock_credit_fix(username: str, req: CreditFixReq, admin: dict = Depends(require_admin)):
    """재고 판매 적립 정정 — 줄을 지우지 않고 차액만 정정 줄로 남긴다."""
    if not req.reason.strip():
        raise HTTPException(status_code=400, detail="사유를 넣으세요")
    r = _dep.stock_credit_set(username, req.order_no.strip(), int(req.target), req.reason,
                              by=admin['username'])
    if not r.get('ok'):
        raise HTTPException(status_code=400, detail=r.get('msg') or '정정 실패')
    return {'ok': True, 'diff': _i(r.get('diff')), 'balance': _i(_dep.balance(username))}


@router.get("/deposits/{username}/recon")
def deposit_recon(username: str, admin: dict = Depends(require_admin)):
    """예치금 ↔ 청구 대조 — 예치금으로 내지 않은 청구가 어느 날 건인지(계좌입금·미입금·청구 전)."""
    try:
        depd = _dep.spend_dates(username)
    except Exception:
        depd = set()
    rows = []
    for i in (_ds.list_invoices('2000-01-01', '2999-12-31', username=username) or []):
        d, amt = str(i['settle_date']), _i(i['total_amount'])
        if not amt or d in depd:
            continue
        rows.append({'date': d, 'status': i['status'], 'amount': amt,
                     'paid_at': str(i.get('paid_at') or '')[:16]})
    rows.sort(key=lambda r: r['date'])
    return {'rows': rows}


# ── 미입금자 ─────────────────────────────────────────────────
@router.get("/unpaid")
def unpaid(admin: dict = Depends(require_admin)):
    """청구했는데 아직 안 들어온 돈 — 사람별 누적. 청구 전(draft)은 미입금이 아니다."""
    names = _names()
    rows = _ds.unpaid_by_user() or []
    return {'rows': [{'username': r['username'], 'name': names.get(r['username'], r['username']),
                      'days': _i(r.get('days')), 'amount': _i(r.get('amount')),
                      'oldest': str(r.get('oldest') or ''), 'newest': str(r.get('newest') or '')}
                     for r in rows],
            'total': sum(_i(r.get('amount')) for r in rows)}


@router.get("/unpaid/{username}")
def unpaid_detail(username: str, admin: dict = Depends(require_admin)):
    """한 사람의 미입금 청구서(날짜별)."""
    rows = [i for i in (_ds.unpaid_invoices() or []) if i['username'] == username]
    return {'rows': [{'date': i['settle_date'], 'amount': _i(i['total_amount']),
                      'items': _i(i['item_count']), 'billed_at': str(i.get('billed_at') or '')[:16]}
                     for i in rows]}


# ── 미정산 금액 — 로그인 팝업·대시보드 카드(/m) ────────────────────
#   위 API는 관리자 전용이지만 이건 **본인 것**만 돌려준다(관리자는 전체 요약).
#   계산은 unsettled.py 한 곳 — PC 홈 카드와 숫자가 같아야 한다.
@router.get("/me/unsettled")
def my_unsettled(request: Request):
    username = get_session_user(_token(request))
    if not username:
        raise HTTPException(status_code=401, detail="로그인이 필요합니다")
    import unsettled as _us
    info = get_user_info(username) or {"is_admin": 0}
    if info.get("is_admin"):
        rows = _us.unsettled_all()
        names = _names()
        return {"admin": True, "count": len(rows),
                "total": sum(r['amount'] for r in rows),
                "rows": [{**r, 'name': names.get(r['username'], r['username'])}
                         for r in rows[:20]]}
    return {"admin": False, "item": _us.unsettled(username)}
