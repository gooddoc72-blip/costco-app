"""재고 자동정리 — 발송 건이 '재고에서 나갔나 / 사서 보냈나'를 정산 기록으로 판단해 장부를 맞춘다.

발송처리 순간에는 판매자 본인 재고가 있으면 무조건 뺀다(db_dispatch_log._consume_inventory).
그 순간에는 이 물건을 그날 새로 샀는지 알 수 없기 때문이다. 그래서 두 가지가 어긋났다.
  ① 그날 사서 보낸 주문인데 재고에서도 빠짐 → 재고가 실물보다 적게 남는다
     (상품별 발송조회의 '영수증으로 정산됐는데 재고에서도 빠짐' 경고)
  ② 입고를 늦게 등록해서 그 사이 발송이 재고에서 안 빠짐 → 재고가 실물보다 많이 남는다
     (재고 점검의 '늦게 등록한 입고')

판단 기준 (12/13 사용자 결정 — 영수증 정산 우선):
  · 정산에서 영수증·본인영수증·온라인몰로 붙은 주문 = 구입 후 발송
      → 발송 때 본인 재고에서 뺀 것을 **돌려놓는다** (restore)
  · 정산 기록이 없는 주문 = 재고 출고
      → 본인 재고가 발송일 전에 들어와 있었는데 안 빠졌으면 **뺀다** (consume)
  · 정산에서 재고 출고(stock_owner)로 붙은 주문은 settle_core.consume_stock_rows가 맡는다 — 건드리지 않는다
  · 수동(manual) 정산·타인 재고·이미 돈이 오간(SETTLED) 차감은 건드리지 않는다

자동으로 바로 반영하고 stock_reconcile_log에 한 줄씩 남긴다. 잘못된 건은 undo()로 되돌리고,
되돌린 주문은 다시 자동정리하지 않는다(사람이 내린 판단이 이긴다).

START 이전 기록은 건드리지 않는다 — 예전엔 어긋난 재고를 '수동 조정'으로 맞춘 경우가 많아
(10/27 점검: 차감 63건 중 22건) 소급하면 두 번 빠지거나 두 번 돌아온다.

부르는 곳: settle_core.finalize(정산 확정 직후, 그 사용자들) · db_inventory 입고 직후(그 보유자)
· 재고 점검 화면의 [지금 정리] 버튼.
"""
from datetime import date, datetime, timedelta

from db_core import get_user_db
from db_inventory import _conn as _inv_conn, _ensure_tables as _inv_ensure

#: 이 날짜(정산일·입고 등록일) 이후 기록만 자동정리한다
START = '2026-12-13'
#: 늦은 입고를 찾을 때 거슬러 보는 발송 기간
LOOKBACK_DAYS = 30
#: 발송이 만든 본인 재고 차감 — 정산이 '구입'이라 하면 돌려놓을 대상
DISPATCH_PLATFORMS = ('naver', 'coupang', 'upload', 'manual', 'reconcile')
#: 이 정산 출처면 그날 산 물건으로 보낸 것
BOUGHT_SOURCES = ('receipt', 'self', 'online')
CANCEL_STATUS = ('취소완료', 'CANCELED_BY_NOPAYMENT')

ACTION_LABEL = {'restore': '재고 복구(구입 후 발송)', 'consume': '재고 차감(재고 출고)'}


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _i(v):
    try:
        return int(float(v or 0))
    except (TypeError, ValueError):
        return 0


def _ensure(conn):
    _inv_ensure(conn)
    conn.execute("""CREATE TABLE IF NOT EXISTS stock_reconcile_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        created_at TEXT NOT NULL,
        username TEXT NOT NULL,          -- 판매자(발송한 사람)
        order_no TEXT NOT NULL,
        action TEXT NOT NULL,            -- restore | consume
        lot_id INTEGER NOT NULL,
        product_no TEXT DEFAULT '',
        product_name TEXT DEFAULT '',
        qty INTEGER NOT NULL DEFAULT 0,
        unit_cost INTEGER DEFAULT 0,
        platform TEXT DEFAULT '',        -- restore: 지운 차감의 원래 경로(되살릴 때 쓴다)
        dispatched_at TEXT DEFAULT '',
        reason TEXT DEFAULT '',
        undone_at TEXT DEFAULT '',
        undone_by TEXT DEFAULT ''
    )""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_srl_order ON stock_reconcile_log(order_no)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_srl_user ON stock_reconcile_log(username, created_at)")


def _pinned(conn):
    """사람이 되돌린 주문 — 다시 자동정리하지 않는다."""
    return {str(r[0]) for r in conn.execute(
        "SELECT DISTINCT order_no FROM stock_reconcile_log WHERE undone_at<>''")}


# ── ① 구입 후 발송인데 재고에서 빠진 것 → 돌려놓기 ──────────────────
def _restore_bought(conn, users=None, order_nos=None):
    """정산이 '샀다'고 한 주문의 본인 재고 발송 차감을 되돌린다. 반환: 로그 행 목록."""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='settle_item'").fetchone():
        return []
    sql = ("SELECT username, order_no, source, COALESCE(stock_owner,'') AS so, settle_date "
           "FROM settle_item WHERE order_no<>'' AND settle_date>=?")
    args = [START]
    if users:
        sql += " AND username IN (%s)" % ','.join('?' * len(users))
        args += list(users)
    if order_nos:
        sql += " AND order_no IN (%s)" % ','.join('?' * len(order_nos))
        args += list(order_nos)
    by_order = {}
    for r in conn.execute(sql, args):
        by_order.setdefault((str(r['username']), str(r['order_no'])), []).append(r)
    pinned = _pinned(conn)
    out = []
    for (u, ono), its in by_order.items():
        if ono in pinned:
            continue
        # 한 줄이라도 재고 출고·수동이면 섞인 주문 — 판단하지 않는다
        if any(str(i['so']) or str(i['source']) not in BOUGHT_SOURCES for i in its):
            continue
        moves = conn.execute(
            "SELECT m.*, l.status AS lot_status, l.product_name AS lot_name FROM inventory_moves m "
            "JOIN inventory_lots l ON l.id=m.lot_id "
            "WHERE m.order_no=? AND m.seller=? AND m.owner=m.seller AND COALESCE(m.is_cross,0)=0 "
            "AND COALESCE(m.settle_status,'')<>'SETTLED' AND m.platform IN (%s)"
            % ','.join('?' * len(DISPATCH_PLATFORMS)),
            [ono, u] + list(DISPATCH_PLATFORMS)).fetchall()
        for m in moves:
            if str(m['lot_status']) != 'ACTIVE':
                continue      # 반품·대여 등으로 닫힌 입고를 되살리지 않는다
            q = _i(m['qty'])
            conn.execute("UPDATE inventory_lots SET qty_left=qty_left+? WHERE id=?", (q, int(m['lot_id'])))
            conn.execute("DELETE FROM inventory_moves WHERE id=?", (int(m['id']),))
            src = '/'.join(sorted({str(i['source']) for i in its}))
            row = (_now(), u, ono, 'restore', int(m['lot_id']), str(m['product_no'] or ''),
                   str(m['lot_name'] or ''), q, _i(m['unit_cost']), str(m['platform'] or ''),
                   str(m['dispatched_at'] or ''),
                   f"정산 {str(its[0]['settle_date'])[:10]}에 {src}로 구입 확인 — 발송 때 뺀 재고 복구")
            conn.execute("""INSERT INTO stock_reconcile_log (created_at, username, order_no, action,
                lot_id, product_no, product_name, qty, unit_cost, platform, dispatched_at, reason)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""", row)
            out.append(row)
    return out


# ── ② 재고 출고인데 안 빠진 것(늦은 입고) → 빼기 ────────────────────
def _consume_unsettled(conn, owners):
    """START 이후 등록한 입고의 보유자마다, 입고일 뒤 발송인데 차감도 정산도 없는 주문을 뺀다."""
    out = []
    if not owners:
        return out
    pinned = _pinned(conn)
    try:
        import db_online_purchase as _op
        online = _op.keys_all() or set()
    except Exception:
        online = set()
    d_from = (date.today() - timedelta(days=LOOKBACK_DAYS)).isoformat()
    has_settle = bool(conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='settle_item'").fetchone())
    for owner in owners:
        lots = [dict(l) for l in conn.execute(
            "SELECT * FROM inventory_lots WHERE owner=? AND status='ACTIVE' AND qty_left>0 "
            "AND product_no<>'' AND created_at>=? AND memo NOT LIKE ? "
            "ORDER BY received_at ASC, id ASC", (owner, START, '빌려 출고 때 등록%'))]
        if not lots:
            continue
        pnos = {str(l['product_no']) for l in lots}
        try:
            uc = get_user_db(owner)
        except Exception:
            continue
        try:
            disp = [dict(r) for r in uc.execute(
                "SELECT order_no, dispatched_at, product_name, created_at FROM dispatch_log "
                "WHERE dispatched_at>=? ORDER BY dispatched_at, id", (max(d_from, START),))]
            if not disp:
                continue
            from db_dispatch_log import _resolve_order_items, _pack_factor
            items = _resolve_order_items(uc, [d['order_no'] for d in disp], username=owner) or {}
            for d in disp:
                ono = str(d['order_no'] or '').strip()
                it = items.get(ono) or {}
                pno = str(it.get('costco_no') or '').strip()
                if not ono or pno not in pnos or ono in pinned or (owner, ono) in online:
                    continue
                if conn.execute("SELECT 1 FROM inventory_moves WHERE order_no=? LIMIT 1", (ono,)).fetchone():
                    continue      # 이미 어느 재고에서든 빠졌다
                if has_settle and conn.execute(
                        "SELECT 1 FROM settle_item WHERE username=? AND order_no=? LIMIT 1",
                        (owner, ono)).fetchone():
                    continue      # 정산이 판단했다 — 구입이면 ①, 재고 출고면 정산이 뺀다
                st = uc.execute("SELECT status FROM order_history WHERE order_no=? LIMIT 1", (ono,)).fetchone()
                if st and str(st[0] or '') in CANCEL_STATUS:
                    continue
                dday = str(d['dispatched_at'] or '')[:10]
                need = max(1, _i(it.get('qty')) or 1) * _pack_factor(
                    uc, pno, it.get('product_name') or d.get('product_name') or '')
                # 발송 전에 들어와 있던 입고만 — 같은 날 입고는 발송보다 먼저 등록됐을 때만
                for l in lots:
                    if need <= 0:
                        break
                    if str(l['product_no']) != pno or _i(l['qty_left']) <= 0:
                        continue
                    rday = str(l['received_at'] or '')[:10]
                    if not (rday < dday or (rday == dday and str(l['created_at']) <= str(d['created_at'] or ''))):
                        continue
                    take = min(need, _i(l['qty_left']))
                    cur = conn.execute("""INSERT OR IGNORE INTO inventory_moves
                        (lot_id, product_no, owner, seller, qty, unit_cost, is_cross, surcharge,
                         order_no, dispatched_at, platform, settle_status, created_at)
                        VALUES (?,?,?,?,?,?,0,0,?,?,'reconcile','NA',?)""",
                        (int(l['id']), pno, owner, owner, take, _i(l['unit_cost']), ono,
                         str(d['dispatched_at'] or ''), _now()))
                    if not cur.rowcount:
                        continue
                    conn.execute("UPDATE inventory_lots SET qty_left=qty_left-? WHERE id=?", (take, int(l['id'])))
                    l['qty_left'] = _i(l['qty_left']) - take
                    need -= take
                    row = (_now(), owner, ono, 'consume', int(l['id']), pno, str(l['product_name'] or ''),
                           take, _i(l['unit_cost']), 'reconcile', str(d['dispatched_at'] or ''),
                           f"{dday} 발송 · 정산 기록 없음 → 재고 출고로 판단 "
                           f"(입고 {rday}, 등록 {str(l['created_at'])[:10]})")
                    conn.execute("""INSERT INTO stock_reconcile_log (created_at, username, order_no, action,
                        lot_id, product_no, product_name, qty, unit_cost, platform, dispatched_at, reason)
                        VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""", row)
                    out.append(row)
        except Exception:
            continue
        finally:
            uc.close()
    return out


def run(users=None, order_nos=None, owners=None):
    """자동정리 한 번. users/order_nos: ① 범위(정산 확정분), owners: ② 범위(입고한 보유자).
    아무것도 안 주면 전체. 실패해도 예외를 밖으로 내지 않는다 — 정산·입고를 막으면 안 된다.
    반환: {'restored': n, 'consumed': n, 'rows': [...]}"""
    res = {'restored': 0, 'consumed': 0, 'rows': []}
    conn = _inv_conn()
    try:
        _ensure(conn)
        conn.commit()
        everything = users is None and order_nos is None and owners is None
        a = _restore_bought(conn, users=users, order_nos=order_nos) \
            if (everything or users or order_nos) else []
        if everything:
            owners = [str(r[0]) for r in conn.execute(
                "SELECT DISTINCT owner FROM inventory_lots WHERE created_at>=? AND status='ACTIVE'", (START,))]
        elif users and owners is None:
            owners = list(users)
        b = _consume_unsettled(conn, list(owners or []))
        conn.commit()
        res.update(restored=len(a), consumed=len(b), rows=a + b)
    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        res['error'] = str(e)
    finally:
        conn.close()
    return res


def restored_orders(order_nos):
    """자동정리로 재고를 돌려놓은(되돌리지 않은) 주문번호 집합."""
    onos = [str(o) for o in (order_nos or []) if str(o or '').strip()]
    out = set()
    if not onos:
        return out
    conn = _inv_conn()
    try:
        _ensure(conn)
        for i in range(0, len(onos), 900):
            part = onos[i:i + 900]
            out |= {str(r[0]) for r in conn.execute(
                "SELECT order_no FROM stock_reconcile_log WHERE action='restore' AND undone_at='' "
                "AND order_no IN (%s)" % ','.join('?' * len(part)), part)}
    finally:
        conn.close()
    return out


def history(username='', days=60, limit=500):
    """자동정리 내역 — 최근 것부터. username을 주면 그 판매자 것만."""
    conn = _inv_conn()
    try:
        _ensure(conn)
        d = (date.today() - timedelta(days=days)).isoformat()
        sql = "SELECT * FROM stock_reconcile_log WHERE created_at>=?"
        args = [d]
        if username:
            sql += " AND username=?"
            args.append(username)
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(int(limit))
        return [dict(r) for r in conn.execute(sql, args)]
    finally:
        conn.close()


def by_orders(username, order_nos):
    """{주문번호: {'stock': 본인재고 차감 개수, 'cross': 타인재고 개수, 'restored': 복구 개수}} — 발송 목록 표시용."""
    onos = [str(o) for o in (order_nos or []) if str(o or '').strip()]
    out = {}
    if not onos:
        return out
    conn = _inv_conn()
    try:
        _ensure(conn)
        for i in range(0, len(onos), 900):
            part = onos[i:i + 900]
            ph = ','.join('?' * len(part))
            for m in conn.execute(f"SELECT order_no, owner, qty FROM inventory_moves "
                                  f"WHERE seller=? AND order_no IN ({ph})", [username] + part):
                d = out.setdefault(str(m['order_no']), {'stock': 0, 'cross': 0, 'restored': 0})
                d['stock' if str(m['owner']) == username else 'cross'] += _i(m['qty'])
            for r in conn.execute(f"SELECT order_no, qty FROM stock_reconcile_log WHERE username=? "
                                  f"AND action='restore' AND undone_at='' AND order_no IN ({ph})",
                                  [username] + part):
                d = out.setdefault(str(r['order_no']), {'stock': 0, 'cross': 0, 'restored': 0})
                d['restored'] += _i(r['qty'])
    finally:
        conn.close()
    return out


def undo(log_id, by=''):
    """자동정리 한 줄 되돌리기. 되돌린 주문은 다시 자동정리하지 않는다. 반환: (ok, 메시지)"""
    conn = _inv_conn()
    try:
        _ensure(conn)
        r = conn.execute("SELECT * FROM stock_reconcile_log WHERE id=?", (int(log_id),)).fetchone()
        if not r:
            return False, '없는 기록입니다.'
        if str(r['undone_at'] or ''):
            return False, '이미 되돌린 기록입니다.'
        q, lot = _i(r['qty']), int(r['lot_id'])
        if r['action'] == 'restore':
            # 복구했던 재고를 다시 뺀다 — 그 사이 다른 판매로 써 버렸으면 못 뺀다
            left = conn.execute("SELECT qty_left FROM inventory_lots WHERE id=?", (lot,)).fetchone()
            if not left or _i(left[0]) < q:
                return False, '복구된 재고를 그 사이 이미 썼습니다. 수동 조정으로 맞춰 주세요.'
            conn.execute("""INSERT OR IGNORE INTO inventory_moves
                (lot_id, product_no, owner, seller, qty, unit_cost, is_cross, surcharge,
                 order_no, dispatched_at, platform, settle_status, created_at)
                VALUES (?,?,?,?,?,?,0,0,?,?,?,'NA',?)""",
                (lot, r['product_no'], r['username'], r['username'], q, _i(r['unit_cost']),
                 r['order_no'], r['dispatched_at'], r['platform'] or 'naver', _now()))
            conn.execute("UPDATE inventory_lots SET qty_left=qty_left-? WHERE id=?", (q, lot))
        else:
            cur = conn.execute("DELETE FROM inventory_moves WHERE order_no=? AND lot_id=? AND platform='reconcile'",
                               (r['order_no'], lot))
            if cur.rowcount:
                conn.execute("UPDATE inventory_lots SET qty_left=qty_left+? WHERE id=?", (q, lot))
        conn.execute("UPDATE stock_reconcile_log SET undone_at=?, undone_by=? WHERE id=?",
                     (_now(), str(by or ''), int(log_id)))
        conn.commit()
        return True, '되돌렸습니다. 이 주문은 이제 자동정리하지 않습니다.'
    finally:
        conn.close()
