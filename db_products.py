"""
제품 DB 레이어 — 공유 제품(auth.db) + 개인 제품(user.db)
"""
from run_memo import memo as _run_memo   # 화면 한 번 그리는 동안만 같은 조회 재사용
import sqlite3
import os
from datetime import datetime

from db_core import AUTH_DB, DATA_DIR, get_user_db, get_auth_db


# ── 공유 제품 (auth.db/shared_products) ──────────────────

#: 공유 제품 목록 메모리 캐시 — 6천 행에 상세 HTML까지 실려 한 번 읽는 데 0.3초.
#  화면 하나가 이걸 여러 번 부르고, 클릭할 때마다 화면 전체가 다시 돌아서
#  느려졌다. auth.db(와 WAL) 파일이 바뀌지 않았으면 읽어 둔 것을 쓴다 —
#  어디서 무엇을 고치든 파일이 바뀌므로 오래된 값이 남지 않는다.
_SHARED_CACHE = {'sig': None, 'rows': None}


def _auth_sig():
    _s = []
    for _p in (AUTH_DB, AUTH_DB + '-wal'):
        try:
            _st = os.stat(_p)
            _s.append((_st.st_mtime_ns, _st.st_size))
        except OSError:
            _s.append(None)
    return tuple(_s)


def get_shared_products():
    _sig = _auth_sig()
    if _SHARED_CACHE['sig'] != _sig or _SHARED_CACHE['rows'] is None:
        conn = get_auth_db()
        conn.row_factory = sqlite3.Row
        rows = conn.execute("SELECT * FROM shared_products ORDER BY costco_name").fetchall()
        conn.close()
        _SHARED_CACHE['rows'] = [dict(r) for r in rows]
        _SHARED_CACHE['sig'] = _sig
    # 호출하는 쪽이 행을 고쳐 쓰는 곳이 있어 복사본을 준다
    return [dict(r) for r in _SHARED_CACHE['rows']]


#: 가격 변경 이력 — 값이 이상할 때 어디서 들어온 건지 추적하려면 필요하다.
#  updated_by에는 사용자명만 남아 경로(영수증/사진등록/크롤러)를 구분할 수 없었다.
PRICE_SOURCES = {
    'receipt-settle': '영수증 정산',
    'receipt': '영수증 등록',
    'photo-reg': '사진 등록',
    'barcode': '바코드·사진 수정',
    'crawler': '크롤러',
    'cafe24': '카페24',
    'manual': '수동',
}


def _ensure_barcode_col(conn):
    """shared_products.barcode 보장 — 매장에서 바코드만 찍어도 상품을 찾게 한다.

    코스트코 진열 라벨의 바코드 숫자는 상품번호와 다를 수 있어, 상품번호만으로는
    스캔 결과를 못 찾는다. 별도 칸에 담아 둘 다로 조회한다.
    """
    try:
        conn.execute("ALTER TABLE shared_products ADD COLUMN barcode TEXT DEFAULT ''")
    except Exception:
        pass
    try:
        conn.execute("CREATE INDEX IF NOT EXISTS idx_shared_barcode "
                     "ON shared_products(barcode)")
    except Exception:
        pass


def find_shared_by_code(code):
    """상품번호 또는 바코드로 공유상품 1건 조회. 없으면 None.

    매장에서 스캐너로 읽은 값이 상품번호인지 바코드인지 알 수 없으므로 둘 다 본다.
    """
    _c = ''.join(ch for ch in str(code or '') if ch.isdigit())
    if not _c:
        return None
    conn = get_auth_db()
    conn.row_factory = sqlite3.Row
    _ensure_barcode_col(conn)
    row = conn.execute("SELECT * FROM shared_products WHERE product_no=?", (_c,)).fetchone()
    if not row:
        row = conn.execute("SELECT * FROM shared_products WHERE TRIM(COALESCE(barcode,''))=?",
                           (_c,)).fetchone()
    conn.close()
    return dict(row) if row else None


def set_shared_barcode(product_no, barcode, updated_by=''):
    """이미 있는 상품에 바코드만 붙인다."""
    _p = str(product_no or '').strip()
    _b = ''.join(ch for ch in str(barcode or '') if ch.isdigit())
    if not (_p and _b):
        return False
    conn = get_auth_db()
    _ensure_barcode_col(conn)
    conn.execute("UPDATE shared_products SET barcode=?, updated_at=?, updated_by=? "
                 "WHERE product_no=?",
                 (_b, datetime.now().strftime("%Y-%m-%d %H:%M"), str(updated_by or ''), _p))
    conn.commit()
    conn.close()
    return True


def _ensure_price_log(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS shared_price_log (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            product_no   TEXT DEFAULT '',
            costco_name  TEXT DEFAULT '',
            price        INTEGER DEFAULT 0,
            prev_price   INTEGER DEFAULT 0,
            price_type   TEXT DEFAULT '',
            source       TEXT DEFAULT '',
            updated_by   TEXT DEFAULT '',
            receipt_date TEXT DEFAULT '',
            created_at   TEXT DEFAULT ''
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_spl_at ON shared_price_log(created_at)")


def _log_price_change(conn, product_no, costco_name, price, price_type,
                      prev_price, source, updated_by, receipt_date, now):
    """가격이 실제로 바뀐 경우만 남긴다. 안 바뀐 upsert까지 남기면 이력이 묻힌다."""
    try:
        if int(price or 0) == int(prev_price or 0):
            return
        _ensure_price_log(conn)
        conn.execute(
            "INSERT INTO shared_price_log (product_no, costco_name, price, prev_price,"
            " price_type, source, updated_by, receipt_date, created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (str(product_no or ''), str(costco_name or ''), int(price or 0),
             int(prev_price or 0), str(price_type or ''), str(source or ''),
             str(updated_by or ''), str(receipt_date or ''), now))
    except Exception:
        pass          # 이력 실패가 가격 저장을 막으면 안 된다


def get_price_log(limit=200, days=None, source=None, keyword=''):
    """가격 변경 이력 조회 (최신순)."""
    conn = get_auth_db()
    conn.row_factory = sqlite3.Row
    _ensure_price_log(conn)
    sql = "SELECT * FROM shared_price_log WHERE 1=1"
    args = []
    if days:
        sql += " AND created_at >= datetime('now', ?)"
        args.append('-%d day' % int(days))
    if source:
        sql += " AND source=?"
        args.append(str(source))
    if str(keyword or '').strip():
        sql += " AND (costco_name LIKE ? OR product_no LIKE ?)"
        _k = '%' + str(keyword).strip() + '%'
        args += [_k, _k]
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(int(limit))
    rows = [dict(r) for r in conn.execute(sql, args)]
    conn.close()
    return rows


def _upsert_shared_internal(costco_name, keyword, store_price=None, online_price=None,
                            product_no=None, split_qty=None, updated_by='', image_url='',
                            receipt_date='', force_store=False, source='', barcode=None):
    """공유상품 upsert.

    split_qty=None / product_no=None 은 '건드리지 말 것' 의미다.
    영수증 경로는 소분수를 모르는데, 예전엔 기본값 1을 그대로 UPDATE에 실어서
    영수증을 올릴 때마다 관리자가 설정해 둔 소분수가 1로 리셋됐다.
    """
    # 코스트코 상품번호는 4~7자리다. 네이버 상품번호(10~11자리)가 이 칸에 들어가면
    # 영수증 번호와 영영 안 붙는다. 실제로 사용자DB 366건·공유DB 87건이 그렇게
    # 오염돼 있었다. 형식이 아니면 저장하지 않고 비워 둔다 —
    # 틀린 번호보다 빈 값이 낫다(영수증 등록 때 올바른 번호로 채워진다).
    if product_no is not None and str(product_no).strip():
        try:
            from services import is_costco_pno
            if not is_costco_pno(str(product_no).strip()):
                product_no = ''
        except Exception:
            pass
    conn = get_auth_db()
    conn.row_factory = sqlite3.Row
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    _ensure_barcode_col(conn)
    _COLS = ("SELECT id, store_price, online_price, store_updated_at, online_updated_at, "
             "price_type, unit_price, split_qty, product_no, barcode FROM shared_products ")
    existing = None
    if product_no:
        existing = conn.execute(_COLS + "WHERE product_no=?", (product_no,)).fetchone()
    # 바코드로도 찾는다 — 매장에서 바코드만 찍었을 때 같은 상품에 붙어야 한다
    if not existing and barcode:
        existing = conn.execute(_COLS + "WHERE TRIM(COALESCE(barcode,''))=?",
                                (str(barcode).strip(),)).fetchone()
    if not existing:
        existing = conn.execute(_COLS + "WHERE match_keyword=?", (keyword,)).fetchone()

    if existing:
        cur_store  = existing['store_price'] or 0
        cur_online = existing['online_price'] or 0
        cur_st_at  = existing['store_updated_at'] or ''
        cur_on_at  = existing['online_updated_at'] or ''
        # 관리자 영수증(force_store)은 날짜 가드 무시하고 항상 실단가로 덮어씀.
        # 일반 경로는 옛 영수증이 최신가를 덮지 않도록 receipt_date로 가드.
        _skip_store = (
            not force_store
            and store_price is not None
            and receipt_date
            and cur_st_at
            and receipt_date[:10] < cur_st_at[:10]
        )
        new_store  = cur_store if _skip_store else (int(store_price) if store_price is not None else cur_store)
        new_online = int(online_price) if online_price is not None else cur_online
        st_at = cur_st_at if _skip_store else (receipt_date or now[:10] if store_price is not None else cur_st_at)
        on_at = now if online_price is not None else cur_on_at
        if store_price is not None:
            new_unit, new_pt = new_store, '매장'
        elif online_price is not None:
            # ⚠️ 온라인가로 원가(unit_price)를 덮지 않는다.
            #   unit_price는 수익계산·장보기·구매내역정산이 쓰는 '매장 실단가'다.
            #   코스트코 온라인몰가는 묶음/카톤 단위라 매장가와 자릿수가 다르고
            #   (블루베리 매장 9,990 vs 온라인 3,299,000) 매일 바뀌어서,
            #   덮어쓰면 과거 날짜 수익계산의 구입가격까지 매일 요동친다.
            #   매장가가 없을 때만 온라인가를 임시 원가로 쓴다.
            if new_store > 0:
                new_unit, new_pt = new_store, '매장'
            else:
                new_unit, new_pt = new_online, '온라인'
        else:
            new_unit, new_pt = existing['unit_price'] or 0, existing['price_type'] or '매장'
        # None으로 들어온 필드는 기존값 유지 (영수증 경로가 소분수를 지우지 않도록)
        keep_sq = int(existing['split_qty'] or 1) if split_qty is None else max(1, int(split_qty))
        keep_pno = (existing['product_no'] or '') if product_no is None else product_no
        # barcode=None은 '건드리지 말 것'. 영수증 경로는 바코드를 모른다.
        keep_bc = (existing['barcode'] or '') if barcode is None else str(barcode).strip()
        conn.execute("""UPDATE shared_products
                        SET costco_name=?, product_no=?, split_qty=?,
                            updated_by=?, updated_at=?, image_url=?,
                            store_price=?, online_price=?,
                            store_updated_at=?, online_updated_at=?,
                            unit_price=?, price_type=?, barcode=?
                        WHERE id=?""",
                     (costco_name, keep_pno, keep_sq, updated_by, now, image_url,
                      new_store, new_online, st_at, on_at,
                      new_unit, new_pt, keep_bc, existing['id']))
        _log_price_change(conn, keep_pno, costco_name, new_unit, new_pt,
                          (existing['unit_price'] or 0), source, updated_by,
                          receipt_date, now)
        _prev = int(existing['unit_price'] or 0)
        _result = {'status': ('same' if _prev == int(new_unit or 0) else 'changed'),
                   'product_no': keep_pno, 'name': costco_name,
                   'prev': _prev, 'price': int(new_unit or 0)}
    else:
        # 신규 등록 — None(=미지정)은 기본값으로 떨어뜨린다
        product_no = '' if product_no is None else product_no
        split_qty = 1 if split_qty is None else max(1, int(split_qty))
        st  = int(store_price)  if store_price  is not None else 0
        on  = int(online_price) if online_price is not None else 0
        st_at = now if store_price  is not None else ''
        on_at = now if online_price is not None else ''
        if store_price is not None:
            new_unit, new_pt = st, '매장'
        elif online_price is not None:
            new_unit, new_pt = on, '온라인'
        else:
            new_unit, new_pt = 0, '매장'
        conn.execute("""INSERT INTO shared_products
                        (product_no, costco_name, match_keyword, unit_price, split_qty,
                         updated_by, updated_at, price_type, image_url,
                         store_price, online_price, store_updated_at, online_updated_at,
                         barcode)
                        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                     (product_no, costco_name, keyword, new_unit, split_qty,
                      updated_by, now, new_pt, image_url,
                      st, on, st_at, on_at, ('' if barcode is None else str(barcode).strip())))
        _log_price_change(conn, product_no, costco_name, new_unit, new_pt,
                          0, source, updated_by, receipt_date, now)
        _result = {'status': 'new', 'product_no': product_no, 'name': costco_name,
                   'prev': 0, 'price': int(new_unit or 0)}
    conn.commit()
    conn.close()
    return _result


def upsert_shared_store_price(costco_name, keyword, price, product_no='', split_qty=None,
                               updated_by='', image_url='', receipt_date='', force_store=False,
                               source='', barcode=None):
    """매장 매입가 저장. 반환: {status:'new'|'changed'|'same', prev, price, ...} 또는 None.

    상태를 돌려줘야 화면이 '저장됐다'를 말할 수 있다. 같은 값으로 다시 올리면
    가격 이력에 아무것도 안 남아서, 저장 안 된 것과 구분이 안 됐다.
    """
    return _upsert_shared_internal(costco_name, keyword,
                            store_price=price, online_price=None,
                            product_no=product_no, split_qty=split_qty,
                            updated_by=updated_by, image_url=image_url,
                            receipt_date=receipt_date, force_store=force_store,
                            source=source, barcode=barcode)


def upsert_shared_online_price(costco_name, keyword, price, product_no='', split_qty=None,
                                updated_by='', image_url='', source=''):
    _upsert_shared_internal(costco_name, keyword,
                            store_price=None, online_price=price,
                            product_no=product_no, split_qty=split_qty,
                            updated_by=updated_by, image_url=image_url,
                            source=source)


def upsert_shared_product(costco_name, keyword, price, product_no='', split_qty=1,
                          updated_by='', price_type='매장', image_url=''):
    price_type = price_type if price_type in ('매장', '온라인') else '매장'
    if price_type == '온라인':
        _upsert_shared_internal(costco_name, keyword,
                                store_price=None, online_price=price,
                                product_no=product_no, split_qty=split_qty,
                                updated_by=updated_by, image_url=image_url)
    else:
        _upsert_shared_internal(costco_name, keyword,
                                store_price=price, online_price=None,
                                product_no=product_no, split_qty=split_qty,
                                updated_by=updated_by, image_url=image_url)


# ── 코스트코 할인정보 (공유DB에 함께 적재) ──────────────────
#  OCC API(/rest/v2/korea/products/search)의 SpecialPriceOffers 응답에는
#  정상가·할인가·할인액·행사기간이 다 들어있고 코스트코 상품번호가 붙어 있다.
#  ⚠️ 할인가를 unit_price(매입원가)에 덮지 않는다.
#     온라인몰 기준이고 기간 한정이라, 덮으면 과거 수익계산의 구입가격이 요동친다.
#     (크롤러가 온라인가로 원가를 덮어써서 이미 한 번 겪은 문제)
#     원가는 매장 영수증 실단가가 계속 권위를 갖는다.

_DISCOUNT_COLS = [
    "ALTER TABLE shared_products ADD COLUMN base_price INTEGER DEFAULT 0",
    "ALTER TABLE shared_products ADD COLUMN discount_price INTEGER DEFAULT 0",
    "ALTER TABLE shared_products ADD COLUMN discount_start TEXT DEFAULT ''",
    "ALTER TABLE shared_products ADD COLUMN discount_end TEXT DEFAULT ''",
    "ALTER TABLE shared_products ADD COLUMN discount_updated_at TEXT DEFAULT ''",
]


def _ensure_discount_cols(conn):
    for sql in _DISCOUNT_COLS:
        try:
            conn.execute(sql)
        except Exception:
            pass          # 이미 있으면 무시


def save_costco_discounts(items, updated_by='discount'):
    """코스트코 할인정보를 공유DB에 반영.

    items: [{상품번호, 상품명, 정상가, 할인가, 할인액, 시작일, 종료일}, ...]
    · 기존 상품 → 할인 컬럼만 갱신 (이름/원가/소분 그대로)
    · 신규 상품 → 상품번호·상품명 + 온라인가로 등록 (카탈로그 확충)
      매입원가(store_price)는 건드리지 않는다 — 영수증이 채운다.
    · 이름은 같은데 번호가 비어있던 기존 상품 → 코스트코 번호를 채운다(pno_filled)
    반환: {'updated': n, 'inserted': n, 'skipped': n, 'pno_filled': n}
    """
    if not items:
        return {'updated': 0, 'inserted': 0, 'skipped': 0, 'pno_filled': 0}
    conn = get_auth_db()
    conn.row_factory = sqlite3.Row
    _ensure_discount_cols(conn)
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    up = ins = skip = filled = 0
    for it in items:
        pno = str(it.get('상품번호') or '').strip()
        name = str(it.get('상품명') or '').strip()
        if not pno or not name:
            skip += 1
            continue
        try:
            base = int(it.get('정상가') or 0)
            sale = int(it.get('할인가') or 0)
            disc = int(it.get('할인액') or 0)
        except (TypeError, ValueError):
            skip += 1
            continue
        row = conn.execute(
            "SELECT id, product_no FROM shared_products WHERE product_no=?", (pno,)
        ).fetchone()
        keyword = name
        if not row:
            # 번호로 못 찾으면 이름으로 — match_keyword에 UNIQUE 제약이 있어 반드시 확인해야 한다.
            byname = conn.execute(
                "SELECT id, product_no FROM shared_products WHERE match_keyword=?", (name,)
            ).fetchone()
            if byname is not None:
                if not str(byname['product_no'] or '').strip():
                    # 번호가 비어있던 기존 상품 → 이번 기회에 코스트코 번호를 채운다
                    conn.execute("UPDATE shared_products SET product_no=? WHERE id=?",
                                 (pno, byname['id']))
                    row = byname
                    filled += 1
                elif str(byname['product_no']).strip() == pno:
                    row = byname
                else:
                    # 이름은 같은데 다른 상품 → 기존 행을 가로채지 않고 키워드를 구분해 신규 등록
                    keyword = f"{name} [{pno}]"
        if row:
            # 할인 컬럼만 — costco_name/unit_price/split_qty는 절대 건드리지 않는다
            conn.execute(
                """UPDATE shared_products
                   SET base_price=?, discount_price=?, discount_start=?,
                       discount_end=?, discount_updated_at=?
                   WHERE id=?""",
                (base, disc, it.get('시작일', '') or '', it.get('종료일', '') or '',
                 now, row['id'])
            )
            up += 1
        else:
            # 신규 — 온라인가로만 등록. 매장 실단가는 영수증이 채우도록 0으로 둔다.
            conn.execute(
                """INSERT INTO shared_products
                   (product_no, costco_name, match_keyword, unit_price, split_qty,
                    updated_by, updated_at, price_type, image_url,
                    store_price, online_price, store_updated_at, online_updated_at,
                    base_price, discount_price, discount_start, discount_end,
                    discount_updated_at)
                   VALUES (?,?,?,?,1,?,?,'온라인','',0,?,'',?,?,?,?,?,?)""",
                (pno, name, keyword, sale, updated_by, now, sale, now,
                 base, disc, it.get('시작일', '') or '', it.get('종료일', '') or '', now)
            )
            ins += 1
    conn.commit()
    conn.close()
    return {'updated': up, 'inserted': ins, 'skipped': skip,
            'pno_filled': filled}


def get_active_costco_discounts(on_date=None):
    """진행 중인 할인 목록. on_date(YYYY-MM-DD) 기준, 미지정 시 오늘."""
    conn = get_auth_db()
    conn.row_factory = sqlite3.Row
    _ensure_discount_cols(conn)
    d = on_date or datetime.now().strftime("%Y-%m-%d")
    rows = conn.execute(
        """SELECT product_no, costco_name, base_price, discount_price,
                  unit_price, discount_start, discount_end
           FROM shared_products
           WHERE COALESCE(discount_price,0) > 0
             AND (discount_start = '' OR discount_start <= ?)
             AND (discount_end   = '' OR discount_end   >= ?)
           ORDER BY discount_price DESC""", (d, d)
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def delete_shared_product(shared_id):
    conn = get_auth_db()
    conn.execute("DELETE FROM shared_products WHERE id=?", (shared_id,))
    conn.commit()
    conn.close()


# ── 공유 네이버↔코스트코 매핑 (auth.db/shared_naver_map) ────────
#  공유DB의 코스트코 상품번호에 "각 사용자의 네이버 상품번호"를 매칭해 누적 저장.
#  네이버번호는 판매자마다 다르므로 (username, naver_pno) 단위로 저장하되,
#  코스트코번호는 공유 → 한 명이 수동매칭하면 그 사용자의 주문은 이후 자동 해석된다.

def _ensure_shared_naver_map(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS shared_naver_map (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        costco_pno TEXT NOT NULL,
        username TEXT DEFAULT '',
        naver_pno TEXT DEFAULT '',
        naver_origin_pno TEXT DEFAULT '',
        product_name TEXT DEFAULT '',
        updated_at TEXT DEFAULT '',
        UNIQUE(username, naver_pno)
    )""")
    try:
        conn.execute("ALTER TABLE shared_naver_map ADD COLUMN source TEXT DEFAULT 'guess'")
    except Exception:
        pass
    for idx_sql in [
        "CREATE INDEX IF NOT EXISTS idx_snm_naver ON shared_naver_map(naver_pno)",
        "CREATE INDEX IF NOT EXISTS idx_snm_origin ON shared_naver_map(naver_origin_pno)",
        "CREATE INDEX IF NOT EXISTS idx_snm_costco ON shared_naver_map(costco_pno)",
    ]:
        try:
            conn.execute(idx_sql)
        except Exception:
            pass


MAP_SOURCE_RANK = {'receipt': 3, 'confirm': 2, 'guess': 1, '': 1}


def upsert_shared_naver_map(costco_pno, username, naver_pno='', naver_origin_pno='',
                            product_name='', source='guess'):
    """공유DB에 (코스트코번호 ↔ 사용자 네이버번호) 매핑 저장/갱신.

    source는 그 매핑의 근거다 — receipt(영수증 확인) > confirm(관리자 확정) >
    guess(이름 추정). **등급이 같거나 높을 때만 덮어쓴다.**
    이름이 비슷하다는 이유만으로 영수증에서 확인한 번호를 밀어내면 안 된다.
    그렇게 해서 닥터유 단백질바가 21,490원짜리 N.V 프로틴 바로 굳은 적이 있다.
    """
    costco_pno = str(costco_pno or '').strip()
    naver_pno = str(naver_pno or '').strip()
    naver_origin_pno = str(naver_origin_pno or '').strip()
    # 네이버번호가 하나도 없거나 코스트코번호가 없으면 저장 불가
    if not costco_pno or (not naver_pno and not naver_origin_pno):
        return False
    conn = get_auth_db()
    _ensure_shared_naver_map(conn)
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    _src = str(source or 'guess').strip().lower()
    if _src not in MAP_SOURCE_RANK:
        _src = 'guess'
    _rank = MAP_SOURCE_RANK[_src]
    _cur = conn.execute(
        "SELECT costco_pno, COALESCE(source,'guess') AS source FROM shared_naver_map "
        "WHERE username=? AND naver_pno=?", (str(username or ''), naver_pno)).fetchone()
    if _cur and str(_cur['costco_pno'] or '').strip() != costco_pno:
        if MAP_SOURCE_RANK.get(str(_cur['source'] or 'guess'), 1) > _rank:
            conn.close()
            return False        # 더 강한 근거가 이미 있다 — 추정이 밀어내지 못한다
    conn.execute(
        """INSERT INTO shared_naver_map
           (costco_pno, username, naver_pno, naver_origin_pno, product_name,
            updated_at, source)
           VALUES (?,?,?,?,?,?,?)
           ON CONFLICT(username, naver_pno) DO UPDATE SET
               costco_pno=excluded.costco_pno,
               naver_origin_pno=excluded.naver_origin_pno,
               product_name=excluded.product_name,
               updated_at=excluded.updated_at,
               source=excluded.source""",
        (costco_pno, str(username or ''), naver_pno, naver_origin_pno,
         str(product_name or ''), now, _src)
    )
    conn.commit()
    conn.close()
    # 매칭 캐시 무효화 (같은 프로세스 내 즉시 반영)
    try:
        import services
        services.invalidate_shared_naver_map()
    except Exception:
        pass
    return True


def collect_shared_naver_map(dry_run=False):
    """사용자 제품DB에 흩어진 (네이버번호 -> 코스트코번호)를 공유맵으로 모은다.

    코스트코 상품번호는 상품 고유값이라 모든 사용자에게 같다. 그런데 매핑이
    각자 제품DB에만 있어서, oxo가 아는 상품을 tblue는 모르는 상태였다
    (코스트코번호 확보율 18~66%로 제각각). 공유맵에 모으면 한 사람이 이은 것을
    전원이 쓴다. shared_naver_map은 만들어져 있는데 0행이었다.

    형식 검증(is_costco_pno)을 통과한 것만 넣는다 — 틀린 매핑이 퍼지면
    되돌리기 어렵다.
    반환: {'added', 'conflicts':[{naver, costco_a, costco_b, users}]}
    """
    import glob
    import os
    from db_core import DATA_DIR
    from services import is_costco_pno

    seen, conflicts, rows = {}, [], []
    for path in sorted(glob.glob(os.path.join(DATA_DIR, '*.db'))):
        u = os.path.basename(path)[:-3]
        if u == 'auth' or '.bak' in u or '.backup' in u:
            continue
        try:
            conn = sqlite3.connect('file:%s?mode=ro' % path, uri=True)
            conn.row_factory = sqlite3.Row
            rs = conn.execute(
                "SELECT product_no, naver_channel_pno, naver_origin_pno, costco_name,"
                " match_keyword FROM products"
                " WHERE TRIM(COALESCE(product_no,'')) <> ''").fetchall()
            conn.close()
        except Exception:
            continue
        for r in rs:
            cno = str(r['product_no'] or '').strip()
            if not is_costco_pno(cno):
                continue
            nv = str(r['naver_channel_pno'] or '').strip()
            og = str(r['naver_origin_pno'] or '').strip()
            if not (nv or og):
                continue
            nm = (r['costco_name'] or r['match_keyword'] or '').strip()
            key = (u, nv or og)
            prev = seen.get(key)
            if prev and prev != cno:
                conflicts.append({'naver': nv or og, 'costco_a': prev,
                                  'costco_b': cno, 'users': u})
                continue
            seen[key] = cno
            rows.append((cno, u, nv, og, nm))

    added = 0
    if not dry_run:
        for cno, u, nv, og, nm in rows:
            if upsert_shared_naver_map(cno, u, naver_pno=nv,
                                       naver_origin_pno=og, product_name=nm,
                                       source='guess'):
                added += 1
    return {'added': added if not dry_run else len(rows),
            'candidates': len(rows), 'conflicts': conflicts}


# ── 옵션별 매핑 ───────────────────────────────────────────────
#   한 네이버 상품에 **서로 다른 코스트코 상품**이 옵션으로 묶여 있는 경우가 있다
#   (부침명장 모둠전 / 동그랑땡 …). 지금까지 매핑은 상품번호 하나 → 코스트코번호
#   하나였으므로, 어느 옵션이 팔렸든 같은 번호로 잡혔다. 그러면 영수증 매칭도
#   재고 차감도 엉뚱한 상품에서 일어난다.
#
#   shared_naver_map은 UNIQUE(username, naver_pno)라 옵션을 넣을 자리가 없다.
#   기존 키를 흔들면 이미 쌓인 매핑이 위험해서 표를 따로 둔다.
def _ensure_option_map(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS naver_option_map (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username    TEXT DEFAULT '',
        naver_pno   TEXT NOT NULL,
        option_code TEXT NOT NULL,
        option_name TEXT DEFAULT '',
        costco_pno  TEXT DEFAULT '',
        product_name TEXT DEFAULT '',
        updated_by  TEXT DEFAULT '',
        updated_at  TEXT DEFAULT '',
        UNIQUE(username, naver_pno, option_code)
    )""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_nom_pno "
                 "ON naver_option_map(naver_pno, option_code)")
    conn.commit()


def get_option_map(username=''):
    """{(네이버번호, 옵션코드): 코스트코번호} — 옵션 하나가 곧 상품 하나."""
    conn = get_auth_db()
    _ensure_option_map(conn)
    try:
        sql = ("SELECT naver_pno, option_code, costco_pno, COALESCE(username,'') u "
               "FROM naver_option_map WHERE TRIM(COALESCE(costco_pno,''))<>''")
        args = []
        if username:
            sql += " AND (username=? OR COALESCE(username,'')='')"
            args.append(str(username))
        # 전역 행(username='')은 **기본값**이고, 그 사용자 행이 있으면 그쪽이
        # 이긴다. 한 키에 섞어 넣으면 읽는 순서에 따라 전역이 이겨 엉뚱한
        # 코스트코번호가 주문에 박힌다.
        out, _global = {}, {}
        for r in conn.execute(sql, args):
            _k = (str(r[0]), str(r[1]))
            if str(r[3]):
                out[_k] = str(r[2])
            else:
                _global[_k] = str(r[2])
        for _k, _v in _global.items():
            out.setdefault(_k, _v)
        return out
    except Exception:
        return {}
    finally:
        conn.close()


def list_option_map(username=''):
    """화면용 전체 행."""
    conn = get_auth_db()
    conn.row_factory = sqlite3.Row
    _ensure_option_map(conn)
    try:
        sql = "SELECT * FROM naver_option_map"
        args = []
        if username:
            sql += " WHERE username=? OR COALESCE(username,'')=''"
            args.append(str(username))
        return [dict(r) for r in conn.execute(
            sql + " ORDER BY naver_pno, option_code", args)]
    except Exception:
        return []
    finally:
        conn.close()


def upsert_option_map(rows, updated_by=''):
    """옵션 → 코스트코번호 매핑 저장. costco_pno가 비면 그 줄은 지운다.

    rows: [{username, naver_pno, option_code, option_name, costco_pno, product_name}]
    반환: {'saved': n, 'removed': n}
    """
    out = {'saved': 0, 'removed': 0}
    if not rows:
        return out
    conn = get_auth_db()
    _ensure_option_map(conn)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        for r in rows:
            _np = str(r.get('naver_pno') or '').strip()
            _oc = str(r.get('option_code') or '').strip()
            if not (_np and _oc):
                continue
            _cn = str(r.get('costco_pno') or '').strip()
            _un = str(r.get('username') or '').strip()
            if not _cn:
                cur = conn.execute(
                    "DELETE FROM naver_option_map WHERE username=? AND naver_pno=? "
                    "AND option_code=?", (_un, _np, _oc))
                out['removed'] += cur.rowcount or 0
                continue
            conn.execute("""INSERT INTO naver_option_map
                (username, naver_pno, option_code, option_name, costco_pno,
                 product_name, updated_by, updated_at)
                VALUES (?,?,?,?,?,?,?,?)
                ON CONFLICT(username, naver_pno, option_code) DO UPDATE SET
                    option_name=excluded.option_name,
                    costco_pno=excluded.costco_pno,
                    product_name=excluded.product_name,
                    updated_by=excluded.updated_by,
                    updated_at=excluded.updated_at""",
                (_un, _np, _oc, str(r.get('option_name') or ''), _cn,
                 str(r.get('product_name') or ''), str(updated_by or ''), now))
            out['saved'] += 1
        conn.commit()
    finally:
        conn.close()
    return out


def user_product_costco_no(username, *naver_nos):
    """사용자 제품DB에서 이 네이버 상품의 코스트코번호(유효한 값만). 없으면 ''."""
    from services import is_costco_pno
    _ks = [str(k or '').strip() for k in naver_nos if str(k or '').strip()]
    if not _ks or not username:
        return ''
    try:
        conn = get_user_db(username)
        try:
            for k in _ks:
                for (pno,) in conn.execute(
                        "SELECT product_no FROM products WHERE naver_channel_pno=? OR naver_origin_pno=?",
                        (k, k)):
                    pno = str(pno or '').strip()
                    if is_costco_pno(pno) and pno != k:
                        return pno
        finally:
            conn.close()
    except Exception:
        return ''
    return ''


def resolve_costco_no(username, naver_no='', naver_origin_no='', product_name='',
                      _user_prods=None, _shared_prods=None,
                      option_code='', _opt_map=None):
    """네이버번호(또는 상품명)로 코스트코 상품번호를 찾는다. 없으면 ''.

    순서: **옵션 매핑** -> 공유맵 -> 사용자 제품DB -> 공유DB 이름매칭.
    옵션이 맨 앞인 이유: 한 상품에 서로 다른 코스트코 상품이 옵션으로 묶여
    있으면, 상품번호만 보는 뒤의 단계들은 어느 옵션이든 같은 번호를 준다.
    이름매칭은 확실할 때만 쓴다 — 틀린 번호가 주문 행에 굳으면 되돌리기 어렵다.
    """
    from services import is_costco_pno, get_shared_naver_map, match_product_to_db
    _oc = str(option_code or '').strip()
    if _oc:
        _m = _opt_map if _opt_map is not None else get_option_map(username)
        for k in (str(naver_no or '').strip(), str(naver_origin_no or '').strip()):
            if not k:
                continue
            _c = str((_m or {}).get((k, _oc)) or '').strip()
            if is_costco_pno(_c):
                return _c
    # 사용자 제품DB에 적힌 번호가 먼저다 — 사람이 고친 값이다. 공유맵에는 이름으로
    #   추정한(guess) 번호가 섞여 있어, 제품DB를 고쳐도 주문에 옛 번호가 계속 찍혔다
    #   (이수진 그릭요거트 599369를 고쳤는데 새 주문에 647731).
    _own = user_product_costco_no(username, naver_no, naver_origin_no)
    if _own:
        return _own
    for k in (str(naver_no or '').strip(), str(naver_origin_no or '').strip()):
        if not k:
            continue
        try:
            cno = str(get_shared_naver_map().get(k) or '').strip()
        except Exception:
            cno = ''
        if is_costco_pno(cno):
            return cno
    try:
        p = match_product_to_db(username, product_name or '',
                                product_no=(naver_no or naver_origin_no or None),
                                _user_prods=_user_prods, _shared_prods=_shared_prods)
    except Exception:
        p = None
    cno = str((p or {}).get('product_no') or '').strip()
    return cno if is_costco_pno(cno) else ''


def get_costco_conflicts():
    """같은 네이버 상품번호에 서로 다른 코스트코번호가 붙은 건.

    코스트코 상품번호는 상품 고유값이라, 한 네이버 상품에 두 번호가 붙었다는 건
    **둘 중 하나가 틀렸다**는 뜻이다. 자동으로 고르지 않고 근거를 모아 보여준다.
    반환: [{username, naver_no, product_name, options:[{costco_no, name, price, where}]}]
    """
    import glob
    import os
    from db_core import DATA_DIR
    from services import is_costco_pno

    # 공유DB 정보 — 각 코스트코번호가 무슨 상품인지 판단 근거
    info = {}
    conn = get_auth_db()
    conn.row_factory = sqlite3.Row
    for r in conn.execute("SELECT product_no, costco_name, store_price, unit_price "
                          "FROM shared_products WHERE TRIM(COALESCE(product_no,''))<>''"):
        info[str(r['product_no']).strip()] = {
            'name': (r['costco_name'] or '').strip(),
            'price': int(r['store_price'] or r['unit_price'] or 0)}
    # 공유맵에 이미 정해진 값
    cur_map = {}
    _ensure_shared_naver_map(conn)
    for r in conn.execute("SELECT naver_pno, naver_origin_pno, costco_pno, username "
                          "FROM shared_naver_map"):
        for k in (r['naver_pno'], r['naver_origin_pno']):
            k = str(k or '').strip()
            if k:
                cur_map[(str(r['username'] or ''), k)] = str(r['costco_pno'] or '').strip()
    conn.close()

    seen = {}
    for path in sorted(glob.glob(os.path.join(DATA_DIR, '*.db'))):
        u = os.path.basename(path)[:-3]
        if u == 'auth' or '.bak' in u or '.backup' in u:
            continue
        try:
            c = sqlite3.connect('file:%s?mode=ro' % path, uri=True)
            c.row_factory = sqlite3.Row
            rs = c.execute(
                "SELECT product_no, naver_channel_pno, naver_origin_pno, costco_name,"
                " match_keyword FROM products"
                " WHERE TRIM(COALESCE(product_no,'')) <> ''").fetchall()
            c.close()
        except Exception:
            continue
        for r in rs:
            cno = str(r['product_no'] or '').strip()
            if not is_costco_pno(cno):
                continue
            nv = str(r['naver_channel_pno'] or '').strip() or str(r['naver_origin_pno'] or '').strip()
            if not nv:
                continue
            nm = (r['costco_name'] or r['match_keyword'] or '').strip()
            e = seen.setdefault((u, nv), {'names': set(), 'nos': {}})
            e['names'].add(nm)
            e['nos'].setdefault(cno, set()).add(nm)

    out = []
    for (u, nv), e in seen.items():
        if len(e['nos']) < 2:
            continue
        chosen = cur_map.get((u, nv), '')
        out.append({
            'username': u, 'naver_no': nv,
            'product_name': sorted(e['names'], key=len, reverse=True)[0] if e['names'] else '',
            'chosen': chosen,
            'options': [{
                'costco_no': cno,
                'name': (info.get(cno, {}).get('name')
                         or (sorted(nms, key=len, reverse=True)[0] if nms else '')),
                'price': int(info.get(cno, {}).get('price') or 0),
                'in_shared': cno in info,
            } for cno, nms in sorted(e['nos'].items())],
        })
    out.sort(key=lambda x: (x['username'], x['naver_no']))
    return out


def resolve_costco_conflict(username, naver_no, costco_no, product_name=''):
    """충돌을 관리자가 고른 값으로 확정한다 — 공유맵과 사용자 제품DB를 함께 맞춘다."""
    from services import is_costco_pno
    _nv = str(naver_no or '').strip()
    _cno = str(costco_no or '').strip()
    if not (username and _nv and is_costco_pno(_cno)):
        return False
    upsert_shared_naver_map(_cno, username, naver_pno=_nv, product_name=product_name,
                            source='confirm')
    try:
        conn = get_user_db(username)
        conn.execute(
            "UPDATE products SET product_no=? "
            "WHERE TRIM(COALESCE(naver_channel_pno,''))=? "
            "   OR TRIM(COALESCE(naver_origin_pno,''))=?",
            (_cno, _nv, _nv))
        conn.commit()
        conn.close()
    except Exception:
        pass
    return True


def clear_costco_mapping(username, naver_no):
    """그 네이버 상품의 코스트코번호 매핑을 지운다.

    후보가 둘 다 틀린 경우가 있다(베이비벨 치즈에 프로틴 바 두 개가 붙어 있었다).
    틀린 번호를 남겨 두면 그 단가로 계속 청구되므로, 맞는 게 없으면 비우는 것이
    맞다. 영수증을 등록하면 올바른 번호로 채워진다.
    """
    _nv = str(naver_no or '').strip()
    if not (username and _nv):
        return False
    conn = get_auth_db()
    _ensure_shared_naver_map(conn)
    conn.execute("DELETE FROM shared_naver_map WHERE username=? AND "
                 "(TRIM(COALESCE(naver_pno,''))=? OR TRIM(COALESCE(naver_origin_pno,''))=?)",
                 (username, _nv, _nv))
    conn.commit()
    conn.close()
    try:
        c = get_user_db(username)
        c.execute("UPDATE products SET product_no='' "
                  "WHERE TRIM(COALESCE(naver_channel_pno,''))=? "
                  "   OR TRIM(COALESCE(naver_origin_pno,''))=?", (_nv, _nv))
        c.commit()
        c.close()
    except Exception:
        pass
    try:
        from services import _SHARED_NAVER_MAP
        _SHARED_NAVER_MAP['v'] = None
    except Exception:
        pass
    return True


def get_shared_naver_map_rows():
    """공유 네이버↔코스트코 매핑 전체 행 조회 (관리/표시용)."""
    conn = get_auth_db()
    conn.row_factory = sqlite3.Row
    _ensure_shared_naver_map(conn)
    rows = conn.execute(
        "SELECT * FROM shared_naver_map ORDER BY costco_pno, username"
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_shared_naver_costco_map():
    """{네이버번호(channel/origin): 코스트코번호} 통합 맵 (전체 사용자 누적)."""
    conn = get_auth_db()
    _ensure_shared_naver_map(conn)
    rows = conn.execute(
        "SELECT costco_pno, naver_pno, naver_origin_pno FROM shared_naver_map"
    ).fetchall()
    conn.close()
    out = {}
    for cp, npno, org in rows:
        cp = str(cp or '').strip()
        if not cp:
            continue
        if npno and str(npno).strip():
            out[str(npno).strip()] = cp
        if org and str(org).strip():
            out.setdefault(str(org).strip(), cp)
    return out


def get_product_detail(shared_id):
    conn = get_auth_db()
    conn.row_factory = sqlite3.Row
    row = conn.execute(
        "SELECT extra_images, detail_html FROM shared_products WHERE id=?", (shared_id,)
    ).fetchone()
    conn.close()
    if row:
        return row['extra_images'] or '', row['detail_html'] or ''
    return '', ''


# ── 개인 DB 초기화 ──────────────────────────────────────

def init_user_db(username):
    conn = get_user_db(username)
    c = conn.cursor()
    c.execute("""CREATE TABLE IF NOT EXISTS products (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        product_no TEXT DEFAULT '',
        store_product_name TEXT DEFAULT '',
        costco_name TEXT DEFAULT '',
        match_keyword TEXT NOT NULL UNIQUE,
        unit_price INTEGER NOT NULL,
        split_qty INTEGER DEFAULT 1,
        shipping_fee INTEGER DEFAULT 0,
        sale_price INTEGER DEFAULT 0,
        updated_at TEXT NOT NULL
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS order_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        order_no TEXT UNIQUE,
        order_group_no TEXT DEFAULT '',
        order_date TEXT,
        recipient TEXT DEFAULT '',
        buyer TEXT DEFAULT '',
        product_name TEXT DEFAULT '',
        product_no TEXT DEFAULT '',
        option_info TEXT DEFAULT '',
        qty INTEGER DEFAULT 1,
        unit_price INTEGER DEFAULT 0,
        order_amount INTEGER DEFAULT 0,
        shipping_fee INTEGER DEFAULT 0,
        settlement INTEGER DEFAULT 0,
        status TEXT DEFAULT '',
        tracking_no TEXT DEFAULT '',
        courier TEXT DEFAULT '',
        cost_price INTEGER DEFAULT 0,
        profit INTEGER DEFAULT 0,
        created_at TEXT,
        raw_json TEXT DEFAULT ''
    )""")
    try:
        c.execute("ALTER TABLE order_history ADD COLUMN raw_json TEXT DEFAULT ''")
    except Exception:
        pass
    c.execute("""CREATE TABLE IF NOT EXISTS settings (
        key TEXT PRIMARY KEY, value TEXT NOT NULL
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS daily_orders (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        order_date TEXT NOT NULL, recipient TEXT, product_name TEXT,
        product_no TEXT DEFAULT '',
        option_info TEXT, qty INTEGER DEFAULT 1,
        order_amount INTEGER DEFAULT 0, shipping_fee INTEGER DEFAULT 0,
        extra_shipping INTEGER DEFAULT 0, settlement INTEGER DEFAULT 0,
        cost_price INTEGER DEFAULT 0, delivery_cost INTEGER DEFAULT 0,
        box_cost INTEGER DEFAULT 0, profit INTEGER DEFAULT 0,
        matched INTEGER DEFAULT 0, created_at TEXT NOT NULL
    )""")
    default_settings = [
        ('shipping_cost', '2000'), ('box_cost', '300'), ('excel_password', ''),
        ('api_client_id', ''), ('api_client_secret', ''),
        ('kakao_api_key', ''), ('kakao_access_token', ''), ('kakao_refresh_token', ''),
        ('cj_api_id', ''), ('cj_api_pw', ''), ('cj_account_no', ''),
        ('default_courier', 'CJGLS'), ('target_margin', '10'),
        ('max_increase_pct', '20'),
        ('auto_shopping_enabled', '0'), ('auto_shopping_time', '09:00'),
        ('auto_shipping_enabled', '0'), ('auto_shipping_time', '14:00'),
    ]
    for k, v in default_settings:
        c.execute("INSERT OR IGNORE INTO settings VALUES (?,?)", (k, v))
    c.execute("""CREATE TABLE IF NOT EXISTS price_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        product_name TEXT, origin_product_no TEXT,
        old_price INTEGER, new_price INTEGER,
        cost_price INTEGER, reason TEXT,
        status TEXT DEFAULT 'applied',
        created_at TEXT NOT NULL
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS price_change_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        costco_name TEXT, old_cost INTEGER, new_cost INTEGER,
        diff INTEGER, diff_pct REAL, product_no TEXT DEFAULT '',
        shipping_fee INTEGER DEFAULT 0, notified INTEGER DEFAULT 0,
        naver_updated INTEGER DEFAULT 0, created_at TEXT NOT NULL
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS receipt_items (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        receipt_date TEXT NOT NULL,
        product_no TEXT DEFAULT '',
        product_name TEXT NOT NULL,
        qty INTEGER DEFAULT 1,
        unit_price INTEGER DEFAULT 0,
        created_at TEXT NOT NULL,
        UNIQUE(receipt_date, product_no, product_name)
    )""")
    c.execute("CREATE INDEX IF NOT EXISTS idx_receipt_items_date ON receipt_items(receipt_date)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_receipt_items_pno ON receipt_items(product_no)")
    for col_sql in [
        "ALTER TABLE products ADD COLUMN product_no TEXT DEFAULT ''",
        "ALTER TABLE daily_orders ADD COLUMN product_no TEXT DEFAULT ''",
        "ALTER TABLE products ADD COLUMN split_qty INTEGER DEFAULT 1",
        "ALTER TABLE products ADD COLUMN shipping_fee INTEGER DEFAULT 0",
        "ALTER TABLE products ADD COLUMN sale_price INTEGER DEFAULT 0",
        "ALTER TABLE products ADD COLUMN status TEXT DEFAULT 'SALE'",
        "ALTER TABLE products ADD COLUMN from_naver INTEGER DEFAULT 0",
        "ALTER TABLE products ADD COLUMN naver_origin_pno TEXT DEFAULT ''",
    ]:
        try:
            c.execute(col_sql)
        except Exception:
            pass
    # profit_settlements + settlement_overrides 테이블
    try:
        from db_profit_calc import _ensure_tables as _pf_ensure
        _pf_ensure(conn)
    except Exception:
        pass
    conn.commit()
    conn.close()


# ── 설정 ────────────────────────────────────────────────

def _no_settings_table(e):
    """사용자 DB에 settings 표가 없다 — 방금 삭제된(보관 폴더로 옮겨진) 사용자다.

    여러 명을 한꺼번에 지우는 사이 다른 화면 실행이 옛 사용자 목록으로 그 사람
    설정을 읽으면, 연결이 빈 DB 파일을 새로 만들고 'no such table'로 화면이
    통째로 죽었다(10/15). 없는 사람의 설정은 빈 값으로 본다.
    """
    return "no such table" in str(e).lower()


def get_all_settings(username):
    conn = get_user_db(username)
    try:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
    except sqlite3.OperationalError as e:
        if not _no_settings_table(e):
            raise
        rows = []
    finally:
        conn.close()
    return {r['key']: r['value'] for r in rows}


def get_setting(username, key):
    conn = get_user_db(username)
    try:
        row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    except sqlite3.OperationalError as e:
        if not _no_settings_table(e):
            raise
        row = None
    finally:
        conn.close()
    return row['value'] if row else ''


def set_setting(username, key, value):
    conn = get_user_db(username)
    conn.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (key, str(value)))
    conn.commit()
    conn.close()


# ── 개인 제품 ──────────────────────────────────────────

def _ensure_products_columns(conn):
    for col_sql in [
        "ALTER TABLE products ADD COLUMN product_no TEXT DEFAULT ''",
        "ALTER TABLE products ADD COLUMN split_qty INTEGER DEFAULT 1",
        "ALTER TABLE products ADD COLUMN shipping_fee INTEGER DEFAULT 0",
        "ALTER TABLE products ADD COLUMN sale_price INTEGER DEFAULT 0",
        "ALTER TABLE products ADD COLUMN status TEXT DEFAULT 'SALE'",
        "ALTER TABLE products ADD COLUMN from_naver INTEGER DEFAULT 0",
        "ALTER TABLE products ADD COLUMN naver_origin_pno TEXT DEFAULT ''",
        # 채널상품번호 — SmartStore 관리자 화면에 보이는 상품번호 (originProductNo와 다름)
        "ALTER TABLE products ADD COLUMN naver_channel_pno TEXT DEFAULT ''",
        "ALTER TABLE products ADD COLUMN category TEXT DEFAULT ''",
        "ALTER TABLE products ADD COLUMN linked_shared_id INTEGER DEFAULT NULL",
        # 코스트코 번호 분리: product_no를 비우는 대신 원본은 여기에 보존 (표시·매장 식별용)
        "ALTER TABLE products ADD COLUMN costco_no_display TEXT DEFAULT ''",
        # 가격등록일자: 매입가(unit_price)가 실제로 바뀐 시점만 기록 (updated_at은 모든 수정에 갱신)
        "ALTER TABLE products ADD COLUMN price_updated_at TEXT DEFAULT ''",
        # 옵션번호: 같은 네이버 상품번호라도 옵션별 매입가가 다를 때 옵션조합 고유번호(optionCode)로 구분
        "ALTER TABLE products ADD COLUMN naver_option_code TEXT DEFAULT ''",
        # 묶음배수: 상품명의 "x N개"가 상품마다 뜻이 달라(내용물 설명 vs 진짜 묶음) 명시 지정이 필요.
        #   0 = 미지정 → 상품명에서 추출 (기존 동작 유지)
        #   1 = 내용물 설명 → 곱하지 않음 (예: 신라면 120g x 30개 = 30개들이 1박스)
        #   N = 코스트코 물건 N개를 묶어 보냄 → N배
        # services.resolve_pack_factor()가 유일한 해석 지점.
        "ALTER TABLE products ADD COLUMN pack_multiplier INTEGER DEFAULT 0",
        # 판매자 상품코드 동기화 기록 — 네이버에 밀어넣은 코스트코 번호와 시각.
        #   같은 번호를 다시 밀지 않기 위한 멱등 키. 값이 바뀌면 다시 밀어야 한다.
        "ALTER TABLE products ADD COLUMN seller_code_synced TEXT DEFAULT ''",
        "ALTER TABLE products ADD COLUMN seller_code_synced_at TEXT DEFAULT ''",
    ]:
        try:
            conn.execute(col_sql)
        except Exception:
            pass
    for idx_sql in [
        "CREATE INDEX IF NOT EXISTS idx_products_product_no ON products(product_no)",
        "CREATE INDEX IF NOT EXISTS idx_products_naver_origin ON products(naver_origin_pno)",
        "CREATE INDEX IF NOT EXISTS idx_products_naver_channel ON products(naver_channel_pno)",
        "CREATE INDEX IF NOT EXISTS idx_products_from_naver ON products(from_naver)",
        "CREATE INDEX IF NOT EXISTS idx_products_status ON products(status)",
    ]:
        try:
            conn.execute(idx_sql)
        except Exception:
            pass
    conn.commit()


@_run_memo
def get_all_products(username):
    conn = get_user_db(username)
    _ensure_products_columns(conn)
    rows = conn.execute("SELECT * FROM products ORDER BY costco_name").fetchall()
    conn.close()
    return [dict(r) for r in rows]


def delete_user_products_by_ids(username, ids):
    """사용자 DB의 products에서 id 목록을 삭제. 반환: 삭제된 행 수."""
    _ids = [int(i) for i in (ids or []) if str(i).strip()]
    if not _ids:
        return 0
    conn = get_user_db(username)
    _ensure_products_columns(conn)
    _ph = ",".join("?" * len(_ids))
    cur = conn.execute(f"DELETE FROM products WHERE id IN ({_ph})", _ids)
    conn.commit()
    n = cur.rowcount
    conn.close()
    return n


def link_naver_to_shared(username: str, user_product_id: int, shared_id: int):
    conn_auth = get_auth_db()
    sp_row = conn_auth.execute(
        "SELECT product_no FROM shared_products WHERE id=?", (shared_id,)
    ).fetchone()
    conn_auth.close()
    costco_pno = (sp_row[0] or '').strip() if sp_row else ''

    conn = get_user_db(username)
    _ensure_products_columns(conn)
    # 사용자 네이버번호 조회 — 공유DB 매핑에 함께 저장하기 위함
    _up = conn.execute(
        "SELECT naver_channel_pno, naver_origin_pno, costco_name FROM products WHERE id=?",
        (user_product_id,)
    ).fetchone()
    conn.execute(
        "UPDATE products SET linked_shared_id=?, product_no=? WHERE id=?",
        (shared_id, costco_pno, user_product_id)
    )
    conn.commit()
    conn.close()

    # 공유DB에 (코스트코번호 ↔ 이 사용자 네이버번호) 매핑 누적 저장
    if costco_pno and _up:
        try:
            upsert_shared_naver_map(
                costco_pno, username,
                naver_pno=str(_up['naver_channel_pno'] or ''),
                naver_origin_pno=str(_up['naver_origin_pno'] or ''),
                product_name=str(_up['costco_name'] or ''),
                source='confirm'
            )
        except Exception:
            pass


def unlink_naver_from_shared(username: str, user_product_id: int):
    conn = get_user_db(username)
    _ensure_products_columns(conn)
    conn.execute("UPDATE products SET linked_shared_id=NULL WHERE id=?", (user_product_id,))
    conn.commit()
    conn.close()


def set_naver_origin_pno(username: str, user_product_id: int, origin_pno: str):
    """가격수정 성공 시 변환된 originProductNo를 영구 저장 (다음부터 변환 생략)."""
    if not user_product_id or not origin_pno:
        return False
    conn = get_user_db(username)
    _ensure_products_columns(conn)
    conn.execute("UPDATE products SET naver_origin_pno=? WHERE id=?",
                 (str(origin_pno), user_product_id))
    conn.commit()
    conn.close()
    return True


def bulk_update_category(username: str, id_category_map: dict):
    if not id_category_map:
        return 0
    conn = get_user_db(username)
    _ensure_products_columns(conn)
    updated = 0
    for pid, cat in id_category_map.items():
        conn.execute("UPDATE products SET category=? WHERE id=?", (cat, pid))
        updated += 1
    conn.commit()
    conn.close()
    return updated


def set_pack_multiplier(username, product_id, value):
    """묶음배수 지정. 0=미지정(상품명에서 추출), 1=내용물 설명, N=N개 묶음."""
    conn = get_user_db(username)
    _ensure_products_columns(conn)
    conn.execute("UPDATE products SET pack_multiplier=?, updated_at=? WHERE id=?",
                 (max(0, min(50, int(value or 0))),
                  datetime.now().strftime("%Y-%m-%d %H:%M"), int(product_id)))
    conn.commit()
    conn.close()
    return True


def get_pack_ambiguous_products(username, only_unset=True):
    """상품명에 "x N개"가 있는데 묶음배수가 미지정인 상품 — 분류가 필요한 목록.

    소분수가 2 이상이면 (단가//소분수) x 배수가 서로 상쇄되어 지금도 값이 맞는다.
    실제로 위험한 건 소분수가 1인데 "x N개"가 붙은 상품이다.
    """
    import re as _re
    conn = get_user_db(username)
    _ensure_products_columns(conn)
    sql = ("SELECT id, product_no, store_product_name, costco_name, unit_price, "
           "split_qty, sale_price, COALESCE(pack_multiplier,0) AS pack_multiplier "
           "FROM products WHERE (store_product_name LIKE '%x %개%' "
           "OR costco_name LIKE '%x %개%')")
    if only_unset:
        sql += " AND COALESCE(pack_multiplier,0)=0"
    sql += " ORDER BY unit_price DESC"
    rows = [dict(r) for r in conn.execute(sql).fetchall()]
    conn.close()
    out = []
    for r in rows:
        name = r['store_product_name'] or r['costco_name'] or ''
        m = _re.search(r'x\s*(\d+)\s*개', name, _re.IGNORECASE)
        if not m:
            continue
        n = int(m.group(1))
        r['name_factor'] = n                       # 상품명이 말하는 숫자
        r['applied'] = n if 1 < n <= 50 else 1     # 현재 실제로 적용 중인 배수(클램프 포함)
        sq = max(1, int(r['split_qty'] or 1))
        # 소분수 > 1 이면 //sq 로 상쇄 → 현재도 정상. 소분수 1 + 배수 적용 = 위험.
        r['risky'] = (sq == 1 and r['applied'] > 1)
        out.append(r)
    return out


def upsert_user_private(username, match_keyword, costco_name,
                        sale_price=None, shipping_fee=None, naver_product_no=None,
                        status=None, from_naver=None, naver_origin_pno=None,
                        split_qty=None, category=None):
    conn = get_user_db(username)
    _ensure_products_columns(conn)
    now = datetime.now().strftime("%Y-%m-%d %H:%M")

    existing = None
    if naver_origin_pno:
        existing = conn.execute(
            "SELECT id, match_keyword, sale_price, shipping_fee, product_no, status, from_naver, "
            "naver_origin_pno, naver_channel_pno, split_qty, category "
            "FROM products WHERE naver_origin_pno=? AND naver_origin_pno != ''",
            (naver_origin_pno,)
        ).fetchone()
    if not existing:
        existing = conn.execute(
            "SELECT id, match_keyword, sale_price, shipping_fee, product_no, status, from_naver, "
            "naver_origin_pno, naver_channel_pno, split_qty, category "
            "FROM products WHERE match_keyword=?",
            (match_keyword,)
        ).fetchone()

    if existing:
        sale = sale_price   if sale_price   is not None else (existing['sale_price'] or 0)
        fee  = shipping_fee if shipping_fee is not None else (existing['shipping_fee'] or 0)
        # ⚠️ 의미 정정: naver_product_no 파라미터는 채널상품번호 (SmartStore 화면 번호)
        # product_no 컬럼(코스트코 번호) 은 절대 덮어쓰지 않음 — 별도 보존
        ch   = naver_product_no if naver_product_no is not None else (existing['naver_channel_pno'] or '')
        st   = status if status is not None else (existing['status'] or 'SALE')
        fn   = int(from_naver) if from_naver is not None else int(existing['from_naver'] or 0)
        op   = naver_origin_pno if naver_origin_pno is not None else (existing['naver_origin_pno'] or '')
        sq   = max(1, int(split_qty)) if split_qty is not None else int(existing['split_qty'] or 1)
        cat  = category if category is not None else (existing['category'] or '')
        kw_to_use = match_keyword
        try:
            other = conn.execute(
                "SELECT id FROM products WHERE match_keyword=? AND id<>?",
                (match_keyword, existing['id'])
            ).fetchone()
            if other:
                kw_to_use = existing['match_keyword'] or match_keyword
        except Exception:
            kw_to_use = existing['match_keyword'] or match_keyword
        conn.execute(
            "UPDATE products SET match_keyword=?, costco_name=?, store_product_name=?, "
            "sale_price=?, shipping_fee=?, split_qty=?, status=?, from_naver=?, "
            "naver_origin_pno=?, naver_channel_pno=?, category=?, updated_at=? WHERE id=?",
            (kw_to_use, costco_name, costco_name, sale, fee, sq, st, fn, op, ch, cat, now, existing['id'])
        )
    else:
        sale = sale_price or 0
        fee  = shipping_fee or 0
        ch   = naver_product_no or ''   # channelProductNo
        st   = status or 'SALE'
        fn   = int(from_naver) if from_naver is not None else 0
        op   = naver_origin_pno or ''
        sq   = max(1, int(split_qty)) if split_qty is not None else 1
        cat  = category or ''
        conn.execute("""INSERT INTO products
                        (product_no, store_product_name, costco_name, match_keyword,
                         unit_price, split_qty, sale_price, shipping_fee, status, from_naver,
                         naver_origin_pno, naver_channel_pno, category, updated_at)
                        VALUES ('', ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                     (costco_name, costco_name, match_keyword, sq, sale, fee, st, fn, op, ch, cat, now))
    conn.commit()
    conn.close()


def get_all_products_merged(username):
    shared = get_shared_products()
    user_prods = get_all_products(username)
    user_by_pno    = {str(p.get('product_no') or '').strip(): p for p in user_prods
                      if str(p.get('product_no') or '').strip()}
    user_by_kw     = {p['match_keyword']: p for p in user_prods}
    user_by_linked = {str(p['linked_shared_id']): p for p in user_prods
                      if p.get('linked_shared_id') is not None}
    matched_user_ids = set()
    merged = []
    for sp in shared:
        kw = sp['match_keyword']
        sp_pno = str(sp.get('product_no') or '').strip()
        up = user_by_pno.get(sp_pno) if sp_pno else None
        if up is None:
            up = user_by_kw.get(kw, {})
        if not up:
            up = user_by_linked.get(str(sp['id']), {})
        if up and up.get('id'):
            matched_user_ids.add(up['id'])
        from_naver = int(up.get('from_naver') or 0) if up else 0
        if from_naver and up.get('costco_name'):
            display_costco_name = up['costco_name']
            naver_name = up['costco_name']
        else:
            display_costco_name = sp['costco_name']
            naver_name = up.get('costco_name', '') if (up and from_naver) else ''
        merged.append({
            'shared_id': sp['id'],
            'product_no': sp.get('product_no', ''),
            'costco_name': display_costco_name,
            'naver_name': naver_name,
            'match_keyword': kw,
            'unit_price': sp['unit_price'],
            'store_price':  int(sp.get('store_price') or 0),
            'online_price': int(sp.get('online_price') or 0),
            'store_updated_at':  sp.get('store_updated_at') or '',
            'online_updated_at': sp.get('online_updated_at') or '',
            # 소분 여부는 판매자마다 다르다(같은 팩을 누구는 통째로, 누구는 낱개로 판다).
            #   개인DB 값이 있으면 그게 우선 — 공유값만 읽으면 가격DB에서 소분을 켜도
            #   저장은 개인DB로 가고 화면은 공유값(1)을 다시 보여줘 설정이 안 먹는다.
            'split_qty': int((up or {}).get('split_qty') or 0) or int(sp.get('split_qty', 1) or 1),
            'price_type': sp.get('price_type') or '매장',
            'image_url': sp.get('image_url', ''),
            'local_image': sp.get('local_image', ''),
            'category': sp.get('category', ''),
            'naver_category_id': sp.get('naver_category_id', '') or '',
            'extra_images': sp.get('extra_images', '') or '',
            'has_detail': bool(sp.get('detail_html', '')),
            'shared_updated_by': sp.get('updated_by', ''),
            'shared_updated_at': sp.get('updated_at', ''),
            'naver_product_no': (up.get('naver_channel_pno') or up.get('naver_origin_pno') or up.get('product_no', '')) if up else '',
            'naver_channel_pno': up.get('naver_channel_pno', '') if up else '',
            'naver_origin_pno': up.get('naver_origin_pno', '') if up else '',
            'sale_price': int(up.get('sale_price', 0) or 0),
            'shipping_fee': int(up.get('shipping_fee', 0) or 0),
            'status': up.get('status') or 'SALE',
            'from_naver': from_naver,
            'private_id': up.get('id'),
            'linked_shared_id': up.get('linked_shared_id') if up else None,
        })
    for up in user_prods:
        if up['id'] in matched_user_ids:
            continue
        from_naver = int(up.get('from_naver') or 0)
        naver_name = up['costco_name'] if from_naver else ''
        merged.append({
            'shared_id': None,
            'product_no': up.get('product_no', ''),
            'costco_name': up['costco_name'],
            'naver_name': naver_name,
            'match_keyword': up['match_keyword'],
            'unit_price': int(up.get('unit_price', 0) or 0),
            'store_price':  0,
            'online_price': 0,
            'store_updated_at':  '',
            'online_updated_at': '',
            'split_qty': int(up.get('split_qty', 1) or 1),
            'price_type': '매장',
            'image_url': '',
            'local_image': '',
            'category': up.get('category', ''),
            'naver_category_id': up.get('naver_category_id', '') or '',
            'extra_images': '',
            'has_detail': False,
            'shared_updated_by': '',
            'shared_updated_at': '',
            'naver_product_no': up.get('naver_channel_pno') or up.get('naver_origin_pno') or up.get('product_no', ''),
            'naver_channel_pno': up.get('naver_channel_pno', ''),
            'naver_origin_pno': up.get('naver_origin_pno', ''),
            'sale_price': int(up.get('sale_price', 0) or 0),
            'shipping_fee': int(up.get('shipping_fee', 0) or 0),
            'status': up.get('status') or 'SALE',
            'from_naver': from_naver,
            'private_id': up.get('id'),
            'linked_shared_id': up.get('linked_shared_id'),
        })
    return merged


def _contribute_shared_from_user(product_no, costco_name, keyword, price, split_qty=1,
                                 username='', manual=False):
    """방법 A(크라우드 누적): 사용자가 코스트코번호+구입가를 직접 저장하면 공유DB에 기여.
    - manual=False(자동 크롤링/영수증): 공유값이 비어있을 때만 채움(기존 공유값 보호).
    - manual=True(사용자 직접 수정): 공유값을 덮어씀. 매칭이 공유단가를 우선하므로,
      덮어쓰지 않으면 저장한 단가가 매칭 때 공유 옛값으로 원복됨(원복 버그 해결)."""
    if not product_no or int(price or 0) <= 0:
        return False
    conn = get_auth_db()
    conn.row_factory = sqlite3.Row
    row = conn.execute(
        "SELECT id, unit_price, store_price, updated_by FROM shared_products WHERE product_no=?",
        (str(product_no),)).fetchone()
    conn.close()
    if (not manual) and row and int(row['unit_price'] or 0) > 0:
        return False  # 자동 기여는 기존 공유값 보호(다른 판매자 값 유지)
    # 관리자 영수증 실단가는 최종권위 — 일반 사용자 수동 저장이 덮어쓰지 못하게 보호.
    #   admin이 심은 store_price가 있으면, admin 본인(username=='admin')만 재갱신 가능.
    if (manual and row and int(row['store_price'] or 0) > 0
            and (row['updated_by'] or '') == 'admin' and username != 'admin'):
        return False
    _upsert_shared_internal(costco_name or keyword, keyword or costco_name,
                            store_price=int(price), product_no=str(product_no),
                            split_qty=split_qty, updated_by=f'user:{username}'[:40])
    return True


def price_db_focus(username):
    """가격DB 기본 목록에 낼 상품의 근거 — (주문이 있었던 네이버번호들, 실제로 산 코스트코번호들).

    공용 가격표의 92%는 온라인몰에서 긁어 온 카탈로그이고, 사용자 제품표의 대부분은
    한 번도 주문이 없던 네이버 등록 상품이다. 원가·정산에 쓰이는 것은 '팔린 것'과 '산 것'뿐이다.
    """
    ordered, bought = set(), set()
    try:
        conn = get_user_db(username)
        try:
            ordered = {str(r[0]).strip() for r in conn.execute(
                "SELECT DISTINCT product_no FROM order_history WHERE TRIM(COALESCE(product_no,''))<>''")}
        finally:
            conn.close()
    except Exception:
        pass
    try:
        a = get_auth_db()
        try:
            bought = {str(r[0]).strip() for r in a.execute(
                "SELECT DISTINCT product_no FROM receipt_items WHERE TRIM(COALESCE(product_no,''))<>''")}
        finally:
            a.close()
    except Exception:
        pass
    return ordered, bought


def suggest_costco_links(username):
    """코스트코번호가 빈 내 상품 중 **정산 이력으로 번호가 하나로 정해지는 것** — 연결 제안.

    영수증 정산은 주문마다 '네이버번호 → 코스트코번호'를 실제 영수증으로 확인한 기록이다
    (settle_item, 영수증·재고 출고분). 후보가 둘 이상이면 내지 않는다(사람이 정할 일).
    반환: [{naver_no, name, costco_no, costco_name, times}]
    """
    hist = {}
    try:
        a = get_auth_db()
        try:
            for r in a.execute(
                    "SELECT naver_no, product_no, product_name FROM settle_item WHERE username=? "
                    "AND source IN ('receipt','stock') AND TRIM(COALESCE(naver_no,''))<>'' "
                    "AND TRIM(COALESCE(product_no,''))<>''", (str(username),)):
                d = hist.setdefault(str(r[0]).strip(), {})
                d[str(r[1]).strip()] = d.get(str(r[1]).strip(), 0) + 1
        finally:
            a.close()
    except Exception:
        return []
    try:
        from services import is_costco_pno
    except Exception:
        is_costco_pno = lambda x: True  # noqa: E731
    names = {str(s.get('product_no') or '').strip(): s.get('costco_name') or ''
             for s in (get_shared_products() or [])}
    out = []
    for p in get_all_products(username):
        _pn = str(p.get('product_no') or '').strip()
        _ch = str(p.get('naver_channel_pno') or '').strip()
        _or = str(p.get('naver_origin_pno') or '').strip()
        if _pn and _pn not in (_ch, _or) and is_costco_pno(_pn):
            continue                      # 이미 코스트코번호가 있다
        cand = {}
        for k in {_ch, _or} - {''}:
            for c, n in (hist.get(k) or {}).items():
                cand[c] = cand.get(c, 0) + n
        if len(cand) != 1:
            continue
        (c, n), = cand.items()
        out.append({'naver_no': _ch or _or, 'name': str(p.get('costco_name') or ''),
                    'costco_no': c, 'costco_name': names.get(c, ''), 'times': n})
    return out


def _settle_history_numbers(username):
    """정산 이력: 네이버번호 → {코스트코번호: 횟수} (영수증·재고 출고로 확인된 것)."""
    hist = {}
    try:
        a = get_auth_db()
        try:
            for r in a.execute(
                    "SELECT naver_no, product_no FROM settle_item WHERE username=? "
                    "AND source IN ('receipt','stock') AND TRIM(COALESCE(naver_no,''))<>'' "
                    "AND TRIM(COALESCE(product_no,''))<>''", (str(username),)):
                d = hist.setdefault(str(r[0]).strip(), {})
                d[str(r[1]).strip()] = d.get(str(r[1]).strip(), 0) + 1
        finally:
            a.close()
    except Exception:
        pass
    return hist


def audit_costco_numbers(username, name_match=True):
    """내 상품DB 코스트코번호 점검 — ① 번호가 빈 상품 ② 번호가 다른 상품 것 같은 상품.

    번호 의심: 상품명이 그 번호의 공유DB 상품명과 전혀 다르고(점수 0.1 미만),
      같은 번호를 단 내 다른 상품은 이름이 맞거나 / 정산 이력·이름으로 다른 번호가 나오거나 /
      영수증 영문 이름을 한글로 바꿀 수 있는 품목(BLUEBERRIES→블루베리)일 때.
      (12/17 김미진 그릭요거트에 블루베리 722573, 고영부 길리안에 메르시 633320 — 네이버
       상품을 복사·재활용하며 옛 번호가 남았다)
    추천 번호: 정산 이력에서 하나로 정해지는 번호 > 공유DB 이름 일치(엄격 기준).
    반환: [{id, naver_no, origin_no, name, cur, cur_name, kind, sug, sug_name, sug_src, sure}]
      kind: 'missing' | 'suspect',  sure: 추천을 그대로 넣어도 될 만큼 확실한가
    """
    import re as _re
    from services import (is_costco_pno, name_score, RECEIPT_EN_KO, ko_alias, is_pallet_name,
                          _combined_match_score, NAME_MATCH_MIN_COMBINED)
    shared = get_shared_products() or []
    # 이름 추천은 공유DB 전체를 매번 훑으면 상품 수백 개 × 수천 개라 몇 분 걸린다 —
    #   낱말이 하나라도 겹치는 공유 상품만 후보로 넘긴다(너무 흔한 낱말은 빼고)
    def _toks(t):
        return set(_re.findall(r'[가-힣]{2,}|[A-Za-z]{3,}', str(t or '').lower()))
    _inv = {}
    for _i, sp in enumerate(shared):
        _tk = set()
        for f in (sp.get('costco_name'), sp.get('match_keyword')):
            _tk |= _toks(f) | _toks(ko_alias(str(f or '')))
        for w in _tk:
            _inv.setdefault(w, []).append(_i)
    _common = {w for w, l in _inv.items() if len(l) > max(60, len(shared) // 20)}

    def _cands(name):
        ix = set()
        for w in (_toks(name) | _toks(ko_alias(name))) - _common:
            ix.update(_inv.get(w, ()))
        return [shared[i] for i in sorted(ix)]
    ref = {}
    for sp in shared:
        _pn = str(sp.get('product_no') or '').strip()
        if _pn:
            ref.setdefault(_pn, []).extend(
                [x for x in (sp.get('costco_name'), sp.get('match_keyword')) if x])
    hist = _settle_history_numbers(username)
    prods = get_all_products(username)

    def _nm(p):
        return str(p.get('store_product_name') or p.get('costco_name') or p.get('match_keyword') or '')

    def _cur(p):
        _pn = str(p.get('product_no') or '').strip()
        _ch = str(p.get('naver_channel_pno') or '').strip()
        _or = str(p.get('naver_origin_pno') or '').strip()
        return _pn if (_pn and _pn not in (_ch, _or) and is_costco_pno(_pn)) else ''

    def _score(name, cno):
        return max([name_score(name, r)[0] for r in ref.get(cno, [])] or [0.0])

    by_no = {}
    for p in prods:
        c = _cur(p)
        if c:
            by_no.setdefault(c, []).append(p)

    def _suggest(p, exclude=''):
        _ks = {str(p.get('naver_channel_pno') or '').strip(), str(p.get('naver_origin_pno') or '').strip()} - {''}
        cand = {}
        for k in _ks:
            for c, n in (hist.get(k) or {}).items():
                if c != exclude:
                    cand[c] = cand.get(c, 0) + n
        if len(cand) == 1:
            (c, n), = cand.items()
            return c, f"정산 이력 {n}회", True
        if not name_match:
            return '', '', False
        try:
            # services.match_shared_product와 같은 기준(토큰 0.5 이상 + 종합 0.30 이상)
            #   — 그 함수는 목록 id로 색인을 캐시해, 임시 후보 목록을 넘기면 캐시를 흐린다
            _n0 = _nm(p)
            m, sc, _cn = None, 0.0, ''
            for sp in _cands(_n0):
                if is_pallet_name(sp.get('costco_name') or '') and not is_pallet_name(_n0):
                    continue
                for f in ('match_keyword', 'costco_name'):
                    _v, _u = name_score(_n0, sp.get(f) or '')
                    if _v > sc:
                        m, sc, _cn = sp, _v, _u
            if not (m is not None and sc >= 0.5
                    and _combined_match_score(_n0, _cn)['total'] >= NAME_MATCH_MIN_COMBINED):
                m = None
        except Exception:
            m, sc = None, 0.0
        c = str((m or {}).get('product_no') or '').strip()
        if c and c != exclude and is_costco_pno(c):
            return c, f"이름 일치 {int(sc * 100)}%", sc >= 0.75
        return '', '', False

    out = []
    for p in prods:
        name = _nm(p)
        if not name.strip():
            continue
        cur = _cur(p)
        base = {'id': p.get('id'), 'naver_no': str(p.get('naver_channel_pno') or ''),
                'origin_no': str(p.get('naver_origin_pno') or ''), 'name': name, 'cur': cur,
                'cur_name': (ref.get(cur) or [''])[0] if cur else ''}
        if not cur:
            if not (base['naver_no'] or base['origin_no']):
                continue              # 네이버에 안 올린 개인 행 — 주문에 쓰이지 않는다
            c, src, sure = _suggest(p)
            if c:
                out.append(dict(base, kind='missing', sug=c, sug_name=(ref.get(c) or [''])[0],
                                sug_src=src, sure=sure))
            continue
        if not ref.get(cur):
            continue                  # 공유DB에 없는 번호 — 비교할 이름이 없다
        if _score(name, cur) >= 0.1:
            continue
        others_ok = any(_score(_nm(q), cur) >= 0.3 and name_score(name, _nm(q))[0] < 0.2
                        for q in by_no.get(cur, []) if q is not p)
        tr = any(w.upper() in RECEIPT_EN_KO and w.upper() not in ('KS', 'KIRKLAND')
                 for r in ref.get(cur, []) for w in _re.findall(r'[A-Za-z]+', r))
        c, src, sure = _suggest(p, exclude=cur)
        if others_ok or tr or c:
            out.append(dict(base, kind='suspect', sug=c, sug_name=(ref.get(c) or [''])[0] if c else '',
                            sug_src=src, sure=bool(c and sure)))
    out.sort(key=lambda r: (r['kind'] != 'suspect', not r['sure'], r['name']))
    return out


def set_costco_number(username, product_id, costco_no, by=''):
    """내 상품 한 줄의 코스트코번호를 바꾼다(빈 칸 채우기·틀린 번호 고치기).

    공유 매핑표의 (이 사용자, 네이버번호) 줄도 같은 번호로 맞춘다 — 사람이 확인한 값이라
    이름 추정(guess)·옛 값보다 앞선다. 반환: 바뀐 상품 행 수.
    """
    costco_no = str(costco_no or '').strip()
    if not costco_no:
        return 0
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    conn = get_user_db(username)
    _ensure_products_columns(conn)
    try:
        r = conn.execute("SELECT naver_channel_pno, naver_origin_pno, store_product_name, costco_name "
                         "FROM products WHERE id=?", (int(product_id),)).fetchone()
        if not r:
            return 0
        n = conn.execute("UPDATE products SET product_no=?, updated_at=? WHERE id=?",
                         (costco_no, now, int(product_id))).rowcount
        conn.commit()
    finally:
        conn.close()
    ch, og = str(r['naver_channel_pno'] or '').strip(), str(r['naver_origin_pno'] or '').strip()
    if ch or og:
        try:
            a = get_auth_db()
            _ensure_shared_naver_map(a)
            try:
                a.execute(
                    """INSERT INTO shared_naver_map (costco_pno, username, naver_pno, naver_origin_pno,
                       product_name, updated_at, source) VALUES (?,?,?,?,?,?,'confirm')
                       ON CONFLICT(username, naver_pno) DO UPDATE SET costco_pno=excluded.costco_pno,
                       naver_origin_pno=excluded.naver_origin_pno, product_name=excluded.product_name,
                       updated_at=excluded.updated_at, source='confirm'""",
                    (costco_no, str(username), ch or og, og,
                     str(r['store_product_name'] or r['costco_name'] or ''), now))
                a.commit()
            finally:
                a.close()
            import services
            services.invalidate_shared_naver_map()
        except Exception:
            pass
    return n


def link_costco_to_naver(username, naver_no, costco_no):
    """영수증 매칭 시, 주문의 네이버번호(channel 또는 origin)로 제품 레코드를 찾아
    코스트코 상품번호를 채운다. (코스트코번호가 비어 있는 레코드만 — 기존값 보호)
    → 다음부터 영수증 정산이 코스트코번호로 정확히 배치됨.

    Returns: 갱신된 행 수.
    """
    naver_no = str(naver_no or '').strip()
    costco_no = str(costco_no or '').strip()
    if not naver_no or not costco_no:
        return 0
    conn = get_user_db(username)
    _ensure_products_columns(conn)
    try:
        # 번호 칸에 자기 네이버번호가 잘못 들어간 경우도 빈 것으로 본다
        # (receipt_settle.learn_costco_mappings와 같은 규칙)
        cur = conn.execute(
            "UPDATE products SET product_no=? "
            "WHERE (naver_channel_pno=? OR naver_origin_pno=?) "
            "AND (product_no IS NULL OR TRIM(product_no)='' "
            "     OR TRIM(product_no)=TRIM(COALESCE(naver_channel_pno,'')) "
            "     OR TRIM(product_no)=TRIM(COALESCE(naver_origin_pno,'')))",
            (costco_no, naver_no, naver_no))
        n = cur.rowcount
        conn.commit()
    except Exception:
        n = 0
    finally:
        conn.close()
    return n


def upsert_product(username, costco_name, keyword, price, product_no='', split_qty=1,
                   shipping_fee=None, naver_origin_pno='', auto_split_costco_no=False,
                   manual=False):
    """제품 가격/정보 upsert.
    조회 우선순위: naver_origin_pno (네이버 원상품번호) > product_no (코스트코) > match_keyword
    → 같은 코스트코 상품번호로 여러 네이버 상품이 있어도 각각 별도 가격 저장 가능.

    auto_split_costco_no=True 면 가격 수정 후, 같은 product_no를 가진 다른 행이 존재할 때
    이 행만 product_no를 비우고 원본을 costco_no_display로 옮겨 매칭에서 분리한다.
    (수익계산 화면 등에서 한 행만 가격 수정할 때 다른 행과 섞이지 않도록.)
    """
    conn = get_user_db(username)
    _ensure_products_columns(conn)
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    split_qty = max(1, int(split_qty or 1))
    existing = None
    # 1순위: naver_origin_pno (네이버 상품별로 고유)
    if naver_origin_pno:
        existing = conn.execute(
            "SELECT id, shipping_fee, unit_price, costco_name, sale_price "
            "FROM products WHERE naver_origin_pno=? AND naver_origin_pno != ''",
            (naver_origin_pno,)
        ).fetchone()
    # 2순위: 코스트코 product_no (네이버 매핑 없는 경우)
    if not existing and product_no:
        existing = conn.execute(
            "SELECT id, shipping_fee, unit_price, costco_name, sale_price "
            "FROM products WHERE product_no=? AND (naver_origin_pno='' OR naver_origin_pno IS NULL)",
            (product_no,)
        ).fetchone()
    # 3순위: match_keyword
    if not existing:
        existing = conn.execute(
            "SELECT id, shipping_fee, unit_price, costco_name, sale_price "
            "FROM products WHERE match_keyword=?", (keyword,)
        ).fetchone()
    if existing:
        fee = shipping_fee if shipping_fee is not None else (existing['shipping_fee'] or 0)
        existing_price = int(existing['unit_price'] or 0)
        existing_sale  = int(existing['sale_price'] or 0)
        new_price = int(price or 0)
        new_name  = costco_name
        # 박스단가 보호: 자동(크롤링/영수증) 갱신만 적용. manual=True(사용자 직접 수정)면
        # 기존값이 비정상으로 낮아도 사용자가 입력한 값을 그대로 반영(보호 우회).
        is_box_suspicion = False
        if not manual:
            if new_price > 0 and existing_price > 0 and new_price > existing_price * 5:
                is_box_suspicion = True
            elif new_price > 0 and existing_sale > 0 and new_price > existing_sale * 5:
                is_box_suspicion = True
        if is_box_suspicion:
            new_price = existing_price
            new_name  = existing['costco_name'] or costco_name
        _price_changed_date = now if int(new_price or 0) != existing_price else ''
        conn.execute("""UPDATE products
                        SET unit_price=?, costco_name=?, updated_at=?, product_no=?, split_qty=?, shipping_fee=?,
                            naver_origin_pno=COALESCE(NULLIF(?, ''), naver_origin_pno),
                            price_updated_at=COALESCE(NULLIF(?, ''), price_updated_at)
                        WHERE id=?""",
                     (new_price, new_name, now, product_no, split_qty, fee,
                      naver_origin_pno or '', _price_changed_date, existing['id']))

        # ⭐ 자동 분리: 같은 product_no를 가진 다른 행이 있으면 이 행만 매칭에서 격리
        if auto_split_costco_no and product_no:
            _siblings = conn.execute(
                "SELECT COUNT(*) FROM products WHERE product_no=? AND id<>?",
                (product_no, existing['id'])
            ).fetchone()
            if _siblings and _siblings[0] > 0:
                conn.execute(
                    "UPDATE products SET costco_no_display=?, product_no='' WHERE id=?",
                    (product_no, existing['id'])
                )
    else:
        fee = shipping_fee if shipping_fee is not None else 0
        conn.execute("""INSERT INTO products
                        (product_no, store_product_name, costco_name, match_keyword,
                         unit_price, split_qty, shipping_fee, naver_origin_pno, updated_at,
                         price_updated_at)
                        VALUES (?,?,?,?,?,?,?,?,?,?)""",
                     (product_no, costco_name, costco_name, keyword, price, split_qty, fee,
                      naver_origin_pno or '', now, (now if int(price or 0) > 0 else '')))
    conn.commit()
    conn.close()

    # 방법 A — 크라우드 누적: 사용자가 코스트코번호+구입가를 직접 저장(manual)하면 공유DB에 기여.
    #   공유DB에 그 코스트코번호가 없을 때만 추가 → 시간이 지나며 모든 판매자 커버리지 상승.
    if manual and product_no and int(price or 0) > 0:
        try:
            _contribute_shared_from_user(str(product_no), costco_name, keyword,
                                         int(price), split_qty, username, manual=True)
        except Exception:
            pass


# ── 소분 판매 규칙 (상품명 고정) ─────────────────────────────
#  소분 여부는 코스트코 규격이 아니라 '내가 어떻게 파느냐'다. 상품명의 'x N'만
#  보면 신라면 30개들이 박스(내용물 설명)와 그릭요거트 2개입(소분 판매)을
#  구분할 수 없다. 소분 품목은 많지 않으므로 상품명 키워드로 명시해 고정한다.
#  auth.db에 두어 모든 사용자가 같은 규칙을 쓴다.
def _ensure_split_rules(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS split_rules (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            keyword    TEXT NOT NULL UNIQUE,
            split_qty  INTEGER NOT NULL DEFAULT 1,
            memo       TEXT DEFAULT '',
            updated_by TEXT DEFAULT '',
            updated_at TEXT DEFAULT ''
        )
    """)
    conn.commit()


def _norm_split_key(s):
    """규칙 비교용 정규화 — 공백 제거 + 소문자."""
    return ''.join(str(s or '').split()).lower()


_SPLIT_RULES_CACHE = {'rows': None}


def get_split_rules(force=False):
    """소분 규칙 목록 — [{keyword, split_qty, memo, updated_by, updated_at}].
    주문 한 건마다 조회하면 느려서 캐시한다. 저장·삭제 시 무효화된다."""
    if _SPLIT_RULES_CACHE['rows'] is not None and not force:
        return _SPLIT_RULES_CACHE['rows']
    conn = get_auth_db()
    conn.row_factory = sqlite3.Row
    _ensure_split_rules(conn)
    rows = [dict(r) for r in conn.execute(
        "SELECT keyword, split_qty, memo, updated_by, updated_at FROM split_rules "
        "ORDER BY length(keyword) DESC")]
    conn.close()
    _SPLIT_RULES_CACHE['rows'] = rows
    return rows


def upsert_split_rule(keyword, split_qty, memo='', updated_by=''):
    """소분 규칙 저장. split_qty<=1이면 규칙을 지운다(소분 아님)."""
    kw = str(keyword or '').strip()
    if not kw:
        return False
    sq = max(1, int(split_qty or 1))
    conn = get_auth_db()
    _ensure_split_rules(conn)
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    if sq <= 1:
        conn.execute("DELETE FROM split_rules WHERE keyword=?", (kw,))
    else:
        conn.execute(
            "INSERT INTO split_rules (keyword, split_qty, memo, updated_by, updated_at) "
            "VALUES (?,?,?,?,?) ON CONFLICT(keyword) DO UPDATE SET "
            "split_qty=excluded.split_qty, memo=excluded.memo, "
            "updated_by=excluded.updated_by, updated_at=excluded.updated_at",
            (kw, sq, str(memo or ''), str(updated_by or ''), now))
    conn.commit()
    conn.close()
    _SPLIT_RULES_CACHE['rows'] = None
    return True


def delete_split_rule(keyword):
    conn = get_auth_db()
    _ensure_split_rules(conn)
    conn.execute("DELETE FROM split_rules WHERE keyword=?", (str(keyword or '').strip(),))
    conn.commit()
    conn.close()
    _SPLIT_RULES_CACHE['rows'] = None
    return True


def split_qty_by_name(product_name, rules=None):
    """상품명에 걸리는 소분 규칙의 소분수. 없으면 0.

    키워드의 **낱말이 모두** 상품명에 있으면 적용한다. 통짜 부분문자열로 보면
    '커클랜드 그릭요거트 907g' 규칙이 실제 상품명
    '커클랜드 그릭요거트 플레인 무지방 907g 32oz'에 안 걸린다 — 사이에 다른
    낱말이 끼기 때문이다. 낱말 단위로 봐야 쓸 수 있는 규칙이 된다.

    여러 규칙이 걸리면 **맞은 낱말 길이 합이 큰 쪽**이 이긴다 — 더 구체적인
    규칙이 우선이다('그릭요거트'(5)보다 '커클랜드 그릭요거트 907g'(13)이 우선).
    띄어쓰기·대소문자는 무시한다.
    """
    nm = _norm_split_key(product_name)
    if not nm:
        return 0
    best_sq, best_score = 0, -1
    for r in (rules if rules is not None else get_split_rules()):
        toks = [_norm_split_key(t) for t in str(r.get('keyword') or '').split()]
        toks = [t for t in toks if t]
        if not toks or not all(t in nm for t in toks):
            continue
        score = sum(len(t) for t in toks)
        if score > best_score:
            best_score, best_sq = score, max(1, int(r.get('split_qty') or 1))
    return best_sq


# ── 제품 DB 화면 쓰기 ─────────────────────────────────────────
#   Streamlit 제품 DB 화면 안에 SQL로 박혀 있던 쓰기들이다. /m 새 화면(API)도
#   같은 규칙으로 써야 해서 여기로 옮겼다. 모두 **사용자 본인 행**만 고친다.

def update_private_product(username, product_id, *, product_no=None, costco_name=None,
                           unit_price=None, split_qty=None, sale_price=None,
                           shipping_fee=None):
    """개인 행(공유DB에 없는 내 상품) 필드 수정. 넘긴 값만 바꾼다. 반환: 바뀐 행 수."""
    sets, args = [], []
    for col, v in (('product_no', product_no), ('costco_name', costco_name),
                   ('unit_price', unit_price), ('split_qty', split_qty),
                   ('sale_price', sale_price), ('shipping_fee', shipping_fee)):
        if v is None:
            continue
        if col == 'split_qty':
            v = max(1, min(50, int(v or 1)))
        elif col in ('unit_price', 'sale_price', 'shipping_fee'):
            v = max(0, int(v or 0))
        else:
            v = str(v).strip()
        sets.append(f"{col}=?")
        args.append(v)
    if not sets:
        return 0
    if costco_name is not None:
        sets.append("store_product_name=?")
        args.append(str(costco_name).strip())
    sets.append("updated_at=?")
    args.append(datetime.now().strftime("%Y-%m-%d %H:%M"))
    conn = get_user_db(username)
    _ensure_products_columns(conn)
    try:
        cur = conn.execute(f"UPDATE products SET {', '.join(sets)} WHERE id=?",
                           args + [int(product_id)])
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()


def unlock_split_product(username, product_id):
    """가격 분리 해제 — 옮겨 둔 원래 코스트코번호를 product_no로 되돌린다.
    반환: 되돌린 번호('' = 분리된 행이 아님)."""
    conn = get_user_db(username)
    _ensure_products_columns(conn)
    try:
        r = conn.execute("SELECT COALESCE(costco_no_display,'') FROM products WHERE id=?",
                         (int(product_id),)).fetchone()
        orig = str(r[0] if r else '').strip()
        if not orig:
            return ''
        conn.execute("UPDATE products SET product_no=?, costco_no_display='' WHERE id=?",
                     (orig, int(product_id)))
        conn.commit()
        return orig
    finally:
        conn.close()


def delete_private_product(username, product_id):
    """내 상품 행 1개 삭제. 공유DB 행은 지우지 않는다. 반환: 지운 행 수."""
    return delete_user_products_by_ids(username, [product_id])


def set_shared_naver_category(shared_id, category_id):
    """공유 상품의 네이버 카테고리 ID — 모든 판매자의 등록에 쓰인다(관리자만 부를 것)."""
    conn = get_auth_db()
    try:
        cur = conn.execute("UPDATE shared_products SET naver_category_id=? WHERE id=?",
                           (str(category_id or '').strip(), int(shared_id)))
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()


def clear_price_change_history(username):
    """코스트코 가격 변동 이력 전체 삭제. 반환: 지운 행 수."""
    conn = get_user_db(username)
    try:
        cur = conn.execute("DELETE FROM price_change_history")
        conn.commit()
        return cur.rowcount
    except sqlite3.OperationalError:
        return 0
    finally:
        conn.close()
