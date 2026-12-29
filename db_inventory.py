"""재고 관리 — 대량구매 추천건(공지) → 요청/승인 → 재고 원장 → 판매 차감.

모든 테이블이 auth.db(공유)에 있다. A의 재고가 B의 판매로 차감되는 구조라
사용자별 DB(data/{username}.db)로는 교차 조회가 불가능하기 때문.

수량 단위 = 소분 단위(판매 1개 기준). 코스트코 팩 단위로 저장하면
소분 상품에서 차감이 분수가 된다(소분÷4 상품 1개 판매 = 0.25팩).
  · lot 입고량  qty_in = 팩수 × split_qty
  · 판매 차감량       = 수량 × sell_factor
  · lot 단가  unit_cost = 팩단가 ÷ split_qty
둘 다 정수로 떨어진다.

차감 순서: 판매자 본인 재고 우선 → 없으면 보유자 중 오래된 입고분(FIFO).
타인 재고에서 빠지면 보유자에게 구입가+500원(소분 1개당)을 정산한다.
"""
import sqlite3
from datetime import datetime

from db_core import AUTH_DB

# 타인 재고로 판매됐을 때 보유자가 받는 웃돈 (소분 1개당)
DEFAULT_CROSS_SURCHARGE = 500


def _conn():
    conn = sqlite3.connect(AUTH_DB, timeout=15, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _today():
    return datetime.now().strftime("%Y-%m-%d")


def _ensure_tables(conn):
    # ① 대량구매 추천건 — 관리자가 올리면 그대로 사용자 공지가 된다
    conn.execute("""CREATE TABLE IF NOT EXISTS bulk_deals (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        product_no TEXT DEFAULT '',
        product_name TEXT NOT NULL,
        sale_price INTEGER NOT NULL DEFAULT 0,
        normal_price INTEGER DEFAULT 0,
        split_qty INTEGER DEFAULT 1,
        total_limit INTEGER DEFAULT 0,
        deadline TEXT DEFAULT '',
        memo TEXT DEFAULT '',
        image_url TEXT DEFAULT '',
        status TEXT DEFAULT 'OPEN',
        created_by TEXT DEFAULT '',
        created_at TEXT NOT NULL
    )""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_bdeal_status ON bulk_deals(status)")

    # ② 사용자 요청 + 관리자 승인
    conn.execute("""CREATE TABLE IF NOT EXISTS bulk_requests (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        deal_id INTEGER NOT NULL,
        username TEXT NOT NULL,
        req_qty INTEGER NOT NULL DEFAULT 0,
        approved_qty INTEGER DEFAULT 0,
        status TEXT DEFAULT 'PENDING',
        memo TEXT DEFAULT '',
        requested_at TEXT NOT NULL,
        decided_at TEXT DEFAULT '',
        decided_by TEXT DEFAULT '',
        UNIQUE(deal_id, username)
    )""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_breq_status ON bulk_requests(status)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_breq_user ON bulk_requests(username)")

    # ③ 재고 원장 — lot 단위. received_at 하나로 FIFO와 30일 반품이 모두 풀린다
    conn.execute("""CREATE TABLE IF NOT EXISTS inventory_lots (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        deal_id INTEGER DEFAULT 0,
        product_no TEXT NOT NULL,
        product_name TEXT DEFAULT '',
        owner TEXT NOT NULL,
        unit_cost INTEGER NOT NULL DEFAULT 0,
        split_qty INTEGER DEFAULT 1,
        qty_in INTEGER NOT NULL DEFAULT 0,
        qty_left INTEGER NOT NULL DEFAULT 0,
        received_at TEXT NOT NULL,
        status TEXT DEFAULT 'ACTIVE',
        memo TEXT DEFAULT '',
        created_at TEXT NOT NULL
    )""")
    # 정가(할인 전 영수증 단가) — 나중에 붙인 컬럼이라 ALTER로 채운다
    try:
        conn.execute("ALTER TABLE inventory_lots ADD COLUMN list_price INTEGER DEFAULT 0")
    except Exception:
        pass
    # 결제됨(paid=1) — 이 재고의 구입비를 보유자가 이미 냈다(입고 때 청구했거나
    # 본인이 직접 샀다). 그런 재고를 본인 주문으로 내보낼 때는 다시 청구하지 않는다.
    # 0 = 예전 방식: 입고 때 청구하지 않았으므로 나갈 때 구입가로 청구한다.
    try:
        conn.execute("ALTER TABLE inventory_lots ADD COLUMN paid INTEGER DEFAULT 0")
    except Exception:
        pass
    conn.execute("CREATE INDEX IF NOT EXISTS idx_lot_pno ON inventory_lots(product_no, status)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_lot_owner ON inventory_lots(owner)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_lot_recv ON inventory_lots(received_at)")

    # ④ 차감 이력 + 500원 정산 장부. order_no로 멱등성 보장
    conn.execute("""CREATE TABLE IF NOT EXISTS inventory_moves (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        lot_id INTEGER NOT NULL,
        product_no TEXT DEFAULT '',
        owner TEXT NOT NULL,
        seller TEXT NOT NULL,
        qty INTEGER NOT NULL DEFAULT 0,
        unit_cost INTEGER DEFAULT 0,
        is_cross INTEGER DEFAULT 0,
        surcharge INTEGER DEFAULT 0,
        order_no TEXT DEFAULT '',
        dispatched_at TEXT DEFAULT '',
        platform TEXT DEFAULT '',
        settle_status TEXT DEFAULT 'PENDING',
        settled_at TEXT DEFAULT '',
        created_at TEXT NOT NULL,
        UNIQUE(order_no, lot_id)
    )""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_mv_order ON inventory_moves(order_no)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_mv_seller ON inventory_moves(seller)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_mv_owner ON inventory_moves(owner, settle_status)")


#: 남의 재고를 빌려 쓸 때 — 할인가로 산 재고면 할인가 + 1,000원, 정상가로 산
#  재고면 산 값 그대로. 할인 덕에 싸게 산 몫을 보유자와 나누는 셈이다.
DISCOUNT_CROSS_SURCHARGE = 1000


def cross_surcharge_for(unit_cost, list_price) -> int:
    """남의 재고 1개(팩)에 붙는 웃돈. 정가(list_price)가 산 값보다 크면 할인 구매."""
    try:
        _c, _l = int(unit_cost or 0), int(list_price or 0)
    except (TypeError, ValueError):
        return 0
    return DISCOUNT_CROSS_SURCHARGE if (_c > 0 and _l > _c) else 0


def get_cross_surcharge() -> int:
    """타인 재고 판매 시 웃돈 — 전역 설정으로 조정 가능."""
    try:
        from db_auth import get_global_setting
        v = int(get_global_setting('inventory_cross_surcharge', '') or DEFAULT_CROSS_SURCHARGE)
        return max(0, v)
    except Exception:
        return DEFAULT_CROSS_SURCHARGE


# ── ① 추천건(공지) ────────────────────────────────────────
def create_bulk_deal(product_name: str, sale_price: int, product_no: str = '',
                     normal_price: int = 0, split_qty: int = 1, total_limit: int = 0,
                     deadline: str = '', memo: str = '', image_url: str = '',
                     created_by: str = '') -> int:
    if not (product_name or '').strip():
        return 0
    conn = _conn()
    _ensure_tables(conn)
    cur = conn.execute("""INSERT INTO bulk_deals
        (product_no, product_name, sale_price, normal_price, split_qty, total_limit,
         deadline, memo, image_url, status, created_by, created_at)
        VALUES (?,?,?,?,?,?,?,?,?,'OPEN',?,?)""",
        (str(product_no or '').strip(), product_name.strip(), int(sale_price or 0),
         int(normal_price or 0), max(1, int(split_qty or 1)), max(0, int(total_limit or 0)),
         str(deadline or ''), str(memo or ''), str(image_url or ''),
         str(created_by or ''), _now()))
    deal_id = cur.lastrowid
    conn.commit()
    conn.close()
    return int(deal_id or 0)


def get_bulk_deals(status: str = None, limit: int = 100) -> list:
    conn = _conn()
    _ensure_tables(conn)
    if status:
        rows = conn.execute(
            "SELECT * FROM bulk_deals WHERE status=? ORDER BY id DESC LIMIT ?",
            (status, int(limit))).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM bulk_deals ORDER BY id DESC LIMIT ?", (int(limit),)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_bulk_deal(deal_id: int) -> dict:
    conn = _conn()
    _ensure_tables(conn)
    r = conn.execute("SELECT * FROM bulk_deals WHERE id=?", (int(deal_id),)).fetchone()
    conn.close()
    return dict(r) if r else {}


def set_deal_status(deal_id: int, status: str) -> bool:
    conn = _conn()
    _ensure_tables(conn)
    conn.execute("UPDATE bulk_deals SET status=? WHERE id=?", (str(status), int(deal_id)))
    conn.commit()
    conn.close()
    return True


def delete_bulk_deal(deal_id: int) -> bool:
    """추천건 삭제. 이미 입고된 재고가 있으면 거부한다."""
    conn = _conn()
    _ensure_tables(conn)
    n = conn.execute("SELECT COUNT(*) c FROM inventory_lots WHERE deal_id=?",
                     (int(deal_id),)).fetchone()['c']
    if int(n) > 0:
        conn.close()
        return False
    conn.execute("DELETE FROM bulk_requests WHERE deal_id=?", (int(deal_id),))
    conn.execute("DELETE FROM bulk_deals WHERE id=?", (int(deal_id),))
    conn.commit()
    conn.close()
    return True


# ── ② 요청 / 승인 ─────────────────────────────────────────
def request_bulk_purchase(deal_id: int, username: str, req_qty: int, memo: str = '') -> bool:
    """사용자 대량구매 요청. 같은 추천건에 다시 요청하면 수량을 덮어쓴다(재요청)."""
    if int(req_qty or 0) <= 0:
        return False
    conn = _conn()
    _ensure_tables(conn)
    conn.execute("""INSERT INTO bulk_requests
        (deal_id, username, req_qty, approved_qty, status, memo, requested_at)
        VALUES (?,?,?,0,'PENDING',?,?)
        ON CONFLICT(deal_id, username) DO UPDATE SET
            req_qty=excluded.req_qty, memo=excluded.memo,
            requested_at=excluded.requested_at,
            status=CASE WHEN bulk_requests.status='APPROVED'
                        THEN bulk_requests.status ELSE 'PENDING' END""",
        (int(deal_id), str(username), int(req_qty), str(memo or ''), _now()))
    conn.commit()
    conn.close()
    return True


def get_bulk_requests(deal_id: int = None, username: str = None,
                      status: str = None) -> list:
    conn = _conn()
    _ensure_tables(conn)
    sql = """SELECT r.*, d.product_name, d.product_no, d.sale_price, d.split_qty,
                    d.deadline, d.status AS deal_status
             FROM bulk_requests r
             LEFT JOIN bulk_deals d ON r.deal_id = d.id WHERE 1=1"""
    params = []
    if deal_id is not None:
        sql += " AND r.deal_id=?"; params.append(int(deal_id))
    if username:
        sql += " AND r.username=?"; params.append(str(username))
    if status:
        sql += " AND r.status=?"; params.append(str(status))
    sql += " ORDER BY r.id DESC"
    rows = conn.execute(sql, params).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def decide_bulk_request(req_id: int, approve: bool, approved_qty: int = 0,
                        decided_by: str = '') -> bool:
    """관리자 승인/거절. 승인 수량은 조정 가능(요청 20 → 승인 15)."""
    conn = _conn()
    _ensure_tables(conn)
    if approve:
        conn.execute("""UPDATE bulk_requests
            SET status='APPROVED', approved_qty=?, decided_at=?, decided_by=?
            WHERE id=?""", (max(0, int(approved_qty or 0)), _now(),
                            str(decided_by or ''), int(req_id)))
    else:
        conn.execute("""UPDATE bulk_requests
            SET status='REJECTED', approved_qty=0, decided_at=?, decided_by=?
            WHERE id=?""", (_now(), str(decided_by or ''), int(req_id)))
    conn.commit()
    conn.close()
    return True


def get_deal_request_summary(deal_id: int) -> dict:
    """추천건별 요청/승인 합계 — 한도 대비 잔여 계산용."""
    conn = _conn()
    _ensure_tables(conn)
    r = conn.execute("""SELECT
            COALESCE(SUM(req_qty),0) AS req_total,
            COALESCE(SUM(CASE WHEN status='APPROVED' THEN approved_qty ELSE 0 END),0) AS approved_total,
            COUNT(*) AS n
        FROM bulk_requests WHERE deal_id=?""", (int(deal_id),)).fetchone()
    conn.close()
    return dict(r) if r else {'req_total': 0, 'approved_total': 0, 'n': 0}


# ── ③ 재고 입고 ───────────────────────────────────────────
def _after_intake(owners):
    """입고 직후 — 그 보유자의 '늦게 등록한 입고' 발송분을 자동 차감한다(stock_reconcile).
    실패해도 입고는 그대로다."""
    try:
        import stock_reconcile as _sr
        _sr.run(owners=sorted({str(o) for o in owners if str(o or '').strip()}))
    except Exception:
        pass


def receive_deal_lots(deal_id: int, received_at: str = '', memo: str = '') -> int:
    """승인된 요청들을 재고 lot으로 입고 처리. 이미 입고된 추천건이면 건너뛴다.

    수량 단위 변환: 승인 팩수 × split_qty = 소분 단위 재고
    """
    conn = _conn()
    _ensure_tables(conn)
    exists = conn.execute("SELECT COUNT(*) c FROM inventory_lots WHERE deal_id=?",
                          (int(deal_id),)).fetchone()['c']
    if int(exists) > 0:
        conn.close()
        return 0

    deal = conn.execute("SELECT * FROM bulk_deals WHERE id=?", (int(deal_id),)).fetchone()
    if not deal:
        conn.close()
        return 0
    deal = dict(deal)
    sq = max(1, int(deal.get('split_qty', 1) or 1))
    unit_cost = int(deal.get('sale_price', 0) or 0) // sq   # 소분 1개당 구입가
    recv = received_at or _today()

    reqs = conn.execute(
        "SELECT * FROM bulk_requests WHERE deal_id=? AND status='APPROVED' AND approved_qty>0",
        (int(deal_id),)).fetchall()
    made = 0
    for r in reqs:
        packs = int(r['approved_qty'] or 0)
        units = packs * sq
        if units <= 0:
            continue
        conn.execute("""INSERT INTO inventory_lots
            (deal_id, product_no, product_name, owner, unit_cost, split_qty,
             qty_in, qty_left, received_at, status, memo, created_at)
            VALUES (?,?,?,?,?,?,?,?,?, 'ACTIVE', ?, ?)""",
            (int(deal_id), str(deal.get('product_no') or ''),
             str(deal.get('product_name') or ''), str(r['username']),
             unit_cost, sq, units, units, recv, str(memo or ''), _now()))
        made += 1
    if made:
        conn.execute("UPDATE bulk_deals SET status='PURCHASED' WHERE id=?", (int(deal_id),))
    conn.commit()
    conn.close()
    if made:
        _after_intake([r['username'] for r in reqs])
    return made


def add_lot(product_no: str, product_name: str, owner: str, unit_cost: int,
            qty_packs: int, split_qty: int = 1, received_at: str = '',
            deal_id: int = 0, memo: str = '', list_price: int = 0,
            paid: int = 0) -> int:
    """추천건 없이 재고를 직접 넣는 경로(관리자 수동 입고).

    paid=1: 보유자가 이미 낸 재고(입고 때 청구했거나 본인이 직접 삼)."""
    sq = max(1, int(split_qty or 1))
    units = int(qty_packs or 0) * sq
    if units <= 0:
        return 0
    conn = _conn()
    _ensure_tables(conn)
    cur = conn.execute("""INSERT INTO inventory_lots
        (deal_id, product_no, product_name, owner, unit_cost, split_qty,
         qty_in, qty_left, received_at, status, memo, created_at, list_price, paid)
        VALUES (?,?,?,?,?,?,?,?,?, 'ACTIVE', ?, ?, ?, ?)""",
        (int(deal_id or 0), str(product_no or ''), str(product_name or ''), str(owner),
         int(unit_cost or 0) // sq, sq, units, units,
         received_at or _today(), str(memo or ''), _now(),
         int(list_price or 0) // sq, 1 if paid else 0))
    lot_id = cur.lastrowid
    conn.commit()
    conn.close()
    _after_intake([owner])
    return int(lot_id or 0)


def add_lot_units(product_no: str, product_name: str, owner: str,
                  pack_unit_cost: int, qty_units: int, split_qty: int = 1,
                  received_at: str = '', memo: str = '',
                  pack_list_price: int = 0, paid: int = 0) -> int:
    """소분 단위 수량으로 직접 입고 (영수증 정산의 '남은 재고'용).

    add_lot은 팩 수를 받아 units = 팩수 x split_qty로 환산하는데, 영수증에서
    남는 양은 팩의 배수가 아닐 수 있다(1팩을 4소분해 2개만 팔면 2소분 잔량).
    그래서 소분 단위를 그대로 받는 경로를 둔다.
    pack_unit_cost는 팩 단가 — 여기서 소분 단가로 나눈다(add_lot과 동일).
    """
    sq = max(1, int(split_qty or 1))
    units = int(qty_units or 0)
    if units <= 0:
        return 0
    conn = _conn()
    _ensure_tables(conn)
    cur = conn.execute("""INSERT INTO inventory_lots
        (deal_id, product_no, product_name, owner, unit_cost, split_qty,
         qty_in, qty_left, received_at, status, memo, created_at, list_price, paid)
        VALUES (?,?,?,?,?,?,?,?,?, 'ACTIVE', ?, ?, ?, ?)""",
        (0, str(product_no or ''), str(product_name or ''), str(owner),
         int(pack_unit_cost or 0) // sq, sq, units, units,
         received_at or _today(), str(memo or ''), _now(),
         int(pack_list_price or 0) // sq, 1 if paid else 0))
    lot_id = cur.lastrowid
    conn.commit()
    conn.close()
    _after_intake([owner])
    return int(lot_id or 0)


def adjust_stock(owner: str, product_no: str, units: int, reason: str,
                 by: str = '', product_name: str = '', unit_cost: int = 0,
                 split_qty: int = 1, paid: int = 0, only_lot: int = 0) -> dict:
    """관리자 수동 입출고 — 실물과 장부가 어긋났을 때 맞춘다.

    자동 경로(영수증 배정·판매 차감)만으로는 맞출 수 없는 일이 생긴다.
    파손·분실·반품, 매장에서 직접 더 사 온 것, 세어 보니 장부와 다른 것.
    그때마다 DB를 손으로 고치면 왜 그렇게 됐는지 아무도 설명할 수 없다.

    units > 0  입고 — 새 lot을 만든다.
    units < 0  출고 — 오래된 입고분부터(FIFO) 뺀다. 남은 재고보다 많이 뺄 수 없다.

    사유는 필수다. 나중에 "이 수량이 왜 이렇게 됐나"에 답할 근거가 이것뿐이다.
    출고는 inventory_moves에 ADJ- 주문번호로 남긴다 — 판매 차감과 같은 표에
    있어야 '이 lot이 어디로 갔나'가 한 줄기로 읽힌다. (order_no, lot_id)가
    유니크라 조정마다 다른 번호를 쓴다.

    반환: {'ok', 'msg', 'units', 'lots'}
    """
    units = int(units or 0)
    owner = str(owner or '').strip()
    product_no = str(product_no or '').strip()
    note = str(reason or '').strip()
    if not (owner and product_no):
        return {'ok': False, 'msg': '보유자와 상품번호가 필요합니다.', 'units': 0, 'lots': 0}
    if units == 0:
        return {'ok': False, 'msg': '조정 수량이 0입니다.', 'units': 0, 'lots': 0}
    if not note:
        return {'ok': False, 'msg': '조정 사유를 입력하세요.', 'units': 0, 'lots': 0}

    if units > 0:
        lot_id = add_lot_units(
            product_no=product_no, product_name=product_name, owner=owner,
            pack_unit_cost=int(unit_cost or 0), qty_units=units,
            split_qty=max(1, int(split_qty or 1)), received_at=_today(),
            memo="관리자 수동 입고 · %s%s" % (note, (" (%s)" % by) if by else ''),
            paid=paid)
        if not lot_id:
            return {'ok': False, 'msg': '입고에 실패했습니다.', 'units': 0, 'lots': 0}
        return {'ok': True, 'msg': '입고 %d개' % units, 'units': units, 'lots': 1,
                'lot_id': int(lot_id)}

    need = -units
    conn = _conn()
    _ensure_tables(conn)
    try:
        lots = conn.execute(
            """SELECT * FROM inventory_lots
               WHERE owner=? AND product_no=? AND status='ACTIVE' AND qty_left>0
               ORDER BY received_at ASC, id ASC""",
            (owner, product_no)).fetchall()
        have = sum(int(l['qty_left'] or 0) for l in lots)
        if have < need:
            return {'ok': False, 'units': 0, 'lots': 0,
                    'msg': '남은 재고 %d개보다 많이 뺄 수 없습니다 (요청 %d개).' % (have, need)}

        if only_lot:
            # 그 입고분에서만 뺀다 — 고객반품 재입고 취소처럼 '어느 물건'인지 정해진 경우.
            #   FIFO로 빼면 남의 다른 매입분이 깎인다(10/23 반품#17 취소가 lot 53을 깎음).
            lots = [l for l in lots if int(l['id']) == int(only_lot)]
            if sum(int(l['qty_left'] or 0) for l in lots) < need:
                return {'ok': False, 'units': 0, 'lots': 0,
                        'msg': '그 입고분(lot %s)에 남은 수량이 %d개보다 적습니다 — 이미 팔렸거나 빠졌습니다.'
                               % (only_lot, need)}
        now = _now()
        tag = 'ADJ-%s' % datetime.now().strftime('%Y%m%d%H%M%S%f')
        taken, n_lots, taken_lots = 0, 0, []
        for i, lot in enumerate(lots):
            if taken >= need:
                break
            take = min(need - taken, int(lot['qty_left'] or 0))
            if take <= 0:
                continue
            conn.execute("UPDATE inventory_lots SET qty_left=qty_left-? WHERE id=?",
                         (take, int(lot['id'])))
            conn.execute(
                """INSERT INTO inventory_moves
                   (lot_id, product_no, owner, seller, qty, unit_cost, is_cross,
                    surcharge, order_no, dispatched_at, platform, settle_status,
                    created_at)
                   VALUES (?,?,?,?,?,?,0,0,?,?,'adjust','SETTLED',?)""",
                (int(lot['id']), product_no, owner, owner, take,
                 int(lot['unit_cost'] or 0), '%s-%d' % (tag, i), _today(), now))
            taken += take
            n_lots += 1
            taken_lots.append({'lot_id': int(lot['id']), 'qty': take,
                               'unit_cost': int(lot['unit_cost'] or 0),
                               'paid': int(lot['paid'] or 0), 'memo': str(lot['memo'] or '')})
        conn.commit()
    finally:
        conn.close()
    # 결제된 재고(보유자가 값을 낸 것)만 '보유자 돈'이다 — 매장반품 적립의 상한
    return {'ok': True, 'msg': '출고 %d개 (lot %d개에서)' % (taken, n_lots),
            'units': -taken, 'lots': n_lots, 'taken_lots': taken_lots,
            'paid_units': sum(t['qty'] for t in taken_lots if t['paid']),
            'paid_amount': sum(t['qty'] * t['unit_cost'] for t in taken_lots if t['paid'])}


def find_lots_by_memo(memo_prefix: str, received_at: str = '') -> list:
    """memo 접두어(+입고일)로 기존 lot 조회 — 같은 영수증을 두 번 입고하는 사고 방지."""
    conn = _conn()
    _ensure_tables(conn)
    sql = "SELECT * FROM inventory_lots WHERE memo LIKE ?"
    args = [str(memo_prefix or '') + '%']
    if received_at:
        sql += " AND received_at=?"
        args.append(str(received_at))
    rows = conn.execute(sql, args).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_inventory_lots(owner: str = None, product_no: str = None,
                       only_active: bool = True) -> list:
    conn = _conn()
    _ensure_tables(conn)
    sql = "SELECT * FROM inventory_lots WHERE 1=1"
    params = []
    if owner:
        sql += " AND owner=?"; params.append(str(owner))
    if product_no:
        sql += " AND product_no=?"; params.append(str(product_no))
    if only_active:
        sql += " AND status='ACTIVE' AND qty_left>0"
    sql += " ORDER BY received_at, id"
    rows = conn.execute(sql, params).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_stock_summary(owner: str = None) -> list:
    """상품별 재고 요약 — 보유자별 잔여/입고/경과일."""
    conn = _conn()
    _ensure_tables(conn)
    sql = """SELECT product_no, product_name, owner,
                    SUM(qty_left) AS qty_left, SUM(qty_in) AS qty_in,
                    SUM(CASE WHEN COALESCE(paid,0)=1 THEN qty_left ELSE 0 END) AS paid_left,
                    MAX(unit_cost) AS unit_cost,
                    MAX(COALESCE(list_price, 0)) AS list_price,
                    MIN(received_at) AS oldest_at,
                    CAST(julianday('now') - julianday(MIN(received_at)) AS INTEGER) AS age_days
             FROM inventory_lots
             WHERE status='ACTIVE' AND qty_left>0"""
    params = []
    if owner:
        sql += " AND owner=?"; params.append(str(owner))
    sql += " GROUP BY product_no, product_name, owner ORDER BY age_days DESC"
    rows = conn.execute(sql, params).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def set_lot_paid(lot_id: int, paid: int) -> bool:
    """재고 한 건의 결제됨 표시를 바꾼다(이미 따로 청구한 옛 재고를 바로잡을 때)."""
    conn = _conn()
    _ensure_tables(conn)
    try:
        cur = conn.execute("UPDATE inventory_lots SET paid=? WHERE id=?",
                           (1 if paid else 0, int(lot_id)))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def own_unpaid_units(owner: str, product_no: str, units: int, order_no: str = '') -> dict:
    """보유자가 자기 재고에서 units개를 내보낼 때 그중 **아직 안 낸** 수량과 금액.

    차감 순서는 consume_for_sale(owner=…)와 같다(오래된 입고부터). 결제된 재고
    (입고 때 청구했거나 본인이 직접 산 것)는 다시 청구하지 않고, 예전 방식으로
    들어온 미결제 재고만 그 구입가로 청구한다.
    반환: {'unpaid_units', 'unpaid_amount', 'paid_units', 'have'}
    """
    out = {'unpaid_units': 0, 'unpaid_amount': 0, 'paid_units': 0, 'have': 0}
    need = int(units or 0)
    if need <= 0 or not str(owner or '').strip() or not str(product_no or '').strip():
        return out
    conn = _conn()
    _ensure_tables(conn)
    # 발송할 때 이미 그 재고에서 빠졌으면(일괄발송의 자동 차감) 남은 재고가 아니라
    # **실제로 빠진 lot**으로 판단해야 한다 — 남은 재고를 보면 다음 lot을 보게 된다.
    if str(order_no or '').strip():
        try:
            mv = conn.execute(
                """SELECT m.qty, m.unit_cost, COALESCE(l.paid,0) AS paid
                   FROM inventory_moves m LEFT JOIN inventory_lots l ON l.id=m.lot_id
                   WHERE m.order_no=? AND m.owner=?""",
                (str(order_no).strip(), str(owner).strip())).fetchall()
        except Exception:
            mv = []
        if mv:
            conn.close()
            for m in mv:
                q = int(m['qty'] or 0)
                if int(m['paid'] or 0):
                    out['paid_units'] += q
                else:
                    out['unpaid_units'] += q
                    out['unpaid_amount'] += q * int(m['unit_cost'] or 0)
            out['have'] = out['paid_units'] + out['unpaid_units']
            return out
    try:
        lots = conn.execute(
            """SELECT qty_left, unit_cost, COALESCE(paid,0) AS paid FROM inventory_lots
               WHERE product_no=? AND owner=? AND status='ACTIVE' AND qty_left>0
               ORDER BY received_at ASC, id ASC""",
            (str(product_no).strip(), str(owner).strip())).fetchall()
    finally:
        conn.close()
    for lot in lots:
        out['have'] += int(lot['qty_left'] or 0)
    for lot in lots:
        if need <= 0:
            break
        take = min(need, int(lot['qty_left'] or 0))
        if int(lot['paid'] or 0):
            out['paid_units'] += take
        else:
            out['unpaid_units'] += take
            out['unpaid_amount'] += take * int(lot['unit_cost'] or 0)
        need -= take
    return out


# ── ④ 판매 차감 (핵심) ────────────────────────────────────
def consume_for_sale(seller: str, product_no: str, units: int, order_no: str,
                     dispatched_at: str = '', platform: str = '', owner: str = '') -> dict:
    """발송된 주문 1건만큼 재고를 차감한다.

    차감 대상: owner를 주면 그 보유자 재고, 안 주면 **판매자 본인 재고만**
    (오래된 입고분부터). 타인 재고는 관리자가 보유자를 고른 경우에만 빠지고,
    그때 보유자에게 구입가+500원(소분 1개당)이 붙는다.

    멱등성: 같은 order_no로 이미 차감했으면 아무것도 하지 않는다.
    log_dispatch_success가 INSERT OR REPLACE라 재실행이 가능하기 때문.

    재고가 없는 상품(대량구매 대상이 아닌 일반 상품)이면 조용히 0을 반환한다.

    owner: 이 보유자 재고에서만 뺀다 — 영수증 정산 '📦 재고 출고'에서 관리자가
      보유자를 골랐을 때(platform='settle'). 비우면 위 기본 순서.

    반환: {'consumed': 차감된 소분 수, 'shortage': 재고 부족분,
           'surcharge': 웃돈 합계, 'moves': [...], 'skipped': bool}
    """
    out = {'consumed': 0, 'shortage': 0, 'surcharge': 0, 'moves': [], 'skipped': False}
    units = int(units or 0)
    product_no = str(product_no or '').strip()
    order_no = str(order_no or '').strip()
    if units <= 0 or not product_no or not order_no:
        return out

    conn = _conn()
    _ensure_tables(conn)

    # 멱등성 — 이미 이 주문으로 차감된 적이 있으면 재차감 금지
    dup = conn.execute("SELECT COUNT(*) c FROM inventory_moves WHERE order_no=?",
                       (order_no,)).fetchone()['c']
    if int(dup) > 0:
        conn.close()
        out['skipped'] = True
        return out

    # 보유자를 안 정했으면 **판매자 본인 재고에서만** 뺀다. 예전엔 본인 재고가
    # 없으면 남의 재고(오래된 입고분)에서 자동으로 뺐는데, 그 물건을 실제로 누구
    # 것에서 가져왔는지는 아무도 확인하지 않았다 — 10/22 이수진이 직접 사서 넣은
    # 그릭요거트 6개가 더블루샾·고영부 발송으로 전부 빠졌다. 남의 재고는 관리자가
    # 영수증 정산 '📦 재고 출고'에서 보유자를 골라야만 뺀다(owner 지정).
    lots = conn.execute(
        """SELECT * FROM inventory_lots
           WHERE product_no=? AND owner=? AND status='ACTIVE' AND qty_left>0
           ORDER BY received_at ASC, id ASC""",
        (product_no, str(owner or seller).strip())).fetchall()
    if not lots:
        if str(owner or '').strip():
            out['shortage'] = units   # 고른 보유자에게 재고가 없다 — 부르는 쪽이 알린다
        conn.close()
        return out   # 본인 재고 없음 — 남의 것이면 정산에서 관리자가 보유자를 고른다

    remain = units
    now = _now()
    for lot in lots:
        if remain <= 0:
            break
        take = min(remain, int(lot['qty_left'] or 0))
        if take <= 0:
            continue
        is_cross = 1 if str(lot['owner']) != str(seller) else 0
        try:
            _lp = lot['list_price']
        except (IndexError, KeyError):
            _lp = 0
        sur = cross_surcharge_for(lot['unit_cost'], _lp) * take if is_cross else 0
        conn.execute("""INSERT OR IGNORE INTO inventory_moves
            (lot_id, product_no, owner, seller, qty, unit_cost, is_cross, surcharge,
             order_no, dispatched_at, platform, settle_status, created_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?, ?, ?)""",
            (int(lot['id']), product_no, str(lot['owner']), str(seller), take,
             int(lot['unit_cost'] or 0), is_cross, sur, order_no,
             str(dispatched_at or ''), str(platform or ''),
             'PENDING' if is_cross else 'NA', now))
        conn.execute("UPDATE inventory_lots SET qty_left=qty_left-? WHERE id=?",
                     (take, int(lot['id'])))
        out['moves'].append({'lot_id': int(lot['id']), 'owner': str(lot['owner']),
                             'qty': take, 'is_cross': is_cross, 'surcharge': sur})
        out['consumed'] += take
        out['surcharge'] += sur
        remain -= take

    out['shortage'] = max(0, remain)
    conn.commit()
    conn.close()
    return out


def revert_sale(order_no: str) -> int:
    """차감 취소 — 주문 취소/반품 시 재고를 되돌린다."""
    order_no = str(order_no or '').strip()
    if not order_no:
        return 0
    conn = _conn()
    _ensure_tables(conn)
    moves = conn.execute("SELECT * FROM inventory_moves WHERE order_no=?",
                         (order_no,)).fetchall()
    n = 0
    for m in moves:
        conn.execute("UPDATE inventory_lots SET qty_left=qty_left+? WHERE id=?",
                     (int(m['qty'] or 0), int(m['lot_id'])))
        n += 1
    conn.execute("DELETE FROM inventory_moves WHERE order_no=?", (order_no,))
    conn.commit()
    conn.close()
    return n


def revert_dispatch_moves(order_nos: list) -> int:
    """발송 기록을 지울 때 — 그 발송이 만든 재고 차감만 되돌린다.

    영수증 정산 차감(platform='settle')과 이미 돈이 오간 타인재고 차감(SETTLED)은 남긴다.
    반환: 되돌린 차감 건수
    """
    onos = [str(o).strip() for o in (order_nos or []) if str(o or '').strip()]
    if not onos:
        return 0
    conn = _conn()
    _ensure_tables(conn)
    n = 0
    try:
        for o in onos:
            moves = conn.execute(
                "SELECT * FROM inventory_moves WHERE order_no=? AND COALESCE(platform,'')<>'settle' "
                "AND COALESCE(settle_status,'')<>'SETTLED'", (o,)).fetchall()
            for m in moves:
                conn.execute("UPDATE inventory_lots SET qty_left=qty_left+? WHERE id=?",
                             (int(m['qty'] or 0), int(m['lot_id'])))
                conn.execute("DELETE FROM inventory_moves WHERE id=?", (int(m['id']),))
                n += 1
        conn.commit()
    finally:
        conn.close()
    return n


def revert_settle_moves(order_nos: list) -> int:
    """영수증 정산('📦 재고 출고')이 만든 차감만 되돌린다 — platform='settle'.

    정산을 취소·수정·초기화하면 그 정산이 뺀 재고도 장부로 돌아와야 한다.
    발송이 만든 차감(실제로 물건이 나간 기록)은 건드리지 않는다. 타인재고
    정산을 이미 마친(SETTLED) 차감도 남긴다 — 돈이 오간 근거가 사라진다.
    반환: 되돌린 차감 건수
    """
    onos = [str(o).strip() for o in (order_nos or []) if str(o or '').strip()]
    if not onos:
        return 0
    conn = _conn()
    _ensure_tables(conn)
    n = 0
    try:
        CHUNK = 900
        for i in range(0, len(onos), CHUNK):
            part = onos[i:i + CHUNK]
            ph = ",".join("?" * len(part))
            moves = conn.execute(
                f"""SELECT * FROM inventory_moves
                    WHERE platform='settle' AND COALESCE(settle_status,'')<>'SETTLED'
                      AND order_no IN ({ph})""", part).fetchall()
            for m in moves:
                conn.execute("UPDATE inventory_lots SET qty_left=qty_left+? WHERE id=?",
                             (int(m['qty'] or 0), int(m['lot_id'])))
                conn.execute("DELETE FROM inventory_moves WHERE id=?", (int(m['id']),))
                n += 1
        conn.commit()
    finally:
        conn.close()
    return n


def get_surcharge_map(seller: str, order_nos: list) -> dict:
    """주문번호 → 이 판매자가 타인 재고를 써서 추가로 부담하는 웃돈 합계.

    수익계산의 구입가격에 더해진다. 자기 재고로 나간 건은 0.
    """
    order_nos = [str(o).strip() for o in (order_nos or []) if str(o).strip()]
    if not order_nos or not seller:
        return {}
    conn = _conn()
    _ensure_tables(conn)
    out = {}
    CHUNK = 900   # SQLite 변수 한도 회피 (db_dispatch_log와 동일 패턴)
    for i in range(0, len(order_nos), CHUNK):
        chunk = order_nos[i:i + CHUNK]
        ph = ",".join("?" * len(chunk))
        rows = conn.execute(
            f"""SELECT order_no, COALESCE(SUM(surcharge),0) AS sur
                FROM inventory_moves
                WHERE seller=? AND is_cross=1 AND order_no IN ({ph})
                GROUP BY order_no""",
            [str(seller)] + chunk).fetchall()
        for r in rows:
            out[str(r['order_no'])] = int(r['sur'] or 0)
    conn.close()
    return out


def get_moves(seller: str = None, owner: str = None, only_cross: bool = False,
              settle_status: str = None, limit: int = 500) -> list:
    conn = _conn()
    _ensure_tables(conn)
    # 차감 기록엔 상품명이 없다 — 입고(lot)에서 붙여 낸다
    sql = ("SELECT m.*, COALESCE(l.product_name,'') AS product_name "
           "FROM inventory_moves m LEFT JOIN inventory_lots l ON l.id = m.lot_id WHERE 1=1")
    params = []
    if seller:
        sql += " AND m.seller=?"; params.append(str(seller))
    if owner:
        sql += " AND m.owner=?"; params.append(str(owner))
    if only_cross:
        sql += " AND m.is_cross=1"
    if settle_status:
        sql += " AND m.settle_status=?"; params.append(str(settle_status))
    sql += " ORDER BY m.id DESC LIMIT ?"
    params.append(int(limit))
    rows = conn.execute(sql, params).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_product_history(owner: str, product_no: str) -> dict:
    """한 보유자의 한 상품 — 입고분(취소 포함)과 그 입고분에서 빠진 기록 전부(오래된 순)."""
    conn = _conn()
    _ensure_tables(conn)
    lots = [dict(r) for r in conn.execute(
        "SELECT * FROM inventory_lots WHERE owner=? AND product_no=? ORDER BY received_at, id",
        (str(owner), str(product_no))).fetchall()]
    moves = []
    if lots:
        ids = [l['id'] for l in lots]
        moves = [dict(r) for r in conn.execute(
            "SELECT * FROM inventory_moves WHERE lot_id IN (%s) "
            "ORDER BY COALESCE(NULLIF(dispatched_at,''), created_at), id" % ','.join('?' * len(ids)),
            ids).fetchall()]
    conn.close()
    return {'lots': lots, 'moves': moves}


BORROW_MEMO = '빌려 출고 때 등록'


def get_borrow_lots(owner: str) -> list:
    """보유자의 빌려 출고 입고분 — 실제 재고가 있는데 장부에서 못 찾아 따로 등록·차감된 것
    ('빌려 출고 때 등록' 메모·'BORROW-' 번호·예전 LOAN 상태). 다 쓴 것(남은 0)만 — 남은 수량이
    있는 건 실제로 있는 물건일 수 있어 옮기지 않는다. 각 입고분에 차감 기록(moves)을 붙인다."""
    conn = _conn()
    _ensure_tables(conn)
    lots = [dict(r) for r in conn.execute(
        "SELECT * FROM inventory_lots WHERE owner=? AND status IN ('ACTIVE','LOAN') AND COALESCE(qty_left,0)=0 AND (memo LIKE ? OR product_no LIKE 'BORROW-%' OR status='LOAN') AND EXISTS (SELECT 1 FROM inventory_moves mv WHERE mv.lot_id=inventory_lots.id) "
        "ORDER BY received_at, id", (str(owner), '%' + BORROW_MEMO + '%')).fetchall()]
    for l in lots:
        l['moves'] = [dict(r) for r in conn.execute(
            "SELECT * FROM inventory_moves WHERE lot_id=? ORDER BY id", (l['id'],)).fetchall()]
    conn.close()
    return lots


def drop_loan_moves(owner: str, order_no: str, note: str = '') -> int:
    """이 주문이 보유자의 1회용 빌려 출고 재고(LOAN·'빌려 출고 때 등록', 남은 0)에서 빠진 기록을
    지우고 그 재고를 MERGED로 닫는다 — 같은 주문을 실제 재고에서 다시 빼기 전에 부른다
    (차감은 주문번호로 한 번만이라 남겨 두면 실제 재고에서 안 빠진다). 반환: 지운 기록 수."""
    owner, order_no = str(owner or '').strip(), str(order_no or '').strip()
    if not owner or not order_no:
        return 0
    conn = _conn()
    _ensure_tables(conn)
    n = 0
    try:
        rows = conn.execute(
            "SELECT m.id mid, l.id lid, l.memo FROM inventory_moves m JOIN inventory_lots l ON l.id=m.lot_id "
            "WHERE m.order_no=? AND l.owner=? AND COALESCE(l.qty_left,0)=0 "
            "AND l.status IN ('ACTIVE','LOAN') AND (l.status='LOAN' OR l.memo LIKE ?)",
            (order_no, owner, '%' + BORROW_MEMO + '%')).fetchall()
        for r in rows:
            conn.execute("DELETE FROM inventory_moves WHERE id=?", (r['mid'],))
            if not conn.execute("SELECT 1 FROM inventory_moves WHERE lot_id=?", (r['lid'],)).fetchone():
                conn.execute("UPDATE inventory_lots SET status='MERGED', memo=? WHERE id=?",
                             (f"{r['memo'] or ''} → 실제 재고에서 다시 차감 {note}".strip(), r['lid']))
            n += 1
        conn.commit()
    finally:
        conn.close()
    return n


def merge_borrow_lots(owner: str, product_no: str, lot_ids: list, by: str = '') -> dict:
    """빌려 출고로 따로 등록된 입고분의 차감을 그 보유자의 실제 재고(product_no)로 옮긴다.

    차감 기록은 그대로(주문번호·판매자·정산 상태 유지) 실제 입고분을 가리키게 바꾸고 실제
    재고 남은 수량을 그만큼 줄인다(오래된 입고분부터). 빌려 출고 입고분은 'MERGED'로 닫는다.
    그 주문의 정산 행 상품번호도 실제 번호로 바꾼다. 실제 재고가 모자라면 그 입고분은 건너뛴다.
    정산을 취소하면 revert_settle_moves가 실제 재고로 되돌린다.
    """
    owner, product_no = str(owner or '').strip(), str(product_no or '').strip()
    out = {'merged': 0, 'units': 0, 'short': [], 'skipped': []}
    if not owner or not product_no or product_no.startswith('BORROW-'):
        out['skipped'].append('실제 상품번호가 필요합니다')
        return out
    conn = _conn()
    _ensure_tables(conn)
    now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    has_settle = bool(conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='settle_item'").fetchone())
    try:
        for lid in [int(x) for x in (lot_ids or [])]:
            bl = conn.execute("SELECT * FROM inventory_lots WHERE id=? AND owner=? AND "
                              "status IN ('ACTIVE','LOAN') AND COALESCE(qty_left,0)=0 AND (memo LIKE ? OR product_no LIKE 'BORROW-%' OR status='LOAN') AND EXISTS (SELECT 1 FROM inventory_moves mv WHERE mv.lot_id=inventory_lots.id)",
                              (lid, owner, '%' + BORROW_MEMO + '%')).fetchone()
            if not bl or str(bl['product_no']) == product_no:
                out['skipped'].append(str(lid))
                continue
            mvs = conn.execute("SELECT * FROM inventory_moves WHERE lot_id=? ORDER BY id",
                               (lid,)).fetchall()
            need = sum(int(m['qty'] or 0) for m in mvs)
            real = conn.execute(
                "SELECT id, qty_left FROM inventory_lots WHERE owner=? AND product_no=? "
                "AND status='ACTIVE' AND qty_left>0 ORDER BY received_at, id",
                (owner, product_no)).fetchall()
            if sum(int(r['qty_left']) for r in real) < need:
                out['short'].append(str(bl['product_name'] or '')[:20])
                continue
            left = {int(r['id']): int(r['qty_left']) for r in real}
            order = [int(r['id']) for r in real]
            for m in mvs:
                q = int(m['qty'] or 0)
                first = True
                for rid in order:
                    if q <= 0:
                        break
                    take = min(q, left[rid])
                    if take <= 0:
                        continue
                    ex = conn.execute("SELECT id FROM inventory_moves WHERE order_no=? AND lot_id=?",
                                      (m['order_no'], rid)).fetchone()
                    if ex:
                        conn.execute("UPDATE inventory_moves SET qty=qty+? WHERE id=?", (take, ex['id']))
                    elif first:
                        conn.execute("UPDATE inventory_moves SET lot_id=?, product_no=?, qty=? WHERE id=?",
                                     (rid, product_no, take, m['id']))
                        first = False
                    else:
                        conn.execute(
                            "INSERT INTO inventory_moves (lot_id, product_no, owner, seller, qty, unit_cost, "
                            "is_cross, surcharge, order_no, dispatched_at, platform, settle_status, "
                            "settled_at, created_at) VALUES (?,?,?,?,?,?,?,0,?,?,?,?,?,?)",
                            (rid, product_no, m['owner'], m['seller'], take, m['unit_cost'],
                             m['is_cross'], m['order_no'], m['dispatched_at'], m['platform'],
                             m['settle_status'], m['settled_at'], m['created_at']))
                    conn.execute("UPDATE inventory_lots SET qty_left=qty_left-? WHERE id=?", (take, rid))
                    left[rid] -= take
                    q -= take
                if first:      # 원래 기록이 다른 기록에 합쳐졌다 — 남은 원래 기록은 지운다
                    conn.execute("DELETE FROM inventory_moves WHERE id=?", (m['id'],))
                if has_settle and m['order_no']:
                    conn.execute("UPDATE settle_item SET product_no=? WHERE order_no=? AND product_no=?",
                                 (product_no, m['order_no'], bl['product_no']))
            conn.execute("UPDATE inventory_lots SET status='MERGED', qty_left=0, memo=? WHERE id=?",
                         (f"{bl['memo'] or ''} → {now[:16]} {by} 실제 재고 {product_no}로 옮김", lid))
            out['merged'] += 1
            out['units'] += need
        conn.commit()
    finally:
        conn.close()
    return out


# ── ⑤ 500원 정산 장부 (관리자 중개) ───────────────────────
def record_loan_sale(seller: str, owner: str, product_no: str, product_name: str,
                     qty: int, amount: int, order_no: str, dispatched_at: str = '') -> int:
    """재고 장부에 없던 남의 물건을 빌려 보낸 건 — 정산 장부(타인 재고 판매)에 올린다.

    빌려준 사람(owner)이 재고를 장부에 안 올려 둔 채 판매자(seller)에게 빌려준
    경우다. 장부에 없으니 차감할 입고가 없고, 그래서 정산 장부에도 안 떠 빌려준
    사람에게 줄 돈이 어디에도 남지 않았다. 관리자가 정한 금액(amount)으로
    · 빌려준 사람 앞으로 '빌려줌(LOAN)' 입고 1건(남은 수량 0 — 재고 목록엔 안 보임)
    · 그 입고를 가리키는 타인 재고 차감 1건(is_cross=1, platform='settle')
    을 남긴다. 정산을 취소하면 revert_settle_moves가 차감을 지운다.
    금액은 판매자에게 청구한 금액 그대로 빌려준 사람에게 준다(웃돈 포함 총액).
    반환: 차감 기록 id (실패 0)
    """
    seller, owner = str(seller or '').strip(), str(owner or '').strip()
    order_no = str(order_no or '').strip()
    qty = max(1, int(qty or 1))
    amount = max(0, int(amount or 0))
    if not (seller and owner and order_no and amount) or seller == owner:
        return 0
    conn = _conn()
    _ensure_tables(conn)
    try:
        _old = conn.execute(
            "SELECT m.id FROM inventory_moves m JOIN inventory_lots l ON l.id=m.lot_id "
            "WHERE m.order_no=? AND l.status='LOAN'", (order_no,)).fetchone()
        if _old:
            return int(_old['id'])                  # 같은 주문을 다시 정산 요청해도 한 번만
        _now_s = _now()
        _day = str(dispatched_at or '')[:10] or _now_s[:10]
        unit = amount // qty
        _memo = f"빌려줌 → {seller} · 주문 {order_no} (재고 장부에 없던 물건)"
        # 정산을 취소했다가 다시 하면 그 주문의 '빌려줌' 입고가 남아 있다 — 다시 쓴다
        _lot = conn.execute("SELECT id FROM inventory_lots WHERE status='LOAN' AND memo=?",
                            (_memo,)).fetchone()
        if _lot:
            lot_id = int(_lot['id'])
            conn.execute("UPDATE inventory_lots SET owner=?, unit_cost=?, qty_in=?, qty_left=0,"
                         " list_price=? WHERE id=?", (owner, unit, qty, unit, lot_id))
        else:
            cur = conn.execute(
                "INSERT INTO inventory_lots (product_no, product_name, owner, unit_cost,"
                " split_qty, qty_in, qty_left, received_at, status, memo, created_at,"
                " list_price, paid) VALUES (?,?,?,?,1,?,0,?,'LOAN',?,?,?,1)",
                (str(product_no or ''), str(product_name or ''), owner, unit, qty, _day,
                 _memo, _now_s, unit))
            lot_id = cur.lastrowid
        cur = conn.execute(
            "INSERT INTO inventory_moves (lot_id, product_no, owner, seller, qty, unit_cost,"
            " is_cross, surcharge, order_no, dispatched_at, platform, created_at)"
            " VALUES (?,?,?,?,?,?,1,?,?,?,'settle',?)",
            (lot_id, str(product_no or ''), owner, seller, qty, unit,
             amount - unit * qty, order_no, _day, _now_s))
        conn.commit()
        return int(cur.lastrowid or 0)
    finally:
        conn.close()


def get_cross_settlement_summary(settle_status: str = 'PENDING') -> list:
    """관리자 정산 장부 — 보유자별/판매자별 주고받을 금액.

    관리자가 B에게 받아 A에게 준다: 금액 = (구입가 + 500) × 수량
    """
    conn = _conn()
    _ensure_tables(conn)
    rows = conn.execute("""SELECT owner, seller, product_no,
                MAX(product_no) AS pno,
                SUM(qty) AS qty,
                SUM(surcharge) AS surcharge,
                SUM((unit_cost * qty) + surcharge) AS payable
            FROM inventory_moves
            WHERE is_cross=1 AND settle_status=?
            GROUP BY owner, seller, product_no
            ORDER BY owner, seller""", (str(settle_status),)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_cross_moves(owner: str, seller: str, product_no: str = None,
                    settle_status: str = 'PENDING') -> list:
    """정산 장부 한 줄(보유자×판매자×상품)을 이루는 차감 건 — 어느 주문이 얼마인지.
    lot을 붙여 상품명·입고일을 함께 낸다. 금액 = 구입가 × 수량 + 웃돈."""
    conn = _conn()
    _ensure_tables(conn)
    sql = """SELECT m.*, l.product_name AS product_name, l.received_at AS lot_received_at,
                    l.status AS lot_status
             FROM inventory_moves m LEFT JOIN inventory_lots l ON l.id = m.lot_id
             WHERE m.is_cross=1 AND m.settle_status=? AND m.owner=? AND m.seller=?"""
    params = [str(settle_status), str(owner), str(seller)]
    if product_no:
        sql += " AND m.product_no=?"; params.append(str(product_no))
    sql += " ORDER BY m.dispatched_at DESC, m.id DESC"
    rows = conn.execute(sql, params).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def mark_cross_settled(owner: str, seller: str, product_no: str = None) -> int:
    conn = _conn()
    _ensure_tables(conn)
    sql = ("UPDATE inventory_moves SET settle_status='SETTLED', settled_at=? "
           "WHERE is_cross=1 AND settle_status='PENDING' AND owner=? AND seller=?")
    params = [_now(), str(owner), str(seller)]
    if product_no:
        sql += " AND product_no=?"; params.append(str(product_no))
    cur = conn.execute(sql, params)
    n = cur.rowcount
    conn.commit()
    conn.close()
    return int(n or 0)


# ── ⑥ 30일 반품 대상 ──────────────────────────────────────
def get_return_due_lots(days: int = 30, owner: str = None) -> list:
    """입고 후 N일이 지나도 남아있는 재고 — 반품 권장 대상.

    상태를 자동으로 바꾸지는 않는다. 목록만 뽑아 알림으로 보낸다.
    """
    conn = _conn()
    _ensure_tables(conn)
    sql = """SELECT *, CAST(julianday('now') - julianday(received_at) AS INTEGER) AS age_days
             FROM inventory_lots
             WHERE status='ACTIVE' AND qty_left>0
               AND julianday('now') - julianday(received_at) >= ?"""
    params = [int(days)]
    if owner:
        sql += " AND owner=?"; params.append(str(owner))
    sql += " ORDER BY received_at ASC"
    rows = conn.execute(sql, params).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def delete_lots(lot_ids: list) -> dict:
    """입고를 취소한다 — 잘못 넣은 재고를 되돌리는 유일한 경로.

    판매에 쓰인 lot은 지우지 않는다. inventory_moves가 그 lot을 가리키고 있어
    지우면 '누구 재고에서 나갔는지'를 잃고, 교차정산 웃돈의 근거도 사라진다.
    그런 lot은 건너뛰고 이유를 돌려준다 — 재고 관리에서 수량을 고치는 편이 맞다.

    반환: {'deleted': n, 'skipped': [{'id','reason'}...]}
    """
    ids = [int(i) for i in (lot_ids or [])]
    if not ids:
        return {'deleted': 0, 'skipped': []}
    conn = _conn()
    _ensure_tables(conn)
    out = {'deleted': 0, 'skipped': [], 'deleted_ids': []}
    try:
        for lid in ids:
            row = conn.execute(
                "SELECT qty_in, qty_left FROM inventory_lots WHERE id=?", (lid,)).fetchone()
            if row is None:
                out['skipped'].append({'id': lid, 'reason': '없는 lot'})
                continue
            used = conn.execute(
                "SELECT COUNT(*) FROM inventory_moves WHERE lot_id=?", (lid,)).fetchone()[0]
            if used:
                out['skipped'].append({'id': lid, 'reason': f'판매에 사용됨({used}건)'})
                continue
            if int(row['qty_left'] or 0) != int(row['qty_in'] or 0):
                out['skipped'].append({'id': lid, 'reason': '일부 차감됨'})
                continue
            conn.execute("DELETE FROM inventory_lots WHERE id=?", (lid,))
            out['deleted'] += 1
            out['deleted_ids'].append(lid)
        conn.commit()
    finally:
        conn.close()
    return out


def find_lots(date_from: str = '', date_to: str = '', owner: str = None,
              product_no: str = '') -> list:
    """입고 lot 전부 — 되돌리기 화면용. 출처(memo)를 그대로 실어 보낸다.

    find_receipt_lots는 영수증 정산으로 넣은 것(memo LIKE '영수증정산%')만 낸다.
    그래서 '재고 직접 입고'·대량구매 입고·고객 반품 재입고로 잘못 들어간 건은
    화면에 아예 안 보여 되돌릴 방법이 없었다. 잘못 넣는 경로는 여러 개인데
    되돌리는 경로만 하나였다.

    삭제 가능 여부는 여기서 판단하지 않는다 — delete_lots가 판매에 쓰인 lot을
    거른다(그 lot을 지우면 '누구 재고에서 나갔나'와 웃돈 근거를 잃는다).
    """
    conn = _conn()
    _ensure_tables(conn)
    sql = ("SELECT l.*, (SELECT COUNT(*) FROM inventory_moves m WHERE m.lot_id=l.id) used "
           "FROM inventory_lots l WHERE l.status='ACTIVE'")
    args = []
    if date_from:
        sql += " AND l.received_at >= ?"; args.append(str(date_from))
    if date_to:
        sql += " AND l.received_at <= ?"; args.append(str(date_to))
    if owner:
        sql += " AND l.owner = ?"; args.append(str(owner))
    if product_no:
        sql += " AND l.product_no = ?"; args.append(str(product_no))
    rows = conn.execute(sql + " ORDER BY l.received_at DESC, l.id DESC", args).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def find_receipt_lots(date_from: str = '', date_to: str = '', owner: str = None) -> list:
    """영수증 정산에서 입고한 lot 목록 — 되돌리기 화면용."""
    conn = _conn()
    _ensure_tables(conn)
    sql = ("SELECT l.*, (SELECT COUNT(*) FROM inventory_moves m WHERE m.lot_id=l.id) used "
           "FROM inventory_lots l WHERE l.memo LIKE '영수증정산%'")
    args = []
    if date_from:
        sql += " AND l.received_at >= ?"; args.append(str(date_from))
    if date_to:
        sql += " AND l.received_at <= ?"; args.append(str(date_to))
    if owner:
        sql += " AND l.owner = ?"; args.append(str(owner))
    rows = conn.execute(sql + " ORDER BY l.received_at DESC, l.id DESC", args).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def set_lot_status(lot_id: int, status: str) -> bool:
    conn = _conn()
    _ensure_tables(conn)
    conn.execute("UPDATE inventory_lots SET status=? WHERE id=?",
                 (str(status), int(lot_id)))
    conn.commit()
    conn.close()
    return True
