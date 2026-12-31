"""🧾 영수증 정산 (관리자) — 코스트코 영수증을 각 사용자 주문에 자동배치하고
각 주문 구입가에 실단가를 반영 + 사용자별 정산표 생성."""
import hashlib
import re
import time
from datetime import date, datetime, timedelta

import streamlit as st
import pandas as pd

from services import parse_costco_receipt_pdf, render_pdf_to_images
import receipt_settle as _rs
import db_settle as _ds
import db_online_purchase as _op
import db_receipt_return as _rr
import settle_core as _sc
from receipt_settle import (
    allocate_receipt_to_orders, cleanup_orphan_settlements,
    build_manual_rows, build_memo_rows, ai_match_receipt_orders, _summarize,
    build_stock_pool, get_settle_start_date, get_stock_status,
    allocate_dispatched_to_receipt, build_online_rows, suggest_online_candidates,
)
from db import (
    get_all_users, get_all_settings,
    get_receipt_items_by_date, receipt_dates_with_items, delete_receipt_items_by_date,
    set_global_setting,
)
from utils import fmt

invalidate_data_cache = None


def _set_cache_helpers(shared_fn=None, user_fn=None, merged_fn=None, invalidate_fn=None, **kwargs):
    global invalidate_data_cache
    invalidate_data_cache = invalidate_fn


def _render_price_result():
    """직전 영수증 업로드가 가격DB에 무엇을 했는지 편다.

    '반영 N종'이라는 숫자 하나로는 저장 여부를 확인할 수 없다. 같은 값으로
    다시 올리면 가격 이력에도 아무것도 안 남아서(변동분만 기록) 안 된 것처럼
    보인다. 품목별로 이전가/저장가/결과를 보여줘야 확인이 끝난다.
    """
    _d = st.session_state.get('_rs_price_detail') or {}
    _rows, _skip = _d.get('rows') or [], _d.get('skip') or []
    if not (_rows or _skip):
        return
    _new = sum(1 for r in _rows if r['결과'] == '신규 등록')
    _chg = sum(1 for r in _rows if r['결과'] == '가격 변경')
    _sam = sum(1 for r in _rows if r['결과'] == '동일(확인)')
    _title = (f"💰 가격DB 반영 결과 — 신규 {_new} · 변경 {_chg} · 동일 {_sam}"
              + (f" · 건너뜀 {len(_skip)}" if _skip else ""))
    with st.expander(_title, expanded=bool(_skip)):
        if _rows:
            st.dataframe(pd.DataFrame(_rows), use_container_width=True, hide_index=True)
            st.caption("**동일(확인)** 은 이미 같은 값이 들어 있어 바꿀 게 없었다는 뜻입니다 — "
                       "저장은 정상입니다. 가격 이력에는 값이 바뀐 것만 남습니다.")
        if _skip:
            st.warning("가격DB에 넣지 못한 품목 — " + " · ".join(
                f"{n}({why})" for n, why in _skip[:8]))
            st.caption("상품번호를 못 읽은 품목은 위 표에서 번호를 채운 뒤 다시 올리면 "
                       "가격이 저장됩니다.")


_VIA_LABEL = {
    'number': '상품번호', 'name': '상품명 유사도', 'stock': '재고 이월',
    'carry': '미정산 이월', 'shopping': '장보기 목록', 'shopping-name': '장보기 이름',
    'manual': '수동', 'ai': 'AI', 'order': '주문 코스트코번호',
    'memo': '직접 배정', 'online': '온라인몰 직배송', '': '기타',
}


# 부분 갱신(st.fragment): 이 패널 안의 표 체크·입력은 이 패널만 다시 그린다.
#   처리 버튼은 끝에서 st.rerun()으로 화면 전체를 다시 그린다(합계·정산표 반영).
#   예전엔 체크 한 번에 4천 줄 화면 전체가 다시 돌아 느리고 접기 박스가 닫혔다.
@st.fragment
def _render_dispatch_move(dmap, d_day):
    """📅 발송 기록의 날짜를 옮긴다 — 잘못된 날로 들어간 건을 바로잡는다.

    앱은 **일괄발송 버튼을 누른 시각**을 발송일로 쓴다. 04시 컷오프가 들어간
    것은 2026-09-13이고, 그 전에는 자정을 넘겨 처리하면 그대로 다음 날로
    들어갔다(9/11 발송이 9/12로). 그러면 9/11 정산에 발송건이 0으로 보인다.

    택배사 파일을 다시 올려 고치는 길이 있지만(집화일자 + '다른 날짜로 잘못
    기록된 건 옮기기'), **주문번호와 송장번호가 둘 다 같아야만** 옮겨진다.
    하나라도 어긋나거나 파일이 없으면 조용히 0건으로 끝난다. 그때 쓸 손잡이다.

    새로 만들지 않고 **옮긴다** — 새로 만들면 같은 택배가 두 날에 잡혀
    택배비가 두 번 청구된다.
    """
    from db import get_dispatch_dates, get_dispatched_orders_with_details,         move_dispatch_date

    with st.expander("📅 발송 기록 날짜 옮기기 — 잘못된 날로 들어간 건 바로잡기",
                     expanded=False):
        st.caption("일괄발송은 **버튼 누른 날**을 발송일로 씁니다. 자정을 넘겨 "
                   "처리하면 다음 날로 들어가 그날 정산에서 발송건이 0으로 보입니다. "
                   "여기서 날짜만 옮기면 됩니다 — **새로 만들지 않으므로 택배비가 "
                   "두 번 청구되지 않습니다.** 재고는 건드리지 않습니다.")
        _uopts = sorted(dmap.keys(), key=lambda u: dmap.get(u, u))
        if not _uopts:
            st.caption("사용자가 없습니다.")
            return
        _c1, _c2 = st.columns([1.2, 1.2])
        _u = _c1.selectbox("판매자", _uopts, format_func=lambda v: dmap.get(v, v),
                           key=f"rs_mv_u_{d_day}")
        try:
            _dates = get_dispatch_dates(_u, limit=30) or []
        except Exception as _e:
            st.caption(f"발송 날짜 조회 실패: {_e}")
            return
        if not _dates:
            st.caption(f"{dmap.get(_u, _u)} 의 발송 기록이 없습니다.")
            return
        _src = _c2.selectbox("옮길 기록이 있는 날짜", _dates, key=f"rs_mv_d_{d_day}_{_u}")
        try:
            _rows = get_dispatched_orders_with_details(_u, _src) or []
        except Exception:
            _rows = []
        if not _rows:
            st.caption("그 날짜에 발송 기록이 없습니다.")
            return

        _tbl = [{'옮기기': True,
                 '주문번호': str(r.get('order_no') or ''),
                 '수취인': str(r.get('recipient') or ''),
                 '상품명': str(r.get('product_name') or '')[:34],
                 '송장번호': str(r.get('tracking_no') or ''),
                 '택배사': str(r.get('courier') or ''),
                 } for r in _rows]
        _ed = st.data_editor(
            pd.DataFrame(_tbl), use_container_width=True, hide_index=True,
            key=f"rs_mv_ed_{d_day}_{_u}_{_src}",
            disabled=['주문번호', '수취인', '상품명', '송장번호', '택배사'],
            column_config={'옮기기': st.column_config.CheckboxColumn('옮기기')})
        _sel = [r['주문번호'] for r in _ed.to_dict('records') if r.get('옮기기')]

        _t1, _t2 = st.columns([1.2, 2])
        _to = _t1.date_input("옮길 날짜", value=d_day, key=f"rs_mv_to_{d_day}_{_u}_{_src}",
                             help="보통 실제로 택배가 나간 날입니다. 기본값은 지금 "
                                  "보고 있는 정산일입니다.")
        with _t2:
            st.write("")
            if str(_to) == str(_src):
                st.caption("같은 날짜로는 옮길 수 없습니다 — 옮길 날짜를 바꾸세요.")
            elif st.button(f"📅 선택한 {len(_sel)}건을 {_to} 로 옮기기",
                           key=f"rs_mv_go_{d_day}_{_u}_{_src}", type="primary",
                           disabled=not _sel or str(_to) == str(_src),
                           use_container_width=True):
                _r = move_dispatch_date(_u, _sel, str(_to), from_date=str(_src))
                _msg = f"📅 {_r['moved']}건을 {_src} → {_to} 로 옮겼습니다."
                if _r['merged']:
                    _msg += (f" (옮길 날짜에 이미 있던 {_r['merged']}건은 한 줄로 "
                             "합쳤습니다 — 택배비 이중청구를 막습니다.)")
                st.session_state.pop('rs_alloc', None)   # 발송건이 바뀌면 배치도 다시
                st.success(_msg + " **미리보기를 다시 눌러** 매칭을 새로 하세요.")
                st.rerun()


def _drop_online_marked(orders, username):
    """이미 온라인몰로 지정한 주문을 목록에서 뺀다. 반환: (남은 목록, 뺀 수)

    지정된 건은 더 이상 '송장등록을 기다리는 주문'이 아니다 — 코스트코가 직접
    보냈으니 송장은 영영 안 올라온다. 목록에 남겨 두면 사용자를 독촉하게 된다.
    """
    try:
        _done = _op.order_nos(username) or set()
    except Exception:
        return list(orders or []), 0
    _keep = [o for o in (orders or []) if str(o.get('order_no') or '') not in _done]
    return _keep, len(orders or []) - len(_keep)


def _render_online_mark(orders, username, d_day, USERNAME):
    """📮 미등록 주문에서 **온라인몰 직배송 건**을 체크해 청구에 싣는다.

    송장등록을 기다려도 소용없는 건이 여기 섞여 있다. 코스트코 온라인몰에서
    주문해 코스트코가 고객에게 직접 보낸 건은 관리자가 발송하지 않으므로
    발송 기록이 생기지 않는다. 그대로 두면 **물건값이 통째로 청구되지 않는다.**

    아래 '온라인몰 직배송 지정' 패널이 같은 일을 하지만 그건 자동배치 미리보기를
    돌린 뒤에야 나타난다. 미등록 목록을 확인하는 이 자리에서 바로 골라야
    "왜 이 주문만 계속 남아 있나"가 그 자리에서 끝난다.

    단가 기본값은 **온라인가**다. 매장가를 쓰면 안 된다 — 온라인몰가가 7~17%
    비싸(건당 1,000~4,500원) 그 차액이 그대로 손실로 남는다.
    """
    if not orders:
        return
    try:
        _sug = {str(c.get('order_no') or ''): c
                for c in (suggest_online_candidates(orders) or [])}
    except Exception:
        _sug = {}
    _rows = [{
        '온라인몰': False,
        '주문번호': str(o.get('order_no') or ''),
        '수취인': str(o.get('recipient') or ''),
        '상품명': str(o.get('product_name') or '')[:40],
        '수량': int(o.get('qty') or 1),
        '코스트코번호': str(o.get('costco_no') or ''),
        '단가(온라인)': int((_sug.get(str(o.get('order_no') or '')) or {})
                        .get('online_price') or 0),
        '참고·매장가': int((_sug.get(str(o.get('order_no') or '')) or {})
                       .get('store_price') or 0),
        '메모': '',
    } for o in orders]
    _ed = st.data_editor(
        pd.DataFrame(_rows), use_container_width=True, hide_index=True,
        key=f"rs_md_onl_{d_day}_{username}",
        disabled=['주문번호', '수취인', '상품명', '코스트코번호', '참고·매장가'],
        column_config={
            '온라인몰': st.column_config.CheckboxColumn(
                '온라인몰', help='코스트코 온라인몰에서 사서 코스트코가 고객에게 '
                              '직접 보낸 건. 체크하면 송장을 기다리지 않고 청구합니다.'),
            '수량': st.column_config.NumberColumn('수량', format='%d', min_value=1, step=1),
            '단가(온라인)': st.column_config.NumberColumn(
                '단가(온라인)', format='%d', min_value=0, step=10,
                help='온라인몰 결제 단가. 공유DB 온라인가를 채워 뒀습니다 — '
                     '할인·쿠폰이 붙었다면 실제 결제액으로 고치세요.'),
            '참고·매장가': st.column_config.NumberColumn(
                '참고·매장가', format='%d',
                help='매장 가격입니다. 온라인몰은 보통 이보다 비쌉니다 — 참고용.'),
            '메모': st.column_config.TextColumn('메모'),
        })

    _picks, _zero = [], 0
    for _i, _r in enumerate(_ed.to_dict('records')):
        if not _r.get('온라인몰'):
            continue
        _up = _cell_int(_r.get('단가(온라인)'), 0)
        if _up <= 0:
            _zero += 1
            continue
        _o = orders[_i]
        _picks.append({
            'username': username, 'order_no': str(_o.get('order_no') or ''),
            'settle_date': str(d_day),
            'costco_no': str(_o.get('costco_no') or ''),
            'naver_no': str(_o.get('product_no') or ''),
            'product_name': str(_o.get('product_name') or ''),
            'recipient': str(_o.get('recipient') or ''),
            'qty': max(1, _cell_int(_r.get('수량'), 1)),
            'unit_price': _up, 'prev_cost': 0,
            'memo': str(_r.get('메모') or '').strip(),
        })
    if _zero:
        # 0원으로 청구하면 to_ledger_rows가 버려 그 물건이 공짜로 나간다.
        st.warning(f"⚠️ 체크했지만 **단가가 0원인 {_zero}건**은 제외됩니다 — "
                   "공유DB에 온라인가가 없는 상품입니다. 단가를 직접 넣으세요.")
    if _picks:
        st.markdown(f"**{len(_picks)}건 · 청구액 "
                    f"{fmt(sum(p['unit_price'] * p['qty'] for p in _picks))}원** — "
                    "택배비·포장비는 붙지 않습니다(코스트코가 직접 보냈으므로).")
    if st.button(f"🛒 {len(_picks)}건을 온라인몰 직배송으로 **청구 추가**",
                 key=f"rs_md_onl_apply_{d_day}_{username}", type="primary",
                 disabled=not _picks, use_container_width=True):
        try:
            _saved = _op.mark(_picks, created_by=USERNAME)
        except Exception as _e:
            st.error(f"저장 실패: {_e}")
            return
        if not _saved:
            st.error("지정된 건이 없습니다 (주문번호·사용자 확인).")
            return
        # 미리보기를 이미 돌렸다면 그 배치에 바로 얹는다. 아직이면 지정만
        # 남겨 두고, 미리보기를 누를 때 복원 경로가 알아서 다시 싣는다.
        _al = st.session_state.get('rs_alloc')
        if _al:
            _merge_matches(_al, build_online_rows(_picks, str(d_day)), [])
            st.session_state['rs_alloc'] = _al
        st.session_state['_rs_onl_open'] = True
        st.success(f"✅ {_saved}건을 온라인몰 직배송으로 지정했습니다 — 물건값이 "
                   "청구되고 택배비·포장비는 빠집니다."
                   + ("" if _al else " **자동배치 미리보기**를 누르면 정산표에 실립니다."))
        st.rerun()


def _render_manual_dispatch(orders, username, d_day, dmap, expanded=False, kp='pd'):
    """네이버에도 발송 기록이 없는데 실제로는 나간 주문을 '발송됨'으로 지정한다.

    퀵·직접 전달·다른 스토어 송장처럼 네이버를 거치지 않고 보낸 건이다. 물건은
    나갔으니 정산에 잡혀야 하는데, 발송 기록이 없으면 이 목록에 계속 남아 청구에서
    빠진다. 먼저 위 '🔄 네이버에서 발송정보 가져오기'를 해 보고, 그래도 남는
    건만 여기서 지정한다.
    """
    if not orders:
        return
    with st.expander(f"✅ 발송됨으로 처리 — 네이버에도 기록이 없는 건 "
                     f"({dmap.get(username, username)})", expanded=expanded):
        st.caption("실제로 보낸 건만 체크하세요. 체크한 건은 발송 기록에 들어가 "
                   "**영수증 매칭 대상**이 됩니다. 송장번호는 알면 적고, 없으면 비워 둡니다.")
        _c1, _c2 = st.columns([1, 3])
        _dd = _c1.date_input("발송일", value=d_day, key=f"rs_mdsp_d_{kp}_{d_day}_{username}")
        _ed = st.data_editor(
            pd.DataFrame([{'발송됨': False,
                           '주문번호': str(o.get('order_no') or ''),
                           '수취인': str(o.get('recipient') or ''),
                           '상품명': str(o.get('product_name') or '')[:40],
                           '송장번호': ''} for o in orders]),
            use_container_width=True, hide_index=True,
            key=f"rs_mdsp_ed_{kp}_{d_day}_{username}",
            disabled=['주문번호', '수취인', '상품명'],
            column_config={'발송됨': st.column_config.CheckboxColumn('발송됨')})
        _pick = [r for r in _ed.to_dict('records') if r.get('발송됨')]
        if st.button(f"💾 {len(_pick)}건 발송됨으로 저장 ({_dd})",
                     key=f"rs_mdsp_save_{kp}_{d_day}_{username}", disabled=not _pick):
            import dispatch_sync as _dsync
            _n2 = _dsync.mark_dispatched(username, [{
                'order_no': r['주문번호'], 'recipient': r['수취인'],
                'product_name': r['상품명'], 'tracking_no': str(r.get('송장번호') or '')}
                for r in _pick], str(_dd))
            st.toast(f"✅ {_n2}건을 {_dd} 발송으로 기록했습니다 — 미리보기를 다시 누르세요.",
                     icon="📦")
            st.session_state.pop('rs_alloc', None)
            st.rerun()


def _cell_int(v, default=0):
    """표(data_editor) 칸 값 → int. 칸을 비우면 None이 아니라 NaN이 들어와
    `int(v or 0)`이 'cannot convert float NaN to integer'로 화면 전체를 죽인다."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    return default if f != f else int(f)


def _disp_map():
    # 이름 앞뒤 공백을 지운다 — ' 김혜림'처럼 공백이 붙은 이름은 표의 선택칸이
    # 공백 없이 돌려줘서 사용자로 못 찾았다(미분류 지정이 조용히 빠졌다).
    return {u['username']: (str(u.get('display_name') or '').strip() or u['username'])
            for u in get_all_users()}


def render(USERNAME: str, IS_ADMIN: bool, settings: dict):
    if not IS_ADMIN:
        st.error("관리자 전용 기능입니다.")
        return
    # 이번 클릭 동안 같은 조회(발송건·직접구매 여부·택배비 등)는 한 번만 — 클릭마다 1초 넘던 원인
    import run_memo
    run_memo.begin()
    try:
        _render(USERNAME, IS_ADMIN, settings)
    finally:
        run_memo.end()


def _render(USERNAME: str, IS_ADMIN: bool, settings: dict):

    st.header("🧾 영수증 정산 — 사용자 주문 자동배치")
    # 새 화면 — 발송 파일·영수증·매칭·처리·정산 요청을 한 화면에서. 작업본을 DB에 둬서
    #   서버가 다시 시작돼도 고른 처리가 남는다. 같은 로그인으로 넘어가도록 토큰을 붙인다.
    _sid_now = str(st.session_state.get('_sid') or '')
    st.link_button("🆕 새 화면에서 열기 (빠름 · 재시작해도 작업 유지 · 발송 파일→영수증→매칭→정산 요청)",
                   "/m/receipt-settle" + (f"?sid={_sid_now}" if _sid_now else ""))
    # ── 정산 기준일 ────────────────────────────────────────────
    #   기준일 이전 구매는 재고 계산에서 제외한다. 과거에는 영수증 업로드가
    #   들쭉날쭉해 재고가 실제와 맞지 않는다. 데이터를 지우지는 않는다.
    #   매일 쓰는 값이 아니라 한 번 정하는 값이라 화면 맨 위에서 접어 둔다 —
    #   맨 앞에 펼쳐 두니 매번 만져야 하는 설정으로 읽혔다.
    _sd = get_settle_start_date()
    with st.expander(f"⚙️ 재고 계산 시작일 — 현재 **{_sd or '미설정'}**", expanded=not _sd):
        st.caption(
            "이 날짜 **이전**에 산 영수증은 재고로 치지 않습니다. 옛날에는 영수증 업로드가 "
            "들쭉날쭉해서 전부 세면 있지도 않은 재고가 잡히기 때문입니다. "
            "한 번 정하면 계속 쓰는 값이라 평소에는 건드릴 일이 없습니다. "
            "(영수증 데이터는 지워지지 않고, 공유DB 매장 카탈로그에는 계속 반영됩니다.)")
        _sc1, _sc2 = st.columns([2, 3])
        _new_sd = _sc1.date_input(
            "재고 계산 시작일", value=(datetime.strptime(_sd, "%Y-%m-%d").date()
                                 if _sd else date.today()),
            key="rs_start_date")
        _sc2.write(""); _sc2.write("")
        if _sc2.button("기준일 저장", key="rs_save_start"):
            set_global_setting("settle_start_date", str(_new_sd))
            st.success(f"✅ 기준일 {_new_sd} 저장 — 이 날짜부터의 구매만 재고로 계산합니다.")
            st.rerun()
        # 입력칸을 고쳐 놓고 저장을 안 하면 위 칸과 '현재 기준일'이 달라 보인다.
        # 화면이 스스로 모순돼 보이는 상태라 반드시 짚어 준다.
        if _sd and str(_new_sd) != _sd:
            st.warning(f"✏️ 입력한 **{_new_sd}** 는 아직 저장되지 않았습니다 — "
                       f"실제로 적용 중인 기준일은 **{_sd}** 입니다. "
                       "바꾸려면 '기준일 저장'을 누르세요.")
        if not _sd:
            st.warning("⚠️ 시작일이 없어 **모든 과거 영수증**이 재고로 계산됩니다. "
                       "업로드가 누락된 기간이 섞이면 재고가 실제와 어긋납니다.")
    # ── 1) 정산일 · 그날 발송건 ───────────────────────────────────
    #   순서가 중요하다. 청구 기준은 '그날 실제 나간 물건'이다. 발송건을 먼저
    #   확정하고(누락분은 파일로 채우고) 그 다음에 영수증을 올려 맞춘다.
    #   전에는 영수증부터 올리게 되어 있어, 발송건이 비어 있는 줄도 모르고
    #   매칭을 돌리다 그 사용자 청구가 통째로 0원이 되는 일이 있었다.
    st.divider()
    st.subheader("📅 1. 정산일 · 그날 발송건")
    # 정산일은 **우리 세션값('rs_day_val')이 정본**이고, 위젯은 그 값을 그리기만 한다.
    #   전에는 '맞추기' 버튼이 위젯 키(rs_day)를 직접 고쳐 놓고 rerun했는데,
    #   이미 만들어진 위젯의 키를 나중에 바꾸는 방식은 Streamlit이 default(value=)와
    #   충돌로 보고 무시하는 경우가 있어 날짜가 그대로였다(버튼이 먹지 않았다).
    #   위젯 key에 날짜를 넣어 **값이 바뀌면 위젯 자체가 새로 만들어지게** 한다.
    _pend_day = st.session_state.pop('_rs_day_pending', None)
    if _pend_day:
        try:
            st.session_state['rs_day_val'] = date.fromisoformat(str(_pend_day))
        except ValueError:
            pass
    _cur_day = st.session_state.get('rs_day_val')
    if not isinstance(_cur_day, date):
        _cur_day = date.today()
        st.session_state['rs_day_val'] = _cur_day
    d_day = st.date_input("정산 날짜 (발송일 기준)", value=_cur_day,
                          key=f"rs_day_{_cur_day}",
                          help="이 날짜에 실제로 나간 발송건을 영수증과 맞춥니다.")
    if isinstance(d_day, date) and d_day != _cur_day:
        # 사람이 달력으로 고른 경우 — 정본을 따라 옮기고 배치를 버린다
        st.session_state['rs_day_val'] = d_day
        st.session_state.pop('rs_alloc', None)
    dmap = _disp_map()

    # 기준일보다 이른 날을 정산하면 그날 영수증이 재고에 잡히지 않는다. 조용히
    # 무시돼 "산 물건이 어디로 갔는지 모르겠다"가 된다 — 반드시 알려 준다.
    if _sd and str(d_day) < _sd:
        st.error(
            f"🚫 **정산일 {d_day} 이 재고 계산 시작일 {_sd} 보다 앞섭니다.** "
            f"이 날 영수증으로 산 물건은 **재고에 잡히지 않아**, 주문에 안 붙고 남은 금액이 "
            "어디에도 나타나지 않습니다.\n\n"
            f"이 날짜를 제대로 정산하려면 위 **⚙️ 재고 계산 시작일**을 **{d_day} 이전**으로 "
            "바꿔 저장하세요. (배치·청구 자체는 지금도 되지만 남은 재고가 유실됩니다.)")

    # 직접구매 계정은 자기가 사서 자기가 보낸다 — 그 발송건은 여기서 모으지 않는다.
    #   관리자가 대신 사 준 날(대리구매)만 이 정산일에 한해 켠다. 날짜별로 저장돼
    #   다른 날은 다시 꺼진 채로 시작한다(켜 둔 걸 잊어 자기 구매분이 청구되는 일 방지).
    try:
        _sp_users = [u['username'] for u in get_all_users()
                     if not u.get('is_admin') and _rs.is_self_purchase(u['username'])]
    except Exception:
        _sp_users = []
    if _sp_users:
        _sp_on_cur = str(d_day) in _rs.include_self_dates()
        _sp_on = st.checkbox(
            "🏪 직접구매 계정 발송건도 모으기 — "
            + " · ".join(dmap.get(u, u) for u in _sp_users)
            + " (관리자가 대신 사 준 날만 켜세요)",
            value=_sp_on_cur, key=f"rs_incl_self_{d_day}",
            help="직접구매 계정은 자기가 사서 자기가 보내므로 기본으로 발송건을 모으지 "
                 "않습니다(발송 현황·매칭·미매칭 잠금·재고 차감 모두에서 빠집니다). "
                 "켜면 이 정산일에만 그 사람 발송건이 매칭 대상에 들어오고, 여기서 "
                 "붙은 행은 대리구매로 청구됩니다.")
        if _sp_on != _sp_on_cur:
            _rs.set_include_self(str(d_day), _sp_on)
            st.session_state.pop('rs_alloc', None)   # 대상이 바뀌었으니 배치를 다시 돌린다
            st.rerun()
        if not _sp_on:
            st.caption("🏪 직접구매 계정("
                       + " · ".join(dmap.get(u, u) for u in _sp_users)
                       + ") 발송건은 **모으지 않습니다** — 본인이 직접 구매·발송.")

    # 영수증↔발송 매칭은 발송 기록이 있어야 성립한다. 없으면 매칭이 아니라
    # 관리자 수작업이 되므로, 어느 사용자가 비어 있는지 먼저 보여준다.
    try:
        _cov = _rs.dispatch_coverage(str(d_day))
    except Exception:
        _cov = []
    if _cov:
        _none = [c for c in _cov if c['orders'] and not c['dispatched']]
        _c_tot_o = sum(c['orders'] for c in _cov)
        _c_tot_d = sum(c['dispatched'] for c in _cov)
        st.markdown(f"**🚚 {d_day} 발송 기록** — 주문 {_c_tot_o}건 중 "
                    f"발송 **{_c_tot_d}건**")
        # 발송 칸은 숫자를 고치는 곳이 아니다 — 발송 기록을 센 값이라, 고치려면
        # '어느 주문이 나갔는지'를 넣어야 한다. 행을 누르면 그 사람의 미발송 주문이
        # 바로 아래 펼쳐져 거기서 발송됨으로 처리한다. (예전엔 이 표가 보기 전용이라
        # 발송 칸을 눌러 1로 고쳐도 아무 일도 없었다.)
        _cov_ev = st.dataframe(pd.DataFrame([{
            '사용자': dmap.get(c['username'], c['username']),
            '주문': c['orders'], '발송': c['dispatched'],
            '미발송': max(0, c['orders'] - c['dispatched']),
            '상태': '✅' if c['dispatched'] else ('⚠️ 발송 기록 없음' if c['orders'] else '-'),
        } for c in _cov]), use_container_width=True, hide_index=True,
            on_select="rerun", selection_mode="single-row", key=f"rs_cov_tbl_{d_day}")
        st.caption("👆 사용자 행을 누르면 그 사람의 미발송 주문이 아래에 펼쳐집니다 — "
                   "앱 밖에서 보낸 건은 거기서 **발송됨으로 처리**하세요.")
        try:
            _cov_sel = list(_cov_ev.selection.rows)
        except Exception:
            _cov_sel = []
        if _cov_sel and _cov_sel[0] < len(_cov):
            _cu = _cov[_cov_sel[0]]['username']
            try:
                _cul = _rs.undispatched_orders(_cu, str(d_day)) or []
            except Exception:
                _cul = []
            _cul, _ = _drop_online_marked(_cul, _cu)
            with st.container(border=True):
                st.markdown(f"**{dmap.get(_cu, _cu)}** · {d_day} 미발송 **{len(_cul)}건**")
                if not _cul:
                    st.caption("미발송 주문이 없습니다.")
                else:
                    if st.button("🔄 네이버에서 발송정보 가져오기", key=f"rs_cov_pull_{d_day}_{_cu}",
                                 help="스마트스토어센터에서 직접 발송한 건은 네이버 송장·발송일로 "
                                      "기록합니다."):
                        import dispatch_sync as _dsync
                        with st.spinner("네이버 발송정보 조회 중..."):
                            _pr = _dsync.pull_naver_dispatch(
                                _cu, [o.get('order_no') for o in _cul])
                        if _pr.get('error'):
                            st.error(f"⚠️ {_pr['error']}")
                        else:
                            _sv = _pr.get('saved') or {}
                            st.session_state[f'_rs_pull_msg_{d_day}'] = (
                                f"🔄 {dmap.get(_cu, _cu)} — "
                                + (", ".join(f"{_dd} 발송 {_nn}건" for _dd, _nn in sorted(_sv.items()))
                                   or "네이버에도 발송된 건 없음")
                                + f" · 미발송 {len(_pr.get('not_shipped') or [])}건"
                                + (" — 네이버에 없으면 아래 **발송됨으로 처리**에서 체크하세요."
                                   if _pr.get('not_shipped') else ""))
                            st.session_state.pop('rs_alloc', None)
                            st.rerun()
                    _pm = st.session_state.get(f'_rs_pull_msg_{d_day}')
                    if _pm and dmap.get(_cu, _cu) in _pm:
                        st.info(_pm)
                    _render_manual_dispatch(_cul, _cu, d_day, dmap, expanded=True, kp='cov')
        # 발송된 건을 바로 볼 수 있어야 한다. 표의 '발송 N건'만으로는 무엇이
        # 나갔는지 알 수 없어, 확인하려면 매번 DB를 뒤져야 했다.
        _has = [c for c in _cov if c['dispatched']]
        if _has:
            with st.expander(f"🚚 발송된 건 보기 — {_c_tot_d}건", expanded=False):
                _dlbl = [f"{dmap.get(c['username'], c['username'])} "
                         f"— 발송 {c['dispatched']}건" for c in _has]
                _dk3 = st.selectbox("사용자", _dlbl, key=f"rs_dsp_u_{d_day}")
                _du3 = _has[_dlbl.index(_dk3)]['username']
                try:
                    from db import get_dispatched_orders_with_details as _gdo
                    _dl = _gdo(_du3, str(d_day)) or []
                except Exception as _e:
                    _dl = []
                    st.error(f"발송 내역 조회 실패: {_e}")
                if not _dl:
                    st.caption("이 날짜의 발송 기록이 없습니다.")
                else:
                    st.dataframe(pd.DataFrame([{
                        '주문번호': str(x.get('order_no') or ''),
                        '수취인': str(x.get('recipient') or ''),
                        '상품명': str(x.get('product_name') or '')[:40],
                        '수량': int(x.get('qty') or 1),
                        '송장번호': str(x.get('tracking_no') or ''),
                        '택배사': str(x.get('courier') or ''),
                        '경로': ('업로드' if str(x.get('platform') or '') == 'upload'
                               else str(x.get('platform') or '')),
                    } for x in _dl]), use_container_width=True, hide_index=True)
                    st.caption(f"{dmap.get(_du3, _du3)} · {len(_dl)}건 "
                               "· 경로 '업로드'는 발송 파일로 넣은 건입니다.")
                    # 실제로 안 나간 주문이 들어갔을 때(합배송 자동 덧붙이기 등) 빼는 길
                    _rm_lbl = {f"{x.get('order_no')} · {x.get('recipient') or ''} · "
                               f"{str(x.get('product_name') or '')[:24]} · 송장 {x.get('tracking_no') or '-'}":
                               str(x.get('order_no') or '') for x in _dl if x.get('order_no')}
                    _rm_pick = st.multiselect("🗑 실제로 안 나간 주문 고르기 (발송 기록에서 뺍니다)",
                                              list(_rm_lbl), key=f"rs_dsp_rm_{d_day}_{_du3}")
                    if _rm_pick and st.button(f"🗑 {len(_rm_pick)}건 발송 기록에서 빼기",
                                              key=f"rs_dsp_rmb_{d_day}_{_du3}"):
                        try:
                            from db_dispatch_log import remove_dispatch as _rmd
                            _rmres = _rmd(_du3, [_rm_lbl[k] for k in _rm_pick], str(d_day))
                            st.session_state['_rs_rematch'] = True   # 발송건이 줄었다 — 매칭을 다시 돌린다
                            st.session_state.pop('rs_alloc', None)
                            st.success(f"🗑 발송 기록 {_rmres['removed']}건을 뺐습니다"
                                       + (f" · 재고 {_rmres['stock_restored']}건 되돌림" if _rmres['stock_restored'] else "")
                                       + " — 다시 매칭하세요.")
                            st.rerun()
                        except Exception as _e:
                            st.error(f"빼기 실패: {_e}")
                    try:
                        _csv2 = pd.DataFrame(_dl).to_csv(index=False).encode('utf-8-sig')
                        st.download_button("📥 발송 목록 CSV", data=_csv2,
                                           file_name=f"발송_{_du3}_{d_day}.csv",
                                           mime="text/csv",
                                           key=f"rs_dsp_dl_{d_day}_{_du3}")
                    except Exception:
                        pass

        # 잘못된 날짜로 들어간 발송 기록을 옮긴다 — 파일 없이도 고칠 수 있어야 한다
        _render_dispatch_move(dmap, d_day)

        # 주문은 있는데 송장등록이 안 된 건 — **보여주기만** 한다.
        # 송장등록은 사용자가 자기 스토어에서 하는 일이라 관리자가 대신 누르면
        # 실제 상태와 어긋난다. 관리자에게 필요한 건 '누가 아직 안 했나'다.
        # 건수는 **목록과 같은 방법으로** 센다. 전에는 라벨이 '주문 수 − 발송 수'
        # 였는데 그건 서로 다른 두 집계의 뺄셈이라 목록과 안 맞았다(실측: 라벨
        # 14건 / 목록 5건). 주문번호가 빈 옛 행은 목록에서 빠지고, 발송 기록에
        # 다른 날짜 주문이 섞이면 뺄셈이 어긋난다. 실제 목록 길이가 정답이다.
        #   온라인몰로 지정한 건은 송장을 기다릴 이유가 없으니 여기서도 뺀다 —
        #   라벨·목록·설명 세 숫자가 같은 기준을 써야 한다.
        _pend, _plist, _pdrop = [], {}, {}
        for _c in _cov:
            if not _c.get('orders'):
                continue
            try:
                _ul = _rs.undispatched_orders(_c['username'], str(d_day)) or []
            except Exception:
                _ul = []
            _ul, _nd = _drop_online_marked(_ul, _c['username'])
            if _ul:
                _plist[_c['username']] = _ul
                _pdrop[_c['username']] = _nd
                _pend.append(_c)
        if _pend:
            _pend_n = sum(len(v) for v in _plist.values())
            with st.expander(f"📮 송장등록 안 된 주문 {_pend_n}건 — 어느 건인지 보기",
                             expanded=False):
                st.caption("송장등록은 **각 사용자가 자기 스토어에서** 하는 일입니다. "
                           "여기서는 아직 안 된 주문이 무엇인지 확인해 해당 사용자에게 "
                           "알려주세요. 등록이 끝나면 자동으로 발송으로 잡혀 "
                           "영수증과 매칭됩니다.")
                # ── 앱 밖(스마트스토어센터)에서 발송한 건 — 네이버에서 가져온다 ──
                #   일괄발송이 실패해 건별로 처리한 날, 이 목록에 남은 건 대부분
                #   실제로는 나간 주문이다(oxo 9/29). 네이버 발송정보로 기록을 채운다.
                _pull_msg = st.session_state.get(f'_rs_pull_msg_{d_day}')
                if _pull_msg:
                    st.info(_pull_msg)
                if st.button(f"🔄 네이버에서 발송정보 가져오기 ({_pend_n}건 · "
                             f"{len(_plist)}명)", key=f"rs_pull_{d_day}",
                             help="이 목록의 주문을 네이버에 조회해, 스마트스토어센터에서 "
                                  "직접 발송한 건은 송장번호·발송일로 발송 기록에 넣습니다. "
                                  "네이버에서도 미발송인 건은 그대로 둡니다."):
                    import dispatch_sync as _dsync
                    _parts, _left_n = [], 0
                    with st.spinner("네이버 발송정보 조회 중..."):
                        for _pu2, _lst2 in _plist.items():
                            _res2 = _dsync.pull_naver_dispatch(
                                _pu2, [o.get('order_no') for o in _lst2])
                            if _res2.get('error'):
                                _parts.append(f"{dmap.get(_pu2, _pu2)}: ⚠️ {_res2['error']}")
                                continue
                            _sv = _res2.get('saved') or {}
                            _left_n += len(_res2.get('not_shipped') or [])
                            if _sv:
                                _parts.append(f"{dmap.get(_pu2, _pu2)} " + ", ".join(
                                    f"{_dd} 발송 {_nn}건" for _dd, _nn in sorted(_sv.items())))
                    st.session_state[f'_rs_pull_msg_{d_day}'] = (
                        "🔄 네이버 발송정보 반영 — "
                        + (" · ".join(_parts) if _parts else "발송된 건 없음")
                        + f"  ·  네이버에서도 미발송 {_left_n}건"
                        + "\n\n발송일이 이 정산일과 다르면 그 날짜 정산에 잡힙니다 "
                          "(위 '📅 발송 기록 날짜 옮기기'로 옮길 수 있습니다). "
                          "**미리보기를 다시 누르면** 매칭에 반영됩니다.")
                    st.session_state.pop('rs_alloc', None)
                    st.rerun()
                _plabels = [f"{dmap.get(c['username'], c['username'])} "
                            f"— 미등록 {len(_plist[c['username']])}건" for c in _pend]
                _pk = st.selectbox("사용자", _plabels, key=f"rs_md_u_{d_day}")
                _pu = _pend[_plabels.index(_pk)]['username']
                try:
                    _ulist = list(_plist.get(_pu) or [])
                except Exception as _e:
                    _ulist = []
                    st.error(f"목록 조회 실패: {_e}")
                if not _ulist:
                    st.caption("미등록 주문이 없습니다.")
                else:
                    # 미등록 주문에는 **온라인몰에서 사서 코스트코가 직접 보낸 건**이
                    # 섞여 있다. 그 건은 기다려도 송장이 영영 안 올라온다 — 관리자가
                    # 보낸 게 아니기 때문이다. 그대로 두면 물건값이 청구되지 않는다.
                    # 지정 패널이 아래에 따로 있지만 **미리보기를 돌린 뒤에야** 나온다.
                    # 미등록 목록을 들여다보는 이 자리에서 바로 골라야 한다.
                    _dropped = int(_pdrop.get(_pu) or 0)
                    st.caption(f"{dmap.get(_pu, _pu)} · {len(_ulist)}건 미등록"
                               + (f" · 이미 온라인몰로 지정된 {_dropped}건은 뺐습니다"
                                  if _dropped else ""))
                    _render_online_mark(_ulist, _pu, d_day, USERNAME)
                    _render_manual_dispatch(_ulist, _pu, d_day, dmap)
                    try:
                        _csv = pd.DataFrame(_ulist).to_csv(index=False).encode('utf-8-sig')
                        st.download_button("📥 미등록 목록 CSV", data=_csv,
                                           file_name=f"미등록_{_pu}_{d_day}.csv",
                                           mime="text/csv", key=f"rs_md_dl_{d_day}_{_pu}")
                    except Exception:
                        pass

        if _none:
            # 사용자들은 대개 오후 6~7시에 송장을 등록한다. 그 전에 정산을 돌리면
            # 발송이 비어 매칭이 안 되는데, 이건 고장이 아니라 아직 이른 것이다.
            from datetime import datetime as _dtn
            _now = _dtn.now()
            _early = (str(d_day) == _now.strftime('%Y-%m-%d') and _now.hour < 19)
            st.warning(
                "⚠️ **발송 기록이 없어 영수증과 매칭할 수 없는 사용자** — "
                + " · ".join(f"{dmap.get(c['username'], c['username'])} "
                             f"(주문 {c['orders']}건)" for c in _none[:8])
                + ("  ·  🕕 사용자들은 보통 **오후 6~7시**에 송장을 등록합니다. "
                   "지금은 그 전이라 비어 있는 것이 정상입니다 — "
                   "등록이 끝난 뒤 다시 미리보기를 누르세요."
                   if _early else
                   "  ·  바로 아래 **🚚 2. 누락된 발송건 올리기**에 택배사 파일을 올리거나 "
                   "각 사용자가 송장 등록으로 발송처리하면 매칭 대상이 됩니다. "
                   "그 전에는 아래에서 손으로 배정할 수밖에 없습니다."))

    st.markdown("##### 🚚 2. 누락된 발송건 올리기")
    st.caption("위 표에 **발송 기록 없음**이 있으면 택배사 발송 파일을 올려 채우세요. "
               "주문번호로 사용자에게 자동 분류됩니다.")

    # ── 1-a) 🚚 발송 파일 업로드 — 주문번호로 사용자 분류 ──
    #   영수증과 발송건을 함께 올려야 각 사용자의 주문건이 정리된다.
    #   구매내역 정산은 그 결과를 확인·검수만 한다.
    try:
        import dispatch_upload as _du
        _du.render_panel(_disp_map(), USERNAME)
    except Exception as _e:
        st.caption(f"⚠️ 발송 파일 업로드 화면을 열지 못했습니다: {_e}")

    st.divider()
    st.subheader("🧾 3. 영수증 업로드")


    st.caption(
        "코스트코 영수증 PDF를 올리면 **상품번호로 각 사용자 주문에 배치**하고, "
        "각 주문 구입가에 **영수증 실단가**를 반영합니다. 사용자별 구매금액 정산표도 만들어집니다."
    )

    # ── 0) 🧹 영수증 초기화 — 표·사진 판독·올린 파일을 전부 비우고 처음부터 (11/10 요청)
    #   업로드 칸은 Streamlit이 직접 비울 수 없어 키에 번호를 붙여 새 칸으로 바꾼다.
    _upn = int(st.session_state.get('_rs_up_nonce') or 0)
    _ups = f"_{_upn}" if _upn else ""
    _rst_msg = st.session_state.pop('_rs_clear_msg', None)
    if _rst_msg:
        st.success(_rst_msg)
    with st.expander("🧹 영수증 초기화 (표·판독·올린 파일 비우고 처음부터)", expanded=False):
        try:
            _mine = get_receipt_items_by_date(USERNAME, str(d_day), owner=USERNAME) or []
        except Exception:
            _mine = []
        st.caption("판독이 엉켰을 때 씁니다. 화면의 영수증 표, 사진 판독 결과, 올린 PDF·사진을 "
                   "모두 비웁니다. 저장된 영수증은 아래를 체크했을 때만 지웁니다.")
        _del_saved = st.checkbox(
            f"{d_day} 에 내가 저장한 영수증도 삭제 ({len(_mine)}줄) — 되돌릴 수 없음",
            key=f"rs_clear_del{_ups}", disabled=not _mine,
            help="체크하면 그날 내가 올린 영수증 줄을 DB에서 지웁니다. 다른 사람이 올린 영수증은 "
                 "그대로입니다. 지운 뒤 새로 올려 저장하고 정산 매칭을 다시 하세요.")
        if st.button("🧹 초기화", key=f"rs_clear_btn{_ups}",
                     type="primary" if _del_saved else "secondary"):
            for _k in ('rs_receipt_items', '_rs_preads', '_rs_pcomp', '_rs_photo_base',
                       '_rs_pdf_items', '_rs_fkey', '_rs_fails', 'rs_alloc', '_rs_unsaved',
                       '_rs_reset_dates', '_rs_reparse', '_rs_price_detail'):
                st.session_state.pop(_k, None)
            st.session_state['_rs_up_nonce'] = _upn + 1
            _gone = 0
            if _del_saved:
                try:
                    _gone = delete_receipt_items_by_date(USERNAME, str(d_day), owner=USERNAME) or 0
                except Exception as _e:
                    st.session_state['_rs_clear_msg'] = f"⚠️ 표는 비웠지만 저장된 영수증 삭제 실패: {_e}"
                    st.rerun()
            st.session_state['_rs_clear_msg'] = (
                "🧹 영수증 표·판독·올린 파일을 비웠습니다"
                + (f" · {d_day} 저장된 내 영수증 {_gone}줄 삭제 — 새로 올려 저장한 뒤 정산 매칭을 다시 하세요"
                   if _del_saved else " (저장된 영수증은 그대로)"))
            st.rerun()

    # ── 1) 영수증 업로드 (선택) — 자동 인식 시도 후 표에 채움 ──
    files = st.file_uploader(
        "코스트코 영수증 PDF (여러 개 가능)", type=['pdf'],
        key=f"rs_pdf{_ups}", accept_multiple_files=True
    )
    # 파일 이름만으로 키를 만들면, 판독 로직을 고친 뒤 같은 파일을 다시 올려도
    # '이미 읽은 파일'로 보고 건너뛴다. 크기와 '다시 읽기' 횟수를 함께 넣는다.
    _reparse = int(st.session_state.get('_rs_reparse') or 0)
    _fkey = (tuple(sorted((f.name, getattr(f, 'size', 0)) for f in files)), _reparse) \
        if files else ()
    if files and st.button("🔄 올린 영수증 다시 읽기", key="rs_reparse_btn",
                           help="판독이 틀렸거나 프로그램이 바뀐 뒤 같은 파일을 "
                                "다시 읽습니다."):
        st.session_state['_rs_reparse'] = _reparse + 1
        st.session_state.pop('_rs_fkey', None)
        st.rerun()
    if files and st.session_state.get('_rs_fkey') != _fkey:
        parsed, fails = [], []
        import ai_service as _ais
        _ak0, _gk0 = _ais.get_ai_keys(settings)
        with st.spinner("영수증 인식 중..."):
            for f in files:
                try:
                    items, err = parse_costco_receipt_pdf(f)
                except Exception as e:
                    items, err = None, f"파싱 예외: {e}"
                if items:
                    parsed.extend(items)
                    continue
                # ── 글자 없는 스캔 PDF → 페이지를 그림으로 렌더해 AI 비전으로 읽는다.
                #    코스트코 앱에서 받은 영수증이 대개 이 형태다.
                if not (_ak0 or _gk0):
                    fails.append((f.name, (err or '인식 실패')
                                  + " · AI 키가 없어 이미지 판독도 불가"))
                    continue
                _imgs, _rerr = render_pdf_to_images(f)
                if _rerr or not _imgs:
                    fails.append((f.name, f"{err or '인식 실패'} · 이미지 변환도 실패({_rerr})"))
                    continue
                _got = 0
                for _pi, (_ib, _mt) in enumerate(_imgs, 1):
                    _d, _de = _ais.parse_receipt_photo(_ak0, _ib, _mt, gemini_key=_gk0)
                    if _de or not _d:
                        continue
                    _rd = _d.get('purchase_date', '') or ''
                    for _it in (_d.get('items') or []):
                        if not str(_it.get('상품명', '') or '').strip():
                            continue
                        parsed.append({
                            '상품번호': str(_it.get('상품번호', '') or ''),
                            '상품명': _it.get('상품명', ''),
                            '수량': int(_it.get('수량') or 1),
                            '단가': int(_it.get('단가') or 0),
                            '금액': int(_it.get('금액') or 0),
                            '할인': int(_it.get('할인') or 0),
                            'receipt_date': _rd,
                        })
                        _got += 1
                    if not _d.get('_verified', True):
                        fails.append((f"{f.name} p{_pi}",
                                      "금액·수량 자가검증 불일치 — 아래 표에서 값을 확인하세요: "
                                      + " / ".join((_d.get('_check') or [])[:2])))
                if _got:
                    st.info(f"📄 {f.name} — 글자가 없는 스캔 PDF라 "
                            f"이미지 {len(_imgs)}쪽을 AI로 읽어 {_got}품목 인식했습니다. "
                            "값이 맞는지 아래 표에서 확인하세요.")
                else:
                    fails.append((f.name, f"{err or '인식 실패'} · AI 이미지 판독도 품목을 못 찾음"))
        parsed, _snap0 = _rs.snap_items_to_catalog(parsed)
        if _snap0:
            with st.expander(f"🔧 상품번호 자동 교정 {len(_snap0)}건", expanded=False):
                for _l in _snap0:
                    st.caption("· " + _l)
        merged = _rs.merge_receipt_lines(parsed)
        st.session_state['rs_receipt_items'] = list(merged.values())
        # 읽은 것과 저장한 것은 다르다. 예전에는 PDF를 올리는 순간
        # 바로 DB에 썼다 — 판독이 틀려도 사람이 보기 전에 재고와 공유DB 매장가까지
        # 바꿔 놓았다(9/8 KS그릭요거트 수량이 64로 읽혀 895,360원이 재고로 잡혔다).
        # 이제 표에만 채우고, 저장은 사람이 확인한 뒤에만 한다.
        st.session_state['_rs_unsaved'] = True
        st.session_state['_rs_fkey'] = _fkey
        # 표가 PDF 것으로 바뀌었다 — 이게 사진 판독의 바탕이 되고, 올라 있는 사진은
        # (다시 읽지 않고) 그 위에 다시 덮어쓴다
        st.session_state['_rs_photo_base'] = list(merged.values())
        st.session_state.pop('_rs_pcomp', None)
        st.session_state['_rs_pdf_items'] = list(merged.values())
        st.session_state['_rs_fails'] = fails
        st.session_state.pop('rs_alloc', None)   # 새 업로드 → 이전 미리보기 초기화
        # 정산일은 화면 맨 위에서 사람이 고른다 — 여기서 지우면 위젯 생성 뒤
        # 수정이라 StreamlitAPIException이 난다. 날짜가 어긋나면 아래 '정산 매칭'
        # 단계에서 경고와 '그 날짜로 맞추기' 버튼이 뜬다.


    # ── 1-b) 📱 영수증 사진 (휴대폰 촬영) — PDF가 없을 때 ──
    #   코스트코에서 장 본 직후 종이 영수증을 찍어 바로 정산할 수 있게 한다.
    #   판독 결과는 PDF와 같은 형태({상품번호,상품명,수량,단가})라 이후 배치 로직은 공용.
    # 촬영과 갤러리를 나눈다 — 업로더가 하나뿐이고 카메라를 강제해서, 이미 찍어 둔
    # 사진(갤러리)을 올릴 길이 없었다. 왼쪽만 카메라, 오른쪽은 파일 선택.
    _phc1, _phc2 = st.columns(2)
    _ph_cam = _phc1.file_uploader(
        "📷 영수증 촬영 (누르면 카메라 · 여러 장)",
        type=['jpg', 'jpeg', 'png', 'webp', 'heic', 'heif'],
        key=f"rs_photo{_ups}", accept_multiple_files=True)
    _ph_gal = _phc2.file_uploader(
        "🖼 갤러리·파일에서 선택",
        type=['jpg', 'jpeg', 'png', 'webp', 'heic', 'heif'],
        key=f"rs_photo_gal{_ups}", accept_multiple_files=True)
    from pages_lib.receipt_page import inject_native_camera as _inject_cam
    _inject_cam("영수증 촬영")   # 왼쪽만: 탭 → 폰 기본 카메라 → 촬영 → 자동 업로드
    _ph_all = list(_ph_cam or []) + list(_ph_gal or [])
    # 사진마다 판독 결과를 기억해 두고(_rs_preads), 표는 매번
    #   (사진 읽기 전 표 _rs_photo_base) + (지금 올라 있는 사진들의 판독)
    # 으로 **다시 짠다** — compose_photo_reads. 예전엔 읽을 때마다 앞 표에 수량을 더해서,
    # 같은 영수증을 다시 찍거나 불러온 저장 영수증 위에 읽으면 수량이 두 배가 됐다(11/10).
    # 이미 읽은 사진은 다시 읽지 않는다 — 폰 카메라는 사진이 한 장씩 추가되고,
    # 파일 이름도 폰에서는 전부 'image.jpg'라 file_id로 구분한다.
    def _pid(_f):
        return str(getattr(_f, 'file_id', '') or (_f.name, getattr(_f, 'size', 0)))
    _preads = dict(st.session_state.get('_rs_preads') or {})
    _all_ids = [_pid(f) for f in _ph_all]
    _ph = [f for f in _ph_all if _pid(f) not in _preads]
    _pkey = tuple(sorted(_all_ids))

    def _photo_reparse_btn():
        if not (_ph_all and _preads):
            return
        if st.button("🔄 사진 다시 판독 (표 비우고 새로 읽기)", key="rs_photo_reparse",
                     help="판독이 틀렸을 때 누르세요. 표를 **비우고**(올려 둔 PDF 품목만 남김) 지금 "
                          "올라 있는 사진을 처음부터 다시 읽습니다. 저장하면 그날 저장된 영수증도 "
                          "새 판독값으로 통째로 바뀌고, 앞 판독이 엉뚱한 날짜로 저장한 줄도 지웁니다. "
                          "표에서 직접 고친 값은 사라집니다."):
            # 11/10 요청: 재판독은 '초기화 후 새로' — 예전엔 사진 읽기 전 표(불러온 저장
            # 영수증·저장한 표)를 바탕으로 남겨, 틀린 번호로 읽힌 줄이 그대로 남았다.
            # 지울 후보는 **사진 판독이 남긴 날짜만** — 불러온 다른 날 영수증은 건드리지 않는다
            _old_dates = {str(v.get('date') or '') for v in _preads.values() if v.get('date')}
            st.session_state['_rs_reset_dates'] = sorted(
                set(st.session_state.get('_rs_reset_dates') or []) | _old_dates)
            _base0 = list(st.session_state.get('_rs_pdf_items') or []) if files else []
            st.session_state['_rs_photo_base'] = _base0
            st.session_state['rs_receipt_items'] = list(_base0)
            st.session_state['_rs_unsaved'] = True
            st.session_state.pop('_rs_preads', None)
            st.session_state.pop('_rs_pcomp', None)
            st.session_state.pop('rs_alloc', None)
            st.session_state['_rs_nocache'] = True     # 저장해 둔 판독 결과 말고 새로 읽는다
            st.session_state['_rs_fails'] = [x for x in (st.session_state.get('_rs_fails') or [])
                                              if x[0] not in {f.name for f in _ph_all}]
            st.rerun()
    if _ph_all and not _preads:
        # 사진을 처음 읽기 직전의 표(PDF·불러온 저장 영수증) — 사진 판독은 이 위에 덮어쓴다
        st.session_state['_rs_photo_base'] = list(st.session_state.get('rs_receipt_items') or [])
    _pfails = []
    if _ph:
        import ai_service
        from pages_lib.receipt_page import _image_for_ai
        _ak, _gk = ai_service.get_ai_keys(settings)
        if not (_ak or _gk):
            st.warning("⚠️ AI 키가 없어 사진 판독을 할 수 없습니다. 설정 탭 > 🤖 AI 설정에서 "
                       "Gemini 또는 Claude 키를 등록하세요.")
            _ph = []
        _pbar = st.progress(0.0, text=f"영수증 사진 {len(_ph)}장 판독 중... (동시에 읽습니다)") if _ph else None
        # 사진은 **동시에** 읽는다(11/11) — 예전엔 한 장씩이라 3장이면 3배를 기다렸다.
        #   '🔄 사진 다시 판독'을 누른 뒤에는 저장해 둔 판독 결과를 쓰지 않고 새로 읽는다.
        _ok_ph, _ok_img = [], []
        for _pf in _ph:
            _img, _ierr = _image_for_ai(_pf)
            if _ierr:
                _pfails.append((_pf.name, _ierr))
                _preads[_pid(_pf)] = {'name': _pf.name, 'sig': '', 'date': '', 'lines': []}
                continue
            _ok_ph.append(_pf)
            _ok_img.append(_img)
        _t0 = time.time()
        _res = ai_service.parse_receipt_photos(
            _ak, _ok_img, gemini_key=_gk,
            use_cache=not st.session_state.pop('_rs_nocache', False),
            on_done=lambda n, t: _pbar.progress(n / t, text=f"영수증 사진 판독 중... ({n}/{t}장 끝)"))
        _secs = int(time.time() - _t0)
        for _pf, (_data, _perr) in zip(_ok_ph, _res):
            if _perr or not _data:
                _pfails.append((_pf.name, _perr or '판독 실패'))
                _preads[_pid(_pf)] = {'name': _pf.name, 'sig': '', 'date': '', 'lines': []}
                continue
            _rdate = _data.get('purchase_date', '') or ''
            _lines = [{'상품번호': str(_it.get('상품번호', '') or ''),
                       '상품명': _it.get('상품명', ''),
                       '수량': int(_it.get('수량') or 1),
                       '단가': int(_it.get('단가') or 0),
                       '금액': int(_it.get('금액') or 0),
                       '할인': int(_it.get('할인') or 0),
                       'receipt_date': _rdate,
                       '_수정': bool(_it.get('_수정'))}
                      for _it in (_data.get('items') or [])
                      if str(_it.get('상품명', '') or '').strip()]
            # 이미 산 적 있는 상품 목록을 정답지로 삼아 번호·수량·이름 오독을 바로잡는다
            _lines, _snap = _rs.snap_items_to_catalog(_lines)
            if _snap:
                with st.expander(f"🔧 {_pf.name} — 자동 교정 {len(_snap)}건", expanded=False):
                    for _l in _snap:
                        st.caption("· " + _l)
            _sig = _rs.receipt_signature(_data)
            _preads[_pid(_pf)] = {'name': _pf.name, 'sig': '|'.join(map(str, _sig)) if _sig else '',
                                  'date': _rdate[:10], 'lines': _lines}
            _da = int(_data.get('discount_amount') or 0)
            _di = sum(int(x.get('할인') or 0) for x in (_data.get('items') or []))
            if _da and _da > _di:
                st.warning(
                    f"⚠️ {_pf.name} — 할인 **{fmt(_da)}원**을 읽었지만 어느 품목 "
                    f"것인지 가르지 못했습니다(품목별 합계 {fmt(_di)}원). "
                    "아래 표의 **할인** 칸에 직접 넣어 주세요 — 안 넣으면 "
                    "할인 전 가격으로 청구됩니다.")
            _note = ["저장해 둔 판독 결과(같은 사진)" if _data.get('_cached')
                     else f"{_data.get('_secs', 0)}초"]
            if _data.get('_rotated'):
                _note.append(f"사진이 기울어/뒤집혀 {_data['_rotated']}° 돌려 다시 읽음")
            if _data.get('_tiled'):
                _note.append("세로로 잘라 다시 읽음")
            if _data.get('_repaired'):
                _note.append(f"단가 {_data['_repaired']}줄 보정")
            if _note:
                st.caption(f"🔍 {_pf.name} — " + " · ".join(_note))
            if not _data.get('_verified', True):
                _pfails.append((_pf.name,
                                "금액·수량 자가검증 불일치 — 아래 표에서 값을 확인하세요: "
                                + " / ".join((_data.get('_check') or [])[:2])))
        if _pbar:
            _pbar.empty()
        if _ok_ph:
            st.caption(f"⏱ 사진 {len(_ok_ph)}장 판독 {_secs}초")
        st.session_state['_rs_fails'] = (st.session_state.get('_rs_fails') or []) + _pfails
    # 올라 있는 사진이 바뀌었으면(추가·삭제) 표를 다시 짠다 — 내린 사진의 품목도 빠진다
    _preads = {k: v for k, v in _preads.items() if k in _all_ids}
    st.session_state['_rs_preads'] = _preads
    if _preads and st.session_state.get('_rs_pcomp') != _pkey:
        _items, _pnotes = _rs.compose_photo_reads(
            st.session_state.get('_rs_photo_base') or [],
            [_preads[k] for k in _all_ids if k in _preads and not _preads[k].get('absorbed')])
        st.session_state['rs_receipt_items'] = _items
        st.session_state['_rs_pcomp'] = _pkey
        st.session_state['_rs_unsaved'] = True   # 저장은 사람이 확인한 뒤에
        st.session_state.pop('rs_alloc', None)
        for _n0 in _pnotes:
            st.info(_n0)
        _cnt = sum(len(v['lines']) for v in _preads.values())
        st.success(f"📱 사진 {len(_preads)}장 판독 {_cnt}줄 → 표 {len(_items)}품목 "
                   "(같은 영수증을 다시 읽으면 수량을 더하지 않고 덮어씁니다)")
    elif not _ph_all and st.session_state.get('_rs_pcomp'):
        # 사진을 모두 내렸다 — 사진 읽기 전 표로 되돌린다
        st.session_state['rs_receipt_items'] = list(st.session_state.get('_rs_photo_base') or [])
        st.session_state.pop('_rs_pcomp', None)
        st.session_state.pop('rs_alloc', None)
    _photo_reparse_btn()

    for fn, em in st.session_state.get('_rs_fails', []):
        st.warning(f"⚠️ 자동 인식 실패: **{fn}** — {em}. 아래 표에 **직접 입력**해서 정산할 수 있습니다.")

    # ── 2) 영수증 품목 (자동 인식 + 직접 추가/수정) ──
    st.subheader("🧾 영수증 품목")
    st.caption("자동 인식되면 표에 채워집니다. 인식이 안 되거나 빠진 게 있으면 **코스트코 상품번호·상품명·단가를 직접 입력**하세요. (행 추가 가능)")
    _seed = st.session_state.get('rs_receipt_items') or []
    if not _seed:
        # 세션이 비었다고 영수증이 없는 건 아니다 — 새로고침·재시작이면 DB에 있다.
        # 지난 날짜를 다시 열어 검수하려면 여기서 되읽어야 한다.
        try:
            _rdates = receipt_dates_with_items(limit=30)
        except Exception:
            _rdates = []
        if _rdates:
            _dopts = [f"{_d} ({_c}종)" for _d, _c in _rdates]
            _dc1, _dc2 = st.columns([2, 1])
            _dpick = _dc1.selectbox("저장된 영수증 불러오기", ['(선택)'] + _dopts,
                                    key="rs_load_date")
            _dc2.write("")
            if _dpick != '(선택)' and _dc2.button("📂 불러오기", key="rs_load_btn",
                                                use_container_width=True):
                _dsel = _rdates[_dopts.index(_dpick)][0]
                _got = get_receipt_items_by_date(USERNAME, _dsel)
                if _got:
                    st.session_state['rs_receipt_items'] = _got
                    st.session_state.pop('rs_alloc', None)
                    st.rerun()
                else:
                    st.warning(f"{_dsel} 영수증을 찾지 못했습니다.")
        _seed = st.session_state.get('rs_receipt_items') or []
    # 영수증 날짜는 **줄마다** 들고 다닌다(표의 '영수증일' 칸).
    # 예전엔 상품번호→날짜 사전으로 되붙였는데, 두 날 영수증을 같이 올리면
    # 양쪽에 다 있는 상품은 나중 날짜 하나로 덮였다. 저장은 (날짜,번호,이름)이
    # 키라 앞 날 줄이 통째로 사라졌다 — 10/15·10/16을 함께 올린 날 15일 다우니·
    # 이디야골드·라페르미에 등 6줄이 16일로 옮겨지고 15일 수량은 없어졌다.
    # 사전은 날짜 칸이 빈 줄(직접 추가한 줄)의 보조값으로만 쓴다.
    _rd_by_cno = {_n(p.get('상품번호')): (p.get('receipt_date', '') or '')
                  for p in _seed if _n(p.get('상품번호'))}
    _seed_rows = [{'영수증일': _n(p.get('receipt_date'))[:10],
                   '상품번호': _n(p.get('상품번호')), '상품명': _n(p.get('상품명')),
                   '수량': int(p.get('수량') or 1),
                   '정가': int(p.get('정가단가') or p.get('단가') or 0),
                   '할인': int(p.get('할인') or 0),
                   '단가': int(float(p.get('단가') or 0))}
                  for p in _seed] or [{'영수증일': '', '상품번호': '', '상품명': '', '수량': 1,
                                       '정가': 0, '할인': 0, '단가': 0}]
    edited = st.data_editor(
        pd.DataFrame(_seed_rows), num_rows='dynamic', use_container_width=True,
        key=f"rs_item_editor_{hashlib.md5(str(_seed_rows).encode()).hexdigest()[:8]}",
        column_config={
            '영수증일': st.column_config.TextColumn(
                '영수증일', help='이 줄이 찍힌 영수증 날짜(YYYY-MM-DD). 비우면 같이 올린 '
                               '영수증 날짜나 정산 날짜로 채웁니다.'),
            '상품번호': st.column_config.TextColumn('코스트코 상품번호'),
            '상품명': st.column_config.TextColumn('상품명'),
            '수량': st.column_config.NumberColumn('수량', min_value=1, step=1),
            '정가': st.column_config.NumberColumn(
                '정가(원)', min_value=0, step=100,
                help='영수증에 찍힌 단가. 가격DB에는 이 값이 들어갑니다.'),
            '할인': st.column_config.NumberColumn(
                '할인(원)', min_value=0, step=100,
                help='그 품목에 붙은 쿠폰(CPN) 합계. 수량 전체에 대한 금액입니다.'),
            '단가': st.column_config.NumberColumn(
                '실단가(원)', min_value=0, step=100,
                help='실제로 낸 단가 = (정가×수량 − 할인) ÷ 수량. 청구는 이 값으로 합니다.'),
        },
    )
    st.caption("**실단가**로 청구합니다 — 쿠폰(CPN) 할인을 뺀 실제 지불 단가입니다. "
               "**정가**는 가격DB에 저장돼 다음 예상가로 쓰입니다(일회성 쿠폰가를 "
               "상품 표준가로 굳히지 않기 위해서입니다).")
    receipt_items = []
    for r in edited.to_dict('records'):
        cno = _n(r.get('상품번호'))
        try:
            up = int(float(r.get('단가') or 0))
        except (TypeError, ValueError):
            up = 0
        if cno and up > 0:
            # 관리자가 정가·할인·수량을 고치면 실단가를 다시 계산한다.
            # 표에 손을 대는 이유가 대개 '판독이 틀려서'인데, 실단가만 남겨 두면
            # 고친 값이 청구에 반영되지 않는다.
            _lp = int(float(r.get('정가') or 0))
            _dc = int(float(r.get('할인') or 0))
            _qy = max(1, int(r.get('수량') or 1))
            if _lp > 0 and (_dc or _lp * _qy != up * _qy):
                _calc = max(0, _lp * _qy - _dc) // _qy
                if _calc > 0:
                    up = _calc
            receipt_items.append({'상품번호': cno, '상품명': _n(r.get('상품명')),
                                  '수량': _qy, '단가': up,
                                  '정가단가': _lp or up, '할인': _dc,
                                  'receipt_date': _row_rd(r.get('영수증일'))
                                                  or _rd_by_cno.get(cno, '')})
    # 날짜를 못 읽은 줄을 채운다. 긴 영수증을 여러 장으로 나눠 찍으면 날짜는
    # 맨 아래 한 장에만 찍혀 있어 나머지 사진의 품목은 날짜가 비고, 표에 직접
    # 넣은 줄도 날짜가 없다. 저장은 날짜 없는 줄을 버리므로(_persist_receipt)
    # 화면엔 'N종 저장'이라 뜨는데 실제론 날짜 있는 줄만 들어갔다
    # (10/13 사진 4장 → 1종만 저장). 같이 올린 영수증의 날짜가 하나면 그 날짜,
    # 아니면 정산 날짜로 채우고 화면에 알린다.
    _rd_known = sorted({x['receipt_date'] for x in receipt_items if x['receipt_date']})
    _rd_fill = _rd_known[0] if len(_rd_known) == 1 else str(d_day)
    _rd_missing = [x for x in receipt_items if not x['receipt_date']]
    for _x in _rd_missing:
        _x['receipt_date'] = _rd_fill
    if _rd_missing:
        st.info(f"📅 영수증 날짜를 못 읽은 **{len(_rd_missing)}줄**은 **{_rd_fill}** "
                + ("(같이 올린 영수증의 날짜)" if len(_rd_known) == 1 else "(정산 날짜)")
                + " 영수증으로 저장됩니다. 다른 날 영수증이면 맨 위 **정산 날짜**를 "
                  "그 날로 바꾼 뒤 저장하세요.")
    if receipt_items:
        # 판독이 이상한 줄을 저장 전에 잡는다. 예전엔 올리는 즉시 저장돼서
        # 수량 오독(9/8 KS그릭요거트 64개 = 895,360원)이 그대로 재고가 됐다.
        _odd = _rs.receipt_outliers(receipt_items)
        if _odd:
            st.error(
                f"🚨 **판독이 의심스러운 줄 {len(_odd)}건** — 저장 전에 표에서 확인하세요.\n\n"
                + "\n".join(f"- **{o['상품명']}** 수량 **{o['수량']}** · "
                            f"{fmt(o['단가'])}원 → 합계 {fmt(o['금액'])}원 ({o['이유']})"
                            for o in _odd[:6]))

        # 표에서 고친 값은 세션에만 있다 — 판독이 틀려 고쳤다면 그게 진짜 값이다.
        _unsaved = bool(st.session_state.get('_rs_unsaved'))
        if _unsaved:
            st.warning("⚠️ **아직 저장되지 않았습니다.** 읽어 온 값을 표에서 확인한 뒤 "
                       "아래 **영수증 저장**을 누르세요. 저장해야 재고·배치·청구에 쓰입니다. "
                       "(예전에는 올리는 즉시 저장돼서 잘못 읽은 값이 그대로 들어갔습니다)")
        _ec1, _ec2 = st.columns([1, 3])
        if _ec1.button("💾 영수증 저장", key="rs_items_save", use_container_width=True,
                       type="primary" if _unsaved else "secondary"):
            st.session_state['rs_receipt_items'] = list(receipt_items)
            # 저장한 표(표에서 고친 값 포함)가 이제 바탕이다 — 이미 읽은 사진은 여기에 들어
            # 있으니 다음 사진을 읽을 때 다시 얹지 않는다(고친 값이 판독값으로 되돌아가지 않게)
            st.session_state['_rs_photo_base'] = list(receipt_items)
            for _rv in (st.session_state.get('_rs_preads') or {}).values():
                _rv['absorbed'] = True
            _s2, _u2, _rm2, _p2, _pd2 = _rs.persist_receipt(USERNAME, list(receipt_items))
            # 재판독 뒤 저장 — 앞 판독이 남긴 날짜 중 이번 표에 없는 날짜는 지운다(초기화 후 저장).
            # 이번 표에 있는 날짜는 persist_receipt가 이미 통째로 바꿨다. 내가 올린 것만 지운다.
            _keep_d = {str(x.get('receipt_date') or '')[:10] for x in receipt_items}
            _gone = 0
            for _od in (st.session_state.pop('_rs_reset_dates', None) or []):
                if _od and _od not in _keep_d:
                    try:
                        _gone += delete_receipt_items_by_date(USERNAME, _od, owner=USERNAME) or 0
                    except Exception:
                        pass
            if _gone:
                st.caption(f"🧹 앞 판독이 다른 날짜로 저장했던 {_gone}줄을 지웠습니다")
            if _pd2['error']:
                st.caption(f"⚠️ 영수증 DB 저장 실패: {_pd2['error']}")
            st.session_state['_rs_price_detail'] = _pd2
            st.session_state.pop('rs_alloc', None)
            st.session_state['_rs_unsaved'] = False
            _msg = (f"💾 영수증 {len(receipt_items)}종 저장 — 신규 {_s2} · 갱신 {_u2} · "
                    f"가격DB 반영 {_p2}종")
            if _rm2:
                _msg += (f"\n\n🧹 이번에 올라오지 않은 옛 품목 **{_rm2}줄**을 지웠습니다 "
                         "— 그 날짜는 지금 표에 보이는 것이 전부입니다.")
            st.success(_msg)
            if _s2 == 0 and _u2 == 0:
                st.error("⚠️ **저장된 행이 0건입니다.** 영수증 날짜를 못 읽었을 때 이렇게 "
                         "됩니다 — 표의 날짜를 확인하세요. 이대로 두면 판 것은 사용으로 "
                         "잡히는데 산 것은 입고로 안 잡혀 재고가 음수가 됩니다.")
        _ec2.caption("표에서 **정가·할인·수량**을 고친 뒤 저장하세요 — 저장해야 "
                     "다음에 열 때도 남고, 재고·배치·청구에 그 값이 쓰입니다. "
                     "저장 전에는 DB에 아무것도 들어가지 않습니다.\n\n"
                     "**저장은 그 날짜를 통째로 교체합니다** — 잘못 읽은 값은 표에서 고쳐 "
                     "다시 저장하면 그대로 반영됩니다. 다만 하루에 영수증이 여러 장이면 "
                     "**한 번에 같이 올리세요** (나눠 저장하면 나중 것이 앞 것을 지웁니다).")
        _render_price_result()
        _t_qty = sum(int(x.get('수량') or 1) for x in receipt_items)
        _t_list = sum(int(x.get('정가단가') or x.get('단가') or 0) * int(x.get('수량') or 1)
                      for x in receipt_items)
        _t_disc = sum(int(x.get('할인') or 0) for x in receipt_items)
        _t_pay = sum(int(x.get('단가') or 0) * int(x.get('수량') or 1)
                     for x in receipt_items)
        _line = (f"🧾 **{len(receipt_items)}종 · 총수량 {_t_qty}개** · "
                 f"정가 {fmt(_t_list)}원")
        if _t_disc:
            _line += (f" − 할인 **{fmt(_t_disc)}원** = "
                      f"실지불 **{fmt(_t_pay)}원**")
        else:
            _line += f" = 실지불 **{fmt(_t_pay)}원**"
        st.markdown(_line)
        if _t_disc:
            st.caption(f"영수증의 '쿠폰합계'와 이 할인액이 같아야 맞게 읽은 것입니다. "
                       f"총수량은 영수증의 '총 판매 상품 수'와 같아야 합니다.")
    if not receipt_items:
        st.info("정산하려면 표에 **코스트코 상품번호 + 실단가(>0)** 가 있는 항목이 최소 1개 필요합니다.")
        # 매장에 가지 않은 날이 있다. 그날 나간 물건은 과거에 사 둔 재고이거나
        # 코스트코 온라인몰 직배송인데, 여기서 막으면 그 건들은 어디서도 청구할
        # 수 없다. 기본은 막되(영수증을 안 올린 실수가 훨씬 흔하다),
        # 사람이 '그런 날이다'라고 밝히면 열어 준다.
        if not st.checkbox(
                "🧾 영수증 없이 진행 — 매장에 안 간 날입니다 "
                "(**재고 출고** · **온라인몰 직배송**)",
                key="rs_no_receipt",
                help="매장에 가지 않아 영수증이 없는 날입니다. 그날 발송건은 "
                     "과거 구매분(재고)에서 이름으로 찾아 자동 차감되고, 코스트코 "
                     "온라인몰 직배송 건은 아래에서 지정합니다. "
                     "영수증 올리는 것을 잊은 것이라면 체크하지 마세요 — "
                     "그날 산 물건이 재고로 안 잡힙니다."):
            _moved_note()
            return
        st.caption("🧾 영수증 없이 진행합니다 — 발송건은 **과거 구매분(재고)에서 자동 "
                   "차감**되고, 온라인몰 직배송 건은 아래 **🛒 코스트코 온라인몰 직배송 "
                   "지정**에서 고릅니다.")
    else:
        st.caption(f"✅ 정산 대상 품목 {len(receipt_items)}종")

    # ── 4) 영수증 ↔ 발송건 매칭 ──
    st.divider()
    st.subheader("🔎 4. 정산 매칭")

    # 영수증에서 인식된 날짜를 기본 정산일로 (영수증일자 ↔ 주문일자 매칭)
    _rdates = sorted({(it.get('receipt_date') or '')[:10]
                      for it in receipt_items if (it.get('receipt_date') or '')})
    # st.date_input은 key가 이미 있으면 value=를 무시한다. 그래서 새 영수증을 올려도
    # 정산 날짜가 앞 영수증 날짜에 머무는 일이 생긴다(9/2 영수증을 올리고 정산했는데
    # 9/1자로 저장됐다). 안내 문구는 "기본 정산일로 설정됨"이라 적혀 있어서 화면만
    # 봐서는 알아챌 수가 없다. 어긋나면 크게 알리고 한 번에 맞춰 준다.
    _dstr = str(d_day)
    if _rdates and _dstr not in _rdates:
        st.error(
            f"🚫 **정산 날짜({_dstr})가 영수증 날짜({', '.join(_rdates)})와 다릅니다.**\n\n"
            "이대로 정산하면 이 영수증 물건이 **엉뚱한 날짜로 청구**되고, 영수증 날짜 쪽은 "
            "산 것만 있고 쓴 것이 없어 통째로 **배정 대기**에 남습니다. "
            "일부러 다른 날 주문에 붙이는 것이 아니라면 아래 버튼으로 맞추세요.")
        _fc = st.columns(min(len(_rdates), 4) + 1)
        for _i, _rdx in enumerate(_rdates[:4]):
            if _fc[_i].button(f"📅 {_rdx} 로 맞추기", key=f"rs_dayfix_{_rdx}",
                              use_container_width=True):
                # 위젯이 이미 만들어진 뒤라 여기서 바로 못 바꾼다 → 예약해 두고
                # 다음 실행의 위젯 생성 직전에 반영한다(rs_day_val이 정본).
                st.session_state['_rs_day_pending'] = str(_rdx)
                st.session_state.pop('rs_alloc', None)   # 날짜가 바뀌면 배치도 다시
                st.toast(f"📅 정산 날짜를 {_rdx} 로 맞췄습니다", icon="✅")
                st.rerun()
    elif _rdates:
        st.caption(f"🧾 영수증 인식 날짜: **{', '.join(_rdates)}** — 정산 날짜와 일치합니다. "
                   "여러 날짜면 각 날짜별로 나눠 배치하세요.")
    # 코스트코에 가는 날과 주문이 들어온 날은 어긋난다 — 마감(기본 12:00) 이후 주문은
    # 다음날 장을 보므로, 오늘 산 물건의 주문일은 어제(혹은 그 전날)다. 당일만 보면
    # 그 주문들이 통째로 미매칭이 됐다(8/19 실측: 콩담백면은 8/17 주문과 100% 일치).
    # 이전 날짜는 '아직 정산 안 된 주문'만 후보로 넣어 이중 반영을 막는다.
    # 정산 기준 = '무엇을 매칭 대상으로 삼는가'다. 이게 화면에서 가장 중요한
    # 선택인데 라벨이 그걸 말해 주지 않았다.
    #   🚚 발송건 기준 = dispatch_log (일괄발송 + 발송 파일 업로드분)
    #   📦 일일주문 기준 = daily_orders — **발송 파일을 보지 않는다**
    # 그래서 관리자가 발송 파일을 올려 놓고도 기본값(일일주문)으로 돌려 그 발송건이
    # 매칭에 안 잡히는 일이 있었다. 그날 발송 기록이 있으면 발송건 기준을 기본으로 한다.
    _disp_n = 0
    try:
        _disp_n = sum(int((_sc.daily_fees(_u, str(d_day)) or {}).get('ship_count') or 0)
                      for _u in _rs.settle_users(str(d_day)))
    except Exception:
        _disp_n = 0
    _basis_opts = ["🚚 발송건 기준 (그날 실제 발송한 주문 — 발송 파일 포함)",
                   "📦 일일주문 기준 (그날 수집한 주문)",
                   "📅 결제일 기준 (구버전)"]
    _basis = st.radio(
        "정산 기준 — 무엇을 영수증과 맞출지",
        _basis_opts,
        index=0 if _disp_n else 1,
        key="rs_basis2", horizontal=True,
        help="발송건 기준: 그날 실제 나간 주문(dispatch_log)을 영수증과 맞춥니다. "
             "일괄발송한 건과 '발송 파일 업로드'로 넣은 건이 모두 여기 들어갑니다. "
             "영수증에 없으면 재고에서 찾고, 코스트코 온라인몰 건은 따로 체크합니다. "
             "일일주문 기준: 그날 '일일 주문 수집'에 잡힌 주문을 맞춥니다 — "
             "발송 파일은 보지 않습니다. "
             "결제일 기준은 order_history(결제일)라 일일주문과 대상이 어긋납니다.")
    _by_dispatch = _basis.startswith("🚚")
    _by_daily = _basis.startswith("📦")
    if _disp_n and not _by_dispatch:
        st.warning(f"⚠️ 이 날 **발송 기록이 {_disp_n}건** 있는데 지금 기준은 "
                   "발송건을 보지 않습니다 — 올린 발송 파일도 매칭에 안 잡힙니다. "
                   "**🚚 발송건 기준**으로 바꾸세요.")
    elif _by_dispatch and not _disp_n:
        st.warning("⚠️ 이 날 **발송 기록이 없습니다** — 맞출 대상이 없습니다. "
                   "위 **🚚 2. 누락된 발송건 올리기**로 그날 발송건을 먼저 넣으세요.")

    if _by_dispatch:
        st.caption(f"**{d_day}** 에 일괄발송(출고)한 주문을, 같은 날 **장보기 목록**을 브리지로 "
                   "위 영수증 품목과 연결해 정산합니다. 이미 정산된 주문은 제외됩니다.")
        _lookback = 0
        d_from = d_to = d_day
    else:
        _lookback = st.number_input(
            "이전 주문도 포함 (일)", value=2, min_value=0, max_value=7, step=1, key="rs_lookback",
            help="마감 이후 주문은 다음날 장을 보기 때문에, 오늘 영수증이 어제·그제 주문에 대응합니다. "
                 "이미 정산된 주문은 자동으로 제외되므로 중복 청구되지 않습니다.")
        d_to = d_day
        d_from = d_day - timedelta(days=int(_lookback))
        _carry_days = st.number_input(
            "미정산 이월 조회 (일) — 0이면 사용 안 함", value=14, min_value=0, max_value=60,
            step=1, key="rs_carry",
            help="품절이라 며칠 뒤에 샀거나 주문이 밀린 건을 잡습니다. 위 기간보다 "
                 "더 이전의 **아직 정산 안 된** 주문까지 훑되, 코스트코 상품번호가 "
                 "정확히 일치할 때만 붙입니다(이름 유사도·재고 이월은 적용하지 않음). "
                 "그래서 기간을 넓혀도 오매칭이 늘지 않습니다.")
        _basis_word = "일일주문" if _by_daily else "결제"
        st.caption(f"**{d_from} ~ {d_to}** {_basis_word} 주문 중 **아직 정산되지 않은 건**에서 "
                   "위 영수증 상품번호와 일치하는 주문을 찾아 배치합니다.")

    # 표시이름 대응표 — 아래 발송 현황부터 쓴다. (예전엔 훨씬 뒤에서 만들어
    # 'dmap referenced before assignment' 로 페이지가 죽었다.)
    dmap = _disp_map()
    # '직접구매' 계정은 매칭·재고 정리는 하되 청구서를 만들지 않는다.
    # 어느 쪽인지 화면에 안 적혀 있으면 "왜 이 사람만 청구서가 없지"가 된다.
    try:
        _sp_excl = [u['username'] for u in get_all_users()
                    if not u.get('is_admin') and _rs.is_self_purchase(u['username'])]
    except Exception:
        _sp_excl = []
    if _sp_excl:
        st.info(
            "🏪 **직접구매 계정** — " + " · ".join(dmap.get(u, u) for u in _sp_excl)
            + "\n\n평소엔 자기 영수증을 **내 영수증 정산**에서 직접 올리고, "
              "**이 사람 발송건은 여기서 모으지 않습니다.** 관리자가 대신 사 준 "
              "날만 위 **1. 정산일** 아래 '🏪 직접구매 계정 발송건도 모으기'를 "
              "켜세요 — 켠 날 여기서 붙는 행은 **대리구매로 청구**됩니다.\n\n"
              "구매대행 사용자인데 잘못 켜져 있다면 **관리자 › 회원 관리**에서 "
              "'🏪 직접구매 계정' 체크를 끄세요.")


    # 이전 날짜 미정산 발송건은 기본으로 끈다 — 정산은 그날 발송건만 본다.
    #   (켜면 지난 14일 동안 정산 안 된 발송건이 '영수증에 없는 발송건'에 함께 뜬다)
    st.checkbox("📌 이전 날짜 미정산 발송건도 함께 불러오기", value=False, key="rs_show_carry",
                help="끄면 이 날짜에 발송된 건만 정산합니다. 켜면 지난 14일 동안 발송됐는데 "
                     "정산이 안 된 건도 '영수증에 없는 발송건'에 함께 올라옵니다. "
                     "바꾼 뒤 미리보기를 다시 누르세요.")
    _auto_ai = st.checkbox(
        "🤖 남은 미매칭은 AI가 바로 매칭", value=True, key="rs_auto_ai",
        help="영수증 상품명(축약어)과 네이버 상품명(검색용 긴 이름)은 겹치는 단어가 "
             "거의 없어 규칙만으로는 안 붙습니다. 한 번 이어 두면 다음부터는 "
             "번호로 바로 붙으므로 AI 비용은 상품마다 한 번만 듭니다.")
    # 발송 파일·미분류 지정으로 발송건을 저장했으면 매칭을 바로 다시 돌린다 —
    #   저장만 하고 미리보기를 다시 안 누르면 새 발송건이 정산에서 빠졌다.
    _rematch = bool(st.session_state.pop('_rs_rematch', False))
    if _rematch:
        st.info("🔄 발송건이 새로 저장돼 **매칭을 다시 돌렸습니다** — 아래 정산표에 반영됐습니다.")
    if st.button("🔎 당일 자동배치 미리보기", type="primary", key="rs_preview_btn") or _rematch:
        with st.spinner("주문을 조회해 배치 중..."):
            # 주문번호 없이 들어간 발송건(CJ '신선식품(냉장)' 등)을 수취인으로 실제 주문에 잇는다
            try:
                import dispatch_upload as _du9
                for _u9 in _rs.settle_users(str(d_day)):
                    _du9.relink_no_orders(_u9, str(d_day))
            except Exception:
                pass
            # 재고 이월 — 당일 영수증에 없는 주문을 과거 구매분(가용 재고)에서 찾는다.
            #   실측(8/15~19): 미매칭 159건 → 100건으로 59건 감소.
            _pool = build_stock_pool(str(d_to), exclude_dates=[str(d_day)])
            _settled = _ds.settled_order_keys(exclude_date=str(d_day))
            # 이미 '온라인몰 직배송'으로 표시한 주문은 매장 영수증 매칭에서 뺀다.
            # 안 빼면 이름이 비슷한 영수증 품목에 붙어 **매장가**로 청구되는데,
            # 온라인가가 7~17% 비싸므로 그 차액이 그대로 손실이 된다.
            # (아직 표시하지 않은 건은 미매칭 주문으로 남아야 아래 화면에서 고를 수 있다.)
            try:
                _settled = _settled | (_op.keys_all() or set())
            except Exception:
                pass
            if _by_dispatch:
                # 재고 이월은 마지막 수단이다. 먼저 물어 가면 오늘 영수증에
                # 있는 물건까지 과거 재고로 처리돼 그때 단가로 청구된다.
                # AI까지 돌린 뒤 남은 것에만 이월을 적용한다.
                # 나눠 보낸 주문(이틀에 한 상자씩)은 남은 수량만큼 다시 매칭한다
                try:
                    _sqmap = _ds.settled_qty_map(exclude_date=str(d_day))
                except Exception:
                    _sqmap = None
                alloc = allocate_dispatched_to_receipt(
                    receipt_items, str(d_day), stock_pool=_pool,
                    exclude_orders=_settled, defer_stock=True,
                    settled_qty=_sqmap,
                )
            else:
                alloc = allocate_receipt_to_orders(
                    receipt_items, str(d_from), str(d_to), stock_pool=_pool,
                    exclude_orders=_settled,
                    basis=('daily' if _by_daily else 'payment'),
                    carry_days=int(_carry_days or 0),
                )
        alloc['_settled_skipped'] = len(_settled)
        # 손으로 한 배정·매칭을 다시 얹는다. 재계산이 사람의 판단을 지우면 안 된다.
        # 세션 것과 DB 초안을 합친다 — 창을 닫았다 열어도 이어서 할 수 있어야 한다.
        _sticky = list((st.session_state.get('rs_sticky') or {}).get(str(d_day)) or [])
        try:
            _seen_k = {(r.get('username'), r.get('order_no')) for r in _sticky}
            _sticky += [r for r in (_ds.get_draft(str(d_day)) or [])
                        if (r.get('username'), r.get('order_no')) not in _seen_k]
        except Exception:
            pass
        # 정산·청구에서 품목을 고친 건(재고 보유자 등) — 자동매칭이 되돌리지 않게 다시 얹는다
        try:
            import settle_edit as _se
            _seen_k = {(r.get('username'), r.get('order_no')) for r in _sticky}
            _sticky += [r for r in _se.pinned_rows(str(d_day))
                        if (r.get('username'), r.get('order_no')) not in _seen_k]
        except Exception as _e:
            st.warning(f"⚠️ 정산·청구에서 고친 건을 불러오지 못했습니다: {_e}")
        if _sticky:
            # 사람이 고친 행(_edited)은 자동매칭 결과를 **덮어쓴다.** 예전엔 같은 주문이
            # 자동으로 다시 붙으면 고친 값이 버려져, 금액·코스트코번호를 고쳐도
            # 미리보기를 다시 누르는 순간 원래대로 돌아갔다.
            _edited = {(r.get('username'), r.get('order_no')): r
                       for r in _sticky if r.get('_edited')}
            if _edited:
                for _ar in alloc['rows']:
                    _ek = (_ar.get('username'), _ar.get('order_no'))
                    if _ek in _edited:
                        _ar.update(_edited[_ek])
            _have = {(r.get('username'), r.get('order_no')) for r in alloc['rows']}
            _re = [r for r in _sticky if (r.get('username'), r.get('order_no')) not in _have]
            if _re:
                _merge_matches(alloc, _re, [], sticky=False)
                alloc['_restored'] = len(_re)
        # 그날 표시해 둔 온라인몰 직배송 건을 되살린다. 위에서 매칭 대상에서
        # 뺐으므로 여기서 다시 넣지 않으면 청구에서 통째로 빠진다.
        try:
            _onl_db = _op.get_by_date(str(d_day)) or []
        except Exception:
            _onl_db = []
        if _onl_db:
            _have2 = {(r.get('username'), r.get('order_no')) for r in alloc['rows']}
            _onl_rows = _rs.build_online_rows(
                [o for o in _onl_db
                 if (o.get('username'), o.get('order_no')) not in _have2], str(d_day))
            if _onl_rows:
                _merge_matches(alloc, _onl_rows, [], sticky=False)
                alloc['_online_restored'] = len(_onl_rows)
        if _auto_ai and alloc.get('unmatched_orders') and alloc.get('unmatched_receipt'):
            _ak2 = _resolve_ai_key('anthropic_api_key', settings)
            _gk2 = _resolve_ai_key('gemini_api_key', settings)
            if _ak2 or _gk2:
                with st.spinner("남은 미매칭을 AI가 확인 중..."):
                    _pr, _perr2 = ai_match_receipt_orders(
                        alloc['unmatched_receipt'], alloc['unmatched_orders'],
                        anthropic_key=_ak2, gemini_key=_gk2)
                if _pr:
                    _new2 = build_manual_rows([
                        {'order': alloc['unmatched_orders'][x['order_index']],
                         'costco_no': x['costco_no'], 'unit_price': x['unit_price'],
                         'via': 'ai'} for x in _pr])
                    _merge_matches(alloc, _new2, [x['order_index'] for x in _pr])
                    alloc['_auto_ai'] = len(_new2)
                elif _perr2:
                    alloc['_auto_ai_err'] = _perr2
        # AI까지 끝난 뒤 남은 것만 과거 재고에서 메꾼다
        if _by_dispatch and _pool:
            try:
                _nc = _rs.apply_stock_carry(alloc, _pool)
                if _nc:
                    alloc['_stock_carry'] = _nc
            except Exception as _e:
                st.caption(f"⚠️ 재고 이월 계산 실패: {_e}")
        # 일일주문 기준 경로는 allocate 안에서 이월이 끝나므로 위 카운터가 안 잡힌다.
        # 영수증 없는 날엔 이 안내가 유일한 확인 수단이라 여기서 한 번 더 센다.
        if not alloc.get('_stock_carry'):
            _sc_n = sum(1 for r in (alloc.get('rows') or [])
                        if str(r.get('via') or '') == 'stock')
            if _sc_n:
                alloc['_stock_carry'] = _sc_n
        # 📌 이전 날짜에 발송됐는데 아직 정산 안 된 주문 — 미처리로 두고 정산하면 날짜가
        #   지나 영영 안 보였다(10/13~10/20 44건 누락). 오늘 '영수증에 없는 발송건'에 올린다.
        if _by_dispatch and st.session_state.get('rs_show_carry', False):
            try:
                _have = {(r.get('username'), r.get('order_no')) for r in alloc.get('rows') or []}
                _have |= {(o.get('username'), o.get('order_no'))
                          for o in alloc.get('unmatched_orders') or []}
                _carry = _rs.carryover_unsettled(
                    str(d_day), days=int(st.session_state.get('rs_carry_days', 14)),
                    exclude=_have)
                if _carry:
                    alloc['unmatched_orders'] = list(alloc.get('unmatched_orders') or []) + _carry
                    alloc['_carried'] = len(_carry)
            except Exception as _e:
                st.caption(f"⚠️ 이전 미정산 발송건 조회 실패: {_e}")
        # 🔁 추가 배송 — 이미 정산된 주문번호로 오늘 또 나간 상자(합배송 나중 상품 등)
        if _by_dispatch:
            try:
                _have = {(r.get('username'), r.get('order_no')) for r in alloc.get('rows') or []}
                _have |= {(o.get('username'), o.get('order_no'))
                          for o in alloc.get('unmatched_orders') or []}
                _ext = _rs.extra_shipments(str(d_day), exclude=_have)
                if _ext:
                    alloc['unmatched_orders'] = list(alloc.get('unmatched_orders') or []) + _ext
                    alloc['_extra'] = len(_ext)
            except Exception as _e:
                st.caption(f"⚠️ 추가 배송 조회 실패: {_e}")
        # 매칭을 돌린 시점의 그날 발송건 — 정산 요청 때 '그 뒤에 새로 발송된 건'을 찾는다
        alloc['_disp_keys'] = sorted(_dispatched_keys(d_day))
        st.session_state['rs_alloc'] = alloc

    st.session_state['rs_sticky_date'] = str(d_day)
    alloc = st.session_state.get('rs_alloc')
    _sk_now = (st.session_state.get('rs_sticky') or {}).get(str(d_day)) or []
    if _sk_now:
        _sc1, _sc2 = st.columns([3, 1])
        _sc1.info(f"📌 손으로 넣은 배정·매칭 **{len(_sk_now)}건**을 붙들고 있습니다 — "
                  "미리보기를 다시 눌러도 유지됩니다."
                  + (f" (이번에 {alloc['_restored']}건 복원)"
                     if alloc and alloc.get('_restored') else ""))
        if _sc2.button("🧹 배정 지우기", key="rs_sticky_clear"):
            _st = st.session_state.get('rs_sticky') or {}
            _st.pop(str(d_day), None)
            st.session_state['rs_sticky'] = _st
            st.session_state.pop('rs_alloc', None)
            st.rerun()
    if alloc and alloc.get('_auto_ai'):
        st.success(f"🤖 규칙으로 못 붙은 {alloc['_auto_ai']}건을 AI가 이었습니다 — "
                   "정산을 확정하면 이 연결이 저장돼 다음부터는 번호로 바로 붙습니다.")
    if alloc and alloc.get('_online_restored'):
        st.info(f"🛒 전에 지정해 둔 **코스트코 온라인몰 직배송 {alloc['_online_restored']}건**을 "
                "그대로 얹었습니다 — 매장 영수증 매칭에서는 빠지고, 택배비·포장비도 "
                "붙지 않습니다.")
    if alloc and alloc.get('_stock_carry'):
        st.info(f"📦 남은 {alloc['_stock_carry']}건은 **과거 구매분(재고)**에서 메꿨습니다 — "
                "오늘 영수증에 없는 상품이라 그때 산 단가로 청구됩니다.")
    if alloc and alloc.get('_auto_ai_err'):
        st.warning(f"⚠️ AI 자동매칭 실패: {alloc['_auto_ai_err']} — "
                   "아래 **📋 영수증에 없는 발송건**에서 손으로 처리하세요.")
    if not alloc:
        _moved_note()
        return

    rows = alloc['rows']
    # 정가 표는 rows가 비어도 필요하다(미매칭 배정 표에서 쓴다) — 밖에서 만든다.
    _list_by = {_n(x.get('상품번호')): int(x.get('정가단가') or x.get('단가') or 0)
                for x in receipt_items}
    summary = alloc['user_summary']
    unmatched = alloc['unmatched_receipt']

    st.divider()
    _render_day_overview(alloc, receipt_items, d_day, dmap)
    if not rows:
        if not receipt_items:
            st.info("영수증 없이 진행 중입니다 — 아래 **🛒 코스트코 온라인몰 직배송 지정**에서 "
                    "그날 온라인으로 산 건을 골라 청구하세요.")
        else:
            st.warning(
                "이 기간에 영수증 상품번호와 일치하는 주문이 없습니다. "
                "기간을 넓히거나, 제품 DB에 코스트코 상품번호↔네이버 번호 매핑이 있는지 확인하세요."
            )
    else:
        # ── 3) 사용자별 정산표 ──
        st.subheader("💰 사용자별 정산표")
        # 행마다 '정가로 샀다면 얼마였나'를 계산해 할인액을 사용자별로 가른다.
        # 쿠폰은 상품에 붙지만 청구는 사람별이라, 누가 얼마를 덜 냈는지 보여야 한다.
        _disc_by_user = {}
        for r in rows:
            _lu = _list_by.get(_n(r.get('costco_no')), 0)
            if not _lu or _lu <= int(r.get('unit_price') or 0):
                continue
            _sp = max(1, int(r.get('split_qty') or 1))
            _full = (_lu // _sp) * int(r.get('qty') or 1)
            _d = _full - int(r.get('amount') or 0)
            if _d > 0:
                _disc_by_user[r['username']] = _disc_by_user.get(r['username'], 0) + _d
        srows = [{'사용자': dmap.get(u, u), '품목수': s['count'], '총수량': s['qty'],
                  '할인액': fmt(_disc_by_user.get(u, 0)),
                  '구매금액(정산)': fmt(s['amount'])} for u, s in
                 sorted(summary.items(), key=lambda kv: -kv[1]['amount'])]
        st.dataframe(pd.DataFrame(srows), use_container_width=True, hide_index=True)
        _tot = sum(s['amount'] for s in summary.values())
        _tot_d = sum(_disc_by_user.values())
        st.markdown(f"### 합계 구매금액: **{fmt(_tot)}원**  ·  주문 {len(rows)}건  ·  "
                    f"사용자 {len(summary)}명"
                    + (f"  ·  할인 반영 **{fmt(_tot_d)}원**" if _tot_d else ""))
        if _tot_d:
            st.caption("**할인액**은 쿠폰(CPN)으로 덜 낸 금액입니다 — 구매금액에는 이미 "
                       "빠져 있습니다. 사용자에게 청구 근거를 설명할 때 쓰세요.")
        # 매칭 경로 내역 — 어떤 근거로 붙었는지 보여야 오매칭을 잡을 수 있다
        _via_lbl = _VIA_LABEL
        _via_cnt = {}
        for r in rows:
            _k = str(r.get('via') or '')
            _via_cnt[_k] = _via_cnt.get(_k, 0) + 1
        if _via_cnt:
            # 건수만으로는 '재고에서 얼마가 나갔나'를 알 수 없다. 금액을 같이 적는다.
            _via_amt = {}
            for r in rows:
                _k2 = str(r.get('via') or '')
                _via_amt[_k2] = _via_amt.get(_k2, 0) + int(r.get('amount') or 0)
            st.caption("매칭 경로 — " + " · ".join(
                f"{_via_lbl.get(k, k or '기타')} {v}건 ({fmt(_via_amt.get(k, 0))}원)"
                for k, v in sorted(_via_cnt.items(), key=lambda kv: -kv[1])))
        _cy = alloc.get('carry') or {}
        if _cy.get('scanned'):
            st.caption(f"↩️ 미정산 이월: {_cy['date_from']} 이후 미정산 주문 "
                       f"{_cy['scanned']}건을 훑어 **{_cy['matched']}건**을 번호 일치로 붙였습니다.")

        # 영수증에 산 것보다 많이 붙은 주문 — 관리자가 하나씩 정해야 정산된다.
        #   (예: 고영부 메르시 영수증 1개인데 주문 2개 출고) 남는 분량은 그날 산 게
        #   아니라 누군가의 재고에서 나갔거나 빌린 것이다. 이전엔 체크 하나로
        #   통째로 넘어가 영수증가로 청구됐고, 누구 재고인지는 남지 않았다.
        _ov_keys = {}
        try:
            for _o in _rs.receipt_overflow(receipt_items, rows, day=str(d_day)):
                for _r in _o['orders']:
                    _ov_keys[(_r.get('username'), _r.get('order_no'))] = (
                        f"⚠️ 영수증 {_o['units_in']} · 주문 {_o['units_used']}")
        except Exception:
            pass
        # 번호가 잘못 붙은 주문 — 같은 영수증 번호에 붙은 주문 중 영수증 품목과 이름이
        #   전혀 다르고, 이름이 맞는 다른 주문과도 다른 것(12/17 김미진 그릭요거트 3건이
        #   722573 블루베리에 붙어 배치 상세·배정 대기 두 곳이 같이 안 맞았다)
        _sus = {}
        try:
            from services import name_score as _nsc2, RECEIPT_EN_KO as _EK
            _rname = {_n(x.get('상품번호')): str(x.get('상품명') or '')
                      for x in (receipt_items or []) if _n(x.get('상품번호'))}
            _grp = {}
            for r in rows:
                _c = _n(r.get('costco_no'))
                if _c in _rname:
                    _grp.setdefault(_c, []).append(r)
            for _c, _rs_g in _grp.items():
                _sc_g = [_nsc2(str(r.get('product_name') or ''), _rname[_c])[0] for r in _rs_g]
                _good = [r for r, v in zip(_rs_g, _sc_g) if v >= 0.3]
                # 이름이 맞는 주문이 하나도 없어도, 영수증 영문 이름을 한글로 바꿀 수 있는
                #   품목(BLUEBERRIES→블루베리)인데 0점이면 다른 상품이 붙은 것이다
                _tr = any(w.upper() in _EK and w.upper() not in ('KS', 'KIRKLAND')
                          for w in re.findall(r'[A-Za-z]+', _rname[_c]))
                for r, v in zip(_rs_g, _sc_g):
                    if v >= 0.1 or not (_good or _tr):
                        continue
                    _nm = str(r.get('product_name') or '')
                    if all(_nsc2(_nm, str(g.get('product_name') or ''))[0] < 0.2 for g in _good):
                        _sus[(r.get('username'), r.get('order_no'))] = _rname[_c]
        except Exception:
            _sus = {}
        _n_ovf = len(_ov_keys)
        for _k9, _rn9 in _sus.items():
            _ov_keys[_k9] = (f"🔀 번호 의심(영수증 {_rn9[:14]})"
                             + (" · " + _ov_keys[_k9] if _k9 in _ov_keys else ""))
        _ok_set = st.session_state.setdefault('rs_ov_ok', set())
        _ov_left = [k for k in _ov_keys if k not in _ok_set]
        alloc['_ov_left'] = len(_ov_left)
        with st.expander(f"🔍 배치 상세 ({len(rows)}건) — 주문별 구입가 반영 내역"
                         + (f"  ·  ⚠️ 확인 필요 {len(_ov_left)}건" if _ov_left else ""),
                         expanded=bool(_ov_left)):
            # 빈 값('')은 표에서 None으로 보여 무슨 뜻인지 몰랐다 — 글자로 둔다
            _KEEP, _OKV, _TOSTK, _CUT = ('— 그대로 —', '✅ 영수증가로 청구', '📦 재고에서 나감',
                                         '✂️ 끊기(이번 청구 제외)')
            if _sus:
                _sus_l = [r for r in rows if (r.get('username'), r.get('order_no')) in _sus]
                st.error(
                    f"🔀 **번호가 잘못 붙은 것 같은 주문 {len(_sus)}건** — 주문 상품과 영수증 품목 이름이 "
                    "전혀 다릅니다. 이것 때문에 '산 것보다 많이 나감'과 배정 대기 마이너스가 같이 생깁니다. "
                    "**✂️ 끊기**로 적용하면 아래 **영수증에 없는 발송건**으로 가니, 거기서 **재고 상품번호**를 "
                    "실제 상품 번호로 고쳐 처리하세요. 그 판매자 **상품DB의 코스트코번호**도 고쳐야 다음에 "
                    "또 안 생깁니다.\n\n" + "\n".join(
                        f"- {dmap.get(r['username'], r['username'])} · {str(r.get('product_name') or '')[:30]} "
                        f"→ {r.get('costco_no')} 「{_sus[(r.get('username'), r.get('order_no'))][:20]}」"
                        for r in _sus_l[:12]))
            if _ov_keys:
                st.warning(
                    f"⚠️ **영수증에 산 것보다 많이 나간 주문 {_n_ovf}건** — `확인` 칸 표시. "
                    "**처리** 칸에서 하나씩 정하세요. 정하기 전에는 정산 요청이 안 됩니다.\n\n"
                    "- ✅ **영수증가로 청구** — 그날 산 물건이 맞다\n"
                    "- 📦 **재고에서 나감** — 본인·다른 사용자 재고에서 나갔다. 아래 "
                    "**영수증에 없는 발송건**으로 옮겨지고 거기서 **재고 보유자**를 고른다\n"
                    "- ✂️ **끊기** — 이번 청구에서 뺀다(다음 정산에 다시 뜬다)")
            # 같은 처리를 여러 줄에 — 체크하고 아래에서 한 번에 (12/16 Jini Park 베이비벨 29건)
            # ① 처리 방식을 먼저 고르고 ② 표에서 줄을 체크하고 ③ 적용 — 순서대로 위에서 아래로
            _bc1, _bc2 = st.columns([2, 1.3])
            _bulk_h = _bc1.selectbox("① 일괄 처리 방식 → ② 표 맨 앞 '선택' 칸 체크 → ③ 아래 적용 버튼",
                                     [_TOSTK, _OKV, _CUT, _KEEP],
                                     key=f"rs_batch_bulk_h_{d_day}")
            _bc2.write("")
            _all_ov = bool(_ov_keys) and _bc2.checkbox(
                f"☑️ 확인 필요한 줄({len(_ov_keys)}건) 모두 체크", key=f"rs_batch_allov_{d_day}")
            drows, _dkeys = [], []
            for r in rows:
                _lu = _list_by.get(_n(r.get('costco_no')), 0)
                _sp = max(1, int(r.get('split_qty') or 1))
                _full = (_lu // _sp) * int(r.get('qty') or 1) if _lu else 0
                _d = max(0, _full - int(r.get('amount') or 0)) if _lu else 0
                _key = (r.get('username'), r.get('order_no'))
                _dkeys.append(_key)
                drows.append({
                    '선택': bool(_all_ov and _key in _ov_keys),
                    '처리': (_OKV if _key in _ok_set else _KEEP),
                    '확인': _ov_keys.get(_key, ''),
                    '사용자': dmap.get(r['username'], r['username']),
                    '주문번호': r['order_no'], '주문일': r['order_date'],
                    '상품명': r['product_name'], '수량': r['qty'],
                    '코스트코번호': r['costco_no'],
                    '정가': fmt(_lu) if _lu else '',
                    '실단가': fmt(r['unit_price']),
                    '할인': fmt(_d) if _d else '',
                    '기존구입가': fmt(r['prev_cost']), '→ 새구입가': fmt(r['amount']),
                    '근거': _via_lbl.get(str(r.get('via') or ''), r.get('via') or ''),
                    '메모': str(r.get('memo') or '')})
            # 확인 필요한 줄을 맨 위로
            _ord = sorted(range(len(drows)), key=lambda i: (drows[i]['확인'] == '',))
            drows = [drows[i] for i in _ord]
            _dkeys = [_dkeys[i] for i in _ord]
            _ded = st.data_editor(
                pd.DataFrame(drows), use_container_width=True, hide_index=True,
                key=f"rs_batch_ed_{d_day}_{len(rows)}_{len(_ov_keys)}_{int(_all_ov)}",
                disabled=[c for c in drows[0] if c not in ('처리', '선택')] if drows else [],
                column_config={'선택': st.column_config.CheckboxColumn(
                    '선택', help='체크한 줄은 아래 "체크한 줄 처리"로 한 번에 정합니다'),
                    '처리': st.column_config.SelectboxColumn(
                    '처리', options=[_KEEP, _OKV, _TOSTK, _CUT],
                    help='영수증보다 많이 나간 줄은 꼭 정하세요. 다른 줄도 끊거나 '
                         '재고 출고로 바꿀 수 있습니다.')})
            _acts = {}
            _sel_keys = []
            for _i, _r in enumerate(_ded.to_dict('records')):
                _h = str(_r.get('처리') or '')
                _was = _OKV if _dkeys[_i] in _ok_set else _KEEP
                if _h != _was:
                    _acts[_dkeys[_i]] = _h
                if _r.get('선택'):
                    _sel_keys.append(_dkeys[_i])
            _bulk_go = False
            if _ov_keys or _sel_keys:
                _bulk_go = st.button(
                    f"✔ ③ 체크한 {len(_sel_keys)}줄을 「{_bulk_h}」로 한 번에 적용"
                    if _sel_keys else "✔ ③ 표에서 '선택' 칸을 체크하면 한 번에 적용됩니다",
                    type="primary", key=f"rs_batch_bulk_go_{d_day}",
                    disabled=not _sel_keys)
                if _bulk_go:
                    _acts = {k: _bulk_h for k in _sel_keys
                             if _bulk_h != (_OKV if k in _ok_set else _KEEP)}
                    if not _acts:
                        st.info("체크한 줄이 이미 그 처리로 되어 있습니다.")
            if _acts and (_bulk_go or st.button(f"✔ 처리 {len(_acts)}건 적용", type="primary",
                                                key=f"rs_batch_apply_{d_day}")):
                _to_cut = {k for k, h in _acts.items() if h in (_TOSTK, _CUT)}
                for k, h in _acts.items():
                    if h == _OKV:
                        _ok_set.add(k)
                    else:
                        _ok_set.discard(k)
                if _to_cut:
                    _unmatch_rows(alloc, _to_cut, receipt_items)
                    # 재고에서 나간 건은 아래 표에서 '📦 재고 출고'가 미리 골라져 있게
                    _pre = st.session_state.setdefault('rs_um_pre', {})
                    for k, h in _acts.items():
                        if h == _TOSTK:
                            _pre[k] = 'stock'
                st.session_state['rs_ov_ok'] = _ok_set
                st.session_state['rs_alloc'] = alloc
                st.rerun()

    # ── 3.25) 수량이 안 맞는 품목 — 이제 🔍 배치 상세에서 줄마다 표시·처리한다.
    #   (따로 있던 '구입 수량이 모자란 품목' 패널은 같은 내용을 두 곳에서 다뤄
    #    헷갈렸다 — 화면에서 뺐다. _render_overflow_panel은 남겨 둔다)

    # ── 3.3) 배정 — 주문 못 찾은 품목 + 팔고 남은 품목을 한 곳에서 ──
    #   예전엔 '주문 못 찾은 품목'(청구)과 '남은 재고 확인'(입고)이 따로 있었다.
    #   같은 물건을 두 화면에서 나눠 다루니 어디서 뭘 해야 하는지 매번 헷갈렸다.
    #   이제 한 표에서 사람을 고르고 **청구할지 재고로 넘길지**만 정한다.
    _assign_src = _build_assign_rows(unmatched, receipt_items, alloc, d_day)
    if _assign_src:
        # 배정하고 rerun하면 접혀 버려 매번 다시 열어야 했다. 한 번 열면
        # 남은 게 없어질 때까지 열어 둔다 — 여러 사용자에게 나눠 배정하는 화면이다.
        _um_open = bool(st.session_state.get('_rs_um_open'))
        with st.expander(f"⚠️ 배정할 영수증 품목 {len(_assign_src)}건 "
                         "— 주문 못 찾음 · 팔고 남음", expanded=_um_open):
            st.caption("주문이 당일 없거나 코스트코↔네이버 번호 매핑이 없어 배치 못 한 품목과, "
                       "주문에 붙고 **남은 수량**입니다. 사용자를 고른 뒤 "
                       "**청구**(이전 주문의 교환·추가 발송분)할지 "
                       "**재고로 입고**(안 팔려서 남은 것)할지 고르세요. "
                       "**잘못 산 물건은 ↩️ 반품요청**으로 빼세요 — 청구도 재고도 "
                       "아닌 물건이라 사용자를 고르지 않아도 됩니다.")
            st.info("💡 **'팔고남음'인데 사실은 한 주문에 여러 팩이 나간 경우**(예: 10개입 김 2팩을 "
                    "한 건으로 발송)는 여기서 고치지 마세요. 아래 **✏️ 매칭 수정**에서 그 주문의 "
                    "**묶음**을 2로 바꾸면 청구액이 2팩으로 계산되고 이 목록에서도 빠집니다. "
                    "'상품에 저장'을 체크하면 다음 주문부터 자동으로 맞춰집니다.")
            # 사용자는 표 안에서 고르지 않는다. 표 안 SelectboxColumn은
            #   · 기본값을 바꾸면 표 전체가 다시 그려져 체크와 행별 입력이 날아가고
            #   · 옵션에 없는 값(빈 문자열)은 None으로 렌더돼 아예 못 고른다.
            # 대신 '체크한 행을 이 사람에게'로 흐름을 단순화한다.
            # 받는 사람이 서로 다르면 나눠서 두 번 하면 된다 —
            # 배정한 품목은 목록에서 바로 빠지므로 자연스럽게 이어진다.
            _um_opts = sorted(dmap.keys(), key=lambda u: dmap.get(u, u))
            _um_labels = [dmap.get(u, u) for u in _um_opts] or [USERNAME]
            _um_l2u = {dmap.get(u, u): u for u in _um_opts} or {USERNAME: USERNAME}
            # 장보기 목록에서 그 상품을 요청한 사람이 있으면 그 사람이 기본값이다.
            # '누가 사 달라고 했나'가 '누구 물건인가'에 가장 가까운 답이다.
            _hint_cnt = sum(1 for r in _assign_src if r.get('요청자'))
            _um_def = dmap.get(USERNAME, USERNAME)
            if _um_def not in _um_labels:
                _um_def = _um_labels[0]
            _um_bulk = st.selectbox(
                "배정할 사용자 — 아래에서 체크한 품목이 이 사람에게 갑니다",
                _um_labels, index=_um_labels.index(_um_def),
                key=f"rs_memo_bulk_{d_day}",
                help="교환·추가 발송분을 실제로 받은 사용자, 또는 남은 물건을 가질 사용자를 "
                     "고르세요. 받는 사람이 서로 다르면 나눠서 두 번 하면 됩니다.")
            if _hint_cnt:
                st.caption(f"🛒 {_hint_cnt}건은 그날 **장보기 목록 요청자**가 있습니다 "
                           "— 표의 '요청자' 열을 참고하세요.")

            # 표는 체크만 받는다. 수량을 표 안에서 고치면 편집이 되돌아가는 일이
            # 있어(셀 수정 → rerun → 표 재생성) 수량·메모는 아래에서 따로 받는다.
            _um_rows = [{'배정': False,
                         '상품번호': u['상품번호'], '상품명': u['상품명'],
                         '구분': u['구분'], '요청자': dmap.get(u.get('요청자') or '', ''),
                         '영수증수량': int(u.get('영수증수량') or 1),
                         '정산주문': int(u.get('정산주문') or 0),
                         '발송미정산': int(u.get('발송미정산') or 0),
                         '재고입고': int(u.get('재고입고') or 0),
                         '반품요청': int(u.get('반품요청') or 0),
                         '남은수량': int(u.get('남은수량') or 1),
                         '정가': _list_by.get(_n(u['상품번호']), 0),
                         '팩단가': int(u['단가'] or 0)} for u in _assign_src]
            _um_sig = hashlib.md5("|".join(
                f"{u['상품번호']}:{u.get('남은수량')}" for u in _assign_src
            ).encode()).hexdigest()[:8]
            # 편집기 key에 사용자를 넣지 않는다 — 사용자를 바꿀 때마다 표가
            # 초기화되면 체크해 둔 것이 사라진다.
            _um_ed = st.data_editor(
                pd.DataFrame(_um_rows), use_container_width=True, hide_index=True,
                key=f"rs_memo_editor_{d_day}_{_um_sig}",
                disabled=['상품번호', '상품명', '구분', '요청자', '팩단가',
                          '영수증수량', '정산주문', '발송미정산', '재고입고', '반품요청',
                          '남은수량', '정가'],
                column_config={
                    '배정': st.column_config.CheckboxColumn(
                        '배정', help='체크하면 아래에 수량·메모 입력칸이 생깁니다'),
                    '구분': st.column_config.TextColumn(
                        '구분', help='주문없음 = 당일 주문에 못 붙은 품목 · '
                                    '팔고남음 = 주문에 붙고 남은 수량'),
                    '요청자': st.column_config.TextColumn(
                        '요청자', help='그날 장보기 목록에서 이 상품을 요청한 사용자'),
                    '정가': st.column_config.NumberColumn(
                        '정가', format='%d', help='영수증에 찍힌 단가(할인 전)'),
                    '팩단가': st.column_config.NumberColumn(
                        '팩단가', format='%d',
                        help='쿠폰 할인을 뺀 실제 지불 단가. 이 값으로 청구·입고됩니다.'),
                    '영수증수량': st.column_config.NumberColumn(
                        '영수증수량', format='%d', help='영수증에 찍힌 구매 팩 수'),
                    '남은수량': st.column_config.NumberColumn(
                        '남은수량', format='%d',
                        help='아직 아무에게도 주지 않은 팩 수. 이만큼까지 배정할 수 있습니다.'),
                    '정산주문': st.column_config.NumberColumn(
                        '정산주문', format='%d', help='이번 정산에서 주문에 붙은 수량'),
                    '발송미정산': st.column_config.NumberColumn(
                        '발송미정산', format='%d',
                        help='이 날 발송했는데 정산에 안 붙은 주문 — 물건은 나갔다고 보고 뺍니다. '
                             '아래 목록에서 어떤 주문인지 확인하세요.'),
                    '재고입고': st.column_config.NumberColumn(
                        '재고입고', format='%d', help='이 날 이미 재고로 넘긴 수량'),
                    '반품요청': st.column_config.NumberColumn(
                        '반품요청', format='%d', help='매장 반품으로 뺀 수량'),
                })
            # 발송미정산이 남은 수량을 줄였으면 어떤 주문인지 바로 보여 준다
            _xo = [(u['상품명'], x) for u in _assign_src for x in (u.get('_extra_orders') or [])]
            if _xo:
                st.caption("📦 **발송미정산** — 이 날 발송했는데 정산에 안 붙어 영수증에서 뺀 주문: "
                           + " · ".join(f"{dmap.get(x.get('username'), x.get('username'))} "
                                        f"{x.get('order_no')} ({_nm[:16]} {int(x.get('units') or 0)}개)"
                                        for _nm, x in _xo)
                           + " — 재고에서 나간 주문이면 그대로 두고, 이 영수증 물건이면 "
                             "**✏️ 매칭 수정**에서 그 주문을 붙이세요.")
            _checked = [_um_rows[i] for i, r in enumerate(_um_ed.to_dict('records'))
                        if r.get('배정')]

            _um_pick = []
            if _checked:
                st.markdown("**배정 수량 · 메모** — 남은 수량까지만 넣을 수 있습니다")
                for _c in _checked:
                    _left = int(_c['남은수량'])
                    _k = f"rs_asg_{d_day}_{_c['상품번호']}"
                    _q1, _q2, _q3 = st.columns([2.4, 1, 2.6])
                    _q1.markdown(f"**{_c['상품명']}** &nbsp; "
                                 f"<span style='color:#888'>{_c['상품번호']} · "
                                 f"{fmt(_c['팩단가'])}원 · 남은 {_left}팩</span>",
                                 unsafe_allow_html=True)
                    _qty = _q2.number_input(
                        "수량(팩)", min_value=1, max_value=max(1, _left), step=1,
                        value=_left, key=f"{_k}_q", label_visibility="collapsed")
                    _memo = _q3.text_input(
                        "메모", key=f"{_k}_m", label_visibility="collapsed",
                        placeholder="사유 (예: 8/28 미배송분 발송)")
                    _um_pick.append({'상품번호': _c['상품번호'], '상품명': _c['상품명'],
                                     '팩단가': _c['팩단가'], '수량(팩)': int(_qty),
                                     '남은수량': _left, '메모': _memo})

            st.caption("여러 사람이 나눠 가지는 물건은 **한 명씩 나눠 배정**하세요 — "
                       "A에게 일부를 주면 남은 수량이 줄어든 채 목록에 남고, "
                       "그 상태에서 B에게 나머지를 주면 됩니다.")
            if _um_pick:
                _um_amt = sum(int(r['팩단가']) * int(r['수량(팩)']) for r in _um_pick)
                st.markdown(f"**{_um_bulk}** 에게 **{len(_um_pick)}종** · "
                            f"금액 **{fmt(_um_amt)}원**")
                st.caption(" · ".join(
                    f"{r['상품명']} {r['수량(팩)']}/{r['남은수량']}팩"
                    + (f" ({r['메모']})" if str(r.get('메모') or '').strip() else "")
                    for r in _um_pick))

            _lf_msg = st.session_state.pop('_rs_lf_msg', None)
            if _lf_msg:
                (st.success if _lf_msg.get('ok') else st.warning)(_lf_msg.get('text', ''))
                if _lf_msg.get('err'):
                    st.error(_lf_msg['err'])

            _um_bill = st.checkbox(
                "💳 재고로 입고할 때 구매비용 지금 청구 (관리자가 대신 사서 보관)",
                value=True, key="rs_stock_bill", help="켜면 입고와 함께 **구매비용(구입가 × 수량)을 그 사람에게 청구**하고 재고를 '결제됨'으로 둡니다 — 나중에 본인 주문으로 나갈 때는 다시 청구하지 않습니다. 끄면 예전처럼 청구 없이 넣고, 나갈 때 구입가로 청구합니다.")
            _b1, _b2, _b3 = st.columns(3)
            if _b1.button(f"🧑‍💼 {len(_um_pick)}종을 {_um_bulk}에게 **청구**",
                          key="rs_memo_apply", type="primary", disabled=not _um_pick,
                          use_container_width=True,
                          help="이전 주문의 교환·추가 발송분처럼 물건이 이미 그 사람에게 "
                               "나간 경우입니다. 재고로 잡지 않고 바로 청구합니다."):
                _uname = _um_l2u.get(_um_bulk, '')
                _asg = [{'username': _uname,
                         'costco_no': str(r.get('상품번호') or ''),
                         'product_name': str(r.get('상품명') or ''),
                         'unit_price': int(r.get('팩단가') or 0),
                         'qty': int(r.get('수량(팩)') or 1),
                         'memo': str(r.get('메모') or '').strip()} for r in _um_pick]
                _new = build_memo_rows(_asg, str(d_day))
                if _new:
                    _merge_matches(alloc, _new, [])
                    _clear_assign_inputs(d_day, _um_pick)
                    st.session_state['_rs_um_open'] = True   # 이어서 배정하도록 열어 둔다
                    st.success(f"✅ {len(_new)}종을 {_um_bulk}에게 청구 추가했습니다 — "
                               "정산표에 반영됐습니다. '정산 요청'을 눌러 저장하세요.")
                    st.rerun()
                else:
                    st.error("배정할 항목을 만들지 못했습니다 (사용자·상품번호 확인).")

            if _b2.button(f"📦 {len(_um_pick)}종을 {_um_bulk} **재고로 입고**",
                          key="rs_stock_apply", disabled=not _um_pick,
                          use_container_width=True,
                          help="안 팔려서 창고에 남은 물건입니다. 그 사용자 재고로 잡힙니다. "
                               "위 '구매비용 지금 청구'를 켜 두면 입고와 함께 구입가가 "
                               "청구되고, 본인 주문으로 나갈 때는 다시 청구하지 않습니다."):
                _uname = _um_l2u.get(_um_bulk, '')
                _split = {str(u['상품번호']): max(1, int(u.get('split_qty') or 1))
                          for u in _assign_src}
                _picks = [{'costco_no': str(r.get('상품번호') or ''),
                           'name': str(r.get('상품명') or ''),
                           'unit_price': int(r.get('팩단가') or 0),
                           # 할인 전 정가 — 재고에 함께 남겨 할인액을 볼 수 있게.
                           # _um_pick에는 '정가'가 없다(표에만 있다) — 전에는
                           # r.get('정가')를 읽어 언제나 0이 들어갔다.
                           'list_price': int(_list_by.get(_n(r.get('상품번호')), 0)),
                           'split_qty': _split.get(str(r.get('상품번호') or ''), 1),
                           # 재고원장은 소분 단위다 — 팩 수 × split
                           'units_left': int(r.get('수량(팩)') or 1)
                                         * _split.get(str(r.get('상품번호') or ''), 1),
                           'owner': _uname} for r in _um_pick]
                _res = _sc.receive_leftovers(str(d_day), _picks, bill=_um_bill,
                                             created_by=USERNAME)
                if _res['ok']:
                    _text = (f"📦 {_um_bulk} 재고로 {_res['ok']}종 입고했습니다 — "
                             "아래 **재고 현황 › 사용자별 재고**에서 확인하세요.")
                    if _res.get('billed'):
                        _text += (f"\n\n💳 구매비용 **{fmt(_res['billed'])}원**을 "
                                  f"{_um_bulk}에게 {d_day} 청구에 넣었습니다(재고 입고 청구). "
                                  "본인 주문으로 나갈 때는 다시 청구되지 않습니다.")
                    if _res['skipped']:
                        _text += f" (이미 입고돼 건너뜀 {_res['skipped']}종)"
                    if _res.get('dupe'):
                        # 버튼을 두 번 누른 것과 더 넣은 것은 화면이 구분해 주지
                        # 않으면 알 수 없다 — 쌓인 양을 그대로 보여 준다.
                        _text += ("\n\n⚠️ 오늘 **이미 이 사람 재고로 들어간 것**이 "
                                  "있습니다 — "
                                  + " · ".join(f"{d['name']} {d['have']}개"
                                               for d in _res['dupe'][:5])
                                  + ". 이번 것까지 **더해집니다.** 두 번 누른 것이면 "
                                    "**재고 현황 › ↩️ 재고 입고 되돌리기**에서 "
                                    "지우세요.")
                else:
                    _text = (f"입고된 항목이 없습니다 — 선택한 {_res['skipped']}종은 "
                             f"이 날짜({d_day})로 이미 입고돼 있습니다. "
                             "'재고 관리' 탭에서 확인하세요.")
                _clear_assign_inputs(d_day, _um_pick)
                st.session_state['_rs_um_open'] = True
                st.session_state['_rs_lf_msg'] = {
                    'ok': bool(_res['ok']), 'text': _text,
                    'err': ("❌ 실패: " + " / ".join(_res['failed']))
                           if _res['failed'] else '',
                }
                st.rerun()

            # 잘못 산 물건 — 청구도 재고도 아니다. 사용자를 고르지 않는 유일한
            # 버튼이라 '누구에게'가 필요 없다는 것이 화면에서 바로 읽혀야 한다.
            if _b3.button(f"↩️ {len(_um_pick)}종 **반품요청**",
                          key="rs_return_apply", disabled=not _um_pick,
                          use_container_width=True,
                          help="잘못 산 물건입니다. 매장에 돌려줄 것이므로 아무에게도 "
                               "청구하지 않고 재고로도 잡지 않습니다. 배정 목록과 "
                               "구입재고에서 빠집니다. (사용자 선택과 무관합니다.)"):
                _split = {str(u['상품번호']): max(1, int(u.get('split_qty') or 1))
                          for u in _assign_src}
                _list_of = {str(r['상품번호']): int(_list_by.get(_n(r['상품번호']), 0))
                            for r in _um_pick}
                _rpicks = [{'costco_no': str(r.get('상품번호') or ''),
                            'name': str(r.get('상품명') or ''),
                            'qty': int(r.get('수량(팩)') or 1),
                            'split_qty': _split.get(str(r.get('상품번호') or ''), 1),
                            'unit_price': int(r.get('팩단가') or 0),
                            'list_price': _list_of.get(str(r.get('상품번호') or ''), 0),
                            'reason': str(r.get('메모') or '').strip()} for r in _um_pick]
                _rres = _rr.add(str(d_day), _rpicks, created_by=USERNAME)
                _ramt = sum(int(p['unit_price']) * int(p['qty']) for p in _rpicks)
                if _rres['ok']:
                    _rtext = (f"↩️ {_rres['ok']}종 · {fmt(_ramt)}원을 **반품요청**으로 "
                              "뺐습니다 — 청구·재고 어디에도 들어가지 않습니다. "
                              "아래 **반품요청 목록**에서 반품완료로 바꾸거나 취소하세요.")
                else:
                    _rtext = "반품요청으로 뺄 항목이 없습니다 (상품번호·수량 확인)."
                _clear_assign_inputs(d_day, _um_pick)
                st.session_state['_rs_um_open'] = True
                st.session_state['_rs_rr_open'] = True    # 방금 뺀 것을 바로 보여 준다
                st.session_state['_rs_lf_msg'] = {
                    'ok': bool(_rres['ok']), 'text': _rtext, 'err': '',
                }
                st.rerun()

    # ── 3.32) 반품요청 목록 — 잘못 산 물건의 행방을 한 곳에서 본다 ──
    _render_return_panel(d_day, USERNAME)

    # ── 3.35) 코스트코 온라인몰 직배송 지정 ──
    #   매장 영수증에 없는 건은 언제나 여기(미매칭 주문)에 남는다. 그중
    #   온라인몰로 산 건을 골라 표시해야 청구에 실린다.
    # 🛒 온라인몰 직배송 — **미발송 주문**에서 고른다. 코스트코가 직접 보낸 건이라
    #   발송 기록에 없다(발송건에 온라인몰 건은 있을 수 없다).
    _render_online_pick_panel(alloc, dmap, d_day, USERNAME)
    # 그날 이미 지정해 둔 온라인몰 건 확인·취소
    _render_online_panel(alloc, dmap, d_day, USERNAME)

    # 매칭 수정·수동 매칭은 화면 맨 아래 🔧 고급 토글로 옮겼다
    # 자동매칭이 한 건도 없으면 아래 '저장·정산 요청' 블록(그 안의 📋 패널 포함)이
    # 통째로 안 뜬다 — 손으로 처리할 길이 없었다. 여기서 먼저 보여 준다.
    if not rows and alloc.get('unmatched_orders'):
        _render_unmatched_panel(alloc, dmap, d_day, USERNAME, receipt_items)

    # ── 4) 저장 / 정산 요청 ──
    #   둘은 다른 결정이다. 저장은 '여기까지 했다', 정산은 '이 금액으로 청구한다'.
    #   중간에 저장할 데가 없어서 창을 닫으면 배정이 통째로 날아갔다.
    if rows:
        st.divider()
        st.subheader("💾 저장 · ✅ 정산 요청")
        _sv1, _sv2 = st.columns([1, 2])
        if _sv1.button("💾 매칭 저장 (정산 안 함)", key="rs_save_draft",
                       use_container_width=True):
            try:
                # 변수명에 _n을 쓰면 모듈 함수 _n()이 render() 전체에서 가려진다
                # (파이썬은 함수 안 대입만 봐도 그 이름을 지역변수로 확정한다).
                _saved_n = _ds.save_draft(str(d_day), rows, created_by=USERNAME)
                st.success(f"💾 매칭 {_saved_n}건을 저장했습니다 — 창을 닫아도 남습니다. "
                           "아직 사용자에게 청구되지 않았습니다.")
            except Exception as _e:
                st.error(f"저장 실패: {_e}")
        _sv2.caption("**저장**은 여기까지 한 매칭을 붙들어 둘 뿐 사용자에게 아무것도 "
                     "보내지 않습니다. 나중에 이어서 하거나 다른 사람이 검수할 때 씁니다.")
        try:
            _dd = [(_d, _c) for _d, _c in (_ds.draft_dates() or []) if _d != str(d_day)]
        except Exception:
            _dd = []
        if _dd:
            st.caption("📌 저장만 하고 정산하지 않은 날 — "
                       + " · ".join(f"**{_d}** {_c}건" for _d, _c in _dd[:6]))

        # ── 정산 미리보기 — 청구액은 물건값만. 택배·포장비는 별도 청구한다. ──
        _goods = {u: v['amount'] for u, v in (summary or {}).items()}
        _fees = _sc.fees_for_users(sorted(_goods), str(d_day))
        # 사용자별 온라인몰 금액 — '이 청구액에 온라인몰이 얼마나 섞였나'에 답한다
        _onl_by_u = {}
        for _r3 in rows:
            if str(_r3.get('via') or '') == 'online':
                _u3 = str(_r3.get('username') or '')
                _onl_by_u[_u3] = _onl_by_u.get(_u3, 0) + int(_r3.get('amount') or 0)
        # 택배비·포장비는 여기 싣지 않는다 — 별도 청구라 이 화면에서 보면
        # 청구액에 포함된 것으로 읽힌다.
        _prev = []
        for _u in sorted(_goods, key=lambda k: -_goods[k]):
            _f = _fees.get(_u) or {}
            _prev.append({
                '판매자': dmap.get(_u, _u),
                '발송건수': int(_f.get('ship_count') or 0),
                '청구액(물건값)': int(_goods[_u]),
                '그중 온라인몰': int(_onl_by_u.get(_u, 0)),
                '_u': _u,
            })
        _total = sum(r['청구액(물건값)'] for r in _prev)
        st.dataframe(pd.DataFrame(_prev).drop(columns=['_u']),
                     use_container_width=True, hide_index=True,
                     column_config={_k: st.column_config.NumberColumn(_k, format='%d')
                                    for _k in ('발송건수', '청구액(물건값)',
                                               '그중 온라인몰')})
        st.caption("**청구액 = 물건값만입니다.** 택배비·포장비는 별도로 청구하므로 "
                   "여기 넣지 않습니다.")

        # 사용자별 발송 리스트 — '이 금액이 어느 발송건에서 나왔나'에 답한다.
        # 숫자만 보이면 맞는지 확인할 방법이 없어 매번 DB를 뒤져야 했다.
        # 그날 발송했는데 아직 처리 안 한 건(영수증에 없는 발송건)도 이 목록에 보인다 —
        #   배치된 건만 보여 주니 '발송건이 없다'로 보였다(10/23 배성진). 이전 날짜 이월은 뺀다.
        _um_by_u = {}
        for _o5 in (alloc.get('unmatched_orders') or []):
            if not _o5.get('carried_from'):
                _um_by_u.setdefault(str(_o5.get('username') or ''), []).append(_o5)
        _plist = [dict(r, _um=len(_um_by_u.get(r['_u'], []))) for r in _prev]
        _plist += [{'판매자': dmap.get(_u5, _u5), '발송건수': 0, '청구액(물건값)': 0,
                    '_u': _u5, '_um': len(_v5)}
                   for _u5, _v5 in sorted(_um_by_u.items(), key=lambda kv: dmap.get(kv[0], kv[0]))
                   if _u5 not in {r['_u'] for r in _prev}]
        if _plist:
            _plbl = [f"{r['판매자']} — 발송 {r['발송건수'] or r['_um']}건 · "
                     f"{fmt(r['청구액(물건값)'])}원"
                     + (f" · ⚠️ 미처리 {r['_um']}건" if r['_um'] else "") for r in _plist]
            with st.expander("📦 사용자별 발송 리스트 — 이 금액이 어느 건에서 나왔나"
                             + (f" · ⚠️ 미처리 {sum(r['_um'] for r in _plist)}건"
                                if any(r['_um'] for r in _plist) else ""),
                             expanded=False):
                _pick = st.selectbox("사용자", _plbl, key=f"rs_prev_u_{d_day}")
                _pu = _plist[_plbl.index(_pick)]['_u']
                _mine = [r for r in rows if str(r.get('username') or '') == _pu]
                _um5 = _um_by_u.get(_pu, [])
                if _um5:
                    st.warning(f"⚠️ **아직 처리 안 한 발송건 {len(_um5)}건** — 영수증에서 못 찾은 건입니다. "
                               "아래 **📋 영수증에 없는 발송건** 표에서 재고 출고·금액 지정 등으로 "
                               "처리하세요(처리 전에는 청구되지 않습니다).")
                    st.dataframe(pd.DataFrame([{
                        '주문번호': str(o.get('order_no') or ''),
                        '수취인': str(o.get('recipient') or ''),
                        '상품명': str(o.get('product_name') or '')[:40],
                        '수량': int(o.get('qty') or 1)} for o in _um5]),
                        use_container_width=True, hide_index=True)
                if not _mine:
                    if not _um5:
                        st.caption("이 사용자의 배치 건이 없습니다.")
                else:
                    # 품목별 수량 요약(12/16) — 주문 줄만으로는 '무엇을 몇 개' 보냈는지 세기 어렵다
                    _grp = {}
                    for r in _mine:
                        _gk = _n(r.get('costco_no')) or str(r.get('product_name') or '').strip()
                        _g = _grp.setdefault(_gk, {'상품번호': _n(r.get('costco_no')),
                                                   '상품명': str(r.get('product_name') or '')[:40],
                                                   '주문': 0, '수량': 0, '청구액': 0})
                        _g['주문'] += 1
                        _g['수량'] += int(r.get('qty') or 1)
                        _g['청구액'] += int(r.get('amount') or 0)
                    st.markdown(f"**📊 품목별 수량** — {len(_grp)}개 품목 · "
                                f"총 {sum(g['수량'] for g in _grp.values())}개")
                    st.dataframe(
                        pd.DataFrame(sorted(_grp.values(), key=lambda g: -g['수량'])),
                        use_container_width=True, hide_index=True,
                        column_config={_k: st.column_config.NumberColumn(_k, format='%d')
                                       for _k in ('주문', '수량', '청구액')})
                    st.markdown("**🧾 주문별**")
                    # 금액을 여기서 고칠 수 있어야 한다. 남의 재고로 나간 건은
                    # 웃돈이 자동으로 얹히는데 실제로 합의한 값이 다를 수 있고,
                    # 내품수량이 다른 건도 여기서 바로 잡는 편이 빠르다.
                    _mrows = [{
                        '주문번호': str(r.get('order_no') or ''),
                        '상품명': str(r.get('product_name') or '')[:40],
                        '수량': int(r.get('qty') or 1),
                        '청구액': int(r.get('amount') or 0),
                        '근거': _VIA_LABEL.get(str(r.get('via') or ''),
                                             r.get('via') or ''),
                        '메모': str(r.get('memo') or ''),
                    } for r in _mine]
                    _med = st.data_editor(
                        pd.DataFrame(_mrows), use_container_width=True,
                        hide_index=True, key=f"rs_prev_ed_{d_day}_{_pu}",
                        disabled=['주문번호', '상품명', '근거'],
                        column_config={
                            '수량': st.column_config.NumberColumn(
                                '수량', format='%d', min_value=1, step=1),
                            '청구액': st.column_config.NumberColumn(
                                '청구액', format='%d', min_value=0, step=100,
                                help='이 주문에 청구할 금액입니다(단가 아님). '
                                     '고치면 아래 버튼으로 반영하세요.'),
                            '메모': st.column_config.TextColumn(
                                '메모', help='왜 이 금액인지 남기세요'),
                        })
                    _mnew = _med.to_dict('records')
                    _chg = [(i, _r) for i, _r in enumerate(_mnew)
                            if _cell_int(_r.get('청구액'), 0) != _mrows[i]['청구액']
                            or _cell_int(_r.get('수량'), 1) != _mrows[i]['수량']
                            or str(_r.get('메모') or '') != _mrows[i]['메모']]
                    st.caption(f"{dmap.get(_pu, _pu)} · {len(_mine)}건 · "
                               f"합계 {fmt(sum(_cell_int(_r.get('청구액'), 0) for _r in _mnew))}원"
                               + (f"  ·  ✏️ 고친 행 {len(_chg)}건" if _chg else ""))
                    if st.button(f"💾 {len(_chg)}건 금액 수정 반영",
                                 key=f"rs_prev_save_{d_day}_{_pu}",
                                 disabled=not _chg):
                        _byo = {str(r.get('order_no') or ''): r for r in _mine}
                        for _i4, _r4 in _chg:
                            _tgt = _byo.get(str(_r4.get('주문번호') or ''))
                            if _tgt is None:
                                continue
                            _tgt['qty'] = max(1, int(_r4.get('수량') or 1))
                            _tgt['amount'] = int(_r4.get('청구액') or 0)
                            _tgt['unit_price'] = _tgt['amount']
                            _tgt['memo'] = str(_r4.get('메모') or '')
                            _tgt['_edited'] = True   # 미리보기 재계산이 덮지 않게
                            # 이미 처리한 빌려 출고 — 바뀐 값으로 청구·차감·적립을 다시
                            if _tgt.get('borrow_done'):
                                _sc.uncommit_borrow([_tgt])
                                _sc.commit_borrow(str(d_day), [_tgt], by=USERNAME)
                        # 손으로 고친 값은 미리보기를 다시 눌러도 살아남아야 한다
                        _stk = st.session_state.get('rs_sticky') or {}
                        _dk2 = str(d_day)
                        _keys2 = {(r.get('username'), r.get('order_no')) for r in _mine}
                        _stk[_dk2] = [r for r in (_stk.get(_dk2) or [])
                                      if (r.get('username'), r.get('order_no')) not in _keys2]
                        _stk[_dk2] += [dict(r) for r in _mine]
                        st.session_state['rs_sticky'] = _stk
                        alloc['user_summary'] = _summarize(alloc['rows'])
                        st.session_state['rs_alloc'] = alloc
                        st.success(f"✅ {len(_chg)}건 반영했습니다 — "
                                   "'정산 요청'을 눌러 저장하세요.")
                        st.rerun()

                # ── ➕ 관리자 항목 추가 — 주문·매칭과 무관하게 이 사용자에게 청구할 것 ──
                #   교환·누락분 재발송, 대신 산 물건, 추가 비용처럼 주문 목록에 없는 건은
                #   청구할 길이 '팔고 남은 영수증 품목 배정'뿐이었다(영수증에 있어야만 됨).
                #   영수증 품목을 고르면 그 품목 남은 수량에서 빠지고(같은 memo 행 규칙),
                #   고르지 않으면 금액만 청구한다. 잘못 넣었으면 ✏️ 매칭 수정에서 끊는다.
                _add_msg = st.session_state.pop(f'_rs_add_msg_{d_day}', None)
                if _add_msg:
                    st.success(_add_msg)
                _rc_add = {}
                for _it in (receipt_items or []):
                    _c = _n(_it.get('상품번호'))
                    if _c and _c not in _rc_add:
                        _rc_add[_c] = (_n(_it.get('상품명')), int(float(_it.get('단가') or 0)))
                _add_opts = ['(영수증 품목 아님)'] + [
                    f"{_c} · {_v[0][:24]} · {fmt(_v[1])}원" for _c, _v in _rc_add.items()]
                with st.form(f"rs_add_{d_day}_{_pu}", clear_on_submit=True):
                    st.markdown(f"**➕ {dmap.get(_pu, _pu)}에게 항목 추가**")
                    _a1, _a2 = st.columns([2, 3])
                    _asel = _a1.selectbox("영수증 품목", _add_opts,
                                          help="고르면 상품명·단가가 채워지고 그 품목 남은 수량에서 빠집니다")
                    _aname = _a2.text_input("상품명·항목", placeholder="예: 교환 재발송, 누락분")
                    _a3, _a4, _a5 = st.columns([1, 1, 3])
                    _aqty = _a3.number_input("수량(팩)", min_value=1, step=1, value=1)
                    _aamt = _a4.number_input("청구액", min_value=0, step=100, value=0,
                                             help="0이면 영수증 품목 단가 × 수량")
                    _amemo = _a5.text_input("메모", placeholder="왜 청구하는지")
                    _asub = st.form_submit_button("➕ 추가", type="primary")
                if _asub:
                    _acno = _asel.split(' · ')[0] if _asel != _add_opts[0] else ''
                    _aname2 = _aname.strip() or (_rc_add.get(_acno, ('',))[0])
                    _aamt2 = int(_aamt) or (_rc_add.get(_acno, ('', 0))[1] * int(_aqty))
                    if not _aname2 or _aamt2 <= 0:
                        st.error("상품명(또는 영수증 품목)과 0보다 큰 청구액이 필요합니다.")
                    else:
                        if _acno:
                            # 영수증 품목 — 팩 단위로 남은 수량에서 빠지게 memo 행 규칙을 따른다
                            _arow = build_memo_rows([{
                                'username': _pu, 'costco_no': _acno, 'product_name': _aname2,
                                'unit_price': _aamt2 // max(1, int(_aqty)), 'qty': int(_aqty),
                                'memo': _amemo or '관리자 추가'}], str(d_day))
                            for _r5 in _arow:
                                _r5['amount'] = _aamt2
                                _r5['order_no'] += '-%s' % datetime.now().strftime('%H%M%S')
                        else:
                            _arow = [{
                                'username': _pu,
                                'order_no': 'ADD-%s-%s' % (d_day, datetime.now().strftime('%H%M%S%f')[:10]),
                                'order_date': str(d_day), 'costco_no': '', 'naver_no': '',
                                'product_name': _aname2, 'qty': int(_aqty),
                                'unit_price': _aamt2, 'amount': _aamt2, 'prev_cost': 0,
                                'via': 'memo', 'memo': _amemo or '관리자 추가',
                                'split_qty': 1, 'pack': 1}]
                        _merge_matches(alloc, _arow, [])
                        st.session_state[f'_rs_add_msg_{d_day}'] = (
                            f"➕ {dmap.get(_pu, _pu)}에게 '{_aname2}' {fmt(_aamt2)}원 추가 — "
                            "'정산 요청'을 눌러 저장하세요.")
                        st.rerun()

        _need_ck, _ck_why = _render_reconcile(receipt_items, alloc, _total, d_day)

        st.warning("⚠️ 정산하면 각 주문의 구입가가 영수증 실단가로 **덮어써지고** "
                   "각 사용자에게 청구금액으로 보입니다. "
                   "청구는 다음 단계입니다 — 관리자 › 정산·청구에서 누르세요.")

        # ── 나간 물건은 반드시 청구돼야 한다 ──────────────────────
        #   발송(dispatch_log)됐는데 매칭이 안 된 주문은 미매칭으로 남고, 그대로
        #   정산하면 그 물건은 **공짜로 나간다**. 지금까지는 영수증 합계가 있을
        #   때만 안내가 떴고(영수증 없는 날은 경고조차 없었다) 막지도 않았다.
        #   물건이 나갔다는 증거(송장)가 있는 이상, 사람이 처리하거나 빠진다는
        #   사실을 명시적으로 확인하기 전에는 정산이 넘어가면 안 된다.
        _unbilled = list(alloc.get('unmatched_orders') or [])
        _unbilled_ok = True
        if _unbilled:
            _by_u = {}
            for _o in _unbilled:
                _by_u.setdefault(str(_o.get('username') or ''), []).append(_o)
            st.error(
                f"🛑 **발송됐는데 청구되지 않는 주문이 {len(_unbilled)}건** 있습니다 — "
                + " · ".join(f"{dmap.get(_u, _u)} {len(_v)}건"
                             for _u, _v in sorted(_by_u.items(),
                                                  key=lambda kv: -len(kv[1])))
                + ".\n\n이대로 정산하면 그 물건은 **청구에서 빠집니다**(공짜로 나갑니다). "
                  "바로 아래에서 처리하세요 — 남의 재고나 "
                  "관리자 재고에서 나갔으면 **✍️ 금액 직접 지정**(그 재고의 구입가로), "
                  "코스트코가 직접 보냈으면 **🛒 온라인몰 직배송 지정**.")
            # 목록만 보여 주고 처리는 다른 데서 하라고 하면, 올려갔다 내려왔다
            # 하게 된다. 막히는 자리에 처리 수단을 같이 둔다.
            _render_unmatched_panel(alloc, dmap, d_day, USERNAME, receipt_items)
            _unbilled_ok = st.checkbox(
                f"이 {len(_unbilled)}건은 청구하지 않아도 됩니다 — 확인했습니다",
                key=f"rs_unbilled_ok_{d_day}_{len(_unbilled)}",
                help="취소된 주문이거나 이미 다른 날 청구된 건이라면 체크하고 넘어가세요. "
                     "그 외에는 위에서 처리한 뒤 정산하세요.")

        # 영수증 금액과 정산 금액이 어긋나면 사람이 한 번 짚고 넘어가게 한다.
        # 잘못된 금액이 청구까지 가면 되돌리는 데 훨씬 큰 일이 된다.
        _blocked = not _unbilled_ok
        if _need_ck:
            st.error("🛑 **확인이 필요합니다** — " + _ck_why)
            # 앞의 '청구 안 되는 발송건' 확인을 덮어쓰면 안 된다 — 둘 다 통과해야 한다
            _blocked = (not st.checkbox(
                "위 내용을 확인했고, 이 금액으로 정산합니다",
                key=f"rs_reconcile_ok_{d_day}_{_total}")) or _blocked
            if _blocked:
                st.caption("체크해야 아래 **정산 요청** 버튼이 켜집니다. "
                           "금액이 이상하면 영수증 표·매칭을 먼저 고치세요.")
        # ── 산 것보다 많이 붙었으면 확인을 받는다 ──────────────────
        #   위 패널에서 이미 보여 줬지만 접어 두고 지나칠 수 있다. 사지도 않은
        #   물건값이 청구되는 일이라, 버튼 앞에서 한 번 더 세운다.
        try:
            _ov2 = _rs.receipt_overflow(receipt_items, rows, day=str(d_day))
        except Exception:
            _ov2 = []
        if _ov2:
            _ov_amt = sum(int(o['amount_over']) for o in _ov2)
            st.error(
                f"🛑 **주문보다 적게 산 품목이 {len(_ov2)}종** 있습니다 — "
                f"모자란 값 **{fmt(_ov_amt)}원**  ·  "
                + " · ".join(f"{str(o['name'])[:16]} {o['units_over']}개"
                             for o in _ov2[:4])
                + ("" if len(_ov2) <= 4 else f" 외 {len(_ov2) - 4}종")
                + "\n\n모자란 분량은 그날 영수증으로 산 물건이 아닙니다 — 누구 재고에서 "
                  "나갔는지 관리자가 정해야 합니다.")
            _ok_set2 = st.session_state.get('rs_ov_ok') or set()
            _left2 = sorted({(r.get('username'), r.get('order_no'))
                             for o in _ov2 for r in o['orders']} - set(_ok_set2))
            if _left2:
                st.caption(f"👉 위 **🔍 배치 상세**의 `처리` 칸에서 {len(_left2)}건을 정하세요 "
                           "(✅ 영수증가로 청구 / 📦 재고에서 나감 / ✂️ 끊기).")
                _blocked = True

        # ── 이미 입금완료된 날짜에 얹으려는 경우 ──────────────────
        #   recompute_invoice는 paid 청구서의 금액을 건드리지 않는다(받은 돈과
        #   청구액이 달라지면 안 되니까). 그래서 품목만 늘고 청구액은 그대로 남아
        #   **조용히 어긋난다.** 예치금으로 결제한 날이면 차감도 이미 끝났고
        #   같은 날 두 번 차감되지 않으므로 추가분은 영영 안 빠진다.
        #   실제로 이 함정에 걸려 "금액이 안 맞는다"가 나왔다 — 막지는 않되
        #   누르기 전에 반드시 보이게 한다.
        try:
            _paid_u = {str(i['username']) for i in (_ds.list_invoices(str(d_day)) or [])
                       if str(i.get('status') or '') == 'paid'}
        except Exception:
            _paid_u = set()
        _hit = sorted(set(_goods) & _paid_u)
        if _hit:
            st.error(
                "🛑 **이미 입금완료된 청구서가 있습니다** — "
                + " · ".join(f"**{dmap.get(_u, _u)}** {fmt(int(_goods.get(_u, 0)))}원"
                             for _u in _hit)
                + "\n\n지금 정산하면 품목은 들어가지만 **청구액은 늘지 않습니다.** "
                  "받은 돈과 청구액이 달라지면 안 되기 때문입니다. 예치금으로 결제한 "
                  "날이면 차감도 이미 끝나 추가분이 빠지지 않습니다.\n\n"
                  "**정산·청구 › 🔍 청구 근거**에서 그 판매자의 **↩️ 입금완료 취소**를 "
                  "먼저 누르고 오세요. 그다음 여기서 정산 요청 → 다시 청구·차감하면 "
                  "금액이 맞습니다.")
            _blocked = (not st.checkbox(
                "위 내용을 알고 있습니다 — 청구액이 안 늘어나도 품목만 넣겠습니다",
                key=f"rs_paid_ok_{d_day}_{len(_hit)}")) or _blocked

        # ── 이어서 정산할지, 덮어쓸지 ──────────────────────────────
        #   기본은 '이어서'(merge)다. 영수증을 오전·오후로 나눠 올리는 날이 있는데
        #   통째로 교체하면 앞 회차가 사라진다.
        #   다시 정산하는 경우엔 반대가 필요하다 — 옛 품목이 남아 있으면 이번에
        #   빠진 건까지 청구에 남아 금액이 실제보다 커진다.
        _MODE_ADD = "➕ 이어서 정산 — 앞서 정산한 건은 그대로 두고 이번 것만 반영"
        _MODE_REP = "♻️ 이 날짜 다시 정산 — 이번 배치로 **통째 교체**(빠진 건은 청구에서 사라짐)"
        _mode = st.radio("정산 방식", [_MODE_ADD, _MODE_REP],
                         key=f"rs_mode_{d_day}", horizontal=False,
                         help="같은 날짜를 다시 정산할 때는 '통째 교체'를 쓰세요. "
                              "영수증을 나눠 올리는 중이면 '이어서'로 두세요.")
        _replace = (_mode == _MODE_REP)
        if _replace:
            # 무엇이 사라지는지 먼저 보여 준다. 교체는 되돌리기 어렵다.
            _batch = {}
            for _r5 in rows:
                _batch.setdefault(str(_r5.get('username') or ''), set()).add(
                    str(_r5.get('order_no') or ''))
            _gone = []
            for _u5, _onos in _batch.items():
                try:
                    for _it5 in (_ds.get_items(str(d_day), username=_u5) or []):
                        if str(_it5.get('order_no') or '') not in _onos:
                            _gone.append((_u5, _it5))
                except Exception:
                    continue
            if _gone:
                _ga = sum(int(i.get('amount') or 0) for _, i in _gone)
                _gu = {}
                for _u5, _i5 in _gone:
                    _gu[_u5] = _gu.get(_u5, 0) + int(_i5.get('amount') or 0)
                st.warning(
                    f"♻️ 교체하면 이번 배치에 없는 **{len(_gone)}개 품목 · "
                    f"{fmt(_ga)}원**이 청구에서 빠집니다 — "
                    + " · ".join(f"{dmap.get(_u5, _u5)} {fmt(_v5)}원"
                                 for _u5, _v5 in sorted(_gu.items(),
                                                        key=lambda kv: -kv[1]))
                    + "\n\n이번 배치에 **등장하지 않은 사용자**는 건드리지 않습니다.")
            else:
                st.caption("교체해도 없어지는 품목이 없습니다 — 이번 배치가 "
                           "그 날짜 품목을 모두 덮습니다.")

        # 정산 요청 전 점검 — 미처리 발송건, 매칭 뒤 새로 발송된 건
        _in_rows = {(r.get('username'), r.get('order_no')) for r in rows}
        _left = [o for o in (alloc.get('unmatched_orders') or [])
                 if (o.get('username'), o.get('order_no')) not in _in_rows]
        if _left:
            _lc = sum(1 for o in _left if o.get('carried_from'))
            st.warning(f"⚠️ **처리 안 한 발송건 {len(_left)}건**은 이번 청구에서 빠집니다"
                       + (f"(이전 날짜 이월 {_lc}건 포함)" if _lc else "")
                       + ". 나중에 정산하려면 미리보기 위 **📌 이전 날짜 미정산 발송건도 함께 불러오기**를 켜세요. "
                         "청구할 게 아니면 위 표에서 **🚫 청구 안 함**으로 정리하세요.")
        try:
            _late = sorted(set(_dispatched_keys(d_day)) - set(map(tuple, alloc.get('_disp_keys') or [])))
        except Exception:
            _late = []
        if _late:
            st.error(f"🚚 **매칭한 뒤에 새로 발송된 주문 {len(_late)}건**이 있습니다 — "
                     + " · ".join(f"{dmap.get(u, u)} {o}" for u, o in _late[:4])
                     + (" …" if len(_late) > 4 else "")
                     + ". 위에서 **미리보기(매칭)를 다시 돌린 뒤** 정산 요청하세요. "
                       "그대로 정산하면 이 건들은 다음 정산의 이전 날짜 미정산으로 넘어갑니다.")
        if st.button(f"✅ 정산 요청 ({len(_goods)}명 · {fmt(_total)}원)"
                     + (" · ♻️ 통째 교체" if _replace else ""),
                     type="primary", key="rs_apply_btn", disabled=_blocked):
            with st.spinner("정산 중..."):
                res = _sc.finalize(str(d_day), rows, created_by=USERNAME,
                                   replace=_replace)
            try:
                if invalidate_data_cache:
                    invalidate_data_cache()
            except Exception:
                pass
            st.session_state.pop('rs_alloc', None)
            _st = st.session_state.get('rs_sticky') or {}
            _st.pop(str(d_day), None)      # 정산됐으니 더 붙들 이유가 없다
            st.session_state['rs_sticky'] = _st
            try:
                _ds.clear_draft(str(d_day))
            except Exception:
                pass
            _lmsg = ""
            _learn = res.get('learned') or {}
            if _learn.get('filled'):
                _lu = ", ".join(f"{k} {v}건" for k, v in (_learn.get('by_user') or {}).items())
                _lmsg = (f" 🧠 코스트코번호 매핑 {_learn['filled']}건 학습({_lu})"
                         + (f" · 주문 {_learn['orders']}건에 번호 기입"
                            if _learn.get('orders') else "")
                         + " — 다음 정산부터 자동 매칭됩니다.")
            _dropped = res.get('dropped') or []
            if _dropped:
                st.warning(f"⚠️ 단가를 못 찾은 {len(_dropped)}건은 청구서에서 뺐습니다 — "
                           "0원으로 청구하면 그만큼이 그대로 손실입니다. "
                           "제품DB에 단가를 채운 뒤 다시 정산하세요.")
            st.success(
                f"✅ 정산 완료 — 품목 {res['saved']}건 원장 기록, "
                f"주문 {res['applied']}건 구입가 반영, "
                f"사용자 {len(res['totals'])}명 청구서 생성 "
                f"(합계 {fmt(sum(res['totals'].values()))}원). "
                "관리자 › 정산·청구에서 청구하세요." + _lmsg)
            # 📦 재고 출고가 재고 장부에서 실제로 빠졌는지 — rerun에도 남게 toast로
            _stk = res.get('stock') or {}
            if _stk.get('consumed') or _stk.get('already') or _stk.get('short'):
                st.toast(f"📦 재고 장부 차감 {_stk.get('consumed', 0)}개"
                         + (f" · 발송 때 이미 차감 {_stk['already']}건" if _stk.get('already') else "")
                         + (f" · ⚠️ 재고 부족 {len(_stk['short'])}건("
                            + ", ".join(f"{s['name']} {s['short']}개" for s in _stk['short'][:3])
                            + ")" if _stk.get('short') else ""), icon="📦")
            if _stk.get('credited'):
                st.toast(f"💰 남의 재고를 쓴 {_stk['credited']}건 — 보유자 예치금에 적립했습니다",
                         icon="💰")
            st.rerun()

    # ── 🔧 고급 — 매칭을 사람이 고치는 도구(자주 안 씀) ──
    #   화면이 복잡해 기본 흐름(한눈에 → 처리 → 정산 요청)에서 뺐다. 켜면 그대로 쓴다.
    st.divider()
    # ✏️ 매칭 수정(끊기)은 토글 밖에 둔다 — 토글 안에 숨겨 두니 '끊는 기능이 없어졌다'로
    #   보였다(10/22). 잘못 붙은 매칭을 끊는 일은 매일 생긴다. 접힌 상자라 화면은 그대로다.
    if rows:
        _render_unmatch_panel(alloc, dmap, receipt_items)
    if st.toggle("🔧 고급 — 수동 매칭", key=f"rs_adv_{d_day}",
                 help="못 붙은 주문에 영수증 품목을 직접 잇기"):
        _render_manual_match_panel(alloc, dmap, d_day, receipt_items)
    _moved_note()


def _moved_note():
    """옮긴 기능 안내 — 영수증 정산은 그날 매칭·정산만 한다."""
    st.caption("📦 **재고 현황·배정 대기·수동 입출고·입고 되돌리기** → 재고 관리 › ⏳ 배정 대기 / 📊 전체 재고  ·  📚 **정산 이력·정산 취소·전체 초기화** → 정산·청구 › 📚 정산 이력 으로 옮겼습니다.")


_VIA_RECEIPT = {'number', 'name', 'ai', 'order', 'carry', 'shopping', 'shopping-name', 'bridge'}
_VIA_DIRECT = {'manual', 'memo', 'direct'}


def _render_day_overview(alloc, receipt_items, d_day, dmap):
    """📊 오늘 한눈에 — 그날 발송건과 영수증이 어디로 갔는지 칸별로.

    매칭·배정·청구가 화면 곳곳에 흩어져 있어 '오늘 무엇이 남았나'를 끝까지
    내려 봐야 알 수 있었다. 이미 계산된 매칭 결과(alloc)를 나눠 보여 주기만
    한다 — 여기서는 아무것도 바꾸지 않는다(처리는 아래 각 패널).
    """
    rows = alloc.get('rows') or []
    um = alloc.get('unmatched_orders') or []
    _rcpt = [r for r in rows if str(r.get('via') or '') in _VIA_RECEIPT]
    _stk = [r for r in rows if str(r.get('via') or '') == 'stock']
    _onl = [r for r in rows if str(r.get('via') or '') == 'online']
    _dir = [r for r in rows if str(r.get('via') or '') in _VIA_DIRECT]
    _etc = [r for r in rows if r not in _rcpt + _stk + _onl + _dir]
    # 영수증에 없는 발송건 — 재고 장부에 그 상품이 있으면 '재고 출고로 처리 가능',
    # 없으면 영수증·재고 둘 다 없는 건(구매 누락·번호 오류·온라인몰 의심)
    try:
        import db_inventory as _inv
        _have = {_n(s.get('product_no')) for s in (_inv.get_stock_summary() or [])
                 if int(s.get('qty_left') or 0) > 0}
    except Exception:
        _have = set()
    _um_stock = [o for o in um if _n(o.get('costco_no')) in _have]
    _um_none = [o for o in um if _n(o.get('costco_no')) not in _have]
    try:
        _left = _build_assign_rows(alloc.get('unmatched_receipt') or [], receipt_items,
                                   alloc, d_day) or []
    except Exception:
        _left = []
    _amt = lambda rs: sum(int(r.get('amount') or 0) for r in rs)
    _bill = _amt(rows)
    _todo = len(um) + len(_left)

    st.subheader(f"📊 {d_day} 한눈에")
    st.caption("그날 **발송건**이 무엇으로 나갔는지, **영수증 품목**이 어디로 갔는지입니다. "
               "읽기 전용 — 처리는 아래 각 패널에서 합니다."
               + ("" if _todo else "  ✅ 처리할 것이 없습니다 — **정산 요청**만 누르면 됩니다."))
    c = st.columns(6)
    c[0].metric("🧾 영수증 구입", f"{len(_rcpt)}건", f"{fmt(_amt(_rcpt))}원", delta_color="off")
    c[1].metric("📦 재고 출고", f"{len(_stk)}건", f"{fmt(_amt(_stk))}원", delta_color="off")
    c[2].metric("🛒 온라인 주문", f"{len(_onl)}건", f"{fmt(_amt(_onl))}원", delta_color="off")
    c[3].metric("❓ 영수증·재고 없음", f"{len(_um_none)}건",
                f"재고 있음 {len(_um_stock)}건" if _um_stock else "처리 필요" if _um_none else "없음",
                delta_color="inverse" if _um_none else "off")
    c[4].metric("📥 출고 안 된 영수증", f"{len(_left)}종",
                f"{sum(int(x['남은수량']) for x in _left)}팩" if _left else "없음",
                delta_color="inverse" if _left else "off")
    c[5].metric("💰 청구 예정", f"{fmt(_bill)}원",
                f"{len({r['username'] for r in rows})}명", delta_color="off")

    def _odf(rs, amount=True):
        return pd.DataFrame([{
            '판매자': dmap.get(str(r.get('username') or ''), str(r.get('username') or '')),
            '주문번호': str(r.get('order_no') or ''),
            '상품명': str(r.get('product_name') or '')[:36],
            '수량': int(r.get('qty') or 1),
            **({'금액': int(r.get('amount') or 0),
                '근거': _VIA_LABEL.get(str(r.get('via') or ''), str(r.get('via') or '')),
                '메모': str(r.get('memo') or '')} if amount else
               {'코스트코번호': str(r.get('costco_no') or '')}),
        } for r in rs])

    _tabs = st.tabs([f"🧾 영수증 {len(_rcpt)}", f"📦 재고 {len(_stk)}", f"🛒 온라인 {len(_onl)}",
                     f"❓ 없음 {len(_um_none)}" + (f"+재고있음 {len(_um_stock)}" if _um_stock else ""),
                     f"📥 출고 안 됨 {len(_left)}",
                     f"✍️ 직접 지정 {len(_dir) + len(_etc)}"])
    with _tabs[0]:
        st.dataframe(_odf(_rcpt), use_container_width=True, hide_index=True) if _rcpt \
            else st.caption("영수증으로 매칭된 발송건이 없습니다.")
    with _tabs[1]:
        st.dataframe(_odf(_stk), use_container_width=True, hide_index=True) if _stk \
            else st.caption("재고에서 나간 발송건이 없습니다.")
    with _tabs[2]:
        st.dataframe(_odf(_onl), use_container_width=True, hide_index=True) if _onl \
            else st.caption("온라인몰 직배송으로 지정한 주문이 없습니다 — 아래 "
                            "**🛒 온라인몰** 패널에서 고릅니다.")
    with _tabs[3]:
        if _um_none:
            st.markdown("**영수증에도 재고에도 없는 발송건** — 구매 누락, 상품번호 오류, "
                        "온라인몰 주문을 의심하세요. 아래 **영수증에 없는 발송건**에서 "
                        "금액 지정하거나, 영수증 품목과 직접 이으려면 맨 아래 "
                        "**🔧 고급 › 수동 매칭**을 켜세요.")
            st.dataframe(_odf(_um_none, amount=False), use_container_width=True, hide_index=True)
        if _um_stock:
            st.markdown("**재고 장부에 그 상품이 있는 건** — 아래 패널에서 **📦 재고 출고**로 "
                        "처리하면 재고에서 빠지고 청구됩니다.")
            st.dataframe(_odf(_um_stock, amount=False), use_container_width=True, hide_index=True)
        if not um:
            st.caption("✅ 모든 발송건이 영수증·재고·온라인으로 설명됩니다.")
    with _tabs[4]:
        if _left:
            st.markdown("**샀는데 주문에 안 붙은 품목** — 아래 배정 패널에서 **재고 입고** "
                        "또는 **청구**, 잘못 산 것은 **반품요청**으로 정리합니다.")
            st.dataframe(pd.DataFrame([{
                '상품번호': x['상품번호'], '상품명': x['상품명'][:36],
                '영수증수량': x['영수증수량'], '남은수량(팩)': x['남은수량'],
                '단가': x['단가'], '금액': x['단가'] * x['남은수량'],
                '구분': x['구분'],
                '요청자': dmap.get(x['요청자'], x['요청자']) if x['요청자'] else ''}
                for x in _left]), use_container_width=True, hide_index=True)
        else:
            st.caption("✅ 영수증 품목이 모두 주문·재고로 정리됐습니다.")
    with _tabs[5]:
        _d2 = _dir + _etc
        st.dataframe(_odf(_d2), use_container_width=True, hide_index=True) if _d2 \
            else st.caption("수동 매칭·금액 지정·직접 배정한 건이 없습니다.")
    st.divider()


def _resolve_ai_key(name, settings=None):
    """AI 키 찾기 — AI 키는 공유 인프라라 관리자가 어느 계정에 넣었든 쓴다.

    관리자가 자기 계정이 아닌 다른 계정 설정에 넣어 둔 경우가 있어 폴백 스캔한다.
    """
    v = (settings.get(name) if settings else '') or ''
    if v:
        return v
    try:
        for _u in get_all_users():
            vv = (get_all_settings(_u['username']) or {}).get(name) or ''
            if vv:
                return vv
    except Exception:
        pass
    return ''



def _dispatched_keys(d_day):
    """그날 발송된 (사용자, 주문번호) — 정산 대상 계정만. 매칭 뒤 새로 발송된 건을 찾는다."""
    out = set()
    try:
        _us = _rs.settle_users(str(d_day))
    except Exception:
        return out
    from db_core import get_user_db as _gud
    for _u in _us:
        try:
            _c = _gud(_u)
            for (_o,) in _c.execute("SELECT order_no FROM dispatch_log WHERE dispatched_at LIKE ?",
                                    (str(d_day)[:10] + '%',)):
                out.add((_u, str(_o)))
            _c.close()
        except Exception:
            continue
    return out


def _merge_matches(alloc, new_rows, matched_order_indices, sticky=True):
    """매칭 결과를 alloc에 얹는다.

    sticky=True면 그 행을 날짜별로 따로 보관해, '미리보기'를 다시 눌러
    alloc을 새로 만들어도 다시 얹는다. 사람이 판단해서 넣은 배정이
    기계 재계산으로 사라지면 안 된다.
    """
    new_rows = _rs.merge_matches(alloc, new_rows, matched_order_indices)
    if sticky and new_rows:
        _st = st.session_state.get('rs_sticky') or {}
        _d = str(st.session_state.get('rs_sticky_date') or '')
        _keys = {(r.get('username'), r.get('order_no')) for r in (_st.get(_d) or [])}
        _st[_d] = (_st.get(_d) or []) + [
            r for r in new_rows if (r.get('username'), r.get('order_no')) not in _keys]
        st.session_state['rs_sticky'] = _st
        # 사람이 정한 처리는 DB 초안에도 바로 남긴다 — 세션에만 두면 서버가 다시 시작되거나
        #   창을 닫는 순간 사라져, 다시 정산할 때 자동매칭(영수증가)으로 돌아갔다
        #   (10/23 배성진: 이수진 재고 출고로 정산 → 10/24 재정산 때 영수증가로 바뀜).
        if _d:
            try:
                _ds.upsert_draft_rows(_d, new_rows,
                                      created_by=str((st.session_state.get('user') or {}).get('username') or ''))
            except Exception:
                pass
    st.session_state['rs_alloc'] = alloc


def _unmatch_rows(alloc, keys, receipt_items):
    """선택한 배치행을 끊어 미매칭으로 되돌린다. keys: {(username, order_no)}

    끊을 때 세 곳을 함께 고쳐야 한다 — 안 그러면 미리보기를 다시 누르는 순간
    되살아나거나, 영수증 품목이 이미 쓰인 것으로 남아 다시 붙일 수가 없다.
      · alloc['rows']에서 제거
      · 붙들어 둔 수동 배정(sticky)에서도 제거 — 여기 남으면 재계산 때 부활한다
      · 주문은 미매칭 주문으로, 영수증 품목은 미매칭 영수증으로 되돌린다
    반환: 끊은 행 수
    """
    if not keys:
        return 0
    _drop = [r for r in alloc.get('rows', []) if (r.get('username'), r.get('order_no')) in keys]
    if not _drop:
        return 0
    alloc['rows'] = [r for r in alloc.get('rows', [])
                     if (r.get('username'), r.get('order_no')) not in keys]
    # 지정 즉시 처리한 빌려 출고 — 청구·재고 차감·적립을 함께 되돌린다
    _sc.uncommit_borrow(_drop)

    _st = st.session_state.get('rs_sticky') or {}
    _d = str(st.session_state.get('rs_sticky_date') or '')
    if _st.get(_d):
        _st[_d] = [r for r in _st[_d] if (r.get('username'), r.get('order_no')) not in keys]
        st.session_state['rs_sticky'] = _st
    if _d:
        try:
            _ds.delete_draft_rows(_d, list(keys))
        except Exception:
            pass

    # 온라인몰로 지정한 건은 원장(db_online_purchase)에도 적혀 있다. 거기서 지우지
    # 않으면 미리보기를 다시 누를 때 _online_restored가 그대로 되살려 놓는다 —
    # 끊었는데 되살아나니 잘못 지정한 건을 고칠 방법이 없었다.
    # 원장에서 빠지면 택배비 제외도 함께 풀린다(매장 발송이었으므로 그게 맞다).
    _onl_by_u = {}
    for r in _drop:
        if str(r.get('via') or '') != 'online':
            continue
        _onl_by_u.setdefault(str(r.get('username') or ''), []).append(
            str(r.get('order_no') or ''))
    for _u, _onos in _onl_by_u.items():
        try:
            _op.unmark(_u, _onos)
        except Exception:
            pass

    # 주문 되돌리기 — 관리자 메모 배정(memo)은 원래 주문이 없으므로 뺀다
    _have = {(o.get('username'), o.get('order_no'))
             for o in alloc.get('unmatched_orders', [])}
    for r in _drop:
        if str(r.get('via') or '') == 'memo':
            continue
        _k = (r.get('username'), r.get('order_no'))
        if _k in _have:
            continue
        alloc.setdefault('unmatched_orders', []).append({
            'username': r.get('username', ''), 'order_no': r.get('order_no', ''),
            'order_date': r.get('order_date', ''), 'recipient': r.get('recipient', ''),
            'product_name': r.get('product_name', ''), 'naver_no': r.get('naver_no', ''),
            'qty': int(r.get('qty') or 1), 'prev_cost': int(r.get('prev_cost') or 0),
            'split_qty': max(1, int(r.get('split_qty') or 1)),
        })
        _have.add(_k)

    # 영수증 품목 되돌리기 — 아직 아무 행도 안 쓰는 번호만 목록에 되살린다
    _used = {str(r.get('costco_no') or '') for r in alloc['rows']}
    _cur = {str(u['상품번호']) for u in alloc.get('unmatched_receipt', [])}
    for _it in (receipt_items or []):
        _c = _n(_it.get('상품번호'))
        if not _c or _c in _used or _c in _cur:
            continue
        alloc.setdefault('unmatched_receipt', []).append({
            '상품번호': _c, '상품명': _n(_it.get('상품명')),
            '단가': int(_it.get('단가') or 0),
            '영수증수량': int(_it.get('수량') or 1)})
        _cur.add(_c)

    alloc['user_summary'] = _summarize(alloc['rows'])
    st.session_state['rs_alloc'] = alloc
    return len(_drop)


@st.fragment
def _render_online_panel(alloc, dmap, d_day, USERNAME=''):
    """🛒 코스트코 온라인몰 직배송 지정 — 미매칭 주문에서 골라 청구에 싣는다.

    이 화면이 없으면 온라인몰 건은 **조용히 사라진다.** 매장 영수증에 없으니
    단가를 못 찾고, 0원인 행은 정산 저장에서 버려지기 때문이다(to_ledger_rows).
    동시에 사용자가 코스트코 송장을 등록해 발송건으로는 잡히므로 택배비만 붙는다.
    여기서 표시해 두면 물건값이 청구되고 택배비는 빠진다.

    단가 기본값은 공유DB의 **온라인가**다. 매장가를 쓰면 안 된다 —
    온라인몰가가 7~17% 비싸서(건당 1,000~4,500원) 그 차액이 손실로 남는다.
    """
    _un = list(alloc.get('unmatched_orders') or [])
    try:
        _marked = _op.get_by_date(str(d_day)) or []
    except Exception:
        _marked = []
    # 후보 고르기는 위 '영수증에 없는 발송건' 패널이 한다. 여기는 **이미 지정된
    # 건을 확인하고 되돌리는** 자리다 — 지정된 게 없으면 띄우지 않는다.
    if not _marked:
        return

    _open = bool(st.session_state.get('_rs_onl_open'))
    with st.expander(f"🛒 온라인몰 직배송으로 지정된 건 {len(_marked)}건 — 확인·취소",
                     expanded=_open):
        st.caption(
            "코스트코 **온라인몰에서 주문해 코스트코가 고객에게 직접 보낸 건**을 "
            "여기서 지정하세요. 매장 영수증에 없는 건이라 그냥 두면 "
            "**물건값이 청구되지 않고**, 사용자가 코스트코 송장을 등록했다면 "
            "**택배비만 잘못 붙습니다.** 지정하면 물건값이 청구되고 택배비는 빠집니다.")

        # ── 이미 지정된 건 ──
        if _marked:
            st.markdown("##### ✅ 이 날짜에 지정된 온라인몰 건")
            # 지정만 하고 미리보기를 다시 안 누르면 배치에 안 실린다 — 그러면
            # 청구에서 통째로 빠지는데 이 표만 보면 다 된 것처럼 보인다.
            _inrows = {(str(r.get('username') or ''), str(r.get('order_no') or ''))
                       for r in (alloc.get('rows') or [])}
            _mrows = [{
                '판매자': dmap.get(str(m.get('username') or ''), str(m.get('username') or '')),
                '주문번호': str(m.get('order_no') or ''),
                '수취인': str(m.get('recipient') or ''),
                '상품명': str(m.get('product_name') or '')[:40],
                '수량': int(m.get('qty') or 1),
                '단가': int(m.get('unit_price') or 0),
                '청구액': int(m.get('amount') or 0),
                '청구 반영': ('✅' if (str(m.get('username') or ''),
                                   str(m.get('order_no') or '')) in _inrows
                           else '⚠️ 안 실림'),
                '메모': str(m.get('memo') or ''),
                '_u': str(m.get('username') or ''),
            } for m in _marked]
            st.dataframe(
                pd.DataFrame([{k: v for k, v in r.items() if k != '_u'} for r in _mrows]),
                use_container_width=True, hide_index=True,
                column_config={_k: st.column_config.NumberColumn(_k, format='%d')
                               for _k in ('수량', '단가', '청구액')})
            _miss = [r for r in _mrows if r['청구 반영'] != '✅']
            _tot_m = sum(r['청구액'] for r in _mrows)
            st.caption(f"합계 **{fmt(_tot_m)}원** · {len(_mrows)}건 — "
                       "이 건들은 택배비·포장비에서 제외됩니다.")
            if _miss:
                st.error(
                    f"⚠️ **{len(_miss)}건 · {fmt(sum(r['청구액'] for r in _miss))}원이 "
                    "아직 청구에 안 실렸습니다.** 지정만 하고 배치를 다시 만들지 "
                    "않아서입니다 — **🔎 당일 자동배치 미리보기를 한 번 더 누르세요.** "
                    "그다음 정산 요청까지 눌러야 청구에 들어갑니다.\n\n"
                    + " · ".join(f"{r['판매자']} {r['상품명'][:14]} {fmt(r['청구액'])}원"
                                 for r in _miss[:5]))
            else:
                st.success(f"✅ {len(_mrows)}건 전부 이번 배치에 실려 있습니다 "
                           f"— 정산 요청하면 {fmt(_tot_m)}원이 청구됩니다.")
            _cc1, _cc2 = st.columns([2, 1.2])
            _cancel = _cc1.multiselect(
                "지정 취소할 주문 (매장 구매였다면)",
                [r['주문번호'] for r in _mrows], key=f"rs_onl_cancel_{d_day}",
                help="취소하면 그 주문은 다시 매장 영수증 매칭 대상이 되고 "
                     "택배비도 다시 붙습니다.")
            if _cc2.button("↩️ 지정 취소", key=f"rs_onl_cancel_btn_{d_day}",
                           disabled=not _cancel, use_container_width=True):
                _by_ono = {r['주문번호']: r['_u'] for r in _mrows}
                _cnt = 0
                for _o in _cancel:
                    try:
                        _cnt += _op.unmark(_by_ono.get(_o, ''), [_o])
                    except Exception as _e:
                        st.error(f"{_o} 취소 실패: {_e}")
                # 배치에서도 빼야 정산표가 맞는다
                _unmatch_keys = {(_by_ono.get(_o, ''), _o) for _o in _cancel}
                alloc['rows'] = [r for r in alloc.get('rows', [])
                                 if (r.get('username'), r.get('order_no')) not in _unmatch_keys]
                _st = st.session_state.get('rs_sticky') or {}
                _dk = str(d_day)
                if _st.get(_dk):
                    _st[_dk] = [r for r in _st[_dk]
                                if (r.get('username'), r.get('order_no')) not in _unmatch_keys]
                    st.session_state['rs_sticky'] = _st
                alloc['user_summary'] = _summarize(alloc['rows'])
                st.session_state['rs_alloc'] = alloc
                st.session_state['_rs_onl_open'] = True
                st.success(f"↩️ {_cnt}건 지정을 취소했습니다 — "
                           "**미리보기를 다시 눌러** 매장 영수증 매칭을 새로 하세요.")
                st.rerun()
            st.divider()



@st.fragment
def _render_online_pick_panel(alloc, dmap, d_day, USERNAME):
    """🛒 코스트코 온라인몰 직배송 지정 — **미발송 주문**에서 고른다.

    왜 발송건이 아니라 미발송 주문인가:
      온라인몰 건은 코스트코가 고객에게 직접 보낸다. 관리자가 보내지 않으므로
      택배사 발송 파일에 없고, 발송 기록에도 잡히지 않는다. 즉 **발송건 중에
      온라인몰 건은 있을 수 없다.** 그날 주문에는 있는데 발송되지 않은 채로
      남아 있는 것이 온라인몰 건이다.

      전에는 '영수증에 없는 발송건'에서 온라인몰을 고르게 했는데, 그건 매장에서
      산 물건을 온라인몰로 잘못 분류하기 딱 좋은 구조였다(단가가 온라인가로
      바뀌고 택배비까지 빠진다).

    지정하면 물건값이 청구되고, 택배비·포장비는 붙지 않는다.
    """
    _users = sorted({str(c.get('username') or '') for c in (_rs.dispatch_coverage(str(d_day)) or [])
                     if c.get('orders')}) if True else []
    _cand = []
    for _u in _users:
        try:
            for _o in (_rs.undispatched_orders(_u, str(d_day)) or []):
                _o = dict(_o)
                _o['username'] = _u
                _cand.append(_o)
        except Exception:
            continue
    try:
        _marked = _op.get_by_date(str(d_day)) or []
    except Exception:
        _marked = []
    _done = {(str(m.get('username') or ''), str(m.get('order_no') or '')) for m in _marked}
    _cand = [c for c in _cand
             if (str(c.get('username') or ''), str(c.get('order_no') or '')) not in _done]
    if not _cand:
        return

    with st.expander(f"🛒 코스트코 온라인몰 직배송 지정 — 미발송 주문 {len(_cand)}건에서 고르기",
                     expanded=False):
        st.caption(
            "코스트코 온라인몰에서 주문해 **코스트코가 고객에게 직접 보낸 건**을 "
            "여기서 고릅니다. 관리자가 보내지 않으므로 발송 기록에 없고, 그날 주문에 "
            "미발송으로 남아 있습니다. 지정하면 **물건값이 청구되고 택배비·포장비는 "
            "붙지 않습니다.**")
        _q = st.text_input("🔎 상품명·수취인·주문번호 검색", key=f"rs_onl_q_{d_day}",
                           placeholder="예: 그릭요거트 / 김혜영 / 2026090133")
        _qs = str(_q or '').strip().lower()
        _view = [c for c in _cand if not _qs or any(
            _qs in str(c.get(_k) or '').lower()
            for _k in ('product_name', 'recipient', 'order_no'))]
        if not _view:
            st.caption("검색 결과가 없습니다.")
            return

        # 온라인가 기본값 — 매장가를 쓰면 안 된다(온라인가가 7~17% 비싸다).
        try:
            _sug = {str(c.get('order_no') or ''): c
                    for c in (suggest_online_candidates(_view) or [])}
        except Exception:
            _sug = {}
        _rows = [{
            '지정': False,
            '판매자': dmap.get(str(c.get('username') or ''), str(c.get('username') or '')),
            '주문번호': str(c.get('order_no') or ''),
            '수취인': str(c.get('recipient') or ''),
            '상품명': str(c.get('product_name') or '')[:38],
            '수량': int(c.get('qty') or 1),
            '단가(온라인)': int((_sug.get(str(c.get('order_no') or '')) or {})
                            .get('online_price') or 0),
            '참고·매장가': int((_sug.get(str(c.get('order_no') or '')) or {})
                           .get('store_price') or 0),
            '메모': '',
        } for c in _view]
        _ed = st.data_editor(
            pd.DataFrame(_rows), use_container_width=True, hide_index=True,
            key=f"rs_onl_pick_{d_day}",
            disabled=['판매자', '주문번호', '수취인', '상품명', '참고·매장가'],
            column_config={
                '지정': st.column_config.CheckboxColumn(
                    '지정', help='코스트코 온라인몰에서 사서 코스트코가 직접 보낸 건'),
                '수량': st.column_config.NumberColumn('수량', format='%d',
                                                    min_value=1, step=1),
                '단가(온라인)': st.column_config.NumberColumn(
                    '단가(온라인)', format='%d', min_value=0, step=10,
                    help='코스트코 온라인몰 결제 단가. 공유DB 온라인가를 채워 뒀습니다 — '
                         '할인·쿠폰이 붙었다면 실제 결제액으로 고치세요.'),
                '참고·매장가': st.column_config.NumberColumn(
                    '참고·매장가', format='%d',
                    help='매장 가격입니다. 온라인몰은 보통 이보다 비쌉니다 — 참고용.'),
                '메모': st.column_config.TextColumn('메모'),
            })

        _recs = _ed.to_dict('records')
        _picks, _zero = [], 0
        for _i, _r in enumerate(_recs):
            if not _r.get('지정'):
                continue
            _up = _cell_int(_r.get('단가(온라인)'), 0)
            if _up <= 0:
                _zero += 1
                continue
            _c = _view[_i]
            _picks.append({
                'username': str(_c.get('username') or ''),
                'order_no': str(_c.get('order_no') or ''),
                'settle_date': str(d_day),
                'costco_no': str(_c.get('costco_no') or ''),
                'naver_no': str(_c.get('product_no') or ''),
                'product_name': str(_c.get('product_name') or ''),
                'recipient': str(_c.get('recipient') or ''),
                'qty': max(1, _cell_int(_r.get('수량'), 1)),
                'unit_price': _up, 'prev_cost': 0,
                'memo': str(_r.get('메모') or '').strip(),
            })
        if _zero:
            st.warning(f"⚠️ 지정했지만 **단가가 0원인 {_zero}건**은 제외됩니다 — "
                       "0원으로 청구하면 그만큼 그대로 손실입니다.")
        if _picks:
            st.markdown(f"**{len(_picks)}건 · 청구액 "
                        f"{fmt(sum(p['unit_price'] * p['qty'] for p in _picks))}원** — "
                        "택배비·포장비는 붙지 않습니다.")
        if st.button(f"🛒 {len(_picks)}건을 온라인몰 직배송으로 **청구 추가**",
                     key=f"rs_onl_pick_apply_{d_day}", type="primary",
                     disabled=not _picks, use_container_width=True):
            try:
                _saved = _op.mark(_picks, created_by=USERNAME)
            except Exception as _e:
                st.error(f"저장 실패: {_e}")
                _saved = 0
            if _saved:
                # 미발송 주문이라 unmatched_orders에 없다 → 인덱스 제거는 없다
                _merge_matches(alloc, build_online_rows(_picks, str(d_day)), [])
                st.session_state['_rs_onl_open'] = True
                st.success(f"✅ {_saved}건을 온라인몰 직배송으로 지정했습니다 — "
                           "물건값이 청구되고 택배비·포장비는 빠집니다.")
                st.rerun()


@st.fragment
def _render_unmatched_panel(alloc, dmap, d_day, USERNAME, receipt_items):
    """📋 영수증에 없는 발송건 — 한 곳에서 분류하고 처리한다.

    왜 하나로 합쳤나:
      전에는 '온라인몰 직배송 지정'과 '금액 직접 지정'이 각각 **미매칭 주문 전부**를
      후보로 띄웠다. 같은 건이 두 표에 나란히 뜨니 매장에서 산 건이 온라인몰 후보로
      먼저 보여 잘못 체크되기 쉬웠다. 온라인몰로 잘못 지정하면 단가가 온라인가
      (매장가보다 7~17% 비싸다)로 바뀌고 택배비까지 빠진다.

      영수증에 없다는 사실만으로는 그게 무엇인지 알 수 없다. 그러니 먼저 '매칭 안 됨'
      으로 묶어 두고, 관리자가 건별로 무엇이었는지 고르게 한다.

    처리 둘:
      📦 재고 출고 — 전에 사 둔 재고에서 나간 건. **누구 재고인지 고른다.**
                    남의 재고면 보유자 웃돈이 붙는다(재고 장부와 같은 규칙).
      ✍️ 금액 지정 — 내품수량이 달라 금액만 안 맞는 건, 누락분 재발송 등.

    온라인몰은 여기 없다. 코스트코가 직접 보낸 건이라 관리자는 발송하지 않고,
    따라서 발송건에 온라인몰 건은 있을 수 없다 — 그건 미발송 주문에서 고른다
    (_render_online_pick_panel).
    """
    _un = list(alloc.get('unmatched_orders') or [])
    if not _un:
        return
    # 실제로 보냈나 — 발송 기록(dispatch_log)에서 확인한다.
    #   '📦 일일주문 기준'(그날 발송 기록이 없으면 기본값)으로 돌리면 여기 오는 건
    #   **수집만 된 주문**이라 아직 안 보낸 것도 섞인다. 그런데 제목이 '발송건'이라
    #   안 보낸 주문을 보낸 걸로 알고 처리할 뻔했다(12/1).
    _disp_at = {}
    try:
        from db_core import get_user_db as _gud
        _by_u = {}
        for _o in _un:
            _by_u.setdefault(str(_o.get('username') or ''), set()).add(
                str(_o.get('base_order_no') or _o.get('order_no') or ''))
        for _u9, _onos9 in _by_u.items():
            _onos9 = [o for o in _onos9 if o]
            if not _u9 or not _onos9:
                continue
            _c9 = _gud(_u9)
            try:
                for _i in range(0, len(_onos9), 400):
                    _ch = _onos9[_i:_i + 400]
                    for _r9 in _c9.execute(
                            "SELECT order_no, MIN(substr(dispatched_at,1,10)) AS d FROM dispatch_log "
                            "WHERE order_no IN (%s) GROUP BY order_no" % ','.join('?' * len(_ch)), _ch):
                        _disp_at[(_u9, str(_r9[0]))] = str(_r9[1] or '')
            finally:
                _c9.close()
        _disp_ok = True
    except Exception:
        _disp_ok = False
    _n_nodisp = (sum(1 for _o in _un if not _o.get('extra')
                     and (str(_o.get('username') or ''), str(_o.get('order_no') or ''))
                     not in _disp_at) if _disp_ok else 0)
    _ttl = (f"📋 영수증에 없는 주문 {len(_un)}건 — 그중 **발송 기록 없음 {_n_nodisp}건**"
            if _n_nodisp else f"📋 영수증에 없는 발송건 {len(_un)}건 — 무엇이었는지 고르세요")
    with st.expander(_ttl, expanded=True):
        if _n_nodisp:
            st.warning(f"⚠️ **{_n_nodisp}건은 발송 기록이 없습니다** (발송일 칸 '❌ 미발송'). "
                       "정산 기준이 **📦 일일주문 기준**이면 그날 **수집한 주문**을 맞추므로 "
                       "아직 안 보낸 주문도 여기 뜹니다. **안 보낸 건은 처리하지 말고 그대로 "
                       "두세요** — 청구되지 않고, 실제로 보낸 날 다시 정산됩니다. "
                       "그날 발송한 것만 맞추려면 위 정산 기준을 **🚚 발송건 기준**으로 바꾸세요.")
        st.caption("그날 영수증에서 상품을 못 찾은 건입니다. 실제 발송한 건은 "
                   "**그대로 두면 청구에서 빠집니다.** 건별로 처리를 고르세요.")
        # 재고 현황 — 상품별로 누가 몇 개 갖고 있나.
        try:
            import db_inventory as _inv
            _stock_rows = _inv.get_stock_summary() or []
            _surch = int(_inv.get_cross_surcharge() or 0)
        except Exception:
            _stock_rows, _surch = [], 0
        _stock = {}
        for _sr in _stock_rows:
            _pn = _n(_sr.get('product_no'))
            if not _pn:
                continue
            _stock.setdefault(_pn, {})[str(_sr.get('owner') or '')] = {
                'qty': int(_sr.get('qty_left') or 0),
                'cost': int(_sr.get('unit_cost') or 0),
                'list': int(_sr.get('list_price') or 0)}
        # 이름 찾기 후보는 **다 쓴 입고분까지** 본다. 같은 상품이 입고마다 다른 이름
        #   ('JN 남성양말 7PR' / 'JACK NICKLAUS 남성 정장양말7족')으로 들어와, 남은
        #   입고분 이름만 보면 못 찾았다(김혜림 양말 — 재고 8개인데 '없음').
        _stock_names = [{'_pn': _pn, 'name': (_sr.get('product_name') or '')}
                        for _sr in _stock_rows
                        for _pn in [_n(_sr.get('product_no'))] if _pn]
        try:
            _lc = _inv._conn()
            _stock_names += [{'_pn': _n(r['product_no']), 'name': str(r['product_name'] or ''),
                              'owner': str(r['owner'] or '')}
                             for r in _lc.execute(
                                 "SELECT DISTINCT product_no, product_name, owner FROM inventory_lots "
                                 "WHERE status='ACTIVE' AND TRIM(COALESCE(product_no,''))<>''")]
            _lc.close()
        except Exception:
            pass
        _seen_pn = set()
        _stock_cands = []
        for _c2 in _stock_names:
            if (_c2['_pn'], _c2['name']) not in _seen_pn:
                _seen_pn.add((_c2['_pn'], _c2['name']))
                _stock_cands.append(_c2)

        def _find_stock_pn(order):
            """이 주문이 쓸 재고의 상품번호. 번호가 없으면 상품명으로 찾는다.
            판매자 **본인이 넣은 입고분 이름**을 먼저 본다 — 자기 물건을 보냈을 가능성이 크다."""
            _c3 = _n(order.get('costco_no'))
            if _c3 and _c3 in _stock:
                return _c3
            _nm3 = str(order.get('product_name') or '')
            _me3 = str(order.get('username') or '')
            for _pool3 in ([c for c in _stock_cands if c.get('owner') == _me3], _stock_cands):
                if not _pool3:
                    continue
                try:
                    _b, _ = _rs.best_name_match(_nm3, _pool3)
                except Exception:
                    _b = None
                if _b:
                    return _b['_pn']
            return _c3

        def _owner_pn(order, owner):
            """고른 보유자의 재고 중 이 주문 상품명과 맞는 것의 상품번호.
            주문 번호(다른 상품번호·빈칸)로는 그 사람 재고가 안 보일 때 쓴다 — 못 찾으면
            '장부에 재고 없음'으로 빌려 출고(BORROW 재고 새로 등록)돼 실제 재고가 안 줄었다
            (12/11 김미진·김미영 그릭요거트 8건 → 정의정 재고 그대로)."""
            _pool = [c for c in _stock_cands
                     if ((_stock.get(c['_pn']) or {}).get(owner) or {}).get('qty', 0) > 0]
            if not owner or not _pool:
                return ''
            try:
                _b, _ = _rs.best_name_match(str(order.get('product_name') or ''), _pool)
            except Exception:
                _b = None
            return _b['_pn'] if _b else ''

        def _auto_owner(cno, me):
            """자동 보유자 — 판매자 본인 재고가 있으면 본인, 없으면 가장 많이 가진 사람."""
            _h = _stock.get(cno) or {}
            if (_h.get(me) or {}).get('qty', 0) > 0:
                return me
            return max(_h, key=lambda k: _h[k]['qty']) if _h else ''

        def _auto_amount(order, cno, owner, qty):
            """재고 출고 자동 금액 — 본인 재고: 아직 안 낸 몫만(낸 재고는 0원),
            남의 재고: 할인가로 산 것이면 +1,000원, 정상가면 산 값."""
            _v = (_stock.get(cno) or {}).get(owner) or {}
            _c = int(_v.get('cost') or 0)
            if not owner or not _c:
                return 0
            if owner == str(order.get('username') or ''):
                try:
                    return int(_inv.own_unpaid_units(owner, cno, qty, order_no=str(
                        order.get('order_no') or '')).get('unpaid_amount') or 0)
                except Exception:
                    return _c * qty
            return (_c + _inv.cross_surcharge_for(_c, _v.get('list'))) * qty

        _owners = sorted({o for v in _stock.values() for o in v})
        if not _owners:
            st.info("ℹ️ 재고 원장이 비어 있어 **재고 보유자·구입가를 자동으로 채울 수 "
                    "없습니다.** 📦 재고 출고로 처리하려면 **금액 칸에 직접 적으세요** "
                    "— 원장에 없어도 그 금액으로 청구됩니다.")
        _OWN_AUTO = '(자동: 재고 많은 사람)'
        # 재고 장부에 없는 사람도 고른다 — 장부에 안 올린 물건을 빌려 보낸 경우다.
        # 그 사람을 고르고 금액을 적으면 정산 요청 때 '타인 재고 판매 정산'(재고 관리 ›
        # 정산 장부)에 그 사람에게 줄 돈으로 올라간다(db_inventory.record_loan_sale).
        try:
            _all_u = [u['username'] for u in get_all_users()
                      if (u.get('status') or 'active') == 'active']
        except Exception:
            _all_u = []
        _others = sorted([u for u in _all_u if u not in _owners],
                         key=lambda u: dmap.get(u, u))
        _own_opts = ([_OWN_AUTO] + [_name_id(dmap, o) for o in _owners]
                     + [_name_id(dmap, o) + ' · 장부에 재고 없음' for o in _others])
        _own_l2u = {_name_id(dmap, o): o for o in _owners}
        _own_l2u.update({_name_id(dmap, o) + ' · 장부에 재고 없음': o for o in _others})

        _price_by = {}
        for _it in (receipt_items or []):
            _c = _n(_it.get('상품번호'))
            if _c:
                try:
                    _price_by[_c] = int(float(_it.get('단가') or 0))
                except (TypeError, ValueError):
                    pass
        _NONE, _STK, _AMT = '— 미처리 —', '📦 재고 출고', '✍️ 금액 지정'
        _SKIP = '🚫 청구 안 함'
        _LINK = '🔗 후보로 연결'
        # 같은 물건 후보 — 그날 영수증에 남은(배정 안 된) 품목 중 이름이 비슷한 것.
        #   영문·한글 표기가 달라 자동으로 못 붙은 경우가 있다(GUYLIAN↔길리안,
        #   아비노↔Aveeno). 자동으로 붙이지 않고 사람이 보고 고르게 한다 —
        #   브랜드만 같고 다른 상품(템테이션 vs 씨쉘)일 수 있어서다.
        from services import name_score as _nsc
        _left_r = [(_n(x.get('상품번호')), str(x.get('상품명') or ''))
                   for x in (alloc.get('unmatched_receipt') or []) if _n(x.get('상품번호'))]

        def _cand(order):
            _best = (0.0, '', '')
            for _c9, _nm9 in _left_r:
                try:
                    _sc9 = _nsc(str(order.get('product_name') or ''), _nm9)[0]
                except Exception:
                    _sc9 = 0.0
                if _sc9 > _best[0]:
                    _best = (_sc9, _c9, _nm9)
            return _best if _best[0] >= 0.3 else (0.0, '', '')
        _cands = [_cand(_o) for _o in _un]
        _n_carry = sum(1 for o in _un if o.get('carried_from'))
        if _n_carry:
            st.info(f"📌 **이전 날짜에 발송됐는데 아직 정산 안 된 {_n_carry}건**이 함께 있습니다 "
                    "(발송일 칸에 날짜 표시). 여기서 처리하면 **오늘 정산**으로 청구됩니다. "
                    "취소·무상 재발송처럼 청구할 게 아니면 **🚫 청구 안 함**으로 정리하세요 — "
                    "다시 뜨지 않습니다.")
        _n_extra = sum(1 for o in _un if o.get('extra'))
        if _n_extra:
            st.info(f"🔁 **추가 배송 {_n_extra}건** — 이미 다른 날 보내고 정산까지 끝난 주문번호로 "
                    "오늘 또 나간 상자입니다(합배송으로 나중에 보낸 상품 등). 주문번호 뒤에 '~날짜'를 "
                    "붙여 원래 주문과 따로 청구합니다. **실제로 나간 상품이 상품명과 다르면 "
                    "'재고 상품번호'를 고치고**(예: 블루베리 주문에 그릭요거트 → 599369) 보유자를 고르세요. "
                    "청구할 게 아니면 🚫 청구 안 함.")
        # 같은 처리를 여러 건에 — 처리 방식 고르고 체크하고 한 번에 (12/18 더블루샾 24건)
        _UB_OWN = '📦 판매자 본인 재고에서 나감 (이미 낸 재고는 0원)'
        _UB_AUTO = '📦 재고 출고 (자동: 재고 많은 사람)'
        _ub1, _ub2 = st.columns([2, 1.3])
        _ub_how = _ub1.selectbox("① 일괄 처리 방식 → ② 표 맨 앞 '선택' 칸 체크 → ③ 아래 적용 버튼",
                                 [_UB_OWN, _UB_AUTO, _SKIP], key=f"rs_um_bulk_h_{d_day}")
        _ub2.write("")
        _ub_all = _ub2.checkbox(f"☑️ {len(_un)}건 모두 체크", key=f"rs_um_all_{d_day}")
        _rows, _pn_of = [], []
        for _o in _un:
            _cno = _find_stock_pn(_o)
            _pn_of.append(_cno)
            _have = _stock.get(_cno) or {}
            _rows.append({
                '선택': bool(_ub_all),
                '처리': (_STK if (st.session_state.get('rs_um_pre') or {}).get(
                    (_o.get('username'), _o.get('order_no'))) == 'stock' else _NONE),
                '판매자': dmap.get(str(_o.get('username') or ''),
                                str(_o.get('username') or '')),
                '발송일': ('🔁 추가(처음 ' + str(_o.get('first_dispatch') or '')[5:] + ')'
                         if _o.get('extra') else
                         '📌 ' + str(_o.get('carried_from'))[5:]
                         if _o.get('carried_from') else
                         (str(_disp_at.get((str(_o.get('username') or ''),
                                            str(_o.get('order_no') or '')), ''))[5:]
                          or ('❌ 미발송' if _disp_ok else ''))),
                '주문번호': str(_o.get('order_no') or ''),
                '수취인': str(_o.get('recipient') or ''),
                '상품명': str(_o.get('product_name') or '')[:38],
                '수량': int(_o.get('qty') or 1),
                '금액': 0,
                '자동 금액': _auto_amount(_o, _cno, _auto_owner(_cno, str(_o.get('username') or '')),
                                       int(_o.get('qty') or 1)),
                '재고 보유자': _OWN_AUTO,
                '재고 상품번호': _cno,
                '재고 현황': (" · ".join(
                    f"{dmap.get(_ow, _ow)} {_v['qty']}"
                    for _ow, _v in sorted(_have.items(), key=lambda kv: -kv[1]['qty']))
                    or '없음'),
                '참고·영수증가': _price_by.get(_n(_o.get('costco_no')), 0),
                '같은 물건 후보': ((f"{_cands[len(_rows)][2][:16]} "
                                   f"{_price_by.get(_cands[len(_rows)][1], 0):,}원")
                                  if _cands[len(_rows)][1] else ''),
                '메모': '',
            })
        _ed = st.data_editor(
            pd.DataFrame(_rows), use_container_width=True, hide_index=True,
            key=f"rs_um2_ed_{d_day}_{int(_ub_all)}",
            disabled=['판매자', '발송일', '주문번호', '수취인', '상품명', '재고 현황',
                      '참고·영수증가', '같은 물건 후보', '자동 금액'],
            column_config={
                '선택': st.column_config.CheckboxColumn('선택', help='일괄 처리할 건을 체크'),
                '처리': st.column_config.SelectboxColumn(
                    '처리', options=[_NONE, _LINK, _STK, _AMT, _SKIP], required=True,
                    help='이 발송건이 무엇이었는지 고르세요 — 코스트코가 직접 보낸 '
                         '온라인몰 건은 발송 기록에 없으므로 여기 나오지 않습니다'),
                '수량': st.column_config.NumberColumn('수량', format='%d',
                                                    min_value=1, step=1),
                '자동 금액': st.column_config.NumberColumn(
                    '자동 금액', format='%d',
                    help='📦 재고 출고를 고르고 금액을 0으로 두면 이 값으로 청구합니다. '
                         '본인 재고: 아직 안 낸 몫(이미 낸 재고는 0원) · 남의 재고: 할인가로 '
                         '산 재고면 할인가+1,000원, 정상가로 산 재고면 산 값'),
                '금액': st.column_config.NumberColumn(
                    '금액', format='%d', min_value=0, step=100,
                    help='0으로 두면 재고 출고는 그 재고의 구입가(남의 재고면 웃돈 '
                         '포함)로 자동으로 채웁니다. 금액 지정은 직접 적어야 합니다.'),
                '재고 보유자': st.column_config.SelectboxColumn(
                    '재고 보유자', options=_own_opts,
                    help='📦 재고 출고일 때만 씁니다. 남의 재고를 빌려 보냈으면 '
                         '그 사람을 고르세요 — 할인가로 산 재고면 +1,000원, 정상가면 산 값입니다. '
                         "'장부에 재고 없음'인 사람을 고르면 **금액을 직접 적어야** "
                         '하고, 그 금액이 재고 관리 › 정산 장부에 그 사람에게 줄 돈으로 '
                         '올라갑니다.'),
                '참고·영수증가': st.column_config.NumberColumn('참고·영수증가',
                                                        format='%d'),
                '재고 상품번호': st.column_config.TextColumn(
                    '재고 상품번호',
                    help='📦 재고 출고 때 빠질 재고의 코스트코 번호. 주문 상품과 다른 물건이 '
                         '나갔으면 여기서 고치세요(재고 현황·자동 금액은 처리할 때 이 번호로 '
                         '다시 계산합니다).'),
                '메모': st.column_config.TextColumn('메모'),
            })

        _recs = _ed.to_dict('records')
        # 체크한 건(처리 칸을 따로 안 고른 것)에 일괄 처리 방식을 넣는다
        _ub_sel = [i for i, r in enumerate(_recs)
                   if r.get('선택') and str(r.get('처리') or _NONE) == _NONE and i < len(_un)]
        _ub_go = st.button(
            (f"✔ ③ 체크한 {len(_ub_sel)}건을 「{_ub_how}」로 한 번에 처리해서 청구에 넣기"
             if _ub_sel else "✔ ③ 표에서 '선택' 칸을 체크하면 한 번에 처리됩니다"),
            key=f"rs_um_bulk_go_{d_day}", type="primary", disabled=not _ub_sel,
            use_container_width=True)
        if _ub_go:
            for _i in _ub_sel:
                _r = _recs[_i]
                _me0 = str(_un[_i].get('username') or '')
                if _ub_how == _SKIP:
                    _r['처리'] = _SKIP
                    continue
                _r['처리'] = _STK
                if _ub_how == _UB_OWN:
                    if _me0 in _owners:
                        _r['재고 보유자'] = _name_id(dmap, _me0)
                    elif _me0 in _others:
                        _r['재고 보유자'] = _name_id(dmap, _me0) + ' · 장부에 재고 없음'
        _rows_new, _row_idx, _zero, _no_ledger = [], [], 0, []
        _skip_keys = []
        for _i, _r in enumerate(_recs):
            _how = str(_r.get('처리') or _NONE)
            if _how == _NONE:
                continue
            if _how == _SKIP:
                _skip_keys.append((str(_un[_i].get('username') or ''),
                                   str(_un[_i].get('order_no') or '')))
                continue
            if _how == _LINK:
                _cc = _cands[_i][1] if _i < len(_cands) else ''
                if not _cc or not _price_by.get(_cc):
                    _zero += 1
                    continue
                _o9 = dict(_un[_i])
                _o9['qty'] = max(1, _cell_int(_r.get('수량'), 1))
                _lr = _rs.build_manual_rows([{'order': _o9, 'costco_no': _cc,
                                              'unit_price': _price_by[_cc], 'via': 'name'}])[0]
                _lr['memo'] = str(_r.get('메모') or '').strip() or f"후보 연결 · {_cands[_i][2]}"
                _lr['confirmed'] = True
                _row_idx.append(_i)
                _rows_new.append(_lr)
                continue
            _o = dict(_un[_i])
            _qty = max(1, _cell_int(_r.get('수량'), 1))
            _o['qty'] = _qty
            _cno = (_n(_r.get('재고 상품번호'))
                    or (_pn_of[_i] if _i < len(_pn_of) else _n(_o.get('costco_no'))))
            _amt = _cell_int(_r.get('금액'), 0)
            _memo = str(_r.get('메모') or '').strip()
            _me = str(_o.get('username') or '')

            if _how == _STK:
                _own = _own_l2u.get(str(_r.get('재고 보유자') or ''), '')
                _have = _stock.get(_cno) or {}
                if not _own:
                    _own = _auto_owner(_cno, _me)
                if (_own and _own not in _have and _n(_r.get('재고 상품번호'))
                        in ('', _n(_pn_of[_i] if _i < len(_pn_of) else ''))):
                    _alt = _owner_pn(_o, _own)
                    if _alt:
                        _cno, _have = _alt, (_stock.get(_alt) or {})
                _cost = int((_have.get(_own) or {}).get('cost') or 0)
                _cross = bool(_own and _own != _me)
                _in_ledger = bool(_own and _own in _have)
                _cost_basis = 0
                _own_paid = False
                if not _amt:
                    if _own and not _cross:
                        # 본인 재고를 본인 주문으로 — 이미 낸 재고(결제됨)는 다시 청구하지
                        # 않는다. 예전 방식으로 들어온 미결제 재고만 구입가로 청구한다.
                        try:
                            _ou = _inv.own_unpaid_units(_own, _cno, _qty,
                                                        order_no=str(_o.get('order_no') or ''))
                        except Exception:
                            _ou = {'unpaid_units': _qty, 'unpaid_amount': _cost * _qty,
                                   'paid_units': 0}
                        _amt = int(_ou.get('unpaid_amount') or 0)
                        _cost_basis = _cost * _qty
                        _own_paid = int(_ou.get('paid_units') or 0) > 0
                    elif _in_ledger or not _own:
                        _amt = _auto_amount(_o, _cno, _own, _qty) if _own else 0
                    else:
                        # 장부에 그 사람 재고가 없다 — 자동으로 채울 구입가가 없다.
                        # 웃돈만 청구되지 않게 0으로 두고 금액을 적게 한다.
                        _amt = 0
                # 본인 재고인데 장부에 없다 — 이미 자기 돈으로 산 물건으로 보고 0원으로 남긴다.
                #   전에는 0원이라 저장이 막혀 '금액을 적으라'는 안내대로 구입가를 적었고,
                #   그대로 본인에게 청구됐다(Jini Park 이디야 커피믹스 38,990원).
                _own_free = bool(_own and not _cross and not _in_ledger and _amt <= 0)
                if _amt <= 0 and not _own_paid and not _own_free:
                    _zero += 1
                    continue
                # 장부에 없는 남의 물건을 빌려 보냄 — 정산 장부에 그 사람 몫으로 올린다
                _loan = bool(_cross and not _in_ledger and _amt > 0)
                if not _memo and _loan:
                    _memo = (f"빌린 재고 · {_name_id(dmap, _own)} 재고로 등록 후 출고 — "
                             f"{dmap.get(_own, _own)} 예치금 {_amt:,}원 적립")
                if not _memo:
                    _memo = ('재고 출고'
                             + (f" · {dmap.get(_own, _own)} 재고" if _own else "")
                             + ((lambda _x: f" · 할인 재고 +{_x:,}원" if _x else " · 정상가 재고")(
                                 _inv.cross_surcharge_for(_cost, ((_have.get(_own) or {}).get('list'))))
                                if _cross else "")
                             + (" · 본인 재고(결제됨) — 청구 없음" if _own_paid and not _amt
                                else (" · 본인 재고 일부 결제됨" if _own_paid else ""))
                             + (" · 본인 재고(장부에 없음) — 청구 없음" if _own_free else ""))
                _via = 'stock'
                # 장부에 그 보유자 재고가 있으면 정산 확정 때 거기서 실제로 뺀다
                # (재고가 '정산 청구'와 '재고 장부' 둘로 갈라지지 않게)
                # 발송 때 이미 그 재고에서 빠져 남은 수량이 0이어도(장부 요약에 안 보여도)
                # 본인 결제됨 재고였으면 그 보유자로 기록한다 — 0원 행이 원장에 남아야 한다
                _stk_owner = _own if (_own and (_own in _have or _own_paid or _own_free)) else ''
                if not _stk_owner and not _loan:
                    _no_ledger.append(str(_o.get('product_name') or '')[:20])
            else:
                if _amt <= 0:
                    _zero += 1
                    continue
                _via = 'manual'
                _stk_owner = ''
                _cost_basis = 0
                _loan = False

            _row_idx.append(_i)
            _rows_new.append({
                'username': _me, 'order_no': _o.get('order_no', ''),
                'order_date': _o.get('order_date', '') or str(d_day),
                # 재고 출고는 장부에서 찾은 그 재고의 번호로 — 상품명으로 찾은 경우
                # 주문에 번호가 없어 차감할 상품을 특정하지 못했다
                #   장부에 없는 보유자를 골라도 찾아 둔 번호는 남긴다 — 버리면 번호 없이
                #   저장되고, 빌린 재고도 'BORROW-주문번호'로 등록됐다.
                'costco_no': (str(_cno or '') if _stk_owner
                              else (str(_cno or '') or str(_o.get('costco_no') or ''))
                              if _via == 'stock' else str(_o.get('costco_no') or '')),
                'naver_no': _o.get('naver_no', ''),
                'product_name': _o.get('product_name', ''),
                'qty': _qty,
                # 단가가 아니라 '이 주문에 청구할 총액'이다 — 수량으로 다시 곱하면
                # 사람이 정한 금액이 어긋난다.
                'unit_price': _amt, 'amount': _amt,
                'prev_cost': int(_o.get('prev_cost') or 0),
                'via': _via, 'split_qty': 1, 'pack': 1, 'memo': _memo,
                'stock_owner': _stk_owner,
                # 장부에 없던 남의 물건을 빌려 보낸 건 — 정산 요청 때 정산 장부에 올린다
                'loan_owner': (_own if _loan else ''),
                # 본인 재고(결제됨) 출고는 청구 0원이어도 주문 구입가는 재고 구입가다
                'cost_basis': _cost_basis})

        if _zero:
            st.warning(f"⚠️ 금액이 0원인 {_zero}건은 저장되지 않습니다 — 0원으로 "
                       "청구하면 그만큼 그대로 손실입니다. **금액 칸에 직접 적으세요.** "
                       "재고 현황이 '없음'이면 자동으로 채울 값이 없습니다 "
                       "(재고 원장에 없어도 적은 금액으로 청구됩니다).")
        _tot_n = len(_rows_new)
        if _tot_n:
            st.markdown(f"**{_tot_n}건 · 청구액 "
                        f"{fmt(sum(r['amount'] for r in _rows_new))}원**")
            _n_led = sum(1 for r in _rows_new if r.get('stock_owner'))
            _n_bor = sum(1 for r in _rows_new if _sc.is_borrow_row(r))
            if _n_bor:
                st.caption(f"🤝 {_n_bor}건은 **남의 재고를 빌려 보낸 건**입니다 — 버튼을 누르는 "
                           "즉시 빌려준 사람 재고에서 빠지고, 판매자 청구서에 들어가고, "
                           "빌려준 사람 예치금에 같은 금액이 적립됩니다(정산 요청을 기다리지 "
                           "않음). 장부에 없던 물건이면 빌려준 사람 재고로 먼저 등록합니다. "
                           "아래 매칭 수정에서 끊으면 셋 다 되돌아갑니다.")
            if _n_led - _n_bor > 0:
                st.caption(f"📦 본인 재고 {_n_led - _n_bor}건은 **정산 요청 때** 재고 장부에서 "
                           "차감됩니다.")
        if _no_ledger:
            st.warning("⚠️ 재고 장부에 그 보유자 재고가 없어 **청구만 되고 재고는 차감되지 "
                       "않는** 재고 출고: " + " · ".join(_no_ledger[:6])
                       + " — 보유자를 재고 현황에 있는 사람으로 고르거나, 먼저 그 사람 "
                         "재고로 입고하세요.")
        if _skip_keys:
            st.caption(f"🚫 {len(_skip_keys)}건은 **청구 안 함**으로 정리합니다 — 다음부터 "
                       "이월 목록에 뜨지 않습니다.")
        if _ub_go or st.button(f"✅ {_tot_n}건 처리해서 청구에 넣기"
                     + (f" · 🚫 {len(_skip_keys)}건 정리" if _skip_keys else ""),
                     key=f"rs_um2_apply_{d_day}", type="primary",
                     disabled=not (_tot_n or _skip_keys), use_container_width=True):
            _done = 0
            if _skip_keys:
                _rs.dismiss_carry(_skip_keys, note=f'{d_day} 영수증 정산에서 청구 안 함')
                _sk = set(_skip_keys)
                alloc['unmatched_orders'] = [
                    o for o in alloc.get('unmatched_orders') or []
                    if (str(o.get('username') or ''), str(o.get('order_no') or '')) not in _sk]
                st.session_state['rs_alloc'] = alloc
            _bres = {}
            if _rows_new:
                try:
                    _bres = _sc.commit_borrow(str(d_day), _rows_new, by=USERNAME)
                except Exception as _be:
                    st.error(f"빌려 출고 처리 실패 — {str(_be)[:120]}")
                _merge_matches(alloc, _rows_new, _row_idx)
                _done += len(_rows_new)
            _bn = int(_bres.get('done') or 0)
            st.success(f"✅ {_done}건을 청구에 넣었습니다"
                       + (f" — 🤝 빌려 출고 {_bn}건은 청구·재고 차감·예치금 적립까지 끝났습니다"
                          if _bn else "")
                       + ". 나머지는 '정산 요청'을 눌러 저장하세요.")
            # st.rerun() 뒤에도 보이게 토스트로
            for _sh in (_bres.get('short') or []):
                st.toast(f"⚠️ {_sh['name']} — {_sh['owner']} 재고가 {_sh['short']}개 모자라 "
                         "그만큼은 차감하지 못했습니다(청구·적립은 됨).", icon="⚠️")
            if _bres.get('paid_blocked'):
                st.toast("⛔ 판매자 청구서가 이미 입금완료라 빌려 출고 안 함: "
                         + ", ".join(_bres['paid_blocked']), icon="⛔")
            st.rerun()


@st.fragment
def _render_overflow_panel(alloc, dmap, receipt_items, d_day,
                           settings=None, USERNAME=''):
    """⚠️ 영수증보다 많이 붙은 품목 — 수량이 안 맞는 지점을 짚는다.

    매칭은 코스트코 번호만 본다. 번호가 맞으면 영수증 수량을 넘겨도 계속 붙어서,
    그날 1개 산 물건에 주문 3개가 붙는 일이 생긴다(실측 9/1: 영수증 이디야 1개에
    주문 7개가 붙어 293,930원 청구). 넘친 분량은 그날 영수증으로 산 물건이 아니다.

    자동으로 끊지 않는 이유: 같은 상품을 재고로도 내보낸 날이 정상적으로 있다.
    자동으로 끊으면 그런 날 미매칭이 쏟아져 매번 손으로 되돌려야 한다. 사실만
    보여 주고, **넘친 분량을 어디로 보낼지는 사람이 정한다.**

    갈 곳은 둘뿐이다:
      📦 재고에서 나갔다  → 끊어서 아래 '영수증에 없는 발송건'에서 재고 출고로
      📅 아직 안 나갔다/다음날 산다 → 끊어서 이번 정산에서 빼고 다음 날 붙인다
    """
    try:
        _ov = _rs.receipt_overflow(receipt_items, alloc.get('rows') or [], day=str(d_day))
    except Exception as _e:
        st.caption(f"수량 대조 실패: {_e}")
        return
    if not _ov:
        return

    _tot = sum(int(o['amount_over']) for o in _ov)
    with st.expander(f"⚠️ 구입 수량이 모자란 품목 {len(_ov)}종 · "
                     f"모자란 값 {fmt(_tot)}원 — 확인하세요", expanded=True):
        st.caption("**주문보다 적게 샀습니다.** 예: 주문 4개인데 영수증엔 3개 — "
                   "모자란 1개는 그날 산 물건이 아닙니다. 그대로 정산하면 "
                   "**사지도 않은 물건값이 청구됩니다.**")
        st.markdown(
            "모자란 분량은 셋 중 하나입니다:\n\n"
            "- 📦 **재고에서 빌렸다** — 내 재고나 남의 재고에서 나갔다. "
            "끊어서 아래 **📦 재고 출고**로 처리하세요(남의 재고면 웃돈이 붙습니다).\n"
            "- 🛒 **덜 샀다(잘못 구입)** — 아직 안 나갔다. 끊어서 이번 청구에서 빼고, "
            "다음에 사서 보낸 날 그 날짜 정산에 붙이세요.\n"
            "- ✅ **재고로 내보낸 게 맞다** — 이미 재고에서 나간 것으로 처리했다면 "
            "끊지 말고 그대로 두세요.")
        st.dataframe(pd.DataFrame([{
            '상품명': str(o['name'])[:34],
            '코스트코번호': o['costco_no'],
            '영수증(팩)': o['qty_receipt'],
            '구입 수량': o['units_in'],
            '주문 수량': o['units_used'],
            '앞 회차 정산분': o.get('units_saved', 0),
            '모자람': o['units_over'],
            '모자란 금액': o['amount_over'],
        } for o in _ov]), use_container_width=True, hide_index=True,
            column_config={_k: st.column_config.NumberColumn(_k, format='%d')
                           for _k in ('영수증(팩)', '구입 수량', '주문 수량', '모자람',
                                      '모자란 금액')})
        st.caption("수량 단위는 **소분 단위**입니다(1팩을 N개로 나눠 파는 상품은 낱개 기준). "
                   "재고 출고·온라인몰로 처리한 건은 애초에 세지 않습니다. "
                   "**앞 회차 정산분** = 이 날짜 영수증으로 이미 정산해 둔 수량(배정 청구 포함) — "
                   "주문 수량에 들어 있지만 이미 확정돼 끊을 수 없으니, 모자란 만큼은 "
                   "이번 회차 주문에서 끊으세요.")

        # 왜 이 숫자가 나왔는지는 계산 규칙을 알아야 읽힌다. 규칙을 아는 도우미를
        # 그 자리에 둔다 — 화면에 떠 있는 값만 넘기므로 조회가 늘지 않는다.
        try:
            from pages_lib import _ask_ai
            _ask_ai.render(
                {'화면': '영수증 정산 — 구입 수량이 모자란 품목',
                 '정산일': str(d_day),
                 '모자란 품목': [{
                     '상품명': o['name'], '코스트코번호': o['costco_no'],
                     '영수증_팩': o['qty_receipt'], '소분수': o['split_qty'],
                     '구입_units': o['units_in'], '주문_units': o['units_used'],
                     '모자람_units': o['units_over'], '모자란_금액': o['amount_over'],
                     '붙은_배치': [{'판매자': str(r.get('username') or ''),
                                 '주문번호': str(r.get('order_no') or ''),
                                 '주문수량_qty': int(r.get('qty') or 1),
                                 '묶음배수_pack': int(r.get('pack') or 1),
                                 '소분수_split': int(r.get('split_qty') or 1),
                                 '금액': int(r.get('amount') or 0),
                                 '근거_via': str(r.get('via') or '')}
                                for r in o['orders']],
                 } for o in _ov]},
                key=f"rs_ov_{d_day}", settings=settings, username=USERNAME,
                hint="예: 주문은 1건인데 주문 수량이 왜 5개인가요?")
        except Exception as _e:
            st.caption(f"AI 질문 패널을 열지 못했습니다: {_e}")

        # 끊을 후보 — 나중에 붙은 행부터. 앞 행이 대개 그날 실제로 나간 건이다.
        _cand = []
        for o in _ov:
            for r in o['orders']:
                _cand.append((o, r))
        if not _cand:
            return
        st.markdown("**모자란 분량으로 지목된 배치 건** — 끊을 것을 고르세요")
        _lbl = [f"{dmap.get(str(r.get('username') or ''), r.get('username'))} · "
                f"{str(o['name'])[:22]} · {int(r.get('qty') or 1)}개 · "
                f"{fmt(int(r.get('amount') or 0))}원 · {r.get('order_no')}"
                for o, r in _cand]
        # 기본을 전체 선택으로 두면 안 된다. 지목된 행에는 **일부만 초과인 건**이
        # 섞여 있어(4개 중 1개만 모자란 주문) 통째로 끊으면 정상 구매분까지
        # 청구에서 빠진다. 무엇을 뺄지는 사람이 고른다.
        _sel = st.multiselect("끊을 배치 건", _lbl, default=[],
                              key=f"rs_ov_sel_{d_day}",
                              help="끊으면 미매칭으로 돌아가 아래 '영수증에 없는 발송건'에 "
                                   "나타납니다. 거기서 재고 출고로 처리하거나, 그대로 두고 "
                                   "다음 날 정산에서 붙이면 됩니다. "
                                   "한 주문이 통째로 빠지므로, 그 주문의 일부만 "
                                   "모자란 경우라면 끊지 말고 재고 출고로 처리하세요.")
        if _sel:
            _amt = sum(int(_cand[_lbl.index(x)][1].get('amount') or 0) for x in _sel)
            st.markdown(f"**{len(_sel)}건 · {fmt(_amt)}원**을 이번 청구에서 뺍니다.")
        else:
            st.caption("하나도 안 고르면 그대로 청구됩니다 — 재고로 내보낸 것이 "
                       "맞을 때만 그렇게 하세요.")
        if st.button(f"✂️ 선택한 {len(_sel)}건 매칭 끊기",
                     key=f"rs_ov_cut_{d_day}", type="primary", disabled=not _sel,
                     use_container_width=True):
            _keys = {(str(_cand[_lbl.index(x)][1].get('username') or ''),
                      str(_cand[_lbl.index(x)][1].get('order_no') or '')) for x in _sel}
            _n = _unmatch_rows(alloc, _keys, receipt_items)
            st.success(f"✂️ {_n}건을 끊었습니다 — 아래 **📋 영수증에 없는 발송건**에서 "
                       "**📦 재고 출고**(재고에서 빌린 경우)로 처리하세요. "
                       "덜 산 것이면 그대로 두면 이번 청구에서 빠지고, 나중에 사서 "
                       "보낸 날 그 날짜 정산에 붙이면 됩니다.")
            st.rerun()


@st.fragment
def _render_unmatch_panel(alloc, dmap, receipt_items):
    """잘못 붙은 매칭을 골라 끊는다.

    AI·이름 유사도 매칭은 틀릴 수 있다. 틀린 채로 전송하면 그 단가로 청구되고,
    learn_costco_mappings가 그 매핑을 '영수증 확인됨'으로 굳혀 다음부터 계속
    틀린다. 전송 전에 끊을 수 있어야 한다.
    """
    _rows = alloc.get('rows') or []
    if not _rows:
        return
    _via_lbl = _VIA_LABEL
    # 기계가 추측한 것부터 보여준다 — 사람이 고른 건 확인할 이유가 적다
    _risky = {'ai', 'name', 'shopping-name', 'stock'}
    _n_risky = sum(1 for r in _rows if str(r.get('via') or '') in _risky)
    with st.expander(f"✏️ 매칭 수정 — 고치기·끊기 "
                     f"(배치 {len(_rows)}건 · 추측으로 붙은 것 {_n_risky}건)",
                     expanded=False):
        _pm_msg = st.session_state.pop('_rs_pm_msg', None)
        if _pm_msg:
            st.success(_pm_msg)
        st.caption("**수량·묶음·코스트코번호·실단가·청구액을 고칠 수 있습니다.** "
                   "묶음 = 주문 1건이 쓴 영수증 팩 수(10개입 2팩을 한 건으로 보냈으면 2).")
        st.caption("코스트코번호를 "
                   "영수증 품목으로 바꾸면 그 품목의 실단가가 들어가고, 청구액은 "
                   "소분·묶음을 반영해 다시 계산됩니다(청구액을 직접 적으면 그 값이 우선). "
                   "주문 자체가 틀렸으면 **끊기** — 미매칭으로 돌아가 아래 "
                   "**🔗 수동 매칭**이나 **📋 영수증에 없는 발송건**에서 다시 넣습니다.")
        # 기본은 **전부 보기**다. 추측으로 붙은 것만 보여 주면, 번호로 붙었지만
        # 수량·금액이 틀린 건(영수증 1개짜리에 주문 7개가 붙는 식)이 기본 화면에서
        # 통째로 가려진다. 정작 고쳐야 할 건이 안 보이면 이 화면은 쓸모가 없다.
        _only = st.checkbox("추측으로 붙은 것만 보기 (AI·이름·재고)", value=False,
                            key="rs_um_only",
                            help=f"끄면 배치된 {len(_rows)}건 전부를 봅니다. "
                                 "번호로 붙은 건도 수량·금액이 틀릴 수 있습니다.")
        _view = [r for r in _rows if (not _only or str(r.get('via') or '') in _risky)]
        if not _view:
            st.caption("해당하는 행이 없습니다.")
            return
        _tbl = [{'끊기': False,
                 '사용자': dmap.get(r.get('username'), r.get('username')),
                 '상품명': str(r.get('product_name') or '')[:38],
                 '수량': int(r.get('qty') or 1),
                 '묶음': max(1, int(r.get('pack') or 1)),
                 '코스트코번호': str(r.get('costco_no') or ''),
                 '실단가': int(r.get('unit_price') or 0),
                 '청구액': int(r.get('amount') or 0),
                 '상품에 저장': False,
                 '근거': _via_lbl.get(str(r.get('via') or ''), r.get('via') or ''),
                 '_u': r.get('username'), '_o': r.get('order_no'),
                 '_via': str(r.get('via') or '')} for r in _view]
        _sig = hashlib.md5(
            "|".join(f"{t['_u']}:{t['_o']}:{t['청구액']}" for t in _tbl).encode()).hexdigest()[:8]
        # 코스트코번호는 그날 영수증 품목 중에서 고른다 — 아무 번호나 치면 영수증과
        # 대조(남은 수량·넘친 수량)가 깨진다. 지금 붙은 번호도 선택지에 남긴다.
        _rc_price, _rc_opts = {}, ['']
        for _it in (receipt_items or []):
            _c = _n(_it.get('상품번호'))
            if _c and _c not in _rc_price:
                _rc_price[_c] = int(float(_it.get('단가') or 0))
                _rc_opts.append(_c)
        for t in _tbl:
            if t['코스트코번호'] and t['코스트코번호'] not in _rc_opts:
                _rc_opts.append(t['코스트코번호'])
        _rc_name = {_n(_it.get('상품번호')): _n(_it.get('상품명')) for _it in (receipt_items or [])}
        _ed = st.data_editor(
            pd.DataFrame(_tbl).drop(columns=['_u', '_o', '_via']),
            use_container_width=True, hide_index=True, key=f"rs_um_ed_{_sig}",
            disabled=['사용자', '상품명', '근거'],
            column_config={
                '끊기': st.column_config.CheckboxColumn('끊기', help='체크한 행의 매칭을 해제합니다'),
                '수량': st.column_config.NumberColumn('수량', format='%d', min_value=1, step=1),
                '묶음': st.column_config.NumberColumn(
                    '묶음', format='%d', min_value=1, max_value=50, step=1,
                    help='주문 1건이 영수증 팩 몇 개를 썼나. 예: 10개입 김을 2팩 묶어 한 건으로 '
                         '보냈으면 2 — 청구액이 2팩으로 계산되고 영수증 남은 수량도 줄어듭니다'),
                '상품에 저장': st.column_config.CheckboxColumn(
                    '상품에 저장', help='체크하면 이 묶음 값을 그 사용자 상품DB에 저장해 '
                                     '다음 주문부터 자동으로 적용합니다'),
                '코스트코번호': st.column_config.SelectboxColumn(
                    '코스트코번호', options=_rc_opts,
                    help='그날 영수증 품목 중에서 고릅니다. 바꾸면 그 품목 실단가로 다시 계산'),
                '실단가': st.column_config.NumberColumn('실단가', format='%d', min_value=0,
                                                     step=100, help='팩(영수증 1줄) 단가'),
                '청구액': st.column_config.NumberColumn(
                    '청구액', format='%d', min_value=0, step=100,
                    help='직접 적으면 이 값으로 청구합니다. 비워 두면 단가로 다시 계산'),
            })
        _recs_e = _ed.to_dict('records')
        _picked = [_tbl[i] for i, rr in enumerate(_recs_e) if rr.get('끊기')]

        # ── 고친 행 반영 ──
        def _iv(v, d=0):
            """표 칸 → 정수. 비운 칸은 NaN으로 온다(int(NaN)은 예외)."""
            try:
                return d if (v is None or v != v) else int(v)
            except (TypeError, ValueError):
                return d

        _chg = []
        for i, rr in enumerate(_recs_e):
            t = _tbl[i]
            _q = max(1, _iv(rr.get('수량'), 1))
            _pk = max(1, min(50, _iv(rr.get('묶음'), 1)))
            _save_pm = bool(rr.get('상품에 저장'))
            _c = str(rr.get('코스트코번호') or '')
            _u = _iv(rr.get('실단가'))
            # 비운 칸(None·NaN)은 '다시 계산'이다 — 0으로 읽으면 0원 청구가 된다
            _a_raw = rr.get('청구액')
            _a = None if (_a_raw is None or _a_raw != _a_raw) else int(_a_raw)
            if ((_q, _pk, _c, _u, _a) != (t['수량'], t['묶음'], t['코스트코번호'],
                                           t['실단가'], t['청구액']) or _save_pm):
                _chg.append((t, _q, _c, _u, _a, _pk, _save_pm))
        if _chg:
            st.caption("고칠 행 — " + " · ".join(
                f"{t['사용자']} {t['상품명'][:14]}" for t, *_x in _chg[:6]))
        if st.button(f"💾 {len(_chg)}건 수정 반영", key="rs_um_edit", disabled=not _chg,
                     type="primary" if _chg else "secondary"):
            _by = {(r.get('username'), r.get('order_no')): r for r in _rows}
            _pm_saved = []
            for t, _q, _c, _u, _a, _pk, _save_pm in _chg:
                r = _by.get((t['_u'], t['_o']))
                if r is None:
                    continue
                # 번호만 바꿨으면 그 영수증 품목의 단가를 쓴다
                if _c != t['코스트코번호'] and _u == t['실단가'] and _c in _rc_price:
                    _u = _rc_price[_c]
                _split = max(1, int(r.get('split_qty') or 1))
                _pack = _pk
                _auto = (_u // _split) * _q * _pack
                # 청구액을 사람이 따로 고쳤으면 그 값, 아니면 다시 계산한 값
                _amt = _auto if (_a is None or _a == t['청구액']) else _a
                r.update({'qty': _q, 'costco_no': _c, 'unit_price': _u, 'amount': _amt,
                          'pack': _pack, '_edited': True,
                          'memo': (str(r.get('memo') or '') or '관리자 수정')})
                if _c and _c != t['코스트코번호'] and _rc_name.get(_c):
                    r['memo'] = f"관리자 수정 → {_rc_name[_c][:20]}"
                if _pack != t['묶음']:
                    r['memo'] = f"묶음 {_pack}팩/주문 (관리자 수정)"
                # 다음 주문부터 자동으로 — 그 사용자 상품DB의 묶음 배수(pack_multiplier)
                if _save_pm:
                    try:
                        from db import set_pack_multiplier
                        _pmap = _rs._naver_to_product_map(str(r.get('username') or ''))
                        _prod = (_pmap.get(_n(r.get('naver_no'))) or _pmap.get(_n(_c)))
                        if _prod and _prod.get('id'):
                            set_pack_multiplier(str(r.get('username') or ''), _prod['id'], _pack)
                            _pm_saved.append(f"{t['상품명'][:14]}={_pack}")
                    except Exception:
                        pass
            # 붙들어 둔다 — 미리보기를 다시 눌러도 고친 값이 이긴다
            _stk = st.session_state.get('rs_sticky') or {}
            _dk = str(st.session_state.get('rs_sticky_date') or '')
            _ks = {(t['_u'], t['_o']) for t, *_x in _chg}
            if _pm_saved:
                st.session_state['_rs_pm_msg'] = ("📦 상품DB 묶음 배수 저장 — " + ", ".join(_pm_saved)
                                                 + " (다음 주문부터 자동 적용)")
            _stk[_dk] = [x for x in (_stk.get(_dk) or [])
                         if (x.get('username'), x.get('order_no')) not in _ks]
            _stk[_dk] += [dict(_by[k]) for k in _ks if k in _by]
            st.session_state['rs_sticky'] = _stk
            alloc['user_summary'] = _summarize(alloc['rows'])
            st.session_state['rs_alloc'] = alloc
            st.toast(f"✏️ {len(_chg)}건 수정 — '정산 요청'을 눌러 저장하세요.", icon="✅")
            st.rerun()
        if _picked:
            st.caption("끊을 행 — " + " · ".join(
                f"{t['사용자']} {t['상품명'][:16]} {fmt(t['청구액'])}원" for t in _picked[:6]))
        _n_onl = sum(1 for t in _picked if str(t.get('_via') or '') == 'online')
        if _n_onl:
            st.caption(f"🛒 그중 **온라인몰 직배송 {_n_onl}건**은 원장에서도 지워집니다 "
                       "— 택배비 제외도 함께 풀립니다(매장 발송이었다는 뜻이므로 "
                       "그게 맞습니다).")
        if st.button(f"↩️ 선택한 {len(_picked)}건 매칭 끊기", key="rs_um_apply",
                     disabled=not _picked):
            _k = {(t['_u'], t['_o']) for t in _picked}
            _cnt = _unmatch_rows(alloc, _k, receipt_items)
            st.success(f"↩️ {_cnt}건을 끊었습니다 — 아래 **📋 영수증에 없는 발송건**에서 "
                       "재고 출고·금액 지정으로 청구에 넣으세요. 그대로 두면 "
                       "청구에서 빠집니다.")
            st.rerun()




@st.fragment
def _render_manual_match_panel(alloc, dmap, d_day, receipt_items):
    """🔗 수동 매칭 — 매칭 안 된 주문에 그날 영수증 품목을 사람이 직접 잇는다.

    자동매칭은 코스트코 번호·상품명 유사도·AI로만 잇는다. 번호가 없고 이름도 다르면
    (옵션 상품, 묶음 구성, 다른 표기) 끝내 못 붙어 '영수증에 없는 발송건'으로 떨어지고,
    거기서는 금액을 손으로 적는 수밖에 없었다 — 영수증 품목과 연결되지 않아 영수증
    잔량·재고 계산에서도 빠졌다. 여기서는 영수증 줄을 골라 **그 실단가로** 잇는다.
    """
    _un = list(alloc.get('unmatched_orders') or [])
    _items = [it for it in (receipt_items or []) if _n(it.get('상품번호'))]
    if not (_un and _items):
        return
    # 영수증 품목 선택지 — 이미 몇 건이 붙었는지 함께 보여 이중 사용을 알아보게 한다
    _used = {}
    for r in alloc.get('rows') or []:
        _c = _n(r.get('costco_no'))
        if _c and str(r.get('via') or '') != 'online':
            _used[_c] = _used.get(_c, 0) + 1
    _opt, _meta, _seen = ['— 선택 —'], {}, set()
    for it in _items:
        _c = _n(it.get('상품번호'))
        if _c in _seen:
            continue
        _seen.add(_c)
        _lbl = (f"{_c} · {_n(it.get('상품명'))[:22]} · {fmt(int(float(it.get('단가') or 0)))}원"
                f" · 영수증 {int(it.get('수량') or 1)}개 · 배치 {_used.get(_c, 0)}건")
        _opt.append(_lbl)
        _meta[_lbl] = (_c, int(float(it.get('단가') or 0)), _n(it.get('상품명')))

    with st.expander(f"🔗 수동 매칭 — 매칭 안 된 주문 {len(_un)}건에 영수증 품목 잇기",
                     expanded=False):
        st.caption("주문마다 그날 **영수증 품목을 골라** 잇습니다. 청구액은 그 품목 실단가에 "
                   "소분·묶음을 반영해 자동 계산되고, 직접 적으면 그 값이 우선입니다. "
                   "'배치 N건'은 그 품목에 이미 붙은 주문 수입니다 — 영수증 수량보다 많이 "
                   "붙이면 아래 '구입 수량이 모자란 품목'에 경고가 뜹니다.")
        _ed = st.data_editor(
            pd.DataFrame([{'영수증 품목': '— 선택 —',
                           '판매자': dmap.get(str(o.get('username') or ''),
                                           str(o.get('username') or '')),
                           '주문번호': str(o.get('order_no') or ''),
                           '상품명': str(o.get('product_name') or '')[:36],
                           '수량': int(o.get('qty') or 1),
                           '청구액(직접)': None} for o in _un]),
            use_container_width=True, hide_index=True, key=f"rs_mm_ed_{d_day}_{len(_un)}",
            disabled=['판매자', '주문번호', '상품명'],
            column_config={
                '영수증 품목': st.column_config.SelectboxColumn('영수증 품목', options=_opt,
                                                           required=True, width='large'),
                '수량': st.column_config.NumberColumn('수량', format='%d', min_value=1, step=1),
                '청구액(직접)': st.column_config.NumberColumn(
                    '청구액(직접)', format='%d', min_value=0, step=100,
                    help='비워 두면 영수증 실단가로 자동 계산합니다'),
            })
        _pmap_cache = {}
        _new, _idx = [], []
        for i, rr in enumerate(_ed.to_dict('records')):
            _m = _meta.get(str(rr.get('영수증 품목') or ''))
            if not _m:
                continue
            o = _un[i]
            _uname = str(o.get('username') or '')
            if _uname not in _pmap_cache:
                try:
                    _pmap_cache[_uname] = _rs._naver_to_product_map(_uname)
                except Exception:
                    _pmap_cache[_uname] = {}
            _p = (_pmap_cache[_uname].get(_n(o.get('naver_no')))
                  or _pmap_cache[_uname].get(_m[0]))
            _split, _pack = _rs._split_pack(_p) if _p else (
                max(1, int(o.get('split_qty') or 1)), 1)
            _q = max(1, int(rr.get('수량') or 1) if rr.get('수량') == rr.get('수량') else 1)
            _raw = rr.get('청구액(직접)')
            _amt = (int(_raw) if (_raw is not None and _raw == _raw and int(_raw) > 0)
                    else (_m[1] // max(1, _split)) * _q * max(1, _pack))
            _new.append({
                'username': _uname, 'order_no': o.get('order_no', ''),
                'order_date': o.get('order_date', '') or str(d_day),
                'costco_no': _m[0], 'naver_no': o.get('naver_no', ''),
                'product_name': o.get('product_name', ''), 'recipient': o.get('recipient', ''),
                'qty': _q, 'unit_price': _m[1], 'amount': _amt,
                'prev_cost': int(o.get('prev_cost') or 0), 'via': 'manual',
                'split_qty': max(1, _split), 'pack': max(1, _pack),
                'memo': f"수동 매칭 → {_m[2][:20]}", '_edited': True,
                # 사람이 확인한 짝 — 정산 때 제품DB의 틀린 코스트코번호도 이걸로 고친다
                'confirmed': True})
            _idx.append(i)
        if _new:
            st.markdown(f"**{len(_new)}건 · 청구액 {fmt(sum(r['amount'] for r in _new))}원**")
        if st.button(f"🔗 {len(_new)}건 매칭해서 청구에 넣기", key=f"rs_mm_apply_{d_day}",
                     type="primary", disabled=not _new, use_container_width=True):
            _merge_matches(alloc, _new, _idx)
            st.toast(f"🔗 {len(_new)}건을 이었습니다 — '정산 요청'을 눌러 저장하세요.", icon="✅")
            st.rerun()


def _render_reconcile(receipt_items, alloc, goods_total, d_day):
    """영수증 합계와 배치 금액을 맞춰 보여준다 — 차액이 어디로 갔는지.

    "영수증 금액과 배치 금액이 안 맞는다"는 말이 계속 나왔다. 실제로는 안 맞는 게
    정상이다 — 그날 산 것 전부가 그날 나가지는 않으니까. 문제는 **남은 돈이
    어디로 갔는지 화면에 없었다**는 것이다. 숫자 둘만 보이면 틀린 것으로 읽힌다.

      영수증 합계 = 배치(청구할 물건값) + 배정 대기(아직 안 나간 것)

    **온라인몰 직배송분은 이 대조에서 뺀다.** 매장 영수증으로 산 물건이 아니라
    양변에 들어갈 자리가 없다. 섞어 두면 배치 금액만 커져 "영수증보다 많다"는
    경고가 뜨고, 정상인 정산이 매번 확인 체크에 걸린다.

    반환: (확인이 필요한가, 사유). 숫자가 어긋나 보이면 정산 요청 전에 사람이
    한 번 짚고 넘어가게 한다 — 잘못된 금액이 그대로 청구되면 되돌리기 어렵다.
    """
    _r_total = 0
    for it in (receipt_items or []):
        try:
            _r_total += int(float(it.get('단가') or 0)) * max(1, int(it.get('수량') or 1))
        except (TypeError, ValueError):
            continue
    if _r_total <= 0:
        return False, ''

    # **그날 영수증으로 산 물건이 아닌 것은 대조에서 뺀다.**
    #   온라인몰 = 코스트코가 직접 보낸 건, 재고 출고 = 전에 사 둔 물건.
    #   둘 다 양변에 들어갈 자리가 없다. 안 빼면 배치 금액만 커져
    #   "영수증보다 많다"는 확인 요구가 뜨는데, 그건 틀린 게 아니라
    #   재고에서 나갔다는 뜻이다 — 확인을 받을 게 아니라 그렇게 표시해야 한다.
    _off = {}
    for r in (alloc.get('rows') or []):
        _v = str(r.get('via') or '')
        if _v in ('online', 'stock'):
            _off[_v] = _off.get(_v, 0) + int(r.get('amount') or 0)
    _onl_amt = _off.get('online', 0)
    _stk_amt = _off.get('stock', 0)
    _goods = int(goods_total or 0) - _onl_amt - _stk_amt
    _rest = _r_total - _goods

    # 반품요청 — 잘못 산 물건이라 청구에도 재고에도 안 간다. 배정 대기에 섞어
    # 두면 "아직 처리 안 한 돈"으로 읽혀, 이미 판단이 끝난 금액을 매일 다시 본다.
    try:
        _ret = _rr.day_total(str(d_day))
    except Exception:
        _ret = {'count': 0, 'qty': 0, 'amount': 0}
    _ret_amt = int(_ret.get('amount') or 0)
    # 그날 영수증분을 재고로 넣은 돈도 '대기'가 아니다 — 이미 정한 돈이다
    try:
        import db_inventory as _inv7
        _lots7 = _inv7.find_receipt_lots(str(d_day), str(d_day))
    except Exception:
        _lots7 = []
    _stk_in7 = sum(int(l.get('unit_cost') or 0) * int(l.get('qty_in') or 0) for l in _lots7)
    _wait = _rest - _ret_amt - _stk_in7

    st.markdown("##### 🧮 영수증 ↔ 배치 대조")
    m1, m2, m3 = st.columns(3)
    m1.metric("영수증 합계", f"{fmt(_r_total)}원", f"{len(receipt_items or [])}종")
    m2.metric("그날 영수증분 청구", f"{fmt(_goods)}원")
    # 배정 대기 금액은 눌러서 바로 그 목록을 연다 — 숫자만 보이면 '어느 물건인지'를 찾으러
    #   재고 관리 › ⏳ 배정 대기로 옮겨 가야 했다. 지표 카드는 누를 수 없어 금액을 버튼으로 그린다.
    _wk = f"_rs_wait_open_{d_day}"
    with m3:
        st.markdown(
            "<style>.st-key-rs_wait_btn button{border:1px solid rgba(49,51,63,.2);"
            "border-radius:.5rem;padding:.75rem 1rem;justify-content:flex-start;width:100%;"
            "text-align:left}.st-key-rs_wait_btn button p{font-size:1.85rem;font-weight:600}</style>"
            "<div style='font-size:14px;color:rgba(49,51,63,.6);margin-bottom:2px'>배정 대기 "
            "<span style='font-size:12px'>(눌러서 목록 보기)</span></div>",
            unsafe_allow_html=True)
        if st.button(f"{fmt(_wait)}원 {'▴' if st.session_state.get(_wk) else '▾'}",
                     key="rs_wait_btn", use_container_width=True,
                     help="배정 대기 목록(영수증으로 샀는데 아직 주문·재고에 안 붙은 물건)을 엽니다"):
            st.session_state[_wk] = not st.session_state.get(_wk)
            st.rerun()
    if st.session_state.get(_wk):
        with st.container(border=True):
            # ① 위 금액이 어느 물건 때문인지 — 그날 하루, 품목별로.
            #   예전엔 금액 하나 밑에 '전체 기간' 남은 물건 목록만 있어서, 11/5 -41,990원이
            #   무엇인지(이디야모카블렌드 1개가 영수증보다 더 청구됨) 화면에서 알 수 없었다.
            st.markdown(f"##### 📅 {d_day} 하루 — 배정 대기 {fmt(_wait)}원의 품목별 내역")
            st.caption("품목마다 **영수증 − 청구 − 재고로 넘김 − 반품요청** 입니다. 합이 위 금액과 같습니다. "
                       "**마이너스** = 이날 영수증보다 많이 청구된 물건(전에 산 물건이 나갔거나 다른 상품이 "
                       "이 번호로 잘못 붙음) · **플러스** = 이날 산 것 중 아직 안 나간 물건.")
            try:
                _bd = _rs.day_wait_breakdown(receipt_items, alloc.get('rows') or [],
                                             _lots7, _rr.by_date(str(d_day)))
            except Exception as _e:
                _bd = []
                st.caption(f"⚠️ 품목별 내역을 계산하지 못했습니다: {_e}")
            if _bd:
                _bd_sum = sum(d['diff'] for d in _bd)
                st.dataframe(pd.DataFrame([{
                    '구분': '🔺 영수증보다 많이 청구' if d['diff'] < 0 else '⏳ 남음',
                    '코스트코번호': d['costco_no'], '상품명': d['name'],
                    '영수증': f"{d['rcpt_qty']}개 · {fmt(d['rcpt_amt'])}",
                    '청구': f"{d['bill_qty']}개 · {fmt(d['bill_amt'])}",
                    '재고로': f"{d['stock_qty']}개 · {fmt(d['stock_amt'])}" if d['stock_qty'] else '',
                    '반품요청': f"{d['ret_qty']}개 · {fmt(d['ret_amt'])}" if d['ret_qty'] else '',
                    '차액(원)': d['diff'],
                    '청구된 사용자': ', '.join(d['users']),
                } for d in _bd]), hide_index=True, use_container_width=True,
                    column_config={'차액(원)': st.column_config.NumberColumn(format='%d')})
                if _bd_sum != _wait:
                    st.caption(f"ℹ️ 품목별 합 {fmt(_bd_sum)}원 ≠ 위 금액 {fmt(_wait)}원 — 상품번호 없이 "
                               "들어간 재고·반품이 있으면 이렇게 됩니다.")
                if any(d['diff'] < 0 for d in _bd):
                    st.caption("🔺 줄은 **배치 상세**에서 그 상품의 주문을 찾아 보세요 — 다른 상품(예: 골든블렌드)이 "
                               "이 번호로 붙었으면 매칭을 고치고, 전에 산 물건이 나간 거라면 정상입니다.")
            else:
                st.caption("이날은 품목별 차액이 없습니다.")

            # ② 지금까지 쌓인 남은 물건 — 날짜와 상관없는 전체 목록
            st.markdown("##### ⏳ 전체 기간 — 아직 안 나간 영수증 물건")
            st.caption("정산 기준일부터 지금까지 **모든 영수증**에서 아직 주문·재고에 안 붙은 물건입니다. "
                       "위 하루 금액과는 따로 봐야 합니다. 여기서 바로 재고로 넘기거나 반품요청으로 뺄 수 "
                       "있습니다(재고 관리 › ⏳ 배정 대기와 같은 화면).")
            _render_wait_pool()
    if _ret_amt:
        st.caption(f"↩️ **반품요청 {_ret['count']}건 · {fmt(_ret_amt)}원**은 배정 대기에서 "
                   "빠져 있습니다 — 잘못 산 물건이라 청구도 재고도 아닙니다.")
    if _onl_amt or _stk_amt:
        _parts = []
        if _stk_amt:
            _parts.append(f"📦 **재고 출고 {fmt(_stk_amt)}원**")
        if _onl_amt:
            _parts.append(f"🛒 **온라인몰 직배송 {fmt(_onl_amt)}원**")
        st.caption(" · ".join(_parts) + "은 위 대조에서 빠져 있습니다 — "
                   "그날 영수증으로 산 물건이 아니라 대조 대상이 아닙니다. "
                   f"**실제 청구액은 {fmt(int(goods_total or 0))}원**입니다.")

    # ── 💰 돈 흐름 — 영수증 돈이 어디로 갔고, 청구 돈이 어디서 왔나 ──
    #   돈 문제는 한 곳이라도 어긋나면 안 된다. 영수증 합계와 청구 합계를 각각
    #   항목별로 쪼개 같은 화면에서 맞춰 본다. 남의 재고로 나간 건은 청구에는
    #   들어가지만 그 돈은 보유자에게 간다(예치금 적립) — 그것도 따로 보인다.
    _rows_all = alloc.get('rows') or []
    _self_stk, _other_stk, _manual_amt, _owners_pay = 0, 0, 0, {}
    for r in _rows_all:
        _v = str(r.get('via') or '')
        _amt = int(r.get('amount') or 0)
        _u = str(r.get('username') or '')
        _ow = str(r.get('stock_owner') or r.get('loan_owner') or '').strip()
        if _v == 'stock':
            if _ow and _ow != _u:
                _other_stk += _amt
                _owners_pay[_ow] = _owners_pay.get(_ow, 0) + _amt
            else:
                _self_stk += _amt
        elif _v == 'manual':
            _manual_amt += _amt
    _rcpt_bill = int(goods_total or 0) - _onl_amt - _self_stk - _other_stk - _manual_amt
    try:
        import db_inventory as _inv9
        _lots9 = _inv9.find_receipt_lots(str(d_day), str(d_day))
        _stock_in = sum(int(l.get('unit_cost') or 0) * int(l.get('qty_in') or 0) for l in _lots9)
    except Exception:
        _stock_in = 0
    _left9 = _r_total - _rcpt_bill - _stock_in - _ret_amt
    with st.expander("💰 돈 흐름 확인 — 영수증 돈은 어디로, 청구 돈은 어디서"
                     + ("" if _left9 == 0 else f"  ·  ⚠️ 영수증 중 아직 안 정한 돈 {fmt(_left9)}원"),
                     expanded=_left9 != 0 or bool(_owners_pay)):
        _c1, _c2 = st.columns(2)
        with _c1:
            st.markdown("**🧾 영수증 돈은 어디로 갔나**")
            st.dataframe(pd.DataFrame([
                {'항목': '영수증 합계', '금액': _r_total},
                {'항목': '① 주문에 붙어 청구', '금액': _rcpt_bill},
                {'항목': '② 재고로 입고', '금액': _stock_in},
                {'항목': '③ 반품요청', '금액': _ret_amt},
                {'항목': '④ 아직 안 정함 (= 합계 − ①②③)', '금액': _left9},
            ]), use_container_width=True, hide_index=True,
                column_config={'금액': st.column_config.NumberColumn('금액', format='%d')})
            if _left9 > 0:
                st.warning(f"영수증 중 **{fmt(_left9)}원**이 아직 청구도 재고도 반품도 아닙니다 — "
                           "아래 **배정할 영수증 품목**에서 정하세요.")
            elif _left9 < 0:
                st.error(f"영수증보다 **{fmt(-_left9)}원 더** 청구·입고됐습니다 — 배치 상세에서 "
                         "영수증보다 많이 나간 주문을 확인하세요.")
        with _c2:
            st.markdown("**💳 청구 돈은 어디서 왔나**")
            st.dataframe(pd.DataFrame([
                {'항목': '청구 합계 (물건값)', '금액': int(goods_total or 0)},
                {'항목': 'ⓐ 그날 영수증으로 산 것', '금액': _rcpt_bill},
                {'항목': 'ⓑ 본인·과거 구매분 재고 출고', '금액': _self_stk},
                {'항목': 'ⓒ 남의 재고 출고 → 보유자에게 감', '금액': _other_stk},
                {'항목': 'ⓓ 금액 직접 지정', '금액': _manual_amt},
                {'항목': 'ⓔ 온라인몰 직배송', '금액': _onl_amt},
            ]), use_container_width=True, hide_index=True,
                column_config={'금액': st.column_config.NumberColumn('금액', format='%d')})
            if _owners_pay:
                _dm9 = _disp_map()
                st.caption("ⓒ는 정산 요청 때 **보유자 예치금에 '재고 판매 적립'**으로 들어갑니다 — "
                           + " · ".join(f"{_dm9.get(o, o)} +{fmt(a)}원"
                                        for o, a in sorted(_owners_pay.items(), key=lambda kv: -kv[1])))
        st.caption("①과 ⓐ는 같은 돈입니다. 영수증 돈 = 청구(①) + 재고 입고(②) + 반품(③) + 미정(④)으로 "
                   "닫혀야 하고, ④가 0이 되면 그날 영수증이 전부 정리된 것입니다.")

    if _wait > 0:
        # 왜 남았는지까지 말해 준다. '남았다'만으로는 실수인지 정상인지 알 수 없다.
        _lefts = _sc.leftovers(receipt_items, alloc.get('rows') or [], str(d_day))
        # 이미 그날 영수증분으로 재고에 넣은 수량은 뺀다 — 남겨 두니 넣은 것도
        #   '아직 안 붙은 물건'으로 보여 다시 입고하려 했다(10/23 퀘이커그래놀라 2팩).
        try:
            import db_inventory as _inv8
            _in8 = {}
            for _l8 in _inv8.find_receipt_lots(str(d_day), str(d_day)):
                _k8 = _n(_l8.get('product_no'))
                _in8[_k8] = _in8.get(_k8, 0) + int(_l8.get('qty_in') or 0)
            _l2 = []
            for _l in _lefts:
                _k8 = _n(_l.get('costco_no'))
                _sub = min(int(_l.get('units_left') or 0), _in8.get(_k8, 0))
                if _sub:
                    _in8[_k8] -= _sub
                    _ul = int(_l.get('units_left') or 0) - _sub
                    if _ul <= 0:
                        continue
                    _ratio = _ul / max(1, int(_l.get('units_left') or 1))
                    _l = dict(_l, units_left=_ul, amount=int(int(_l.get('amount') or 0) * _ratio))
                _l2.append(_l)
            _lefts = _l2
        except Exception:
            pass
        _undisp = len(alloc.get('unmatched_orders') or [])
        _msg = (f"영수증 {fmt(_r_total)}원 중 **{fmt(_goods)}원**만 이번 정산에 들어갑니다. "
                f"나머지 **{fmt(_wait)}원**은 아직 주문에 안 붙은 물건입니다 — "
                "**금액이 틀린 게 아니라** 그날 산 것이 전부 그날 나가지 않아서입니다."
                + (f" (반품요청 {fmt(_ret_amt)}원은 이미 뺐습니다.)" if _ret_amt else ""))
        if _lefts:
            _msg += (f"\n\n남은 품목 {len(_lefts)}종은 위 **배정할 영수증 품목**에서 "
                     "사용자에게 청구하거나, 재고로 넘기거나, 잘못 산 것이면 "
                     "**반품요청**으로 빼세요.")
        if _undisp:
            _msg += (f"\n\n미매칭 주문 {_undisp}건 — 송장이 등록됐는데 영수증에서 상품을 "
                     "못 찾은 건입니다.")
        st.info(_msg)

        # 금액만 말하고 품목을 안 보여 주면 '어느 것인지' 찾으러 위로 올라가야
        # 한다. 남은 돈이 어느 물건인지는 이 자리에서 답해야 한다.
        if _lefts:
            _dm2 = _disp_map()
            _lrows = []
            for _l in _lefts:
                _sq2 = max(1, int(_l.get('split_qty') or 1))
                _lrows.append({
                    '상품명': str(_l.get('name') or '')[:34],
                    '코스트코번호': str(_l.get('costco_no') or ''),
                    '영수증(팩)': int(_l.get('qty_receipt') or 0),
                    '쓴 수량': int(_l.get('units_used') or 0),
                    '남은 수량': int(_l.get('units_left') or 0),
                    '남은 팩': round(int(_l.get('units_left') or 0) / _sq2, 2),
                    '금액': int(_l.get('amount') or 0),
                    '요청자': _dm2.get(str(_l.get('owner') or ''), ''),
                })
            _lrows.sort(key=lambda r: -r['금액'])
            st.dataframe(pd.DataFrame(_lrows), use_container_width=True,
                         hide_index=True,
                         column_config={_k: st.column_config.NumberColumn(_k, format='%d')
                                        for _k in ('영수증(팩)', '쓴 수량', '남은 수량',
                                                   '금액')})
            _ltot = sum(r['금액'] for r in _lrows)
            st.caption("수량은 **소분 단위**입니다. **요청자**는 그날 장보기 목록에서 "
                       "이 상품을 요청한 사람 — 누구 물건인지에 가장 가까운 답입니다. "
                       "그날 영수증분으로 **이미 재고에 넣은 수량은 뺀 값**입니다.")
            # 위 '배정 대기' 금액과 이 표 합계는 기준이 달라 자주 어긋난다
            # (지표는 재고 출고·온라인몰을 청구에서 빼고 계산하고, 이 표는
            #  영수증 잔량에서 온라인몰만 뺀다). 다르면 그 사실을 적어 준다.
            if _ltot != _wait:
                st.caption(f"ℹ️ 이 표 합계 **{fmt(_ltot)}원**은 위 배정 대기 "
                           f"**{fmt(_wait)}원**과 다를 수 있습니다 — 배정 대기는 "
                           "청구에서 재고 출고·온라인몰을 뺀 값이고, 이 표는 "
                           "**영수증에서 아직 주문에 안 붙은 물건**입니다.")

        # 절반도 안 붙었으면 매칭이 덜 된 쪽을 의심해야 한다. 그대로 정산하면
        # 나간 물건이 청구에서 빠지고, 남은 돈은 재고로 쌓이기만 한다.
        #   반품요청분은 애초에 주문에 붙을 수 없는 금액이라 분모에서 뺀다.
        if _goods * 2 < (_r_total - _ret_amt):
            return True, (f"영수증 {fmt(_r_total)}원 중 **{fmt(_goods)}원**만 붙었습니다 "
                          f"(절반 미만). 매칭이 덜 된 것은 아닌지 확인하세요.")
        return False, ''
    elif _wait < 0:
        # 재고·온라인몰은 위에서 이미 뺐다. 그래도 넘친다면 그날 영수증이 일부만
        # 올라왔거나 금액을 잘못 지정한 것이므로 그때만 확인을 받는다.
        st.warning(
            f"⚠️ 영수증분 청구가 영수증 합계보다 **{fmt(-_wait)}원 많습니다**. "
            "재고 출고·온라인몰·반품요청은 이미 뺀 금액이라, 그날 영수증이 일부만 "
            "올라왔거나 금액을 잘못 지정한 것입니다.")
        return True, (f"영수증분 청구가 영수증 합계보다 **{fmt(-_wait)}원 많습니다.** "
                      "재고·온라인몰은 이미 제외했으므로, 영수증이 일부만 올라온 것이라면 "
                      "그 금액이 그대로 잘못 청구됩니다.")
    else:
        st.success("영수증 금액이 전부 이번 정산에 들어갑니다 — 남은 물건이 없습니다.")
    return False, ''


def _build_assign_rows(unmatched, receipt_items, alloc, d_day):
    """배정할 영수증 품목 — 주문 못 찾은 것 + 주문에 붙고 남은 것을 한 목록으로.

    예전엔 이 둘이 다른 화면이었다. '주문 못 찾은 품목'은 청구만, '남은 재고
    확인'은 입고만 할 수 있어서, 같은 물건을 놓고 어느 화면으로 가야 하는지
    매번 판단해야 했다. 실제로는 **누구에게 줄 것인가**와 **청구인가 재고인가**
    두 가지만 정하면 되는 일이다.

    남은수량은 팩 단위다(영수증에 찍힌 단위 그대로 읽을 수 있어야 한다).
    이미 그날 재고로 입고한 만큼은 빼서, 나눠 배정해도 수량이 어긋나지 않는다.
    팩에 못 미치는 자투리(1팩을 4소분해 2개만 남은 경우)는 여기 안 나온다 —
    '재고 관리' 탭에서 직접 넣는다.
    """
    try:
        lefts = _sc.leftovers(receipt_items, alloc.get('rows') or [], str(d_day))
    except Exception:
        lefts = []
    if not lefts:
        return []

    # 그날 이미 재고로 넘긴 수량 — 안 빼면 나눠 배정할 때 같은 수량이 또 보인다
    try:
        _lots = _rs.receipt_lot_units(str(d_day), start=str(d_day))
    except Exception:
        _lots = {'_error': 1}
    if _lots.get('_error'):
        # 이미 입고한 만큼을 못 빼면 같은 수량이 다시 보이고, 누를 때마다
        # 재고가 쌓인다. 틀린 목록을 보여 주느니 열지 않는다.
        st.error("🚫 **재고 입고 이력을 읽지 못해 배정 목록을 열 수 없습니다.** "
                 "이대로 배정하면 이미 넣은 재고가 한 번 더 들어갑니다 — "
                 "잠시 뒤 다시 시도하거나 관리자에게 알려 주세요.")
        return []
    # 반품요청한 수량도 뺀다 — 매장으로 돌려보내기로 한 물건이 목록에 남아 있으면
    # 매일 같은 품목을 다시 판단하게 되고, 실수로 청구하면 안 산 사람이 물어야 한다.
    try:
        _rets = _rr.units_by_date(str(d_day))
    except Exception:
        _rets = {}

    _price_by = {}
    for it in (receipt_items or []):
        _c = _n(it.get('상품번호'))
        if _c:
            try:
                _price_by[_c] = int(float(it.get('단가') or 0))
            except (TypeError, ValueError):
                _price_by[_c] = 0

    out = []
    for l in lefts:
        _c = str(l['costco_no'])
        _sq = max(1, int(l.get('split_qty') or 1))
        _units = (int(l.get('units_left') or 0) - int(_lots.get(_c, 0) or 0)
                  - int(_rets.get(_c, 0) or 0))
        _packs = _units // _sq
        if _packs <= 0:
            continue
        out.append({
            '상품번호': _c,
            '상품명': str(l.get('name') or ''),
            '단가': _price_by.get(_c, int(l.get('unit_price') or 0)),
            '영수증수량': int(l.get('qty_receipt') or 0),
            '남은수량': _packs,
            '구분': '주문없음' if int(l.get('units_used') or 0) <= 0 else '팔고남음',
            '요청자': str(l.get('owner') or ''),
            'split_qty': _sq,
            # 남은수량 계산 근거(팩) — 영수증 − 정산 주문 − 발송·정산 안 됨 − 재고 입고 − 반품요청
            '정산주문': (int(l.get('units_used') or 0) - int(l.get('extra_units') or 0)) // _sq,
            '발송미정산': int(l.get('extra_units') or 0) // _sq,
            '재고입고': int(_lots.get(_c, 0) or 0) // _sq,
            '반품요청': int(_rets.get(_c, 0) or 0) // _sq,
            '_extra_orders': l.get('extra_orders') or [],
        })
    out.sort(key=lambda r: (-r['남은수량'] * r['단가'], r['상품명']))
    return out


def _clear_assign_inputs(d_day, picks):
    """배정 뒤 수량·메모 위젯 값을 지운다.

    배정하면 남은 수량이 줄어드는데 수량칸에 옛 값(예: 3)이 남아 있으면
    새 최대치(1)를 넘어 위젯이 오류를 낸다.
    """
    for _r in (picks or []):
        for _sfx in ('_q', '_m'):
            st.session_state.pop(f"rs_asg_{d_day}_{_r['상품번호']}{_sfx}", None)


@st.fragment
def _render_return_panel(d_day, USERNAME):
    """↩️ 반품요청 — 잘못 산 물건이 지금 어디까지 갔는지 본다.

    표시만 하고 끝내면 '돌려주기로 한 물건'이 어디에도 안 보인다. 코스트코
    반품에는 기한이 있어서, 요청해 놓고 잊으면 그 돈은 그대로 손실이 된다.
    그래서 ① 그날 요청분과 ② 아직 안 가져간 지난 요청분을 함께 낸다.

    되돌리기는 **삭제**다. 지우면 그 수량이 배정 대기와 구입재고로 돌아온다 —
    '취소됨' 상태로 남겨 두면 재고에서 빼야 하는지를 조회하는 쪽마다 다시
    판단해야 한다.
    """
    try:
        rows = _rr.by_date(str(d_day))
        older = [r for r in (_rr.pending() or [])
                 if str(r.get('settle_date') or '') != str(d_day)]
    except Exception as _e:
        st.caption(f"반품요청 목록을 읽지 못했습니다 — {_e}")
        return
    if not (rows or older):
        return

    _amt = sum(int(r.get('amount') or 0) for r in rows)
    _open = sum(1 for r in rows if str(r.get('status') or '') == 'requested')
    with st.expander(f"↩️ 반품요청 {len(rows)}건 · {fmt(_amt)}원"
                     + (f" (미완료 {_open}건)" if _open else ""),
                     expanded=bool(st.session_state.get('_rs_rr_open'))):
        st.caption("잘못 산 물건입니다 — **청구에도 재고에도 들어가지 않습니다.** "
                   "매장에 돌려주고 환불까지 확인하면 '반품완료'로 바꾸세요. "
                   "잘못 표시한 것은 '요청 취소'를 누르면 배정 대기로 돌아옵니다.")
        if rows:
            _rrows = [{'선택': False, '_id': int(r.get('id') or 0),
                       '상품번호': str(r.get('costco_no') or ''),
                       '상품명': str(r.get('product_name') or '')[:40],
                       '수량(팩)': int(r.get('qty') or 0),
                       '팩단가': int(r.get('unit_price') or 0),
                       '금액': int(r.get('amount') or 0),
                       '사유': str(r.get('reason') or ''),
                       '상태': _rr.STATUS_LABEL.get(str(r.get('status') or ''),
                                                  str(r.get('status') or '')),
                       } for r in rows]
            _red = st.data_editor(
                pd.DataFrame(_rrows).drop(columns=['_id']),
                use_container_width=True, hide_index=True,
                key=f"rs_rr_ed_{d_day}",
                disabled=['상품번호', '상품명', '수량(팩)', '팩단가', '금액',
                          '사유', '상태'],
                column_config={
                    '선택': st.column_config.CheckboxColumn(
                        '선택', help='아래 버튼이 이 행에 적용됩니다'),
                    '수량(팩)': st.column_config.NumberColumn('수량(팩)', format='%d'),
                    '팩단가': st.column_config.NumberColumn('팩단가', format='%d'),
                    '금액': st.column_config.NumberColumn('금액', format='%d'),
                })
            _sel = [_rrows[i]['_id'] for i, r in enumerate(_red.to_dict('records'))
                    if r.get('선택')]
            _c1, _c2 = st.columns(2)
            if _c1.button(f"✅ {len(_sel)}건 **반품완료**", key=f"rs_rr_done_{d_day}",
                          disabled=not _sel, use_container_width=True,
                          help="매장에 돌려주고 환불까지 확인했을 때 누르세요. "
                               "재고에서는 요청한 순간 이미 빠져 있습니다."):
                _n2 = _rr.mark_done(_sel, by=USERNAME)
                st.session_state['_rs_rr_open'] = True
                st.success(f"✅ {_n2}건을 반품완료로 바꿨습니다.")
                st.rerun()
            if _c2.button(f"↩️ {len(_sel)}건 **요청 취소**", key=f"rs_rr_undo_{d_day}",
                          disabled=not _sel, use_container_width=True,
                          help="반품할 물건이 아니었을 때. 지우면 그 수량이 "
                               "'배정할 영수증 품목'과 구입재고로 돌아옵니다."):
                _n3 = _rr.cancel(_sel)
                st.session_state['_rs_rr_open'] = True
                st.session_state['_rs_um_open'] = True
                st.success(f"{_n3}건을 되돌렸습니다 — 배정 대기로 돌아왔습니다.")
                st.rerun()
        if older:
            _oamt = sum(int(r.get('amount') or 0) for r in older)
            st.warning(
                f"⏳ **아직 매장에 안 가져간 반품요청 {len(older)}건 · {fmt(_oamt)}원**"
                " — 코스트코 반품 기한을 넘기면 그대로 손실입니다.\n\n"
                + " · ".join(f"{str(r.get('settle_date'))} {str(r.get('product_name'))[:16]} "
                             f"{int(r.get('qty') or 0)}팩" for r in older[:8])
                + (f" … 외 {len(older) - 8}건" if len(older) > 8 else ""))


@st.fragment
def _render_wait_pool(_sd=None):
    """⏳ 배정 대기 — 영수증으로 샀는데 아직 주문에도 안 붙고 누구 재고로도 안 넘긴 물건.

    영수증 정산 화면 하단에 있던 것을 재고 관리 탭으로 옮겼다(영수증 정산은 그날
    매칭·정산만). 함수는 그대로 두고 두 곳에서 부른다.
    """
    if _sd is None:
        _sd = get_settle_start_date()
    try:
        rows = get_stock_status()
    except Exception as e:
        st.error(f"재고 조회 실패: {e}")
        rows = []
    if not rows:
        st.info("영수증을 업로드하면 구입분이 여기 잡힙니다.")
    else:
        # 재고가 부풀어 보이는 원인 1위 — 미리보기에서 매칭만 하고 '정산 요청'을
        # 누르지 않으면 사용량이 0이라 산 것이 통째로 남는다. 화면에는
        # '사용 0'만 보여 매칭이 안 된 것처럼 읽힌다 — 매칭은 됐고 저장이 안 된 것이다.
        try:
            _unap = _rs.unapplied_receipt_dates()
        except Exception:
            _unap = []
        if _unap:
            _msg = ["🚨 **정산하지 않은 영수증이 있습니다** — 그날 산 것이 "
                    "통째로 배정 대기로 잡혀 있습니다.", ""]
            _msg += [f"- **{d}** 영수증 {n}종 · 정산 0건" for d, n in _unap[:6]]
            _msg += ["", "미리보기에서 매칭만 하고 **'정산 요청'을 누르지 않으면** "
                     "사용량이 0으로 남습니다. 위 날짜로 영수증 정산을 다시 열어 "
                     "매칭 후 **정산 요청**까지 누르면 여기서 빠집니다."]
            st.error("\n".join(_msg))

        if any(r.get('lots_error') for r in rows):
            st.error("🚫 **재고 배정 이력을 읽지 못했습니다.** 아래 '재고배정'이 "
                     "0으로 보이고 **배정 대기가 실제보다 크게** 나옵니다 — "
                     "이 숫자로 판단하지 마세요. 잠시 뒤 다시 열어 보세요.")
        _left = [r for r in rows if r['units_left'] > 0]
        _neg = [r for r in rows if r['units_left'] < 0]
        _amt = sum(r['amount'] for r in _left)
        _m1, _m2, _m3 = st.columns(3)
        _m1.metric("배정 대기", f"{len(_left)}종")
        _m2.metric("묶인 금액", f"{fmt(_amt)}원")
        _m3.metric("소진 품목", f"{len(rows) - len(_left) - len(_neg)}종")

        if _neg:
            st.warning(f"⚠️ 사용량이 입고량을 넘은 품목 {len(_neg)}종 — 영수증 누락이 "
                       "의심됩니다. 그날 구매한 영수증이 업로드됐는지 확인하세요.")

        _only = st.checkbox("잔량 있는 것만", value=True, key="rs_stock_only")
        _view = _left if _only else rows
        st.dataframe(pd.DataFrame([
            {'코스트코번호': r['costco_no'], '상품명': str(r['name'])[:34],
             '입고': r['units_in'], '주문사용': r['units_used'],
             '재고배정': r.get('units_assigned', 0),
             '반품요청': r.get('units_returned', 0), '배정대기': r['units_left'],
             '단가': r['price'], '묶인금액': r['amount']}
            for r in _view
        ]), use_container_width=True, hide_index=True,
            column_config={_k: st.column_config.NumberColumn(_k, format='%d')
                           for _k in ('입고', '주문사용', '재고배정', '반품요청',
                                      '배정대기', '단가', '묶인금액')})
        st.caption("**입고** = 영수증 구매 · **주문사용** = 정산에서 주문에 붙은 양 · "
                   "**재고배정** = 사용자 재고로 넘긴 양 · "
                   "**반품요청** = 잘못 사서 매장에 돌려줄 양 · **배정대기** = 남은 것. "
                   "단위는 소분 단위입니다 — 1팩을 N개로 나눠 파는 상품은 낱개 기준입니다.")
        _render_wait_assign(_left)
    _render_wait_reset(_sd)


@st.fragment
def _render_stock_status():
    """📦 재고 — '아직 임자 없는 구입잔량'과 '사용자별 재고'를 갈라서 본다.

    예전엔 이 화면이 둘을 한 숫자로 섞어 보여 줬다. 영수증으로 산 것에서 정산에
    배치된 것만 빼서 남긴 값이라, **사용자 재고로 배정한 물건이 그대로 남아 있었다**.
    배정을 해도 숫자가 안 줄어드니 "이게 왜 이렇게 되어 있나"가 될 수밖에 없다.

    이제 갈라 놓는다:
      배정 대기 = 영수증 입고 − 정산 배치 − 사용자 재고로 배정한 수량
      사용자별 재고 = inventory_lots (배정한 순간 여기로 옮겨 온다)
    """
    st.divider()
    st.subheader("📦 재고 현황")
    _sd = get_settle_start_date()
    st.caption("**배정 대기** = 영수증으로 샀는데 아직 주문에도 안 붙고 "
               "누구 재고로도 안 넘긴 물건 · **사용자별 재고** = 배정을 마쳐 그 사람 것이 된 물건"
               + (f"  ·  기준일 **{_sd}** 이후" if _sd else "  ·  전체 기간"))

    _t_wait, _t_user = st.tabs(["⏳ 배정 대기", "👥 사용자별 재고"])

    with _t_wait:
        _render_wait_pool(_sd)

    with _t_user:
        try:
            from db_inventory import get_stock_summary
            _lots = get_stock_summary() or []
        except Exception as e:
            st.error(f"사용자 재고 조회 실패: {e}")
            _lots = []
        _render_manual_stock(_lots)
        if not _lots:
            st.info("사용자 재고가 없습니다. 위 **배정할 영수증 품목**에서 "
                    "'재고로 입고'를 누르면 그 사용자 재고로 잡힙니다.")
            _render_lot_undo()
            return

        _dm = _disp_map()
        _by_owner = {}
        for r in _lots:
            _by_owner.setdefault(str(r['owner']), []).append(r)

        st.caption(f"보유자 {len(_by_owner)}명 · {len(_lots)}종 — "
                   "이 재고로 판매가 일어나면 자동 차감되고, 남의 재고에서 빠지면 "
                   "보유자에게 교차정산 웃돈이 붙습니다.")
        st.dataframe(pd.DataFrame([
            {'보유자': _dm.get(_o, _o), '품목': len(_rs_),
             '수량(소분)': sum(int(x['qty_left'] or 0) for x in _rs_),
             '가장 오래된 입고': min(str(x['oldest_at'] or '') for x in _rs_)}
            for _o, _rs_ in sorted(_by_owner.items(),
                                   key=lambda kv: -sum(int(x['qty_left'] or 0)
                                                       for x in kv[1]))
        ]), use_container_width=True, hide_index=True,
            column_config={'수량(소분)': st.column_config.NumberColumn(
                '수량(소분)', format='%d')})

        _sel = st.selectbox("보유자별 상세", sorted(_by_owner),
                            format_func=lambda u: _name_id(_dm, u), key="rs_stock_owner")
        st.dataframe(pd.DataFrame([
            {'코스트코번호': r['product_no'], '상품명': str(r['product_name'])[:34],
             '입고': int(r['qty_in'] or 0), '남음': int(r['qty_left'] or 0),
             '입고일': str(r['oldest_at'] or ''), '경과일': int(r['age_days'] or 0)}
            for r in _by_owner[_sel]
        ]), use_container_width=True, hide_index=True,
            column_config={_k: st.column_config.NumberColumn(_k, format='%d')
                           for _k in ('입고', '남음', '경과일')})
        st.caption("수량은 소분 단위입니다.")
        _render_lot_undo()


def _render_manual_stock(lots, key_prefix="rs"):
    """관리자 수동 입출고 — 실물과 장부가 어긋났을 때 맞춘다.

    key_prefix: 같은 화면을 두 곳(영수증 정산·재고 관리)에서 부르므로 위젯 키를
                갈라 둔다. 같은 키를 쓰면 한쪽에서 고른 값이 다른 쪽에 끌려간다.

    자동 경로(영수증 배정·판매 차감)만으로는 맞출 수 없는 일이 생긴다.
    파손·분실·반품, 매장에서 직접 더 사 온 것, 세어 보니 장부와 다른 것.
    그때마다 DB를 손으로 고치면 왜 그렇게 됐는지 아무도 설명할 수 없다.
    사유를 필수로 받고 이력에 남긴다.
    """
    _msg = st.session_state.pop('_rs_adj_msg', None)
    if _msg:
        (st.success if _msg.get('ok') else st.error)(_msg.get('text', ''))

    _dm = _disp_map()
    _opts = sorted(_dm.keys(), key=lambda u: _dm.get(u, u))
    if not _opts:
        return
    _labels = [_name_id(_dm, u) for u in _opts]
    _l2u = {_name_id(_dm, u): u for u in _opts}

    # expander는 입력할 때마다(rerun) 닫혔다 — 열림 상태를 세션에 두는 토글로 연다
    if not st.toggle("🛠 수동 입출고 (관리자)", key=f"{key_prefix}_adj_open"):
        return
    with st.container(border=True):
        st.caption("실물과 장부가 다를 때만 쓰세요 — 파손·분실·반품, 매장에서 더 사 온 것, "
                   "세어 보니 다른 것. 정상 흐름(영수증 배정·판매 차감)으로 맞출 수 있으면 "
                   "그쪽을 쓰는 게 낫습니다. **수량은 소분 단위**입니다.")

        c1, c2 = st.columns([1.5, 2.5])
        _owner_l = c1.selectbox("보유자", _labels, key=f"{key_prefix}_adj_owner")
        _owner = _l2u.get(_owner_l, _owner_l)

        # 그 사람이 이미 가진 상품은 골라서, 없는 상품은 번호를 직접 넣어 입고한다.
        _mine = [r for r in (lots or []) if str(r.get('owner')) == _owner]
        _pick_opts = ['(직접 입력 — 새 상품 입고)'] + [
            "%s · %s (남음 %s)" % (r['product_no'], str(r['product_name'])[:22],
                                   int(r['qty_left'] or 0)) for r in _mine]
        _pick = c2.selectbox("상품", _pick_opts, key=f"{key_prefix}_adj_pick")

        _direct = _pick == _pick_opts[0]
        if _direct:
            # 🔍 새 상품은 영수증 구매이력·가격DB에서 찾아 고르면 번호·이름·단가가 채워진다
            from product_search import search_products
            _q = st.text_input("🔍 상품명·상품번호로 찾기", key=f"{key_prefix}_adj_q",
                               placeholder="예: 팬틴 / pantene 콜라겐 / 854362 — 입력 후 엔터")
            _hits = search_products(_q) if _q.strip() else []
            if _q.strip() and not _hits:
                st.caption("영수증 구매이력·가격DB에서 찾지 못했습니다 — 아래에 직접 입력하세요.")
            _hs = None
            if _hits:
                _hl = ["(직접 입력)"] + [
                    f"{h['product_no'] or '번호없음'} · {h['name'][:40]} · "
                    + (f"🧾 최근구매 {h['receipt_date']} {h['paid']:,}원" if h['paid'] else
                       f"📦 {h['owner']} 제품DB {h['store']:,}원" if h.get('owner') else
                       f"🌐 온라인가 {h['store']:,}원" if h.get('online') else
                       f"🏷 가격DB {h['store']:,}원") for h in _hits]
                _hp = st.selectbox(f"찾은 상품 {len(_hits)}개 (🧾 영수증 · 🏷 가격DB · 📦 사용자 제품DB · 🌐 온라인몰)", _hl,
                                   index=1, key=f"{key_prefix}_adj_hit")
                if _hp != "(직접 입력)":
                    _hs = _hits[_hl.index(_hp) - 1]
            # 고른 상품이 바뀌면 key가 바뀌어 기본값이 새로 채워진다
            _hk = (str((_hs or {}).get('product_no') or '')
                   or ('n' + str(abs(hash((_hs or {}).get('name') or 'manual')))))
            d1, d2, d3, d4 = st.columns([1.2, 2.2, 1.2, 1])
            _pno = d1.text_input("코스트코번호", value=str((_hs or {}).get('product_no') or ''),
                                 key=f"{key_prefix}_adj_pno_{_hk}")
            _pnm = d2.text_input("상품명", value=str((_hs or {}).get('name') or ''),
                                 key=f"{key_prefix}_adj_pnm_{_hk}")
            _cost = d3.number_input("팩단가(원)", min_value=0, step=100,
                                    value=int((_hs or {}).get('paid') or (_hs or {}).get('store') or 0),
                                    key=f"{key_prefix}_adj_cost_{_hk}",
                                    help="영수증 최근 실결제가(없으면 매장가). 다르면 고치세요.")
            _sq = d4.number_input("소분수", min_value=1, step=1, value=1, key=f"{key_prefix}_adj_sq")
            if _hs is not None and not str(_hs.get('product_no') or '').strip():
                st.caption("⚠️ 이 상품은 영수증에서 번호를 못 읽어 번호 없이 저장돼 있습니다 — "
                           "코스트코번호를 직접 넣어 주세요.")
        else:
            _src = _mine[_pick_opts.index(_pick) - 1]
            _pno = str(_src['product_no'])
            _pnm = str(_src['product_name'] or '')
            _cost = int(_src.get('unit_cost') or 0)
            _sq = 1          # 기존 lot은 이미 소분 단위로 들어가 있다
            st.caption(f"선택: **{_pnm[:40]}** · 남은 수량 **{int(_src['qty_left'] or 0)}개**")

        q1, q2 = st.columns([1, 3])
        _qty = q1.number_input("수량 (+입고 / −출고)", step=1, value=0, key=f"{key_prefix}_adj_qty")
        _why = q2.text_input("사유 (필수)", key=f"{key_prefix}_adj_why",
                             placeholder="예: 아이스박스 파손 2개 폐기 / 매장 추가구매 5개")

        if _qty and _pno:
            st.markdown(f"**{_owner_l}** · `{_pno}` 재고를 "
                        f"**{'+' if _qty > 0 else ''}{int(_qty)}개** 조정합니다.")
        _IN_SELF, _IN_BILL, _IN_FIX = ("본인이 직접 구매 — 청구 없음",
                                       "관리자가 대신 구매 — 구매비용 지금 청구",
                                       "수량 정정 — 청구 없음(나갈 때 청구)")
        _in_kind = _IN_FIX
        if _qty and int(_qty) > 0:
            _in_kind = st.radio("입고 종류", [_IN_SELF, _IN_BILL, _IN_FIX], index=2,
                                horizontal=True, key=f"{key_prefix}_adj_kind",
                                help="본인 구매·대신 구매는 '결제됨' 재고가 되어 본인 주문으로 "
                                     "나갈 때 다시 청구하지 않습니다. 수량 정정은 예전처럼 "
                                     "나갈 때 구입가로 청구합니다.")
        if st.button("🛠 조정 적용", type="primary", key=f"{key_prefix}_adj_go",
                     disabled=not (_qty and str(_pno).strip() and str(_why).strip())):
            from db_inventory import adjust_stock
            _by = st.session_state.get('user', {}).get('username', '')
            _r = adjust_stock(_owner, str(_pno).strip(), int(_qty), _why,
                              by=_by,
                              product_name=_pnm, unit_cost=int(_cost or 0),
                              split_qty=int(_sq or 1),
                              paid=1 if (int(_qty) > 0 and _in_kind != _IN_FIX) else 0)
            if _r.get('ok') and int(_qty) > 0 and _in_kind == _IN_BILL and _r.get('lot_id'):
                try:
                    _bt = _sc.bill_stock_intake(str(date.today()), _owner, [{
                        'lot_id': _r['lot_id'], 'costco_no': str(_pno).strip(),
                        'name': _pnm, 'units': int(_qty), 'split_qty': int(_sq or 1),
                        'pack_price': int(_cost or 0)}], created_by=_by)
                    if _bt:
                        _r['msg'] += f" · 구매비용 {_bt:,}원 청구({date.today()})"
                except Exception as _be:
                    _r['msg'] += f" · ⚠️ 구매비용 청구 실패: {_be}"
            st.session_state['_rs_adj_msg'] = {
                'ok': _r['ok'],
                'text': (f"🛠 {_owner_l} · {_pnm[:24] or _pno} — {_r['msg']}"
                         if _r['ok'] else f"⚠️ {_r['msg']}")}
            st.rerun()


def _render_wait_assign(left_rows):
    """배정 대기 잔량을 사용자 재고로 넘긴다.

    여기 쌓인 것은 **지난 날짜에 사서 아직 임자가 없는 물건**이다. 예전에는
    그 날짜의 영수증 정산 화면을 다시 열어야만 배정할 수 있었다. 며칠치가 섞여
    쌓이면 어느 날짜로 들어가야 할지부터 헷갈려서, 결국 아무도 배정하지 않고
    재고 목록만 계속 불어났다.

    이 화면에서 바로 넘길 수 있게 한다 — 넘긴 물건은 그 사람 재고가 되고
    배정 대기에서 빠진다. 이후 그 사람 판매에서 자동으로 차감된다.
    """
    if not left_rows:
        return
    st.divider()
    st.markdown("##### 👤 사용자에게 배정 — 남은 물건을 그 사람 재고로")
    st.caption("체크한 품목이 아래에서 고른 사용자의 재고가 됩니다. 넘기면 배정 대기에서 "
               "빠지고, 그 사람이 그 상품을 팔 때 자동으로 차감됩니다. "
               "받는 사람이 서로 다르면 나눠서 여러 번 하세요.")

    _dm = _disp_map()
    _opts = sorted(_dm.keys(), key=lambda u: _dm.get(u, u))
    if not _opts:
        st.caption("배정할 사용자가 없습니다.")
        return
    _labels = [_name_id(_dm, u) for u in _opts]
    _l2u = {_name_id(_dm, u): u for u in _opts}
    _owner = st.selectbox("배정할 사용자", _labels, key="rs_wait_owner")

    _rows = [{'배정': False,
              '코스트코번호': r['costco_no'],
              '상품명': str(r['name'])[:34],
              '남은수량': int(r['units_left']),
              '배정수량': int(r['units_left']),
              '단가': int(r['price'] or 0),
              '묶인금액': int(r['amount'] or 0)} for r in left_rows]
    _ed = st.data_editor(
        pd.DataFrame(_rows), use_container_width=True, hide_index=True,
        key="rs_wait_assign_ed",
        disabled=['코스트코번호', '상품명', '남은수량', '단가', '묶인금액'],
        column_config={
            '배정': st.column_config.CheckboxColumn('배정'),
            '배정수량': st.column_config.NumberColumn(
                '배정수량', format='%d', min_value=0,
                help='남은수량보다 많이 넣을 수 없습니다. 일부만 넘길 수 있습니다.'),
            **{_k: st.column_config.NumberColumn(_k, format='%d')
               for _k in ('남은수량', '단가', '묶인금액')},
        })

    _by_cno = {str(r['costco_no']): r for r in left_rows}
    _picks, _over = [], []
    for _r in _ed.to_dict('records'):
        if not _r.get('배정'):
            continue
        _cno = str(_r['코스트코번호'])
        _src = _by_cno.get(_cno) or {}
        _q = _cell_int(_r.get('배정수량'), 0)
        if _q <= 0:
            continue
        if _q > int(_src.get('units_left') or 0):
            _over.append(f"{_r['상품명']} ({_q} > {_src.get('units_left')})")
            continue
        _picks.append({
            'costco_no': _cno, 'name': _src.get('name') or _r['상품명'],
            'unit_price': int(_src.get('price') or 0),
            'split_qty': max(1, int(_src.get('split_qty') or 1)),
            'units_left': _q, 'owner': _l2u.get(_owner, _owner),
        })
    if _over:
        st.error("⚠️ 남은수량보다 많이 배정할 수 없습니다 — " + " · ".join(_over[:5]))
    if _picks:
        _amt = sum(int(p['unit_price'] / max(1, p['split_qty']) * p['units_left'])
                   for p in _picks)
        st.markdown(f"**{_owner}** 에게 **{len(_picks)}종 · {fmt(_amt)}원** 배정합니다.")
    _wbill = st.checkbox("💳 입고할 때 구매비용 지금 청구 (관리자가 대신 사서 보관)",
                         value=True, key="rs_wait_bill", help="켜면 입고와 함께 **구매비용(구입가 × 수량)을 그 사람에게 청구**하고 재고를 '결제됨'으로 둡니다 — 나중에 본인 주문으로 나갈 때는 다시 청구하지 않습니다. 끄면 예전처럼 청구 없이 넣고, 나갈 때 구입가로 청구합니다.")
    _wb1, _wb2 = st.columns([2, 1])
    if _wb1.button(f"📦 {_owner} 재고로 입고 ({len(_picks)}종)", type="primary",
                   key="rs_wait_assign_go", disabled=not _picks or bool(_over),
                   use_container_width=True):
        _res = _sc.receive_leftovers(
            str(date.today()), _picks, bill=_wbill,
            created_by=st.session_state.get('user', {}).get('username', ''))
        _msg = f"📦 {_owner} 재고로 {_res['ok']}종 입고했습니다."
        if _res.get('billed'):
            _msg += f" 💳 구매비용 {fmt(_res['billed'])}원 청구({date.today()})."
        if _res.get('skipped'):
            _msg += f" (건너뜀 {_res['skipped']}종)"
        if _res.get('failed'):
            _msg += " · 실패: " + ", ".join(_res['failed'][:3])
        st.session_state['_rs_wait_msg'] = {'ok': bool(_res['ok']), 'text': _msg}
        st.rerun()

    # 여기 쌓인 물건 중에는 **애초에 잘못 산 것**이 섞여 있다. 그건 누구 재고로도
    # 가면 안 된다 — 넘기는 순간 그 사람이 팔 물건이 되고, 매장에 돌려줄 기한만
    # 지나간다. 날짜는 오늘로 적는다(언제 산 것인지는 영수증에 남아 있고,
    # 여기서 묻는 것은 '언제 돌려보내기로 했나'다).
    if _wb2.button(f"↩️ 반품요청 ({len(_picks)}종)", key="rs_wait_return_go",
                   disabled=not _picks or bool(_over), use_container_width=True,
                   help="잘못 산 물건입니다. 아무에게도 배정하지 않고 배정 대기에서 "
                        "빼며, 청구에도 들어가지 않습니다."):
        _rp = [{'costco_no': p['costco_no'], 'name': p['name'],
                'split_qty': p['split_qty'],
                'qty': int(p['units_left']) // max(1, int(p['split_qty'])),
                'units': int(p['units_left']),
                'unit_price': int(p['unit_price']),
                'amount': int(p['unit_price'] / max(1, p['split_qty']) * p['units_left']),
                'reason': '배정 대기에서 반품요청'} for p in _picks]
        _rres = _rr.add(str(date.today()), _rp)
        _rmsg = (f"↩️ {_rres['ok']}종을 반품요청으로 뺐습니다 — 배정 대기와 "
                 "구입재고에서 빠집니다."
                 if _rres['ok'] else "반품요청으로 뺄 항목이 없습니다.")
        st.session_state['_rs_wait_msg'] = {'ok': bool(_rres['ok']), 'text': _rmsg}
        st.rerun()


def _render_wait_reset(_sd):
    """배정 대기 목록을 비우는 두 가지 길.

    '재고 현황을 초기화하고 싶다'는 요구가 계속 나오는데, 배정 대기는 저장된
    표가 아니라 **영수증에서 그때그때 계산되는 값**이다. 지울 행이 없으니
    '초기화 버튼'이 있을 자리가 아니었고, 그래서 아무 방법도 안 보였다.

    실제로 줄이는 방법은 둘뿐이다:
      ① 기준일을 옮긴다 — 그 이전 영수증을 재고 계산에서 뺀다(데이터는 남는다)
      ② 영수증을 지운다 — 진짜 삭제. 잘못 올린 영수증일 때만.
    """
    _msg = st.session_state.pop('_rs_wait_msg', None)
    if _msg:
        (st.success if _msg.get('ok') else st.warning)(_msg.get('text', ''))

    with st.expander("🧹 배정 대기 목록 비우기", expanded=False):
        st.info(
            "**배정 대기는 지울 수 있는 표가 아닙니다.** 영수증에서 매번 다시 계산하는 "
            "값이라 '초기화'할 행 자체가 없습니다.\n\n"
            "정상적으로 줄이는 방법은 둘입니다 — **정산을 돌려** 주문에 붙이거나, "
            "위 **👤 사용자에게 배정**으로 그 사람 재고로 넘기면 그만큼 여기서 빠집니다. "
            "아래 둘은 그게 아니라 **과거분을 계산에서 걷어낼 때** 씁니다.")

        st.markdown("##### ① 기준일 옮기기 — 권장 (데이터는 그대로)")
        st.caption("고른 날짜 **이전**에 산 영수증은 재고 계산에서 빠집니다. "
                   "영수증·공유DB 매장가는 그대로 남으므로 언제든 되돌릴 수 있습니다.")
        _c1, _c2 = st.columns([2, 3])
        _nd = _c1.date_input("이 날짜부터 재고로 계산", value=date.today(),
                             key="rs_wait_newsd")
        _c2.write(""); _c2.write("")
        if _c2.button(f"📅 기준일을 {_nd} 로 변경", key="rs_wait_setsd",
                      use_container_width=True):
            set_global_setting("settle_start_date", str(_nd))
            st.session_state['_rs_wait_msg'] = {
                'ok': True,
                'text': (f"📅 기준일을 **{_nd}** 로 바꿨습니다 — 그 이전 영수증은 "
                         "재고에서 빠집니다. (영수증 데이터는 그대로 있습니다)")}
            st.rerun()
        if _sd:
            st.caption(f"현재 기준일 **{_sd}**")

        st.divider()
        st.markdown("##### ② 영수증 삭제 — 되돌릴 수 없음")
        st.warning(
            "영수증을 **진짜로 지웁니다**. 잘못 올렸거나 중복 업로드한 날에만 쓰세요.\n\n"
            "영수증은 정산의 근거이자 공유DB 매장가의 출처입니다. 지우면 그날 정산을 "
            "다시 돌릴 수 없고, 이미 정산한 금액의 근거도 사라집니다. "
            "**단순히 목록을 비우고 싶은 것이라면 위 ①을 쓰세요.**")
        try:
            _rd = receipt_dates_with_items(limit=60) or []
        except Exception as _e:
            st.error(f"영수증 날짜 조회 실패: {_e}")
            return
        if not _rd:
            st.caption("저장된 영수증이 없습니다.")
            return
        _opts = [f"{_d} · {_c}종" for _d, _c in _rd]
        _lbl2d = {f"{_d} · {_c}종": _d for _d, _c in _rd}
        _pick = st.multiselect("지울 영수증 날짜", _opts, key="rs_wait_delrcpt")
        if _pick:
            st.markdown(f"삭제 대상 **{len(_pick)}일** — "
                        + " · ".join(_lbl2d[x] for x in _pick[:8]))
        _need = "영수증삭제"
        _typed = st.text_input(
            f"확인 — 아래 빈 칸에 {_need} 라고 직접 입력하세요",
            key="rs_wait_confirm")
        _ready = bool(_pick) and str(_typed).strip() == _need
        if st.button(f"🗑 영수증 {len(_pick)}일치 삭제", key="rs_wait_del",
                     disabled=not _ready):
            _n = 0
            for _x in _pick:
                try:
                    _n += delete_receipt_items_by_date('', _lbl2d[_x]) or 0
                except Exception:
                    continue
            st.session_state['_rs_wait_msg'] = {
                'ok': bool(_n),
                'text': (f"🗑 영수증 {len(_pick)}일치 · {_n}행을 삭제했습니다."
                         if _n else "삭제된 영수증이 없습니다.")}
            st.rerun()
        if not _ready:
            st.caption(f"날짜를 고르고 **{_need}** 를 입력해야 버튼이 켜집니다.")


def _lot_source(memo):
    """입고 memo → 사람이 읽는 출처. 무엇으로 들어온 건지 알아야 지울지 정한다."""
    _m = str(memo or '')
    if _m.startswith('영수증정산'):
        return '🧾 영수증 정산'
    if '고객 반품 재입고' in _m:
        return '📥 고객 반품'
    if _m.startswith('관리자 수동 입고'):
        return '🛠 수동 입출고'
    if _m.startswith('대량구매') or '추천건' in _m:
        return '🏷 대량구매'
    return '➕ 직접 입고' if not _m else _m[:16]


def _render_lot_undo(key_prefix="rs"):
    """영수증 정산에서 넣은 재고 입고를 되돌린다.

    key_prefix: 영수증 정산·재고 관리 두 곳에서 부른다 — 위젯 키를 갈라 둔다.

    입고는 사람이 판단해 넣는 값이라 틀릴 수 있는데, 되돌릴 방법이 화면에 없어서
    잘못 넣으면 그대로 남았다. 지운 만큼 '배정 대기'로 돌아오므로 다시 배정하면 된다.

    판매에 쓰인 lot은 지우지 않는다 — inventory_moves가 그 lot을 가리키고 있어
    지우면 '누구 재고에서 나갔는지'와 교차정산 웃돈의 근거를 잃는다.
    """
    _msg = st.session_state.pop('_rs_lot_msg', None)
    if _msg:
        (st.success if _msg.get('ok') else st.warning)(_msg.get('text', ''))

    # expander는 체크할 때마다(rerun) 닫혔다 — 열림 상태를 세션에 두는 토글로 연다
    if not st.toggle("↩️ 재고 입고 되돌리기 — 잘못 넣은 입고 취소",
                     key=f"{key_prefix}_lot_open"):
        return
    with st.container(border=True):
        try:
            # 잘못 넣는 경로는 여럿인데(영수증 정산 배정·재고 직접 입고·대량구매
            # 입고·고객 반품 재입고) 되돌리는 화면은 영수증 정산 것만 보여 줬다.
            # 전부 보여 주고, 무엇으로 들어온 것인지 '출처'로 구분한다.
            from db_inventory import find_lots, delete_lots
            lots = find_lots() or []
        except Exception as e:
            st.error(f"입고 이력 조회 실패: {e}")
            return
        if not lots:
            st.caption("입고된 재고가 없습니다.")
            return

        _dm = _disp_map()
        _dates = sorted({str(l['received_at']) for l in lots}, reverse=True)
        _pick_d = st.selectbox("입고일", ["(전체)"] + _dates, key=f"{key_prefix}_lot_date")
        _view = [l for l in lots
                 if _pick_d == "(전체)" or str(l['received_at']) == _pick_d]

        st.caption("지운 만큼 **배정 대기**로 돌아옵니다 — 다시 배정하면 됩니다. "
                   "이미 판매에 쓰인 입고는 지울 수 없습니다(근거가 사라지므로).")
        _ed = st.data_editor(
            pd.DataFrame([{
                '취소': False,
                '입고일': str(l['received_at']),
                '보유자': _dm.get(str(l['owner']), str(l['owner'])),
                '상품명': str(l['product_name'])[:30],
                '코스트코번호': str(l['product_no']),
                '출처': _lot_source(l.get('memo')),
                '입고': int(l['qty_in'] or 0),
                '남음': int(l['qty_left'] or 0),
                '판매사용': int(l.get('used') or 0),
                '결제됨': bool(int(l.get('paid') or 0)),
                '_id': int(l['id']),
            } for l in _view]),
            use_container_width=True, hide_index=True,
            key=f"{key_prefix}_lot_ed_{_pick_d}",
            disabled=['입고일', '보유자', '상품명', '코스트코번호', '입고', '남음',
                      '판매사용', '_id'],
            column_config={
                '취소': st.column_config.CheckboxColumn('취소', help='체크한 입고를 지웁니다'),
                '결제됨': st.column_config.CheckboxColumn(
                    '결제됨', help='보유자가 이미 구입비를 낸 재고(입고 때 청구했거나 본인이 '
                                  '직접 삼). 본인 주문으로 나갈 때 청구하지 않습니다. '
                                  '바꾸면 아래 저장 버튼이 나옵니다.'),
                '판매사용': st.column_config.NumberColumn(
                    '판매사용', format='%d', help='0보다 크면 지울 수 없습니다'),
                '_id': None,
            })
        # 결제됨 표시 바꾸기 — 예전 방식으로 넣었지만 따로 청구해 둔 재고 등을 바로잡는다
        _orig_paid = {int(l['id']): bool(int(l.get('paid') or 0)) for l in _view}
        _paid_chg = [r for r in _ed.to_dict('records')
                     if bool(r.get('결제됨')) != _orig_paid.get(int(r['_id']), False)]
        if _paid_chg:
            st.info(f"💳 결제됨 표시를 바꾼 입고 {len(_paid_chg)}건 — "
                    + " · ".join(f"{r['보유자']} {r['상품명'][:14]} → "
                                 f"{'결제됨' if r.get('결제됨') else '미결제'}"
                                 for r in _paid_chg[:5]))
            if st.button(f"💳 결제됨 표시 저장 ({len(_paid_chg)}건)",
                         key=f"{key_prefix}_lot_paid_save"):
                from db_inventory import set_lot_paid
                _n_ok = sum(1 for r in _paid_chg
                            if set_lot_paid(int(r['_id']), 1 if r.get('결제됨') else 0))
                st.session_state['_rs_lot_msg'] = {
                    'ok': True, 'text': f"💳 결제됨 표시 {_n_ok}건 저장했습니다."}
                st.rerun()

        _picked = [r for r in _ed.to_dict('records') if r.get('취소')]
        if not _picked:
            st.caption("되돌릴 입고를 체크하세요.")
            return

        _blocked = [r for r in _picked if int(r.get('판매사용') or 0) > 0
                    or int(r.get('남음') or 0) != int(r.get('입고') or 0)]
        if _blocked:
            st.warning(f"⚠️ {len(_blocked)}건은 이미 판매에 쓰였거나 일부 차감돼 "
                       "건너뜁니다 — **재고 관리** 탭에서 수량을 고치세요.")
        st.markdown(f"취소할 입고 **{len(_picked) - len(_blocked)}건** · "
                    f"수량 {sum(int(r['입고']) for r in _picked if r not in _blocked)}소분")

        if st.button(f"↩️ 선택한 {len(_picked)}건 입고 취소", key=f"{key_prefix}_lot_del"):
            _res = delete_lots([int(r['_id']) for r in _picked])
            _ub = {}
            if _res.get('deleted_ids'):
                # 입고 때 청구했던 구매비용도 함께 지운다(입금완료분은 남긴다)
                try:
                    _ub = _sc.unbill_stock_intake(_res['deleted_ids'])
                except Exception:
                    _ub = {}
            if _res['deleted']:
                _text = (f"↩️ 입고 {_res['deleted']}건을 취소했습니다 — "
                         "그만큼 **배정 대기**로 돌아왔습니다.")
                if _ub.get('removed'):
                    _text += f" 입고 때 넣은 구매비용 청구 {_ub['removed']}건도 지웠습니다."
                if _ub.get('kept_paid'):
                    _text += (f" ⚠️ 입금완료된 청구에 들어간 입고 청구 {len(_ub['kept_paid'])}건은 "
                              "남겨 두었습니다 — 환불·조정이 필요합니다.")
                if _res['skipped']:
                    _text += f" (건너뜀 {len(_res['skipped'])}건)"
            else:
                _text = ("취소된 입고가 없습니다 — "
                         + " / ".join(f"#{x['id']} {x['reason']}"
                                      for x in _res['skipped'][:5]))
            st.session_state['_rs_lot_msg'] = {'ok': bool(_res['deleted']), 'text': _text}
            st.rerun()


@st.fragment
def _render_history(dmap, USERNAME=''):
    """정산 이력 — 원장에 남은 것 그대로.

    예전에는 '배치'라는 별도 개념이 있었고, 배치 안에 부족분·재고분·근거분해가
    따로 저장됐다. 그러다 보니 배치 합계와 실제 청구액이 어긋났다(하루에 두 번
    돌리면 마지막 회차만 남는 식). 이제 정산 결과는 날짜×사용자 청구서 하나뿐이라
    여기 보이는 값이 곧 청구되는 값이다.
    """
    st.divider()
    _h1, _h2 = st.columns([3, 1.3])
    _h1.subheader("📚 정산 이력")
    if _h2.button("🧹 삭제된 주문 정리", key="rs_cleanup_btn",
                  help="사용자가 삭제한(더 이상 존재하지 않는) 주문을 구매 정산 내역에서 일괄 제거합니다."):
        res = cleanup_orphan_settlements()
        if res.get('removed'):
            st.success(f"✅ 삭제된 주문 {res['removed']}건을 구매 정산 내역에서 정리했습니다. "
                       f"(검사 {res['checked']}건)")
        else:
            st.info(f"정리할 항목이 없습니다. (검사 {res.get('checked', 0)}건 — 모두 유효)")

    dates = _ds.settled_dates(limit=30)
    if not dates:
        st.caption("아직 정산한 날짜가 없습니다.")
        return

    for b in dates:
        _d = str(b['settle_date'])
        _tag = ""
        if b['paid']:
            _tag += f" · 🟢 입금 {b['paid']}명"
        if b['billed']:
            _tag += f" · 🟡 미입금 {b['billed']}명"
        with st.expander(
            f"{_d} · 사용자 {b['users']}명 · 총 {fmt(int(b['total'] or 0))}원{_tag}",
            expanded=False
        ):
            invs = _ds.list_invoices(_d)
            st.dataframe(pd.DataFrame([{
                '상태': _ds.STATUS_LABEL.get(i['status'], i['status']),
                '사용자': dmap.get(i['username'], i['username']),
                '품목수': int(i['item_count'] or 0),
                '청구액(물건값)': int(i['total_amount'] or 0),
            } for i in invs]), use_container_width=True, hide_index=True,
                column_config={_k: st.column_config.NumberColumn(_k, format='%d')
                               for _k in ('청구액(물건값)',)})
            st.caption("청구액은 **물건값만**입니다 — 택배비·포장비는 별도로 청구합니다.")

            # 근거 분해 — 이 돈이 영수증 실단가인지 재고 단가인지 수동인지
            _items = _ds.get_items(_d)
            if _items:
                _basis = {}
                for _it in _items:
                    _e = _basis.setdefault(_it['username'], {})
                    _s = _ds.SOURCE_LABEL.get(_it['source'], _it['source'])
                    _c = _e.setdefault(_s, [0, 0])
                    _c[0] += 1
                    _c[1] += int(_it['amount'] or 0)
                st.markdown("**🧾 청구 근거 분해**")
                _keys = sorted({k for v in _basis.values() for k in v})
                st.dataframe(pd.DataFrame([
                    {'사용자': dmap.get(_u, _u),
                     **{_k: (f"{_v[_k][0]}건 · {fmt(_v[_k][1])}원" if _k in _v else "-")
                        for _k in _keys}}
                    for _u, _v in sorted(_basis.items())
                ]), use_container_width=True, hide_index=True)
                st.caption("**영수증** = 그날 코스트코 영수증 실단가 · **재고** = 이전 구입분 "
                           "lot 단가 · **수동/직접청구** = 관리자가 지정한 단가")

            _c1, _c2 = st.columns([3, 1])
            _c1.caption("정산을 취소하면 그날 품목과 청구서가 지워집니다. "
                        "**입금완료된 사용자는 남습니다** — 받은 돈의 근거를 지울 수 없으니까요. "
                        "취소 후 다시 매칭해 정산하면 됩니다.")
            if _c2.button("🗑 이 날짜 정산 취소", key=f"rs_del_{_d}"):
                _n_del, _kept = _ds.delete_settlement(_d)
                _msg = f"🗑 {_d} 정산 취소 — 사용자 {_n_del}명"
                if _kept:
                    _msg += (" · 입금완료라 남긴 사용자: "
                             + ", ".join(dmap.get(_u, _u) for _u in _kept))
                st.session_state['_rs_hist_msg'] = _msg
                st.rerun()

    _hm = st.session_state.pop('_rs_hist_msg', None)
    if _hm:
        st.info(_hm)

    _render_reset_panel(dmap, USERNAME)


def _render_reset_panel(dmap, USERNAME=''):
    """정산을 처음부터 다시 쌓기 위한 전체 초기화.

    날짜별 취소는 위에 있지만, 며칠치가 엉킨 상태에서는 하나씩 지우는 것이
    더 위험하다(어디까지 지웠는지 모른다). 한 번에 비우고 다시 쌓는 길을 둔다.
    되돌릴 수 없는 동작이라 이름을 직접 입력해 확인받는다.
    """
    _rm = st.session_state.pop('_rs_reset_msg', None)
    if _rm:
        (st.success if _rm.get('ok') else st.warning)(_rm.get('text', ''))

    with st.expander("🧨 정산 전체 초기화 — 처음부터 다시 쌓기", expanded=False):
        st.warning(
            "**되돌릴 수 없습니다.** 정산 품목·청구서를 비우고 각 주문의 구입가를 "
            "정산 전 값으로 되돌립니다.\n\n"
            "**남는 것** — 영수증 품목 · 공유상품 · 코스트코번호 매핑 · 발송 기록. "
            "영수증과 매핑은 정산의 *입력*이지 결과가 아니라 그대로 둡니다. "
            "비운 뒤 같은 영수증으로 다시 정산하면 됩니다.")

        try:
            _inv = _ds.list_invoices('2000-01-01', '2099-12-31')
        except Exception as _e:
            st.error(f"조회 실패: {_e}")
            return
        _paid = [i for i in _inv if i['status'] == 'paid']
        if not _inv:
            st.caption("지울 정산이 없습니다.")
        else:
            st.markdown(
                f"대상 — 청구서 **{len(_inv)}건** · 합계 "
                f"**{fmt(sum(int(i['total_amount'] or 0) for i in _inv))}원** · "
                f"날짜 {len({i['settle_date'] for i in _inv})}일")
        if _paid:
            st.info(f"🟢 입금완료 {len(_paid)}건은 기본적으로 **남깁니다** — "
                    "받은 돈의 근거를 지우면 그 입금이 무엇에 대한 것이었는지 "
                    "설명할 수 없습니다.")

        _c1, _c2 = st.columns(2)
        # 기본은 끔 — 켜 두면 사용자 재고 장부의 입고가 통째로 지워진다
        # (정산에서 재고로 쓴 입고가 '안 쓰인 것'으로 보여 같이 지워진 일이 있었다)
        _drop_lots = _c1.checkbox(
            "재고 입고도 되돌리기", value=False, key="rs_reset_lots",
            help="영수증 정산으로 넣은 재고 입고를 함께 취소합니다. "
                 "판매에 쓰인 입고는 건너뜁니다.")
        _inc_paid = _c2.checkbox(
            "입금완료분까지 전부 삭제", value=False, key="rs_reset_paid",
            help="받은 돈의 근거까지 지웁니다. 정말 전부 다시 쌓을 때만 켜세요.")

        # placeholder에 정답을 적어 두면 이미 입력된 것처럼 보여 "버튼이 안 켜진다"가 된다.
        # 확인 칸은 사람이 직접 쳐야 의미가 있으므로 회색 예시를 두지 않는다.
        _need = "초기화"
        _typed = st.text_input(
            f"확인 — 아래 빈 칸에 {_need} 라고 직접 입력하세요 (복사·붙여넣기도 됩니다)",
            key="rs_reset_confirm")
        _ready = str(_typed).strip() == _need
        if _ready:
            st.success(f"✅ 확인됨 — 아래 버튼이 켜졌습니다.")
        if st.button("🧨 전체 초기화 실행", key="rs_reset_go",
                     type="primary" if _ready else "secondary", disabled=not _ready):
            try:
                _res = _ds.reset_all(include_paid=_inc_paid, restore_cost=True,
                                     drop_lots=_drop_lots)
            except Exception as _e:
                st.session_state['_rs_reset_msg'] = {
                    'ok': False, 'text': f"❌ 초기화 실패: {_e}"}
                st.rerun()
            _t = (f"🧨 초기화 완료 — 품목 {_res['items']}건 · 청구서 {_res['invoices']}건 삭제 · "
                  f"구입가 {_res['restored']}건 복원")
            if _res.get('lots'):
                _t += f" · 재고 입고 {_res['lots']}건 취소"
            if _res.get('deposit_returned'):
                _t += f" · 예치금 차감 {_res['deposit_returned']}건 반환"
            if _res.get('kept_paid'):
                _t += (" · 입금완료라 남긴 것: "
                       + ", ".join(f"{d} {dmap.get(u, u)}"
                                   for d, u in _res['kept_paid'][:5]))
            _t += "\n\n같은 영수증으로 다시 정산하면 됩니다."
            st.session_state['_rs_reset_msg'] = {'ok': True, 'text': _t}
            st.session_state.pop('rs_alloc', None)
            st.session_state.pop('rs_sticky', None)
            st.rerun()
        if not _ready:
            st.caption(f"안전을 위해 **{_need}** 를 입력해야 버튼이 켜집니다. "
                       "(칸이 비어 있으면 버튼은 회색입니다)")


def _n(s):
    return str(s or '').strip()


def _name_id(dm, u):
    """보유자 표시 — '김미진 (sandyjin)'. 이름만 보이면 동명이인·아이디 대조가 안 된다."""
    _d = str(dm.get(u, u) or u).strip()
    return f"{_d} ({u})" if _d != u else u


def _row_rd(v):
    """표 '영수증일' 칸 → 'YYYY-MM-DD'. 빈 칸·NaN·형식이 틀린 값은 ''(보조값으로 채움)."""
    import re as _re
    _m = _re.match(r'\s*(\d{4})[-./](\d{1,2})[-./](\d{1,2})', str(v or ''))
    return f"{_m.group(1)}-{int(_m.group(2)):02d}-{int(_m.group(3)):02d}" if _m else ''
