"""예치금 원장 — 사용자가 미리 맡긴 돈과 그날 구매분 차감을 한 곳에서 기록한다.

왜 원장인가:
  잔액 컬럼 하나만 두고 더하고 빼면, 어긋났을 때 "언제 무엇 때문에 이렇게
  됐나"에 답할 수가 없다. 정산 원장(db_settle)에서 이미 겪은 문제라 같은
  방식을 쓴다 — **행을 남기고, 잔액은 언제나 합계에서 만든다.**
  잔액을 저장하지 않으면 잔액과 내역이 어긋나는 일 자체가 생기지 않는다.

흐름:
  ① 사용자가 계좌로 입금 → 관리자가 확인하고 `charge()`  (+금액)
  ② 그날 정산이 끝나면 청구액만큼 `deduct()`             (-금액)
     차감과 동시에 그날 청구서를 '입금완료(paid)'로 만든다 — 예치금 차감은
     입금의 한 방법이지 별개의 상태가 아니다. 그래야 미입금자·월별 정리 등
     기존 화면이 그대로 맞는 값을 보여 준다.
  ③ 잘못 차감했으면 `undo_deduct()` — spend 행을 무효로 돌리고 되돌림 행을
     더한다. 지우지 않는 이유는 "차감했다가 되돌렸다"가 사실이기 때문이다.

종류(kind):
  charge      예치(입금)                       +
  spend       그날 구매분 차감                  -
  spend_void  되돌려진 차감 (합계에서 제외)      0으로 취급하지 않고 refund와 짝
  refund      차감 되돌림                       +
  adjust      관리자 수동 조정 (사유 필수)       ±
  stock_credit 내 재고를 다른 사용자가 써서 받은 돈 (주문 1건 = 1줄) ±
               정산 확정 때 보유자에게 적립, 정산 취소 때 같은 종류 (−) 행으로 되돌림.
  return_credit 매장반품 환불 적립 (반품 1건 = 1줄) +
               메모에 반품번호·상품·구입가·환불액을 남기고, 반품 원장
               (customer_return.deposit_id)이 이 행을 가리킨다.

하루 한 번만 차감된다:
  (username, settle_date) 부분 유니크 인덱스가 kind='spend'에만 걸려 있다.
  두 번 눌러도 두 번 빠지지 않고, 되돌린 뒤에는 다시 차감할 수 있다.
"""
import re
import sqlite3
from datetime import datetime

from db_core import get_auth_db

#: 화면에 그대로 쓰는 이름 — 원장을 보는 사람이 코드를 몰라도 읽히게 한다
KIND_LABEL = {
    'charge':     '예치',
    'spend':      '구매 차감',
    'spend_void': '차감 취소됨',
    'refund':     '차감 되돌림',
    'adjust':     '관리자 조정',
    'return_credit': '매장반품 적립',
    'stock_credit': '재고 판매 적립',
}

#: 되돌려진 차감 — 금액은 원장에 그대로 남고, 짝이 되는 refund 행이 상쇄한다.
#  (−180,000 spend_void) + (+180,000 refund) = 0. 행을 빼는 게 아니라 되돌림을
#  더하는 방식이라야 "차감했다가 되돌렸다"가 내역에 보인다.
VOID_KIND = 'spend_void'


def _conn():
    return get_auth_db(row=True)


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _today():
    return datetime.now().strftime("%Y-%m-%d")


def _i(v):
    try:
        return int(float(v or 0))
    except (TypeError, ValueError):
        return 0


def ensure(conn=None):
    """테이블 보장. 외부 연결을 주면 그걸 쓰고 닫지 않는다."""
    _own = conn is None
    conn = conn or _conn()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS deposit_ledger (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            username    TEXT NOT NULL,
            tx_date     TEXT NOT NULL,            -- 발생일 (입금일 · 정산일)
            kind        TEXT NOT NULL,            -- charge | spend | spend_void | refund | adjust
            amount      INTEGER NOT NULL,         -- 부호 있는 금액 (+예치 / -차감)
            settle_date TEXT DEFAULT '',          -- spend·refund가 가리키는 정산일
            memo        TEXT DEFAULT '',
            created_by  TEXT DEFAULT '',
            created_at  TEXT DEFAULT ''
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_dl_user ON deposit_ledger(username, tx_date)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_dl_settle ON deposit_ledger(settle_date)")
    # 같은 날 차감은 한 번만 — 버튼을 두 번 눌러도 두 번 빠지지 않는다.
    # kind='spend'에만 걸리므로 되돌린(spend_void) 뒤에는 다시 차감할 수 있다.
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_dl_spend_once "
                 "ON deposit_ledger(username, settle_date) WHERE kind='spend'")
    conn.commit()
    if _own:
        conn.close()


# ── 읽기 ────────────────────────────────────────────────────
def balance(username):
    """지금 잔액 — 원장 합계. 저장된 잔액은 없다."""
    conn = _conn()
    ensure(conn)
    try:
        r = conn.execute(
            "SELECT COALESCE(SUM(amount),0) b FROM deposit_ledger WHERE username=?",
            (str(username),)).fetchone()
        return _i(r['b'])
    finally:
        conn.close()


def balances():
    """{username: 잔액} — 원장에 한 줄이라도 있는 사용자만."""
    conn = _conn()
    ensure(conn)
    try:
        return {str(r['username']): _i(r['b']) for r in conn.execute(
            "SELECT username, COALESCE(SUM(amount),0) b FROM deposit_ledger "
            "GROUP BY username")}
    finally:
        conn.close()


def summary(username):
    """{balance, charged, spent, last_charge} — 화면 상단 요약용."""
    conn = _conn()
    ensure(conn)
    try:
        rows = [dict(r) for r in conn.execute(
            "SELECT kind, COALESCE(SUM(amount),0) s, MAX(tx_date) last FROM deposit_ledger "
            "WHERE username=? GROUP BY kind", (str(username),))]
        by = {str(r['kind']): r for r in rows}
        bal = sum(_i(r['s']) for r in rows)
        return {
            'balance': bal,
            'charged': _i((by.get('charge') or {}).get('s')),
            # spend는 음수로 쌓이므로 부호를 뒤집어 '쓴 돈'으로 보여 준다
            'spent': -_i((by.get('spend') or {}).get('s')),
            'last_charge': str((by.get('charge') or {}).get('last') or ''),
        }
    finally:
        conn.close()


def summaries():
    """{username: {balance, charged, spent, last_charge}} — 전 사용자 한 번에.

    summary()를 사람 수만큼 부르면 같은 표를 사람 수만큼 다시 읽는다.
    화면은 늘 전원을 한 표에 그리므로 한 번에 집계해 돌려준다.
    """
    conn = _conn()
    ensure(conn)
    try:
        out = {}
        for r in conn.execute(
                "SELECT username, kind, COALESCE(SUM(amount),0) s, MAX(tx_date) last "
                "FROM deposit_ledger GROUP BY username, kind"):
            e = out.setdefault(str(r['username']), {
                'balance': 0, 'charged': 0, 'spent': 0, 'adjusted': 0,
                'returned': 0, 'stock_sold': 0, 'last_charge': ''})
            e['balance'] += _i(r['s'])
            if str(r['kind']) == 'charge':
                e['charged'] = _i(r['s'])
                e['last_charge'] = str(r['last'] or '')
            elif str(r['kind']) == 'spend':
                # spend는 음수로 쌓인다 — 부호를 뒤집어 '쓴 돈'으로 낸다.
                # 되돌린 차감은 kind가 spend_void로 바뀌므로 여기 안 잡힌다.
                e['spent'] = -_i(r['s'])
            elif str(r['kind']) == 'adjust':
                # 조정을 안 내보내면 '입금 − 차감 = 잔액'이 안 맞는 사람이
                # 생기고, 화면만 보면 장부가 틀린 것으로 읽힌다.
                e['adjusted'] = _i(r['s'])
            elif str(r['kind']) == 'return_credit':
                e['returned'] = _i(r['s'])
            elif str(r['kind']) == 'stock_credit':
                e['stock_sold'] = _i(r['s'])
        return out
    finally:
        conn.close()


def totals(date_from='', date_to='', username=None):
    """기간 합계 — {charged, spent, refunded, adjusted, net, by_kind}.

    '얼마를 받았나'는 잔액으로 답할 수 없다. 잔액은 받은 돈에서 쓴 돈을 뺀
    결과라, **많이 받고 많이 쓴 사람과 조금 받고 안 쓴 사람이 같은 숫자**가
    된다. 통장과 맞춰 보려면 받은 돈 자체가 따로 보여야 한다.
    """
    conn = _conn()
    ensure(conn)
    try:
        sql = ("SELECT kind, COALESCE(SUM(amount),0) s FROM deposit_ledger WHERE 1=1")
        args = []
        if username:
            sql += " AND username=?"
            args.append(str(username))
        if date_from:
            sql += " AND tx_date>=?"
            args.append(str(date_from))
        if date_to:
            sql += " AND tx_date<=?"
            args.append(str(date_to))
        by = {str(r['kind']): _i(r['s'])
              for r in conn.execute(sql + " GROUP BY kind", args)}
    except sqlite3.Error:
        by = {}
    finally:
        conn.close()
    return {
        'charged': by.get('charge', 0),
        'spent': -by.get('spend', 0),          # 음수로 쌓인다 — 뒤집어 '쓴 돈'으로
        # refund(+)와 voided(−)는 **짝으로 상쇄된다.** 잔액 계산식에 넣으면 안
        # 된다 — 되돌린 차감을 더하기만 하면 그만큼 잔액이 부풀어 보인다.
        'refunded': by.get('refund', 0),
        'voided': -by.get(VOID_KIND, 0),
        'adjusted': by.get('adjust', 0),
        'returned': by.get('return_credit', 0),   # 매장반품 환불 적립(+)
        'net': sum(by.values()),              # 이 기간 증감 (= 잔액 변화)
        'by_kind': by,
    }


def ledger(username=None, date_from=None, date_to=None, limit=500):
    """원장 내역 — 최신순. 되돌려진 차감(spend_void)도 그대로 보여 준다."""
    conn = _conn()
    ensure(conn)
    try:
        sql = "SELECT * FROM deposit_ledger WHERE 1=1"
        args = []
        if username:
            sql += " AND username=?"
            args.append(str(username))
        if date_from:
            sql += " AND tx_date>=?"
            args.append(str(date_from))
        if date_to:
            sql += " AND tx_date<=?"
            args.append(str(date_to))
        sql += " ORDER BY tx_date DESC, id DESC LIMIT ?"
        args.append(int(limit))
        return [dict(r) for r in conn.execute(sql, args)]
    finally:
        conn.close()


def deducted(settle_date, username):
    """그날 이미 차감했는지 — 차감 행(dict) 또는 None."""
    conn = _conn()
    ensure(conn)
    try:
        r = conn.execute(
            "SELECT * FROM deposit_ledger WHERE username=? AND settle_date=? AND kind='spend'",
            (str(username), str(settle_date))).fetchone()
        return dict(r) if r else None
    finally:
        conn.close()


def spend_dates(username):
    """{정산일} — 그 사용자가 예치금으로 결제한 날짜 전부.

    날짜마다 deducted()를 부르면 연결을 그 수만큼 연다. 한 사용자의 청구
    전 기간을 훑는 대조 화면은 한 번에 받아 가야 한다.
    """
    conn = _conn()
    ensure(conn)
    try:
        return {str(r['settle_date']) for r in conn.execute(
            "SELECT DISTINCT settle_date FROM deposit_ledger "
            "WHERE username=? AND kind='spend' AND COALESCE(settle_date,'')<>''",
            (str(username),))}
    except sqlite3.Error:
        return set()
    finally:
        conn.close()


def deducted_map(settle_date):
    """{username: 차감액} — 그 날짜에 예치금으로 결제된 사용자들."""
    conn = _conn()
    ensure(conn)
    try:
        return {str(r['username']): -_i(r['amount']) for r in conn.execute(
            "SELECT username, amount FROM deposit_ledger "
            "WHERE settle_date=? AND kind='spend'", (str(settle_date),))}
    finally:
        conn.close()


# ── 쓰기 ────────────────────────────────────────────────────
def _insert(conn, username, tx_date, kind, amount, settle_date='', memo='', by=''):
    cur = conn.execute(
        """INSERT INTO deposit_ledger
           (username, tx_date, kind, amount, settle_date, memo, created_by, created_at)
           VALUES (?,?,?,?,?,?,?,?)""",
        (str(username), str(tx_date), str(kind), _i(amount), str(settle_date or ''),
         str(memo or ''), str(by or ''), _now()))
    return int(cur.lastrowid)


def charge(username, amount, tx_date=None, memo='', by=''):
    """예치 — 사용자가 보낸 돈을 관리자가 확인하고 올린다.

    반환: {'ok', 'msg', 'balance'}
    """
    amt = _i(amount)
    if amt <= 0:
        return {'ok': False, 'msg': "예치 금액이 올바르지 않습니다.", 'balance': balance(username)}
    conn = _conn()
    ensure(conn)
    try:
        _insert(conn, username, tx_date or _today(), 'charge', amt, memo=memo, by=by)
        conn.commit()
    finally:
        conn.close()
    return {'ok': True, 'msg': "예치 완료", 'balance': balance(username)}


def adjust(username, amount, memo, by=''):
    """수동 조정 — 사유 없이는 못 한다.

    나중에 "왜 이 잔액이 되었나"에 답할 근거가 메모밖에 없다.
    amount는 부호 있는 값(+ 늘림 / − 줄임).
    """
    amt = _i(amount)
    note = str(memo or '').strip()
    if amt == 0:
        return {'ok': False, 'msg': "조정 금액이 0원입니다.", 'balance': balance(username)}
    if not note:
        return {'ok': False, 'msg': "조정 사유를 입력하세요.", 'balance': balance(username)}
    conn = _conn()
    ensure(conn)
    try:
        _insert(conn, username, _today(), 'adjust', amt, memo=note, by=by)
        conn.commit()
    finally:
        conn.close()
    return {'ok': True, 'msg': "조정 완료", 'balance': balance(username)}


def return_credit_cancel(username, amount, memo, by=''):
    """매장반품 적립 취소 — 적립 행을 지우지 않고 같은 종류의 (−) 행을 더한다.
    "적립했다가 취소했다"가 내역에 그대로 보여야 한다. 반환: 새 행 id."""
    amt = _i(amount)
    if amt <= 0:
        return 0
    conn = _conn()
    ensure(conn)
    try:
        _id = _insert(conn, username, _today(), 'return_credit', -amt,
                      memo=str(memo or '').strip(), by=by)
        conn.commit()
        return _id
    finally:
        conn.close()


def return_credit(username, amount, memo, by=''):
    """매장반품 환불 적립 — 반품 원장(db_customer_return.credit_deposit)만 부른다.

    반환: 새 원장 행 id (금액이 0 이하면 0). 메모가 곧 적립 사유다.
    """
    amt = _i(amount)
    if amt <= 0:
        return 0
    conn = _conn()
    ensure(conn)
    try:
        _id = _insert(conn, username, _today(), 'return_credit', amt,
                      memo=str(memo or '').strip(), by=by)
        conn.commit()
        return _id
    finally:
        conn.close()


def deduct(settle_date, username, amount, by='', memo=''):
    """그날 구매금액을 예치금에서 뺀다.

    잔액이 모자라도 막지 않는다 — 구매는 이미 일어난 일이라 원장이 그것을
    부정하면 그날 청구서가 어디에도 안 남는다. 대신 잔액이 마이너스가 되고
    화면이 "추가 예치 필요"로 크게 알린다. 부를 때 부족 여부를 미리 확인해
    사용자에게 물어보는 것은 화면 쪽 몫이다.

    같은 날 두 번 부르면 두 번 빠지지 않는다(부분 유니크 인덱스).
    반환: {'ok', 'msg', 'balance', 'short'(부족액, 0이면 충분했음)}
    """
    amt = _i(amount)
    if amt <= 0:
        return {'ok': False, 'msg': "차감할 금액이 없습니다.",
                'balance': balance(username), 'short': 0}
    conn = _conn()
    ensure(conn)
    _dup = False
    try:
        _insert(conn, username, str(settle_date), 'spend', -amt,
                settle_date=settle_date, by=by,
                memo=memo or "%s 구매분 차감" % settle_date)
        conn.commit()
    except sqlite3.IntegrityError:
        # 이미 차감된 날 — 두 번 누른 것이다. 실패가 아니라 '이미 됨'이다.
        _dup = True
    finally:
        conn.close()
    _after = balance(username)
    return {'ok': True, 'balance': _after, 'short': max(0, -_after),
            'msg': "이미 차감된 날짜입니다." if _dup else "차감 완료"}


def undo_deduct(settle_date, username, by='', memo=''):
    """차감 되돌리기 — 정산을 다시 돌려 금액이 바뀌었거나 잘못 차감했을 때.

    spend 행을 지우지 않고 spend_void로 표시한 뒤 되돌림(refund) 행을 더한다.
    "차감했다가 되돌렸다"는 실제로 일어난 일이고, 지워 버리면 사용자가 자기
    내역에서 사라진 금액을 설명할 방법이 없다.
    """
    conn = _conn()
    ensure(conn)
    try:
        r = conn.execute(
            "SELECT id, amount FROM deposit_ledger "
            "WHERE username=? AND settle_date=? AND kind='spend'",
            (str(username), str(settle_date))).fetchone()
        if r is None:
            return {'ok': False, 'msg': "예치금으로 차감된 건이 아닙니다.",
                    'balance': balance(username)}
        amt = -_i(r['amount'])            # spend는 음수로 저장돼 있다
        conn.execute("UPDATE deposit_ledger SET kind='spend_void' WHERE id=?", (int(r['id']),))
        _insert(conn, username, _today(), 'refund', amt, settle_date=settle_date, by=by,
                memo=memo or "%s 차감 취소" % settle_date)
        conn.commit()
    finally:
        conn.close()
    return {'ok': True, 'msg': "차감 취소 완료", 'balance': balance(username)}


def delete_entry(entry_id):
    """원장 한 줄 삭제 — 잘못 올린 예치·조정을 치울 때만.

    차감(spend)은 청구서의 '입금완료'와 짝이라 여기서 지우면 짝이 어긋난다.
    되돌리려면 undo_deduct를 쓴다.
    반환: (지웠는지, 사유)
    """
    conn = _conn()
    ensure(conn)
    try:
        r = conn.execute("SELECT kind FROM deposit_ledger WHERE id=?",
                         (int(entry_id),)).fetchone()
        if r is None:
            return False, "없는 내역입니다."
        if str(r['kind']) in ('spend', 'spend_void', 'refund'):
            return False, "차감 관련 내역은 여기서 지울 수 없습니다 — 정산·청구에서 '차감 취소'를 쓰세요."
        if str(r['kind']) == 'return_credit':
            # 반품 원장이 이 행을 가리킨다 — 지우면 '적립됨'으로 남은 반품과 어긋난다
            return False, ("매장반품 적립은 반품 기록과 짝이라 지울 수 없습니다 — "
                           "잘못 적립됐으면 '관리자 조정'(−)으로 상쇄하세요.")
        conn.execute("DELETE FROM deposit_ledger WHERE id=?", (int(entry_id),))
        conn.commit()
        return True, "삭제했습니다."
    finally:
        conn.close()


def _stock_credit_net(conn, owner, order_no):
    r = conn.execute("SELECT COALESCE(SUM(amount),0) s FROM deposit_ledger WHERE username=? "
                     "AND kind='stock_credit' AND memo LIKE ?",
                     (str(owner), f"%[주문 {order_no}]%")).fetchone()
    return _i(r['s'])


def stock_credit(owner, amount, order_no, memo, settle_date='', by=''):
    """내 재고를 다른 사용자가 써서 받은 돈을 예치금에 적립 — 주문 1건당 한 번.

    이미 적립돼 있으면(취소 후 남은 합이 0이 아니면) 다시 넣지 않는다.
    반환: 새 행 id (넣지 않았으면 0).
    """
    amt = _i(amount)
    if amt <= 0 or not str(order_no or '').strip():
        return 0
    conn = _conn()
    ensure(conn)
    try:
        if _stock_credit_net(conn, owner, order_no) > 0:
            return 0
        _id = _insert(conn, owner, _today(), 'stock_credit', amt, settle_date=settle_date,
                      memo=f"{str(memo or '').strip()} [주문 {order_no}]", by=by)
        conn.commit()
        return _id
    finally:
        conn.close()


def stock_credits_for_day(settle_date):
    return stock_credits_range(settle_date, settle_date)


def stock_cross_for_user(username, date_from, date_to):
    """한 사람의 기간 내 빌려 쓴 것(판매자=나, 보유자=남)·빌려준 것(보유자=나, 판매자=남).
    반환: (borrowed, lent) — 각 행 {'date','owner','seller','order_no','product','qty','billed','net'}"""
    u = str(username)
    rows = stock_credits_range(date_from, date_to)
    return ([r for r in rows if r['seller'] == u and r['owner'] != u],
            [r for r in rows if r['owner'] == u and r['seller'] != u])


def stock_credits_range(date_from, date_to):
    """그날 정산에서 남의 재고를 쓴(본인 재고 아님·빌려 출고) 주문 → 보유자 적립 현황.

    두 곳에서 모은다 — ① 그날 정산으로 넣은 적립 행(settle_date) ② 그날 정산 품목 중
    보유자가 판매자와 다른 줄(stock_owner, 또는 '빌린 재고 · 이름 (아이디)' 메모).
    반환: [{'owner','order_no','seller','product','qty','billed','net'}]
      billed=그 주문으로 판매자에게 청구한 금액(정산 품목 합), net=지금 적립 합(적립−취소+정정)
    """
    d1, d2 = str(date_from), str(date_to)
    conn = _conn()
    ensure(conn)
    try:
        out = {}
        for r in conn.execute("SELECT username, memo, settle_date FROM deposit_ledger "
                              "WHERE kind='stock_credit' AND settle_date BETWEEN ? AND ? AND amount>0",
                              (d1, d2)).fetchall():
            m = re.search(r"\[주문 ([^\]]+)\]", str(r['memo'] or ''))
            if m:
                out.setdefault((str(r['username']), m.group(1).strip()),
                               {'seller': '', 'product': '', 'qty': 0, 'billed': 0,
                                'date': str(r['settle_date'] or '')})
        try:
            items = conn.execute("SELECT username, order_no, product_name, qty, amount, settle_date, "
                                 "COALESCE(stock_owner,'') stock_owner, COALESCE(memo,'') memo "
                                 "FROM settle_item WHERE settle_date BETWEEN ? AND ?",
                                 (d1, d2)).fetchall()
        except Exception:
            items = []
        for r in items:
            _o = str(r['order_no'] or '').strip()
            if not _o:
                continue
            _ow = str(r['stock_owner'] or '').strip()
            if not _ow:
                m = re.search(r"빌린 재고 · [^(]*\(([^)]+)\)", str(r['memo'] or ''))
                _ow = m.group(1).strip() if m else ''
            if not _ow or _ow == str(r['username']):
                continue
            d = out.setdefault((_ow, _o), {'seller': '', 'product': '', 'qty': 0, 'billed': 0,
                                           'date': ''})
            d['date'] = d['date'] or str(r['settle_date'] or '')
            d['seller'] = d['seller'] or str(r['username'])
            d['product'] = d['product'] or str(r['product_name'] or '')
            d['qty'] += _i(r['qty']) or 1
            d['billed'] += _i(r['amount'])
        res = []
        for (ow, o), d in out.items():
            if not d['seller']:
                # 정산 품목에서 못 찾은 적립(그 뒤 품목이 바뀜) — 메모에서 판매자·품목을 읽는다
                r = conn.execute("SELECT memo FROM deposit_ledger WHERE username=? AND "
                                 "kind='stock_credit' AND amount>0 AND memo LIKE ? ORDER BY id LIMIT 1",
                                 (ow, f"%[주문 {o}]%")).fetchone()
                _m = str(r['memo'] or '') if r else ''
                m = re.search(r"판매자 (\S+)", _m)
                d['seller'] = m.group(1) if m else ''
                m = re.search(r"재고 판매 적립 · (.*?) \d+개 ·", _m)
                d['product'] = m.group(1).strip() if m else ''
            res.append({'date': d['date'], 'owner': ow, 'order_no': o, 'seller': d['seller'],
                        'product': d['product'], 'qty': d['qty'], 'billed': d['billed'],
                        'net': _stock_credit_net(conn, ow, o)})
        if d1 == d2:
            return sorted(res, key=lambda x: (x['owner'], x['seller'], x['order_no']))
        return sorted(res, key=lambda x: (x['date'], x['owner'], x['seller'], x['order_no']))
    finally:
        conn.close()


def stock_credit_orders(owner):
    """보유자 한 사람의 재고 판매 적립을 주문별로 묶는다 — 바로잡기 화면용.

    반환: [{'order_no','net','rows','last_date','memo','billed'}] — billed는 그 주문을
    다른 사용자에게 청구한 정산 금액 합(없으면 None). 참고용일 뿐 자동으로 맞추지 않는다
    (영수증+재고로 나눈 줄은 청구액에 영수증 몫이 섞여 있다).
    """
    conn = _conn()
    ensure(conn)
    try:
        rs = conn.execute("SELECT tx_date, amount, memo FROM deposit_ledger WHERE username=? "
                          "AND kind='stock_credit' ORDER BY tx_date, id", (str(owner),)).fetchall()
        out = {}
        for r in rs:
            m = re.search(r"\[주문 ([^\]]+)\]", str(r['memo'] or ''))
            if not m:
                continue
            o = m.group(1).strip()
            d = out.setdefault(o, {'order_no': o, 'net': 0, 'rows': 0, 'last_date': '',
                                   'memo': '', 'billed': None})
            d['net'] += _i(r['amount'])
            d['rows'] += 1
            d['last_date'] = str(r['tx_date'])[:10]
            if _i(r['amount']) > 0 and not d['memo']:
                d['memo'] = re.sub(r"\s*\[주문 [^\]]+\]", '', str(r['memo'] or '')).strip()
        for o, d in out.items():
            d['billed'] = stock_credit_billed(conn, owner, o)
        return sorted(out.values(), key=lambda x: (x['last_date'], x['order_no']), reverse=True)
    finally:
        conn.close()


def stock_credit_billed(conn, owner, order_no):
    """그 주문을 보유자 아닌 사람에게 청구한 정산 금액 합 — 없거나 표가 없으면 None."""
    try:
        r = conn.execute("SELECT COUNT(*) n, COALESCE(SUM(amount),0) s FROM settle_item "
                         "WHERE order_no=? AND username<>?", (str(order_no), str(owner))).fetchone()
    except sqlite3.Error:
        return None
    return _i(r['s']) if r and _i(r['n']) else None


def stock_credit_set(owner, order_no, target, reason, by=''):
    """재고 판매 적립 바로잡기 — 그 주문의 적립 합을 target으로 맞춘다.

    지우지 않고 차액만큼 (±) 정정 줄을 남긴다. 같은 [주문 …] 표시를 달아
    정산 취소·재적립 계산(_stock_credit_net)과 계속 짝이 맞는다.
    반환: {'ok','msg','diff'}
    """
    o = str(order_no or '').strip()
    note = str(reason or '').strip()
    tgt = _i(target)
    if not o:
        return {'ok': False, 'msg': "주문번호를 넣으세요.", 'diff': 0}
    if tgt < 0:
        return {'ok': False, 'msg': "맞는 적립액은 0원 이상이어야 합니다.", 'diff': 0}
    if not note:
        return {'ok': False, 'msg': "사유를 적으세요.", 'diff': 0}
    conn = _conn()
    ensure(conn)
    try:
        diff = tgt - _stock_credit_net(conn, owner, o)
        if diff == 0:
            return {'ok': False, 'msg': "지금 적립액과 같아 바꿀 것이 없습니다.", 'diff': 0}
        _insert(conn, owner, _today(), 'stock_credit', diff,
                memo=f"재고 판매 적립 정정 · {note} [주문 {o}]", by=by)
        conn.commit()
        return {'ok': True, 'msg': "정정했습니다.", 'diff': diff}
    finally:
        conn.close()


def stock_credit_cancel_orders(order_nos, by=''):
    """정산 취소 — 그 주문들로 적립한 재고 판매 적립을 (−) 행으로 되돌린다. 반환: 되돌린 수."""
    n = 0
    conn = _conn()
    ensure(conn)
    try:
        for o in sorted({str(x) for x in (order_nos or []) if str(x).strip()}):
            for r in conn.execute("SELECT username FROM deposit_ledger WHERE kind='stock_credit' "
                                  "AND memo LIKE ? GROUP BY username", (f"%[주문 {o}]%",)).fetchall():
                _net = _stock_credit_net(conn, r['username'], o)
                if _net > 0:
                    _insert(conn, r['username'], _today(), 'stock_credit', -_net,
                            memo=f"재고 판매 적립 취소(정산 취소) [주문 {o}]", by=by)
                    n += 1
        conn.commit()
    finally:
        conn.close()
    return n
