"""장부지기 연동 API — PC 장부 앱 '장부지기'가 코코비즈의 장부용 숫자를 **가져가는** 곳.

왜 가져가기(pull)인가:
  장부(통장·카드 거래)는 사용자 PC에만 둔다. 코코비즈 서버는 통장 내역을 받지도,
  저장하지도 않는다. 장부지기가 로그인 토큰으로 이 API를 불러 코코비즈가 원래 가진
  숫자(정산 매출·수수료·청구서·예치금)만 받아 간다. 서버 쪽에 새로 쌓이는 것은 없다.

돌려주는 것:
  rows   장부에 그대로 들어갈 줄. key 가 같으면 같은 줄이다 → 장부지기는 다시 받을 때
         같은 key 를 고쳐 쓰고, 사라진 key 는 지운다(청구서 재계산·정산 취소 반영).
  hints  통장 줄을 맞출 단서. 통장에 찍힌 예치금 이체·청구 입금은 매출·비용이 아니라
         돈을 맡기거나 돌려받은 것이라 '제외'로 맞춘다. 장부지기가 날짜·금액으로 찾는다.
  deposit 예치금 잔액(확인용). 장부 합계에는 넣지 않는다.

판매자(모든 사용자)와 관리자(is_admin) 관점이 다르다:
  판매자  청구서 상품가 = 내 매입, 택배·포장비 = 내 비용, 예치금 입금 = 맡긴 돈(제외)
  관리자  판매자 청구서 상품가 = 대신 사 준 돈(내 매입에서 뺀다), 택배·포장비·부자재비
          = 내 매출, 판매자 예치금·청구 입금 = 맡아 둔 돈(제외)
  관리자 카드로 코스트코에서 산 금액은 장부지기 쪽에서 전부 매입으로 잡히므로, 여기서
  '대납분'을 마이너스 매입으로 보내 상계한다 → 남는 매입 = 관리자 본인 판매분.
"""
import re
import time
from calendar import monthrange
from datetime import date

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

import db_auth as _auth
import db_deposit as _dep
import db_settle as _ds
from db_core import get_user_db

router = APIRouter(prefix="/api/jangbuji", tags=["jangbuji"])

SALES, BUY, FEE, EXCL = '매출', '매입(상품·재료)', '지급수수료', '제외(이체·중복)'
DEP_MEMO = '예치금 차감'
_DATE = re.compile(r'^\d{4}-\d{2}-\d{2}$')


def _i(v):
    try:
        return int(float(v or 0))
    except (TypeError, ValueError):
        return 0


# ── 로그인 ─────────────────────────────────────────────────
# 비밀번호 대입을 막는다: 같은 IP에서 10분에 5번 틀리면 잠시 막는다(프로세스 메모리).
_fails: dict = {}


def _too_many(ip: str) -> bool:
    now = time.time()
    _fails[ip] = [t for t in _fails.get(ip, []) if now - t < 600]
    return len(_fails[ip]) >= 5


class LoginRequest(BaseModel):
    username: str
    password: str


@router.post("/login")
def login(req: LoginRequest, request: Request):
    ip = request.headers.get("x-real-ip") or (request.client.host if request.client else "")
    if _too_many(ip):
        raise HTTPException(429, "로그인 시도가 너무 많습니다. 10분 뒤에 다시 하세요.")
    r = _auth.check_login(req.username.strip(), req.password)
    if not isinstance(r, dict):
        _fails.setdefault(ip, []).append(time.time())
        msg = {"pending": "관리자 승인 대기 중인 계정입니다.",
               "rejected": "사용이 거절된 계정입니다."}.get(r, "아이디 또는 비밀번호가 틀립니다.")
        raise HTTPException(401, msg)
    token = _auth.create_session(r["username"], days=180)
    return {"token": token, "username": r["username"],
            "display_name": r.get("display_name") or r["username"], "is_admin": bool(r.get("is_admin"))}


def _user(request: Request) -> dict:
    auth = request.headers.get("authorization", "")
    token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    username = _auth.get_session_user(token)
    if not username:
        raise HTTPException(401, "코코비즈 연결이 만료됐습니다. 장부지기 설정에서 다시 연결하세요.")
    return _auth.get_user_info(username) or {"username": username, "is_admin": 0}


@router.post("/logout")
def logout(request: Request):
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        _auth.delete_session(auth[7:].strip())
    return {"ok": True}


# ── 장부용 숫자 ────────────────────────────────────────────
def _months(d_from: str, d_to: str):
    y, m = int(d_from[:4]), int(d_from[5:7])
    while f"{y:04d}-{m:02d}" <= d_to[:7]:
        yield f"{y:04d}-{m:02d}"
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)


def _month_end(ym: str) -> str:
    y, m = int(ym[:4]), int(ym[5:7])
    return f"{ym}-{monthrange(y, m)[1]:02d}"


def _row(key, d, desc, amount, category, memo=''):
    """amount > 0 이면 들어온 돈(in), < 0 이면 나간 돈(out)."""
    return {"key": key, "date": d, "description": desc, "in": max(0, amount), "out": max(0, -amount),
            "category": category, "memo": memo}


def _sales_rows(username, d_from, d_to):
    """판매 정산 — 날짜별 매출(주문금액+배송비)과 플랫폼 수수료(주문금액−정산수령).
    매출 − 수수료 = 통장 정산 입금액. 통장의 정산 입금 줄은 장부지기 규칙이 제외로 맞춘다."""
    out = []
    try:
        conn = get_user_db(username)
        rs = conn.execute(
            """SELECT settlement_date d, COUNT(*) cnt, COALESCE(SUM(order_amount),0) sales,
                      COALESCE(SUM(settlement_amount),0) settle, COALESCE(SUM(shipping_fee),0) ship
               FROM profit_settlements WHERE settlement_date BETWEEN ? AND ?
               GROUP BY settlement_date ORDER BY settlement_date""", (d_from, d_to)).fetchall()
        conn.close()
    except Exception:          # 판매 정산을 한 번도 안 한 사용자는 표가 없다
        return out
    for r in rs:
        revenue = _i(r['sales']) + _i(r['ship'])
        commission = max(0, _i(r['sales']) - _i(r['settle']))
        if revenue:
            out.append(_row(f"sales:{r['d']}", r['d'], f"코코비즈 매출 {_i(r['cnt'])}건", revenue, SALES))
        if commission:
            out.append(_row(f"comm:{r['d']}", r['d'], "코코비즈 수수료", -commission, FEE))
    return out


def _seller(username, d_from, d_to):
    rows, hints = _sales_rows(username, d_from, d_to), []
    for inv in _ds.list_invoices(d_from, d_to, username=username):
        d, goods = inv['settle_date'], _i(inv['goods_amount'])
        fees = _i(inv['ship_fee']) + _i(inv['pack_fee'])
        if goods:
            rows.append(_row(f"inv:{d}:goods", d, f"코코비즈 구매대행 상품 {_i(inv['item_count'])}건", -goods, BUY))
        if fees:
            rows.append(_row(f"inv:{d}:fee", d, "코코비즈 택배·포장비", -fees, FEE))
        paid = _i(inv.get('paid_amount'))
        if inv.get('status') == 'paid' and paid and DEP_MEMO not in str(inv.get('memo') or ''):
            hints.append({"key": f"pay:{d}", "date": str(inv.get('paid_at') or d)[:10], "dir": "out",
                          "amount": paid, "label": f"코코비즈 청구 결제 ({d})", "category": EXCL})
    for ym in _months(d_from, d_to):
        f = _pfee(ym).get(username)
        if f and _i(f.get('amount')):
            rows.append(_row(f"pfee:{ym}", _month_end(ym), f"코코비즈 부자재비 ({ym})", -_i(f['amount']), FEE))
    for e in _dep.ledger(username=username, date_from=d_from, date_to=d_to, limit=100000):
        k, amt = e['kind'], _i(e['amount'])
        if k == 'charge' and amt > 0:
            hints.append({"key": f"dep:{e['id']}", "date": e['tx_date'], "dir": "out", "amount": amt,
                          "label": "코코비즈 예치금 입금", "category": EXCL})
        elif k == 'return_credit' and amt:
            rows.append(_row(f"dep:{e['id']}", e['tx_date'], "코코비즈 매장반품 환불 적립", amt, BUY, e.get('memo') or ''))
        elif k == 'stock_credit' and amt:
            rows.append(_row(f"dep:{e['id']}", e['tx_date'], "코코비즈 재고 정산(다른 판매자 사용분)", amt, BUY,
                             e.get('memo') or ''))
    return rows, hints


def _pfee(ym):
    try:
        import db_packaging as _pk
        return _pk.get_packaging_fees(ym)
    except Exception:
        return {}


def _admin(admin_name, d_from, d_to):
    """관리자 관점 — 판매자(관리자가 아닌 계정) 전원을 날짜별로 합친다."""
    users = {u['username']: u for u in _auth.get_all_users()}
    sellers = {n for n, u in users.items() if not u.get('is_admin') and n != admin_name}
    name = lambda n: (users.get(n) or {}).get('display_name') or n
    rows, hints = [], []
    by_day = {}
    for inv in _ds.list_invoices(d_from, d_to):
        if inv['username'] not in sellers:
            continue
        d = inv['settle_date']
        a = by_day.setdefault(d, {'goods': 0, 'fees': 0, 'n': set()})
        a['goods'] += _i(inv['goods_amount'])
        a['fees'] += _i(inv['ship_fee']) + _i(inv['pack_fee'])
        a['n'].add(inv['username'])
        paid = _i(inv.get('paid_amount'))
        if inv.get('status') == 'paid' and paid and DEP_MEMO not in str(inv.get('memo') or ''):
            hints.append({"key": f"adm:pay:{d}:{inv['username']}", "date": str(inv.get('paid_at') or d)[:10],
                          "dir": "in", "amount": paid, "label": f"판매자 청구 입금 ({name(inv['username'])} {d})",
                          "category": EXCL})
    for d, a in sorted(by_day.items()):
        if a['goods']:
            rows.append(_row(f"adm:goods:{d}", d, f"코코비즈 판매자 대납분 ({len(a['n'])}명)", a['goods'], BUY,
                             "판매자 대신 산 상품가 — 관리자 카드 매입에서 뺍니다"))
        if a['fees']:
            rows.append(_row(f"adm:fee:{d}", d, f"코코비즈 판매자 택배·포장비 ({len(a['n'])}명)", a['fees'], SALES))
    for ym in _months(d_from, d_to):
        tot = sum(_i(f.get('amount')) for u, f in _pfee(ym).items() if u in sellers)
        if tot:
            rows.append(_row(f"adm:pfee:{ym}", _month_end(ym), f"코코비즈 판매자 부자재비 ({ym})", tot, SALES))
    for e in _dep.ledger(date_from=d_from, date_to=d_to, limit=100000):
        if e['username'] not in sellers:
            continue
        k, amt = e['kind'], _i(e['amount'])
        if k == 'charge' and amt > 0:
            hints.append({"key": f"adm:dep:{e['id']}", "date": e['tx_date'], "dir": "in", "amount": amt,
                          "label": f"판매자 예치금 ({name(e['username'])})", "category": EXCL})
        elif k == 'return_credit' and amt:
            # 코스트코 환불은 관리자 카드로 들어와 매입이 줄어든다 → 판매자에게 적립한 만큼 되돌린다
            rows.append(_row(f"adm:dep:{e['id']}", e['tx_date'], f"판매자 반품 환불 적립 ({name(e['username'])})",
                             -amt, BUY, e.get('memo') or ''))
    held = sum(b for u, b in _dep.balances().items() if u in sellers)
    return rows, hints, held


@router.get("/ledger")
def ledger(request: Request, date_from: str, date_to: str):
    u = _user(request)
    if not (_DATE.match(date_from) and _DATE.match(date_to)) or date_from > date_to:
        raise HTTPException(400, "기간은 YYYY-MM-DD 형식으로, 시작일이 끝일보다 앞이어야 합니다.")
    if date.fromisoformat(date_to).toordinal() - date.fromisoformat(date_from).toordinal() > 1100:
        raise HTTPException(400, "한 번에 3년까지만 가져올 수 있습니다.")
    name = u['username']
    rows, hints = _seller(name, date_from, date_to)
    deposit = {"mine": _dep.balance(name)}
    if u.get('is_admin'):
        ar, ah, held = _admin(name, date_from, date_to)
        rows += ar
        hints += ah
        deposit["held"] = held
    rows.sort(key=lambda r: (r['date'], r['key']))
    return {"user": {"username": name, "display_name": u.get('display_name') or name,
                     "is_admin": bool(u.get('is_admin'))},
            "range": {"from": date_from, "to": date_to},
            "rows": rows, "hints": hints, "deposit": deposit}
