"""영수증 정산 — 코스트코 영수증 품목을 각 사용자 주문에 '자동배치'하고,
각 주문의 구입가(cost_price)에 영수증 실단가를 반영한다. (관리자 전용)

핵심 브리지:
  영수증 상품번호 = '코스트코 번호'
  주문 product_no  = '네이버 상품ID'
  → 각 사용자 products 의 product_no(코스트코) ↔ naver_channel_pno/naver_origin_pno(네이버)
    매핑을 통해 연결한다.

비용 공식은 수익계산과 동일:
  구입가 = (영수증단가 // split_qty) * 수량 * 묶음배수(pack)
"""
from run_memo import memo as _run_memo   # 화면 한 번 그리는 동안만 같은 조회 재사용
import sqlite3
from datetime import datetime, timedelta

from db import (get_user_db, get_all_users, get_all_products,
                save_receipt_items, upsert_shared_store_price)
from services import (resolve_pack_factor, _token_score, is_costco_pno,
                      _combined_match_score, name_score)

#: 상품명 유사도 폴백 하한. 네이버 상품명은 SEO 키워드가 붙어 길고 영수증명은
#  축약·영문이라 공통 토큰 비율이 구조적으로 낮다. 0.55에서는 명백히 같은 상품도
#  0.50에서 걸려 탈락했다(8/19 실측: 미매칭 31건 중 14건이 0.50대).
#  0.45·0.40까지 낮춰도 추가로 붙는 건 0건이라 0.50이 경계다.
NAME_MATCH_MIN = 0.50

#: 종합 점수 하한 — 토큰 포함율만으로는 브랜드·용량이 다른 상품을 못 거른다.
#  9/1~9/3 실측에서 정매칭과 오매칭이 깨끗하게 갈렸다:
#    정매칭  이디야 커피믹스 0.61 · 라페르미에르 요거트 0.61 · 라브아섬유탈취제 0.61
#           부샤드 씨솔트 초콜릿 0.61 · 프로틴초코쉐이크 0.43
#    오매칭  풀무원그릭요거트 -> 커클랜드 그릭요거트 0.33 (브랜드가 다른데 14건이 붙었다)
#           트러플 크래커   -> ALLO 선식 크래커   0.28
#           부샤드 씨솔트 초콜릿 -> 몰든 씨솔트 천일염 0.21
#  토큰 점수도 정매칭 1.00 / 오매칭 0.50으로 갈리지만, 과거(8/19)엔 0.50대에도
#  정매칭이 있었다는 기록이 있어 토큰 하한은 그대로 두고 종합 점수를 함께 요구한다.
NAME_COMBINED_MIN = 0.40

#: 1위와 2위가 이만큼도 안 벌어지면 애매한 것으로 보고 붙이지 않는다.
#  억지로 붙이느니 미매칭으로 넘겨 사람이 확인하는 편이 낫다.
NAME_MATCH_MARGIN = 0.08


def best_name_match(order_name, candidates, name_key="name"):
    """상품명으로 최선의 후보 하나 — 애매하면 붙이지 않는다.

    candidates: [{name_key: 영수증 상품명, ...}, ...]
    반환: (best|None, info).  info의 why가 안 붙인 이유다.
    """
    _nm = _norm(order_name)
    if not _nm:
        return None, {"why": "no_name"}
    _scored = []
    for _c in (candidates or []):
        _rn = _norm((_c or {}).get(name_key))
        if not _rn:
            continue
        # 영수증 영문 약칭(KS STRAWBERRIES)은 한글로 바꾼 이름으로도 견준다.
        _t, _rn = name_score(_nm, _rn)
        if _t < NAME_MATCH_MIN:
            continue
        _s = _combined_match_score(_nm, _rn)["total"]
        _scored.append((_s, _t, _c))
    if not _scored:
        return None, {"why": "below_token_min"}
    _scored.sort(key=lambda x: (-x[0], -x[1]))
    _s0, _t0, _best = _scored[0]
    if _s0 < NAME_COMBINED_MIN:
        return None, {"why": "below_combined_min", "score": _s0, "token": _t0}
    if len(_scored) > 1 and (_s0 - _scored[1][0]) < NAME_MATCH_MARGIN:
        return None, {"why": "ambiguous", "score": _s0, "second": _scored[1][0]}
    return _best, {"score": _s0, "token": _t0,
                   "second": (_scored[1][0] if len(_scored) > 1 else 0.0)}


def _norm(s):
    return str(s or '').strip()


@_run_memo
def _naver_to_product_map(username):
    """네이버번호(및 코스트코번호) → 사용자 products 레코드."""
    prods = get_all_products(username) or []
    m = {}
    # 네이버번호 칸으로 먼저 다 채운 뒤에 코스트코번호 칸을 본다. 한 번에 섞어 돌면
    #   코스트코번호 칸에 네이버번호가 잘못 들어간 다른 행이 먼저 자리를 차지해,
    #   제대로 고친 행(이수진 그릭요거트 599369)을 못 찾았다.
    for p in prods:
        for k in ('naver_channel_pno', 'naver_origin_pno'):
            nv = _norm(p.get(k))
            if nv and nv not in m:
                m[nv] = p
    for p in prods:
        cn = _norm(p.get('product_no'))
        if cn and cn not in m:      # 주문이 코스트코번호로 저장된 경우 대비
            m[cn] = p
    return m


def _split_pack(product):
    """(소분수 split_qty, 묶음배수 pack) — 수익계산과 동일 기준."""
    split, pack = 1, 1
    if product:
        name = product.get('store_product_name') or product.get('costco_name') or ''
        # 상품명 소분 규칙 우선 (resolve_split_qty가 규칙 → 레코드 순으로 본다)
        try:
            from services import resolve_split_qty
            split = resolve_split_qty(product, name)
        except Exception:
            try:
                split = max(1, int(product.get('split_qty', 1) or 1))
            except (TypeError, ValueError):
                split = 1
        pack = resolve_pack_factor(product, name)
    return split, int(pack)


def _order_cost(receipt_unit, qty, product):
    """수익계산과 동일한 매입가 공식 적용."""
    split, pack = _split_pack(product)
    return (int(receipt_unit) // split) * int(qty) * pack


def get_settle_start_date():
    """정산 기준일 — 이 날짜 이전의 구매(영수증)는 매칭에 쓰지 않는다.

    과거 데이터는 영수증 업로드가 들쭉날쭉해 재고 계산이 실제와 맞지 않는다.
    기준일부터 규칙대로(매일 구매 → 당일 영수증 업로드 → 당일 정산) 쌓아야
    재고 이월이 신뢰할 수 있는 값이 된다.
    데이터를 지우지는 않는다 — 과거 영수증은 공유DB 매장 카탈로그의 근거다.
    """
    try:
        from db import get_global_setting
        return (get_global_setting("settle_start_date") or "").strip()
    except Exception:
        return ""


def _digit_neighbors(no):
    """숫자 1자리를 바꾸거나 이웃 두 자리를 뒤바꾼 후보들.

    AI 오독은 대부분 이 두 가지다 — 획이 비슷한 한 자리를 틀리거나(6↔8, 3↔9)
    이웃 자리를 뒤집는다. 자릿수는 그대로 유지한다.
    """
    _s = str(no or '')
    _out = set()
    for _i in range(len(_s)):
        for _c in '0123456789':
            if _c != _s[_i]:
                _out.add(_s[:_i] + _c + _s[_i + 1:])
    for _i in range(len(_s) - 1):
        if _s[_i] != _s[_i + 1]:
            _out.add(_s[:_i] + _s[_i + 1] + _s[_i] + _s[_i + 2:])
    return _out


def _fix_by_catalog(it, no, db_name, db_price, log, by_no=None):
    """번호를 아는 줄의 **수량·이름**을 DB 매입가로 검산해 바로잡는다.

    · 수량: 판독 직후 산술 보정(repair_receipt_math)은 단가×수량≠금액이면 둘 중
      하나를 금액에 맞춰 고치는데, **어느 쪽이 틀렸는지 모르고** 고친다.
      `1개 15,490 / 금액 15,490` 을 수량 2로 읽으면 단가가 7,745로 '보정'되고,
      단가를 5,000으로 잘못 읽으면 `15,000 ÷ 5,000` = 수량 3이 된다.
      DB 매입가가 있으면 금액 ÷ 매입가가 정답 수량이다 — 보정된 줄에서 단가가 매입가와 30% 넘게
      어긋나는데 금액이 매입가의 정수배(±8%)로 떨어지면 그 배수로 수량·단가를 고친다.
    · 이름: 번호는 맞게 읽고 이름만 지어내는 오독(11/5: 976839 롯데 빼빼로 →
      'LOTTE 포도주스'). 단가가 DB 매입가와 20% 안이면 번호가 맞은 것 → DB 이름으로.
      단가까지 다르면 번호를 잘못 읽었을 수 있어 그대로 둔다(사람이 표에서 고친다).
    """
    try:
        q = int(it.get('수량') or 0)
        u = int(it.get('단가') or 0)
        a = int(it.get('금액') or 0)
    except (TypeError, ValueError):
        return
    # 판독이 스스로 맞아떨어진 줄(수량×단가=금액, 보정 안 함)은 건드리지 않는다 — DB 매입가가
    # 카톤가로 저장된 상품이 있어(naver-register-pricing 함정) 그걸 정답으로 믿으면 안 된다.
    doubtful = bool(it.get('_수정')) or (q and u and a and q * u != a)
    if doubtful and db_price > 0 and a > 0 and (not u or abs(u - db_price) > db_price * 0.30):
        k = round(a / db_price)
        if 1 <= k <= 60 and abs(a - k * db_price) <= db_price * k * 0.08 and k != q:
            log.append(f"{no} 수량 {q}→{k}개 (금액 {a:,} ÷ 매입가 {db_price:,})")
            it['수량'], it['단가'] = k, a // k
            u = a // k
    nm = str(it.get('상품명') or '').strip()
    # ⚠️ 이름은 **바꾸지 않는다**(11/10 배포 직후 '상품명이 맞지 않는다'). 공유DB 상품명은
    #    영수증을 저장할 때마다 그때 판독한 이름으로 덮어쓰여(persist_receipt →
    #    upsert_shared_store_price) 예전 오독이 그대로 남아 있을 수 있다. 그걸 정답으로 믿고
    #    덮으면 맞게 읽은 이름까지 틀린 DB 이름이 됐다. 의심스러우면 알리기만 한다.
    if (db_name and db_name != nm and db_price > 0 and u
            and abs(u - db_price) <= db_price * 0.20 and _token_score(nm, db_name) < 0.6):
        # 읽은 이름이 **다른 상품**과 뚜렷이 맞으면 이름이 아니라 번호가 한 줄 밀린 것이다
        # (기운 사진에서 번호가 아래로 처져 다음 품목에 붙음 — 11/10 부산점 영수증).
        # 그때 DB 이름으로 바꾸면 틀린 줄이 맞아 보이게 숨는다 → 바꾸지 않고 알린다.
        _other = max(((_token_score(nm, _n2), _c2) for _c2, _n2 in (by_no or {}).items()
                      if _c2 != no and _n2), default=(0.0, ''))
        if _other[0] >= 0.6:
            log.append(f"⚠️ {no} '{nm[:18]}' — 번호는 '{db_name[:14]}'인데 이름은 {_other[1]} "
                       f"'{(by_no or {}).get(_other[1], '')[:14]}' 같음: 번호가 한 줄 밀렸을 수 있어 확인 필요")
            return


def snap_items_to_catalog(items, min_score=0.55):
    """영수증 품목의 상품번호를 이미 아는 코스트코 상품에 맞춘다.

    번호 한 자리를 잘못 읽으면 그 품목은 어떤 주문과도 안 붙고, 상품DB에도
    엉뚱한 새 번호로 들어가 다음부터 계속 어긋난다. 판독 직후 한 번 바로잡는 게
    가장 싸다. 사람이 아니라 **이미 산 적 있는 상품 목록**이 정답지 역할을 한다.

    고치는 경우는 둘뿐이다.
      · 번호가 목록에 없는데, 한 자리만 다른 번호가 목록에 있고 상품명까지 맞을 때
      · 번호를 아예 못 읽었는데 상품명이 목록의 한 상품과 뚜렷이 맞을 때
    확신이 없으면 손대지 않는다. 반환: (고친 목록, 기록)
    """
    try:
        from db import get_shared_products
        _rows = get_shared_products() or []
    except Exception:
        return items, []
    _by_no, _cands, _price = {}, [], {}
    for _r in _rows:
        _no = str(_r.get('product_no') or '').strip()
        _nm = str(_r.get('costco_name') or '').strip()
        if _no and is_costco_pno(_no):
            _by_no[_no] = _nm
            try:
                _price[_no] = int(_r.get('store_price') or _r.get('unit_price') or 0)
            except (TypeError, ValueError):
                _price[_no] = 0
        if _nm:
            _cands.append({'no': _no, 'name': _nm})
    if not _by_no:
        return items, []

    _log = []
    for _it in items or []:
        _no = str(_it.get('상품번호') or '').strip()
        _nm = str(_it.get('상품명') or '').strip()
        if not _nm:
            continue
        if _no and _no not in _by_no and is_costco_pno(_no):
            _hits = [_c for _c in _digit_neighbors(_no) if _c in _by_no]
            _best, _bs = '', 0.0
            for _c in _hits:
                _sc = _token_score(_nm, _by_no[_c])
                if _sc > _bs:
                    _best, _bs = _c, _sc
            if _best and _bs >= min_score:
                _log.append(f"{_nm[:18]} · {_no} → {_best} (한 자리 오독, 이름 일치 {_bs:.2f})")
                _it['상품번호'] = _no = _best
        elif not _no:
            # best_name_match는 (후보, 정보)를 돌려준다 — 통째로 받아 .get을 부르면
            # 번호 못 읽은 줄이 하나만 있어도 판독 전체가 'tuple' 오류로 죽었다(10/28).
            _m, _ = best_name_match(_nm, _cands, name_key='name')
            if _m and str(_m.get('no') or '').strip():
                _log.append(f"{_nm[:18]} · 번호 없음 → {_m['no']} (이름으로 찾음)")
                _it['상품번호'] = str(_m['no']).strip()
            continue
        if _no in _by_no:
            _fix_by_catalog(_it, _no, _by_no[_no], _price.get(_no, 0), _log, _by_no)
    try:
        _fix_name_shift(items or [], _by_no, _log)
    except Exception:
        pass
    return items, _log


def _fix_name_shift(items, by_no, log, min_lines=3):
    """상품명이 **한 줄씩 통째로 밀린** 판독을 바로잡는다(11/11 '상품명이 다 틀려').

    코스트코 영수증은 `상품명` 줄 아래 `번호 수량 단가 금액` 줄이 온다. 사진이 기울면
    AI가 번호 줄을 그 **아래** 품목 이름과 짝지어, 모든 줄 이름이 옆 품목 것이 된다
    (금액·번호는 맞아서 검산도 통과한다).

    한 줄만 보고 판단하지 않는다 — 공유DB 이름에도 옛 오독이 남아 있을 수 있다.
    읽은 이름이 **제 번호의 DB 이름보다 옆 줄 번호의 DB 이름과** 뚜렷이 맞는 줄이
    3줄 이상이고, 비교할 수 있는 줄의 60% 이상이며, 제자리에 맞는 줄보다 2배 넘게 많을 때만
    영수증 전체를 한 칸 옮긴다. 밀려서 이름이 비는 끝 줄은 DB 이름을 넣는다.
    """
    n = len(items)
    if n < min_lines:
        return

    def nm(i):
        return str(items[i].get('상품명') or '').strip()

    def db(i):
        if 0 <= i < n:
            return by_no.get(str(items[i].get('상품번호') or '').strip(), '')
        return ''

    own = votes_next = votes_prev = comparable = 0
    for i in range(n):
        if not nm(i):
            continue
        s0 = _token_score(nm(i), db(i)) if db(i) else 0.0
        sn = _token_score(nm(i), db(i + 1)) if db(i + 1) else 0.0
        sp = _token_score(nm(i), db(i - 1)) if db(i - 1) else 0.0
        if not (db(i) or db(i + 1) or db(i - 1)):
            continue
        comparable += 1
        best = max(s0, sn, sp)
        if best < 0.6:
            continue
        if s0 == best:
            own += 1
        elif sn == best:
            votes_next += 1          # 이 이름은 다음 줄 번호의 것 → 이름이 한 칸 위로 밀림
        else:
            votes_prev += 1          # 이 이름은 앞 줄 번호의 것 → 이름이 한 칸 아래로 밀림
    for votes, step in ((votes_next, 1), (votes_prev, -1)):
        if votes >= min_lines and votes >= comparable * 0.6 and votes > own * 2:
            names = [nm(i) for i in range(n)]
            for i in range(n):
                src = i - step              # step=1: i번 줄의 이름은 i-1번 줄에 읽혀 있다
                items[i]['상품명'] = names[src] if 0 <= src < n and names[src] else (db(i) or names[i])
            log.append(f"⚠️ 상품명이 한 줄씩 {'위' if step == 1 else '아래'}로 밀려 읽혀 "
                       f"{votes}/{comparable}줄 기준으로 제자리로 옮겼습니다 — 끝 줄 이름을 확인하세요")
            return


def _settled_split_map(conn, date_upto, start=''):
    """settle_item에 기록된 **가장 최근** 소분수 — {코스트코번호: split_qty}.

    ⚠️ MAX를 쓰면 안 된다. 오래전 한 번 24로 기록된 행이 남아 있으면 지금은
    소분을 안 하는 상품까지 입고를 24배로 부풀리고, 그 유령 재고가 다음 날
    '재고 이월'로 청구된다. 지금 쓰는 값은 **마지막 정산의 값**이다.

    입고(영수증 수량 × 소분수)와 사용(주문 qty × pack)은 **같은 소분 기준**으로
    세야 한다. 그런데 입고는 공유DB의 split_qty를, 사용은 정산 당시 사용자
    제품DB에서 정한 split_qty를 써 왔다. 둘이 다르면(공유 1 / 사용자 24처럼)
    입고만 과소계산돼 '사용량이 입고량을 넘었다'거나 배정 대기가 음수로 나온다.

    compute_leftovers는 진작 '사용자마다 소분 수가 다르면 큰 값을 기준으로
    잡는다'고 해 두었다. 같은 규칙을 여기서도 쓴다.
    """
    out = {}
    try:
        # 상품별 최신 정산일의 split_qty — 같은 날 여러 행이면 그중 최댓값.
        q = ("SELECT s.product_no, MAX(COALESCE(NULLIF(s.split_qty,0),1)) "
             "FROM settle_item s JOIN ("
             "  SELECT product_no, MAX(settle_date) d FROM settle_item "
             "  WHERE settle_date <= ? AND COALESCE(source,'') <> 'self'"
             + (" AND settle_date >= ?" if start else "") +
             "  GROUP BY product_no) t "
             "ON s.product_no = t.product_no AND s.settle_date = t.d "
             # 직접구매자 자기 영수증 정산(source='self')은 공용 재고와 무관하다
             "WHERE COALESCE(s.source,'') <> 'self' "
             "GROUP BY s.product_no")
        args = (str(date_upto), str(start)) if start else (str(date_upto),)
        for pn, sq in conn.execute(q, args):
            pn = _norm(pn)
            if pn:
                out[pn] = max(1, int(sq or 1))
    except Exception:
        return {}
    return out


def build_stock_pool(date_upto, exclude_dates=None):
    """지정일까지의 '가용 재고'를 계산한다 — {코스트코번호: {units, price, name}}.

    왜 필요한가:
      실제 운영은 당일 산 것만 당일 나가지 않는다. 8/13에 10개 사서 8/13에 3개,
      8/18에 4개 나가는 식이다. 그런데 매칭은 '그날 영수증 ↔ 그날 주문'만 봐서,
      재고에서 나간 주문은 영원히 미매칭으로 남았다(8/18 실측: 미매칭 56건 중
      16건이 과거 영수증에 있는 재고 출고분이었다).

    계산 방식 — 이미 저장된 사실만 쓴다. 별도 장부를 만들지 않아 이중 차감이 없다:
      가용 units = Σ(영수증 구매 qty × split_qty)  −  Σ(정산에 배치된 qty × pack)
    단위는 소분 단위(units)다. 소분 상품은 1팩이 split_qty개로 쪼개져 나간다.
    """
    from db import get_shared_products

    exclude = {str(d) for d in (exclude_dates or [])}
    split_by = {}
    for sp in (get_shared_products() or []):
        pn = _norm(sp.get('product_no'))
        if pn:
            split_by[pn] = max(1, int(sp.get('split_qty') or 1))

    # ① 입고 — 영수증 이력(auth.db 공용). 예전엔 사용자 DB를 전부 훑어서
    #    옛 영수증 페이지로 개인이 올린 것까지 공용 재고에 섞였다.
    pool = {}
    _start = get_settle_start_date()
    from db_stats import _receipt_conn
    conn = _receipt_conn()
    if _start:
        rows = conn.execute(
            "SELECT product_no, product_name, unit_price, qty, receipt_date, "
            "COALESCE(discount,0) d FROM receipt_items "
            "WHERE receipt_date <= ? AND receipt_date >= ?",
            (str(date_upto), _start)).fetchall()
    else:
        rows = conn.execute(
            "SELECT product_no, product_name, unit_price, qty, receipt_date, "
            "COALESCE(discount,0) d FROM receipt_items WHERE receipt_date <= ?",
            (str(date_upto),)).fetchall()
    conn.close()
    for r in rows:
        pn = _norm(r['product_no'])
        rd = _norm(r['receipt_date'])
        if not pn or rd in exclude:
            continue
        e = pool.setdefault(pn, {'units': 0, 'price': 0, 'name': '', 'date': ''})
        e['units'] += int(r['qty'] or 0) * split_by.get(pn, 1)
        if rd >= e['date']:          # 가장 최근 영수증 단가를 쓴다
            e['price'] = int(r['unit_price'] or 0)
            e['name'] = _norm(r['product_name'])
            e['date'] = rd

    # ② 출고 — 이미 정산에 배치된 수량
    try:
        import db_settle as _dsx
        c = _dsx._conn(); _dsx.ensure(c)
        _st = get_settle_start_date()
        # 입고와 사용의 소분 기준을 맞춘다 — 공유DB보다 정산에 기록된 값이 크면
        # 그쪽이 실제 판매 단위다. 안 맞추면 입고만 과소계산된다.
        for _pn2, _sq2 in _settled_split_map(c, date_upto, _st).items():
            if _pn2 in pool and _sq2 > split_by.get(_pn2, 1):
                pool[_pn2]['units'] = int(
                    pool[_pn2]['units'] / max(1, split_by.get(_pn2, 1)) * _sq2)
                split_by[_pn2] = _sq2
        # 입고는 소분 단위(팩×split)인데 사용을 판매수량만 빼면 단위가 안 맞는다.
        # 묶음상품(pack>1)은 1개 팔릴 때 pack개를 먹는다 — 그만큼 재고가 부풀었다.
        #
        # **온라인몰 직배송(source='online')은 빼지 않는다.** 코스트코가 고객에게
        # 직접 보낸 것이라 내 영수증으로 산 물건이 나간 게 아니다. 그걸 사용으로
        # 세면 있지도 않은 소비가 잡혀 '사용량이 입고량을 넘었다'가 된다.
        # (compute_leftovers는 진작 via='online'을 빼고 있었는데, 여기와
        #  get_stock_status만 settle_item을 통째로 세고 있었다.)
        # 직접구매자 자기 영수증 정산(source='self')도 뺀다 — 그 사람 돈으로 산
        # 물건이라 공용 영수증(receipt_items) 입고에 애초에 없다. 빼지 않으면
        # 관리자 재고가 그만큼 줄어든다.
        _q = ("SELECT product_no, SUM(qty * COALESCE(NULLIF(pack,0),1)) FROM settle_item "
              "WHERE COALESCE(source,'') NOT IN ('online','self') AND settle_date <= ?"
              + (" AND settle_date >= ?" if _st else "") +
              " GROUP BY product_no")
        _args = (str(date_upto), _st) if _st else (str(date_upto),)
        for pn, used in c.execute(_q, _args):
            pn = _norm(pn)
            if pn in pool:
                pool[pn]['units'] -= int(used or 0)
        c.close()
    except Exception:
        pass

    # ③ 배정 — 사용자 재고로 넘긴 수량. 이걸 안 빼면 '아직 임자 없는 물건'과
    #    '이미 누군가의 재고가 된 물건'이 같은 숙에 섮여, 배정해도 재고가 그대로 남아
    #    다음 날 그 재고로 또 메꿠다고 계산한다.
    _lots0 = receipt_lot_units(date_upto, start=_start)
    if _lots0.get('_error'):
        # 배정분을 못 빼면 '아직 아무에게도 안 준 물건'이 그대로 남아 재고가
        # 부풀고, 그 유령 재고가 다음 날 남의 주문을 메꿨다고 계산된다.
        # 부풀린 값을 쓰느니 이월을 포기한다.
        return {}
    for pn, units in _lots0.items():
        if pn in pool:
            pool[pn]['units'] -= int(units or 0)

    # ④ 반품요청 — 잘못 산 물건은 매장으로 돌아간다. 창고에 없는 물건이므로
    #    가용 재고에 남겨 두면 다음 날 그 수량으로 남의 주문을 메꿨다고 계산한다.
    for pn, units in return_request_units(date_upto, start=_start).items():
        if pn in pool:
            pool[pn]['units'] -= int(units or 0)

    return {k: v for k, v in pool.items() if v['units'] > 0}


def return_request_units(date_upto, start=''):
    """반품요청한 수량 — {코스트코번호: units}. 원장은 db_receipt_return."""
    try:
        import db_receipt_return as _rr
        return {_norm(k): int(v or 0)
                for k, v in (_rr.units_upto(date_upto, start=start) or {}).items()}
    except Exception:
        return {}


def receipt_lot_units(date_upto, start=''):
    """영수증 정산에서 사용자 재고로 넘긴 수량 — {코스트코번호: units}.

    배정한 순간 그 물건은 '미배정 구입잔량'이 아니라 '그 사람의 재고'다.
    이후 그 lot이 얼마나 팔렸는지는 재고 장부가 따로 관리한다 — 여기서는
    입고량(qty_in)을 그대로 뺀다. 잔량(qty_left)을 빼면 팔린 만큼이 다시
    미배정 잔량으로 살아나는 놓치가 생긴다.
    """
    out = {}
    try:
        from db_inventory import _conn as _iconn, _ensure_tables as _iens
        c = _iconn(); _iens(c)
        # status를 안 보면 취소한 lot까지 계속 빼서, 입고를 되돌려도 배정 대기가
        # 안 돌아온다. ACTIVE인 것만 '누군가의 재고'로 친다.
        q = ("SELECT product_no, SUM(qty_in) FROM inventory_lots "
             "WHERE memo LIKE '영수증정산%' AND status='ACTIVE' AND received_at <= ?"
             + (" AND received_at >= ?" if start else "") + " GROUP BY product_no")
        args = (str(date_upto), str(start)) if start else (str(date_upto),)
        for pn, units in c.execute(q, args):
            pn = _norm(pn)
            if pn:
                out[pn] = out.get(pn, 0) + int(units or 0)
        c.close()
    except Exception:
        # 조용히 {}를 돌려주면 '이미 입고한 만큼'을 못 빼서 배정 화면이 같은
        # 수량을 다시 보여 주고, 누를 때마다 재고가 쌓인다. 부르는 쪽이 알 수
        # 있게 표시를 남긴다.
        return {'_error': 1}
    return out


def unapplied_receipt_dates(date_upto=None, days=45):
    """영수증은 올렸는데 정산이 적용되지 않은 날짜들. [(날짜, 품목수), ...]

    '정산 요청'을 누르지 않으면 정산 원장(settle_item)에 아무것도 안 남고,
    그날 산 것이 통째로 재고로 잡힌다. 재고가 실제보다 부풀어 보이는 원인 1위다.
    """
    from datetime import datetime as _dt, timedelta as _td

    _upto = str(date_upto or _dt.now().strftime("%Y-%m-%d"))
    _from = (_dt.strptime(_upto, "%Y-%m-%d") - _td(days=int(days))).strftime("%Y-%m-%d")
    _start = get_settle_start_date()
    if _start and _start > _from:
        _from = _start

    _rc = {}
    from db_stats import _receipt_conn
    _c = _receipt_conn()
    for d, n in _c.execute(
            "SELECT receipt_date, COUNT(*) FROM receipt_items "
            "WHERE receipt_date BETWEEN ? AND ? GROUP BY receipt_date", (_from, _upto)):
        _rc[_norm(d)] = int(n or 0)
    _c.close()
    if not _rc:
        return []

    # 출고 기준 정산은 주문일이 영수증일과 하루쯤 어긋난다(마감 후 주문이
    # 다음날 출고). 그래서 ±1일 안에 적용 기록이 있으면 적용된 것으로 본다.
    _sd = set()
    try:
        import db_settle as _dsx
        from datetime import timedelta as _td2
        c = _dsx._conn(); _dsx.ensure(c)
        for (d,) in c.execute(
                # 직접구매자가 자기 영수증으로 정산한 날을 '관리자 영수증 적용됨'으로
                # 보면, 관리자가 정산을 빼먹은 날이 경고에서 사라진다.
                "SELECT DISTINCT settle_date FROM settle_item "
                "WHERE settle_date BETWEEN ? AND ? AND COALESCE(source,'') <> 'self'",
                ((_dt.strptime(_from, "%Y-%m-%d") - _td2(days=2)).strftime("%Y-%m-%d"),
                 (_dt.strptime(_upto, "%Y-%m-%d") + _td2(days=2)).strftime("%Y-%m-%d"))):
            _s = _norm(d)
            if not _s:
                continue
            try:
                _b = _dt.strptime(_s, "%Y-%m-%d")
            except ValueError:
                continue
            for _k in (-1, 0, 1):
                _sd.add((_b + _td2(days=_k)).strftime("%Y-%m-%d"))
        c.close()
    except Exception:
        return []

    return sorted(((d, n) for d, n in _rc.items() if d and d not in _sd), reverse=True)


def get_stock_status(date_upto=None):
    """현재 구입재고 현황 — 입고·사용·잔량·재고금액.

    build_stock_pool은 '남은 것'만 돌려주는데, 현황 화면은 입고/사용까지
    보여야 실물과 대조할 수 있다. 같은 원천(영수증 이력·정산 기록)을 쓰되
    차감 전 값도 함께 낸다.
    반환: [{costco_no, name, price, units_in, units_used, units_assigned,
              units_returned, units_left, amount}]
           units_assigned = 사용자 재고로 배정해 넘긴 수량
           units_returned = 잘못 사서 반품요청한 수량 (매장으로 돌아갈 물건)
    """
    from datetime import datetime as _dt
    from db import get_shared_products

    d = str(date_upto or _dt.now().strftime("%Y-%m-%d"))
    start = get_settle_start_date()

    split_by = {}
    for sp in (get_shared_products() or []):
        pn = _norm(sp.get('product_no'))
        if pn:
            split_by[pn] = max(1, int(sp.get('split_qty') or 1))

    # 영수증은 auth.db 공용이다. 예전엔 사용자 DB를 전부 훑어서 개인이
    # 옛 영수증 페이지로 올린 것까지 공용 재고에 섞였다.
    pool = {}
    from db_stats import _receipt_conn
    conn = _receipt_conn()
    if start:
        rows = conn.execute(
            "SELECT product_no,product_name,unit_price,qty,receipt_date FROM receipt_items "
            "WHERE receipt_date <= ? AND receipt_date >= ?", (d, start)).fetchall()
    else:
        rows = conn.execute(
            "SELECT product_no,product_name,unit_price,qty,receipt_date FROM receipt_items "
            "WHERE receipt_date <= ?", (d,)).fetchall()
    conn.close()
    for r in rows:
        pn = _norm(r['product_no'])
        if not pn:
            continue
        e = pool.setdefault(pn, {'costco_no': pn, 'name': '', 'price': 0,
                                 'units_in': 0, 'units_used': 0, 'date': ''})
        e['units_in'] += int(r['qty'] or 0) * split_by.get(pn, 1)
        rd = _norm(r['receipt_date'])
        if rd >= e['date']:
            e['price'] = int(r['unit_price'] or 0)
            e['name'] = _norm(r['product_name'])
            e['date'] = rd

    try:
        import db_settle as _dsx
        c = _dsx._conn(); _dsx.ensure(c)
        # 입고와 사용의 소분 기준을 맞춘다 — build_stock_pool과 같은 규칙.
        # 공유DB 소분수가 1인데 정산에는 24로 기록돼 있으면 입고만 1배로 세어
        # '사용량이 입고량을 넘었다'가 된다.
        for _pn3, _sq3 in _settled_split_map(c, d, start).items():
            if _pn3 in pool and _sq3 > split_by.get(_pn3, 1):
                pool[_pn3]['units_in'] = int(
                    pool[_pn3]['units_in'] / max(1, split_by.get(_pn3, 1)) * _sq3)
                split_by[_pn3] = _sq3
        # 온라인몰 직배송은 내 영수증에서 나간 물건이 아니다 — build_stock_pool과
        # 같은 규칙을 쓴다. 안 그러면 두 화면의 잔량이 서로 다르게 나온다.
        q = ("SELECT product_no, SUM(qty * COALESCE(NULLIF(pack,0),1)) FROM settle_item "
             "WHERE COALESCE(source,'') NOT IN ('online','self') AND settle_date <= ?"
             + (" AND settle_date >= ?" if start else "") + " GROUP BY product_no")
        for pn, used in c.execute(q, (d, start) if start else (d,)):
            pn = _norm(pn)
            if pn in pool:
                pool[pn]['units_used'] += int(used or 0)
        c.close()
    except Exception:
        pass

    # 배정 — 사용자 재고로 넘긴 수량은 더 이상 미배정 구입잔량이 아니다.
    # 이걸 안 빼서 '배정했는데 구입재고가 그대로'라는 질문이 계속 나왔다.
    _lots = receipt_lot_units(d, start=start)
    _lots_err = bool(_lots.get('_error'))
    # 반품요청 — 매장으로 돌아갈 물건이라 잔량에서 뺀다. 안 빼면 현황에는
    # 있는데 창고에는 없는 수량이 남아 실물 대조가 영원히 안 맞는다.
    _rets = return_request_units(d, start=start)

    out = []
    for e in pool.values():
        # 배정분을 못 읽었으면 '모른다'를 0으로 읽지 않는다 — 화면이 그 사실을
        # 보고 경고할 수 있게 표시를 함께 싣는다.
        assigned = int(_lots.get(e['costco_no'], 0) or 0)
        returned = int(_rets.get(e['costco_no'], 0) or 0)
        left = e['units_in'] - e['units_used'] - assigned - returned
        sq = split_by.get(e['costco_no'], 1)
        out.append({**e, 'units_assigned': assigned, 'units_returned': returned,
                    'units_left': left, 'split_qty': sq,
                    'lots_error': _lots_err,
                    'amount': max(0, left) * (e['price'] // max(1, sq))})
    out.sort(key=lambda x: -x['amount'])
    return out


def get_settled_order_keys():
    """이미 다른 배치에서 정산된 (사용자, 주문번호) 집합.

    조회 범위를 전날까지 넓히면 어제 이미 정산한 주문이 다시 잡혀 구입가가
    두 번 덮어써진다. 그걸 막는 제외 목록.
    """
    try:
        import db_settle as _dsx
        return _dsx.settled_order_keys()
    except Exception:
        return set()


SELF_PURCHASE_KEY = 'self_purchase'      # '1' = 직접구매(대행 아님)


@_run_memo
def is_self_purchase(username):
    """직접 매장에서 사는 계정인가 — 구매대행이 아니라 정산·청구 대상이 아니다."""
    try:
        from db import get_setting
        return str(get_setting(username, SELF_PURCHASE_KEY) or '').strip() == '1'
    except Exception:
        return False


def matchable_users():
    """영수증 매칭·재고 정리 대상 — 관리자만 뺀다.

    '직접구매' 계정도 여기 들어간다. 그 사람도 코스트코에서 산 물건을 발송하고
    남은 것은 재고로 남기 때문이다. 영수증을 올려 발송건에 붙이고 잔량을 재고로
    넣는 일은 청구와 무관하게 필요하다 — 주문 구입가(수익계산)와 재고 차감의
    근거가 여기서 나온다.

    예전에는 매칭 대상과 청구 대상을 billable_users() 하나로 묶어 놨다. 그래서
    직접구매로 표시된 계정은 영수증을 올려도 매칭 후보에조차 못 들어갔고,
    그 사람이 산 물건이 통째로 '배정 대기' 재고로 남았다.
    """
    return [u['username'] for u in (get_all_users() or []) if not u.get('is_admin')]


def billable_users():
    """**청구** 대상 사용자 — 관리자와 '직접구매' 계정을 뺀다.

    직접 사는 사람은 자기 돈으로 자기가 산 것이라 청구할 것이 없다.
    매칭까지 막으면 안 된다 — 그건 matchable_users()가 판단한다.
    """
    return [u for u in matchable_users() if not is_self_purchase(u)]


SETTLE_INCLUDE_SELF_KEY = 'settle_include_self_dates'   # 직접구매 발송건도 모을 정산일들(쉼표)


def include_self_dates():
    """직접구매 계정 발송건까지 모으기로 한 정산일들."""
    try:
        from db import get_global_setting
        return {d.strip() for d in str(get_global_setting(SETTLE_INCLUDE_SELF_KEY) or '').split(',')
                if d.strip()}
    except Exception:
        return set()


def set_include_self(the_date, on):
    """그 정산일에 직접구매 계정 발송건을 모을지 켜고 끈다(최근 60개 날짜만 보관)."""
    from db import set_global_setting
    _d = include_self_dates()
    (_d.add if on else _d.discard)(str(the_date)[:10])
    set_global_setting(SETTLE_INCLUDE_SELF_KEY, ','.join(sorted(_d)[-60:]))


@_run_memo
def settle_users(the_date=None):
    """관리자 영수증 정산이 **발송건을 모으는** 대상.

    직접구매 계정은 자기가 사서 자기가 보낸다 — 그 발송건은 관리자 영수증과
    맞출 것이 없다. 같이 모으면 그날 발송 목록이 그 사람 건으로 채워지고
    (tblue 하루 10여 건), 안 붙은 발송건이 남아 정산 요청이 잠기며, 잘못 붙으면
    자기가 산 물건이 대리구매로 청구된다. 그래서 기본으로 뺀다.
    관리자가 대신 사 준 날(대리구매)만 그 정산일에 한해 켠다 — set_include_self.
    본인 영수증 정산(self_receipt_page)은 users를 직접 넘기므로 영향이 없다.
    """
    _us = matchable_users()
    if the_date and str(the_date)[:10] in include_self_dates():
        return _us
    return [u for u in _us if not is_self_purchase(u)]


def undispatched_orders(username, the_date):
    """그날 주문 중 **아직 한 번도 발송되지 않은** 건.
    [{order_no, recipient, product_name, qty, ...}]

    송장을 안 올리는 계정이 있어 그 사람 몫이 통째로 매칭에서 빠진다.
    관리자가 직접 발송처리할 수 있게 목록을 낸다.

    발송 여부는 **날짜를 보지 않고** 판단한다. 전에는 그날 dispatch_log만 봐서,
    12일 주문을 13일에 보내면 12일 화면에서 영영 '송장등록 안 됨'으로 남았다
    (실측: 이미 발송된 건이 미등록 목록에 그대로 떴다). 주문은 하루 뒤에
    나가는 일이 흔하므로, 어느 날짜로든 발송 기록이 있으면 미등록이 아니다.
    """
    try:
        conn = get_user_db(username)
    except Exception:
        return []
    try:
        _done = {str(r[0]) for r in conn.execute(
            "SELECT DISTINCT order_no FROM dispatch_log "
            "WHERE TRIM(COALESCE(order_no,''))<>''")}
    except Exception:
        _done = set()
    try:
        _cols = {r[1] for r in conn.execute("PRAGMA table_info(daily_orders)")}
        _sel = ["order_no", "product_name"]
        for _c in ("recipient", "qty", "settlement", "costco_no", "product_no"):
            _sel.append(_c if _c in _cols else "'' AS %s" % _c)
        rows = conn.execute(
            "SELECT %s FROM daily_orders WHERE order_date=? ORDER BY id"
            % ", ".join(_sel), (str(the_date),)).fetchall()
    except Exception:
        rows = []
    conn.close()
    out = []
    for r in rows:
        _o = str(r['order_no'] or '').strip()
        if not _o or _o in _done:
            continue
        out.append({'order_no': _o, 'recipient': str(r['recipient'] or ''),
                    'product_name': str(r['product_name'] or ''),
                    'qty': int(r['qty'] or 1) if str(r['qty'] or '').strip() else 1,
                    'settlement': int(r['settlement'] or 0)
                    if str(r['settlement'] or '').strip() else 0,
                    'costco_no': str(r['costco_no'] or ''),
                    # 네이버번호 — 조회는 하면서 안 내보내고 있었다. 온라인몰
                    # 지정이 이 값을 청구 행에 싣는데 늘 비어 있었다.
                    'product_no': str(r['product_no'] or '')})
    return out


def dispatch_coverage(the_date, users=None):
    """그날 사용자별 (주문 수, 발송 수). 매칭의 입력이 있는지 보는 값이다.

    영수증↔발송 매칭은 발송 기록이 있어야 성립한다. 없으면 매칭이 아니라
    관리자 수작업이 된다. 어느 사용자가 비어 있는지 먼저 보여야 한다.
    반환: [{'username','orders','dispatched'}] — 주문이나 발송이 있는 사용자만
    """
    if users is None:
        users = settle_users(the_date)   # 직접구매 계정 발송건은 기본으로 안 모은다
    out = []
    for u in users:
        try:
            conn = get_user_db(u)
            _o = conn.execute("SELECT COUNT(*) FROM daily_orders WHERE order_date=?",
                              (str(the_date),)).fetchone()[0]
            try:
                _d = conn.execute(
                    "SELECT COUNT(*) FROM dispatch_log "
                    "WHERE substr(dispatched_at,1,10)=?", (str(the_date),)).fetchone()[0]
            except Exception:
                _d = 0
            conn.close()
        except Exception:
            continue
        if _o or _d:
            out.append({'username': u, 'orders': int(_o or 0), 'dispatched': int(_d or 0)})
    return sorted(out, key=lambda x: -x['orders'])


def build_shopping_bridge(order_date, users=None):
    """그날 장보기 제출목록 → {username: {네이버번호: 코스트코번호}} + 이름 후보.

    이게 핵심 브리지다. 장보기 목록은 '그날 각 사용자가 실제로 사야 했던 상품'을
    코스트코번호와 네이버상품번호로 나란히 들고 있다(8/31 실측: oxo 18품목 중
    코스트코번호 15·네이버번호 18, tblue 20품목 중 8·20). 제품DB 매핑률이 20%대라
    번호 브리지가 자주 끊기는데, 장보기 목록이 그 공백을 그날치로 메운다.

    Returns: {username: {'nv2cno': {네이버번호: 코스트코번호},
                         'items': [{costco, naver, name, qty}...]}}
    """
    import json as _json
    out = {}
    try:
        from db import get_shopping_submissions_detail
        subs = get_shopping_submissions_detail(str(order_date), str(order_date)) or []
    except Exception:
        return out
    for s in subs:
        uname = _norm(s.get('username'))
        if users is not None and uname not in set(users):
            continue
        try:
            items = _json.loads(s.get('items_json') or '[]')
        except Exception:
            items = []
        nv2cno, lst = {}, []
        for it in items:
            if not isinstance(it, dict):
                continue
            cno = _norm(it.get('코스트코상품번호'))
            nv = _norm(it.get('네이버상품번호'))
            nm = _norm(it.get('상품명'))
            if cno and nv:
                nv2cno.setdefault(nv, cno)
            if cno or nv:
                lst.append({'costco': cno, 'naver': nv, 'name': nm,
                            'qty': int(it.get('주문수량') or 0)})
        if nv2cno or lst:
            out[uname] = {'nv2cno': nv2cno, 'items': lst}
    return out


def allocate_dispatched_to_receipt(receipt_items, dispatch_date, users=None,
                                   shopping_date=None, exclude_orders=None,
                                   stock_pool=None, defer_stock=False,
                                   settled_qty=None):
    """오늘 출고된 주문 × 오늘 영수증 × 그날 장보기 목록 — 3자 매칭.

    settled_qty: {(사용자, 주문번호): (다른 날 정산된 수량, 금액)} — 주면, 이미
      정산된 주문이라도 **주문 수량이 남아 있으면 남은 수량만큼** 다시 매칭한다.
      한 주문을 여러 날에 나눠 보낸 경우다(2개 주문을 하루 한 상자씩). 안 주면
      종전대로 정산된 주문은 통째로 건너뛴다.

    정산 대상은 '오늘 일괄발송(출고)한 주문'이다. 돈이 나가는 시점이 발송이고,
    수익계산도 dispatch_log 기준이라 기준이 일치한다. 결제일(order_date)로 잡으면
    마감 이후 주문이 다음날 출고되는 실제 흐름과 어긋나 매칭이 대량으로 깨졌다.

    주문 1건당 매칭 순서:
      ① 장보기 브리지 — 출고건 네이버번호 → 그날 장보기 항목의 코스트코번호
      ② 제품DB 매핑   — products.naver_* → product_no
      ③ 이름 유사도   — 출고 상품명 ↔ 영수증 상품명 (≥ NAME_MATCH_MIN)
      ④ 재고 이월     — 과거 구매분(stock_pool)에서 차감
                       (defer_stock=True면 건너뛴다 — 화면이 AI 매칭을 돌린 뒤
                        남은 것에만 이월을 적용한다. 오늘 영수증이 과거 재고보다
                        먼저여야 엉뚱한 단가가 붙지 않는다.)

    Returns: allocate_receipt_to_orders와 동일한 형태(rows/unmatched_*/user_summary).
    """
    from db import get_dispatched_orders_with_details

    price_by_costco, name_by_costco, qty_by_costco = {}, {}, {}
    for it in (receipt_items or []):
        cno = _norm(it.get('상품번호'))
        if not cno:
            continue
        try:
            up = int(float(it.get('단가') or 0))
        except (TypeError, ValueError):
            up = 0
        if up > 0:
            price_by_costco[cno] = up
            # 같은 상품이 영수증에 여러 줄로 찍히기도 한다 — 합산한다
            try:
                qty_by_costco[cno] = qty_by_costco.get(cno, 0) + max(
                    1, int(float(it.get('수량') or 1)))
            except (TypeError, ValueError):
                qty_by_costco[cno] = qty_by_costco.get(cno, 0) + 1
            name_by_costco[cno] = _norm(it.get('상품명'))

    if users is None:
        users = settle_users(dispatch_date)   # 직접구매 계정 발송건은 기본으로 안 모은다
    bridge = build_shopping_bridge(shopping_date or dispatch_date, users=users)
    _ritems = [{'costco': c, 'name': name_by_costco.get(c, ''), 'price': price_by_costco[c]}
               for c in price_by_costco]
    _excl = exclude_orders if exclude_orders is not None else set()

    rows, matched_costco, unmatched_orders = [], set(), []
    # 발송할 때 **본인 재고에서 이미 빠진** 주문 — 영수증에 붙이면 안 된다.
    #   붙이면 재고도 빠지고 영수증가로도 청구돼 이중이 된다. 또 그날 영수증 수량을
    #   먹어 '영수증보다 많이 나간 주문'으로 잘못 잡혔다(10/22 이수진 그릭요거트).
    #   본인이 낸 재고(결제됨)면 0원, 미결제 재고면 그 구입가로 청구한다.
    _own_out = {}
    try:
        from db_inventory import _conn as _iconn
        _ic = _iconn()
        for _m in _ic.execute(
                "SELECT seller, order_no, product_no, SUM(qty) q, MAX(unit_cost) c "
                "FROM inventory_moves WHERE is_cross=0 AND owner=seller "
                "AND COALESCE(platform,'') NOT IN ('settle') AND order_no NOT LIKE 'ADJ-%' "
                "GROUP BY seller, order_no, product_no"):
            _own_out[(str(_m['seller']), _norm(_m['order_no']))] = (
                _norm(_m['product_no']), int(_m['q'] or 0), int(_m['c'] or 0))
        _ic.close()
    except Exception:
        _own_out = {}
    # 판매자 **본인 재고**(직접 사서 넣은 것) — 발송 뒤에 입고해 발송 때 못 뺀 경우가 있다
    #   (10/23 이수진: 17:22 입고, 18:41 발송인데 주문 번호가 옛 번호라 차감 안 됨).
    #   본인 재고가 있으면 영수증보다 먼저 본인 재고에서 나간 것으로 본다.
    _own_left = {}
    try:
        from db_inventory import _conn as _iconn2
        _ic2 = _iconn2()
        for _l in _ic2.execute("SELECT owner, product_no, SUM(qty_left) q FROM inventory_lots "
                               "WHERE status='ACTIVE' AND qty_left>0 GROUP BY owner, product_no"):
            _own_left[(str(_l['owner']), _norm(_l['product_no']))] = int(_l['q'] or 0)
        _ic2.close()
    except Exception:
        _own_left = {}
    for uname in users:
        try:
            disp = get_dispatched_orders_with_details(uname, str(dispatch_date)) or []
        except Exception:
            disp = []
        if not disp:
            continue
        nmap = _naver_to_product_map(uname)
        ub = bridge.get(uname) or {'nv2cno': {}, 'items': []}
        # 주문 수집 시점에 확정해 행에 굳혀 둔 코스트코번호. 화면마다 다시
        # 매칭하면 같은 주문이 화면마다 다르게 붙으므로 이걸 1순위로 쓴다.
        _ono2cno = {}
        try:
            _c0 = get_user_db(uname)
            for _r0 in _c0.execute(
                    "SELECT order_no, COALESCE(costco_no,'') AS c FROM daily_orders "
                    "WHERE TRIM(COALESCE(costco_no,''))<>''"):
                _ono2cno[_norm(_r0['order_no'])] = _norm(_r0['c'])
            _c0.close()
        except Exception:
            _ono2cno = {}
        for o in disp:
            ono = _norm(o.get('order_no'))
            _rem = 0          # 나눠 보낸 주문의 남은 수량(0 = 해당 없음)
            if _excl and (uname, ono) in _excl:
                # 다른 날 이미 정산된 주문. 오늘도 발송 기록이 있고 주문 수량이
                # 남았으면 나눠 보낸 것이다 — 남은 수량만 다시 매칭한다.
                # (온라인몰 지정 건은 settled_qty에 없으므로 그대로 건너뛴다)
                _sq0 = (settled_qty or {}).get((uname, ono))
                _rem = (int(o.get('qty') or 1) - int(_sq0[0] or 0)) if _sq0 else 0
                if _rem <= 0:
                    continue
            onv = _norm(o.get('product_no'))
            nm = _norm(o.get('product_name'))
            prod = nmap.get(onv)
            costco_no, via = '', ''

            _own = _own_out.get((uname, ono))
            if _own and _own[1] > 0:
                _pn9, _u9, _c9 = _own
                try:
                    from db_inventory import own_unpaid_units as _ouu
                    _ou = _ouu(uname, _pn9, _u9, order_no=ono)
                    _amt9 = int(_ou.get('unpaid_amount') or 0)
                    _paid9 = int(_ou.get('paid_units') or 0)
                except Exception:
                    _amt9, _paid9 = _c9 * _u9, 0
                _sq9, _pk9 = _split_pack(prod)
                rows.append({
                    'username': uname, 'order_no': ono, 'order_date': str(dispatch_date),
                    'costco_no': _pn9, 'naver_no': onv, 'product_name': nm,
                    'qty': int(o.get('qty') or 1), 'unit_price': _c9, 'amount': _amt9,
                    'prev_cost': int(o.get('cost_price') or 0), 'via': 'stock',
                    'split_qty': _sq9, 'pack': _pk9,
                    # 0원이어도 원장에 남게(본인 재고는 to_ledger_rows가 받아 준다).
                    # 이미 차감됐으니 정산 확정 때 다시 빼지 않는다(멱등).
                    'stock_owner': uname,
                    'memo': ('본인 재고 출고(발송 때 차감)'
                             + (' · 본인이 낸 재고 — 청구 없음' if _paid9 and not _amt9 else '')),
                })
                continue

            # ⓪ 주문 행에 굳어 있는 코스트코번호 — 수집 때 한 번 확정한 값
            _c0v = _norm(_ono2cno.get(ono))
            _pv = _norm((prod or {}).get('product_no'))
            if _pv and _pv != onv and _pv.isdigit() and len(_pv) <= 8:
                _c0v = _pv     # 제품DB에서 고친 번호가 수집 때 굳은 도장보다 앞선다
            if _c0v and _c0v in price_by_costco:
                costco_no, via = _c0v, 'order'
            # ① 장보기 목록 브리지 (그날 사야 했던 목록 = 영수증과 같은 근거)
            _c = _norm(ub['nv2cno'].get(onv)) if not costco_no else ''
            if _c and _c in price_by_costco:
                costco_no, via = _c, 'shopping'
            # ①-b 장보기 항목 이름으로 코스트코번호 찾기 (네이버번호가 비어 있는 제출분)
            if not costco_no and ub['items']:
                _cands = [si for si in ub['items']
                          if si['costco'] and si['costco'] in price_by_costco]
                _b, _bi = best_name_match(nm, _cands)
                if _b:
                    costco_no, via = _b['costco'], 'shopping-name'
            # ② 제품DB 매핑 → ③ 주문번호 자체
            if not costco_no:
                _c2 = _norm((prod or {}).get('product_no'))
                if _c2 in price_by_costco:
                    costco_no, via = _c2, 'number'
                elif onv in price_by_costco:
                    costco_no, via = onv, 'number'
            # ③ 영수증 상품명 유사도
            if not costco_no:
                _b, _bi = best_name_match(nm, _ritems)
                if _b:
                    costco_no, via = _b['costco'], 'name'

            qty = _rem if _rem > 0 else int(o.get('qty') or 1)
            _sq, _pk = _split_pack(prod)

            # ④ 재고 이월 — 오늘 영수증에 없으면 과거 구매분에서 찾는다.
            #   defer_stock이면 건너뛴다. 이월이 여기서 먼저 물어 가면 AI가
            #   오늘 영수증에서 찾아낼 건까지 과거 재고로 처리돼 **엉뚱한 단가**가
            #   붙는다. 실측(9/4): '오리온 닥터유 단백질바'가 영수증의
            #   닥터유프로틴바(634767·11,790원)를 두고 잘못 매핑된
            #   N.V 프로틴 바(627908·21,490원) 재고로 붙었다.
            #   오늘 영수증이 언제나 과거 재고보다 먼저다.
            if not costco_no and stock_pool and not defer_stock:
                _cand = _norm((prod or {}).get('product_no')) or onv
                if _cand not in stock_pool:
                    _pool_cands = [{'_pn': _pn, 'name': _e.get('name') or ''}
                                   for _pn, _e in stock_pool.items()]
                    _pb, _pi = best_name_match(nm, _pool_cands)
                    _cand = _pb['_pn'] if _pb else None
                if _cand and stock_pool.get(_cand, {}).get('units', 0) > 0:
                    _need = qty * int(_pk or 1)
                    if stock_pool[_cand]['units'] >= _need:
                        stock_pool[_cand]['units'] -= _need
                        rows.append({
                            'username': uname, 'order_no': ono,
                            'order_date': str(dispatch_date), 'costco_no': _cand,
                            'naver_no': onv, 'product_name': nm, 'qty': qty,
                            'unit_price': int(stock_pool[_cand].get('price') or 0),
                            'amount': _order_cost(int(stock_pool[_cand].get('price') or 0), qty, prod),
                            'prev_cost': int(o.get('cost_price') or 0), 'via': 'stock',
                            'split_qty': _sq, 'pack': _pk,
                        })
                        matched_costco.add(_cand)
                        continue

            # 본인 재고에서 나간 것으로 — 정산 확정 때 그 재고에서 뺀다(stock_owner=본인)
            _ocn = costco_no or _norm((prod or {}).get('product_no'))
            _need9 = qty * int(_pk or 1)
            if _ocn and _own_left.get((uname, _ocn), 0) >= _need9:
                _own_left[(uname, _ocn)] -= _need9
                try:
                    from db_inventory import own_unpaid_units as _ouu2
                    _ou2 = _ouu2(uname, _ocn, _need9, order_no=ono)
                    _amt2 = int(_ou2.get('unpaid_amount') or 0)
                    _paid2 = int(_ou2.get('paid_units') or 0)
                except Exception:
                    _amt2, _paid2 = 0, 0
                rows.append({
                    'username': uname, 'order_no': ono, 'order_date': str(dispatch_date),
                    'costco_no': _ocn, 'naver_no': onv, 'product_name': nm, 'qty': qty,
                    'unit_price': 0, 'amount': _amt2,
                    'prev_cost': int(o.get('cost_price') or 0), 'via': 'stock',
                    'split_qty': _sq, 'pack': _pk, 'stock_owner': uname,
                    'memo': ('본인 재고 출고' + (' · 본인이 낸 재고 — 청구 없음'
                                               if _paid2 and not _amt2 else '')),
                })
                continue

            if not costco_no:
                unmatched_orders.append({
                    'username': uname, 'order_no': ono,
                    'order_date': str(dispatch_date), 'recipient': _norm(o.get('recipient')),
                    'naver_no': onv, 'product_name': nm, 'qty': qty,
                    'prev_cost': int(o.get('cost_price') or 0),
                    'split_qty': _sq,
                    # 코스트코번호 — 영수증에서 못 찾았을 뿐 주문은 번호를 안다.
                    # 화면이 이 번호로 재고 보유자·단가를 찾는다.
                    'costco_no': (_norm((prod or {}).get('product_no'))
                                  or _norm(o.get('costco_no'))),
                })
                continue

            up = price_by_costco[costco_no]
            rows.append({
                'username': uname, 'order_no': ono, 'order_date': str(dispatch_date),
                'costco_no': costco_no, 'naver_no': onv, 'product_name': nm,
                'qty': qty, 'unit_price': up, 'amount': _order_cost(up, qty, prod),
                'prev_cost': int(o.get('cost_price') or 0), 'via': via,
                'split_qty': _sq, 'pack': _pk,
            })
            matched_costco.add(costco_no)

    unmatched = [
        {'상품번호': c, '상품명': name_by_costco.get(c, ''), '단가': price_by_costco[c],
         '영수증수량': int(qty_by_costco.get(c, 1) or 1)}
        for c in price_by_costco if c not in matched_costco
    ]
    return {'rows': rows, 'unmatched_receipt': unmatched,
            'unmatched_orders': unmatched_orders,
            'user_summary': _summarize(rows)}


def apply_stock_carry(alloc, stock_pool, users=None):
    """AI까지 돌린 뒤 **남은** 미매칭 주문만 과거 재고에서 메꾼다.

    이월은 마지막 수단이어야 한다. 먼저 물어 가면 오늘 영수증에 있는 물건까지
    과거 재고로 처리돼 그때 단가로 청구된다.
    반환: 이월로 붙인 건수
    """
    if not (alloc and stock_pool):
        return 0
    _left = []
    _added = 0
    for o in (alloc.get('unmatched_orders') or []):
        if o.get('extra'):
            _left.append(o)     # 🔁 추가 배송 — 상품명과 다른 물건일 수 있어 사람이 정한다
            continue
        nm = _norm(o.get('product_name'))
        qty = max(1, int(o.get('qty') or 1))
        _sq = max(1, int(o.get('split_qty') or 1))
        _cands = [{'costco': _pn, 'name': _e.get('name', ''), 'price': _e.get('price', 0)}
                  for _pn, _e in stock_pool.items() if _e.get('units', 0) > 0]
        _b, _bi = best_name_match(nm, _cands)
        _cand = _b['costco'] if _b else ''
        if not _cand:
            _left.append(o)
            continue
        _need = qty
        if stock_pool[_cand]['units'] < _need:
            _left.append(o)
            continue
        stock_pool[_cand]['units'] -= _need
        _price = int(stock_pool[_cand].get('price') or 0)
        alloc.setdefault('rows', []).append({
            'username': o.get('username', ''), 'order_no': o.get('order_no', ''),
            'order_date': o.get('order_date', ''), 'costco_no': _cand,
            'naver_no': o.get('naver_no', ''), 'product_name': o.get('product_name', ''),
            'qty': qty, 'unit_price': _price,
            'amount': (_price // _sq) * qty,
            'prev_cost': int(o.get('prev_cost') or 0), 'via': 'stock',
            'split_qty': _sq, 'pack': 1,
        })
        _added += 1
    alloc['unmatched_orders'] = _left
    if _added:
        alloc['user_summary'] = _summarize(alloc['rows'])
    return _added


def allocate_receipt_to_orders(receipt_items, date_from, date_to, users=None,
                               stock_pool=None, exclude_orders=None, basis='daily',
                               carry_days=0):
    """영수증 품목을 기간 내 모든 사용자 주문에 코스트코 상품번호로 자동배치.

    basis:
      'daily'   — daily_orders(일일 주문건). 사용자가 화면에서 보는 '그날 발송할
                  주문'과 같은 집합이다. **기본값.**
      'payment' — order_history(결제일 기준). 구버전 동작.

    왜 기본을 바꿨나: 두 테이블의 order_date 의미가 다르다.
      daily_orders   = 수집·저장한 날짜 (결제일 무시, db_orders.save_daily_orders)
      order_history  = 결제일        (db_orders.save_order_history)
    영수증은 '그날 장 본 것'이라 '그날 발송할 일일주문'에 대응하는데,
    결제일로 잘라서 대상 집합이 어긋났다. 9/1 실측:
      clglobal0919 일일주문 44건 → order_history에선 9/1 16건뿐
        (나머지는 8/31 13 · 8/30 7 · 8/29 6 · 날짜 'nan' 2)
      oxo 일일주문 13건 → 9/1 4건뿐 (9/2 5 · 9/3 1 · history에 아예 없음 3)
    즉 28건은 영수증과 매칭될 기회조차 없었다.

    carry_days:
      0보다 크면 date_from 이전 carry_days 일까지의 **아직 정산 안 된** 주문도
      후보에 넣는다(미정산 이월). 품절이라 며칠 뒤에 샀거나 주문이 밀린 건을
      잡기 위한 것이다.
      단 이월분은 **코스트코 상품번호가 정확히 일치할 때만** 붙인다.
      이름 유사도와 재고 이월은 적용하지 않는다 — 오래된 주문까지 이름으로
      붙이기 시작하면 오매칭이 급격히 는다. 이월분 미매칭은 부족분 목록에도
      넣지 않는다(원래 정산 기간 밖이라 노이즈가 된다).

    Returns:
      {
        'rows': [{username, order_no, order_date, costco_no, naver_no,
                  product_name, qty, unit_price, amount, prev_cost, via}, ...],
        'unmatched_receipt': [{상품번호, 상품명, 단가}, ...],   # 주문 못 찾은 영수증 품목
        'user_summary': {username: {amount, qty, count}},
        'carry': {'scanned': 훑은 이월 주문 수, 'matched': 이월로 붙은 수,
                  'date_from': 이월 시작일},
      }
    """
    price_by_costco, name_by_costco, qty_by_costco = {}, {}, {}
    for it in receipt_items:
        cno = _norm(it.get('상품번호'))
        if not cno:
            continue
        try:
            up = int(float(it.get('단가') or 0))
        except (TypeError, ValueError):
            up = 0
        if up > 0:
            price_by_costco[cno] = up
            # 같은 상품이 영수증에 여러 줄로 찍히기도 한다 — 합산한다
            try:
                qty_by_costco[cno] = qty_by_costco.get(cno, 0) + max(
                    1, int(float(it.get('수량') or 1)))
            except (TypeError, ValueError):
                qty_by_costco[cno] = qty_by_costco.get(cno, 0) + 1
            name_by_costco[cno] = _norm(it.get('상품명'))

    if users is None:
        users = settle_users(date_to)   # 직접구매 계정 발송건은 기본으로 안 모은다

    # 이름 폴백용 영수증 목록
    _ritems = [{'costco': c, 'name': name_by_costco.get(c, ''), 'price': price_by_costco[c]}
               for c in price_by_costco]

    _excl = exclude_orders if exclude_orders is not None else set()
    # 미정산 이월 조회 시작일 — date_from 하루 전부터 carry_days 만큼 거슬러 올라간다.
    _carry_from = ''
    if int(carry_days or 0) > 0:
        try:
            _d0 = datetime.strptime(str(date_from), "%Y-%m-%d").date()
            _carry_from = str(_d0 - timedelta(days=int(carry_days)))
            _carry_to = str(_d0 - timedelta(days=1))
        except Exception:
            _carry_from = ''
    _carry_stat = {'scanned': 0, 'matched': 0, 'date_from': _carry_from}

    rows, matched_costco, unmatched_orders = [], set(), []
    for uname in users:
        nmap = _naver_to_product_map(uname)     # 네이버번호 → 사용자 제품레코드(정확한 코스트코번호)
        _cols = ("order_no, order_date, recipient, product_no, product_name, qty, cost_price")
        try:
            conn = get_user_db(uname)
            if basis == 'payment':
                ords = conn.execute(
                    "SELECT " + _cols + " FROM order_history "
                    "WHERE order_date BETWEEN ? AND ?",
                    (date_from, date_to)
                ).fetchall()
            else:
                # 옛 행 중 order_no가 빈 것은 정산 대상에서 뺀다 — 이미 정산됐는지
                # 판별할 키가 없어 매번 다시 배치돼 이중 청구가 된다.
                ords = conn.execute(
                    "SELECT " + _cols + " FROM daily_orders "
                    "WHERE order_date BETWEEN ? AND ? AND COALESCE(order_no,'') <> ''",
                    (date_from, date_to)
                ).fetchall()
            # 미정산 이월 — 정산 기간 이전의 아직 안 붙은 주문. 번호가 정확히
            # 맞을 때만 붙이므로 오래된 주문을 훑어도 오매칭이 늘지 않는다.
            _carry = []
            if _carry_from and basis != 'payment':
                _carry = conn.execute(
                    "SELECT " + _cols + " FROM daily_orders "
                    "WHERE order_date BETWEEN ? AND ? AND COALESCE(order_no,'') <> ''",
                    (_carry_from, _carry_to)
                ).fetchall()
            elif _carry_from:
                _carry = conn.execute(
                    "SELECT " + _cols + " FROM order_history "
                    "WHERE order_date BETWEEN ? AND ?",
                    (_carry_from, _carry_to)
                ).fetchall()
            conn.close()
        except Exception:
            ords, _carry = [], []
        _seen_ono = set()
        for _is_carry, o in ([(False, _o) for _o in ords]
                             + [(True, _o) for _o in _carry]):
            _ono = _norm(o['order_no'])
            # 같은 주문이 기간 내 여러 날짜에 저장돼 있으면 한 번만 배치한다
            if _ono and _ono in _seen_ono:
                continue
            if _ono:
                _seen_ono.add(_ono)
            # 이미 정산된 주문은 후보에서 뺀다 (구입가 이중 반영 방지)
            if _excl and (uname, _ono) in _excl:
                continue
            onv = _norm(o['product_no'])
            nm = _norm(o['product_name'])
            prod = nmap.get(onv)
            via = 'number'
            # ① 코스트코번호 브리지 — 제품레코드의 product_no (정확) → 없으면 주문번호 자체
            costco_no = _norm((prod or {}).get('product_no'))
            if costco_no not in price_by_costco:
                costco_no = onv if onv in price_by_costco else ''
            if _is_carry:
                # 이월분(정산 기간 밖)은 번호가 정확히 맞을 때만 붙인다.
                # 이름 유사도까지 허용하면 오래된 주문에 엉뚱하게 붙는다.
                _carry_stat['scanned'] += 1
                if costco_no not in price_by_costco:
                    continue                    # 부족분 목록에도 넣지 않는다
                via = 'carry'
                _carry_stat['matched'] += 1
            # ② 상품명 유사도 폴백 — 번호로 못 붙은 주문을 영수증 상품명과 매칭
            if not _is_carry and costco_no not in price_by_costco:
                _best, _info = best_name_match(nm, _ritems)
                if _best:
                    costco_no = _best['costco']
                    via = 'name'
            # ③ 재고 이월 — 당일 영수증에 없으면 과거 구매분(가용 재고)에서 찾는다.
            #    실제로는 며칠 전 산 걸 오늘 내보내는 일이 흔한데, 당일 영수증만
            #    보면 그게 전부 미매칭으로 남았다. 찾으면 수량을 차감해 같은 재고가
            #    두 번 쓰이지 않게 한다.
            _from_stock = None
            if not _is_carry and costco_no not in price_by_costco and stock_pool:
                _cand = _norm((prod or {}).get('product_no')) or onv
                if _cand not in stock_pool:
                    _pool_cands = [{'_pn': _pn, 'name': _e.get('name') or ''}
                                   for _pn, _e in stock_pool.items()]
                    _pb, _pi = best_name_match(nm, _pool_cands)
                    _cand = _pb['_pn'] if _pb else None
                if _cand and stock_pool.get(_cand, {}).get('units', 0) > 0:
                    _need = int(o['qty'] or 1) * int(_split_pack(prod)[1] or 1)
                    if stock_pool[_cand]['units'] >= _need:
                        stock_pool[_cand]['units'] -= _need
                        _from_stock = _cand
                        via = 'stock'

            if _from_stock is None and costco_no not in price_by_costco:
                # 미매칭 주문 — 수동/AI 매칭 후보로 반환
                unmatched_orders.append({
                    'username': uname, 'order_no': _norm(o['order_no']),
                    'order_date': _norm(o['order_date']), 'recipient': _norm(o['recipient']),
                    'naver_no': onv, 'product_name': nm, 'qty': int(o['qty'] or 1),
                    'prev_cost': int(o['cost_price'] or 0),
                    'split_qty': int((prod or {}).get('split_qty', 1) or 1),
                    # 화면이 재고 보유자·단가를 찾을 수 있게 번호를 실어 보낸다
                    'costco_no': (_norm((prod or {}).get('product_no'))
                                  or _norm(o.get('costco_no') if hasattr(o, 'get')
                                           else '')),
                })
                continue
            if _from_stock is not None:
                costco_no = _from_stock
                up = int(stock_pool[_from_stock].get('price') or 0)
            else:
                up = price_by_costco[costco_no]
            qty = int(o['qty'] or 1)
            _sq, _pk = _split_pack(prod)
            rows.append({
                'username': uname,
                'order_no': _norm(o['order_no']),
                'order_date': _norm(o['order_date']),
                'costco_no': costco_no,
                'naver_no': onv,
                'product_name': nm,
                'qty': qty,
                'unit_price': up,
                'amount': _order_cost(up, qty, prod),
                'prev_cost': int(o['cost_price'] or 0),
                'via': via,
                # 남은 재고 계산용 — 소비량 = qty × pack (소분 단위)
                'split_qty': _sq,
                'pack': _pk,
            })
            matched_costco.add(costco_no)

    unmatched = [
        {'상품번호': c, '상품명': name_by_costco.get(c, ''), '단가': price_by_costco[c],
         '영수증수량': int(qty_by_costco.get(c, 1) or 1)}
        for c in price_by_costco if c not in matched_costco
    ]
    return {'rows': rows, 'unmatched_receipt': unmatched,
            'unmatched_orders': unmatched_orders,
            'user_summary': _summarize(rows),
            'carry': _carry_stat}


def dispatch_consumption(dispatch_date, receipt_nos, matched_keys=None, users=None):
    """그날 발송했는데 정산에 안 붙은 주문의 소비량. 반환: ({코스트코번호: units}, 목록)

    실물은 이미 나갔는데 정산에서 매칭에 실패했다는 이유로 재고에 그대로
    남아 있었다. 그러면 재고가 실제보다 부풀고, 다음 날 그 재고로 다른 주문을
    메꿨다고 계산해 이중으로 쓰이게 된다.
    발송은 '물건이 나갔다'는 사실이라 매칭 성공 여부와 무관하게 차감해야 한다.

    주문 단위로 세므로 매칭된 건과 겹쳐 두 번 빠지지 않는다(matched_keys로 제외).
    코스트코번호는 주문 행에 굳혀 둔 daily_orders.costco_no를 쓴다 — 번호를
    모르는 주문은 어느 품목을 먹었는지 알 수 없으므로 세지 않는다.

    **코스트코 온라인몰 직배송 건은 세지 않는다.** 그 물건은 창고에 들어온 적이
    없다(코스트코가 고객에게 바로 보냈다). 그런데 같은 상품을 그날 매장에서도
    샀다면 코스트코번호가 겹쳐, 온라인으로 나간 건이 매장 재고를 먹은 것으로
    잡힌다. 그러면 실제로 남아 있는 재고가 장부에서 사라지고, 그만큼을 다음 날
    또 사게 된다.
    """
    from db import get_dispatched_orders_with_details
    _nos = {str(x) for x in (receipt_nos or [])}
    _mk = set(matched_keys or ())
    # 직접구매자가 자기 영수증으로 정산한 주문은 그 사람 물건이 나간 것이다.
    # 관리자 영수증 잔량에서 빼면 관리자 창고 재고가 장부에서만 사라진다.
    try:
        import db_settle as _dsx
        _c = _dsx._conn(); _dsx.ensure(_c)
        _mk |= {(_norm(r[0]), _norm(r[1])) for r in _c.execute(
            "SELECT username, order_no FROM settle_item "
            "WHERE source='self' AND order_no<>''")}
        # 본인 재고에서 나간 발송(발송 차감·재고 자동정리) — 정산에 안 붙었으면 재고 출고로
        #   본다(12/13 '영수증 정산 우선' 규칙). 영수증 잔량에서도 빼면 두 번 쓴 것이 된다.
        try:
            _mk |= {(_norm(r[0]), _norm(r[1])) for r in _c.execute(
                "SELECT seller, order_no FROM inventory_moves WHERE owner=seller "
                "AND COALESCE(is_cross,0)=0 AND order_no<>'' "
                "AND platform IN ('naver','coupang','upload','manual','reconcile',"
                "'st11','gmarket','auction')")}
        except Exception:
            pass
        _c.close()
    except Exception:
        pass
    try:
        import db_online_purchase as _op
        _online = _op.keys_all() or set()
    except Exception:
        _online = set()
    # 다른 날짜에 정산이 끝난 주문이 오늘 또 발송된 것(🔁 추가 배송)은 원래 주문으로는 세지
    #   않는다 — 그 몫은 추가 배송 행('<주문>~MMDD')이 재고 출고·금액 지정으로 따로 정한다.
    try:
        from db_settle import settled_order_keys as _sok
        _mk |= {(_norm(u), _norm(o)) for u, o in _sok(exclude_date=str(dispatch_date))}
    except Exception:
        pass
    if users is None:
        users = settle_users(dispatch_date)   # 직접구매 계정 발송건은 기본으로 안 모은다
    used, rows = {}, []
    for uname in users:
        try:
            disp = get_dispatched_orders_with_details(uname, str(dispatch_date)) or []
        except Exception:
            disp = []
        if not disp:
            continue
        try:
            conn = get_user_db(uname)
            _cno = {_norm(r['order_no']): _norm(r['c']) for r in conn.execute(
                "SELECT order_no, COALESCE(costco_no,'') AS c FROM daily_orders "
                "WHERE TRIM(COALESCE(costco_no,''))<>''")}
            conn.close()
        except Exception:
            _cno = {}
        _prods = None
        for o in disp:
            ono = _norm(o.get('order_no'))
            if (uname, ono) in _mk:
                continue                      # 정산에 이미 붙은 건 — 거기서 뺀다
            if (uname, ono) in _online:
                continue                      # 온라인몰 직배송 — 창고를 거치지 않았다
            c = _cno.get(ono, '')
            if not c or c not in _nos:
                continue
            if _prods is None:
                try:
                    _prods = _naver_to_product_map(uname)
                except Exception:
                    _prods = {}
            _p = _prods.get(_norm(o.get('product_no'))) or _prods.get(c)
            _sq, _pk = _split_pack(_p)
            _q = int(o.get('qty') or 1) * max(1, _pk)
            used[c] = used.get(c, 0) + _q
            rows.append({'username': uname, 'order_no': ono, 'costco_no': c,
                         'product_name': _norm(o.get('product_name')), 'units': _q})
    return used, rows


def day_wait_breakdown(receipt_items, rows, lots=None, returns=None):
    """그날 '배정 대기' 금액을 품목별로 쪼갠다 — 대조 화면의 숫자가 어느 물건 때문인지.

    배정 대기 = 영수증 − 영수증분 청구 − 재고로 넘김 − 반품요청 을 품목마다 계산한다.
    품목별 합이 화면의 배정 대기 금액과 같다. 마이너스 품목 = 그날 영수증보다
    많이 청구된 물건(이월분이 나갔거나 다른 상품으로 잘못 붙은 건), 플러스 = 남은 물건.
    예전엔 금액 하나와 '전체 기간' 남은 물건 목록만 보여 줘서, -41,990원이 무엇인지
    알 수 없었다(11/5 — 이디야모카블렌드 1개 값).

    rows: 배치행 — 재고 출고(stock)·온라인몰(online)은 그날 영수증 물건이 아니라 뺀다
          (대조 화면의 '영수증분 청구'와 같은 기준).
    lots: 그날 영수증으로 재고에 넣은 lot (product_no·unit_cost·qty_in)
    returns: 그날 반품요청 (costco_no·qty·amount)
    반환: [{costco_no, name, rcpt_qty, rcpt_amt, bill_qty, bill_amt, stock_qty, stock_amt,
            ret_qty, ret_amt, diff, users}] — 차액이 0이 아닌 품목만, 차액 작은 순
    """
    out = {}

    def _get(key, name=''):
        d = out.get(key)
        if d is None:
            d = out[key] = {'costco_no': key if not key.startswith('#') else '',
                            'name': name, 'rcpt_qty': 0, 'rcpt_amt': 0,
                            'bill_qty': 0, 'bill_amt': 0, 'stock_qty': 0, 'stock_amt': 0,
                            'ret_qty': 0, 'ret_amt': 0, 'users': []}
        if name and not d['name']:
            d['name'] = name
        return d

    for it in (receipt_items or []):
        c = _norm(it.get('상품번호'))
        nm = _norm(it.get('상품명'))
        q = max(1, _int(it.get('수량'), 1))
        d = _get(c or '#' + nm, nm)
        d['rcpt_qty'] += q
        d['rcpt_amt'] += _int(it.get('단가')) * q
    for r in (rows or []):
        if str(r.get('via') or '') in ('online', 'stock'):
            continue
        c = _norm(r.get('costco_no'))
        nm = _norm(r.get('product_name'))
        d = _get(c or '#' + nm, nm)
        d['bill_qty'] += _int(r.get('qty'))
        d['bill_amt'] += _int(r.get('amount'))
        _u = _s(r.get('username'))
        if _u and _u not in d['users']:
            d['users'].append(_u)
    for l in (lots or []):
        c = _norm(l.get('product_no'))
        d = _get(c or '#' + _norm(l.get('product_name')), _norm(l.get('product_name')))
        d['stock_qty'] += _int(l.get('qty_in'))
        d['stock_amt'] += _int(l.get('unit_cost')) * _int(l.get('qty_in'))
    for x in (returns or []):
        c = _norm(x.get('costco_no'))
        d = _get(c or '#' + _norm(x.get('product_name')), _norm(x.get('product_name')))
        d['ret_qty'] += _int(x.get('qty'))
        d['ret_amt'] += _int(x.get('amount'))

    res = []
    for d in out.values():
        d['diff'] = d['rcpt_amt'] - d['bill_amt'] - d['stock_amt'] - d['ret_amt']
        if d['diff']:
            res.append(d)
    res.sort(key=lambda d: d['diff'])
    return res


def receipt_overflow(receipt_items, rows, day=''):
    """영수증에 산 것보다 **많이 붙은** 품목 — 수량이 안 맞는 지점.

    왜 필요한가:
      매칭은 코스트코 상품번호만 본다. 번호가 맞으면 영수증 수량을 넘겨도
      계속 붙는다. 실측(9/1): 영수증에 이디야 1개(41,990원)뿐인데 주문 7개가
      붙어 293,930원이 청구됐다. 그날 산 것은 1개이므로 나머지 6개는
      **재고에서 나갔거나 아직 안 나간 물건**인데, 화면 어디에도 그 사실이
      드러나지 않아 그대로 청구까지 갔다.

      여기서 동작을 바꾸지는 않는다 — 초과분을 자동으로 끊으면 정상인 날
      (같은 상품을 재고로도 내보낸 날)까지 미매칭이 쏟아진다. 사실만 낸다.

    단위는 compute_leftovers와 같은 **소분 단위**:
      구입 units = 영수증 수량(팩) × split_qty
      배치 units = Σ(주문 qty × pack)

    세지 않는 것:
      · 재고 출고(stock)·온라인몰(online) — 그날 영수증으로 산 물건이 아니다.
      · 금액 직접 지정(manual) — 영수증 단가가 아니라 **사람이 정한 금액**이다.
        영수증에 없는 발송건을 '✍️ 금액 지정'으로 처리한 건이라, 영수증 수량과
        견줄 대상이 아니다.
      · **영수증에 아예 없는 상품** — 산 적이 없으니 '모자란다'가 성립하지 않는다.
        그건 '📋 영수증에 없는 발송건'이 다루는 일이고, 여기 넣으면 상품명·
        영수증 수량이 빈칸인 줄이 떠서 무슨 말인지 알 수 없다.

    반환: [{costco_no, name, unit_price, split_qty, qty_receipt,
            units_in, units_used, units_over, packs_over, amount_over,
            orders: [배치행...]}]  — 초과가 있는 품목만, 초과금액 큰 순
    """
    _EXCL = ('stock', 'online', 'manual')
    used_by, split_by, rows_by = {}, {}, {}
    # day를 주면 **이미 정산해 둔 그날 영수증분**도 센다 — 정산은 회차를 나눠 하는데
    #   지금 화면의 매칭 결과(rows)에는 이번 회차만 있다. 12/11 그릭요거트: 앞 회차에
    #   더블루샾 20개(배정 청구)를 정산하고 뒤 회차에 33개가 더 붙었는데, 뒤 회차만
    #   보면 47개 중 33개라 '초과 없음'이었다(실제 53개, 6개 초과).
    #   저장분은 끊을 수 없으므로 orders(끊을 후보)에는 넣지 않고 수량에만 더한다.
    saved_by = {}
    if day:
        try:
            import db_settle as _dsx
            _have = {(_norm(r.get('username')), _norm(r.get('order_no'))) for r in (rows or [])}
            _c = _dsx._conn(); _dsx.ensure(_c)
            try:
                for s in _c.execute(
                        "SELECT username, order_no, product_no, qty, split_qty, pack FROM settle_item "
                        "WHERE source IN ('receipt','direct') AND product_no<>'' "
                        "AND (receipt_date=? OR (COALESCE(receipt_date,'')='' AND settle_date=?))",
                        (str(day), str(day))):
                    if (_norm(s['username']), _norm(s['order_no'])) in _have:
                        continue      # 이번 회차에 다시 붙은 주문 — rows 쪽으로 센다
                    saved_by.setdefault(_norm(s['product_no']), []).append(dict(s))
            finally:
                _c.close()
        except Exception:
            saved_by = {}
    for c, _ss in saved_by.items():
        for s in _ss:
            split_by[c] = max(split_by.get(c, 1), int(s.get('split_qty') or 1))
    for r in (rows or []):
        c = _norm(r.get('costco_no'))
        if not c or str(r.get('via') or '') in _EXCL:
            continue
        split_by[c] = max(split_by.get(c, 1), int(r.get('split_qty') or 1))
        rows_by.setdefault(c, []).append(r)
    # 기준 소분 단위로 환산(compute_leftovers와 같은 셈)
    for c, _rr in rows_by.items():
        used_by[c] = int(round(sum(
            int(r.get('qty') or 0) * int(r.get('pack') or 1) * split_by[c]
            / max(1, int(r.get('split_qty') or 1)) for r in _rr)))
    saved_units = {}
    for c, _ss in saved_by.items():
        saved_units[c] = int(round(sum(
            int(s.get('qty') or 0) * int(s.get('pack') or 1) * split_by.get(c, 1)
            / max(1, int(s.get('split_qty') or 1)) for s in _ss)))
        if c in used_by:       # 이번 회차에 붙은 게 없으면 끊을 것도 없다 — 대조 안 함
            used_by[c] += saved_units[c]

    in_by, name_by, price_by, qty_by = {}, {}, {}, {}
    for it in (receipt_items or []):
        c = _norm(it.get('상품번호'))
        if not c:
            continue
        try:
            qn = int(float(it.get('수량') or 0))
        except (TypeError, ValueError):
            qn = 0
        try:
            up = int(float(it.get('단가') or 0))
        except (TypeError, ValueError):
            up = 0
        qty_by[c] = qty_by.get(c, 0) + qn
        in_by[c] = in_by.get(c, 0) + qn * max(1, split_by.get(c, 1))
        name_by[c] = name_by.get(c, '') or _norm(it.get('상품명'))
        price_by[c] = price_by.get(c, 0) or up

    out = []
    for c, used in used_by.items():
        if c not in in_by:
            continue          # 영수증에 없는 상품 — 이 대조의 대상이 아니다
        _in = int(in_by.get(c, 0))
        over = used - _in
        if over <= 0:
            continue
        _sq = max(1, split_by.get(c, 1))
        # 초과 금액 — 나중에 붙은 행부터 초과분만큼 떼어 낸 합. 뒤엣것부터 보는
        # 이유는 앞 행이 대개 그날 영수증으로 실제 나간 건이기 때문이다.
        _left, _amt, _hit = over, 0, []
        for r in reversed(rows_by.get(c, [])):
            if _left <= 0:
                break
            _u = int(round(int(r.get('qty') or 0) * int(r.get('pack') or 1) * _sq
                           / max(1, int(r.get('split_qty') or 1))))
            _amt += int(r.get('amount') or 0) if _u <= _left else int(
                int(r.get('amount') or 0) / max(1, _u) * _left)
            _hit.append(r)
            _left -= _u
        out.append({
            'costco_no': c, 'name': name_by.get(c, ''),
            'unit_price': int(price_by.get(c, 0)), 'split_qty': _sq,
            'qty_receipt': int(qty_by.get(c, 0)),
            'units_in': _in, 'units_used': used, 'units_over': over,
            'packs_over': round(over / _sq, 2), 'amount_over': _amt,
            'orders': _hit, 'units_saved': int(saved_units.get(c, 0)),
        })
    out.sort(key=lambda d: -d['amount_over'])
    return out


def compute_leftovers(receipt_items, rows, extra_used=None):
    """영수증 구매수량에서 배치된 주문 소비량을 빼 '남은 수량'을 낸다.

    단위는 재고원장(db_inventory)과 같은 **소분 단위**:
      입고 units = 영수증 수량(팩) × split_qty
      소비 units = Σ(주문 qty × pack)
    둘 다 정수라 잔량도 정수로 떨어진다. 팩의 배수가 아닐 수 있다
    (1팩을 4소분해 2개만 팔면 2소분 = 0.5팩 잔량).

    반환: [{costco_no, name, unit_price, qty_receipt, split_qty,
            units_in, units_used, units_left, packs_left}]  (남은 게 있는 품목만)
    """
    split_by = {}
    _use = []
    for r in rows or []:
        c = _norm(r.get('costco_no'))
        if not c:
            continue
        # 코스트코 온라인몰 직배송분은 이 영수증으로 산 물건이 아니다. 같은 상품을
        # 그날 매장에서도 샀으면 번호가 겹쳐, 온라인으로 나간 수량만큼 매장 잔량이
        # 사라진다 — 실물은 창고에 그대로 남아 있는데 장부에서만 없어진다.
        # 재고 출고(본인·남의 재고·과거 구매분)도 이 영수증 물건이 아니다(10/23 이수진).
        if str(r.get('via') or '') in ('online', 'stock'):
            continue
        _use.append((c, r))
        # 같은 상품인데 사용자마다 소분 수가 다르면 큰 값을 기준으로 잡는다.
        # 작게 잡으면 입고량이 과소계산돼 있지도 않은 부족분이 생긴다.
        split_by[c] = max(split_by.get(c, 1), int(r.get('split_qty') or 1))
    # 소비량은 **기준 소분 단위로 환산**한다. 소분 2로 파는 주문이 하나 섞이면 기준이
    #   2가 되는데, 통째로 파는 주문(소분 1)을 1개로 세면 잔량이 부풀었다
    #   (10/23 KS그릭요거트 6개 중 5개 나갔는데 '남은 3개').
    used_by = {}
    for c, r in _use:
        _rs_ = max(1, int(r.get('split_qty') or 1))
        _u = int(r.get('qty') or 0) * int(r.get('pack') or 1)
        used_by[c] = used_by.get(c, 0) + _u * split_by[c] / _rs_
    # 발송은 했는데 정산에 못 붙은 건도 실물은 나간 것이다 — 재고에서 뺀다.
    for c, u in (extra_used or {}).items():
        c = _norm(c)
        if c:
            used_by[c] = used_by.get(c, 0) + int(u or 0)

    # 같은 상품번호가 표에 여러 줄로 들어올 수 있어 먼저 합산한다.
    agg = {}
    for it in receipt_items or []:
        c = _norm(it.get('상품번호'))
        if not c:
            continue
        try:
            up = int(float(it.get('단가') or 0))
        except (TypeError, ValueError):
            up = 0
        try:
            qn = int(it.get('수량') or 0)
        except (TypeError, ValueError):
            qn = 0
        if qn <= 0 or up <= 0:
            continue
        a = agg.setdefault(c, {'name': _norm(it.get('상품명')), 'unit_price': up, 'qty': 0})
        a['qty'] += qn
        if not a['name']:
            a['name'] = _norm(it.get('상품명'))

    out = []
    for c, a in agg.items():
        sq = split_by.get(c, 1)
        units_in = a['qty'] * sq
        units_used = int(round(used_by.get(c, 0)))
        units_left = units_in - units_used
        if units_left <= 0:
            continue
        out.append({
            'costco_no': c, 'name': a['name'], 'unit_price': a['unit_price'],
            'qty_receipt': a['qty'], 'split_qty': sq,
            'units_in': units_in, 'units_used': units_used, 'units_left': units_left,
            'packs_left': units_left / sq,
        })
    out.sort(key=lambda x: -x['units_left'] * x['unit_price'])
    return out


def _summarize(rows):
    user_summary = {}
    for r in rows:
        s = user_summary.setdefault(r['username'], {'amount': 0, 'qty': 0, 'count': 0})
        s['amount'] += r['amount']
        s['qty'] += r['qty']
        s['count'] += 1
    return user_summary


# ── 영수증 판독·정리 (관리자 영수증 정산 · 직접구매 · 자동정산 공용) ──
def _s(v):
    return str(v or '').strip()


def _int(v, default=0):
    """칸 값 → int. 빈 칸이 NaN으로 들어와도 default로 받는다."""
    try:
        f = float(v or 0)
    except (TypeError, ValueError):
        return default
    return default if f != f else int(f)


def _receipt_nos(lines, date=None):
    return {str(x.get('상품번호') or '').strip() for x in (lines or [])
            if str(x.get('상품번호') or '').strip()
            and (not date or str(x.get('receipt_date') or '')[:10] in ('', date))}


def same_receipt_nos(a, b):
    """두 판독의 상품번호 묶음이 같은 영수증인가 — 작은 쪽의 절반 이상(최소 2개, 1품목
    영수증이면 1개)이 겹치면 같은 영수증을 다시 찍은 것으로 본다. 다른 영수증이 한두
    품목 겹치는 것(같은 날 두 번 장 봄)은 이 기준에 안 걸린다."""
    if not a or not b:
        return False
    n = len(a & b)
    m = min(len(a), len(b))
    if m == 1 and max(len(a), len(b)) > 1:
        # 1품목 영수증 하나가 긴 영수증의 한 품목과 겹치는 건 '같은 영수증'의 증거가 아니다
        # (11/11 요거트 1품목 영수증이 첫 줄이 요거트인 긴 영수증을 덮어씀)
        return False
    return n >= min(2, m) and n * 2 >= m


def _sig_parts(r):
    """reads의 sig 문자열 'date|time|total|txn|승인|회원' → (total, (txn, 승인, 회원)).
    없는 칸은 0/''."""
    p = str(r.get('sig') or '').split('|')
    try:
        t = int(p[2]) if len(p) > 2 else 0
    except ValueError:
        t = 0
    return t, tuple(p[i] if len(p) > i else '' for i in (3, 4, 5))


def _maybe_same_receipt(a, b):
    """둘 다 읽힌 결제금액이나 거래번호가 **다르면** 절대 같은 영수증이 아니다.

    11/11: 요거트 1품목 영수증(25,580원)과 긴 영수증(533,180원 · 첫 줄이 같은 요거트)이
    상품번호가 '겹친다'는 이유로 같은 영수증이 돼 덮어써졌고, 같은 시각·같은 금액의
    요거트 영수증 2장도 하나로 합쳐졌다(51,160원 누락).
    """
    ta, xa = _sig_parts(a)
    tb, xb = _sig_parts(b)
    if _ids_differ(xa, xb):
        return False
    if ta and tb and ta != tb:
        return False
    return True


def compose_photo_reads(base, reads):
    """사진 판독 결과를 표에 **덮어쓴다** — 반환: (표 줄 목록, 알림[]).

    예전엔 사진을 읽을 때마다 앞 표에 수량을 더했다. 같은 영수증인지는
    구매일·시각·결제금액이 똑같을 때만 알아봐서, 같은 영수증을 다시 찍어 한 군데만
    다르게 읽혀도(시각·합계 오독) 수량이 두 배가 됐고, 불러온 저장 영수증 위에 사진을
    읽어도 더해졌다(11/10 '덮어쓰지 않고 합쳐진다').

    base:  사진을 읽기 전의 표(PDF·불러온 저장 영수증)
    reads: 지금 올라 있는 사진의 판독 [{name, sig, date, lines}] — 올린 순서
    · 같은 영수증(서명이 같거나 상품번호가 절반 이상 겹침)을 두 번 읽었으면 나중 것만 쓴다.
    · base에 같은 날짜·같은 영수증이 있으면 그 상품 줄을 사진 값으로 바꾼다.
    · 다른 영수증이면 그대로 더한다(하루에 영수증이 여러 장인 경우).
    """
    notes, kept = [], []
    for r in reads or []:
        rn = _receipt_nos(r.get('lines'))
        for k in list(kept):
            if r.get('date') and k.get('date') and r['date'] != k['date']:
                continue
            if not _maybe_same_receipt(r, k):
                continue
            if (r.get('sig') and r.get('sig') == k.get('sig')) or same_receipt_nos(rn, _receipt_nos(k.get('lines'))):
                kept.remove(k)
                notes.append(f"🔁 {r.get('name')} — 앞 사진({k.get('name')})과 같은 영수증이라 새 판독으로 바꿨습니다(수량을 더하지 않음)")
        kept.append(r)
    base = list(base or [])
    for r in kept:
        rn = _receipt_nos(r.get('lines'))
        bn = _receipt_nos(base, r.get('date'))
        if rn and same_receipt_nos(rn, bn):
            _d = r.get('date') or ''
            _cut = rn & bn
            base = [x for x in base
                    if not (str(x.get('상품번호') or '').strip() in _cut
                            and (not _d or str(x.get('receipt_date') or '')[:10] in ('', _d)))]
            notes.append(f"🔁 {r.get('name')} — 표에 있던 같은 영수증 {len(_cut)}품목을 새 판독값으로 덮어썼습니다")
    lines = base + [x for r in kept for x in (r.get('lines') or [])]
    return list(merge_receipt_lines(lines).values()), notes


def merge_receipt_lines(parsed):
    """영수증 줄들을 (상품번호, 날짜)로 합친다. 반환: {키: 품목}

    같은 상품이 영수증에 **따로 두 줄**로 찍히는 일이 흔하다
    (2026-09-07: 995554 초콜릿아몬드 1개짜리 두 줄, 617031 유연제 두 줄,
     660569 피타브레드 두 줄, 741114 버터 두 줄).
    예전에는 나중 줄이 앞 줄을 덮어써서 절반이 사라졌다 — 2개 산 물건이
    1개로 청구됐다. 수량·금액·할인을 더한다.

    단가는 **실제 지불한 단가**로 다시 계산한다((금액-할인)/수량).
    청구는 실제 낸 돈으로 해야 한다. 영수증에 찍힌 정가는 '정가단가'로 남겨
    가격DB에 쓴다 — 일회성 쿠폰가를 상품 표준가로 굳히면 안 된다.
    """
    out = {}
    for p in (parsed or []):
        k = (_s(p.get('상품번호')) or _s(p.get('상품명')), _s(p.get('receipt_date')))
        _q = max(1, int(p.get('수량') or 1))
        _u = int(p.get('단가') or 0)
        # 이미 합친 줄·DB에서 불러온 줄은 '단가'가 실단가(할인 뺀 값)다 — 정가는 '정가단가'.
        # 그걸 정가로 다시 쓰면 할인이 두 번 빠지고 정가가 쿠폰가로 굳는다.
        _lp = int(p.get('정가단가') or 0) or _u
        _a = int(p.get('금액') or 0) or _lp * _q
        _d = int(p.get('할인') or 0)
        e = out.get(k)
        if e is None:
            out[k] = {'상품번호': p.get('상품번호', ''), '상품명': p.get('상품명', ''),
                      '수량': _q, '금액': _a, '할인': _d, '정가단가': _lp,
                      'receipt_date': p.get('receipt_date', '')}
        else:
            e['수량'] += _q
            e['금액'] += _a
            e['할인'] += _d
            e['정가단가'] = e['정가단가'] or _lp
    for e in out.values():
        _q = max(1, int(e['수량']))
        e['단가'] = max(0, int(e['금액']) - int(e['할인'])) // _q
    return out


#: 영수증 한 줄이 이만큼을 넘으면 사람이 다시 본다. 코스트코 한 품목을
#  이 금액어치 사는 일은 거의 없고, 있더라도 확인 한 번이 손해는 아니다.
RECEIPT_LINE_WARN = 300_000
#: 한 줄 수량 상한 — 같은 물건을 이보다 많이 담는 일은 드물다.
RECEIPT_QTY_WARN = 12


def receipt_outliers(items):
    """판독이 의심스러운 줄 — 저장 전에 사람이 볼 것.

    AI·PDF 판독은 수량 칸을 곧잘 틀린다(상품번호 일부나 옆 칸 숫자를 수량으로
    읽는다). 예전에는 올리는 즉시 저장돼서 그 값이 그대로 재고가 되고 공유DB
    매장가까지 바꿨다 — 9/8 KS그릭요거트가 수량 64로 들어와 한 줄이 895,360원,
    그날 영수증 총액의 63%를 차지했다.

    금액이 큰 줄과 수량이 많은 줄만 짚는다. 규칙을 더 얹으면 멀쩡한 줄까지
    걸려 경고가 무시된다.
    """
    out = []
    for it in (items or []):
        try:
            qty = int(it.get('수량') or 1)
            unit = int(float(it.get('단가') or 0))
        except (TypeError, ValueError):
            continue
        amt = qty * unit
        why = []
        if qty >= RECEIPT_QTY_WARN:
            why.append(f"수량 {qty}개 — 같은 물건을 이렇게 많이 담았는지 확인")
        if amt >= RECEIPT_LINE_WARN:
            why.append(f"한 줄 {amt:,}원")
        if why:
            out.append({'상품번호': str(it.get('상품번호') or ''),
                        '상품명': str(it.get('상품명') or '')[:24],
                        '수량': qty, '단가': unit, '금액': amt,
                        '이유': ' · '.join(why)})
    out.sort(key=lambda r: -r['금액'])
    return out


def persist_receipt(username, items):
    """영수증 품목을 DB에 남긴다 — receipt_items + 공유DB 매장 매입가.

    영수증 정산 화면에서 올린 영수증이 그동안 어디에도 저장되지 않았다. 그래서
      · 재고 이월(build_stock_pool)이 늘 비어 있었고
      · 구매내역 정산의 단가가 영수증 실단가로 갱신되지 않았다
    (admin의 receipt_items는 8/19에서 멈춰 있었다).
    별도 '영수증' 페이지에서만 저장하고 있었는데, 정산은 이 화면에서 하니
    실제로는 저장 없이 정산만 돌아간 셈이다.
    저장 실패가 화면 흐름을 끊지는 않는다.
    저장은 **날짜 통째 교체**다 — 재업로드가 곧 그날 영수증을 다시 쓰는 일이라,
    이번에 안 올라온 옛 품목은 지운다(save_receipt_items 주석 참고).
    반환: (신규, 갱신, 지운 옛 행, 매입가반영, {'rows': 품목별 가격DB 결과, 'skip': 못 넣은 품목, 'error': 저장 오류})
    """
    _rows = [it for it in (items or [])
             if str(it.get('상품명', '') or '').strip()
             and str(it.get('receipt_date', '') or '').strip()]
    if not _rows:
        return 0, 0, 0, 0, {'rows': [], 'skip': [], 'error': ''}
    _saved = _updated = _removed = _pn = 0
    _detail, _skip, _err = [], [], ''
    try:
        _saved, _updated, _removed = save_receipt_items(username, _rows)
    except Exception as _e:
        _err = str(_e)
    for _it in _rows:
        _pno = str(_it.get('상품번호', '') or '').strip()
        _nm = str(_it.get('상품명', '') or '')
        try:
            _pr = int(float(_it.get('단가') or 0))
        except (TypeError, ValueError):
            _pr = 0
        # 상품번호나 단가가 없으면 가격DB에 넣을 수 없다. 조용히 건너뛰면
        # '왜 저장이 안 되지'가 되므로 이유를 남긴다.
        if not _pno:
            _skip.append((_nm, '코스트코 상품번호를 못 읽음'))
            continue
        if _pr <= 0:
            _skip.append((_nm, '단가를 못 읽음'))
            continue
        try:
            # 가격DB에는 **정가**를 넣는다. 쿠폰으로 싸게 산 값을 상품 표준가로
            # 굳히면, 쿠폰이 끝난 뒤의 예상 구매가가 실제보다 낮게 잡힌다.
            _list = int(_it.get('정가단가') or 0) or _pr
            _r = upsert_shared_store_price(
                costco_name=_nm, keyword=_nm,
                price=_list, product_no=_pno, updated_by=username,
                receipt_date=str(_it.get('receipt_date', '') or ''), force_store=True,
                source='receipt-settle')
            _pn += 1
            _detail.append({'상품번호': _pno, '상품명': _nm,
                            '이전가': int((_r or {}).get('prev') or 0),
                            '저장가': _pr,
                            '결과': {'new': '신규 등록', 'changed': '가격 변경',
                                     'same': '동일(확인)'}.get(
                                         str((_r or {}).get('status')), '저장')})
        except Exception as _e:
            _skip.append((_nm, f'저장 실패: {str(_e)[:40]}'))
    return _saved, _updated, _removed, _pn, {'rows': _detail, 'skip': _skip, 'error': _err}


def receipt_signature(data):
    """사진 판독 결과로 '같은 영수증'을 알아보는 키 — (구매일, 구매시각, 결제금액).

    같은 영수증을 여러 장 찍어 올리면 품목 수량이 장수만큼 더해졌다(10/28).
    날짜나 결제금액을 못 읽었으면 None — 확신이 없으면 합치지 않는다(지금처럼 더한다).
    """
    _d = str((data or {}).get('purchase_date') or '').strip()
    try:
        _t = int((data or {}).get('total_amount') or 0)
    except (TypeError, ValueError):
        _t = 0
    if not _d or _t <= 0:
        return None
    # 11/11: 같은 시각(13:46)에 같은 금액(요거트 2개 25,580원)을 두 회원카드로 따로 결제한
    # 영수증 2장이 '같은 영수증'으로 잡혀 한 장이 빠졌다 → 거래번호까지 키에 넣는다.
    # 11/12: 그래도 또 빠졌다(13:35 요거트 2장, 거래번호 856 6 135 186 / 856 6 134 186 —
    # 한 자리 차이라 AI가 같게 읽거나 못 읽는다) → 카드 승인번호·회원번호도 넣는다.
    _g = lambda k: str((data or {}).get(k) or '').strip()
    return (_d, _g('purchase_time')[:5], _t, _g('txn_no'), _g('approval_no'), _g('member_no'))


def _ids_differ(xa, xb):
    """(거래번호, 승인번호, 회원번호) 두 벌 → 다른 영수증이 확실하면 True.

    승인번호·회원번호는 자릿수가 길고 영수증마다 크게 달라 오독에 강하다 — 둘 다 읽힌
    칸이 하나라도 다르면 다른 영수증, 같으면 같은 영수증(거래번호 한 자리 오독은 무시).
    둘 다 못 읽었을 때만 거래번호로 가린다. 아무것도 못 읽었으면 False(같을 수 있음).
    """
    xa, xb = tuple(xa) + ('',) * 3, tuple(xb) + ('',) * 3
    strong = [(a, b) for a, b in ((xa[1], xb[1]), (xa[2], xb[2])) if a and b]
    if any(a != b for a, b in strong):
        return True
    if strong:
        return False
    return bool(xa[0] and xb[0] and xa[0] != xb[0])


def same_receipt_sig(a, b):
    """receipt_signature 두 개 → 같은 영수증인가. 날짜·시각·금액이 같고 번호가 어긋나지 않을 때."""
    if not a or not b or tuple(a[:3]) != tuple(b[:3]):
        return False
    return not _ids_differ(a[3:], b[3:])


def parse_receipt_uploads(pdfs, photos, settings, use_cache=True, sigs_out=None, notes_out=None):
    """PDF·사진 → 영수증 줄 목록. 반환: (items, fails)

    관리자 화면과 같은 판독 경로다. 글자 없는 스캔 PDF는 그림으로 바꿔 AI로 읽는다.
    sigs_out(list)을 주면 사진마다 읽은 영수증 키(receipt_signature)를 담아 준다 —
    /m 화면이 따로 올린 사진끼리 '같은 영수증'인지 가릴 때 쓴다.
    notes_out(list)을 주면 사람이 볼 알림을 담는다 — {'kind': 'snap'|'discount'|'info', 'file', 'text'}
    (자동 교정 기록, 품목에 못 붙인 할인, 사진 회전·보정 등. 관리자 화면과 같은 내용)
    """
    from services import parse_costco_receipt_pdf, render_pdf_to_images
    import ai_service as _ais
    from pages_lib.receipt_page import _image_for_ai

    _ak, _gk = _ais.get_ai_keys(settings)
    items, fails = [], []

    def _note(kind, fname, text):
        if notes_out is not None:
            notes_out.append({'kind': kind, 'file': fname, 'text': text})

    def _from_ai(data, fname=''):
        _rd = data.get('purchase_date', '') or ''
        # 영수증 할인 합계를 읽었는데 품목별 할인 합이 그보다 작으면 — 어느 품목 할인인지 못 가른 것.
        # 그대로 두면 할인 전 가격으로 청구된다.
        _da = _int(data.get('discount_amount'))
        _di = sum(_int(x.get('할인')) for x in (data.get('items') or []))
        if _da and _da > _di:
            _note('discount', fname, f"할인 {_da:,}원을 읽었지만 어느 품목 것인지 가르지 못했습니다"
                                     f"(품목별 합계 {_di:,}원) — 표의 할인 칸에 직접 넣으세요. "
                                     "안 넣으면 할인 전 가격으로 청구됩니다.")
        _inf = []
        if data.get('_cached'):
            _inf.append('저장해 둔 판독 결과(같은 사진)')
        if data.get('_rotated'):
            _inf.append(f"사진이 기울어/뒤집혀 {data['_rotated']}° 돌려 다시 읽음")
        if data.get('_tiled'):
            _inf.append('세로로 잘라 다시 읽음')
        if data.get('_repaired'):
            _inf.append(f"단가 {data['_repaired']}줄 보정")
        if _inf:
            _note('info', fname, ' · '.join(_inf))
        for _it in (data.get('items') or []):
            if not _s(_it.get('상품명')):
                continue
            items.append({'상품번호': _s(_it.get('상품번호')), '상품명': _it.get('상품명', ''),
                          '수량': _int(_it.get('수량')) or 1, '단가': _int(_it.get('단가')),
                          '금액': _int(_it.get('금액')), '할인': _int(_it.get('할인')),
                          'receipt_date': _rd,
                          '_수정': bool(_it.get('_수정'))})

    for f in (pdfs or []):
        try:
            _got, err = parse_costco_receipt_pdf(f)
        except Exception as e:
            _got, err = None, f"파싱 예외: {e}"
        if _got:
            items.extend(_got)
            continue
        if not (_ak or _gk):
            fails.append((f.name, (err or '인식 실패') + " · AI 키가 없어 이미지 판독 불가"))
            continue
        _imgs, _rerr = render_pdf_to_images(f)
        if _rerr or not _imgs:
            fails.append((f.name, f"{err or '인식 실패'} · 이미지 변환 실패({_rerr})"))
            continue
        for _ib, _mt in _imgs:
            _d, _de = _ais.parse_receipt_photo(_ak, _ib, _mt, gemini_key=_gk)
            if _d and not _de:
                _from_ai(_d, f.name)
                if not _d.get('_verified', True):
                    fails.append((f.name, "금액·수량 자가검증 불일치 — 표에서 값을 확인하세요"))

    if photos and not (_ak or _gk):
        fails.append(('사진', 'AI 키가 없어 사진 판독을 할 수 없습니다 — 관리자에게 문의하세요'))
    elif photos:
        _sigs = []
        # 사진은 동시에 읽는다(ai_service.parse_receipt_photos) — 순서·중복 판정은 그대로
        _okp, _oki = [], []
        for _pf in photos:
            _img, _ierr = _image_for_ai(_pf)
            if _ierr:
                fails.append((_pf.name, _ierr))
                continue
            _okp.append(_pf)
            _oki.append(_img)
        for _pf, (_d, _de) in zip(_okp, _ais.parse_receipt_photos(_ak, _oki, gemini_key=_gk,
                                                                      use_cache=use_cache)):
            if _de or not _d:
                fails.append((_pf.name, _de or '판독 실패'))
                continue
            _sig = receipt_signature(_d)
            if _sig and any(same_receipt_sig(_sig, _s) for _s in _sigs):
                fails.append((_pf.name, f"앞 사진과 같은 영수증({_sig[0]} {_sig[1]} · {_sig[2]:,}원)이라 "
                                        "건너뜀 — 수량을 더하지 않았습니다"))
                continue
            if _sig:
                _sigs.append(_sig)
                if sigs_out is not None:
                    sigs_out.append('|'.join(map(str, _sig)))
            _from_ai(_d, _pf.name)
            if not _d.get('_verified', True):
                fails.append((_pf.name, "금액·수량 자가검증 불일치 — 표에서 값을 확인하세요"))

    try:
        items, _snap = snap_items_to_catalog(items)
        for _l in (_snap or []):
            _note('snap', '', str(_l))
    except Exception:
        pass                                   # 번호 교정은 덤 — 실패해도 읽은 값은 살린다
    # 같은 상품이 두 줄로 찍히는 일이 흔하다 — 관리자 화면과 같은 규칙으로 합친다
    return list(merge_receipt_lines(items).values()), fails


def merge_matches(alloc, new_rows, matched_order_indices):
    """매칭 결과를 alloc에 얹는다. 반환: 실제로 새로 얹은 행(겹친 행은 수량·금액에 합쳤다)."""
    # 같은 사용자에게 같은 품목을 두 번 배정하면 order_no가 겹친다(MEMO-날짜-번호-사용자).
    # 그대로 두 줄로 쌓으면 정산 저장에서 충돌하므로 수량·금액을 합쳐 한 줄로 만든다.
    if new_rows:
        _idx = {(r.get('username'), r.get('order_no')): r for r in alloc.get('rows', [])}
        _fresh = []
        for _r in new_rows:
            _k = (_r.get('username'), _r.get('order_no'))
            _ex = _idx.get(_k)
            if _ex is not None:
                _ex['qty'] = int(_ex.get('qty') or 0) + _int(_r.get('qty'), 0)
                _ex['amount'] = int(_ex.get('amount') or 0) + _int(_r.get('amount'), 0)
            else:
                _fresh.append(_r)
                _idx[_k] = _r
        new_rows = _fresh
    alloc['rows'].extend(new_rows)
    idxset = set(matched_order_indices)
    # **배치에 있는 주문은 미매칭일 수 없다.** 인덱스만으로 빼면 인덱스를 안 주고
    # 부르는 경로(sticky 복원·온라인몰 복원)에서 같은 주문이 양쪽에 남는다.
    #   실측: 미리보기를 두 번 누르면 AI로 붙었던 건이 배치에도 있고 '영수증에
    #   없는 발송건'에도 그대로 떠, 거기서 또 처리하면 금액이 두 배가 됐다.
    #   (1차 미리보기에서 AI가 붙인 행은 sticky로 보관됐다가, 2차 미리보기에서
    #    alloc이 새로 만들어질 때 인덱스 없이 다시 얹히기 때문이다.)
    # 키로도 빼면 부르는 쪽이 인덱스를 잊어도 이 불변식이 유지된다.
    _in_rows = {(r.get('username'), r.get('order_no')) for r in alloc['rows']}
    alloc['unmatched_orders'] = [
        o for i, o in enumerate(alloc.get('unmatched_orders', []))
        if i not in idxset
        and (o.get('username'), o.get('order_no')) not in _in_rows]
    # 주문에 붙은 품목은 목록에서 뺀다. 다만 '사용자에게 직접 배정(memo)'한 것은
    # 수량이 남아 있을 수 있다 — 2개 중 1개를 A에게 줬으면 1개는 B 몫이다.
    # 전에는 배정하는 순간 통째로 사라져 나머지를 줄 방법이 없었다.
    _by_order, _memo_qty = set(), {}
    for r in alloc['rows']:
        _c = str(r.get('costco_no') or '')
        if not _c:
            continue
        # 온라인몰 직배송분은 이 영수증을 먹지 않았다 — 같은 상품을 매장에서도 산
        # 날에 이 줄을 세면 매장 영수증 품목이 통째로 목록에서 사라진다.
        if str(r.get('via') or '') == 'online':
            continue
        if str(r.get('via') or '') == 'memo':
            _memo_qty[_c] = _memo_qty.get(_c, 0) + int(r.get('qty') or 0)
        else:
            _by_order.add(_c)
    _keep = []
    for u in alloc.get('unmatched_receipt', []):
        _c = str(u['상품번호'])
        if _c in _by_order:
            continue
        _tot = int(u.get('영수증수량') or 1)
        _left = _tot - _memo_qty.get(_c, 0)
        if _left <= 0:
            continue
        u = dict(u)
        u['남은수량'] = _left
        _keep.append(u)
    alloc['unmatched_receipt'] = _keep
    alloc['user_summary'] = _summarize(alloc['rows'])
    return new_rows


def build_manual_rows(pairs):
    """수동/AI 매칭 결과 → 배치행. pairs: [{order(dict), costco_no, unit_price, costco_name}].
    order dict은 unmatched_orders 항목."""
    out = []
    for pr in pairs:
        o = pr['order']
        up = int(pr.get('unit_price', 0) or 0)
        qty = int(o.get('qty', 1) or 1)
        split = max(1, int(o.get('split_qty', 1) or 1))
        out.append({
            'username': o['username'], 'order_no': o['order_no'],
            'order_date': o.get('order_date', ''), 'costco_no': str(pr.get('costco_no', '')),
            'naver_no': o.get('naver_no', ''), 'product_name': o.get('product_name', ''),
            'qty': qty, 'unit_price': up, 'amount': (up // split) * qty,
            'prev_cost': int(o.get('prev_cost', 0) or 0), 'via': pr.get('via', 'manual'),
            # 수동 매칭 경로는 묶음배수를 모른다 → 1로 둔다(남은수량이 과대추정되지
            # 않는 쪽. 과소추정하면 없는 재고를 잡는다).
            'split_qty': split, 'pack': 1,
        })
    return out


def build_memo_rows(assignments, order_date):
    """주문 없이 사용자에게 직접 청구하는 배치행 (관리자 메모 배정).

    이전 주문의 **교환·추가 발송분**은 그날 주문 목록에 없다. 그래서 영수증에만
    남고 어디에도 못 붙는데, 실제로는 특정 사용자를 위해 산 물건이라 청구해야 한다.
    관리자가 사용자와 사유를 지정해 직접 배정할 수 있게 한다.

    order_no는 MEMO-날짜-상품번호-사용자 로 만든다. 결정적이라 같은 배정을
    두 번 해도 get_settled_order_keys()에 걸려 이중 청구가 되지 않는다.

    assignments: [{'username','costco_no','product_name','unit_price',
                   'qty'(팩 수),'memo'}]
    """
    from db import get_shared_products
    _split = {}
    try:
        for _sp in (get_shared_products() or []):
            _pn = _norm(_sp.get('product_no'))
            if _pn:
                _split[_pn] = max(1, int(_sp.get('split_qty') or 1))
    except Exception:
        _split = {}

    out = []
    for a in (assignments or []):
        u = _norm(a.get('username'))
        cno = _norm(a.get('costco_no'))
        qty = max(1, int(a.get('qty', 1) or 1))
        up = int(a.get('unit_price', 0) or 0)
        if not (u and cno):
            continue
        sq = _split.get(cno, 1)
        out.append({
            'username': u,
            'order_no': 'MEMO-%s-%s-%s' % (order_date, cno, u),
            'order_date': _norm(order_date),
            'costco_no': cno,
            'naver_no': '',
            'product_name': _norm(a.get('product_name')),
            'qty': qty,
            'unit_price': up,
            # 팩 통째로 넘기는 배정이라 팩단가 x 팩수가 그대로 청구액이다
            'amount': up * qty,
            'prev_cost': 0,
            'via': 'memo',
            'memo': _norm(a.get('memo')),
            # 남은 재고에서 팩 단위로 빠지도록 pack=split_qty (소비 units = qty x split)
            'split_qty': sq,
            'pack': sq,
        })
    return out


def suggest_online_candidates(unmatched_orders):
    """미매칭 주문에 '온라인몰이라면 얼마일까'를 붙여 돌려준다 — 관리자 확인용.

    온라인몰 직배송 건은 매장 영수증에 없으니 언제나 미매칭 주문으로 남는다.
    관리자가 그 목록에서 온라인으로 산 건을 고르면 되는데, 단가를 매번 손으로
    적게 하면 실수가 난다. 공유DB에 크롤러가 채워 둔 online_price가 있으므로
    그걸 기본값으로 제시한다.

    **매장가를 기본값으로 쓰지 않는다.** 온라인몰가는 예외 없이 매장가보다
    비싸서(실측 7~17%, 건당 1,000~4,500원) 매장가로 청구하면 차액이 그대로
    손실이다. 온라인가가 없으면 0으로 두고 사람이 채우게 한다 — 틀린 값을
    채워 두는 것보다 비어 있는 편이 눈에 띈다.

    반환: [{...unmatched_order 원본..., 'costco_no', 'online_price',
            'store_price', 'price_src'}]
      price_src: 'online' 크롤링 온라인가 · '' 못 찾음
    """
    from db import get_shared_products

    _sp = {}
    try:
        for p in (get_shared_products() or []):
            pn = _norm(p.get('product_no'))
            if pn:
                _sp[pn] = p
    except Exception:
        _sp = {}

    # 사용자별로 한 번씩만 만든다 — 주문마다 products를 다시 읽으면 느리다
    _nmap, _ono2cno = {}, {}
    out = []
    for o in (unmatched_orders or []):
        uname = _norm(o.get('username'))
        if uname not in _nmap:
            try:
                _nmap[uname] = _naver_to_product_map(uname)
            except Exception:
                _nmap[uname] = {}
            _m = {}
            try:
                _c = get_user_db(uname)
                for _r in _c.execute(
                        "SELECT order_no, COALESCE(costco_no,'') AS c FROM daily_orders "
                        "WHERE TRIM(COALESCE(costco_no,''))<>''"):
                    _m[_norm(_r['order_no'])] = _norm(_r['c'])
                _c.close()
            except Exception:
                _m = {}
            _ono2cno[uname] = _m

        # 코스트코번호 — 주문 행에 굳어 있는 값이 1순위(수집 때 확정한 값)
        cno = _norm(_ono2cno.get(uname, {}).get(_norm(o.get('order_no'))))
        if not cno:
            _p = _nmap[uname].get(_norm(o.get('naver_no')))
            cno = _norm((_p or {}).get('product_no'))

        sp = _sp.get(cno) or {}
        try:
            on_p = int(sp.get('online_price') or 0)
        except (TypeError, ValueError):
            on_p = 0
        try:
            st_p = int(sp.get('store_price') or 0)
        except (TypeError, ValueError):
            st_p = 0

        r = dict(o)
        r['costco_no'] = cno
        r['online_price'] = on_p
        r['store_price'] = st_p
        r['price_src'] = 'online' if on_p > 0 else ''
        out.append(r)
    return out


def build_online_rows(picks, settle_date):
    """코스트코 온라인몰 직배송 건 → 배치행.

    picks: [{username, order_no, costco_no, product_name, recipient, naver_no,
             qty, unit_price, prev_cost, memo}]

    **소분·묶음 나눗셈을 적용하지 않는다(split_qty=pack=1).**
    매장 구매는 한 팩을 사서 여러 주문에 나눠 담기 때문에 (영수증단가 // split) 로
    쪼갠다. 온라인몰은 코스트코가 그 주문 하나에 대해 상품을 그대로 보내므로
    판매단위 = 배송단위다. 여기서 split으로 나누면 실제 낸 돈보다 적게 청구된다.

    청구액 = 온라인 결제단가 × 수량.
    """
    out = []
    for p in (picks or []):
        u = _norm(p.get('username'))
        ono = _norm(p.get('order_no'))
        if not (u and ono):
            continue
        qty = max(1, int(p.get('qty', 1) or 1))
        up = int(p.get('unit_price', 0) or 0)
        out.append({
            'username': u,
            'order_no': ono,
            'order_date': _norm(settle_date),
            'costco_no': _norm(p.get('costco_no')),
            'naver_no': _norm(p.get('naver_no')),
            'product_name': _norm(p.get('product_name')),
            'recipient': _norm(p.get('recipient')),
            'qty': qty,
            'unit_price': up,
            'amount': up * qty,
            'prev_cost': int(p.get('prev_cost', 0) or 0),
            'via': 'online',
            'memo': _norm(p.get('memo')) or '코스트코 온라인몰 직배송',
            # 창고를 거치지 않은 물건이라 재고에서 뺄 것이 없다
            'split_qty': 1, 'pack': 1,
        })
    return out


def ai_match_receipt_orders(unmatched_receipt, unmatched_orders,
                            anthropic_key='', gemini_key=''):
    """AI로 미매칭 영수증 품목 ↔ 미매칭 주문을 상품명 의미 기준으로 매칭.
    Gemini 키가 있으면 Gemini 우선, 없거나 실패 시 Claude 폴백.
    Returns: (pairs, error).
      pairs: [{order_index, costco_no, unit_price}] (매칭된 것만).
      error: 실패 사유 문자열('' = 정상). API 크레딧 부족 등 실제 오류를 호출자가 표시하도록.
    """
    if not (anthropic_key or gemini_key):
        return [], 'AI 키가 없습니다 (설정 탭 > 🤖 AI 설정에서 Gemini 또는 Claude 키 등록).'
    if not (unmatched_receipt and unmatched_orders):
        return [], ''
    import json
    r_lines = "\n".join(f"R{i}: [{it['상품번호']}] {it['상품명']} ({it['단가']}원)"
                        for i, it in enumerate(unmatched_receipt))
    o_lines = "\n".join(f"O{i}: {o['product_name']} (수량 {o['qty']})"
                        for i, o in enumerate(unmatched_orders))
    system = ("너는 코스트코 영수증 품목과 네이버 스마트스토어 주문 상품명을 같은 상품끼리 "
              "매칭하는 전문가다. 네이버 상품명은 검색 키워드가 잔뜩 붙어 길고, 영수증명은 짧다. "
              "브랜드·핵심 상품종류·용량이 일치하면 적극적으로 매칭한다(키워드 나열은 무시). "
              "명백히 다른 상품만 제외한다. 반드시 JSON만 출력한다.")
    user_msg = (
        f"[영수증 품목]\n{r_lines}\n\n[미매칭 주문]\n{o_lines}\n\n"
        "각 주문을 같은 상품의 영수증 품목에 연결해 JSON 배열로만 출력: "
        "[{\"o\": 주문번호(int), \"r\": 영수증번호(int)}]. "
        "한 영수증 품목에 여러 주문이 연결될 수 있다. 매칭 없으면 []."
    )
    try:
        from ai_service import ai_complete
        txt, err, _prov = ai_complete(system, user_msg, gemini_key=gemini_key,
                                      anthropic_key=anthropic_key, max_tokens=1024)
        if not txt:
            return [], (err or 'AI 응답이 비어 있습니다.')
        s = txt[txt.find('['): txt.rfind(']') + 1]
        pairs = json.loads(s) if s else []
    except Exception as e:
        return [], f'AI 매칭 처리 오류: {e}'
    out = []
    for p in pairs:
        try:
            oi, ri = int(p['o']), int(p['r'])
            if 0 <= oi < len(unmatched_orders) and 0 <= ri < len(unmatched_receipt):
                out.append({'order_index': oi, 'costco_no': str(unmatched_receipt[ri]['상품번호']),
                            'unit_price': int(unmatched_receipt[ri]['단가'])})
        except Exception:
            continue
    return out, ''


def cleanup_orphan_settlements():
    """정산 항목 중 '해당 사용자 order_history에 더 이상 없는 주문'(삭제됨)을 제거.
    이미 생긴 orphan 일괄 정리용. Returns: {'checked': n, 'removed': n, 'batches': set}."""
    import db_settle as _dsx
    items = _dsx.all_item_orders()
    if not items:
        return {'checked': 0, 'removed': 0}
    # 사용자별 존재하는 order_no 집합
    by_user = {}
    for _id, _d, _u, _o in items:
        by_user.setdefault(_norm(_u), set()).add(_norm(_o))
    existing = {}
    for uname, onos in by_user.items():
        try:
            conn = get_user_db(uname)
            rows = conn.execute(
                "SELECT order_no FROM order_history").fetchall()
            conn.close()
            existing[uname] = {_norm(r[0]) for r in rows}
        except Exception:
            existing[uname] = set()
    orphan_ids, orphan_dates = [], set()
    for _id, _d, _u, _o in items:
        uname, ono = _norm(_u), _norm(_o)
        if ono and ono not in existing.get(uname, set()):
            orphan_ids.append(int(_id))
            orphan_dates.add(_d)
    removed = _dsx.delete_items_by_id(orphan_ids) if orphan_ids else 0
    return {'checked': len(items), 'removed': removed, 'dates': orphan_dates}


def learn_costco_mappings(rows):
    """매칭 결과(네이버번호 ↔ 코스트코번호)를 사용자 제품DB에 되기입한다.

    왜 필요한가:
      영수증 매칭은 '제품DB에 코스트코번호가 있느냐'에 걸려 있는데, 실측 매핑률이
      20%대(oxo 23% / tblue 21%)에 고착돼 있었다. 이름·재고·수동·AI로 어렵게 붙인
      매칭이 어디에도 저장되지 않아, 같은 상품이 다음 정산에서 또 미매칭으로 나왔다.
      한 번 붙은 매핑을 저장하면 다음부터는 ①번(번호 브리지)으로 바로 붙는다.

    안전장치:
      · 이미 코스트코번호가 있는 레코드는 절대 덮어쓰지 않는다(사용자 값이 권위).
      · 4~7자리 형식 검증(is_costco_pno) — 네이버 ID가 번호칸에 섞이는 오염 차단.
      · via='number'는 이미 번호로 붙은 행이라 배울 게 없어 건너뛴다.

    Returns: {'filled': 채운 레코드 수, 'by_user': {username: n}, 'pairs': 시도한 매핑 수}
    """
    pairs = {}
    for r in (rows or []):
        if str(r.get('via') or '') == 'number':
            continue
        if EXTRA_SEP in str(r.get('order_no') or ''):
            continue      # 🔁 추가 배송 — 주문 상품과 다른 물건이 나갈 수 있어 배우면 안 된다
        u = _norm(r.get('username'))
        nv = _norm(r.get('naver_no'))
        cno = _norm(r.get('costco_no'))
        if not (u and nv and is_costco_pno(cno)):
            continue
        if r.get('confirmed'):
            # 사람이 '같은 물건'이라고 확인한 짝은 다른 추정보다 앞선다
            pairs.setdefault(u, {})[nv] = (cno, _norm(r.get('product_name')), True)
        else:
            pairs.setdefault(u, {}).setdefault(nv, (cno, _norm(r.get('product_name')), False))

    filled, by_user = 0, {}
    for uname, m in pairs.items():
        try:
            conn = get_user_db(uname)
        except Exception:
            continue
        try:
            cols = {r[1] for r in conn.execute("PRAGMA table_info(products)")}
            key_cols = [c for c in ('naver_channel_pno', 'naver_origin_pno') if c in cols]
            if not key_cols or 'product_no' not in cols:
                continue
            _where = " OR ".join("TRIM(COALESCE(%s,''))=?" % c for c in key_cols)
            # 번호 칸이 비었거나, 그 칸에 **자기 네이버번호가 잘못 들어가 있으면**
            # 빈 것으로 본다. 예전엔 빈 칸만 채워서 네이버번호가 들어간 상품(10/20
            # 실측 107개 — 이수진 세제·김미진 냉동딸기)은 영원히 못 이었다.
            # 다른 값(쿠팡 번호 등)은 그 사람이 넣은 값이라 건드리지 않는다.
            _empty = ("(TRIM(COALESCE(product_no,''))='' OR "
                      + " OR ".join("TRIM(product_no)=TRIM(COALESCE(%s,''))" % c
                                    for c in key_cols) + ")")
            n = 0
            _now = datetime.now().strftime("%Y-%m-%d %H:%M")
            for nv, (cno, pname, _conf) in m.items():
                # 사람이 확인한 짝(🔗 후보로 연결·수동 매칭)은 이미 들어 있는 번호가
                # 틀렸어도 고친다 — 조춘옥 Arla 하바티 스낵치즈가 엉뚱한 1100690으로
                # 잡혀 있어 영수증 고다슬라이스(643373)와 끝내 안 붙었다(10/21).
                cur = conn.execute(
                    "UPDATE products SET product_no=? "
                    "WHERE %s AND (%s)" % ("1=1" if _conf else _empty, _where),
                    [cno] + [nv] * len(key_cols))
                # 공유맵에도 남긴다 — 코스트코번호는 상품 고유값이라 한 사람이
                # 이으면 전원이 쓸 수 있다. 각자 제품DB에만 두면 같은 상품을
                # 사용자마다 다시 잇게 된다(확보율이 18~66%로 제각각이었다).
                try:
                    from db import upsert_shared_naver_map
                    # 영수증은 코스트코가 직접 찍어 준 번호 — 유일한 정답지다
                    upsert_shared_naver_map(cno, uname, naver_pno=nv,
                                            product_name=pname, source='receipt')
                except Exception:
                    pass
                if cur.rowcount:
                    n += cur.rowcount
                    continue
                # 그 번호로 된 제품 레코드가 아예 없는 경우 — 쿠팡 상품이 대표적이다.
                # UPDATE만 하던 예전 코드는 여기서 아무것도 못 배웠다.
                # (clglobal0919는 9/3 주문 11개 번호 중 0개가 products에 있었다)
                _exists = conn.execute(
                    "SELECT 1 FROM products WHERE (%s)" % _where,
                    [nv] * len(key_cols)).fetchone()
                if _exists or not pname:
                    continue          # 이미 코스트코번호가 있는 레코드는 건드리지 않는다
                # match_keyword가 NOT NULL UNIQUE — 이름이 겹치면 번호를 붙여 피한다
                for _mk in (pname[:180], ("%s#%s" % (pname[:170], nv))):
                    try:
                        conn.execute(
                            "INSERT INTO products (product_no, store_product_name, costco_name,"
                            " match_keyword, unit_price, split_qty, updated_at,"
                            " naver_channel_pno) VALUES (?,?,?,?,0,1,?,?)",
                            (cno, pname, pname, _mk, _now, nv))
                        n += 1
                        break
                    except sqlite3.IntegrityError:
                        continue
            conn.commit()
            if n:
                by_user[uname] = n
                filled += n
        except Exception:
            pass
        finally:
            try:
                conn.close()
            except Exception:
                pass
    # 주문 행에도 박는다 — 다음 정산이 ⓪단계(주문행 번호)로 곧장 붙는다.
    # 실측(9/7): 미매칭 주문 26건 중 18건(69%)이 코스트코번호가 없어서 못 붙었다.
    # 매칭율은 알고리즘이 아니라 '주문에 번호가 붙어 있느냐'로 결정된다.
    stamped = 0
    for uname, m in pairs.items():
        try:
            conn = get_user_db(uname)
            _cols = {r[1] for r in conn.execute("PRAGMA table_info(daily_orders)")}
            if 'costco_no' not in _cols:
                conn.execute("ALTER TABLE daily_orders ADD COLUMN costco_no TEXT DEFAULT ''")
            _keys = [c for c in ('product_no', 'naver_origin_pno') if c in _cols]
            if not _keys:
                conn.close()
                continue
            _w = " OR ".join("TRIM(COALESCE(%s,''))=?" % c for c in _keys)
            for nv, (cno, _pn, _c) in m.items():
                cur = conn.execute(
                    "UPDATE daily_orders SET costco_no=? "
                    "WHERE TRIM(COALESCE(costco_no,''))='' AND (%s)" % _w,
                    [cno] + [nv] * len(_keys))
                stamped += cur.rowcount or 0
            conn.commit()
            conn.close()
        except Exception:
            pass

    return {'filled': filled, 'by_user': by_user, 'orders': stamped,
            'pairs': sum(len(v) for v in pairs.values())}


def apply_receipt_settlement(rows):
    """배치행 amount를 각 사용자 order_history.cost_price(+ profit_settlements)에 반영.
    Returns: 갱신된 주문 수."""
    by_user = {}
    for r in rows:
        by_user.setdefault(r['username'], []).append(r)
    updated = 0
    for uname, urows in by_user.items():
        try:
            conn = get_user_db(uname)
        except Exception:
            continue
        for r in urows:
            ono = _norm(r.get('order_no'))
            amt = int(r.get('amount', 0) or 0)
            if not ono:
                continue
            conn.execute("UPDATE order_history SET cost_price=? WHERE order_no=?", (amt, ono))
            # 일일주문 기준으로 정산하면 order_history에 아예 없는 주문이 많다
            # (clglobal0919 980건 · oxo 160건). daily_orders에도 반영해야
            # 수익계산이 실제 매입가를 본다.
            try:
                conn.execute("UPDATE daily_orders SET cost_price=? WHERE order_no=?", (amt, ono))
            except Exception:
                pass
            try:
                conn.execute("UPDATE profit_settlements SET cost_price=? WHERE order_no=?", (amt, ono))
            except Exception:
                pass
            updated += 1
        conn.commit()
        conn.close()
    return updated


# ── 📌 이전 날짜 미정산 발송건 이월 ─────────────────────────────
CARRY_DISMISS_KEY = 'settle_carry_dismissed'


def carry_dismissed():
    """'청구 안 함'으로 정리한 이월 건 {"user|order": 메모}."""
    import json
    try:
        from db_auth import get_global_setting
        return json.loads(get_global_setting(CARRY_DISMISS_KEY, '') or '{}') or {}
    except Exception:
        return {}


def dismiss_carry(keys, note=''):
    """이월 건을 '청구 안 함'으로 정리한다(취소·반품·무상 재발송 등)."""
    import json
    from db_auth import set_global_setting
    d = carry_dismissed()
    for u, o in (keys or []):
        d['%s|%s' % (u, o)] = str(note or '청구 안 함')
    set_global_setting(CARRY_DISMISS_KEY, json.dumps(d, ensure_ascii=False))


#: 추가 배송 정산 행의 주문번호 표식 — '<원주문번호>~MMDD'
EXTRA_SEP = '~'


def extra_key(order_no, day):
    return '%s%s%s' % (order_no, EXTRA_SEP, str(day)[5:10].replace('-', ''))


def base_order_no(order_no):
    """추가 배송 행이면 원래 주문번호, 아니면 그대로."""
    return str(order_no or '').split(EXTRA_SEP)[0]


def extra_shipments(day, exclude=None):
    """🔁 추가 배송 — 그날 발송됐는데 그 주문은 **이미 다른 날짜에 발송·정산이 끝난** 건.

    고객이 합배송으로 여러 상품을 사면, 먼저 보낸 상품의 주문번호로 나중 상자도 찍힌다
    (12/12 김미진: 블루베리 주문을 12/7·12/8에 보내 정산했고, 12/12에 같은 주문번호로
    그릭요거트를 추가로 보냄). 주문번호가 이미 정산돼 있어 그날 정산이 다시 모으지 않았고,
    재고 차감도 주문번호당 한 번이라 빠지지 않았다 → 물건은 나갔는데 청구·재고 둘 다 없음.

    주문번호를 '<원주문>~MMDD'로 따로 잡아 그날 '영수증에 없는 발송건'에 올린다 — 원래 주문
    정산과 겹치지 않고, 재고 출고(보유자)·금액 지정·청구 안 함을 똑같이 고를 수 있다.
    실제로 나간 상품이 주문 상품명과 다를 수 있으니(블루베리 주문에 요거트) 화면에서
    재고 상품번호를 고친다.
    반환: unmatched_orders와 같은 모양 + extra=True, base_order_no, first_dispatch.
    """
    from db_settle import settled_order_keys
    from db import get_dispatched_orders_with_details
    _d = str(day)[:10]
    settled_other = settled_order_keys(exclude_date=_d)
    dismissed = carry_dismissed()
    excl = set(exclude or ())
    out = []
    for uname in settle_users(_d):
        try:
            conn = get_user_db(uname)
            today = {str(r[0]) for r in conn.execute(
                "SELECT order_no FROM dispatch_log WHERE substr(dispatched_at,1,10)=? "
                "AND COALESCE(order_no,'')<>''", (_d,))}
            first = {}
            if today:
                _l = sorted(today)
                for i in range(0, len(_l), 900):
                    part = _l[i:i + 900]
                    for r in conn.execute(
                            "SELECT order_no, MIN(substr(dispatched_at,1,10)) FROM dispatch_log "
                            "WHERE order_no IN (%s) AND substr(dispatched_at,1,10)<? GROUP BY order_no"
                            % ','.join('?' * len(part)), part + [_d]):
                        first[str(r[0])] = str(r[1])
            conn.close()
        except Exception:
            continue
        # 앞선 날짜에 이미 나갔고, 원래 주문은 다른 날짜로 정산이 끝났다
        cand = {o for o in first if (uname, o) in settled_other
                and not o.startswith(('STOCKIN-', 'NO-'))}
        cand = {o for o in cand
                if (uname, extra_key(o, _d)) not in excl
                and (uname, extra_key(o, _d)) not in settled_other
                and ('%s|%s' % (uname, extra_key(o, _d))) not in dismissed}
        if not cand:
            continue
        nmap = _naver_to_product_map(uname)
        try:
            det = get_dispatched_orders_with_details(uname, _d) or []
        except Exception:
            det = []
        for o in det:
            ono = _norm(o.get('order_no'))
            if ono not in cand:
                continue
            onv = _norm(o.get('product_no'))
            prod = nmap.get(onv) or {}
            try:
                qty = max(1, int(o.get('qty') or 1))
            except (TypeError, ValueError):
                qty = 1
            out.append({
                'username': uname, 'order_no': extra_key(ono, _d), 'order_date': _d,
                'recipient': _norm(o.get('recipient')), 'naver_no': onv,
                'product_name': _norm(o.get('product_name')), 'qty': qty,
                'prev_cost': 0,
                'split_qty': max(1, int((prod or {}).get('split_qty') or 1)),
                'costco_no': (_norm((prod or {}).get('product_no')) or _norm(o.get('costco_no'))),
                'extra': True, 'base_order_no': ono, 'first_dispatch': first.get(ono, ''),
            })
    return out


def carryover_unsettled(before_date, days=14, exclude=None):
    """before_date 이전 N일 동안 **발송됐는데 아직 어느 날짜에도 정산되지 않은** 주문.

    정산은 발송일 기준이라, 그날 '영수증에 없는 발송건'을 미처리로 두고 정산 요청을
    누르면 그 주문은 날짜가 지나 다시는 화면에 나오지 않았다 — 영구 누락
    (10/22 검증: 10/13~10/20 정산 7일에서 44건, 정산 뒤 발송기록 5건).
    오늘 정산 화면의 '영수증에 없는 발송건'에 이 건들을 함께 올려 처리하게 한다.
    직접구매 계정·'청구 안 함'으로 정리한 건·이미 정산된 건은 뺀다.
    반환: unmatched_orders와 같은 모양 + 'carried_from'(원래 발송일).
    """
    from db_settle import settled_order_keys
    from db import get_dispatched_orders_with_details
    _end = str(before_date)[:10]
    _start = (datetime.strptime(_end, '%Y-%m-%d') - timedelta(days=int(days))).strftime('%Y-%m-%d')
    settled = settled_order_keys()
    dismissed = carry_dismissed()
    excl = set(exclude or ())
    out = []
    for uname in settle_users(_end):
        try:
            conn = get_user_db(uname)
            cand = {}
            for r in conn.execute(
                    "SELECT order_no, substr(dispatched_at,1,10) AS d FROM dispatch_log "
                    "WHERE dispatched_at >= ? AND dispatched_at < ? AND COALESCE(order_no,'')<>''",
                    (_start, _end)):
                o = str(r['order_no'])
                if ((uname, o) in settled or (uname, o) in excl
                        or ('%s|%s' % (uname, o)) in dismissed or o.startswith('STOCKIN-')):
                    continue
                cand.setdefault(r['d'], set()).add(o)
            conn.close()
        except Exception:
            continue
        nmap = _naver_to_product_map(uname) if cand else {}
        for d, onos in sorted(cand.items()):
            try:
                det = get_dispatched_orders_with_details(uname, d) or []
            except Exception:
                det = []
            for o in det:
                ono = _norm(o.get('order_no'))
                if ono not in onos:
                    continue
                onv = _norm(o.get('product_no'))
                prod = nmap.get(onv) or {}
                try:
                    qty = max(1, int(o.get('qty') or 1))
                except (TypeError, ValueError):
                    qty = 1
                out.append({
                    'username': uname, 'order_no': ono, 'order_date': d,
                    'recipient': _norm(o.get('recipient')), 'naver_no': onv,
                    'product_name': _norm(o.get('product_name')), 'qty': qty,
                    'prev_cost': int(o.get('cost_price') or 0),
                    'split_qty': max(1, int((prod or {}).get('split_qty') or 1)),
                    'costco_no': (_norm((prod or {}).get('product_no'))
                                  or _norm(o.get('costco_no'))),
                    'carried_from': d,
                })
    return out
