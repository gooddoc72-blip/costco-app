"""일괄발송 성공 이력 — 정산 매칭의 기준 데이터.

송장번호 등록 → 네이버/쿠팡 일괄발송처리 API 호출 후 성공한 주문 리스트를 저장.
다음날 정산매칭에서 이 데이터의 expected_settlement 합계와 daily 정산 합계를 비교.

재고 차감도 여기에 걸려 있다 — 발송 = 실제 판매 확정 시점.
"""
from run_memo import memo as _run_memo   # 화면 한 번 그리는 동안만 같은 조회 재사용
from datetime import datetime, timedelta

from db_core import get_user_db


def _pack_factor(conn, product_no: str, product_name: str) -> int:
    """1주문이 소비하는 개수. services.resolve_pack_factor와 동일 해석.

    상품명의 "x N개"는 상품마다 뜻이 달라(내용물 설명 vs 진짜 묶음) 상품명만으로는
    판정할 수 없다 → products.pack_multiplier 지정값을 우선한다.
    """
    from services import resolve_pack_factor
    prod = None
    try:
        r = conn.execute(
            "SELECT COALESCE(pack_multiplier,0) AS pack_multiplier FROM products "
            "WHERE product_no=? ORDER BY updated_at DESC LIMIT 1",
            (str(product_no or ''),)).fetchone()
        if r:
            prod = {'pack_multiplier': int(r['pack_multiplier'] or 0)}
    except Exception:
        prod = None
    return resolve_pack_factor(prod, product_name)


def _daily_costco_map(conn, order_nos: list) -> dict:
    """order_no → 코스트코 상품번호. daily_orders가 수집 시점에 확정해 둔 값이다."""
    out = {}
    if not order_nos:
        return out
    try:
        _cols = {r[1] for r in conn.execute("PRAGMA table_info(daily_orders)")}
    except Exception:
        return out
    if 'costco_no' not in _cols or 'order_no' not in _cols:
        return out       # 옛 DB — 컬럼이 없으면 조용히 넘어간다
    CHUNK = 900
    for i in range(0, len(order_nos), CHUNK):
        chunk = order_nos[i:i + CHUNK]
        ph = ",".join("?" * len(chunk))
        try:
            for r in conn.execute(
                    f"""SELECT order_no, MAX(COALESCE(costco_no,'')) AS cno
                        FROM daily_orders WHERE order_no IN ({ph}) GROUP BY order_no""",
                    chunk):
                _c = str(r['cno'] or '').strip()
                if _c:
                    out[str(r['order_no'])] = _c
        except Exception:
            continue
    return out


def _resolve_order_items(conn, order_nos: list, username: str = '') -> dict:
    """order_no → {costco_no, naver_no, qty, product_name}.

    dispatch_log에는 상품번호도 수량도 없다(product_name 자유 텍스트뿐).
    order_history를 JOIN해야 상품을 특정할 수 있다.

    ⚠️ order_history.product_no는 **네이버 상품번호**다. 재고 원장
    (inventory_lots.product_no)은 **코스트코 상품번호**를 쓴다. 전에는 이 둘을
    그대로 맞춰 보느라 발송해도 재고가 거의 차감되지 않았다 — 번호 체계가 달라
    사실상 항상 빗나갔다. 코스트코번호를 세 단계로 찾는다:
      ① daily_orders.costco_no (수집 시점에 확정해 둔 값)
      ② resolve_costco_no(네이버번호 → 공유 매핑 → 제품DB)
      ③ 그래도 없으면 빈 값 — 차감하지 않는다(틀린 상품을 빼는 것보다 낫다)
    """
    out = {}
    order_nos = [str(o).strip() for o in (order_nos or []) if str(o).strip()]
    if not order_nos:
        return out
    CHUNK = 900   # SQLite 변수 한도 회피
    for i in range(0, len(order_nos), CHUNK):
        chunk = order_nos[i:i + CHUNK]
        ph = ",".join("?" * len(chunk))
        try:
            rows = conn.execute(
                f"""SELECT order_no, COALESCE(product_no,'') AS product_no,
                           COALESCE(qty,1) AS qty, COALESCE(product_name,'') AS product_name
                    FROM order_history WHERE order_no IN ({ph})""", chunk).fetchall()
        except Exception:
            return out   # order_history 미존재 — 재고 차감 생략
        for r in rows:
            _d = dict(r)
            _d['naver_no'] = str(_d.pop('product_no', '') or '')
            _d['costco_no'] = ''
            out[str(r['order_no'])] = _d

    for _o, _c in _daily_costco_map(conn, list(out)).items():
        if _o in out:
            out[_o]['costco_no'] = _c
    # 사람이 제품DB에서 고친 번호가 주문 행 도장(수집 때 굳은 값)보다 앞선다
    if username:
        try:
            from db_products import user_product_costco_no
            for _o, _v in out.items():
                _own = user_product_costco_no(username, _v.get('naver_no'))
                if _own:
                    _v['costco_no'] = _own
        except Exception:
            pass

    _todo = [o for o, v in out.items() if not v['costco_no']]
    if _todo and username:
        try:
            from db_products import resolve_costco_no, get_all_products, get_shared_products
            _up, _sp = get_all_products(username), get_shared_products()
        except Exception:
            return out
        for _o in _todo:
            try:
                out[_o]['costco_no'] = str(resolve_costco_no(
                    username, naver_no=out[_o]['naver_no'],
                    product_name=out[_o].get('product_name') or '',
                    _user_prods=_up, _shared_prods=_sp) or '')
            except Exception:
                continue
    return out


def _consume_inventory(conn, username: str, orders: list, dispatched_at: str,
                       platform: str) -> dict:
    """발송된 주문만큼 재고를 차감. 재고 관리 대상이 아니면 조용히 넘어간다.

    차감 수량 = 주문수량 × sell_factor (소분 단위).
    재고 실패가 발송 기록을 막으면 안 되므로 전체를 예외로 감싼다.
    """
    res = {'consumed': 0, 'shortage': 0, 'cross': 0}
    try:
        from db_inventory import consume_for_sale
    except Exception:
        return res

    order_nos = [str(o.get('order_no') or o.get('상품주문번호') or '').strip()
                 for o in orders]
    items = _resolve_order_items(conn, order_nos, username=username)
    if not items:
        return res
    # 재고 자동정리가 '구입 후 발송'으로 판단해 돌려놓은 주문 — 발송 기록을 다시 올려도
    #   또 빼지 않는다(stock_reconcile)
    try:
        import stock_reconcile as _src
        _restored = _src.restored_orders(order_nos)
    except Exception:
        _restored = set()

    for o in orders:
        ono = str(o.get('order_no') or o.get('상품주문번호') or '').strip()
        if not ono or ono in _restored:
            continue
        it = items.get(ono)
        if not it:
            continue
        pno = str(it.get('costco_no') or '').strip()
        if not pno:
            continue   # 코스트코 번호를 못 찾은 주문 — 틀린 상품을 빼느니 넘어간다
        try:
            qty = max(1, int(it.get('qty') or 1))
        except (TypeError, ValueError):
            qty = 1
        units = qty * _pack_factor(conn, pno,
                                   it.get('product_name') or o.get('product_name') or '')
        try:
            r = consume_for_sale(username, pno, units, ono,
                                 dispatched_at=dispatched_at, platform=platform)
            res['consumed'] += int(r.get('consumed') or 0)
            res['shortage'] += int(r.get('shortage') or 0)
            res['cross'] += sum(1 for m in (r.get('moves') or []) if m.get('is_cross'))
        except Exception:
            continue
    return res


def _ensure_table(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS dispatch_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        order_no TEXT NOT NULL,
        dispatched_at TEXT NOT NULL,
        recipient TEXT DEFAULT '',
        product_name TEXT DEFAULT '',
        expected_settlement INTEGER DEFAULT 0,
        tracking_no TEXT DEFAULT '',
        courier TEXT DEFAULT '',
        platform TEXT DEFAULT 'naver',
        created_at TEXT NOT NULL,
        UNIQUE(order_no, dispatched_at)
    )""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_dispatch_date ON dispatch_log(dispatched_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_dispatch_platform ON dispatch_log(platform)")
    # 고객 결제 배송비 — 정산 매칭 시 배송비 수수료 분석에 사용
    try:
        conn.execute("ALTER TABLE dispatch_log ADD COLUMN customer_shipping_fee INTEGER DEFAULT 0")
    except Exception:
        pass


#: 이 시각 이전에 처리하면 '전날 발송'으로 본다.
#   발송 작업은 밤에 몰린다(실측 배치: 19:27 / 21:33 / 22:04 / 23:11 / 00:20).
#   자정을 넘겨 버튼을 누르면 다음 날로 기록돼 그날 택배비가 통째로 빠지고
#   다음 날이 부풀었다 — 9/11 발송 8건이 9/12 00:20에 처리돼 9/12로 갔다.
DISPATCH_CUTOFF_HOUR = 4


def business_dispatch_date(now=None, cutoff_hour: int = None) -> str:
    """발송일로 쓸 날짜 — 새벽에 처리하면 전날로 본다.

    택배는 이미 전날 집화됐거나 그날 아침에 나간다. 조작 시각이 자정을 몇 분
    넘겼다는 이유로 날짜가 바뀌면 택배비 청구가 하루씩 어긋난다.
    """
    _n = now or datetime.now()
    _cut = DISPATCH_CUTOFF_HOUR if cutoff_hour is None else int(cutoff_hour)
    if _n.hour < _cut:
        _n = _n - timedelta(days=1)
    return _n.strftime("%Y-%m-%d")


def log_dispatch_success(username: str, orders: list, dispatched_at: str,
                         platform: str = 'naver') -> int:
    """일괄발송 성공한 주문들을 dispatch_log에 저장 (idempotent: UNIQUE on order_no+date).

    orders: [{'order_no'|'상품주문번호', 'recipient'|'수취인명',
              'product_name'|'상품명', 'expected_settlement'|'정산예정금액',
              'tracking_no', 'courier'}, ...]

    재고 차감도 함께 수행한다 (order_no 기준 멱등 — 재실행해도 중복 차감 없음).
    """
    if not orders:
        return 0
    conn = get_user_db(username)
    _ensure_table(conn)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    saved = 0
    for o in orders:
        order_no = str(o.get('order_no') or o.get('상품주문번호') or '').strip()
        if not order_no:
            continue
        conn.execute("""INSERT OR REPLACE INTO dispatch_log
            (order_no, dispatched_at, recipient, product_name,
             expected_settlement, tracking_no, courier, platform,
             customer_shipping_fee, created_at)
            VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (order_no, dispatched_at,
             str(o.get('recipient') or o.get('수취인명') or ''),
             str(o.get('product_name') or o.get('상품명') or ''),
             int(o.get('expected_settlement') or o.get('정산예정금액') or 0),
             str(o.get('tracking_no') or o.get('송장번호') or ''),
             str(o.get('courier') or o.get('택배사') or ''),
             platform,
             int(o.get('customer_shipping_fee') or o.get('배송비 합계') or 0),
             now))
        saved += 1
    conn.commit()
    # 재고 차감 — 발송 확정 = 판매 확정. 실패해도 발송 기록은 유지한다.
    try:
        _consume_inventory(conn, username, orders, dispatched_at, platform)
    except Exception:
        pass
    conn.close()
    from run_memo import clear as _rm_clear
    _rm_clear()
    # 수익계산 = 송장 등록으로 발송처리된 건 — 발송이 기록되는 순간 그날 수익도 저장한다.
    #   전에는 '주문 자동 수집' 작업이 도는 사용자만 최근 3일분을 저장해, 그 작업이 없는 사용자는
    #   발송해도 수익이 안 남았다(10/26: tblue 발송 407건 수익 없음). 실패해도 발송 기록은 그대로다.
    if saved:
        try:
            from pages_lib.profit_calc.dispatch_profit import save_dispatch_profit
            save_dispatch_profit(username, str(dispatched_at)[:10])
        except Exception:
            pass
    return saved


def get_dispatch_log_by_date(username: str, date: str, platform: str = None) -> list:
    """특정 날짜의 일괄발송 성공 이력 조회. platform 지정 시 필터."""
    conn = get_user_db(username)
    _ensure_table(conn)
    if platform:
        rows = conn.execute(
            "SELECT * FROM dispatch_log WHERE dispatched_at=? AND platform=? ORDER BY id",
            (date, platform)
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM dispatch_log WHERE dispatched_at=? ORDER BY id",
            (date,)
        ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_dispatch_by_order_nos(username: str, order_nos: list,
                              platform: str = None) -> dict:
    """상품주문번호 리스트로 dispatch_log 역조회 (날짜 무관).

    정산일 기준 역추적 매칭용 — 정산건의 상품주문번호로 원래 발송건을 찾는다.
    Returns: {order_no: dispatch_row_dict}. 같은 order_no 중복 시 최신 발송 1건.
    """
    order_nos = [str(o).strip() for o in (order_nos or []) if str(o).strip()]
    if not order_nos:
        return {}
    conn = get_user_db(username)
    _ensure_table(conn)
    out = {}
    CHUNK = 900  # SQLite 변수 한도 회피
    for i in range(0, len(order_nos), CHUNK):
        chunk = order_nos[i:i + CHUNK]
        ph = ",".join("?" * len(chunk))
        sql = (f"SELECT * FROM dispatch_log WHERE order_no IN ({ph})"
               + (" AND platform=?" if platform else "")
               + " ORDER BY dispatched_at")  # 오래된 것부터 → 최신이 덮어씀
        params = chunk + ([platform] if platform else [])
        for r in conn.execute(sql, params).fetchall():
            out[str(r['order_no'])] = dict(r)
    conn.close()
    return out


def get_dispatch_by_order_id(username: str, order_ids: list,
                             platform: str = 'coupang') -> dict:
    """쿠팡 orderId 리스트로 dispatch_log 역조회.
    쿠팡 발송 order_no는 '{orderId}-{orderItemId}' 형식 → orderId로 매칭.
    Returns: {order_id: dispatch_row}."""
    order_ids = [str(o).strip() for o in (order_ids or []) if str(o).strip()]
    if not order_ids:
        return {}
    conn = get_user_db(username)
    _ensure_table(conn)
    out = {}
    for oid in order_ids:
        r = conn.execute(
            "SELECT * FROM dispatch_log WHERE platform=? AND (order_no=? OR order_no LIKE ?) "
            "ORDER BY dispatched_at LIMIT 1",
            (platform, oid, oid + '-%')
        ).fetchone()
        if r:
            out[oid] = dict(r)
    conn.close()
    return out


@_run_memo
def get_dispatched_orders_with_details(username: str, dispatched_at: str,
                                       platform: str = None) -> list:
    """일괄발송 성공건 + order_history 상세 정보 JOIN 조회.

    수익계산 페이지의 새 데이터 소스 (daily_orders 대체).
    "이 날짜에 발송된 주문" = "이 날짜의 수익계산 대상" 으로 일치 보장.

    Returns: dict 리스트. 키:
        order_no, dispatched_at, platform, tracking_no, courier,
        recipient, product_name, option_info, product_no(네이버), costco_no, qty,
        order_amount, shipping_fee, settlement, cost_price, profit
    """
    conn = get_user_db(username)
    _ensure_table(conn)
    # daily_orders.costco_no는 나중에 붙인 컬럼이라 없는 DB가 있다. 없는 채로
    # JOIN하면 쿼리가 통째로 실패해 except가 bare dispatch_log로 떨어지고,
    # qty·settlement·cost_price가 전부 사라져 수익계산·택배비까지 어긋난다.
    # 코스트코번호 하나 때문에 나머지를 잃을 수는 없다 — 있을 때만 조인한다.
    try:
        _dcols = {r[1] for r in conn.execute("PRAGMA table_info(daily_orders)")}
        _has_cno = ('costco_no' in _dcols and 'order_no' in _dcols)
    except Exception:
        _has_cno = False
    # order_history 테이블이 존재해야 JOIN 가능 (db_products.init_user_db 에서 생성)
    base_sql = """
        SELECT
            dl.order_no                                            AS order_no,
            dl.dispatched_at                                       AS dispatched_at,
            dl.platform                                            AS platform,
            dl.tracking_no                                         AS tracking_no,
            dl.courier                                             AS courier,
            COALESCE(oh.recipient,    dl.recipient)                AS recipient,
            COALESCE(oh.product_name, dl.product_name)             AS product_name,
            COALESCE(oh.option_info, '')                            AS option_info,
            COALESCE(oh.product_no, '')                             AS product_no,
            %(cno_sel)s                                             AS costco_no,
            COALESCE(oh.qty, 1)                                     AS qty,
            COALESCE(oh.order_amount, 0)                            AS order_amount,
            COALESCE(oh.shipping_fee, dl.customer_shipping_fee, 0)  AS shipping_fee,
            COALESCE(oh.settlement,   dl.expected_settlement, 0)    AS settlement,
            COALESCE(oh.cost_price, 0)                              AS cost_price,
            COALESCE(oh.profit, 0)                                  AS profit
        FROM dispatch_log dl
        LEFT JOIN order_history oh ON dl.order_no = oh.order_no
        -- 코스트코번호는 order_history에 없다(거긴 네이버번호). 재고·영수증 매칭이
        -- 쓰는 번호이므로 daily_orders에서 끌어온다(컬럼이 있을 때만).%(cno_join)s
        WHERE dl.dispatched_at = ?
    """ % {
        'cno_sel': ("COALESCE(dord.costco_no, '')" if _has_cno else "''"),
        'cno_join': ("""
        LEFT JOIN (SELECT order_no, MAX(COALESCE(costco_no,'')) AS costco_no
                   FROM daily_orders WHERE COALESCE(order_no,'')<>''
                   GROUP BY order_no) dord ON dl.order_no = dord.order_no"""
                     if _has_cno else ""),
    }
    params = [dispatched_at]
    if platform:
        base_sql += " AND dl.platform = ?"
        params.append(platform)
    base_sql += " ORDER BY COALESCE(oh.product_name, dl.product_name), dl.id"

    try:
        rows = conn.execute(base_sql, params).fetchall()
    except Exception:
        # order_history 테이블 미존재 등 예외 — dispatch_log만 반환
        rows = conn.execute(
            "SELECT * FROM dispatch_log WHERE dispatched_at=? ORDER BY id",
            (dispatched_at,)
        ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def search_dispatched(username: str, tokens: list, date_from: str, date_to: str,
                      limit: int = 500, recipient: str = '') -> list:
    """기간 안 발송 기록 중 상품명·옵션·상품번호·주문번호에 단어가 **모두** 들어간 건.

    '이 상품 누가 보냈나'를 사용자마다 날짜를 하나씩 열지 않고 찾으려고 만든 조회
    (포장 관리 › 🔎 상품으로 발송한 사용자 찾기). 읽기만 한다.
    """
    conn = get_user_db(username)
    try:
        _ensure_table(conn)
        try:
            conn.execute("SELECT product_name, option_info, product_no, qty, recipient "
                         "FROM order_history LIMIT 1")
            # 코스트코번호는 daily_orders에만 있다(없는 DB도 있어 있을 때만 조인)
            _cols = {r[1] for r in conn.execute("PRAGMA table_info(daily_orders)")}
            _cno = 'costco_no' in _cols and 'order_no' in _cols
            _csel = "COALESCE(dord.costco_no, '')" if _cno else "''"
            _cjoin = (" LEFT JOIN (SELECT order_no, MAX(COALESCE(costco_no,'')) AS costco_no "
                      "FROM daily_orders WHERE COALESCE(order_no,'')<>'' GROUP BY order_no) dord "
                      "ON dl.order_no = dord.order_no" if _cno else "")
            _rcv = "COALESCE(oh.recipient, dl.recipient, '')"
            _hay = ("(COALESCE(oh.product_name, dl.product_name, '') || ' ' || "
                    "COALESCE(oh.option_info, '') || ' ' || COALESCE(oh.product_no, '') || ' ' || "
                    + _csel + " || ' ' || dl.order_no)")
            sql = """SELECT dl.dispatched_at, dl.order_no, dl.tracking_no, dl.courier,
                        COALESCE(oh.recipient, dl.recipient) AS recipient,
                        COALESCE(oh.product_name, dl.product_name) AS product_name,
                        COALESCE(oh.option_info, '') AS option_info,
                        COALESCE(oh.qty, 1) AS qty, """ + _csel + """ AS costco_no
                      FROM dispatch_log dl
                      LEFT JOIN order_history oh ON dl.order_no = oh.order_no""" + _cjoin + """
                      WHERE dl.dispatched_at BETWEEN ? AND ?"""
        except Exception:
            _rcv = "COALESCE(dl.recipient, '')"
            _hay = "(COALESCE(dl.product_name, '') || ' ' || dl.order_no)"
            sql = """SELECT dl.dispatched_at, dl.order_no, dl.tracking_no, dl.courier,
                        dl.recipient, dl.product_name, '' AS option_info, 1 AS qty, '' AS costco_no
                      FROM dispatch_log dl WHERE dl.dispatched_at BETWEEN ? AND ?"""
        params = [date_from, date_to]
        for t in tokens:
            sql += " AND LOWER(" + _hay + ") LIKE ? ESCAPE '!'"
            _t = str(t).lower().replace('!', '!!').replace('%', '!%').replace('_', '!_')
            params.append('%' + _t + '%')
        # 받는 분 이름 — 공백을 빼고 부분일치(‘김 미진’·‘김미진’ 둘 다)
        _rn = ''.join(str(recipient or '').split()).lower()
        if _rn:
            sql += " AND LOWER(REPLACE(" + _rcv + ", ' ', '')) LIKE ? ESCAPE '!'"
            params.append('%' + _rn.replace('!', '!!').replace('%', '!%').replace('_', '!_') + '%')
        sql += " ORDER BY dl.dispatched_at DESC, dl.id DESC LIMIT ?"
        params.append(int(limit))
        return [dict(r) for r in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()


def get_online_orders_with_details(username: str, settle_date: str, exclude=()) -> list:
    """코스트코 온라인몰 직배송 주문 — 그날(정산일) 표시된 것, get_dispatched_orders_with_details와 같은 키.

    코스트코가 고객에게 직접 보내 우리 송장 등록(발송 기록)이 없어도 실제로 판 주문이다.
    수익계산 대상 = 송장 등록으로 발송처리된 건 + 이 온라인몰 직배송 건 (10/26 확정).
    exclude: 이미 발송 기록으로 잡힌 주문번호 — 한 주문을 두 번 세지 않는다.
    """
    try:
        import db_online_purchase as _op
        ops = [o for o in (_op.get_by_date(str(settle_date), username) or [])
               if str(o.get('order_no') or '') not in set(exclude)]
    except Exception:
        return []
    if not ops:
        return []
    conn = get_user_db(username)
    try:
        oh = {}
        _nos = [str(o['order_no']) for o in ops]
        for r in conn.execute(
                "SELECT order_no, recipient, product_name, option_info, product_no, qty, order_amount, "
                "shipping_fee, settlement, cost_price, profit FROM order_history WHERE order_no IN (%s)"
                % ",".join("?" * len(_nos)), _nos):
            oh[str(r['order_no'])] = dict(r)
    except Exception:
        oh = {}
    finally:
        conn.close()
    out = []
    for o in ops:
        h = oh.get(str(o['order_no'])) or {}
        out.append({
            'order_no': str(o['order_no']), 'dispatched_at': str(settle_date), 'platform': 'online',
            'tracking_no': '', 'courier': '코스트코 온라인몰',
            'recipient': h.get('recipient') or o.get('recipient') or '',
            'product_name': h.get('product_name') or o.get('product_name') or '',
            'option_info': h.get('option_info') or '', 'product_no': h.get('product_no') or '',
            'costco_no': str(o.get('costco_no') or ''), 'qty': int(h.get('qty') or o.get('qty') or 1),
            'order_amount': int(h.get('order_amount') or 0), 'shipping_fee': int(h.get('shipping_fee') or 0),
            'settlement': int(h.get('settlement') or 0),
            # 구입가 = 온라인몰 결제가(정산이 order_history에 반영했으면 그 값)
            'cost_price': int(h.get('cost_price') or o.get('amount') or 0),
            'profit': int(h.get('profit') or 0),
        })
    return out


def get_dispatch_counts(username: str, date_from: str, date_to: str) -> dict:
    """기간 내 일별 발송건수 — {dispatched_at: count}. (달력 표시용)"""
    conn = get_user_db(username)
    _ensure_table(conn)
    rows = conn.execute(
        "SELECT dispatched_at, COUNT(*) c FROM dispatch_log "
        "WHERE dispatched_at BETWEEN ? AND ? GROUP BY dispatched_at",
        (date_from, date_to)
    ).fetchall()
    conn.close()
    return {r['dispatched_at']: int(r['c']) for r in rows}


def move_dispatch_date(username: str, order_nos: list, to_date: str,
                       from_date: str = '') -> dict:
    """발송 기록의 **날짜만** 옮긴다 — 잘못된 날로 들어간 건을 바로잡는 유일한 경로.

    앱은 일괄발송 버튼을 누른 시각을 발송일로 쓴다. 04시 컷오프(2026-09-13 도입)
    이전에는 자정을 넘겨 처리하면 그대로 다음 날로 들어갔다(9/11 발송이 9/12로).
    택배사 파일을 다시 올려 고치는 길이 있지만, 파일이 없거나 주문번호·송장번호가
    한 글자라도 다르면 조용히 0건으로 끝난다. 그때 쓸 손잡이가 필요하다.

    **새로 만들지 않고 옮긴다.** 새로 만들면 같은 택배가 두 날에 잡혀 택배비가
    두 번 청구된다(UNIQUE는 order_no+날짜라 날짜가 다르면 새 행이 된다).

    재고는 건드리지 않는다 — 발송 시점에 이미 차감됐고, 날짜를 옮긴다고 물건이
    다시 나가거나 들어오지 않는다.

    반환: {'moved': n, 'merged': n}  merged = 대상 날짜에 같은 주문이 이미 있어
          한 줄로 합쳐진 수(중복이 생기지 않게 REPLACE로 처리한다).
    """
    onos = [str(o).strip() for o in (order_nos or []) if str(o).strip()]
    if not (onos and str(to_date or '').strip()):
        return {'moved': 0, 'merged': 0}
    conn = get_user_db(username)
    _ensure_table(conn)
    out = {'moved': 0, 'merged': 0}
    try:
        CHUNK = 900
        for i in range(0, len(onos), CHUNK):
            chunk = onos[i:i + CHUNK]
            ph = ",".join("?" * len(chunk))
            # 대상 날짜에 이미 같은 주문이 있으면 **그쪽이 살아남는다** — 옮기는
            # 쪽을 지워 중복을 막는다. 그 수를 따로 세어 화면에 알린다.
            _args = [str(to_date)] + chunk
            # UPDATE OR REPLACE는 **옮기는 행을 살리고 목적지의 기존 행을 지운다**
            # — 제대로 기록돼 있던 쪽의 송장·택배비·정산예정이 날아간다.
            # 목적지에 이미 있는 주문은 옮기지 않고 **출발지 행만 지운다**
            # (같은 택배가 두 날에 잡히는 것만 막으면 된다).
            _dup = sorted({str(r[0]) for r in conn.execute(
                ("SELECT order_no FROM dispatch_log WHERE dispatched_at=? "
                 "AND order_no IN (%s)" % ph), _args)})
            _mv = [o for o in chunk if o not in set(_dup)]
            if _dup:
                _dq = ("DELETE FROM dispatch_log WHERE order_no IN (%s) "
                       "AND dispatched_at<>?" % ",".join("?" * len(_dup)))
                _da = list(_dup) + [str(to_date)]
                if from_date:
                    _dq += " AND dispatched_at=?"
                    _da.append(str(from_date))
                out['merged'] += conn.execute(_dq, _da).rowcount or 0
            if _mv:
                _q = ("UPDATE dispatch_log SET dispatched_at=? "
                      "WHERE order_no IN (%s) AND dispatched_at<>?"
                      % ",".join("?" * len(_mv)))
                _a = [str(to_date)] + _mv + [str(to_date)]
                if from_date:
                    _q += " AND dispatched_at=?"
                    _a.append(str(from_date))
                out['moved'] += conn.execute(_q, _a).rowcount or 0
        conn.commit()
    finally:
        conn.close()
    return out


def get_dispatch_dates(username: str, limit: int = 30) -> list:
    """일괄발송 이력이 있는 최근 날짜 목록."""
    conn = get_user_db(username)
    _ensure_table(conn)
    rows = conn.execute(
        "SELECT DISTINCT dispatched_at FROM dispatch_log ORDER BY dispatched_at DESC LIMIT ?",
        (int(limit),)
    ).fetchall()
    conn.close()
    return [r['dispatched_at'] for r in rows]


def remove_dispatch(username: str, order_nos: list, dispatched_at: str) -> dict:
    """잘못 들어간 발송 기록을 뺀다 — 실제로 안 나간 주문(합배송 오인 등).

    그 날짜 행만 지운다. 그 주문의 발송 기록이 다른 날짜에도 남아 있지 않으면
    그 발송이 만든 재고 차감도 되돌린다(정산 차감·정산 끝난 타인재고는 남김).
    반환: {'removed': n, 'stock_restored': n}
    """
    onos = sorted({str(o).strip() for o in (order_nos or []) if str(o or '').strip()})
    d = str(dispatched_at or '').strip()[:10]
    if not (onos and d):
        return {'removed': 0, 'stock_restored': 0}
    conn = get_user_db(username)
    _ensure_table(conn)
    removed, gone = 0, []
    try:
        for o in onos:
            removed += conn.execute(
                "DELETE FROM dispatch_log WHERE order_no=? AND substr(dispatched_at,1,10)=?",
                (o, d)).rowcount or 0
            if not conn.execute("SELECT 1 FROM dispatch_log WHERE order_no=? LIMIT 1", (o,)).fetchone():
                gone.append(o)
        conn.commit()
    finally:
        conn.close()
    restored = 0
    if gone:
        try:
            from db_inventory import revert_dispatch_moves
            restored = revert_dispatch_moves(gone)
        except Exception:
            restored = 0
    return {'removed': removed, 'stock_restored': restored}
