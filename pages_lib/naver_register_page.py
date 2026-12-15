"""🛍 네이버 등록 페이지 — pages_lib 자동 추출."""
import os
import io
import sys
import json
import subprocess
import sqlite3
from datetime import datetime, timedelta

import streamlit as st
import pandas as pd
import pricing
import plotly.graph_objects as go
try:
    import plotly.express as px
except ImportError:
    px = None

from db import (
    init_auth_db, hash_pw, check_login, get_global_setting, set_global_setting,
    register_user, get_pending_users, approve_user, reject_user, get_all_users,
    add_user, delete_user, change_password, get_user_info,
    create_session, get_session_user, delete_session,
    get_shared_products, upsert_shared_product, delete_shared_product, upsert_shared_store_price,
    get_user_db, init_user_db, get_setting, set_setting, get_all_settings, get_all_products,
    upsert_user_private, get_all_products_merged, upsert_product,
    get_product_detail,
    save_daily_orders, get_daily_orders, save_order_history, search_order_history,
    save_receipt_items, get_recent_receipt_items, delete_receipt_items_by_date, get_receipt_dates,
    get_date_range_stats, get_monthly_stats, get_product_ranking, get_saved_dates,
    get_dashboard_kpi, get_daily_profit_trend, get_week_best_products,
    get_price_history_monthly, save_price_changes_to_history, get_price_change_history,
    add_keyword_tracking, get_keyword_trackings, delete_keyword_tracking,
    save_rank_result, get_rank_history, get_latest_ranks,
    get_daily_ranks_in_month, get_yearly_rank_history, delete_trackings_bulk,
    get_rank_drops,
    AUTH_DB,
)
from services import (
    match_product_to_db, match_shared_product,
    update_product_info_from_orders, update_product_shipping_fees, update_product_sale_price,
    detect_price_changes, build_price_alert_msg,
    parse_costco_receipt_pdf, match_receipt_to_orders,
    match_receipt_to_naver_products, apply_receipt_pno_updates,
    decrypt_excel, read_excel_auto,
    _token_score,
)
from utils import (
    fmt, to_id_str, extract_pack_qty, clean_name, has_meaningful_char,
    get_ngrams, calc_match_score, MIN_MATCH_SCORE, get_week_range, get_month_range,
)
from ui_theme import (
    COLORS, CHART_COLORS, hero_section, section_header,
    kpi_card, chart_card_open, chart_card_close, quick_action_buttons,
)

try:
    import naver_api
    HAS_NAVER_API = True
except ImportError:
    HAS_NAVER_API = False
    naver_api = None

try:
    import naver_register_service
except ImportError:
    naver_register_service = None

def _save_costco_price(username, is_admin, costco_no, costco_name, price,
                       naver_no='', naver_name='', barcode=''):
    """사진등록으로 알게 된 '코스트코 상품번호 ↔ 매장가'를 제품가격 DB에 남긴다.

    사진등록은 가격사진에서 코스트코 상품번호와 매장가를 읽어 놓고도 그 값을
    어디에도 저장하지 않았다. 그래서 그 상품 주문이 들어와도 매입가를 못 찾아
    구매내역 정산이 0원으로 나왔다(9/4 기준 36건 중 20건).

    · 공유 제품가격 DB: 이미 있으면 가격만 갱신(upsert). split_qty는 건드리지
      않는다 — None이 '유지' 의미다(관리자가 지정한 소분수가 리셋되면 안 된다).
    · 일반 사용자는 receipt_date 가드가 걸려 더 최신 매장가를 덮지 못한다.
      관리자만 force_store로 덮어쓴다.
    · 사용자 제품DB에도 네이버번호 ↔ 코스트코번호를 남겨 다음 주문이 번호로 붙게 한다.
    반환: 화면에 보여줄 한 줄 (없으면 '')
    """
    from datetime import datetime as _dt
    _cno = str(costco_no or '').strip()
    _pr = int(price or 0)
    _nm = str(costco_name or '').strip()
    if not (_cno and _pr > 0 and _nm):
        return ''
    try:
        from services import is_costco_pno
        if not is_costco_pno(_cno):
            return ''
    except Exception:
        pass
    _today = _dt.now().strftime("%Y-%m-%d")
    _out = []
    try:
        _bc = ''.join(ch for ch in str(barcode or '') if ch.isdigit())
        upsert_shared_store_price(
            costco_name=_nm, keyword=_nm, price=_pr, product_no=_cno,
            updated_by=username, receipt_date=_today, force_store=bool(is_admin),
            source='photo-reg', barcode=(_bc or None))
        _out.append(f"💰 제품가격 DB 등록 — {_cno} {fmt(_pr)}원"
                    + (f" · 바코드 {_bc}" if _bc else ""))
    except Exception as _e:
        return f"⚠️ 제품가격 DB 저장 실패: {_e}"
    if naver_no:
        try:
            upsert_user_private(username, _nm, _nm, naver_origin_pno=str(naver_no))
        except Exception:
            pass
    return " · ".join(_out)


def _load_json_preset(username, key):
    """settings에 JSON으로 저장된 프리셋(배송·혜택) 읽기. 상품DB 탭이 저장한 것과 동일 키."""
    from db import get_setting
    try:
        return json.loads(get_setting(username, key) or "{}")
    except Exception:
        return {}


def _save_json_preset(username, key, val):
    from db import set_setting
    set_setting(username, key, json.dumps(val))


def _delivery_label(d):
    """배송 프리셋 → 한 줄 요약. expander 제목에 현재 설정을 그대로 보여준다."""
    _lbl = naver_api.FEE_TYPE_LABELS.get(d['fee_type'], d['fee_type'])
    if d['fee_type'] == 'FREE':
        if d['ship_cost']:
            _lbl += " (택배비 %s원 판매가 포함)" % format(d['ship_cost'], ',')
    elif d['fee_type'] == 'UNIT_QUANTITY_PAID':
        _lbl += " %s원 / %d개마다" % (format(d['base_fee'], ','), d['repeat_quantity'])
    elif d['fee_type'] == 'CONDITIONAL_FREE':
        _lbl += " %s원 (%s원 이상 무료)" % (format(d['base_fee'], ','),
                                          format(d['free_conditional_amount'], ','))
    else:
        _lbl += " %s원" % format(d['base_fee'], ',')
    _area = ""
    if d.get('jeju_fee') or d.get('island_fee'):
        _area = " · 제주 +%s / 도서산간 +%s" % (format(int(d.get('jeju_fee') or 0), ','),
                                            format(int(d.get('island_fee') or 0), ','))
    return "%s · %s%s" % (_lbl, naver_api.DELIVERY_COMPANIES.get(d['company'], d['company']), _area)


def _render_benefit_box(USERNAME, kp="phbn"):
    """🎁 구매/리뷰 혜택 — 등록 화면에서 바로 고친다. 반환: 0이 아닌 항목만.

    왜 필요했나: 값은 '제품 DB' 탭 > 혜택 일괄 적용에서만 고칠 수 있고 여기선
    조용히 읽어 쓰기만 했다. 등록 직전에 무엇이 걸리는지 볼 수 없어, 포인트가
    빠진 채로 올라간 걸 나중에 알고 상품 수만큼 일괄 적용을 다시 돌려야 했다.
    저장 위치는 배송 프리셋과 같은 사용자 설정(naver_benefit_preset)이라
    상품 DB 탭과 같은 값을 본다.
    """
    _saved = _load_json_preset(USERNAME, 'naver_benefit_preset')
    with st.expander("🎁 구매/리뷰 혜택 (스마트스토어 포인트)",
                     expanded=not bool(_saved)):
        st.caption("등록 시점에 함께 걸립니다 — 나중에 '혜택 일괄 적용'을 다시 "
                   "돌리지 않아도 됩니다. 0은 지급 안 함입니다.")
        _new = {}
        _cols = st.columns(3)
        for _i, _bk in enumerate(naver_api.BENEFIT_KEYS):
            _new[_bk] = _cols[_i % 3].number_input(
                naver_api.BENEFIT_LABELS.get(_bk, _bk),
                min_value=0, max_value=100000, step=10,
                value=int(_saved.get(_bk) or 0), key=f"{kp}_bn_{_bk}")
        if not any(_new.values()):
            st.info("모두 0 — 혜택 없이 등록됩니다.")
        _c1, _c2 = st.columns([1, 2])
        if _c1.button("💾 혜택 저장", key=f"{kp}_bn_save"):
            _save_json_preset(USERNAME, 'naver_benefit_preset', _new)
            st.success("저장했습니다 — 다음 등록부터 기본값이 됩니다.")
            st.rerun()
        if _saved and _c2.button("🧹 혜택 설정 지우기", key=f"{kp}_bn_clear"):
            _save_json_preset(USERNAME, 'naver_benefit_preset', {})
            st.warning("혜택 설정을 지웠습니다.")
            st.rerun()
    # 저장을 안 눌러도 이번 등록에는 화면 값이 쓰인다(배송 설정과 동일).
    return {_k: _v for _k, _v in _new.items() if _v}


def _render_photo_delivery(USERNAME, kp="phdv"):
    """사진등록 건별 배송 설정. 저장된 프리셋이 기본값이고, 이 건만 바꿀 수 있다.

    왜 필요했나: 사진등록만 shipping_fee=0을 하드코딩해 넘겨서, 다른 경로가
    쓰는 naver_delivery_preset과 무관하게 **항상 무료배송**으로 등록됐다.
    반환: merge_delivery를 통과한 배송 dict (register_product의 'delivery').
    """
    _saved = naver_api.merge_delivery(_load_json_preset(USERNAME, 'naver_delivery_preset'))
    with st.expander("🚚 배송 설정  ·  현재: " + _delivery_label(_saved), expanded=False):
        st.caption("기본값은 상품DB 탭의 '🚚 배송 설정'입니다. 여기서 바꾸면 **이번 등록 건에만** 적용됩니다.")
        _types = list(naver_api.FEE_TYPES)
        _c1, _c2 = st.columns(2)
        _ft = _c1.selectbox(
            "배송비 유형", _types,
            index=_types.index(_saved['fee_type']) if _saved['fee_type'] in _types else 0,
            format_func=lambda t: naver_api.FEE_TYPE_LABELS.get(t, t), key=f"{kp}_type")
        _codes = list(naver_api.DELIVERY_COMPANIES.keys())
        _comp = _c2.selectbox(
            "택배사", _codes,
            index=_codes.index(_saved['company']) if _saved['company'] in _codes else 0,
            format_func=lambda c: f"{naver_api.DELIVERY_COMPANIES[c]} ({c})", key=f"{kp}_comp")

        _ship_cost, _base_fee = 0, 0
        _repeat_qty = int(_saved['repeat_quantity'])
        _free_amt = int(_saved['free_conditional_amount'])
        _f1, _f2 = st.columns(2)
        if _ft == 'FREE':
            _ship_cost = _f1.number_input(
                "택배비 (참고용)", min_value=0, max_value=50000, step=500,
                value=int(_saved['ship_cost']), key=f"{kp}_ship",
                help="사진등록의 판매가 공식에는 이 값이 더해지지 않습니다. "
                     "무료배송으로 낼 거면 위 '네이버 판매가'에 직접 반영하세요.")
        else:
            _base_fee = _f1.number_input(
                "구매자 부담 배송비", min_value=10, max_value=50000, step=500,
                value=max(10, int(_saved['base_fee'] or 3000)), key=f"{kp}_base")
            if _ft == 'UNIT_QUANTITY_PAID':
                _repeat_qty = _f2.number_input(
                    "반복부과 수량", min_value=1, max_value=100, step=1,
                    value=max(1, int(_saved['repeat_quantity'])), key=f"{kp}_rep",
                    help="이 수량마다 배송비를 다시 부과합니다 (예: 2 → 2개당 3,000원).")
            elif _ft == 'CONDITIONAL_FREE':
                _free_amt = _f2.number_input(
                    "무료 조건금액", min_value=0, max_value=1000000, step=1000,
                    value=int(_saved['free_conditional_amount']), key=f"{kp}_free")

        _e1, _e2 = st.columns(2)
        _return_fee = _e1.number_input("반품 배송비", min_value=0, max_value=50000, step=500,
                                       value=int(_saved['return_fee']), key=f"{kp}_ret")
        _exchange_fee = _e2.number_input("교환 배송비", min_value=0, max_value=50000, step=500,
                                         value=int(_saved['exchange_fee']), key=f"{kp}_exc")

        _a1, _a2 = st.columns(2)
        _jeju_fee = _a1.number_input("제주 추가 배송비", min_value=0, max_value=50000, step=500,
                                     value=int(_saved['jeju_fee']), key=f"{kp}_jeju")
        _island_fee = _a2.number_input("제주 외 도서산간 추가 배송비", min_value=0, max_value=50000,
                                       step=500, value=int(_saved['island_fee']), key=f"{kp}_island")

        _new = naver_api.merge_delivery({
            'ship_cost': int(_ship_cost), 'fee_type': _ft, 'base_fee': int(_base_fee),
            'repeat_quantity': int(_repeat_qty), 'free_conditional_amount': int(_free_amt),
            'return_fee': int(_return_fee), 'exchange_fee': int(_exchange_fee),
            'company': _comp,
            'jeju_fee': int(_jeju_fee), 'island_fee': int(_island_fee),
        })
        if _ft == 'FREE':
            st.warning("⚠️ 무료배송입니다 — 판매가에 택배비가 포함돼 있지 않으면 "
                       "판매 건마다 택배비만큼 손해입니다. 위 '네이버 판매가'를 확인하세요.")
        if st.button("💾 이 설정을 기본 배송 설정으로 저장", key=f"{kp}_save"):
            _save_json_preset(USERNAME, 'naver_delivery_preset', _new)
            st.success("✅ 저장했습니다 — 이후 모든 등록 경로에 적용됩니다.")
            st.rerun()
    return _new


def _render_margin_calc(kp, cost_default, ship_default, box_default, margin_default,
                        customer_ship_default=0, sale_init=None, cost_help=""):
    """🧮 마진계산기 — 판매가·고객배송비 입력칸을 이 안에서 만든다.

    마진금액 = 판매가 + 고객배송비 − 판매수수료 − 배송비수수료 − 택배비 − 포장비 − 매입가.
    · 매입가는 호출자가 가격 DB에서 찾아 넘긴다(이 건만 고칠 수 있다).
    · 판매가를 역산해 칸에 다시 채우는 건 **마진율을 바꿀 때뿐**이다(on_change).
      매입가·택배비·포장비·고객배송비를 고치면 판매가는 그대로 두고 마진금액·
      마진율만 다시 계산된다. 예전엔 이 칸들도 판매가를 덮어써서, 택배비만 고쳐도
      사람이 정한 판매가가 바뀌었다.
    · sale_init: 첫 표시 판매가. None이면 마진율로 계산(신규 등록). 기존 상품
      수정처럼 현재가로 시작해야 할 때만 넘긴다.
    kp에 상품 식별자를 넣어야 한다 — 고정 key면 다른 상품을 골라도 앞 상품 값이 남는다.
    반환: margin_breakdown dict (+ 'margin_pct' 입력값). 호출자는 ['sale']·['customer_ship']을
    등록에 쓴다.
    """
    _ss = st.session_state
    _k = {n: f"{kp}_mc_{n}" for n in ('cost', 'cship', 'ship', 'box', 'rate', 'sale')}
    _init = {'cost': max(0, int(cost_default or 0)),
             'cship': max(0, int(customer_ship_default or 0)),
             'ship': max(0, int(ship_default or 0)),
             'box': max(0, int(box_default or 0)),
             'rate': float(margin_default or 0)}
    for _n, _v in _init.items():
        _ss.setdefault(_k[_n], _v)

    def _calc():
        return pricing.sale_for_margin(_ss[_k['cost']], _ss[_k['rate']], _ss[_k['ship']],
                                       _ss[_k['box']], _ss[_k['cship']])

    def _recalc():
        _ss[_k['sale']] = _calc()

    if _k['sale'] not in _ss:
        _ss[_k['sale']] = int(sale_init) if sale_init is not None else _calc()

    with st.container(border=True):
        st.markdown("**🧮 마진계산기**")
        # -- 1행: 나가는 돈(원가) --
        _m1, _m2, _m3 = st.columns(3)
        _m1.number_input("매입가", min_value=0, step=100, key=_k['cost'],
                         help=cost_help or None)
        _m2.number_input("택배비", min_value=0, step=100, key=_k['ship'],
                         help="택배사에 내는 실제 원가입니다. 바꿔도 판매가는 그대로입니다.")
        _m3.number_input("포장비", min_value=0, step=50, key=_k['box'])

        _b = pricing.margin_breakdown(_ss[_k['sale']], _ss[_k['cost']], _ss[_k['ship']],
                                      _ss[_k['box']], customer_ship=_ss[_k['cship']])
        _b['margin_pct'] = float(_ss[_k['rate']])
        _pct = pricing.NAVER_FEE_RATE * 100
        _spct = pricing.NAVER_SHIP_FEE_RATE * 100
        # 실제로 통장에 꽂히는 돈. 판매가에서 수수료를 뗀 뒤라야 남는지 안 남는지
        # 감이 온다 - 판매가만 보면 매입가보다 높아 보여도 역마진인 경우가 있다.
        _b['settle'] = _b['sale'] - _b['fee']
        _b['settle_ship'] = _b['customer_ship'] - _b['ship_fee']
        _s1, _s2 = st.columns(2)
        _s1.metric(f"정산금액 (판매수수료 {_pct:g}% 제외)", f"{fmt(_b['settle'])}원",
                   delta=f"-{fmt(_b['fee'])}원", delta_color="inverse")
        _s2.metric(f"고객택배비 정산금액 (배송비수수료 {_spct:g}% 제외)",
                   f"{fmt(_b['settle_ship'])}원",
                   delta=(f"-{fmt(_b['ship_fee'])}원" if _b['customer_ship'] else "무료배송"),
                   delta_color="inverse")

        # -- 2행: 들어오는 돈 --
        _n1, _n2 = st.columns(2)
        _n1.number_input("네이버 판매가", min_value=0, step=100, key=_k['sale'],
                         help="직접 정하세요. 아래 마진율을 바꿀 때만 자동으로 다시 채워집니다.")
        _n2.number_input("고객 배송비", min_value=0, step=500, key=_k['cship'],
                         help="구매자가 내는 배송비입니다. 무료배송이면 0. "
                              "네이버는 이 금액에도 정산 수수료를 뗍니다.")

        # -- 3행: 목표 마진율(입력) -> 마진금액(결과) --
        _r1, _r2 = st.columns([1, 2])
        _r1.number_input("목표 마진율 % (판매가 대비)", min_value=0.0, max_value=80.0, step=1.0,
                         key=_k['rate'], on_change=_recalc,
                         help="바꾸면 이 마진율에 맞춰 위 판매가를 다시 채웁니다. "
                              "오른쪽 마진금액·%는 지금 판매가로 계산한 실제 값입니다.")
        _col = "#d32f2f" if _b['margin'] < 0 else "#2e7d32"
        _r2.markdown(
            "<div style='padding-top:1.9em'>마진금액 "
            f"<span style='color:{_col};font-size:1.45em;font-weight:700'>"
            f"{fmt(_b['margin'])}원</span> "
            f"<span style='color:{_col}'>(판매가 대비 {_b['margin_rate']:.1f}%)</span></div>",
            unsafe_allow_html=True)

        _ship_part = (f"+ 고객배송비 {fmt(_b['customer_ship'])} " if _b['customer_ship'] else "")
        _ship_fee_part = (f"− 배송비수수료({_spct:g}%) {fmt(_b['ship_fee'])} "
                          if _b['customer_ship'] else "")
        st.caption(f"판매가 {fmt(_b['sale'])} {_ship_part}"
                   f"− 판매수수료({_pct:g}%) {fmt(_b['fee'])} {_ship_fee_part}"
                   f"− 택배비 {fmt(_b['ship'])} − 포장비 {fmt(_b['box'])} "
                   f"− 매입가 {fmt(_b['cost'])}")
        if _b['cost'] <= 0:
            st.caption("⚠️ 가격 DB에 매입가가 없습니다 — 직접 넣으면 판매가가 계산됩니다.")
        elif _b['margin'] < 0:
            st.caption("🔻 역마진입니다 — 이 가격으로 팔면 건마다 손해입니다.")
    return _b


# app.py 라우터에서 주입되는 cached wrapper들
cached_shared_products = None
cached_user_products = None
cached_merged = None
invalidate_data_cache = None


def _set_cache_helpers(shared_fn, user_fn, merged_fn, invalidate_fn, **kwargs):
    global cached_shared_products, cached_user_products, cached_merged, invalidate_data_cache
    cached_shared_products = shared_fn
    cached_user_products = user_fn
    cached_merged = merged_fn
    invalidate_data_cache = invalidate_fn


def render(USERNAME: str, IS_ADMIN: bool, settings: dict):
    """🛍 네이버 등록 탭 렌더링."""
    def _gs(k, default=""):
        return settings.get(k) or default
    api_id = _gs("api_client_id")
    api_secret = _gs("api_client_secret")
    channel_seller_id = _gs("channel_seller_id")
    excel_pw = _gs("excel_password")

    st.header("🛍 네이버 스마트스토어 상품 등록")

    # ── 🛍 사용자별 등록 집계 (관리자) ─────────────────────────────
    #   관리자가 등록 작업을 하는 곳이 여기다. 누가 몇 개 올렸는지 보려고
    #   관리자 탭으로 옮겨 다니지 않게 같은 표를 접어서 붙인다.
    #   (표 코드는 관리자 탭과 _naver_reg_panel을 공유 — 한쪽만 고쳐지는 일 방지)
    #   ※ 아래 API 키 게이트보다 위에 둔다 — 관리자는 대행등록만 하고 본인
    #     스토어 토큰이 없는 경우가 많아, 게이트 밑에 두면 st.stop()에 걸려
    #     집계를 영영 못 본다. 이 표는 DB만 읽으므로 키와 무관하다.
    if IS_ADMIN:
        with st.expander("🛍 사용자별 네이버 등록 집계 · 건별 로그", expanded=False):
            from pages_lib import _naver_reg_panel
            _naver_reg_panel.render(key_prefix="nvlog_nr", nested=True, editable=True)

    # ── 🔑 공용 AI 키 (관리자 전용) — 내 키를 넣으면 모든 사용자가 이 키로 사진등록 메뉴 사용 ──
    #   ※ 네이버 API 키 게이트(st.stop)보다 위에 둔다 — 관리자 본인 스토어 키가 없으면
    #     이 칸이 아예 안 보여 공용 키를 넣을 방법이 없었다(11/24).
    if IS_ADMIN:
        with st.expander("🔑 공용 AI 키 (관리자 전용 — 모든 사용자 공용)", expanded=not (get_global_setting('gemini_api_key') or get_global_setting('anthropic_api_key'))):
            _gk_cur = get_global_setting('anthropic_api_key') or ''
            _gkc1, _gkc2 = st.columns([3, 1])
            _gk_in = _gkc1.text_input(
                "Anthropic API 키 (공용)", value=_gk_cur, type="password", key="nr_global_aikey",
                help="여기에 내 Anthropic 키를 넣으면, 모든 사용자가 이 키로 '사진+가격사진 신상품 등록' "
                     "메뉴를 사용합니다. (강제 통일 — 본인 키가 있어도 공용 키 사용 / AI 비용은 이 키로 청구)")
            _gkc2.metric("공용키 상태", "✅ 설정됨" if _gk_cur else "미설정")
            st.caption("⚙️ 강제 통일 모드 — 공용 키가 설정되면 **모든 사용자가 본인 키와 상관없이 이 공용 키**를 "
                       "사용합니다. (공용 키 미설정 시에만 각자 본인 키로 폴백)")
            if _gk_in.strip() != _gk_cur:
                set_global_setting('anthropic_api_key', _gk_in.strip())
                if _gk_in.strip():
                    st.success("✅ 공용 AI 키 저장 — 이제 모든 사용자에게 이 메뉴가 열립니다.")
                else:
                    st.info("공용 AI 키 해제됨.")
                st.rerun()

            # Gemini 공용키 — 사진 판독은 Gemini 우선(비용 약 1/5)이라 여기에 넣어두면
            #   Claude 크레딧과 무관하게 전 사용자 판독이 돌아간다.
            _gg_cur = get_global_setting('gemini_api_key') or ''
            _ggc1, _ggc2 = st.columns([3, 1])
            _gg_in = _ggc1.text_input(
                "Gemini API 키 (공용)", value=_gg_cur, type="password", key="nr_global_gkey",
                placeholder="AIza...",
                help="발급: aistudio.google.com/apikey (무료 등급 있음). "
                     "사진 판독·상품명 생성에 Gemini를 우선 사용합니다.")
            _ggc2.metric("Gemini 공용키", "✅ 설정됨" if _gg_cur else "미설정")
            if _gg_in.strip() != _gg_cur:
                set_global_setting('gemini_api_key', _gg_in.strip())
                st.success("✅ 공용 Gemini 키 저장" if _gg_in.strip() else "공용 Gemini 키 해제됨")
                st.rerun()

    if not HAS_NAVER_API:
        st.error("naver_api.py 없음 — 관리자에게 문의하세요.")
        st.stop()
    if not api_id or not api_secret:
        st.warning("⚙️ 설정 탭에서 네이버 API 키를 먼저 입력하세요."
                   + ("  (관리자 본인 스토어에 등록하지 않는다면 위 집계만 보셔도 됩니다)"
                      if IS_ADMIN else ""))
        st.stop()

    # 🏷 인증대상 아님 — 카페24 대행등록과 같은 전역 설정(naver_cert_exclude). 이 메뉴의
    #   모든 등록(상품DB·사진 등록·카페24 연동)이 naver_api.register_product에서 이 값을 따른다.
    _nr_cert_cur = (get_global_setting('naver_cert_exclude') or '1') == '1'
    if IS_ADMIN:
        _nr_cert = st.checkbox(
            "🏷 인증 대상 카테고리면 '인증대상 아님'으로 표시해 등록 (KC·어린이·친환경·생활화학)",
            value=_nr_cert_cur, key="nr_cert_ex",
            help="네이버가 '인증정보 필요'로 거부한 상품만 '인증대상 아님'을 표시해 한 번 더 "
                 "등록합니다(스마트스토어센터의 '대상 아님' 체크와 같음). 인증과 무관한 상품에는 "
                 "붙지 않고, 생활화학 신고번호가 있는 세제류는 신고번호로 등록합니다. "
                 "⚠️ 실제 인증 대상 상품을 '아님'으로 표시하면 판매자 책임입니다. "
                 "카페24 대행등록·대기열 등록과 같은 설정입니다.")
        if _nr_cert != _nr_cert_cur:
            set_global_setting('naver_cert_exclude', '1' if _nr_cert else '0')
    elif _nr_cert_cur:
        st.caption("🏷 인증 대상 카테고리 상품은 '인증대상 아님'으로 표시해 등록됩니다 (관리자 설정).")

    import json as _nr_json, re as _nr_re
    _nr_all   = cached_merged(USERNAME)
    _nr_unreg = [p for p in _nr_all if not p.get("naver_product_no")]
    _nr_reg   = [p for p in _nr_all if p.get("naver_product_no")]

    # ── 네이버 등록 한도(관리자 설정) — 막히기 전에 미리 보여준다 ──
    #   한도에 걸리면 등록 버튼이 '한도 초과'로만 실패해 이유를 알 수 없다.
    try:
        from db_naver_reg import naver_reg_quota as _nv_quota
        _nvq = _nv_quota(USERNAME)
    except Exception:
        _nvq = {'limit': 0}
    if _nvq.get('limit'):
        if _nvq.get('blocked'):
            st.error(f"🚫 네이버 등록 한도 소진 — 누적 {_nvq['used']}/{_nvq['limit']}개. "
                     "관리자에게 한도 상향을 요청하세요. (등록 버튼이 실패합니다)")
        else:
            st.caption(f"🛍 네이버 등록 한도: **{_nvq['used']} / {_nvq['limit']}**개 사용 "
                       f"(남은 {_nvq['remaining']}개)")

    # ── 통계 ────────────────────────────────────────────────────────
    _CART_MAX = 30
    _st1, _st2, _st3, _st4 = st.columns(4)
    _st1.metric("전체",    f"{len(_nr_all)}개")
    _st2.metric("등록완료", f"{len(_nr_reg)}개")
    _st3.metric("미등록",   f"{len(_nr_unreg)}개")
    _nr4_cart = st.session_state.get("nr4_cart", [])
    _st4.metric("장바구니", f"{len(_nr4_cart)}/{_CART_MAX}개",
                delta="준비됨" if _nr4_cart else None)

    # 장바구니가 있으면 상단에 일괄 등록 버튼 노출
    if _nr4_cart:
        _cart_c1, _cart_c2, _cart_c3 = st.columns([3, 1, 1])
        _cart_c1.info(
            f"🛒 장바구니 {len(_nr4_cart)}개 준비됨 — "
            f"네이버 카테고리 {len({item['cat_name'].split(' > ')[-1] for item in _nr4_cart})}개에 분산"
        )
        if _cart_c2.button("🚀 일괄 등록", key="nr4_cart_reg", type="primary",
                           use_container_width=True):
            st.session_state["nr4_do_register"] = True
            st.rerun()
        if _cart_c3.button("🗑 비우기", key="nr4_cart_clear", use_container_width=True):
            st.session_state.pop("nr4_cart", None)
            st.rerun()
    st.divider()

    # ── 카테고리 경로(A>B>C>D) → 네이버 리프카테고리ID 공용 변환 ──
    def _nr_resolve_leaf(path):
        _leaf = str(path).split(">")[-1].strip()
        if not _leaf:
            return None, None
        _cr, _ = naver_api.search_naver_categories(api_id, api_secret, _leaf)
        if not _cr:
            return None, None
        _pt = set(str(path).replace(">", " ").replace("/", " ").split())
        _best, _bs = None, -1
        for _c in _cr:
            _ct = set(str(_c.get('full_name', '')).replace(">", " ").replace("/", " ").split())
            _s = len(_pt & _ct)
            if _s > _bs:
                _bs, _best = _s, _c
        return (_best.get('id'), _best.get('full_name')) if _best else (None, None)

    # ── 📷 제품사진 + 가격사진으로 신상품 등록 (건별) ──
    #   AI 키: 관리자 공용키(전역) 우선(강제 통일). 공용키가 설정되면 본인 키가 있어도 공용키 사용.
    #   공용키 미설정 시에만 본인 키로 폴백.
    _ph_aikey = get_global_setting('anthropic_api_key') or _gs('anthropic_api_key')
    #   사진 판독은 Gemini 우선(비용 약 1/5) → 실패/의심 시 Claude 폴백 (ai_service.ai_vision)
    _ph_gkey = get_global_setting('gemini_api_key') or _gs('gemini_api_key')
    _ph_oc = _gs('naver_open_client_id'); _ph_os = _gs('naver_open_client_secret')

    def _ph_mt(_f):
        _m = getattr(_f, 'type', None) or ''
        if str(_m).startswith('image/'):
            return _m
        _e = _f.name.rsplit('.', 1)[-1].lower()
        return {'png': 'image/png', 'webp': 'image/webp', 'gif': 'image/gif'}.get(_e, 'image/jpeg')

    def _ph_upload_cdn(_f):
        """업로드 파일 → 네이버 CDN URL."""
        if not _f:
            return None
        import tempfile, os as _oscd
        _ex = {'image/png': '.png', 'image/webp': '.webp'}.get(_ph_mt(_f), '.jpg')
        _fd, _tp = tempfile.mkstemp(suffix=_ex); _oscd.close(_fd)
        with open(_tp, 'wb') as _w:
            _w.write(_f.getvalue())
        # 공통 상단/하단 배너 — 가로로 긴 이미지라 크롭 금지(비율 유지).
        _u, _ = naver_api.upload_product_image(api_id, api_secret, _tp, square=False)
        try: _oscd.remove(_tp)
        except Exception: pass
        return _u

    # ── 공통 상세 이미지(상단·하단) + 상세HTML 빌더 ──
    _top_img = _gs('naver_detail_top_img'); _bottom_img = _gs('naver_detail_bottom_img')

    def _food_info_html(d):
        """식품 표시사항 dict → 상세페이지용 '제품 상세정보' 표 HTML. 빈 값 행은 생략."""
        if not d:
            return ""
        import html as _hm
        import re as _rem

        def _cell(v):
            # <br>·개행은 실제 줄바꿈으로 보존, 나머지 텍스트만 escape (문자 그대로 <br> 노출 방지).
            _s = _rem.sub(r'(?i)<\s*br\s*/?\s*>', '\n', str(v))
            return '<br>'.join(_hm.escape(_p.strip()) for _p in _s.split('\n') if _p.strip())

        _rows = [
            ("식품유형", d.get("food_type")), ("내용량", d.get("volume")),
            ("원재료명", d.get("ingredients")), ("보관방법", d.get("storage")),
            ("원산지", d.get("origin")), ("제조사", d.get("manufacturer")),
            ("수입원", d.get("importer")), ("소비기한", d.get("expiration")),
            ("열량", d.get("calories")), ("영양성분", d.get("nutrition")),
        ]
        _tr = []
        for _lbl, _val in _rows:
            _v = str(_val or "").strip()
            if not _v:
                continue
            _tr.append(
                '<tr>'
                '<th style="background:#f5f5f5;border:1px solid #ddd;padding:10px 12px;'
                'text-align:center;width:25%;font-weight:700;color:#333;word-break:keep-all">'
                f'{_hm.escape(_lbl)}</th>'
                '<td style="border:1px solid #ddd;padding:10px 12px;text-align:left;'
                f'width:75%;color:#333;line-height:1.6;word-break:keep-all;overflow-wrap:anywhere">{_cell(_v)}</td></tr>')
        if not _tr:
            return ""
        return ('<div style="max-width:720px;margin:24px auto 8px;padding:0 12px">'
                '<div style="font-size:20px;font-weight:800;text-align:center;'
                'padding:12px 0;color:#222">제품 상세정보</div>'
                '<table style="width:100%;table-layout:fixed;border-collapse:collapse;font-size:15px">'
                '<colgroup><col style="width:25%"><col style="width:75%"></colgroup>'
                + ''.join(_tr) + '</table></div>')

    def _build_detail(name, imgs, desc="", food_html=""):
        """상세HTML: [공통상단] + 상품명 + [제품설명] + 제품이미지들 + [제품정보표] + [공통하단]."""
        _p = []
        if _top_img:
            _p.append(f'<img src="{_top_img}" style="max-width:100%;display:block;margin:0 auto">')
        _p.append(f'<div style="font-size:32px;font-weight:800;text-align:center;'
                  f'padding:20px 12px;line-height:1.35">{name}</div>')
        if desc and str(desc).strip():
            import html as _htmlmod
            _safe = _htmlmod.escape(str(desc).strip()).replace('\n', '<br>')
            _p.append(f'<div style="font-size:17px;line-height:1.75;text-align:center;'
                      f'padding:4px 16px 22px;color:#333">{_safe}</div>')
        for _u in imgs:
            _p.append(f'<img src="{_u}" style="max-width:100%;display:block;'
                      f'margin:0 auto 20px;border:1px solid #cccccc">')
        if food_html:
            _p.append(food_html)
        if _bottom_img:
            _p.append(f'<img src="{_bottom_img}" style="max-width:100%;display:block;margin:0 auto">')
        return '<div style="text-align:center">' + ''.join(_p) + '</div>'

    def _wrap_common(inner):
        """기존 상세HTML(inner) 위·아래에 공통 상단/하단 이미지만 감쌈 (카페24 상세 보존용)."""
        _p = []
        if _top_img:
            _p.append(f'<img src="{_top_img}" style="max-width:100%;display:block;margin:0 auto">')
        _p.append(inner or '')
        if _bottom_img:
            _p.append(f'<img src="{_bottom_img}" style="max-width:100%;display:block;margin:0 auto">')
        return ''.join(_p)

    def _cafe24_imgs_to_cdn(html, max_n=15):
        """카페24 상세HTML에서 <img> URL 추출 → 네이버 CDN 업로드 → CDN URL 리스트.
        (c) 이미지형: 편집 가능한 이미지 블록으로 재구성용."""
        import re as _reimg
        _srcs = _reimg.findall(r'''<img[^>]+src=["']([^"']+)["']''', html or '', _reimg.I)
        _out = []
        for _s in _srcs[:max_n]:
            _s = _s.strip()
            if not _s.startswith('http'):
                continue
            # 카페24 상세이미지 — 비율 유지(정사각 크롭 시 상하 잘림).
            _u, _ = naver_api.upload_product_image(api_id, api_secret, _s, square=False)
            if _u:
                _out.append(_u)
        return _out

    def _cafe24_detail(mode, name, rep_cdn, description):
        """카페24 상세 생성. mode='a': 카페24 상세 그대로+공통 / mode='c': 이미지형(편집 쉬움)."""
        if mode == 'c':
            _imgs = _cafe24_imgs_to_cdn(description)
            return _build_detail(name, _imgs or [rep_cdn])
        return _wrap_common(description or f"<p>{name}</p>")

    with st.expander("🖼 공통 상세 이미지 설정 (모든 상품 상단·하단에 자동 삽입)", expanded=False):
        st.caption("상단 이미지 = 상품명 위 / 하단 이미지 = 제품사진 다음. 한 번 저장하면 이후 등록되는 모든 상품 상세에 공통 삽입됩니다.")
        _dc1, _dc2 = st.columns(2)
        if _top_img:
            _dc1.image(_top_img, caption="현재 상단 공통", width=160)
        if _bottom_img:
            _dc2.image(_bottom_img, caption="현재 하단 공통", width=160)
        _up_top = _dc1.file_uploader("상단 공통 이미지 (교체)", accept_multiple_files=False, key="detail_top_up")
        _up_bot = _dc2.file_uploader("하단 공통 이미지 (교체)", accept_multiple_files=False, key="detail_bot_up")
        _sd1, _sd2 = st.columns(2)
        if _sd1.button("💾 공통 이미지 저장", key="save_detail_imgs", type="primary", use_container_width=True):
            _msgs = []
            with st.spinner("네이버 CDN 업로드 중..."):
                if _up_top:
                    _u = _ph_upload_cdn(_up_top)
                    if _u:
                        # 옛 상단 주소 기록 — 카페24 화면의 기존 상품 일괄 교체가 이걸로 찾는다
                        if _top_img:
                            import json as _json_th
                            try:
                                _th = _json_th.loads(_gs('naver_detail_top_img_history') or '[]')
                            except Exception:
                                _th = []
                            if _top_img not in _th:
                                _th.append(_top_img)
                            set_setting(USERNAME, 'naver_detail_top_img_history',
                                        _json_th.dumps(_th[-20:]))
                        set_setting(USERNAME, 'naver_detail_top_img', _u); _msgs.append('상단')
                if _up_bot:
                    _u = _ph_upload_cdn(_up_bot)
                    if _u:
                        set_setting(USERNAME, 'naver_detail_bottom_img', _u); _msgs.append('하단')
            if _msgs:
                st.success(f"✅ 공통 {'·'.join(_msgs)} 이미지 저장 완료"); st.rerun()
            else:
                st.warning("업로드할 이미지를 선택하세요.")
        if _sd2.button("🗑 공통 이미지 해제", key="clear_detail_imgs", use_container_width=True):
            set_setting(USERNAME, 'naver_detail_top_img', '')
            set_setting(USERNAME, 'naver_detail_bottom_img', '')
            st.success("공통 이미지 해제됨"); st.rerun()

    if not (_ph_aikey or _ph_gkey):
        st.info("ℹ️ AI 사진 등록 메뉴는 Anthropic 또는 Gemini 키가 있어야 표시됩니다. "
                + ("위 🔑 공용 AI 키에 내 키를 넣으면 모든 사용자에게 열립니다."
                   if IS_ADMIN else "관리자가 공용 키를 설정하면 사용할 수 있습니다."))

    # 관리자 공용 AI 키를 쓰는 기능이라 관리자만 — 다른 사용자는 새 화면(/m/naver-register)을 쓴다.
    #   새 화면은 AI 사용량이 사용자별로 기록돼 월말 포장 관리 › AI비로 청구되고 월 한도도 걸린다(12/7).
    import ai_access as _aa
    _ph_open = _aa.is_open(USERNAME, IS_ADMIN, 'photo')   # 관리자 + '📷 사진으로 상품등록'을 연 사용자(12/7, 상세페이지 제작과 별개)
    if (_ph_aikey or _ph_gkey) and not _ph_open:
        # 승인 전 사용자 — 여기서 바로 사용 요청. 관리자가 입금 확인 후 관리자 › 사용자 목록에서 연다(12/7).
        with st.expander("📷 제품사진 + 가격사진으로 신상품 등록 — 🔒 관리자 승인 필요", expanded=False):
            st.markdown("사진만 올리면 AI가 상품명·가격·카테고리·상세페이지를 채워 등록하는 기능입니다. "
                        "관리자 공용 AI를 쓰므로 **사용 요청 → 관리자 안내에 따라 입금 → 관리자가 열어 드립니다.** "
                        "열린 뒤 쓴 AI 비용은 월말 정산 때 AI비로 함께 청구됩니다.")
            _req_at = _aa.kind_status(USERNAME, kind='photo')['requested_at']
            if _req_at:
                st.success(f"📩 {_req_at}에 사용 요청했습니다 — 관리자가 열어 주면 이 메뉴가 바로 열립니다.")
            elif st.button("📩 사용 요청하기", key="photo_reg_req_btn", type="primary"):
                _aa.request(USERNAME, 'photo')
                st.rerun()
    if (_ph_aikey or _ph_gkey) and _ph_open:
        with st.expander("📷 제품사진(여러 장) + 가격사진으로 신상품 등록 (건별)", expanded=False):
            if not (_ph_oc and _ph_os):
                st.info("카테고리 자동판단에 **네이버 Open API(쇼핑검색)** 키가 필요합니다. (설정 탭)")
            # 마진율은 아래 마진계산기에서만 정한다. 예전엔 여기에도 입력칸이 있었는데
            # 그 식(매입가x(1+마진%)/0.945)이 택배비/포장비를 빼먹어, 계산기와 수천 원씩
            # 어긋났다. 실측: 매입가 10,000 마진 10%에서 위 식은 11,640원(역마진 -1,300),
            # 계산기는 14,560원(정상 +1,459). 두 숫자가 다르면 어느 쪽이 맞는지 알 수 없다.
            _ph_margin = int(_gs('cafe24_naver_margin') or 10)
            # 등록이 끝나면 사진 칸을 비운다(11/11 '등록한 사진이 그대로 남아 일일이 삭제').
            #   Streamlit 업로더는 값을 지울 수 없어 key 뒤 번호를 바꿔 새 칸으로 만든다.
            _ph_done = st.session_state.pop('_ph_done_msg', None)
            if _ph_done:
                st.success(_ph_done + " — 사진·입력칸을 비웠습니다. 다음 상품을 올리세요.")
            _phn = int(st.session_state.get('_ph_up_n', 0))
            _uc1, _uc2 = st.columns(2)
            _prod_imgs = _uc1.file_uploader("① 제품 사진들 (여러 장 — 첫 장이 대표이미지)",
                                            accept_multiple_files=True, key=f"ph_prod_{_phn}")
            _price_img = _uc2.file_uploader("② 가격 사진 (코스트코 가격표)", accept_multiple_files=False,
                                            key=f"ph_price_{_phn}")
            _label_img = st.file_uploader("③ 표시사항(라벨) 사진 — 식품 상세정보(내용량·원재료·보관·영양성분) 자동입력용 (선택)",
                                          accept_multiple_files=False, key=f"ph_label_{_phn}")
            if _prod_imgs and len(_prod_imgs) > 1:
                # 🔀 사진 순서 — 끌어서 바꾼다. 맨 앞이 대표이미지. 이후 미리보기·등록 모두 이 순서.
                _lbl = [f"{i + 1}. {im.name}" for i, im in enumerate(_prod_imgs)]
                _order = None
                try:
                    from streamlit_sortables import sort_items
                    with _uc1:
                        st.caption("🔀 끌어서 순서를 바꾸세요 — 맨 앞이 대표이미지")
                        _order = sort_items(_lbl, key=f"ph_sort_{_phn}_{len(_lbl)}")
                except Exception:
                    # 부품이 없으면 번호로 정한다
                    _ord_txt = _uc1.text_input("사진 순서 (번호를 쉼표로, 예: 3,1,2)", key=f"ph_ord_{_phn}",
                                               placeholder=",".join(str(i + 1) for i in range(len(_lbl))))
                    try:
                        _ix = [int(x) - 1 for x in _ord_txt.replace(' ', '').split(',') if x]
                        if sorted(_ix) == list(range(len(_lbl))):
                            _order = [_lbl[i] for i in _ix]
                    except ValueError:
                        _order = None
                if _order and len(_order) == len(_lbl):
                    _by = dict(zip(_lbl, _prod_imgs))
                    _prod_imgs = [_by[x] for x in _order if x in _by]
            if _prod_imgs:
                _uc1.image([im for im in _prod_imgs[:9]], width=90,
                           caption=["대표"] + [str(i + 2) for i in range(len(_prod_imgs[:9]) - 1)])
                if _uc1.checkbox("🔲 1000×1000 변환 미리보기 (네이버에 올라가는 실제 형태)", key="ph_sq_prev"):
                    _sq_imgs = []
                    for _im in _prod_imgs[:9]:
                        _b = naver_api.resize_square_bytes(_im.getvalue())
                        if _b:
                            _sq_imgs.append(_b)
                    if _sq_imgs:
                        _uc1.image(_sq_imgs, width=90)
                        _uc1.caption("↑ 가운데 기준 정사각 크롭된 모습 = 네이버 등록 대표/추가 이미지")
            if _price_img:
                _uc2.image(_price_img, width=150)
            st.caption("제품사진 = 리스팅 이미지(여러 장: 대표+추가) + 상품명·카테고리 / "
                       "가격사진 = 코스트코가 판독 → 마진 붙여 판매가 산정.")

            if st.button("🔎 사진 분석 (미리보기)", type="primary", key="ph_analyze",
                         disabled=not (_prod_imgs and _price_img), use_container_width=True):
                import ai_service
                with st.spinner("제품사진·가격사진 분석 중..."):
                    _i1, _e1 = ai_service.analyze_product_photo(_ph_aikey, _prod_imgs[0].getvalue(), _ph_mt(_prod_imgs[0]), gemini_key=_ph_gkey)
                    _i2, _e2 = ai_service.analyze_price_tag(_ph_aikey, _price_img.getvalue(), _ph_mt(_price_img), gemini_key=_ph_gkey)
                if _e1 or not _i1:
                    st.error(f"제품사진 분석 실패: {_e1}")
                elif _e2 or not _i2:
                    st.error(f"가격사진 분석 실패: {_e2}")
                else:
                    _nm = _i1.get('name') or _i2.get('product_name', '')
                    _cost = int(_i2.get('price') or 0)
                    # 계산기(pricing.sale_for_margin)와 같은 식 - 택배비/포장비까지 본다.
                    _sale = pricing.sale_for_margin(
                        _cost, _ph_margin, int(_gs('shipping_cost') or 2000),
                        int(_gs('box_cost') or 300))
                    _cid = None; _cfull = ''; _cinfo = {}
                    if _nm:
                        # ① 네이버 모델 검색(브랜드+상품명) → ② AI 추정 + 로컬 카테고리 캐시
                        _mq = " ".join(x for x in [(_i1.get('brand') or '').strip(), _nm] if x)
                        _cid, _cfull, _ = naver_api.suggest_category_for_name(
                            _mq, api_id, api_secret, ai_key=_ph_aikey,
                            extra_terms=[_i1.get('category') or ''], info=_cinfo)
                    if not _cid and _i1.get('category'):
                        _cr2, _ = naver_api.search_naver_categories(api_id, api_secret, _i1['category'])
                        if _cr2:
                            _cid, _cfull = _cr2[0]['id'], _cr2[0]['full_name']
                    # 새 상품 분석 시 이전 제품의 편집값·태그 초기화 (위젯 생성 전이라 안전)
                    for _rk in ('ph_en', 'ph_es', 'ph_ec', 'ph_costco_no', 'ph_desc',
                                'ph_sq_prev', '_ph_tags', '_ph_tags_info', 'ph_tag_editor',
                                '_ph_food', '_ph_seo', '_ph_en_pending'):
                        st.session_state.pop(_rk, None)
                    st.session_state['_ph_pv'] = {
                        'name': _nm, 'cost': _cost, 'sale': _sale,
                        'cat_id': str(_cid or ''), 'cat_full': _cfull or '',
                        'cat_src': (f"🔍 네이버 모델 '{_cinfo.get('model', '')[:30]}'에서 가져옴"
                                    if _cinfo.get('source') == 'model'
                                    else ("⚠️ AI 추정 — 맞는지 확인하세요" if _cid else "")),
                        'origin': _i1.get('origin', '국산'), 'brand': _i1.get('brand', ''),
                        'costco_no': str((_i2 or {}).get('product_no', '') or ''),
                        # 네이버 '속성'(브랜드·제조사·모델명)·용량 — 사진 판독값
                        'manufacturer': _i1.get('manufacturer', '') or _i1.get('brand', ''),
                        'model_name': _i1.get('model_name', ''),
                        'volume': _i1.get('volume', ''),
                        # 가격사진에서 읽은 바코드 — 제품가격 DB에 함께 저장한다
                        'barcode': (_i2 or {}).get('barcode', ''),
                    }
                    # ── SEO 상품명 자동 적용 ──
                    #  사진에서 읽은 이름은 '검색용'이 아니라 '표기용'이라 그대로 등록하면
                    #  롱테일 노출을 통째로 버린다. 검색광고 키가 있으면 여기서 바로
                    #  연관검색어를 조회해 저검색 키워드를 앞단에 배치한 이름으로 교체한다.
                    #  (원본명은 name_raw로 보존 → 미리보기에서 1클릭 되돌리기)
                    _adk0 = _gs('naver_ad_api_key'); _ads0 = _gs('naver_ad_secret')
                    _adc0 = _gs('naver_ad_customer_id')
                    if _nm and _adk0 and _ads0 and _adc0:
                        with st.spinner("연관검색어 분석 → 저검색 키워드 앞단 배치..."):
                            _sres, _serr0 = naver_api.keyword_seo_name(
                                _adk0, _ads0, _adc0, _nm, ai_key=_ph_aikey,
                                category=(_cfull or _i1.get('category') or ''),
                                front_max=200, n_front=3, gemini_key=_ph_gkey,
                                brand=_i1.get('brand', ''),
                                model_name=_i1.get('model_name', ''))
                        if _sres and _sres.get('name') and _sres['name'] != _nm:
                            st.session_state['_ph_pv']['name_raw'] = _nm
                            st.session_state['_ph_pv']['name'] = _sres['name']
                            st.session_state['_ph_seo'] = _sres
                        elif _serr0:
                            st.session_state['_ph_pv']['seo_err'] = str(_serr0)[:80]

            _pv = st.session_state.get('_ph_pv')
            if _pv:
                # SEO 재생성/적용으로 정해진 상품명을 위젯 생성 '전에' 주입 (Streamlit 규칙)
                if '_ph_en_pending' in st.session_state:
                    st.session_state['ph_en'] = st.session_state.pop('_ph_en_pending')
                st.markdown(f"**미리보기** — 코스트코가 {fmt(_pv['cost'])}원 → "
                            f"네이버 판매가 **{fmt(_pv['sale'])}원** "
                            f"(기준 마진 {_ph_margin}% — 아래 🧮 마진계산기에서 조정)")
                _en = st.text_input("상품명", value=_pv['name'], key="ph_en")

                # SEO 자동적용 결과 안내 + 원본↔SEO 1클릭 토글
                if _pv.get('name_raw'):
                    _sfront = ", ".join((st.session_state.get('_ph_seo') or {}).get('front') or [])
                    _rc1, _rc2 = st.columns([3, 1])
                    if str(_en).strip() == str(_pv['name_raw']).strip():
                        _rc1.caption(f"🔑 사진 판독 원본명 사용 중 · SEO 제안: {_pv['name']}")
                        _btn_lbl, _btn_to = "🔑 SEO명 적용", _pv['name']
                    else:
                        _rc1.caption(f"🔑 SEO 자동적용 — 앞단 저검색 키워드: **{_sfront or '-'}**"
                                     f"  ·  사진 판독 원본: {_pv['name_raw']}")
                        _btn_lbl, _btn_to = "↩ 원본명으로", _pv['name_raw']
                    if _rc2.button(_btn_lbl, key="ph_seo_revert", use_container_width=True):
                        st.session_state['_ph_en_pending'] = _btn_to
                        st.rerun()
                elif _pv.get('seo_err'):
                    st.caption(f"🔑 SEO 자동적용 실패 — {_pv['seo_err']} "
                               "(아래 '상품명 SEO 키워드'에서 다시 시도할 수 있습니다)")

                # ── 🔑 상품명 SEO 키워드 — 검색량 분석해 저검색(≤N) 키워드를 앞단 배치 ──
                with st.expander("🔑 상품명 SEO 키워드 (검색량 분석 → 저검색 키워드 앞단 배치)"
                                 + ("  ·  ✅ 자동적용됨" if _pv.get('name_raw') else ""),
                                 expanded=False):
                    _adk = _gs('naver_ad_api_key'); _ads = _gs('naver_ad_secret')
                    _adc = _gs('naver_ad_customer_id')
                    if not (_adk and _ads and _adc):
                        st.info("검색광고 API 키가 필요합니다 (설정 탭 > 📊 네이버 검색광고 API).")
                    else:
                        _sc1, _sc2, _sc3 = st.columns([1.4, 1, 1])
                        _fmax = _sc2.number_input("앞단 기준 검색량 이하", value=200, step=50,
                                                  min_value=50, key="ph_seo_fmax")
                        _nfront = _sc3.number_input(
                            "앞단 키워드 수", value=3, min_value=1, max_value=5, step=1,
                            key="ph_seo_nfront",
                            help="상품명 앞단에 넣을 연관검색 키워드 개수 (기본 3개). 뒤에 대표어가 붙습니다.")
                        if _sc1.button("🔍 키워드 분석", key="ph_seo_go",
                                       use_container_width=True):
                            import naver_api as _na
                            with st.spinner("연관키워드 검색량 조회 중..."):
                                _seed = str(st.session_state.get('ph_en') or _pv['name']).strip()
                                _res, _serr = _na.keyword_seo_name(
                                    _adk, _ads, _adc, _seed, ai_key=_ph_aikey,
                                    category=_pv.get('cat_full', ''), front_max=int(_fmax),
                                    n_front=int(_nfront), gemini_key=_ph_gkey,
                                    brand=_pv.get('brand', ''),
                                    model_name=_pv.get('model_name', ''))
                            if _serr and not (_res or {}).get('candidates'):
                                st.warning(f"키워드 조회 실패: {_serr}")
                            else:
                                st.session_state['_ph_seo'] = _res
                                st.rerun()

                        _seo = st.session_state.get('_ph_seo')
                        if _seo:
                            if _seo.get('name'):
                                _pc1, _pc2 = st.columns([3, 1])
                                _pc1.markdown(f"**AI 제안 상품명**\n\n{_seo['name']}")
                                if _pc2.button("이 상품명 적용", key="ph_seo_apply",
                                               use_container_width=True):
                                    st.session_state['_ph_en_pending'] = _seo['name']
                                    st.rerun()
                            _hnt = ", ".join(_seo.get('hints') or [])
                            if _hnt:
                                _srcs = _seo.get('sources') or {}
                                _srct = " + ".join(f"{k} {v}" for k, v in _srcs.items())
                                st.caption(f"🔎 조회 검색어: **{_hnt}**"
                                           + (f"  ·  수집 {_srct}" if _srct else "")
                                           + (f"  ·  {_seo.get('dropped', 0)}개 제외"
                                              if _seo.get('dropped') else ""))
                            # 왜 빠졌는지 — 결과가 이상할 때 프롬프트/규칙을 고칠 근거
                            _rej = _seo.get('rejected') or []
                            if _rej:
                                _why = {'form': '형태·상태 다름', 'other': '다른 상품',
                                        'broad': '상위 분류어', 'use': '용도 다름',
                                        'ingr': '재료·맛 다름', 'brand': '타 브랜드',
                                        'info': '정보성', 'deal': '거래성'}
                                with st.expander(f"🚫 제외된 키워드 {len(_rej)}개 (사유)",
                                                 expanded=False):
                                    st.dataframe(
                                        pd.DataFrame([
                                            {"키워드": r.get('키워드'),
                                             "사유": _why.get(str(r.get('사유')), r.get('사유') or '-')}
                                            for r in _rej[:60]]),
                                        use_container_width=True, hide_index=True)
                            st.caption("체크한 키워드를 앞단부터 넣어 상품명을 다시 만듭니다.  "
                                       "⬆️ = 저검색 앞단추천 · 🎯 = 대표어(최고검색)")
                            _picked = []
                            for _ci, _c in enumerate((_seo.get('candidates') or [])[:15]):
                                _tg = {'front': '⬆️', 'rep': '🎯', 'mid': '　'}.get(_c['band'], '　')
                                if st.checkbox(
                                        f"{_tg} {_c['키워드']}  "
                                        f"(검색 {_c['총검색량']:,} · 경쟁 {_c['경쟁도'] or '-'})",
                                        value=(_c['band'] == 'front'), key=f"ph_seo_kw_{_ci}"):
                                    _picked.append(_c['키워드'])
                            if st.button("✅ 선택 키워드로 상품명 재생성", key="ph_seo_regen",
                                         use_container_width=True, disabled=not _picked):
                                import naver_api as _na
                                with st.spinner("상품명 재생성 중..."):
                                    _seed2 = str(st.session_state.get('ph_en') or _pv['name']).strip()
                                    _res2, _ = _na.keyword_seo_name(
                                        _adk, _ads, _adc, _seed2, ai_key=_ph_aikey,
                                        category=_pv.get('cat_full', ''), manual_kw=_picked,
                                        gemini_key=_ph_gkey,
                                        brand=_pv.get('brand', ''),
                                        model_name=_pv.get('model_name', ''))
                                st.session_state['_ph_en_pending'] = _res2['name']
                                st.session_state['_ph_seo'] = {**_seo, 'name': _res2['name']}
                                st.rerun()
                _dgc1, _dgc2 = st.columns([1, 3])
                if _dgc1.button("🤖 AI 상세설명 생성", key="ph_desc_gen",
                                use_container_width=True, disabled=not _prod_imgs):
                    import ai_service
                    with st.spinner("상품 사진 분석 → 상세설명 작성 중..."):
                        _dtxt, _derr = ai_service.generate_product_description(
                            _ph_aikey, _prod_imgs[0].getvalue(), _ph_mt(_prod_imgs[0]),
                            _en.strip(), _pv.get('cat_full', ''), gemini_key=_ph_gkey)
                    if _dtxt:
                        st.session_state['ph_desc'] = _dtxt.strip()
                        st.rerun()
                    else:
                        st.warning(f"상세설명 생성 실패: {_derr}")
                _dgc2.caption("사진·상품명 기반 상세설명 자동 작성 → 아래에서 자유롭게 수정")
                _desc = st.text_area(
                    "제품 설명 (상세페이지 상품명 하단에 표시)", key="ph_desc", height=120,
                    placeholder="예: 코스트코 프리미엄 커피 원액 260mL x 3개입 / 시그니처 캐러멜향 … "
                                "(또는 위 🤖 버튼으로 자동 생성)")

                # ── 🍱 식품 표시사항(라벨) 자동입력 → 상세페이지 제품정보 표 ──
                _fgc1, _fgc2 = st.columns([1, 3])
                if _fgc1.button("🍱 라벨 분석 → 제품정보", key="ph_food_gen",
                                use_container_width=True, disabled=_label_img is None):
                    import ai_service
                    with st.spinner("표시사항(라벨) 분석 중 — 내용량·원재료·보관·영양성분..."):
                        _fdd, _fderr = ai_service.analyze_food_label(
                            _ph_aikey, _label_img.getvalue(), _ph_mt(_label_img),
                            gemini_key=_ph_gkey)
                    if _fdd:
                        st.session_state['_ph_food'] = _fdd
                        st.rerun()
                    else:
                        st.warning(f"라벨 분석 실패: {_fderr}")
                _fgc2.caption("③ 라벨 사진을 올리고 누르면 제품정보가 상세페이지에 표로 삽입됩니다.")
                _food = st.session_state.get('_ph_food')
                if _food and any(_food.values()):
                    with st.expander("🍱 추출된 제품 정보 (상세페이지 표로 삽입)", expanded=True):
                        _flabels = [('food_type', '식품유형'), ('volume', '내용량'),
                                    ('ingredients', '원재료명'), ('storage', '보관방법'),
                                    ('origin', '원산지'), ('manufacturer', '제조사'),
                                    ('importer', '수입원'), ('expiration', '소비기한'),
                                    ('calories', '열량'), ('nutrition', '영양성분')]
                        for _fk, _flbl in _flabels:
                            if _food.get(_fk):
                                st.markdown(f"- **{_flbl}**: {_food[_fk]}")
                        if st.button("🗑 제품정보 제거", key="ph_food_clear"):
                            st.session_state.pop('_ph_food', None)
                            st.rerun()

                # 판매가는 아래 🧮 마진계산기에서 정한다 (마진율 → 자동 계산, 수정 가능)
                _ecols = st.columns(2)
                _ec = _ecols[0].text_input("카테고리ID (자동판단)", value=_pv['cat_id'],
                                           key="ph_ec", help=f"{_pv['cat_full'] or '카테고리 자동판단 실패 — 직접 입력'}")
                if _pv['cat_full']:
                    st.caption(f"📂 {_pv['cat_full']}"
                               + (f"  ·  {_pv['cat_src']}" if _pv.get('cat_src') else ""))
                # 틀렸으면 여기서 검색해 바로 고른다(카테고리ID를 외워 칠 필요 없음)
                _csc1, _csc2 = _ecols[1].columns([3, 1])
                _ckw = _csc1.text_input("카테고리 검색", key="ph_catkw", placeholder="예: 장갑, 우동, 소바",
                                        label_visibility="collapsed")
                if _csc2.button("🔍", key="ph_catbtn") and _ckw.strip():
                    st.session_state['_ph_catres'] = naver_api.search_naver_categories(
                        api_id, api_secret, _ckw.strip())[0] or []
                _ccr = st.session_state.get('_ph_catres') or []
                if _ccr:
                    _copts = ["— 고르면 카테고리ID에 들어갑니다 —"] + [f"{c['id']} — {c['full_name']}" for c in _ccr]
                    _csel = _ecols[1].selectbox("검색 결과", _copts, key="ph_catsel",
                                                label_visibility="collapsed")
                    if _csel != _copts[0]:
                        _nid, _nfull = _csel.split(" — ", 1)
                        if _nid.strip() != _pv['cat_id']:
                            _pv['cat_id'], _pv['cat_full'] = _nid.strip(), _nfull.strip()
                            _pv['cat_src'] = "✋ 직접 고름"
                            st.session_state.pop('ph_ec', None)
                            st.session_state.pop('_ph_catres', None)
                            st.session_state.pop('ph_catsel', None)
                            st.rerun()

                # ── 코스트코 상품번호 = 판매자 자체코드(sellerManagementCode) — 필수 ──
                _costco_no = st.text_input(
                    "코스트코 상품번호 (판매자 자체코드) *", value=_pv.get('costco_no', ''),
                    key="ph_costco_no",
                    help="네이버 sellerManagementCode로 등록됩니다. 가격사진에서 자동 판독된 값 — 틀리면 수정하세요.")
                if not _costco_no.strip():
                    st.warning("⚠️ 코스트코 상품번호가 비어 있습니다 — 입력해야 등록됩니다.")

                # ── 🏷 상품 속성 (브랜드·제조사·모델명·용량) ────────────────
                #   네이버 detailAttribute.naverShoppingSearchInfo 로 등록된다.
                #   비워두면 그 항목만 빠지고, 라벨 사진을 읽었으면 그 값이 우선 채워진다.
                _lbl_food = st.session_state.get('_ph_food') or {}
                _ac1, _ac2, _ac3 = st.columns(3)
                _brand_in = _ac1.text_input(
                    "브랜드", value=str(_pv.get('brand', '') or ''), key="ph_brand",
                    help="네이버 상품 '속성 > 브랜드'로 등록됩니다.")
                _maker_in = _ac2.text_input(
                    "제조사", value=str(_lbl_food.get('manufacturer')
                                    or _pv.get('manufacturer', '') or ''), key="ph_maker",
                    help="라벨 사진을 읽었으면 그 제조사가 기본값입니다.")
                _model_in = _ac3.text_input(
                    "모델명", value=str(_pv.get('model_name', '') or ''), key="ph_model",
                    help="용량/수량을 뺀 제품명. 비우면 상품명이 쓰입니다.")
                _vol_in = st.text_input(
                    "용량/중량 *", value=str(_lbl_food.get('volume')
                                          or _pv.get('volume', '') or ''), key="ph_volume",
                    help="필수. 상품명 끝과 상품정보제공고시(내용량)에 들어갑니다. "
                         "상품명에 이미 같은 규격이 있으면 중복해서 붙지 않습니다. "
                         "네이버 카테고리 속성(용량 항목)은 커머스API에 속성 조회가 없어 자동 선택이 불가합니다.")

                # ── 용량/수량은 상품명 필수 ─────────────────────────────
                #   예전엔 이 입력이 식품고시(내용량)에만 반영되고 상품명에는
                #   안 들어갔다. 용량을 고쳐도 상품명은 그대로였다.
                import ai_service as _ai_vol
                _vol_eff = (_vol_in or '').strip()
                _name_final = _ai_vol.ensure_volume_in_name(_en.strip(), _vol_eff)
                if not _vol_eff:
                    st.error("⚠️ 용량/중량은 필수입니다 — 네이버 상품명에 용량·수량이 "
                             "들어가야 합니다. 입력해야 등록 버튼이 열립니다.")
                elif _name_final != _en.strip():
                    st.warning(f"ℹ️ 상품명에 용량/수량이 없어 등록 시 뒤에 붙습니다 → "
                               f"**{_name_final}**")
                else:
                    st.caption(f"✅ 상품명에 용량/수량 포함됨 — 등록될 상품명: {_name_final}")

                # ── 🏷 AI 연관태그 (생성 → 검토 → 등록) ─────────────────
                st.markdown("**🏷 연관태그 (검색 노출용 · 최대 10개)**")
                _adc = (_gs('naver_ad_api_key'), _gs('naver_ad_secret'), _gs('naver_ad_customer_id'))
                _tgc1, _tgc2 = st.columns([1, 2])
                if _tgc1.button("🤖 AI 태그 10개 생성", key="ph_tag_gen", use_container_width=True):
                    with st.spinner("AI 후보 → 태그사전 검증 → 제한태그 제거..."):
                        _tags, _tinfo = naver_api.build_seller_tags(
                            api_id, api_secret, _ph_aikey,
                            _en.strip(), _pv.get('cat_full', ''), _en.strip(),
                            ad_creds=_adc if all(_adc) else None,
                        )
                    st.session_state['_ph_tags'] = _tags
                    st.session_state['_ph_tags_info'] = _tinfo
                    if not _tags:
                        st.warning(f"검증된 사전 태그 없음 (후보 {_tinfo.get('candidates',0)}개). "
                                   + (f"오류: {_tinfo['err']}" if _tinfo.get('err')
                                      else "상품명을 더 일반적인 키워드로 바꿔 재시도해보세요."))
                if not all(_adc):
                    _tgc2.caption("💡 설정 탭에 검색광고 API 키 넣으면 **검색량순** 정렬. 지금은 관련도순.")

                _sel_tags = []
                _cur_tags = st.session_state.get('_ph_tags') or []
                if _cur_tags:
                    _volmap = (st.session_state.get('_ph_tags_info', {}) or {}).get('volumes', {}) or {}
                    _tdf = pd.DataFrame([
                        {"사용": True, "태그": t["text"],
                         "월검색량": int(_volmap.get(t["text"], 0)), "태그ID": t.get("code")}
                        for t in _cur_tags
                    ])
                    _ed = st.data_editor(
                        _tdf, key="ph_tag_editor", hide_index=True, use_container_width=True,
                        num_rows="dynamic",
                        column_config={
                            "사용": st.column_config.CheckboxColumn("사용", default=True),
                            "태그": st.column_config.TextColumn("태그", required=True),
                            "월검색량": st.column_config.NumberColumn("월검색량", disabled=True),
                            "태그ID": st.column_config.NumberColumn(
                                "태그ID", disabled=True,
                                help="사전 등록 태그 ID(숫자 有 = 검색 반영). 빈 값 = 직접입력 태그."),
                        },
                    )
                    st.caption("체크 해제=제외 · 행 추가=직접입력 태그(ID 없음) · 등록 시 체크된 것만 반영.")
                    try:
                        for _r in _ed.to_dict("records"):
                            _txt = str(_r.get("태그") or "").strip()
                            if _r.get("사용") and _txt:
                                _e = {"text": _txt}
                                _cd = _r.get("태그ID")
                                if _cd not in (None, "", 0) and not pd.isna(_cd):
                                    _e["code"] = int(_cd)
                                _sel_tags.append(_e)
                    except Exception:
                        _sel_tags = [{"code": t.get("code"), "text": t["text"]} for t in _cur_tags]

                # ── 🚚 배송 설정 (프리셋 기본값 · 이 건만 변경 가능) ──
                _ph_delivery = _render_photo_delivery(USERNAME)
                # 배송 설정 뒤에 둬야 유료/무료 선택이 고객 배송비에 반영된다.
                # 새 사진을 분석하면 매입가 기본값이 바뀌어야 하므로 key에 판독값을 넣는다.
                _ph_cship = (int(_ph_delivery.get('base_fee') or 0)
                             if _ph_delivery.get('fee_type') != 'FREE' else 0)
                # 매입가는 가격 DB 우선 — 없으면(신상품) 가격사진 판독가
                _ph_cno = str(_costco_no or '').strip()
                _ph_dbp = next((p for p in _nr_all if _ph_cno
                                and str(p.get('product_no') or '').strip() == _ph_cno), None)
                _ph_dbcost = pricing.purchase_cost(_ph_dbp) if _ph_dbp else 0
                _ph_mc = _render_margin_calc(
                    f"ph_{_ph_cno}_{int(_pv['cost'] or 0)}_{_ph_cship}",
                    _ph_dbcost or _pv['cost'], _gs('shipping_cost') or 2000,
                    _gs('box_cost') or 300, _ph_margin, customer_ship_default=_ph_cship,
                    cost_help=(f"가격 DB 값입니다 (가격사진 판독가 {fmt(_pv['cost'])}원)."
                               if _ph_dbcost else "가격 DB에 없어 가격사진 판독가를 씁니다."))
                _es = int(_ph_mc['sale'])
                # 계산기에서 정한 마진율을 저장한다 - 다음 건의 기준값이 된다.
                # (예전엔 상단 입력칸을 분석 시점에 저장했는데, 그 칸을 없앴다)
                if int(_ph_mc.get('margin_pct') or 0) != _ph_margin:
                    set_setting(USERNAME, 'cafe24_naver_margin',
                                str(int(_ph_mc.get('margin_pct') or 0)))
                # 계산기에서 고객 배송비를 바꿨으면 실제 등록 배송비에도 반영한다
                if int(_ph_mc['customer_ship']) != _ph_cship:
                    _cs = int(_ph_mc['customer_ship'])
                    _ph_delivery = naver_api.merge_delivery({
                        **_ph_delivery,
                        'fee_type': ('FREE' if _cs <= 0 else
                                     ('PAID' if _ph_delivery.get('fee_type') == 'FREE'
                                      else _ph_delivery.get('fee_type'))),
                        'base_fee': _cs})
                    st.caption("🚚 계산기의 고객 배송비로 등록합니다: " + _delivery_label(_ph_delivery))
                # 혜택(리뷰포인트) 프리셋도 다른 등록 경로와 동일하게 함께 건다.
                _ph_benefits = _render_benefit_box(USERNAME)

                # 버튼이 왜 꺼졌는지 바로 위에 보여 준다 — 경고가 화면 위쪽에만 있으면 못 찾는다
                _ec_s = _ec.strip()
                _ph_missing = [m for ok, m in [
                    (bool(_prod_imgs), "제품 사진"),
                    (bool(_en.strip()), "상품명"),
                    (bool(_ec_s), "카테고리ID"),
                    (not _ec_s or _ec_s.isdigit(),
                     f"카테고리ID는 숫자여야 합니다('{_ec_s}' 입력됨) — 이름은 오른쪽 🔍 검색에서 골라 주세요"),
                    (_es > 0, "판매가(마진계산기)"),
                    (bool(_costco_no.strip()), "코스트코 상품번호(자체코드)"),
                    (bool(_vol_eff), "용량/중량"),
                ] if not ok]
                if _ph_missing:
                    st.warning("🔒 등록 버튼이 꺼져 있습니다 — 아래를 채워 주세요: " + " · ".join(_ph_missing)
                               + "  \n(칸에 입력한 뒤 Enter를 누르거나 다른 곳을 한 번 눌러야 반영됩니다)")
                if st.button("🛍 네이버 등록", type="primary", key="ph_reg1",
                             disabled=bool(_ph_missing)):
                    import tempfile, os as _os3
                    with st.spinner(f"제품사진 {len(_prod_imgs)}장 업로드 → 네이버 등록 중..."):
                        _cdns = []
                        for _im in _prod_imgs[:10]:   # 대표+추가 최대 10장
                            _ex = {'image/png': '.png', 'image/webp': '.webp'}.get(_ph_mt(_im), '.jpg')
                            _fd, _tp = tempfile.mkstemp(suffix=_ex); _os3.close(_fd)
                            with open(_tp, 'wb') as _w:
                                _w.write(_im.getvalue())
                            _cu, _ue = naver_api.upload_product_image(api_id, api_secret, _tp)
                            try: _os3.remove(_tp)
                            except Exception: pass
                            if _cu:
                                _cdns.append(_cu)
                        if not _cdns:
                            st.error("이미지 업로드 실패 — 대표이미지를 못 올렸습니다.")
                        else:
                            _res, _re2 = naver_api.register_product(api_id, api_secret, {"reg_user": USERNAME,  # 수량을 셀 계정
                                "name": _name_final, "sale_price": int(_es),
                                "image_url": _cdns[0], "extra_image_urls": _cdns[1:],
                                "category_id": _ec.strip(),
                                "seller_code": _costco_no.strip(),
                                # 가격사진에서 읽은 바코드 → 네이버 '판매자 바코드'
                                "barcode": str(_pv.get('barcode') or ''),
                                "seller_tags": _sel_tags,
                                # 라벨 정보는 상세페이지 표로 들어간다(아래 detail_html).
                                # 고시는 기타(ETC)로 나가 '상품 상세페이지 참조'로 표기된다
                                # — 식품고시는 제조연월일·유통기한이 날짜 타입이라
                                #   '상세페이지 참조'를 넣을 수 없다.
                                "food_notice": ({**_food, 'volume': _vol_in.strip()}
                                                if (_food and _vol_in.strip()) else _food),
                                "detail_html": _build_detail(_en.strip(), _cdns, _desc,
                                                             _food_info_html(_food)),
                                # 배송은 위 '🚚 배송 설정'이 결정한다.
                                # shipping_fee는 delivery가 없을 때만 쓰이는 폴백이다.
                                "delivery": _ph_delivery,
                                "delivery_company": _ph_delivery['company'],
                                "benefits": _ph_benefits or None,
                                "shipping_fee": 0, "origin_code": "03",
                                "after_service_tel": _gs("naver_as_tel") or "1588-1234",
                                # 속성 — 브랜드·제조사·모델명 (naverShoppingSearchInfo)
                                "brand": _brand_in.strip(),
                                "manufacturer": (_maker_in.strip() or _brand_in.strip()
                                                 or "상품 상세페이지 참조"),
                                "model_name": _model_in.strip(),
                            })
                            if _res and _res.get('warning'):
                                st.warning("⚠️ " + str(_res['warning']))
                            if _res and not _re2:
                                st.success(f"✅ 네이버 등록 완료! (origin #{_res.get('origin_product_no') or '번호 미수신'}) "
                                           f"— {_name_final[:20]} / {fmt(int(_es))}원 / 이미지 {len(_cdns)}장"
                                           + (f" / 태그 {len(_sel_tags)}개" if _sel_tags else ""))
                                st.caption("🚚 적용된 배송: " + _delivery_label(_ph_delivery))
                                # ── 제품가격 DB 등록·갱신 ────────────────────────
                                #   사진등록은 코스트코 상품번호와 가격사진 판독가를
                                #   둘 다 갖고 있는데 그동안 어디에도 남기지 않았다.
                                #   그래서 나중에 주문이 들어와도 매입가를 못 찾아
                                #   구매내역 정산이 0원으로 나왔다.
                                _pr_msg = _save_costco_price(
                                    USERNAME, IS_ADMIN, _costco_no.strip(),
                                    (_pv.get('name_raw') or _pv.get('name') or _name_final),
                                    int(_pv.get('cost') or 0),
                                    naver_no=str((_res or {}).get('origin_product_no', '') or ''),
                                    naver_name=_name_final,
                                    barcode=str(_pv.get('barcode') or ''))
                                if _pr_msg:
                                    st.caption(_pr_msg)
                                if _re2:   # 태그만 거부되고 등록은 성공한 경우 경고
                                    st.warning(_re2)
                                st.image(_cdns[0], width=220,
                                         caption="네이버에 등록된 대표이미지 (1000×1000 정사각)")
                                st.session_state.pop('_ph_pv', None)
                                st.session_state.pop('_ph_tags', None)
                                st.session_state.pop('_ph_tags_info', None)
                                st.session_state.pop('_ph_food', None)
                                # 등록건 초기화 — 사진 칸·편집값을 비우고 새 화면으로
                                for _rk in ('ph_en', 'ph_es', 'ph_ec', 'ph_costco_no', 'ph_desc',
                                            'ph_sq_prev', 'ph_tag_editor', '_ph_seo', '_ph_en_pending',
                                            'ph_catkw', '_ph_catres', 'ph_catsel',
                                            f"ph_prod_{_phn}", f"ph_price_{_phn}", f"ph_label_{_phn}"):
                                    st.session_state.pop(_rk, None)
                                st.session_state['_ph_up_n'] = _phn + 1
                                st.session_state['_ph_done_msg'] = (
                                    f"✅ 네이버 등록 완료 (origin #{_res.get('origin_product_no') or '번호 미수신'}) "
                                    f"— {_name_final[:20]} / {fmt(int(_es))}원"
                                    + (f" · {_pr_msg}" if _pr_msg else "")
                                    + (f" · ⚠️ {_res['warning']}" if _res.get('warning') else ""))
                                st.rerun()
                            else:
                                st.error(f"❌ 등록 실패: {_re2}")
        st.divider()

    # ── ✏️ 기존 상품 불러와서 수정 (전체 편집: 상품명·판매가·카테고리·태그·상세·사진) ──
    with st.expander("✏️ 기존 상품 불러와서 수정 — 등록된 네이버 상품 편집", expanded=False):
        st.caption("네이버에 이미 등록된 상품을 불러와 상품명·판매가·카테고리·연관태그·상세설명·사진을 수정합니다. "
                   "본인 커머스 API 키의 스토어 상품만 수정할 수 있습니다.")
        _edl1, _edl2 = st.columns([4, 1])
        _ed_q = _edl1.text_input("상품명 검색(부분 일치 — 비우면 전체)", key="ed_q",
                                 placeholder="예: 커피, 새우", label_visibility="collapsed")
        if _edl2.button("🔄 목록 불러오기", key="ed_load", use_container_width=True):
            with st.spinner("네이버 등록 상품 조회 중..."):
                _elst, _elerr = naver_api.get_product_list(api_id, api_secret, channel_seller_id)
            if _elerr:
                st.error(f"조회 실패: {_elerr}")
                st.session_state['_ed_list'] = []
            else:
                st.session_state['_ed_list'] = _elst or []
                st.success(f"✅ {len(_elst or [])}개 조회됨")
        _ed_list = st.session_state.get('_ed_list') or []
        if _ed_list:
            _edq = (_ed_q or '').strip().lower()
            _ed_fil = [p for p in _ed_list
                       if not _edq or _edq in str(p.get('productName', '')).lower()]
            st.caption(f"검색 결과 {len(_ed_fil)}개 / 전체 {len(_ed_list)}개 (최대 300개 표시)")
            _ed_opts = ['— 상품 선택 —'] + [
                f"{p.get('originProductNo') or p.get('channelProductNo')} · "
                f"{str(p.get('productName', ''))[:44]} · {fmt(int(p.get('salePrice') or 0))}원"
                for p in _ed_fil[:300]
            ]
            _edc1, _edc2 = st.columns([4, 1])
            _ed_sel = _edc1.selectbox("수정할 상품", _ed_opts, key="ed_sel",
                                      label_visibility="collapsed")
            if _edc2.button("📥 불러오기", key="ed_pull", use_container_width=True,
                            disabled=(_ed_sel == '— 상품 선택 —')):
                _ed_pno = _ed_sel.split(' · ', 1)[0].strip()
                with st.spinner("상품 상세 불러오는 중..."):
                    _ed_full, _ed_ono, _ed_ferr = naver_api.get_origin_product_full(
                        api_id, api_secret, _ed_pno)
                if _ed_ferr or not _ed_full:
                    st.error(f"불러오기 실패: {_ed_ferr}")
                else:
                    _op = _ed_full.get('originProduct') or {}
                    _da = _op.get('detailAttribute') or {}
                    _imgs = _op.get('images') or {}
                    _rep = ((_imgs.get('representativeImage') or {}) or {}).get('url') or ''
                    _extra = [(o or {}).get('url') for o in (_imgs.get('optionalImages') or [])
                              if (o or {}).get('url')]
                    _tags_cur = ((_da.get('seoInfo') or {}).get('sellerTags')) or []
                    _code_cur = ((_da.get('sellerCodeInfo') or {}).get('sellerManagementCode')) or ''
                    # 위젯 상태 초기화 (이전 편집 잔상 제거)
                    for _k in ('ed_name', 'ed_sale', 'ed_cat', 'ed_code', 'ed_desc',
                               'ed_tag_editor', 'ed_newimgs', '_ed_tags',
                               'ed_cat_kw', 'ed_cat_results', 'ed_cat_sel'):
                        st.session_state.pop(_k, None)
                    # 마진계산기 잔상도 지운다 — 다시 불러오면 현재 네이버 가격으로 시작
                    for _k in [k for k in st.session_state
                               if str(k).startswith('ed_') and '_mc_' in str(k)]:
                        st.session_state.pop(_k, None)
                    st.session_state['_ed_cur'] = {
                        'origin_no': _ed_ono,
                        'name': _op.get('name', ''),
                        'sale': int(_op.get('salePrice') or 0),
                        'cat_id': str(_op.get('leafCategoryId') or ''),
                        'rep': _rep, 'extra': _extra,
                        'seller_code': _code_cur,
                        # 마진계산기용 — 무료배송이면 0
                        'ship_fee': (0 if ((_op.get('deliveryInfo') or {}).get('deliveryFee')
                                           or {}).get('deliveryFeeType', 'FREE') == 'FREE'
                                     else int(((_op.get('deliveryInfo') or {}).get('deliveryFee')
                                               or {}).get('baseFee') or 0)),
                    }
                    st.session_state['_ed_tags'] = [
                        {'text': t.get('text'), 'code': t.get('code')}
                        for t in _tags_cur if isinstance(t, dict) and t.get('text')
                    ]
                    st.rerun()

        _ed_cur = st.session_state.get('_ed_cur')
        if _ed_cur:
            st.divider()
            st.markdown(f"**✏️ 수정 중** — 원상품번호 `{_ed_cur['origin_no']}`")
            _all_imgs = ([_ed_cur['rep']] if _ed_cur['rep'] else []) + _ed_cur['extra']
            if _all_imgs:
                st.image(_all_imgs[:6], width=84)
                st.caption(f"현재 등록 이미지 {len(_all_imgs)}장 — 아래에서 새 사진을 올리면 교체됩니다(안 올리면 유지).")

            _ed_name = st.text_input("상품명", value=_ed_cur['name'], key="ed_name")
            _ed_code = st.text_input("코스트코 상품번호(자체코드)",
                                     value=_ed_cur.get('seller_code', ''), key="ed_code")
            # 매입가는 자체코드(코스트코 상품번호)로 가격 DB에서 찾는다.
            # 판매가는 현재 네이버 가격으로 시작 — 마진율을 바꾸면 그때 다시 계산된다.
            _ed_code_s = str(_ed_code or '').strip()
            _ed_dbp = next((p for p in _nr_all
                            if _ed_code_s and str(p.get('product_no') or '').strip() == _ed_code_s),
                           None)
            _ed_mc = _render_margin_calc(
                f"ed_{_ed_cur['origin_no']}_{_ed_code_s}",
                pricing.purchase_cost(_ed_dbp) if _ed_dbp else 0,
                _gs('shipping_cost') or 2000, _gs('box_cost') or 300,
                int(_gs('cafe24_naver_margin') or 10),
                customer_ship_default=int(_ed_cur.get('ship_fee') or 0),
                sale_init=int(_ed_cur['sale']),
                cost_help=("가격 DB의 코스트코가(소분이면 ÷ 소분수)입니다."
                           if _ed_dbp else "가격 DB에서 이 상품번호를 못 찾았습니다 — 직접 입력하세요."))
            _ed_sale = int(_ed_mc['sale'])

            # 카테고리 — 현재 ID 표시 + 검색으로 변경
            _ed_cat = st.text_input("카테고리ID", value=_ed_cur['cat_id'], key="ed_cat",
                                    help="그대로 두면 기존 카테고리 유지. 아래 검색으로 변경 가능.")
            _edk1, _edk2 = st.columns([4, 1])
            _ed_ckw = _edk1.text_input("네이버 카테고리 검색", key="ed_cat_kw",
                                       placeholder="예: 냉동식품", label_visibility="collapsed")
            if _edk2.button("🔍", key="ed_cat_btn") and _ed_ckw.strip():
                _edcr, _edce = naver_api.search_naver_categories(api_id, api_secret, _ed_ckw.strip())
                st.session_state['ed_cat_results'] = _edcr or []
                if _edce:
                    st.error(_edce)
            _edcats = st.session_state.get('ed_cat_results') or []
            if _edcats:
                _edcopts = [f"{c['id']} — {c['full_name']}" for c in _edcats]
                _edcsel = st.selectbox("카테고리 선택 → ID 반영", _edcopts, key="ed_cat_sel")
                if st.button("✅ 이 카테고리로 변경", key="ed_cat_apply"):
                    _ed_cur['cat_id'] = _edcsel.split(' — ')[0].strip()
                    st.session_state['_ed_cur'] = _ed_cur
                    st.session_state.pop('ed_cat', None)   # 위젯 재초기화 → 새 ID 반영
                    st.rerun()

            # 새 사진 업로드 (교체용)
            _ed_newimgs = st.file_uploader(
                "제품 사진 교체 (여러 장 — 첫 장이 대표. 안 올리면 기존 유지)",
                accept_multiple_files=True, key="ed_newimgs")
            if _ed_newimgs:
                st.image([im for im in _ed_newimgs[:9]], width=84)
                st.caption("↑ 새 사진으로 교체됩니다. (상세페이지 사진도 함께 갱신)")

            # 제품 설명 (상세 재구성용) — 입력하거나 새 사진 있으면 상세 재생성
            _ed_desc = st.text_area(
                "제품 설명 (입력하거나 새 사진을 올리면 상세페이지를 재구성. 둘 다 비우면 기존 상세 유지)",
                key="ed_desc", height=90,
                placeholder="예: 코스트코 프리미엄 원두 1kg / 진한 풍미 …")
            if (_ph_aikey or _ph_gkey) and _ed_newimgs:
                _edg1, _edg2 = st.columns([1, 3])
                if _edg1.button("🤖 AI 상세설명 생성", key="ed_desc_gen", use_container_width=True):
                    import ai_service
                    with st.spinner("사진 분석 → 상세설명 작성 중..."):
                        _edt, _ederr = ai_service.generate_product_description(
                            _ph_aikey, _ed_newimgs[0].getvalue(), _ph_mt(_ed_newimgs[0]),
                            _ed_name.strip(), '', gemini_key=_ph_gkey)
                    if _edt:
                        st.session_state['ed_desc'] = _edt.strip(); st.rerun()
                    else:
                        st.warning(f"생성 실패: {_ederr}")
                _edg2.caption("새로 올린 첫 사진 기반 상세설명 자동 작성")

            # 연관태그 편집 (현재 태그 프리필 + AI 재생성)
            st.markdown("**🏷 연관태그 (최대 10개)**")
            if _ph_aikey:
                if st.button("🤖 AI 태그 10개 재생성", key="ed_tag_gen"):
                    _adc = (_gs('naver_ad_api_key'), _gs('naver_ad_secret'), _gs('naver_ad_customer_id'))
                    with st.spinner("AI 후보 → 사전 검증..."):
                        _edtags, _edtinfo = naver_api.build_seller_tags(
                            api_id, api_secret, _ph_aikey, _ed_name.strip(),
                            "", _ed_name.strip(),
                            ad_creds=_adc if all(_adc) else None)
                    if _edtags:
                        st.session_state['_ed_tags'] = [
                            {'text': t['text'], 'code': t.get('code')} for t in _edtags]
                        st.session_state.pop('ed_tag_editor', None)
                        st.rerun()
                    else:
                        st.warning(f"검증된 태그 없음 ({(_edtinfo or {}).get('candidates', 0)}개 후보)")
            _ed_cur_tags = st.session_state.get('_ed_tags') or []
            _ed_tag_df = pd.DataFrame(
                [{"사용": True, "태그": t['text'], "태그ID": t.get('code')} for t in _ed_cur_tags]
                or [{"사용": True, "태그": "", "태그ID": None}])
            _ed_ted = st.data_editor(
                _ed_tag_df, key="ed_tag_editor", hide_index=True, use_container_width=True,
                num_rows="dynamic",
                column_config={
                    "사용": st.column_config.CheckboxColumn("사용", default=True),
                    "태그": st.column_config.TextColumn("태그", required=False),
                    "태그ID": st.column_config.NumberColumn(
                        "태그ID", disabled=True,
                        help="사전 등록 태그 ID(검색 반영). 빈 값 = 직접입력 태그."),
                })
            _ed_sel_tags = []
            try:
                for _r in _ed_ted.to_dict("records"):
                    _t = str(_r.get("태그") or "").strip()
                    if _r.get("사용") and _t:
                        _e = {"text": _t}
                        _cd = _r.get("태그ID")
                        if _cd not in (None, "", 0) and not pd.isna(_cd):
                            _e["code"] = int(_cd)
                        _ed_sel_tags.append(_e)
            except Exception:
                _ed_sel_tags = [{"text": t['text'], "code": t.get('code')} for t in _ed_cur_tags]
            st.caption("체크 해제=제외 · 행 추가=직접입력 태그 · 저장 시 체크된 것만 반영. (빈 태그표면 그대로 저장 시 태그 제거)")

            _edb1, _edb2 = st.columns([1, 3])
            if _edb2.button("✖ 편집 취소", key="ed_cancel"):
                st.session_state.pop('_ed_cur', None)
                st.session_state.pop('_ed_tags', None)
                st.rerun()
            if _edb1.button("💾 수정 저장", type="primary", key="ed_save",
                            disabled=not _ed_name.strip()):
                _updates = {
                    'name': _ed_name.strip(),
                    'sale_price': int(_ed_sale),
                    'seller_tags': _ed_sel_tags,
                }
                # 배송비는 계산기에서 바꾼 경우에만 보낸다 (조건부무료 등 기존 설정 보존)
                if int(_ed_mc['customer_ship']) != int(_ed_cur.get('ship_fee') or 0):
                    _updates['shipping_fee'] = int(_ed_mc['customer_ship'])
                if _ed_cat.strip():
                    _updates['category_id'] = _ed_cat.strip()
                if _ed_code.strip():
                    _updates['seller_code'] = _ed_code.strip()
                _new_cdns = []
                _upl_ok = True
                if _ed_newimgs:
                    import tempfile, os as _oed
                    with st.spinner(f"새 사진 {len(_ed_newimgs)}장 업로드 중..."):
                        for _im in _ed_newimgs[:10]:
                            _ex = {'image/png': '.png', 'image/webp': '.webp'}.get(_ph_mt(_im), '.jpg')
                            _fd, _tp = tempfile.mkstemp(suffix=_ex); _oed.close(_fd)
                            with open(_tp, 'wb') as _w:
                                _w.write(_im.getvalue())
                            _cu, _ue = naver_api.upload_product_image(api_id, api_secret, _tp)
                            try: _oed.remove(_tp)
                            except Exception: pass
                            if _cu:
                                _new_cdns.append(_cu)
                    if not _new_cdns:
                        _upl_ok = False
                        st.error("새 사진 업로드 실패 — 이미지 교체를 중단했습니다.")
                if _upl_ok:
                    if _new_cdns:
                        _updates['image_url'] = _new_cdns[0]
                        _updates['extra_image_urls'] = _new_cdns[1:]
                        _updates['detail_html'] = _build_detail(
                            _ed_name.strip(), _new_cdns, _ed_desc.strip())
                    elif _ed_desc.strip():
                        _keep = ([_ed_cur['rep']] if _ed_cur['rep'] else []) + _ed_cur['extra']
                        _updates['detail_html'] = _build_detail(
                            _ed_name.strip(), _keep, _ed_desc.strip())
                    with st.spinner("네이버 상품 수정 중..."):
                        _ok, _uerr, _uno = naver_api.update_product_full(
                            api_id, api_secret, _ed_cur['origin_no'], _updates)
                    if _ok:
                        st.success(
                            f"✅ 수정 완료! (원상품번호 {_uno}) — {_ed_name.strip()[:20]} / "
                            f"{fmt(int(_ed_sale))}원"
                            + (f" / 사진 {len(_new_cdns)}장 교체" if _new_cdns else "")
                            + (f" / 태그 {len(_ed_sel_tags)}개" if _ed_sel_tags else ""))
                        st.session_state.pop('_ed_cur', None)
                        st.session_state.pop('_ed_tags', None)
                        st.session_state.pop('_ed_list', None)
                        if invalidate_data_cache:
                            invalidate_data_cache()
                    else:
                        st.error(f"❌ 수정 실패: {_uerr}")
    st.divider()

    # ── 🛒→N 카페24 상품을 네이버에 등록 (건별 카테고리 선택 + 마진율 판매가) ──
    #   카페24 카탈로그는 공용(관리자 스토어) — 자격증명은 global에 공유하고,
    #   각 사용자는 자기 네이버 스토어에 등록. 표시: 관리자는 항상,
    #   일반 사용자는 관리자가 오픈(cafe24_register_open='1')한 경우만.
    def _cf_cred(_k):
        return get_global_setting('cafe24_' + _k) or _gs('cafe24_' + _k)
    # 관리자가 본인 카페24 자격증명 보유 + 공용 미설정이면 1회 공용으로 승격
    if IS_ADMIN and _gs('cafe24_mall_id') and not get_global_setting('cafe24_mall_id'):
        for _mk in ('mall_id', 'client_id', 'client_secret', 'access_token',
                    'refresh_token', 'token_expires_at'):
            _mv = _gs('cafe24_' + _mk)
            if _mv:
                set_global_setting('cafe24_' + _mk, _mv)
    _cf_mall = _cf_cred('mall_id'); _cf_cid = _cf_cred('client_id'); _cf_tok = _cf_cred('access_token')
    _cf_open = IS_ADMIN or (_gs('cafe24_register_open') == '1')
    if _cf_open and _cf_mall and _cf_cid and _cf_tok:
        import cafe24_api
        from db_cafe24_queue import cafe24_reg_quota, log_cafe24_registration
        _cfq = cafe24_reg_quota(USERNAME)
        _cfq_label = ("" if not _cfq['limit']
                      else "  ·  한도 %d/%d" % (_cfq['used'], _cfq['limit']))
        with st.expander("🛒→N 카페24 상품을 네이버에 등록" + _cfq_label, expanded=False):
            if _cfq['limit']:
                if _cfq['blocked']:
                    st.error("🚫 등록 한도를 다 썼습니다 (%d/%d). 관리자에게 한도 상향을 요청하세요."
                             % (_cfq['used'], _cfq['limit']))
                else:
                    st.info("ℹ️ 등록 한도 %d개 중 **%d개 사용** — 남은 %d개."
                            % (_cfq['limit'], _cfq['used'], _cfq['remaining']))
            _cf_creds = {'mall_id': _cf_mall, 'client_id': _cf_cid,
                         'client_secret': _cf_cred('client_secret'),
                         'access_token': _cf_tok, 'refresh_token': _cf_cred('refresh_token'),
                         'expires_at': _cf_cred('token_expires_at')}
            def _cf_save(t):
                # 공용 카페24 토큰 갱신 → global(공유 사용자 전원 반영) + 본인에도 저장
                for _sk, _sv in (('cafe24_access_token', t.get('access_token', '')),
                                 ('cafe24_refresh_token', t.get('refresh_token', '')),
                                 ('cafe24_token_expires_at', t.get('expires_at', ''))):
                    set_global_setting(_sk, _sv)
                    set_setting(USERNAME, _sk, _sv)
            _cf_dmode = st.radio("상세페이지 형식", ['a', 'c'], horizontal=True, key="cf_dmode",
                                 format_func=lambda x: "a) 카페24 상세 그대로 + 공통이미지"
                                 if x == 'a' else "c) 이미지형(카페24 이미지 추출 → 네이버에서 편집 쉬움)")
            _mc1, _mc2, _mc3 = st.columns([1, 3, 1])
            _margin = _mc1.number_input("마진율 %", min_value=0, max_value=300, step=5,
                                        value=int(_gs('cafe24_naver_margin') or 10), key="cf2n_margin",
                                        help="네이버 판매가 = 카페24가 ×(1+마진%) ÷0.945 (수수료 5.5% 감안)")
            _cf2n_q = _mc2.text_input("카페24 상품명 검색", key="cf2n_q",
                                      placeholder="상품명 일부 (비우면 최근 상품)", label_visibility="collapsed")
            if _mc3.button("🔎 조회", key="cf2n_search", use_container_width=True):
                set_setting(USERNAME, 'cafe24_naver_margin', str(int(_margin)))
                with st.spinner("카페24 상품 조회 중..."):
                    _cf2n_prods, _cf2n_err = cafe24_api.search_products(_cf_creds, _cf2n_q, save_tokens=_cf_save)
                st.session_state['_cf2n_prods'] = [] if _cf2n_err else (_cf2n_prods or [])
                if _cf2n_err:
                    st.error(f"조회 실패: {_cf2n_err}")
            if st.button("📋 전체 제품 가져오기 (카페24 카탈로그 전부)", key="cf2n_all",
                         use_container_width=True):
                set_setting(USERNAME, 'cafe24_naver_margin', str(int(_margin)))
                with st.spinner("카페24 전체 제품 가져오는 중... (수백 개면 시간이 걸립니다)"):
                    _cf_all, _cf_allerr = cafe24_api.get_all_products(_cf_creds, save_tokens=_cf_save)
                st.session_state['_cf2n_prods'] = [] if _cf_allerr else (_cf_all or [])
                if _cf_allerr:
                    st.error(f"전체 가져오기 실패: {_cf_allerr}")
                else:
                    st.success(f"✅ 카페24 전체 {len(_cf_all or [])}개 가져옴")
            _cf2n_list = st.session_state.get('_cf2n_prods') or []
            if _cf2n_list:
                st.caption(f"{len(_cf2n_list)}개 — 상품 펼쳐 카테고리 검색·선택 후 '네이버 등록', "
                           "또는 아래 🤖 버튼으로 AI가 카테고리 자동판단 후 일괄 등록.")

                # ── 🤖 AI 자동 카테고리·등록 (상품명 → 쇼핑검색 → AI 카테고리 → 등록) ──
                _oc = _gs('naver_open_client_id'); _os = _gs('naver_open_client_secret')
                _ai_key = get_global_setting('anthropic_api_key') or _gs('anthropic_api_key')
                if not (_oc and _os):
                    st.info("🤖 AI 자동등록은 **설정 탭 > 네이버 Open API**(쇼핑검색) 키가 필요합니다.")
                else:
                    def _cf2n_resolve_leaf(path):
                        """카테고리 경로(A>B>C>D) → 네이버 리프카테고리ID. (leaf명으로 검색 후 경로 최다일치 선택)"""
                        _leaf = str(path).split(">")[-1].strip()
                        if not _leaf:
                            return None, None
                        _cr, _ = naver_api.search_naver_categories(api_id, api_secret, _leaf)
                        if not _cr:
                            return None, None
                        _pt = set(str(path).replace(">", " ").replace("/", " ").split())
                        _best, _bs = None, -1
                        for _c in _cr:
                            _ct = set(str(_c.get('full_name', '')).replace(">", " ").replace("/", " ").split())
                            _s = len(_pt & _ct)
                            if _s > _bs:
                                _bs, _best = _s, _c
                        return (_best.get('id'), _best.get('full_name')) if _best else (None, None)

                    if st.button(f"🤖 AI 자동 카테고리·등록 (검색된 {min(30, len(_cf2n_list))}개 일괄)",
                                 key="cf2n_ai_auto", type="primary"):
                        import ai_service
                        _rows = []
                        _done_pnos = set()   # 등록 성공분 → 목록에서 제외(다음 클릭에 다음 상품 처리)
                        _prog = st.progress(0.0)
                        _targets = _cf2n_list[:30]
                        # 한도가 있으면 남은 개수만큼만 (초과분은 시도조차 안 한다)
                        if _cfq['limit']:
                            _targets = _targets[:max(0, _cfq['remaining'])]
                            if not _targets:
                                st.error("🚫 등록 한도를 다 썼습니다 (%d/%d)."
                                         % (_cfq['used'], _cfq['limit']))
                        for _i, _p in enumerate(_targets):
                            _prog.progress((_i + 1) / len(_targets))
                            _name = str(_p['product_name']); _cfprice = int(_p['price'])
                            _sale = int(round(_cfprice * (1 + _margin / 100.0) / 0.945 / 10) * 10)
                            # 쇼핑검색 API 폐지 → AI 검색어 추정 + 로컬 카테고리 캐시로 대체
                            _cat_id, _cat_full, _cerr2 = naver_api.suggest_category_for_name(
                                _name, api_id, api_secret, ai_key=_ai_key)
                            if not _cat_id:
                                _rows.append({'상품': _name[:26],
                                              '상태': f'❌ 카테고리 판단실패 ({_cerr2 or ""})'}); continue
                            _full, _fe = cafe24_api.get_product(_cf_creds, _p['product_no'], save_tokens=_cf_save)
                            _rep = (_full or {}).get('detail_image') or (_full or {}).get('list_image') or ''
                            if not _rep:
                                _rows.append({'상품': _name[:26], '상태': '❌ 이미지 없음'}); continue
                            _cdn, _ue = naver_api.upload_product_image(api_id, api_secret, _rep)
                            if not _cdn:
                                _rows.append({'상품': _name[:26], '상태': f'❌ 이미지업로드 실패'}); continue
                            _res, _re2 = naver_api.register_product(api_id, api_secret, {"reg_user": USERNAME,  # 수량을 셀 계정
                                "name": (_full or {}).get('product_name', _name), "sale_price": _sale,
                                "image_url": _cdn, "category_id": _cat_id,
                                "detail_html": _cafe24_detail(_cf_dmode,
                                    (_full or {}).get('product_name', _name), _cdn,
                                    (_full or {}).get('description')),
                                "shipping_fee": 0, "origin_code": "03",
                                "after_service_tel": _gs("naver_as_tel") or "1588-1234",
                            })
                            if not _re2:
                                _done_pnos.add(str(_p.get('product_no')))
                                log_cafe24_registration(
                                    USERNAME, _p.get('product_no'),
                                    (_res or {}).get('origin_product_no', ''),
                                    _name, source='cafe24-bulk')
                            _rows.append({
                                '상품': _name[:26], '카테고리': str(_cat_full or '')[:24],
                                '판매가': _sale,
                                # 28자로 자르면 '상품 등록 실패(400): 상품 등록에 실패했습'에서 끊겨
                                #   원인이 사라진다 → 그대로 싣고 표에서 펼쳐 본다.
                                '상태': ('✅ 등록완료' if not _re2 else f'❌ {_re2}'),
                            })
                        _ok_n = sum(1 for r in _rows if r.get('상태', '').startswith('✅'))
                        st.success(f"🤖 AI 자동등록 완료 — 성공 {_ok_n} / 전체 {len(_rows)}건")
                        st.dataframe(pd.DataFrame(_rows), use_container_width=True, hide_index=True)
                        # 등록 성공분은 목록에서 제외 → 다시 누르면 다음 상품이 처리됨(전체 순차 등록)
                        if _done_pnos:
                            st.session_state['_cf2n_prods'] = [
                                x for x in _cf2n_list if str(x.get('product_no')) not in _done_pnos]
                            st.info(f"✅ 등록완료 {len(_done_pnos)}개를 목록에서 제외했습니다 — "
                                    f"남은 {len(st.session_state['_cf2n_prods'])}개. "
                                    "버튼을 다시 누르면 다음 상품이 등록됩니다.")
                        st.caption("💡 카테고리가 잘못 잡힌 건은 아래에서 상품 펼쳐 수동 카테고리로 다시 등록하세요.")
            for _p in _cf2n_list[:50]:
                _pno = _p['product_no']; _cfprice = int(_p['price'])
                _cf_ship = int(_gs('shipping_cost') or 2000)
                _cf_box = int(_gs('box_cost') or 300)
                # 제목 가격은 펼친 뒤 계산기 기본값과 같은 식(판매가 대비 마진율)으로 보여준다
                _nprice_default = pricing.sale_for_margin(_cfprice, _margin, _cf_ship, _cf_box)
                with st.expander(f"{str(_p['product_name'])[:44]} · 카페24 {fmt(_cfprice)}원 "
                                 f"→ 네이버 {fmt(_nprice_default)}원", expanded=False):
                    # 매입가 = 카페24 공급가. 고객 배송비 기본 0(무료배송) — 계산기에서
                    # 바꾸면 그 금액으로 유료배송 등록된다.
                    _cf_mc = _render_margin_calc(
                        f"cf2n_{_pno}", _cfprice, _cf_ship, _cf_box, _margin,
                        cost_help="카페24 공급가입니다.")
                    _sale = int(_cf_mc['sale'])
                    _rc1, _rc2 = st.columns([1, 2])
                    _rc1.caption(f"카페24 공급가 {fmt(_cfprice)}원")
                    _rcc1, _rcc2 = _rc2.columns([4, 1])
                    _catkw = _rcc1.text_input("네이버 카테고리 검색", key=f"cf2n_catkw_{_pno}",
                                              placeholder="예: 어묵, 반찬, 냉동식품",
                                              label_visibility="collapsed")
                    if _rcc2.button("🔍", key=f"cf2n_catbtn_{_pno}") and _catkw.strip():
                        _cr, _ce = naver_api.search_naver_categories(api_id, api_secret, _catkw.strip())
                        st.session_state[f'_cf2n_cats_{_pno}'] = _cr or []
                        if _ce:
                            st.error(_ce)
                    _cats = st.session_state.get(f'_cf2n_cats_{_pno}') or []
                    if _cats:
                        _opts = [f"{c['id']} — {c['full_name']}" for c in _cats]
                        _sel = st.selectbox("카테고리 선택", _opts, key=f"cf2n_catsel_{_pno}")
                        _cat_id = _sel.split(" — ")[0].strip()
                        if st.button("🛍 네이버 등록", key=f"cf2n_reg_{_pno}", type="primary",
                                     disabled=_cfq['blocked']):
                            with st.spinner("카페24 상세 조회 → 이미지 업로드 → 네이버 등록 중..."):
                                _full, _fe = cafe24_api.get_product(_cf_creds, _pno, save_tokens=_cf_save)
                                if _fe or not _full:
                                    st.error(f"카페24 상세 조회 실패: {_fe}")
                                else:
                                    _rep = _full.get('detail_image') or _full.get('list_image') or ''
                                    if not _rep:
                                        st.error("대표 이미지가 없어 등록할 수 없습니다.")
                                    else:
                                        _cdn, _ue = naver_api.upload_product_image(api_id, api_secret, _rep)
                                        if not _cdn:
                                            st.error(f"이미지 업로드 실패: {_ue}")
                                        else:
                                            _res, _re2 = naver_api.register_product(api_id, api_secret, {"reg_user": USERNAME,  # 수량을 셀 계정
                                                "name": _full.get('product_name', _p['product_name']),
                                                "sale_price": int(_sale), "image_url": _cdn,
                                                "category_id": _cat_id,
                                                "detail_html": _cafe24_detail(_cf_dmode,
                                                    _full.get('product_name', _p['product_name']),
                                                    _cdn, _full.get('description')),
                                                "shipping_fee": int(_cf_mc['customer_ship']),
                                                "origin_code": "03",
                                                "after_service_tel": _gs("naver_as_tel") or "1588-1234",
                                            })
                                            if _re2:
                                                st.error(f"❌ 네이버 등록 실패: {_re2}")
                                            else:
                                                log_cafe24_registration(
                                                    USERNAME, _pno,
                                                    (_res or {}).get('origin_product_no', ''),
                                                    _full.get('product_name', ''), source='cafe24-one')
                                                st.success(f"✅ 네이버 등록 완료! (origin #{_res.get('origin_product_no')}) "
                                                           f"— 스마트스토어에서 확인하세요. 다음에 화면을 누르면 목록에서 빠집니다.")
                                                # 등록건은 목록에서 뺀다(일괄 등록과 같은 규칙)
                                                st.session_state['_cf2n_prods'] = [
                                                    x for x in _cf2n_list
                                                    if str(x.get('product_no')) != str(_pno)]
                    else:
                        st.caption("네이버 카테고리를 검색·선택하면 '네이버 등록' 버튼이 나타납니다.")
        st.divider()

    # ── 개별 등록 폼 (제품 DB 탭 🛍 버튼 클릭 시) ──────────────────
    _nr_kw_sel = st.session_state.get("nreg2_kw")
    _nr_prod   = next((p for p in _nr_all if p["match_keyword"] == _nr_kw_sel), None) if _nr_kw_sel else None
    _cat_map   = {}
    try:
        _cat_map = _nr_json.loads(_gs("naver_cat_mappings") or "{}")
    except Exception:
        pass

    if _nr_prod:
        _nr_sp_id  = _nr_prod.get("shared_id")
        _saved_cat = _nr_prod.get("naver_category_id") or ""
        if not _saved_cat:
            _prod_ccat = _nr_prod.get("category", "")
            _saved_cat = (_cat_map.get(_prod_ccat) or {}).get("id", "") if _prod_ccat else ""
        _saved_cat = _saved_cat or _gs("naver_default_category") or ""
        with st.expander(f"✏️ 개별 등록 — {_nr_prod['costco_name']}", expanded=True):
            _nr_name = st.text_input("상품명", value=_nr_prod["costco_name"][:100], key="nr2_name")
            _nr_cc1, _nr_cc2 = st.columns([4, 1])
            _nr_cat_kw = _nr_cc1.text_input("네이버 카테고리 검색", placeholder="예: 냉동피자",
                                             key="nr2_cat_kw", label_visibility="collapsed")
            if _nr_cc2.button("🔍", key="nr2_cat_search") and _nr_cat_kw.strip():
                with st.spinner():
                    _nr_cr, _ = naver_api.search_naver_categories(api_id, api_secret, _nr_cat_kw.strip())
                st.session_state["nr2_cat_results"] = _nr_cr
            _nr_catlist = st.session_state.get("nr2_cat_results", [])
            if _nr_catlist:
                _nr_catopts = [f"{c['id']} — {c['full_name']}" for c in _nr_catlist]
                _nr_catchosen = st.selectbox("카테고리", _nr_catopts, key="nr2_cat_sel")
                _nr_cat = _nr_catchosen.split(" — ")[0].strip()
            else:
                _nr_cat = st.text_input("카테고리 ID", value=_saved_cat,
                                        placeholder="예: 50000803", key="nr2_cat",
                                        label_visibility="collapsed")
            # 판매가·배송비는 🧮 마진계산기가 정한다. 예전엔 판매가 기본값이
            # sale_price 없으면 unit_price(=원가)라 마진 0으로 등록될 수 있었다.
            _nr_mc = _render_margin_calc(
                f"nr2_{_nr_prod['match_keyword']}", pricing.purchase_cost(_nr_prod),
                _gs('shipping_cost') or 2000, _gs('box_cost') or 300,
                int(_gs('cafe24_naver_margin') or 10),
                customer_ship_default=int(_nr_prod.get("shipping_fee") or 0),
                cost_help="가격 DB의 코스트코가(소분이면 ÷ 소분수)입니다.")
            _nr_price = int(_nr_mc['sale'])
            _nr_fee = int(_nr_mc['customer_ship'])
            _nr_stock = st.number_input("재고", value=100, step=10, key="nr2_stock")
            _nr_as    = st.text_input("A/S 전화번호", value=_gs("naver_as_tel") or "",
                                      placeholder="010-0000-0000", key="nr2_as")
            _nr_img = _nr_prod.get("local_image") or _nr_prod.get("image_url") or ""
            if _nr_img: st.image(_nr_img, width=80)
            _nr_b1, _nr_b2 = st.columns([1, 4])
            if _nr_b2.button("✖ 취소", key="nr2_cancel"):
                st.session_state.pop("nreg2_kw", None); st.session_state.pop("nr2_cat_results", None); st.rerun()
            if _nr_b1.button("🛍 등록", key="nr2_submit", type="primary"):
                if not _nr_cat or not _nr_price or not _nr_img:
                    st.error("카테고리·판매가·이미지를 확인하세요.")
                else:
                    with st.spinner("업로드 중..."):
                        _nr_cdn, _e1 = naver_api.upload_product_image(api_id, api_secret, _nr_img)
                    if _e1 or not _nr_cdn:
                        st.error(f"이미지 실패: {_e1}")
                    else:
                        _nr_extra_imgs = []
                        _nr_xraw = _nr_prod.get("extra_images") or ""
                        if _nr_xraw:
                            try: _nr_extra_imgs = _nr_json.loads(_nr_xraw)
                            except Exception: pass
                        _nr_xcdn = []
                        if _nr_extra_imgs:
                            _nr_xcdn, _ = naver_api.upload_images_batch(api_id, api_secret, _nr_extra_imgs)
                        _nr_det = ""
                        if _nr_prod.get("has_detail") and _nr_sp_id:
                            _, _nr_det = get_product_detail(_nr_sp_id)
                        _nr_res, _e2 = naver_api.register_product(api_id, api_secret, {"reg_user": USERNAME,  # 수량을 셀 계정
                            "name": _nr_name, "sale_price": _nr_price,
                            "image_url": _nr_cdn, "category_id": _nr_cat,
                            "stock": _nr_stock, "shipping_fee": _nr_fee,
                            "after_service_tel": _nr_as or "1588-1234",
                            "extra_image_urls": _nr_xcdn, "detail_html": _nr_det,
                            # 코스트코 상품번호·바코드 — 예전엔 이 경로만 빠져 있어
                            # 주문이 들어와도 번호로 상품을 못 찾았다
                            "seller_code": str(_nr_prod.get("product_no") or "").strip(),
                            "barcode": str(_nr_prod.get("barcode") or ""),
                        })
                        if _e2 or not _nr_res:
                            st.error(f"등록 실패: {_e2}")
                        else:
                            _npno = _nr_res.get("origin_product_no", "")
                            upsert_user_private(USERNAME, _nr_kw_sel, _nr_prod["costco_name"], naver_product_no=_npno)
                            if _nr_sp_id:
                                try:
                                    _ca = sqlite3.connect(AUTH_DB)
                                    _ca.execute("UPDATE shared_products SET naver_category_id=? WHERE id=?", (_nr_cat, _nr_sp_id))
                                    _ca.commit(); _ca.close()
                                except Exception: pass
                            set_setting(USERNAME, "naver_as_tel", _nr_as)
                            st.success(f"✅ 등록 완료! 상품번호: {_npno}")
                            st.session_state.pop("nreg2_kw", None); st.rerun()
        st.divider()

    # ── 장바구니 일괄 등록 실행 (공용 서비스 register_one 호출) ──────
    if st.session_state.pop("nr4_do_register", False):
        _cart_items = st.session_state.get("nr4_cart", [])
        if _cart_items and naver_register_service is None:
            st.error("naver_register_service.py 없음 — 관리자에게 문의하세요.")
        elif _cart_items:
            _do_margin = int(_gs("cafe24_naver_margin") or 10)
            _do_as = _gs("naver_as_tel") or "1588-1234"
            # AI 상세설명 + 제품 상세정보표 활성화 (전역 Anthropic 키 있을 때만 설명 생성)
            _do_aikey = get_global_setting('anthropic_api_key') or _gs('anthropic_api_key') or ''
            _do_prog = st.progress(0)
            _do_txt = st.empty()
            _do_res = []
            for _di, _ditem in enumerate(_cart_items):
                _dp = _ditem["product"]
                _dcat = _ditem["cat_id"]
                _dp_name = _dp["costco_name"]
                _dcat_name = _ditem["cat_name"].split(" > ")[-1]
                _do_txt.text(f"등록 중 ({_di+1}/{len(_cart_items)}): {_dp_name[:30]}")
                # 판매가: 명시적 sale_price 우선, 없으면 마진 적용가(원가 등록 방지)
                _dp_price = int(_dp.get("sale_price") or 0) or \
                    naver_register_service.compute_sale_price(_dp, _do_margin)
                if not (_dp.get("local_image") or _dp.get("image_url")):
                    _do_res.append({"상품명": _dp_name, "카테고리": _dcat_name,
                                    "결과": "❌", "내용": "이미지 없음"})
                    _do_prog.progress((_di+1)/len(_cart_items)); continue
                if not _dp_price:
                    _do_res.append({"상품명": _dp_name, "카테고리": _dcat_name,
                                    "결과": "❌", "내용": "가격 없음"})
                    _do_prog.progress((_di+1)/len(_cart_items)); continue
                # 코스트코 판매종료/품절이면 등록 안 함 (죽은 상품 업로드 방지)
                _dpno = str(_dp.get("product_no") or "").strip()
                if _dpno:
                    try:
                        import costco_crawler as _cc_st
                        _dcs = _cc_st.fetch_costco_status(_dpno)
                    except Exception:
                        _dcs = {}
                    if _dcs.get("exists") is False or _dcs.get("available") is False:
                        _drsn = _dcs.get("reason") or "판매종료/품절"
                        _do_res.append({"상품명": _dp_name, "카테고리": _dcat_name,
                                        "결과": "⏭", "내용": f"코스트코 {_drsn} — 등록 제외"})
                        _do_prog.progress((_di+1)/len(_cart_items)); continue
                _origin, _rerr = naver_register_service.register_one(
                    USERNAME, api_id, api_secret, _dp, _dcat,
                    opts={"sale_price": _dp_price, "as_tel": _do_as, "stock": 10,
                          "ai_key": _do_aikey, "ai_desc": True,
                          "with_spec": True})
                if _rerr or not _origin:
                    _do_res.append({"상품명": _dp_name, "카테고리": _dcat_name,
                                    "결과": "❌", "내용": str(_rerr)[:80]})
                else:
                    _do_res.append({"상품명": _dp_name, "카테고리": _dcat_name,
                                    "결과": "✅", "내용": f"상품번호 {_origin}"})
                _do_prog.progress((_di+1)/len(_cart_items))
            _do_txt.empty()
            # 성공한 항목만 장바구니에서 제거
            _ok_names_do = {r["상품명"] for r in _do_res if r["결과"] == "✅"}
            st.session_state["nr4_cart"] = [
                i for i in _cart_items if i["product"]["costco_name"] not in _ok_names_do
            ]
            st.session_state["nr4_reg_results"] = _do_res
            if invalidate_data_cache:
                invalidate_data_cache()
            st.rerun()

    # 등록 결과 표시
    if st.session_state.get("nr4_reg_results"):
        _r4r_top = st.session_state["nr4_reg_results"]
        _r4_ok_top = sum(1 for r in _r4r_top if r["결과"] == "✅")
        if _r4_ok_top == len(_r4r_top):
            st.success(f"✅ {_r4_ok_top}개 모두 등록 완료!")
        else:
            st.warning(f"성공 {_r4_ok_top}개 / 실패 {len(_r4r_top)-_r4_ok_top}개")
        st.dataframe(pd.DataFrame(_r4r_top), use_container_width=True, hide_index=True)
        if st.button("결과 닫기", key="nr4_top_res_clr"):
            st.session_state.pop("nr4_reg_results", None); st.rerun()
        st.divider()

    if not _nr_unreg:
        st.success("🎉 모든 상품이 등록 완료되었습니다!")
    else:
        # ══ 메인 등록 플로우 ══════════════════════════════════════════

        # ── STEP 1: 코스트코 카테고리 필터 ──────────────────────────
        _costco_cats = sorted({p.get("category","") for p in _nr_unreg if p.get("category","")})
        _uncat_cnt   = sum(1 for p in _nr_unreg if not p.get("category",""))

        st.markdown("#### STEP 1 — 코스트코 카테고리 선택")
        st.caption("먼저 코스트코 카테고리를 선택해 후보 상품을 좁힙니다.")

        _nr4_cc = st.session_state.get("nr4_costco_cat", "")
        _cc_opts = ["전체"] + _costco_cats + (["(미분류)"] if _uncat_cnt else [])
        _cc_cols = st.columns(min(len(_cc_opts), 6))
        for _ci, _cn in enumerate(_cc_opts):
            _cnt_here = (
                len(_nr_unreg) if _cn == "전체"
                else sum(1 for p in _nr_unreg if not p.get("category","")) if _cn == "(미분류)"
                else sum(1 for p in _nr_unreg if p.get("category","") == _cn)
            )
            _is_sel = _cn == _nr4_cc
            if _cc_cols[_ci % 6].button(
                f"{'▶ ' if _is_sel else ''}{_cn}\n{_cnt_here}개",
                key=f"nr4_cc_{_ci}", use_container_width=True,
                type="primary" if _is_sel else "secondary",
            ):
                st.session_state["nr4_costco_cat"] = _cn
                st.session_state.pop("nr4_ai_results", None)
                st.rerun()

        # 코스트코 카테고리 필터 적용
        if not _nr4_cc or _nr4_cc == "전체":
            _cc_pool = _nr_unreg
        elif _nr4_cc == "(미분류)":
            _cc_pool = [p for p in _nr_unreg if not p.get("category","")]
        else:
            _cc_pool = [p for p in _nr_unreg if p.get("category","") == _nr4_cc]

        # 등록 제외 규칙 (자동화 탭 Task 7에서 설정 — 자동 등록과 동일 규칙)
        _x_dropped = []
        try:
            import naver_register_service as _nrs_x
            _x_rules = _nrs_x.parse_exclude_rules(settings)
            if _nrs_x.has_exclude_rules(_x_rules):
                _x_kept, _x_dropped = _nrs_x.filter_excluded(_cc_pool, _x_rules)
                if _x_dropped and not st.checkbox(
                    f"🚫 제외 규칙에 걸린 {len(_x_dropped)}개도 표시",
                    value=False, key="nr4_show_excluded",
                    help="자동화 탭 → Task 7 → '등록 제외 규칙'에서 설정합니다.",
                ):
                    _cc_pool = _x_kept
                else:
                    _x_dropped = []
        except Exception:
            pass

        st.caption(f"후보 상품: {len(_cc_pool)}개"
                   + (f" (제외 규칙 {len(_x_dropped)}개 숨김)" if _x_dropped else ""))
        st.divider()

        # ── 장바구니 뷰어 ──────────────────────────────────────────────
        _nr4_cart_v = st.session_state.get("nr4_cart", [])
        if _nr4_cart_v:
            with st.expander(f"🛒 장바구니 {len(_nr4_cart_v)}/{_CART_MAX}개", expanded=False):
                _cart_by_cat = {}
                for _ci_item in _nr4_cart_v:
                    _ckey = _ci_item["cat_name"].split(" > ")[-1]
                    _cart_by_cat.setdefault(_ckey, []).append(_ci_item)
                for _ccat_name, _citems in _cart_by_cat.items():
                    st.markdown(f"**{_ccat_name}** ({len(_citems)}개)")
                    for _ci_item in _citems:
                        _cic1, _cic2 = st.columns([5, 1])
                        _cic1.caption(f"  • {_ci_item['product']['costco_name']}")
                        if _cic2.button("✖", key=f"cart_rm_{_ci_item['product']['match_keyword']}",
                                        use_container_width=True):
                            st.session_state["nr4_cart"] = [
                                i for i in _nr4_cart_v
                                if i["product"]["match_keyword"] != _ci_item["product"]["match_keyword"]
                            ]
                            st.rerun()
            st.divider()

        # ── STEP 2: 네이버 카테고리 선택 ─────────────────────────────
        st.markdown("#### STEP 2 — 네이버 카테고리 선택")

        _nr4_ncat_id   = st.session_state.get("nr4_naver_cat_id", "")
        _nr4_ncat_name = st.session_state.get("nr4_naver_cat_name", "")

        _ns1, _ns2, _ns3 = st.columns([4, 1, 2])
        _nr4_srch_kw = _ns1.text_input(
            "네이버 카테고리 검색", placeholder="예: 냉동피자, 과자, 건강기능식품",
            key="nr4_ncat_kw", label_visibility="collapsed",
        )
        if _ns2.button("🔍 검색", key="nr4_ncat_search", use_container_width=True) and _nr4_srch_kw.strip():
            with st.spinner("검색 중..."):
                _nr4_sr, _nr4_se = naver_api.search_naver_categories(api_id, api_secret, _nr4_srch_kw.strip())
            st.session_state["nr4_ncat_results"] = _nr4_sr if not _nr4_se else []
            if _nr4_se: st.warning(f"검색 오류: {_nr4_se}")
            elif not _nr4_sr: st.info("검색 결과 없음")

        _nr4_catlist = st.session_state.get("nr4_ncat_results", [])
        if _nr4_catlist:
            _nr4_catopts = [f"{c['id']} — {c['full_name']}" for c in _nr4_catlist]
            _nr4_chosen  = st.selectbox("검색 결과에서 카테고리 선택", _nr4_catopts, key="nr4_ncat_sel")
            if st.button("✅ 이 카테고리로 설정", key="nr4_ncat_confirm", type="primary"):
                _nr4_cid   = _nr4_chosen.split(" — ")[0].strip()
                _nr4_cname = _nr4_chosen.split(" — ", 1)[1] if " — " in _nr4_chosen else ""
                st.session_state["nr4_naver_cat_id"]   = _nr4_cid
                st.session_state["nr4_naver_cat_name"] = _nr4_cname
                st.session_state.pop("nr4_ai_results", None)
                st.rerun()

        if _nr4_ncat_id:
            _ns3.success(f"선택됨: {_nr4_ncat_name.split(' > ')[-1]}")
            _ns3.caption(_nr4_ncat_name)
        else:
            _ns3.info("카테고리를 선택하세요")

        st.divider()

        # ── STEP 3: 상품명 검색 + AI 추천 ──────────────────────────
        st.markdown("#### STEP 3 — 상품명 검색 + AI 추천")

        _nk1, _nk2, _nk3 = st.columns([3, 1, 1])
        _nr4_kw = _nk1.text_input(
            "상품명 키워드 (선택사항)", placeholder="예: 피자, 치즈, 새우",
            key="nr4_prod_kw", label_visibility="collapsed",
        )

        _can_ai = bool(_nr4_ncat_id and _cc_pool)
        if _nk2.button("🤖 AI 추천", key="nr4_ai_btn", type="primary",
                        use_container_width=True, disabled=not _can_ai):
            # 점수 계산 함수
            def _nr4_score(prod_name, cat_name, kw):
                _cat_terms = set()
                for _part in cat_name.split(" > ")[-2:]:
                    for _w in _nr_re.sub(r'[/·,]', ' ', _part).split():
                        if len(_w) > 1: _cat_terms.add(_w.lower())
                _prod_lower = prod_name.lower()
                _prod_terms = set(_nr_re.sub(r'[()[\]/,\s]', ' ', _prod_lower).split())
                _overlap    = len(_cat_terms & _prod_terms)
                _kw_bonus   = 2 if kw and kw.lower() in _prod_lower else 0
                return _overlap + _kw_bonus

            # 키워드 필터
            _kw_stripped = (_nr4_kw or "").strip()
            _pool_filtered = [
                p for p in _cc_pool
                if not _kw_stripped or _kw_stripped.lower() in p["costco_name"].lower()
            ]

            # 점수 계산 및 정렬
            _scored = []
            for _p in _pool_filtered:
                _s = _nr4_score(_p["costco_name"], _nr4_ncat_name, _kw_stripped)
                _scored.append((_s, _p))
            _scored.sort(key=lambda x: -x[0])

            # 점수 없어도 전체 표시 (낮은 관련도 포함)
            st.session_state["nr4_ai_results"] = [
                {**p, "_score": s} for s, p in _scored
            ]
            st.rerun()

        if _nk3.button("🔄 초기화", key="nr4_reset", use_container_width=True):
            for _k in ["nr4_ai_results","nr4_naver_cat_id","nr4_naver_cat_name",
                        "nr4_ncat_results","nr4_costco_cat"]:
                st.session_state.pop(_k, None)
            st.rerun()

        # ── STEP 4: 체크박스 목록 + 업로드 ──────────────────────────
        _nr4_results = st.session_state.get("nr4_ai_results", [])

        if not _nr4_results:
            if not _can_ai:
                st.info("네이버 카테고리를 선택한 후 🤖 AI 추천 버튼을 클릭하세요.")
        else:
            st.divider()
            _high  = [p for p in _nr4_results if p["_score"] >= 2]
            _mid   = [p for p in _nr4_results if p["_score"] == 1]
            _low   = [p for p in _nr4_results if p["_score"] == 0]

            st.markdown(
                f"**추천 결과** — "
                f"<span style='color:#1a7a4a'>높음 {len(_high)}개</span> · "
                f"<span style='color:#b8860b'>보통 {len(_mid)}개</span> · "
                f"<span style='color:#888'>낮음 {len(_low)}개</span>  "
                f"(총 {len(_nr4_results)}개)",
                unsafe_allow_html=True,
            )

            _reg_r1, _reg_r2 = st.columns(2)
            _nr4_as  = _reg_r1.text_input("A/S 전화번호", value=_gs("naver_as_tel") or "",
                                           placeholder="010-0000-0000", key="nr4_as")
            _nr4_stk = _reg_r2.number_input("재고 수량", value=100, step=10, key="nr4_stk")

            # 헤더
            _rh = st.columns([0.5, 0.8, 0.8, 4, 2])
            for _hc, _ht in zip(_rh, ["선택","관련도","이미지","상품명","판매가"]):
                _hc.markdown(f"**{_ht}**")
            st.markdown("<hr style='margin:2px 0'>", unsafe_allow_html=True)

            _sel_all4 = st.checkbox("전체 선택/해제", value=True, key="nr4_chk_all")
            _checked4 = []

            def _score_badge(s):
                if s >= 2: return "🟢"
                if s == 1: return "🟡"
                return "⚪"

            for _ri4, _rp4 in enumerate(_nr4_results):
                _rrow4 = st.columns([0.5, 0.8, 0.8, 4, 2])
                _chk4  = _rrow4[0].checkbox(
                    "", value=(_sel_all4 and _rp4["_score"] >= 1),
                    key=f"nr4_chk_{_ri4}", label_visibility="collapsed",
                )
                _rrow4[1].markdown(_score_badge(_rp4["_score"]))
                _rimg4 = _rp4.get("image_url") or _rp4.get("local_image") or ""
                if _rimg4:
                    _rrow4[2].markdown(
                        f"<img src='{_rimg4}' width='44' height='44' "
                        f"style='object-fit:cover;border-radius:4px'>",
                        unsafe_allow_html=True,
                    )
                else:
                    _rrow4[2].caption("없음")
                _rrow4[3].markdown(_rp4["costco_name"])
                _rp4_price = int(_rp4.get("sale_price") or 0) or int(_rp4.get("unit_price") or 0)
                _rrow4[4].markdown(
                    f"{fmt(_rp4_price)}원" if _rp4_price
                    else "<span style='color:red'>가격 없음</span>",
                    unsafe_allow_html=True,
                )
                if _chk4:
                    _checked4.append(_rp4)
                st.markdown(
                    "<hr style='margin:-2px 0 -4px 0;border-color:#f0f0f0'>",
                    unsafe_allow_html=True,
                )

            # 경고
            _no_price4 = [p["costco_name"][:18] for p in _checked4
                           if not (int(p.get("sale_price") or 0) or int(p.get("unit_price") or 0))]
            _no_img4   = [p["costco_name"][:18] for p in _checked4
                           if not (p.get("image_url") or p.get("local_image"))]
            if _no_price4: st.warning(f"가격 없음: {', '.join(_no_price4[:3])}")
            if _no_img4:   st.warning(f"이미지 없음: {', '.join(_no_img4[:3])}")

            # 장바구니 추가 버튼
            _CART_MAX  = 30
            _cart_now  = st.session_state.get("nr4_cart", [])
            _cart_mks  = {i["product"]["match_keyword"] for i in _cart_now}
            _new_items = [p for p in _checked4 if p["match_keyword"] not in _cart_mks]
            _slots_left = _CART_MAX - len(_cart_now)
            _can_add    = bool(_new_items) and bool(_nr4_ncat_id) and _slots_left > 0

            _add_c1, _add_c2 = st.columns([2, 3])
            if _add_c1.button(
                f"➕ 장바구니에 {min(len(_new_items), max(_slots_left,0))}개 추가",
                key="nr4_add_cart", type="primary",
                disabled=not _can_add,
            ):
                _to_add = _new_items[:_slots_left]
                for _ap in _to_add:
                    _cart_now.append({
                        "product":  _ap,
                        "cat_id":   _nr4_ncat_id,
                        "cat_name": _nr4_ncat_name,
                    })
                st.session_state["nr4_cart"] = _cart_now
                _added_mks = {p["match_keyword"] for p in _to_add}
                st.session_state["nr4_ai_results"] = [
                    p for p in _nr4_results if p["match_keyword"] not in _added_mks
                ]
                st.rerun()

            if len(_cart_now) >= _CART_MAX:
                _add_c2.warning(f"장바구니 {_CART_MAX}개 한도 초과 — 먼저 일괄 등록 후 추가하세요.")
            elif _new_items:
                _add_c2.caption(
                    f"장바구니 {len(_cart_now)}/{_CART_MAX}개 · "
                    f"추가 가능 {min(len(_new_items), _slots_left)}개"
                )
            if not _new_items and _checked4:
                _add_c2.info("선택한 상품이 이미 모두 장바구니에 있습니다.")

    # ── 카테고리 기본 매핑 (보조) ────────────────────────────────────
    st.divider()
    _nr_all_costco_cats = sorted({p.get("category","") for p in _nr_all if p.get("category","")})
    _cat_map_cnt = sum(1 for c in _nr_all_costco_cats if (_cat_map.get(c) or {}).get("id"))
    with st.expander(f"⚙️ 카테고리 기본 매핑 — {_cat_map_cnt}/{len(_nr_all_costco_cats)} 완료",
                     expanded=False):
        st.caption("코스트코 카테고리별 네이버 기본 카테고리 ID입니다. 제품별 ID 없을 때 보조로 사용됩니다.")
        _mh1, _mh2 = st.columns([4, 1])
        _map_kw = _mh1.text_input("검색", placeholder="예: 냉동, 건강식품", key="map_srch_kw")
        if _mh2.button("🔍 검색", key="map_srch_btn") and _map_kw.strip():
            _msr, _ = naver_api.search_naver_categories(api_id, api_secret, _map_kw.strip())
            st.session_state["map_srch_res"] = _msr
        if st.session_state.get("map_srch_res"):
            _ms_opts = ["— 선택하세요 —"] + [f"{c['id']} — {c['full_name']}" for c in st.session_state["map_srch_res"]]
            _ms_sel  = st.selectbox("결과", _ms_opts, key="map_srch_sel")
            if _ms_sel != "— 선택하세요 —":
                st.info(f"ID: **{_ms_sel.split(' — ')[0].strip()}**")
        st.divider()
        for _ccat in _nr_all_costco_cats:
            _cur = _cat_map.get(_ccat) or {}
            _cur_id = _cur.get("id","") if isinstance(_cur, dict) else str(_cur or "")
            _mc1, _mc2 = st.columns([2, 3])
            _mc1.markdown(f"**{_ccat}**")
            if _cur_id: _mc1.caption(f"현재: `{_cur_id}`")
            _mc2.text_input(f"ID ({_ccat})", value=_cur_id, placeholder="예: 50001234",
                            key=f"mapid_{_ccat}", label_visibility="collapsed")
        if st.button("💾 저장", key="map_save_btn", type="primary"):
            _new_map = {}
            for _ccat in _nr_all_costco_cats:
                _v = (st.session_state.get(f"mapid_{_ccat}") or "").strip()
                if _v:
                    _new_map[_ccat] = {"id": _v, "name": ""}
            set_setting(USERNAME, "naver_cat_mappings", _nr_json.dumps(_new_map, ensure_ascii=False))
            st.success(f"✅ {len(_new_map)}개 저장 완료!")
            st.rerun()

    # ── 등록 완료 목록 ────────────────────────────────────────────────
    if _nr_reg:
        with st.expander(f"✅ 등록 완료 ({len(_nr_reg)}개)", expanded=False):
            st.dataframe(pd.DataFrame([{
                "상품명": p["costco_name"], "카테고리": p.get("category",""),
                "판매가": f"{fmt(int(p.get('sale_price') or 0))}원",
                "네이버번호": p.get("naver_product_no",""),
            } for p in _nr_reg]), use_container_width=True, hide_index=True)
