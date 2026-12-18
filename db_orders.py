"""
주문 / 발송 이력 레이어
daily_orders (수익 계산용) + order_history (발송 추적용)
"""
import sqlite3
from datetime import datetime

from db_core import get_user_db


def _s(v) -> str:
    """DataFrame 셀 → 문자열. pandas NaN·None은 빈 문자열로.

    str(float('nan'))가 'nan'이라, 그동안 상품번호·옵션번호·결제일에
    문자열 'nan'이 그대로 저장됐다. 그 행은 어떤 번호·날짜 조건에도 안 걸려
    영구 미매칭이 된다 (clglobal0919: product_no 228건, order_date 63건 /
    tblue 55건 · oxo 20건).
    """
    if v is None:
        return ''
    try:
        import pandas as _pd
        if _pd.isna(v):
            return ''
    except (TypeError, ValueError, ImportError):
        pass
    _t = str(v).strip()
    return '' if _t.lower() in ('nan', 'none', 'nat', '<na>') else _t


def _ship_settle_factor(conn):
    """고객배송비 정산 비율. 정책: 배송비는 네이버 수수료 차감 없이 전액 정산 → 1.0.
    (네이버 수수료 5.5%는 판매가에만 적용되며, 수집된 정산예정금액에 이미 반영됨)
    수익 = 정산예정 + 배송비(전액) - 구입가 - 발송 - 박스."""
    return 1.0


# ── 일별 주문 (수익 계산용) ──────────────────────────────

#: 마지막 save_daily_orders(skip_other_dates=True)에서 '이미 다른 날짜에 저장돼
#  건너뛴' 주문번호 — 수집 화면이 '이월 주문 N건'으로 알려 준다.
LAST_CARRIED = []


def save_daily_orders(username, order_date, orders_df, shipping_cost, box_cost,
                      skip_other_dates=False):
    """주문 데이터를 daily_orders에 저장 — 모든 행을 인자 order_date에 저장.

    "업로드/수집 시점의 날짜에 모든 주문건을 저장" 요구사항에 따라
    결제일 컬럼은 무시하고 인자로 받은 order_date에 일괄 저장.

    skip_other_dates=True(주문 수집 경로) — **다른 날짜에 이미 저장된 주문은
    건너뛴다.** 발송이 밀린 주문은 수집할 때마다 다시 잡히는데, 예전엔 그날
    날짜로 또 저장돼 같은 주문이 여러 날에 걸쳐 쌓였다(oxo 9/24 결제 5건이
    9/25·9/26 두 날에). 날짜별 주문 수·수익이 부풀고 장보기에 두 번 오른다.
    처음 수집된 날짜 하나에만 둔다. 수익계산의 '정산 데이터 저장'은 그 날짜를
    직접 고치는 일이라 기존 동작(False)을 유지한다.
    """
    global LAST_CARRIED
    LAST_CARRIED = []
    conn = get_user_db(username)
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    _factor = _ship_settle_factor(conn)  # 실정산배송비 비율(네이버 수수료 차감)
    try:
        conn.execute("ALTER TABLE daily_orders ADD COLUMN option_code TEXT DEFAULT ''")
    except Exception:
        pass
    try:
        conn.execute("ALTER TABLE daily_orders ADD COLUMN order_no TEXT DEFAULT ''")
    except Exception:
        pass
    # 코스트코 상품번호 — 수집 시점에 확정해 두면 이후 영수증·정산이 번호로 붙는다.
    # 예전엔 영수증 정산·청구 원장·구매내역 정산이 저마다 다시 매칭해서
    # 같은 주문의 결과가 화면마다 달라질 수 있었다.
    try:
        conn.execute("ALTER TABLE daily_orders ADD COLUMN costco_no TEXT DEFAULT ''")
    except Exception:
        pass

    # 병합 저장: 설정 수집시간(예: 12시) 저장분을 보존하고 신규 주문만 추가 → 재수집이 줄이지 못함.
    #   (취소건은 수익계산 '선택 삭제'로 제거. 옛 order_no 없는 행은 전환 정리 후 재삽입.)
    # 코스트코번호 해석용 — 주문마다 다시 읽으면 느리다
    try:
        from db_products import get_all_products, get_shared_products, get_option_map
        _uprods, _sprods = get_all_products(username), get_shared_products()
        # 옵션별 매핑 — 한 상품에 서로 다른 코스트코 상품이 묶여 있으면
        # 상품번호만으로는 어느 옵션이 팔렸는지 구분되지 않는다.
        _optmap = get_option_map(username)
    except Exception:
        _uprods, _sprods, _optmap = None, None, {}
    conn.execute("DELETE FROM daily_orders WHERE order_date=? AND COALESCE(order_no,'')=''", (order_date,))
    _existing_onos = {row[0] for row in conn.execute(
        "SELECT order_no FROM daily_orders WHERE order_date=? AND COALESCE(order_no,'')<>''",
        (order_date,)).fetchall()}
    _other_onos = set()
    if skip_other_dates:
        _other_onos = {str(row[0]) for row in conn.execute(
            "SELECT DISTINCT order_no FROM daily_orders "
            "WHERE order_date<>? AND COALESCE(order_no,'')<>''", (order_date,)).fetchall()}

    for _, r in orders_df.iterrows():
        _ono = str(r.get('상품주문번호', '') or '').strip()
        if _ono and _ono in _existing_onos:
            continue  # 이미 저장됨(설정시간 수집 등) → 보존, 덮어쓰지 않음
        if _ono and _ono in _other_onos:
            LAST_CARRIED.append(_ono)
            continue  # 다른 날짜에 이미 수집된 이월 주문 — 두 번 쌓지 않는다
        cost = r.get('구입가격', 0) or 0
        ship_fee = int(r['배송비 합계'])
        settlement = int(r['정산예정금액'])
        # 행별 택배원가/박스원가 우선 사용 (정산표에서 개별 수정된 값 보존).
        #   0을 그대로 보존 (기존 'or 기본값'은 0을 1800/300으로 되돌리는 버그).
        try:
            per_ship = int(r.get('택배원가', shipping_cost))
        except (TypeError, ValueError):
            per_ship = int(shipping_cost)
        try:
            per_box = int(r.get('박스원가', box_cost))
        except (TypeError, ValueError):
            per_box = int(box_cost)
        # 실정산배송비(고객배송비 - 네이버 수수료)로 수익 계산 → 수익계산 페이지와 일치.
        # 구입가 미산정(0)인 행은 수익 0 처리 (페이지 합계가 제외하는 것과 동일).
        profit = ((settlement + round(ship_fee * _factor)) - (int(cost) + per_ship + per_box)
                  if int(cost) > 0 else 0)
        p_no = _s(r.get('상품번호'))
        # 확정된 코스트코번호만 넣는다. 이름 추정치를 굳히면 되돌리기 어렵다.
        try:
            from db_products import resolve_costco_no
            _cno = resolve_costco_no(username, naver_no=p_no,
                                     product_name=str(r.get('상품명', '') or ''),
                                     _user_prods=_uprods, _shared_prods=_sprods,
                                     option_code=_s(r.get('옵션번호')),
                                     _opt_map=_optmap)
        except Exception:
            _cno = ''
        conn.execute("""INSERT INTO daily_orders
            (order_date,order_no,recipient,product_name,product_no,option_info,option_code,qty,
             order_amount,shipping_fee,extra_shipping,settlement,
             cost_price,delivery_cost,box_cost,profit,matched,created_at,costco_no)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (order_date, _ono, r['수취인명'], r['상품명'], p_no, r.get('옵션정보', ''),
             _s(r.get('옵션번호')),
             int(r['수량']), int(r['최종 상품별 총 주문금액']), ship_fee,
             int(r.get('제주/도서 추가배송비', 0)), settlement,
             int(cost), per_ship, per_box, profit, 1 if cost > 0 else 0, now, _cno))
        if _ono:
            _existing_onos.add(_ono)  # 같은 배치 내 중복 방지
    conn.commit()
    conn.close()
    return len(orders_df)


def get_option_rows(username, date_from='', date_to=''):
    """주문에 **실제로 나타난** 옵션 목록 — 옵션별 코스트코번호 매핑 화면용.

    네이버에서 옵션 조합을 전부 끌어오면 안 팔리는 옵션까지 채우느라 시간이
    든다. 팔린 옵션만 나오면 그게 곧 정리해야 할 목록이다.

    반환: [{product_no, option_code, option_info, product_name, cnt, costco_no}]
          cnt = 그 기간에 팔린 건수(많이 팔린 것부터).
    """
    conn = get_user_db(username)
    try:
        _cols = {r[1] for r in conn.execute("PRAGMA table_info(daily_orders)")}
        if 'option_code' not in _cols:
            return []
        _cno = "MAX(COALESCE(costco_no,''))" if 'costco_no' in _cols else "''"
        sql = (f"""SELECT COALESCE(product_no,'') AS product_no,
                          COALESCE(option_code,'') AS option_code,
                          MAX(COALESCE(option_info,'')) AS option_info,
                          MAX(COALESCE(product_name,'')) AS product_name,
                          COUNT(*) AS cnt, {_cno} AS costco_no
                   FROM daily_orders
                   WHERE TRIM(COALESCE(option_code,''))<>''
                     AND TRIM(COALESCE(product_no,''))<>''""")
        args = []
        if date_from:
            sql += " AND order_date >= ?"; args.append(str(date_from))
        if date_to:
            sql += " AND order_date <= ?"; args.append(str(date_to))
        sql += " GROUP BY product_no, option_code ORDER BY cnt DESC, product_name"
        return [dict(r) for r in conn.execute(sql, args)]
    except Exception:
        return []
    finally:
        conn.close()


def get_daily_orders(username, order_date):
    conn = get_user_db(username)
    rows = conn.execute(
        "SELECT * FROM daily_orders WHERE order_date=? ORDER BY product_name", (order_date,)
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def recalc_daily_orders_for_products(username, product_nos):
    """영수증 업로드 등으로 products.unit_price가 갱신된 상품번호에 대해
    저장된 daily_orders의 cost_price·profit을 현재 매입가로 재계산."""
    if not product_nos:
        return 0
    pnos = [str(p).strip() for p in product_nos if p and str(p).strip()]
    if not pnos:
        return 0

    conn = get_user_db(username)
    try:
        s_row = conn.execute("SELECT value FROM settings WHERE key='shipping_cost'").fetchone()
        b_row = conn.execute("SELECT value FROM settings WHERE key='box_cost'").fetchone()
        shipping_cost = int(s_row[0]) if s_row and s_row[0] else 2000
        box_cost = int(b_row[0]) if b_row and b_row[0] else 300
    except Exception:
        shipping_cost, box_cost = 2000, 300

    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    _factor = _ship_settle_factor(conn)  # 실정산배송비 비율
    cnt = 0
    for pno in pnos:
        p_row = conn.execute(
            "SELECT unit_price, split_qty, COALESCE(pack_multiplier,0) FROM products "
            "WHERE product_no=? AND unit_price>0 ORDER BY updated_at DESC LIMIT 1",
            (pno,)
        ).fetchone()
        if not p_row:
            continue
        unit_price = int(p_row[0] or 0)
        split_qty  = max(1, int(p_row[1] or 1))
        if unit_price <= 0:
            continue

        # services.calc_cost와 동일 공식 사용 (지연 import: 순환 참조 회피)
        from services import calc_cost as _calc_cost, resolve_pack_factor as _rpf
        _product = {'unit_price': unit_price, 'split_qty': split_qty,
                    'pack_multiplier': int(p_row[2] or 0)}

        do_rows = conn.execute(
            "SELECT id, qty, settlement, shipping_fee, delivery_cost, box_cost, "
            "COALESCE(order_no,''), COALESCE(product_name,'') "
            "FROM daily_orders WHERE product_no=?",
            (pno,)
        ).fetchall()
        # 타인 재고로 나간 건의 웃돈(+500/개) — 다른 경로와 구입가격이 어긋나지 않도록 동일 적용
        _sur_map = {}
        try:
            from db_inventory import get_surcharge_map as _get_sur
            _sur_map = _get_sur(username, [str(r[6] or '') for r in do_rows]) or {}
        except Exception:
            _sur_map = {}
        for r in do_rows:
            qty        = int(r[1] or 1)
            settlement = int(r[2] or 0)
            ship_fee   = int(r[3] or 0)
            d_cost     = int(r[4] or shipping_cost)
            b_cost     = int(r[5] or box_cost)
            # 묶음배수 — 수익계산 화면/주문저장과 같은 해석을 쓴다.
            # (이 함수만 배수를 빼먹고 있어 다른 경로와 구입가격이 어긋났음)
            new_cost   = _calc_cost(_product, qty * _rpf(_product, r[7]))
            if new_cost > 0:
                new_cost += int(_sur_map.get(str(r[6] or ''), 0) or 0)
            new_profit = ((settlement + round(ship_fee * _factor)) - (new_cost + d_cost + b_cost)
                          if new_cost > 0 else 0)
            conn.execute(
                "UPDATE daily_orders SET cost_price=?, profit=?, matched=1, created_at=? WHERE id=?",
                (new_cost, new_profit, now, r[0])
            )
            cnt += 1
    conn.commit()
    conn.close()
    return cnt


def get_saved_dates(username):
    conn = get_user_db(username)
    rows = conn.execute(
        "SELECT DISTINCT order_date FROM daily_orders ORDER BY order_date DESC"
    ).fetchall()
    conn.close()
    return [r['order_date'] for r in rows]


def get_daily_order_counts(username, date_from, date_to):
    """수집된 주문(daily_orders) 날짜별 건수 — {order_date: cnt}.
    홈 달력의 '주문 수집 수량' 표시용 (정산저장 여부와 무관하게 수집한 주문 전체)."""
    conn = get_user_db(username)
    rows = conn.execute(
        "SELECT order_date, COUNT(*) cnt FROM daily_orders "
        "WHERE order_date BETWEEN ? AND ? GROUP BY order_date",
        (date_from, date_to)
    ).fetchall()
    conn.close()
    return {r['order_date']: int(r['cnt']) for r in rows}


def get_daily_order_date_counts(username, limit=60):
    """저장된 주문 날짜 목록 — [(order_date, cnt), ...] 최신순.

    삭제 화면이 '어느 날짜에 몇 건이 들어 있나'를 먼저 보여 줘야 한다.
    날짜만 나열하면 지울 날짜를 고르면서 건수를 확인할 방법이 없다.
    """
    conn = get_user_db(username)
    rows = conn.execute(
        "SELECT order_date, COUNT(*) cnt FROM daily_orders "
        "GROUP BY order_date ORDER BY order_date DESC LIMIT ?", (int(limit),)
    ).fetchall()
    conn.close()
    return [(str(r['order_date']), int(r['cnt'])) for r in rows]


def delete_daily_orders(username, order_date=None, order_nos=None):
    """저장된 주문(daily_orders)을 지운다 — 날짜 통째 또는 주문번호 단위.

    왜 필요한가:
      '💾 저장하기'는 그날 daily_orders에 **쌓기만** 한다(같은 주문번호는 건너뛰어
      보존한다). 그래서 잘못된 날짜로 저장한 건, 취소된 주문, 두 번 수집된 건이
      그대로 남고 수익계산이 계속 그걸 불러온다. 지우는 길이 수익계산 화면에만
      있어서, 정작 주문을 수집·저장한 화면에서는 손댈 수 없었다.

      order_history(발송 추적)는 건드리지 않는다. 물건이 나갔는지와 수익계산에
      무엇을 싣는지는 별개의 질문이고, 한 번에 지우면 발송 추적이 끊긴다.
      주문 자체를 되살아나지 않게 막는 것은 delete_orders_from_history(제외 목록)다.

    order_date만: 그 날짜 전체
    order_nos만: 날짜와 무관하게 그 주문번호 전부
    둘 다: 그 날짜 안의 그 주문번호만
    반환: 지운 행 수
    """
    onos = [str(o).strip() for o in (order_nos or [])
            if str(o).strip() and str(o).strip() != 'nan']
    if not (order_date or onos):
        return 0
    conn = get_user_db(username)
    deleted = 0
    try:
        if not onos:
            cur = conn.execute("DELETE FROM daily_orders WHERE order_date=?",
                               (str(order_date),))
            deleted = cur.rowcount or 0
        else:
            CHUNK = 900                       # SQLite 변수 한도
            for i in range(0, len(onos), CHUNK):
                chunk = onos[i:i + CHUNK]
                ph = ",".join("?" * len(chunk))
                if order_date:
                    cur = conn.execute(
                        f"DELETE FROM daily_orders WHERE order_date=? AND order_no IN ({ph})",
                        [str(order_date)] + chunk)
                else:
                    cur = conn.execute(
                        f"DELETE FROM daily_orders WHERE order_no IN ({ph})", chunk)
                deleted += cur.rowcount or 0
        conn.commit()
    finally:
        conn.close()
    return deleted


# ── 주문 이력 (발송 추적용) ──────────────────────────────

def get_orders_by_order_ids(username, order_ids):
    """쿠팡 orderId 리스트로 order_history 역조회 (order_no='{orderId}-{itemId}').
    발송처리(dispatch_log) 전이라도 주문수집 데이터로 매칭하기 위한 폴백.
    Returns: {order_id: order_history_row}."""
    order_ids = [str(o).strip() for o in (order_ids or []) if str(o).strip()]
    if not order_ids:
        return {}
    conn = get_user_db(username)
    out = {}
    for oid in order_ids:
        try:
            r = conn.execute(
                "SELECT * FROM order_history WHERE order_no=? OR order_no LIKE ? ORDER BY id LIMIT 1",
                (oid, oid + '-%')
            ).fetchone()
        except Exception:
            r = None
        if r:
            out[oid] = dict(r)
    conn.close()
    return out


def _ensure_contacts_table(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS order_contacts (
                        order_no TEXT PRIMARY KEY,
                        phone    TEXT NOT NULL
                    )""")


def get_order_contacts(username, order_nos):
    """주문번호별 고객 연락처(쿠팡처럼 raw_json에 연락처가 없는 주문). {order_no: phone}"""
    onos = [str(o) for o in (order_nos or [])]
    out = {}
    conn = get_user_db(username)
    try:
        _ensure_contacts_table(conn)
        for i in range(0, len(onos), 900):
            part = onos[i:i + 900]
            for r in conn.execute("SELECT order_no, phone FROM order_contacts WHERE order_no IN (%s)"
                                  % ",".join("?" * len(part)), part):
                out[str(r["order_no"])] = str(r["phone"])
    finally:
        conn.close()
    return out


def _upsert_delivery(conn, order_no, code, due):
    """배송 구분·발송기한 저장. 빈 값은 있던 값을 지우지 않는다."""
    if not order_no or not (code or due):
        return
    conn.execute("""CREATE TABLE IF NOT EXISTS order_delivery (
                        order_no TEXT PRIMARY KEY, code TEXT DEFAULT '', due TEXT DEFAULT '')""")
    conn.execute("""INSERT INTO order_delivery (order_no, code, due) VALUES (?,?,?)
                    ON CONFLICT(order_no) DO UPDATE SET
                        code = COALESCE(NULLIF(excluded.code, ''), order_delivery.code),
                        due  = COALESCE(NULLIF(excluded.due, ''),  order_delivery.due)""",
                 (order_no, code, due[:10]))


def save_order_delivery(username, rows):
    """fetch_order_details_by_ids 결과에서 배송 구분·발송기한만 저장한다."""
    conn = get_user_db(username)
    try:
        for r in rows or []:
            _upsert_delivery(conn, str(r.get('상품주문번호') or ''), str(r.get('배송구분코드') or ''),
                             str(r.get('발송기한') or ''))
        conn.commit()
    finally:
        conn.close()


def get_order_delivery(username):
    """{order_no: {'code', 'due'}}"""
    conn = get_user_db(username)
    try:
        return {str(r['order_no']): {'code': r['code'] or '', 'due': r['due'] or ''}
                for r in conn.execute("SELECT order_no, code, due FROM order_delivery")}
    except Exception:
        return {}          # 아직 저장된 적 없는 사용자
    finally:
        conn.close()


def save_order_history(username, full_df, cost_df=None):
    import hashlib as _hl
    import pandas as pd
    if full_df is None or full_df.empty:
        return 0
    conn = get_user_db(username)
    try:
        conn.execute("ALTER TABLE order_history ADD COLUMN option_code TEXT DEFAULT ''")
    except Exception:
        pass
    # ordered_at: 실제 주문시각(YYYY-MM-DD HH:MM:SS) — 마감시각 판정용.
    #   order_date는 '수집일'(날짜만)이라 마감 전/후를 구분할 수 없다.
    try:
        conn.execute("ALTER TABLE order_history ADD COLUMN ordered_at TEXT DEFAULT ''")
    except Exception:
        pass
    # 영구 제외된 주문은 수집돼도 다시 넣지 않는다 (삭제 → 재복원 차단)
    try:
        _ensure_excluded_table(conn)
        _excluded = {str(r['order_no']) for r in
                     conn.execute("SELECT order_no FROM excluded_orders").fetchall()}
    except Exception:
        _excluded = set()
    s_cost = b_cost = 0
    try:
        s_cost = int(conn.execute("SELECT value FROM settings WHERE key='shipping_cost'").fetchone()['value'])
        b_cost = int(conn.execute("SELECT value FROM settings WHERE key='box_cost'").fetchone()['value'])
    except Exception:
        pass
    cost_map = {}
    if cost_df is not None and '구입가격' in cost_df.columns:
        for _, cr in cost_df.iterrows():
            key = (str(cr.get('상품명', '')), str(cr.get('수취인명', '')))
            cost_map[key] = int(cr.get('구입가격', 0) or 0)
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    saved = 0
    for _, r in full_df.iterrows():
        order_no = str(r.get('상품주문번호', '') or '').strip()
        if not order_no:
            raw = f"{r.get('결제일','')}{r.get('수취인명','')}{r.get('상품명','')}{r.get('수량','')}"
            order_no = f"H{_hl.md5(raw.encode()).hexdigest()[:14]}"
        if order_no in _excluded:
            continue
        order_date = _s(r.get('결제일')) or _s(r.get('주문일')) or now[:10]
        if 'T' in order_date:
            order_date = order_date[:10]
        # 주문시각 — 주문일시 → 결제일 → 주문일 중 'YYYY-MM-DD HH:MM' 형태인 첫 값
        ordered_at = ''
        for _tc in ('주문일시', '결제일', '주문일'):
            _tv = str(r.get(_tc, '') or '').strip().replace('T', ' ') if _tc in r.index else ''
            if len(_tv) >= 16:
                ordered_at = _tv[:19]
                break
        qty    = int(pd.to_numeric(r.get('수량', 1), errors='coerce') or 1)
        total  = int(pd.to_numeric(r.get('최종 상품별 총 주문금액', 0), errors='coerce') or 0)
        ship   = int(pd.to_numeric(r.get('배송비 합계', 0), errors='coerce') or 0)
        settle = int(pd.to_numeric(r.get('정산예정금액', 0), errors='coerce') or 0)
        unit_p = int(pd.to_numeric(r.get('상품가격', 0), errors='coerce') or 0) if '상품가격' in r.index else total // max(qty, 1)
        cost_key   = (str(r.get('상품명', '')), str(r.get('수취인명', '')))
        cost_price = cost_map.get(cost_key, 0)
        profit = (settle + ship) - (cost_price + s_cost + b_cost) if cost_price > 0 else 0
        try:
            import json as _json
            # 주소·연락처가 있는 '완전한' 행에서만 raw_json 기록 → 주소 없는 축약 df
            # (DB복원/수익계산 df)가 raw_json을 덮어써 송장등록 주소가 사라지는 것 방지.
            # 표준 컬럼만 저장(가공 컬럼 제외).
            _has_addr = bool(str(r.get('통합배송지', '') or r.get('기본배송지', '')
                                 or r.get('수취인연락처1', '') or '').strip())
            if _has_addr:
                _raw_dict = {k: ('' if pd.isna(v) else (int(v) if hasattr(v, 'item') else v))
                             for k, v in r.to_dict().items() if k in _NAVER_EXCEL_COLUMNS}
                raw_json_str = _json.dumps(_raw_dict, default=str, ensure_ascii=False)
            else:
                raw_json_str = ''  # 주소 없는 행 → raw_json 안 건드림(COALESCE로 기존 보존)
        except Exception:
            raw_json_str = ''
        try:
            conn.execute("""INSERT INTO order_history
                (order_no, order_group_no, order_date, recipient, buyer,
                 product_name, product_no, option_info, option_code, qty, unit_price,
                 order_amount, shipping_fee, settlement, status,
                 tracking_no, courier, cost_price, profit, created_at, raw_json, ordered_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(order_no) DO UPDATE SET
                    option_code  = COALESCE(NULLIF(excluded.option_code, ''), order_history.option_code),
                    ordered_at   = COALESCE(NULLIF(excluded.ordered_at, ''), order_history.ordered_at),
                    status       = excluded.status,
                    tracking_no  = COALESCE(NULLIF(excluded.tracking_no, ''), order_history.tracking_no),
                    courier      = COALESCE(NULLIF(excluded.courier, ''),     order_history.courier),
                    settlement   = excluded.settlement,
                    shipping_fee = excluded.shipping_fee,
                    cost_price   = CASE WHEN excluded.cost_price > 0 THEN excluded.cost_price ELSE order_history.cost_price END,
                    profit       = CASE WHEN excluded.profit != 0     THEN excluded.profit     ELSE order_history.profit END,
                    raw_json     = COALESCE(NULLIF(excluded.raw_json, ''), order_history.raw_json)
                """,
                (order_no, str(r.get('주문번호', '') or ''), order_date,
                 str(r.get('수취인명', '') or ''), str(r.get('구매자명', '') or ''),
                 str(r.get('상품명', '') or ''), _s(r.get('상품번호')),
                 str(r.get('옵션정보', '') or ''), _s(r.get('옵션번호')),
                 qty, unit_p, total, ship, settle,
                 str(r.get('주문상태', '') or ''), str(r.get('송장번호', '') or ''),
                 str(r.get('택배사', '') or ''), cost_price, profit, now, raw_json_str,
                 ordered_at))
            saved += 1
            _upsert_delivery(conn, order_no, _s(r.get('배송구분코드')),
                             _s(r.get('발송기한')) or _s(r.get('출고예정일')))
            _phone = _s(r.get('고객연락처'))
            if _phone:
                _ensure_contacts_table(conn)
                conn.execute("INSERT OR REPLACE INTO order_contacts (order_no, phone) VALUES (?,?)",
                             (order_no, _phone))
        except Exception:
            pass
    conn.commit()
    conn.close()
    return saved


ACTIVE_ORDER_STATUSES = (
    "PAYED", "INSTRUCT", "PRODUCT_READY",
    "결제완료", "발주확인", "발송대기",
)


# ── 제외 주문(영구 삭제) 목록 ────────────────────────────────
#   order_history에서 지워도 네이버/쿠팡에 주문이 열려 있으면 다음 수집에서 되살아난다.
#   '영구 삭제'는 이 목록에 주문번호를 남겨 이후 수집·복원에서 아예 배제하는 것으로 구현.

def _ensure_excluded_table(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS excluded_orders (
                        order_no    TEXT PRIMARY KEY,
                        excluded_at TEXT,
                        reason      TEXT DEFAULT ''
                    )""")


def get_excluded_order_nos(username):
    """영구 제외된 주문번호 set."""
    conn = get_user_db(username)
    try:
        _ensure_excluded_table(conn)
        rows = conn.execute("SELECT order_no FROM excluded_orders").fetchall()
        return {str(r['order_no']) for r in rows}
    except Exception:
        return set()
    finally:
        conn.close()


def get_excluded_orders(username, limit=500):
    """영구 제외 목록 상세 (복구 UI용) — 최근 제외 순."""
    conn = get_user_db(username)
    try:
        _ensure_excluded_table(conn)
        rows = conn.execute(
            "SELECT order_no, excluded_at, reason FROM excluded_orders "
            "ORDER BY excluded_at DESC LIMIT ?", (int(limit),)).fetchall()
        return [dict(r) for r in rows]
    except Exception:
        return []
    finally:
        conn.close()


def add_excluded_orders(username, order_nos, reason=''):
    """주문번호를 영구 제외 목록에 등록. 반환: 등록된 건수."""
    onos = [str(o).strip() for o in (order_nos or []) if str(o).strip() and str(o).strip() != 'nan']
    if not onos:
        return 0
    conn = get_user_db(username)
    _ensure_excluded_table(conn)
    _now = datetime.now().strftime("%Y-%m-%d %H:%M")
    n = 0
    for _o in onos:
        try:
            conn.execute("INSERT OR REPLACE INTO excluded_orders (order_no, excluded_at, reason) "
                         "VALUES (?,?,?)", (_o, _now, str(reason or '')))
            n += 1
        except Exception:
            pass
    conn.commit()
    conn.close()
    return n


def remove_excluded_orders(username, order_nos):
    """제외 목록에서 해제(복구) → 다음 수집 때 다시 들어온다. 반환: 해제 건수."""
    onos = [str(o).strip() for o in (order_nos or []) if str(o).strip()]
    if not onos:
        return 0
    conn = get_user_db(username)
    _ensure_excluded_table(conn)
    removed = 0
    CHUNK = 900
    for i in range(0, len(onos), CHUNK):
        chunk = onos[i:i + CHUNK]
        ph = ",".join("?" * len(chunk))
        cur = conn.execute(f"DELETE FROM excluded_orders WHERE order_no IN ({ph})", chunk)
        removed += cur.rowcount
    conn.commit()
    conn.close()
    return removed


def delete_orders_from_history(username, order_nos, blocklist=True):
    """order_history에서 주문(order_no) 영구 삭제 → 미발송 목록 재복원 방지.

    blocklist=True(기본)면 excluded_orders에도 등록해 **다음 수집에서도 다시 들어오지 않는다**.
    (네이버/쿠팡에 열려 있는 주문이 계속 되살아나는 문제 차단 — 복구는 제외 목록에서 해제)
    ⚠️ order_history만 삭제. profit_settlements(정산저장)·daily_orders는 건드리지 않아
       수익 기록은 보존된다.
    반환: 삭제된 행 수."""
    onos = [str(o).strip() for o in (order_nos or []) if str(o).strip() and str(o).strip() != 'nan']
    if not onos:
        return 0
    if blocklist:
        add_excluded_orders(username, onos, reason='영구 삭제')
    conn = get_user_db(username)
    deleted = 0
    CHUNK = 900
    for i in range(0, len(onos), CHUNK):
        chunk = onos[i:i + CHUNK]
        ph = ",".join("?" * len(chunk))
        cur = conn.execute(f"DELETE FROM order_history WHERE order_no IN ({ph})", chunk)
        deleted += cur.rowcount
    conn.commit()
    conn.close()
    return deleted


def get_active_orders(username):
    conn = get_user_db(username)
    _ensure_excluded_table(conn)
    placeholders = ",".join("?" * len(ACTIVE_ORDER_STATUSES))
    rows = conn.execute(
        f"""SELECT * FROM order_history
            WHERE status IN ({placeholders})
              AND COALESCE(tracking_no, '') = ''
              AND order_no NOT IN (SELECT order_no FROM excluded_orders)
            ORDER BY order_date DESC, id DESC""",
        ACTIVE_ORDER_STATUSES,
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def update_order_status_bulk(username, status_map):
    """order_history의 status(및 송장)를 order_no 기준으로 일괄 갱신.
    status_map: {order_no: {'status': ..., 'tracking_no': ...}} 또는 {order_no: status}.
    반환: 갱신된 행 수."""
    if not status_map:
        return 0
    conn = get_user_db(username)
    updated = 0
    for order_no, info in status_map.items():
        if isinstance(info, dict):
            st = info.get('status'); tno = info.get('tracking_no') or ''
        else:
            st = info; tno = ''
        if not st:
            continue
        cur = conn.execute(
            "UPDATE order_history SET status=?, "
            "tracking_no=COALESCE(NULLIF(?, ''), tracking_no) WHERE order_no=?",
            (st, tno, str(order_no)),
        )
        updated += cur.rowcount
    conn.commit()
    conn.close()
    return updated


_NAVER_EXCEL_COLUMNS = [
    "상품주문번호", "주문번호", "배송속성", "풀필먼트사(주문 기준)", "택배사(주문 기준)", "배송방법(구매자 요청)",
    "배송방법", "택배사", "송장번호", "발송일", "판매채널", "구매자명", "구매자ID", "수취인명", "주문상태",
    "주문세부상태", "수량클레임 여부", "결제위치", "결제일", "상품번호", "상품명", "상품종류", "반품안심케어",
    "멤버십N배송", "옵션정보", "옵션관리코드", "수량", "옵션가격", "상품가격", "최종 상품별 할인액",
    "최초 상품별 할인액", "판매자 부담 할인액", "최종 상품별 총 주문금액", "최초 상품별 총 주문금액", "사은품",
    "발주확인일", "발송기한", "발송처리일", "송장출력일", "배송비 형태", "배송비 묶음번호", "배송비 유형",
    "배송비 합계", "제주/도서 추가배송비", "배송비 할인액", "판매자 상품코드", "판매자 내부코드1", "판매자 내부코드2",
    "수취인연락처1", "수취인연락처2", "통합배송지", "기본배송지", "상세배송지", "구매자연락처", "우편번호", "배송메세지",
    "출고지", "결제수단", "네이버페이 주문관리 수수료", "매출연동 수수료", "정산예정금액", "개인통관고유부호", "주문일시",
    "배송희망일", "구독신청회차", "구독진행회차", "구독배송희망일", "배송태그 유형", "출입방법 유형", "출입방법 내용",
    "수령위치 유형", "수령위치 내용",
]


def _db_row_to_naver_excel_row(r):
    rec = {col: "" for col in _NAVER_EXCEL_COLUMNS}
    rec.update({
        "상품주문번호": str(r.get('order_no', '') or ''),
        "주문번호":     str(r.get('order_group_no', '') or ''),
        "수취인명":     str(r.get('recipient', '') or ''),
        "구매자명":     str(r.get('buyer', '') or ''),
        "상품명":       str(r.get('product_name', '') or ''),
        "상품번호":     str(r.get('product_no', '') or ''),
        "옵션정보":     str(r.get('option_info', '') or ''),
        "수량":         int(r.get('qty', 0) or 0),
        "상품가격":     int(r.get('unit_price', 0) or 0),
        "최종 상품별 총 주문금액": int(r.get('order_amount', 0) or 0),
        "최초 상품별 총 주문금액": int(r.get('order_amount', 0) or 0),
        "배송비 합계":  int(r.get('shipping_fee', 0) or 0),
        "정산예정금액": int(r.get('settlement', 0) or 0),
        "송장번호":     str(r.get('tracking_no', '') or ''),
        "택배사":       str(r.get('courier', '') or ''),
        "결제일":       str(r.get('order_date', '') or ''),
        "주문일시":     str(r.get('order_date', '') or ''),
        "주문상태":     "발송대기",
        "주문세부상태": "발주확인",
        "배송속성":     "당일발송",
        "배송방법":     "택배,등기,소포",
        "배송방법(구매자 요청)": "택배,등기,소포",
        "판매채널":     "스마트스토어",
    })
    return rec


def active_orders_to_naver_excel_df(username):
    import json as _json
    import pandas as _pd
    rows = get_active_orders(username)
    if not rows:
        return _pd.DataFrame()
    _STATUS_KO = {
        "PAYED": "결제완료", "INSTRUCT": "발주확인",
        "PRODUCT_READY": "발송대기", "DELIVERING": "배송중",
        "DELIVERED": "배송완료", "PURCHASE_DECIDED": "구매확정",
        "CANCELED": "취소완료", "RETURNED": "반품완료",
        "EXCHANGED": "교환완료", "CANCEL_NOPAY": "미결제취소",
    }
    _SUB_STATUS_KO = {"INSTRUCT": "발주확인", "CANCEL": "취소", "RETURN": "반품", "NOT_YET": "미발주", "OK": ""}

    records = []
    for r in rows:
        rj = r.get('raw_json') or ''
        if rj:
            try:
                rec = _json.loads(rj)
                if rec.get("주문상태") in _STATUS_KO:
                    rec["주문상태"] = _STATUS_KO[rec["주문상태"]]
                if rec.get("주문세부상태") in _SUB_STATUS_KO:
                    rec["주문세부상태"] = _SUB_STATUS_KO[rec["주문세부상태"]]
                records.append(rec)
                continue
            except Exception:
                pass
        records.append(_db_row_to_naver_excel_row(r))
    df = _pd.DataFrame(records)
    # 송장등록 양식 표준화: 표준 72컬럼만, 표준 순서로 출력
    # (raw_json에 가공 컬럼[플랫폼/구입가격/소분/id 등]이 섞여 있어도 방어)
    df = df.reindex(columns=_NAVER_EXCEL_COLUMNS, fill_value="")
    return df


def db_rows_to_orders_df(rows):
    import pandas as _pd
    if not rows:
        return _pd.DataFrame()
    df = _pd.DataFrame(rows)
    rename = {
        'recipient':    '수취인명',
        'buyer':        '구매자명',
        'product_name': '상품명',
        'product_no':   '상품번호',
        'option_info':  '옵션정보',
        'qty':          '수량',
        'unit_price':   '상품가격',
        'order_amount': '최종 상품별 총 주문금액',
        'shipping_fee': '배송비 합계',
        'settlement':   '정산예정금액',
        'status':       '주문상태',
        'tracking_no':  '송장번호',
        'courier':      '택배사',
        'cost_price':   '구입가격',
        'order_no':     '상품주문번호',
        'order_group_no':'주문번호',
        'order_date':   '결제일',
        'ordered_at':   '주문일시',   # 마감시각(12:00) 판정용 실제 주문시각
        'created_at':   '수집시각',   # 주문시각 불명일 때 마감 판정 대체값
    }
    df = df.rename(columns=rename)
    df['제주/도서 추가배송비'] = 0
    return df


def search_order_history(username, keyword='', product_name='', date_from='', date_to='', limit=300):
    conn = get_user_db(username)
    query = "SELECT * FROM order_history WHERE 1=1"
    params = []
    if keyword:
        q = f'%{keyword}%'
        _cond = "recipient LIKE ? OR buyer LIKE ? OR order_no LIKE ? OR order_group_no LIKE ?"
        params.extend([q, q, q, q])
        # 송장번호(12/15) — 하이픈·공백 무시. 주문의 송장 + 발송 기록(dispatch_log)의 송장
        _tn = ''.join(ch for ch in str(keyword) if ch.isdigit())
        if len(_tn) >= 6:
            _tq = f'%{_tn}%'
            _cond += (" OR REPLACE(REPLACE(COALESCE(tracking_no,''),'-',''),' ','') LIKE ?")
            params.append(_tq)
            try:
                conn.execute("SELECT 1 FROM dispatch_log LIMIT 1")
                _cond += (" OR order_no IN (SELECT order_no FROM dispatch_log WHERE"
                          " REPLACE(REPLACE(COALESCE(tracking_no,''),'-',''),' ','') LIKE ?)")
                params.append(_tq)
            except Exception:
                pass
        query += " AND (" + _cond + ")"
    if product_name:
        query += " AND product_name LIKE ?"
        params.append(f'%{product_name}%')
    if date_from:
        query += " AND order_date >= ?"
        params.append(date_from)
    if date_to:
        query += " AND order_date <= ?"
        params.append(date_to)
    query += " ORDER BY order_date DESC, id DESC LIMIT ?"
    params.append(limit)
    rows = conn.execute(query, params).fetchall()
    conn.close()
    return [dict(r) for r in rows]
