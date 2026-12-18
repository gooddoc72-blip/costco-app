"""📦 제품 DB 페이지 — pages_lib 자동 추출."""
import os
import io
import sys
import json
import subprocess
import sqlite3
from datetime import datetime, timedelta

import streamlit as st
import pandas as pd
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
    find_shared_by_code, set_shared_barcode,
    get_user_db, init_user_db, get_setting, set_setting, get_all_settings, get_all_products,
    upsert_user_private, get_all_products_merged, upsert_product,
    bulk_update_category, link_naver_to_shared, unlink_naver_from_shared,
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
from pages_lib._product_db_categories import (
    map_naver_category, guess_category_from_name,
)
from pages_lib._product_db_naver_import import render_naver_import_section

try:
    import naver_api
    HAS_NAVER_API = True
except ImportError:
    HAS_NAVER_API = False
    naver_api = None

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


def _split_editor(key_prefix: str, sq_val: int, pack_price: int, product_no: str,
                  naver_no: str = '', container=None) -> int:
    """소분 판매 체크 + 소분수 + 낱개 원가 미리보기. → 저장할 split_qty 반환.

    소분 판매는 지금까지 split_qty 대신 '낱개용 상품을 따로 만들고 단가를 직접
    나눠 넣는' 방식으로 운영돼 왔다. 그러면 그 단가가 팩값인지 낱개값인지
    데이터에 안 남고, 코스트코 팩 가격이 바뀔 때마다 낱개 행을 일일이 고쳐야 한다.
    split_qty로 적으면 매입가는 팩 단가 하나만 유지하면 되고, 장보기 팩 수 올림·
    재고 환산·[소분÷N] 배지·소분 필터가 전부 자동으로 붙는다.

    ⚠️ 매칭 규약: 소분 상품은 **코스트코 상품번호를 비우고 네이버 상품번호로 매칭**한다.
       (services.match_product_to_db의 0순위 경로. 코스트코 번호가 남아 있으면 공유DB의
        팩 가격·이름이 이 행을 가로챈다.)
    """
    c = container if container is not None else st
    c1, c2, c3 = c.columns([1.3, 1.0, 4.2])
    on = c1.checkbox(
        "🔵 소분 판매", value=sq_val > 1, key=f"{key_prefix}_on",
        help="코스트코 팩을 나눠 낱개로 파는 상품입니다. 매입가에는 낱개값이 아니라 "
             "**팩 단가(코스트코에서 실제로 사는 가격)** 를 넣으세요. "
             "매칭은 코스트코 번호가 아니라 네이버 상품번호로 잡습니다.",
    )
    if not on:
        c3.caption("매입가 = 코스트코에서 사는 가격 그대로 (나누지 않음)")
        return 1
    n = int(c2.number_input("몇 개로 나눔", value=max(2, int(sq_val or 1)),
                            min_value=2, max_value=50, step=1, key=f"{key_prefix}_n"))
    pack = int(pack_price or 0)
    if pack > 0:
        c3.markdown(
            f"팩 **{fmt(pack)}원** ÷ {n} = 낱개 원가 "
            f"<span style='color:#1565C0;font-weight:700'>{fmt(pack // n)}원</span>",
            unsafe_allow_html=True,
        )
        # 지금까지는 낱개값을 매입가에 직접 넣어 왔다. 그 행에서 소분을 켜면
        #   낱개값이 또 N으로 나뉘어 원가가 1/N로 깎인다(포카리 784와 같은 사고).
        if int(sq_val or 1) <= 1:
            c3.caption(f"❗ 지금 매입가 {fmt(pack)}원이 **낱개값**이라면 팩 단가 "
                       f"**{fmt(pack * n)}원**으로 고쳐 넣으세요. 그대로 두면 원가가 "
                       f"{fmt(pack // n)}원으로 또 깎입니다.")
    else:
        c3.caption("⚠️ 매입가(팩 단가)가 0원입니다 — 팩 가격을 넣어야 낱개 원가가 계산됩니다.")
    if str(product_no or '').strip():
        c3.caption("⚠️ 코스트코 상품번호가 남아 있습니다 — 소분 상품은 번호를 **비우고** "
                   "네이버 상품번호로 매칭해야 공유DB 팩 가격이 이 행을 덮지 않습니다.")
    elif not str(naver_no or '').strip():
        c3.caption("⚠️ 네이버 상품번호가 없습니다 — 소분 상품은 이 번호로 매칭하므로 "
                   "비어 있으면 주문과 연결되지 않습니다.")
    else:
        c3.caption(f"✅ 네이버 상품번호 {naver_no} 로 매칭됩니다 (코스트코 번호 없음 = 정상)")
    return n



@st.cache_data(ttl=300, show_spinner=False)
def _pack_ambiguous(username):
    """묶음배수 미지정 상품 — 상품마다 이름을 분석해 1.6초 걸린다. 저장 때 비운다."""
    from db import get_pack_ambiguous_products
    return get_pack_ambiguous_products(username, only_unset=True)


def _render_pack_multiplier(USERNAME: str):
    """묶음배수 분류 — 상품명 "x N개"가 상품마다 뜻이 달라 명시 지정이 필요한 상품 목록."""
    from db import set_pack_multiplier
    try:
        rows = _pack_ambiguous(USERNAME)
    except Exception:
        return
    risky = [r for r in rows if r.get('risky')]
    if not rows:
        return

    _title = f"🔢 묶음 상품 분류 필요 — {len(rows)}건"
    if risky:
        _title += f"  ⚠️ 구입가격이 부풀 수 있는 상품 {len(risky)}건"
    with st.expander(_title, expanded=False):
        st.caption(
            '상품명의 **"x N개"** 는 상품마다 뜻이 다릅니다. '
            '`신라면 120g x 30개`는 **30개들이 한 박스**(내용물 설명)라 곱하면 안 되고, '
            '`그릭요거트 x 2개`는 **2개를 함께 파는 것**이라 곱해야 합니다. '
            '상품명만으로는 구분할 수 없어 직접 지정해 주셔야 합니다.')
        if risky:
            st.warning(
                f"⚠️ 아래 **{len(risky)}건**은 소분수가 1인데 상품명의 숫자만큼 구입가격이 곱해지고 있습니다. "
                "내용물 설명이라면 **'내용물 설명'**을 골라 주세요. (소분수가 2 이상인 상품은 "
                "계산이 상쇄되어 지금도 정상입니다)")
        st.caption("지정 전까지는 **현재 계산 그대로** 유지됩니다 — 값이 바뀌지 않습니다.")

        for r in rows:
            name = r['store_product_name'] or r['costco_name'] or ''
            with st.container(border=True):
                c1, c2, c3 = st.columns([3.4, 1.5, 1])
                c1.markdown(("⚠️ " if r['risky'] else "") + f"**{name[:60]}**")
                _now_cost = (int(r['unit_price'] or 0) //
                             max(1, int(r['split_qty'] or 1))) * int(r['applied'])
                c1.caption(
                    f"매입가 {fmt(int(r['unit_price'] or 0))}원 · 소분 {r['split_qty']} · "
                    f"현재 배수 **×{r['applied']}** → 1주문 구입가격 **{fmt(_now_cost)}원**"
                    + (f"  (상품명은 x{r['name_factor']}, 50 초과라 1로 처리 중)"
                       if r['name_factor'] > 50 else ""))
                pick = c2.radio(
                    "이 상품명의 뜻은?",
                    ["내용물 설명 (곱하지 않음)", f"{r['name_factor']}개 묶음 (곱함)"],
                    key=f"pk_{r['id']}", label_visibility="collapsed",
                    index=0 if r['risky'] else 1)
                if c3.button("저장", key=f"pkb_{r['id']}", use_container_width=True,
                             type="primary"):
                    val = 1 if pick.startswith("내용물") else max(2, int(r['name_factor']))
                    set_pack_multiplier(USERNAME, r['id'], val)
                    _pack_ambiguous.clear()
                    if callable(invalidate_data_cache):
                        invalidate_data_cache()
                    st.session_state.pop('_pcalc_match_cache', None)  # 수익계산 캐시 무효화
                    st.success(f"저장 — 배수 ×{val}")
                    st.rerun()


def _render_delivery_section(USERNAME):
    """등록되는 모든 상품에 같은 배송 조건을 걸기 위한 프리셋.

    예전엔 반품/교환배송비 5000원과 택배사 CJ가 코드에 박혀 있었고,
    카페24 경로는 무료배송으로 등록하면서 택배비를 판매가에 넣지 않아
    배송비만큼 그대로 손해였다."""
    with st.expander("🚚 배송 설정 (등록 시 일괄 적용)", expanded=False):
        st.caption(
            "여기 저장한 값이 **앞으로 등록되는 모든 상품**에 그대로 적용됩니다. "
            "(카페24 대행등록·배치, 코스트코 자동등록 공통)")

        _cur = naver_api.merge_delivery(_load_preset(USERNAME, 'naver_delivery_preset'))

        _types = list(naver_api.FEE_TYPES)
        _d1, _d2 = st.columns(2)
        _fee_type = _d1.selectbox(
            "배송비 유형", _types,
            index=_types.index(_cur['fee_type']) if _cur['fee_type'] in _types else 0,
            format_func=lambda t: naver_api.FEE_TYPE_LABELS.get(t, t), key="dv_type",
            help="무료배송은 노출·전환에 유리하지만 택배비를 판매가에 녹여야 손해가 "
                 "없습니다. 수량별은 정해진 수량마다 배송비를 다시 부과합니다.")

        _comp_codes = list(naver_api.DELIVERY_COMPANIES.keys())
        _comp = _d2.selectbox(
            "택배사", _comp_codes,
            index=_comp_codes.index(_cur['company']) if _cur['company'] in _comp_codes else 0,
            format_func=lambda c: f"{naver_api.DELIVERY_COMPANIES[c]} ({c})", key="dv_comp")

        _ship_cost, _base_fee = 0, 0
        _repeat_qty = int(_cur['repeat_quantity'])
        _free_amt = int(_cur['free_conditional_amount'])
        _f1, _f2 = st.columns(2)
        if _fee_type == 'FREE':
            _ship_cost = _f1.number_input(
                "택배비 (판매가에 포함)", min_value=0, max_value=50000, step=500,
                value=int(_cur['ship_cost']), key="dv_ship",
                help="무료배송으로 등록하는 대신 이 금액을 판매가에 더합니다. "
                     "카페24 가격에 이미 배송비가 반영돼 있다면 0으로 두세요.")
        else:
            _base_fee = _f1.number_input(
                "구매자 부담 배송비", min_value=10, max_value=50000, step=500,
                value=max(10, int(_cur['base_fee'] or 3000)), key="dv_base",
                help="네이버 최소 10원")
            if _fee_type == 'UNIT_QUANTITY_PAID':
                _repeat_qty = _f2.number_input(
                    "반복부과 수량", min_value=1, max_value=1000, step=1,
                    value=max(1, _repeat_qty), key="dv_rep",
                    help="이 수량마다 배송비를 다시 부과합니다. "
                         "예: 2 → 1~2개 3,000원 / 3~4개 6,000원")
            elif _fee_type == 'CONDITIONAL_FREE':
                _free_amt = _f2.number_input(
                    "무료 조건금액", min_value=0, max_value=10000000, step=1000,
                    value=int(_free_amt or 50000), key="dv_free",
                    help="주문금액이 이 금액 이상이면 배송비 무료")

        _e2, _e3 = st.columns(2)
        _return_fee = _e2.number_input(
            "반품 배송비", min_value=0, max_value=50000, step=500,
            value=int(_cur['return_fee']), key="dv_ret")
        _exchange_fee = _e3.number_input(
            "교환 배송비", min_value=0, max_value=50000, step=500,
            value=int(_cur['exchange_fee']), key="dv_exc")

        _a1, _a2 = st.columns(2)
        _jeju_fee = _a1.number_input(
            "제주 추가 배송비", min_value=0, max_value=50000, step=500,
            value=int(_cur['jeju_fee']), key="dv_jeju",
            help="제주 주문에 추가로 받는 배송비. 0이면 받지 않습니다.")
        _island_fee = _a2.number_input(
            "제주 외 도서산간 추가 배송비", min_value=0, max_value=50000, step=500,
            value=int(_cur['island_fee']), key="dv_island",
            help="울릉도 등 제주 외 도서산간 주문에 추가로 받는 배송비. 0이면 받지 않습니다.")

        _new = {'ship_cost': int(_ship_cost), 'fee_type': _fee_type,
                'base_fee': int(_base_fee), 'repeat_quantity': int(_repeat_qty),
                'free_conditional_amount': int(_free_amt),
                'return_fee': int(_return_fee),
                'exchange_fee': int(_exchange_fee), 'company': _comp,
                'jeju_fee': int(_jeju_fee), 'island_fee': int(_island_fee)}

        if _fee_type == 'FREE' and int(_ship_cost) == 0:
            st.warning("⚠️ 무료배송인데 택배비가 0입니다 — 배송비를 회수하지 못해 "
                       "판매 건마다 실제 택배비만큼 손해입니다.")

        # 판매가 영향 미리보기 — 숫자로 보여줘야 감이 온다
        try:
            import cafe24_register_service as _c24
            _mg = st.number_input("미리보기 마진율 %", min_value=0, max_value=300, step=5,
                                  value=10, key="dv_prev_margin")
            _ex = _c24.calc_sale_price(10000, _mg, _ship_cost if _fee_type == 'FREE' else 0)
            _lbl = naver_api.FEE_TYPE_LABELS.get(_fee_type, _fee_type)
            if _fee_type == 'FREE':
                _lbl += " (택배비 %s원 판매가 포함)" % format(_ship_cost, ',')
            elif _fee_type == 'UNIT_QUANTITY_PAID':
                _lbl += " %s원 / %d개마다" % (format(_base_fee, ','), _repeat_qty)
            elif _fee_type == 'CONDITIONAL_FREE':
                _lbl += " %s원 (%s원 이상 무료)" % (format(_base_fee, ','),
                                                 format(_free_amt, ','))
            else:
                _lbl += " %s원" % format(_base_fee, ',')
            st.caption("예시 — 원가 10,000원 · 마진 %d%% · %s → 판매가 **%s원**"
                       % (_mg, _lbl, format(_ex, ',')))
        except Exception:
            pass

        if st.button("💾 배송 설정 저장", type="primary", key="dv_save"):
            _save_preset(USERNAME, 'naver_delivery_preset', _new)
            st.success("✅ 저장했습니다 — 이후 등록되는 상품에 적용됩니다.")
            st.rerun()


def _load_preset(username, key):
    from db import get_setting
    try:
        return json.loads(get_setting(username, key) or "{}")
    except Exception:
        return {}


def _save_preset(username, key, val):
    from db import set_setting
    set_setting(username, key, json.dumps(val))


def _render_benefit_section(USERNAME, api_id, api_secret):
    """스마트스토어 상품의 구매/리뷰 포인트를 한 번에 설정한다.

    스마트스토어 관리자에서 상품마다 손으로 넣던 '혜택 등록'을 API로 일괄 처리.
    상품 1건당 GET+PUT 2회라 수백 건이면 몇 분 걸린다 — 진행률을 보여준다."""
    if not (api_id and api_secret):
        return
    with st.expander("🎁 구매/리뷰 혜택 일괄 적용 (스마트스토어 포인트)", expanded=False):
        st.caption(
            "리뷰 작성·구매 시 지급할 포인트를 **기존 상품 전체에 한 번에** 설정합니다. "
            "0으로 두면 그 항목은 지급하지 않습니다. "
            "즉시할인·복수구매할인 등 다른 혜택은 건드리지 않습니다.")

        _defaults = _load_preset(USERNAME, 'naver_benefit_preset')

        _c1, _c2, _c3 = st.columns(3)
        _vals = {}
        _vals['text_review'] = _c1.number_input(
            "텍스트 리뷰", min_value=0, max_value=100000, step=10,
            value=int(_defaults.get('text_review', 50)), key="bn_text")
        _vals['photo_review'] = _c2.number_input(
            "포토/동영상 리뷰", min_value=0, max_value=100000, step=10,
            value=int(_defaults.get('photo_review', 100)), key="bn_photo")
        _vals['store_member_review'] = _c3.number_input(
            "스토어찜 고객 리뷰 추가", min_value=0, max_value=100000, step=10,
            value=int(_defaults.get('store_member_review', 0)), key="bn_member")
        _c4, _c5, _c6 = st.columns(3)
        _vals['after_text_review'] = _c4.number_input(
            "한달사용 텍스트 리뷰", min_value=0, max_value=100000, step=10,
            value=int(_defaults.get('after_text_review', 100)), key="bn_atext")
        _vals['after_photo_review'] = _c5.number_input(
            "한달사용 포토/동영상", min_value=0, max_value=100000, step=10,
            value=int(_defaults.get('after_photo_review', 100)), key="bn_aphoto")
        _vals['purchase_point'] = _c6.number_input(
            "구매 시 지급 포인트", min_value=0, max_value=100000, step=10,
            value=int(_defaults.get('purchase_point', 0)), key="bn_purchase")

        if not any(_vals.values()):
            st.info("모든 값이 0입니다 — 적용하면 기존 리뷰/구매 포인트가 **제거**됩니다.")

        # 대상 상품 — 스토어에서 직접 읽는다(로컬 DB 동기화 상태와 무관하게 정확)
        if st.button("🔎 대상 상품 불러오기", key="bn_load"):
            with st.spinner("스마트스토어 상품 목록 조회 중..."):
                _lst, _lerr = naver_api.get_product_list(api_id, api_secret)
            if _lerr:
                st.error(f"조회 실패: {_lerr}")
            else:
                st.session_state['_bn_list'] = _lst or []
            st.rerun()

        _blist = st.session_state.get('_bn_list')
        if _blist is None:
            st.caption("먼저 '대상 상품 불러오기'를 누르세요.")
            return
        st.markdown(f"대상 상품 **{len(_blist)}개**")

        _only_sale = st.checkbox("판매중 상품만", value=True, key="bn_onsale")
        _targets = [b for b in _blist
                    if (not _only_sale) or str(b.get('status', '')).upper() == 'SALE']
        _limit = st.number_input(
            "이번에 적용할 최대 건수", min_value=1, max_value=2000, step=10,
            value=min(50, max(1, len(_targets))), key="bn_limit",
            help="상품 1건당 API 2회(조회+수정)라 수백 건이면 몇 분 걸립니다. "
                 "처음엔 적게 걸어 결과를 확인하고 늘리세요.")
        _targets = _targets[:int(_limit)]
        st.caption(f"적용 대상 {len(_targets)}개 "
                   f"(전체 {len(_blist)}개 중 필터·상한 적용)")

        if st.button(f"🎁 {len(_targets)}개에 혜택 적용", type="primary",
                     key="bn_apply", disabled=not _targets):
            _prog = st.progress(0.0)
            _live = st.empty()
            _ok, _rows = 0, []
            for _i, _b in enumerate(_targets):
                _prog.progress((_i + 1) / len(_targets))
                _pno = (_b.get('originProductNo') or _b.get('productNo')
                        or _b.get('id') or '')
                _nm = str(_b.get('productName') or '')[:30]
                if not _pno:
                    _rows.append({'상품': _nm, '결과': '❌ 상품번호 없음'})
                    continue
                _r, _e, _used = naver_api.update_product_benefits(
                    api_id, api_secret, _pno, _vals)
                if _r:
                    _ok += 1
                else:
                    _rows.append({'상품': _nm, '결과': f'❌ {str(_e)[:110]}'})
                _live.markdown(f"`{_i + 1}/{len(_targets)}` 성공 {_ok} / 실패 {len(_rows)}")
            _prog.empty()
            _save_preset(USERNAME, 'naver_benefit_preset', _vals)
            if _rows:
                st.warning(f"완료 — 성공 {_ok}건 / 실패 {len(_rows)}건")
                st.dataframe(pd.DataFrame(_rows), use_container_width=True,
                             hide_index=True)
            else:
                st.success(f"✅ {_ok}건 모두 적용했습니다.")

        # 적용 확인 — 한 건만 읽어서 실제로 들어갔는지 본다
        if _targets and st.button("🔬 첫 상품 혜택 확인(적용 검증)", key="bn_verify"):
            _pno = (_targets[0].get('originProductNo')
                    or _targets[0].get('productNo') or '')
            _cb, _ce = naver_api.get_product_benefits(api_id, api_secret, _pno)
            if _ce:
                st.error(_ce)
            else:
                st.write(f"상품 {_pno} 현재 혜택:")
                st.json(_cb or {"(비어 있음)": "혜택 미설정"})


def _render_costco_audit(USERNAME):
    """코스트코 번호 점검·자동 등록 — 번호가 빈 상품은 채우고, 다른 상품 번호가 붙은 것은 고친다.

    주문을 받을 때 상품DB의 코스트코번호가 주문에 그대로 박혀 영수증과 맞춰진다. 네이버 상품을
    복사·재활용하면 옛 번호가 남아 전혀 다른 상품이 영수증에 붙었다(12/17 그릭요거트↔블루베리,
    길리안↔메르시). 무겁게 도는 점검이라 버튼을 눌렀을 때만 돈다.
    """
    import pandas as _pd6
    _sk = f"pdb_audit_{USERNAME}"
    with st.expander("🧪 코스트코 번호 점검·자동 등록 — 번호 없는 상품 채우기 · 다른 상품 번호 고치기",
                     expanded=bool(st.session_state.get(_sk))):
        st.caption("주문에 붙는 코스트코 번호는 **이 상품DB 번호**에서 옵니다. 번호가 틀리면 영수증 정산에서 "
                   "전혀 다른 상품과 맞춰지고, 비어 있으면 이름으로 추정합니다. "
                   "**확실한 추천(정산 이력·이름 일치 높음)은 미리 체크**돼 있습니다.")
        if st.button("🔍 점검 실행", key=f"pdb_audit_go_{USERNAME}"):
            from db_products import audit_costco_numbers as _aud
            with st.spinner("상품명과 코스트코 번호를 대조하는 중… (상품이 많으면 1분 가까이 걸립니다)"):
                try:
                    st.session_state[_sk] = _aud(USERNAME)
                except Exception as _e:
                    st.error(f"점검 실패: {str(_e)[:160]}")
                    st.session_state[_sk] = []
            st.session_state[_sk + "_ran"] = True
        rows = st.session_state.get(_sk) or []
        if not rows:
            if st.session_state.get(_sk + "_ran"):
                st.success("✅ 고칠 것이 없습니다 — 번호가 빈 상품에 추천할 번호가 없고, 의심 번호도 없습니다.")
            return
        _ns = sum(1 for r in rows if r['kind'] == 'suspect')
        _nm = len(rows) - _ns
        st.markdown(f"**🔀 번호 의심 {_ns}건 · ➕ 번호 없음(추천 있음) {_nm}건**")
        _df = _pd6.DataFrame([{
            '적용': bool(r['sure']),
            '판정': '🔀 번호 의심' if r['kind'] == 'suspect' else '➕ 번호 없음',
            '내 상품명': r['name'][:40],
            '네이버번호': r['naver_no'] or r['origin_no'],
            '지금 번호': r['cur'],
            '지금 번호 상품': (r['cur_name'] or '')[:24],
            '새 번호': r['sug'],
            '새 번호 상품': (r['sug_name'] or '')[:24],
            '근거': r['sug_src'] or ('추천 없음 — 새 번호를 직접 적으세요' if r['kind'] == 'suspect' else ''),
            '_id': r['id'],
        } for r in rows])
        _ed = st.data_editor(
            _df, hide_index=True, use_container_width=True, key=f"pdb_audit_ed_{USERNAME}_{len(rows)}",
            disabled=['판정', '내 상품명', '네이버번호', '지금 번호', '지금 번호 상품', '새 번호 상품', '근거'],
            column_config={'적용': st.column_config.CheckboxColumn('적용'),
                           '새 번호': st.column_config.TextColumn(
                               '새 번호', help='추천이 틀렸거나 없으면 맞는 코스트코 번호를 직접 적으세요'),
                           '_id': None})
        _pick = [r for r in _ed.to_dict('records')
                 if r.get('적용') and str(r.get('새 번호') or '').strip()
                 and str(r.get('새 번호') or '').strip() != str(r.get('지금 번호') or '').strip()]
        st.caption("🔀 번호 의심은 **상품명과 그 번호의 코스트코 상품명이 전혀 다른** 것입니다 — 네이버 상품을 "
                   "복사하거나 다른 상품으로 바꿔 팔면서 옛 번호가 남은 경우가 많습니다. 실제로 같은 상품이면 "
                   "체크하지 마세요. 바꾼 번호는 **다음 주문부터** 적용되고, 이미 받은 주문은 영수증 정산에서 고칩니다.")
        if st.button(f"✅ 체크한 {len(_pick)}건 번호 등록", key=f"pdb_audit_apply_{USERNAME}",
                     type="primary", disabled=not _pick):
            from db_products import set_costco_number as _setc
            _n = 0
            for r in _pick:
                try:
                    _n += _setc(USERNAME, int(r['_id']), str(r['새 번호']).strip(), by=USERNAME)
                except Exception:
                    pass
            try:
                invalidate_data_cache()
            except Exception:
                pass
            _done = {int(r['_id']) for r in _pick}
            st.session_state[_sk] = [r for r in rows if int(r['id'] or 0) not in _done]
            st.success(f"✅ {_n}개 상품의 코스트코 번호를 등록했습니다.")
            st.rerun()


def _render_option_map(USERNAME, IS_ADMIN):
    """🏷 옵션별 코스트코 상품번호 — 한 리스팅에 여러 상품이 묶인 경우.

    매핑은 지금까지 **상품번호 하나 → 코스트코번호 하나**였다. 그래서 한 상품에
    서로 다른 코스트코 상품이 옵션으로 묶여 있으면(모둠전 / 동그랑땡 …) 어느
    옵션이 팔렸든 같은 번호로 잡혔다 — 영수증 매칭도 재고 차감도 엉뚱한 상품에서
    일어난다. products.naver_option_code 컬럼은 진작 만들어 뒀지만 읽고 쓰는
    코드가 없어 비어 있었다.

    목록은 **주문에 실제로 나타난 옵션**만 낸다. 네이버에서 옵션 조합을 전부
    끌어오면 안 팔리는 옵션까지 채우느라 시간이 든다.
    """
    from datetime import date as _date, timedelta as _td
    from db import get_option_rows, get_option_map, upsert_option_map, get_all_users

    with st.expander("🏷 옵션별 코스트코 상품번호 — 한 상품에 여러 코스트코 상품이 "
                     "묶여 있을 때", expanded=False):
        st.caption("옵션마다 **다른 코스트코 상품**이면 여기서 옵션별로 번호를 지정하세요. "
                   "지정하면 다음 주문 수집부터 그 옵션은 그 번호로 잡혀 "
                   "**영수증 매칭·재고 차감이 옵션 단위로 맞습니다.** "
                   "옵션이 같은 상품의 수량 차이일 뿐이면 여기 건드리지 말고 "
                   "제품 DB의 **묶음수량**을 쓰세요.")

        _tu = USERNAME
        c0, c1, c2 = st.columns([1.4, 1, 1])
        if IS_ADMIN:
            try:
                _us = [u['username'] for u in (get_all_users() or [])
                       if not u.get('is_admin')]
            except Exception:
                _us = []
            if _us:
                _dm = {u: u for u in _us}
                try:
                    _dm = {u['username']: (u.get('display_name') or u['username'])
                           for u in get_all_users()}
                except Exception:
                    pass
                _opts = [USERNAME] + [u for u in _us if u != USERNAME]
                _tu = c0.selectbox("판매자", _opts,
                                   format_func=lambda v: _dm.get(v, v), key="pdb_opt_u")
        _df = c1.date_input("주문일 시작", value=_date.today() - _td(days=60),
                            key="pdb_opt_from")
        _dt = c2.date_input("주문일 끝", value=_date.today(), key="pdb_opt_to")

        _rows = get_option_rows(_tu, str(_df), str(_dt)) or []
        if not _rows:
            st.caption("그 기간 주문에 옵션이 붙은 건이 없습니다. "
                       "(옵션 없는 단일 상품은 여기 나오지 않습니다)")
            return
        _map = get_option_map(_tu)

        _tbl = [{
            '상품명': str(r['product_name'])[:34],
            '네이버번호': str(r['product_no']),
            '옵션': str(r['option_info'])[:28],
            '옵션번호': str(r['option_code']),
            '팔린건수': int(r['cnt'] or 0),
            '현재 붙은 번호': str(r.get('costco_no') or ''),
            '코스트코번호': str(_map.get((str(r['product_no']), str(r['option_code'])),
                                    '') or ''),
        } for r in _rows]
        _ed = st.data_editor(
            pd.DataFrame(_tbl), use_container_width=True, hide_index=True,
            key=f"pdb_opt_ed_{_tu}_{_df}_{_dt}",
            disabled=['상품명', '네이버번호', '옵션', '옵션번호', '팔린건수',
                      '현재 붙은 번호'],
            column_config={
                '팔린건수': st.column_config.NumberColumn('팔린건수', format='%d'),
                '현재 붙은 번호': st.column_config.TextColumn(
                    '현재 붙은 번호', help='지금 주문에 굳어 있는 코스트코번호입니다. '
                                      '옵션이 달라도 같은 번호면 구분이 안 되고 있는 것입니다.'),
                '코스트코번호': st.column_config.TextColumn(
                    '코스트코번호', help='이 옵션이 실제로 어느 코스트코 상품인지 적으세요. '
                                    '비우면 매핑이 지워지고 상품번호 기준으로 돌아갑니다.'),
            })

        _new = _ed.to_dict('records')
        _chg = []
        for _i, _r in enumerate(_new):
            _was = _tbl[_i]['코스트코번호']
            _now = str(_r.get('코스트코번호') or '').strip()
            if _now != _was:
                _chg.append({'username': _tu,
                             'naver_pno': _tbl[_i]['네이버번호'],
                             'option_code': _tbl[_i]['옵션번호'],
                             'option_name': _tbl[_i]['옵션'],
                             'costco_pno': _now,
                             'product_name': _tbl[_i]['상품명']})
        # 같은 번호가 여러 옵션에 붙어 있으면 구분이 안 되고 있다는 신호다
        _same = {}
        for _r in _tbl:
            _k = (_r['네이버번호'], _r['현재 붙은 번호'])
            if _r['현재 붙은 번호']:
                _same.setdefault(_k, 0)
                _same[_k] += 1
        _dupe = [k for k, v in _same.items() if v > 1]
        if _dupe:
            st.warning(f"⚠️ **옵션이 여러 개인데 같은 코스트코번호가 붙은 상품 "
                       f"{len(_dupe)}종** — 지금은 옵션이 구분되지 않고 있습니다. "
                       "옵션마다 다른 상품이라면 아래 표에서 번호를 나눠 적으세요.")

        if st.button(f"💾 옵션 매핑 {len(_chg)}건 저장", key=f"pdb_opt_save_{_tu}",
                     type="primary", disabled=not _chg):
            _r2 = upsert_option_map(_chg, updated_by=USERNAME)
            st.success(f"✅ 저장 {_r2['saved']}건"
                       + (f" · 지움 {_r2['removed']}건" if _r2['removed'] else "")
                       + " — **다음 주문 수집부터** 이 번호로 잡힙니다. "
                         "이미 저장된 주문은 바뀌지 않습니다.")
            st.rerun()


def render(USERNAME: str, IS_ADMIN: bool, settings: dict):
    """📦 제품 DB 탭 렌더링."""
    def _gs(k, default=""):
        return settings.get(k) or default
    api_id = _gs("api_client_id")
    api_secret = _gs("api_client_secret")
    channel_seller_id = _gs("channel_seller_id")
    excel_pw = _gs("excel_password")

    st.header("📦 제품 가격 DB 관리")
    st.caption("🔗 공유 필드(매입가·상품명)는 읽기전용 — 영수증 업로드 또는 관리자 탭에서 수정 | ✏️ 판매가·배송비는 개인별 수정 가능")

    _render_pack_multiplier(USERNAME)

    # ── 🧹 이전 스토어 상품 정리 (현재 API 키 스토어에 없는 네이버 상품 삭제) ──
    with st.expander("🧹 이전 스토어 상품 정리 — 현재 스토어에 없는 네이버 상품 삭제", expanded=False):
        st.caption("스토어를 옮긴 경우 DB에 남은 **이전 스토어 상품**(현재 API 키로 접근 불가·순위추적/태그에서 혼란)을 정리합니다. "
                   "현재 스토어 상품목록을 API로 조회해, 거기 없는 네이버(from_naver) 상품만 삭제합니다.")
        if not (api_id and api_secret):
            st.info("설정 탭 > 네이버 커머스 API 키가 필요합니다.")
        else:
            from db import get_all_products as _get_all_prods, delete_user_products_by_ids as _del_prods
            import naver_api as _clean_napi
            if st.button("🔎 분석 (삭제 대상 미리보기)", key="clean_analyze", use_container_width=True):
                with st.spinner("현재 스토어 상품목록 조회 중..."):
                    _cur_list, _cerr = _clean_napi.get_product_list(api_id, api_secret)
                if _cerr:
                    st.error(f"현재 스토어 조회 실패: {_cerr}")
                else:
                    _valid = set()
                    for _it in (_cur_list or []):
                        for _k in ('originProductNo', 'channelProductNo'):
                            _v = str(_it.get(_k) or '').strip()
                            if _v:
                                _valid.add(_v)
                    _stale = []
                    for _p in _get_all_prods(USERNAME):
                        if int(_p.get('from_naver') or 0) != 1:
                            continue
                        _nos = {str(_p.get('naver_origin_pno') or '').strip(),
                                str(_p.get('naver_channel_pno') or '').strip()}
                        _nos.discard('')
                        if not (_nos & _valid):   # 현재 스토어에 하나도 없으면 이전 스토어 상품
                            _stale.append(_p)
                    st.session_state['_clean_stale_ids'] = [_p['id'] for _p in _stale]
                    st.session_state['_clean_cur_n'] = len(_valid)
                    st.session_state['_clean_stale_sample'] = [
                        str(_p.get('costco_name') or '')[:45] for _p in _stale[:10]]
                    st.rerun()

            _stale_ids = st.session_state.get('_clean_stale_ids')
            if _stale_ids is not None:
                st.warning(f"현재 스토어 상품 {st.session_state.get('_clean_cur_n', 0)}개 확인 · "
                           f"**삭제 대상(이전 스토어) 상품: {len(_stale_ids)}개**")
                for _nm in st.session_state.get('_clean_stale_sample', []):
                    st.caption(f"• {_nm}")
                if len(_stale_ids) > 10:
                    st.caption(f"… 외 {len(_stale_ids) - 10}개")
                if _stale_ids:
                    _cc1, _cc2 = st.columns([1, 2])
                    if _cc1.button(f"🗑 {len(_stale_ids)}개 삭제 실행", key="clean_delete",
                                   type="primary", use_container_width=True):
                        _n = _del_prods(USERNAME, _stale_ids)
                        if callable(invalidate_data_cache):
                            invalidate_data_cache()
                        for _k in ('_clean_stale_ids', '_clean_cur_n', '_clean_stale_sample'):
                            st.session_state.pop(_k, None)
                        st.success(f"✅ 이전 스토어 상품 {_n}개 삭제 완료")
                        st.rerun()
                    _cc2.caption("⚠️ 되돌릴 수 없습니다. 현재 스토어 상품은 삭제되지 않습니다.")
                else:
                    st.success("✅ 삭제할 이전 스토어 상품이 없습니다. (모두 현재 스토어 소속)")

    # ── 관리자 전용: 카페24·바코드/사진 매입가 수정 ──
    if IS_ADMIN:
        # ── 🏷 바코드·사진으로 매입가(코스트코 가격) 수정 (매장용) ────────
        with st.expander("🏷 바코드·사진으로 매입가 수정 — 매장에서 스캔/촬영", expanded=False):
            _sp_all = cached_shared_products() if callable(cached_shared_products) else get_shared_products()
            _sp_by_pno = {str(s.get('product_no', '')).strip(): s for s in _sp_all
                          if str(s.get('product_no', '')).strip()}
            st.caption("코스트코 매장에서 가격표를 촬영하거나 바코드를 스캔/입력 → 그 상품의 "
                       "**공유 매입가**를 수정합니다. 사진에 **바코드 아래 숫자**가 함께 찍히면 "
                       "그 바코드도 같이 저장돼, 다음부터는 바코드만 찍어도 상품을 찾습니다.")

            def _save_price(pno, sp, price, name='', barcode=None):
                _cn = (sp or {}).get('costco_name') or name or pno
                _kw = (sp or {}).get('match_keyword') or _cn
                upsert_shared_store_price(costco_name=_cn, keyword=_kw, price=int(price),
                                          product_no=pno, updated_by=USERNAME,
                                          source='barcode', barcode=barcode)
                if callable(invalidate_data_cache):
                    invalidate_data_cache()

            _tab_cam, _tab_scan = st.tabs(["📷 사진/카메라 판독", "⌨ 바코드/번호 입력"])

            with _tab_cam:
                import ai_service as _ai_pt
                # AI 키는 공유 인프라 — 전역(공용) → 본인 → 타 계정 순 폴백
                _pt_key, _pt_gkey = _ai_pt.get_ai_keys(settings)
                if not (_pt_key or _pt_gkey):
                    st.info("사진 판독은 설정 탭 > 🤖 AI 설정에 Anthropic 또는 Gemini 키가 필요합니다.")
                else:
                    # 매장에서 가격표를 여러 장 연속으로 찍어 한 번에 올리는 흐름
                    _ptc1, _ptc2 = st.columns(2)
                    with _ptc1:
                        _pt_shots = st.file_uploader(
                            "📷 가격표 촬영 (누르면 카메라 · 여러 장)",
                            type=['jpg', 'jpeg', 'png', 'webp', 'heic', 'heif'],
                            key="pt_shot", accept_multiple_files=True)
                    with _ptc2:
                        _pt_files = st.file_uploader(
                            "🖼 갤러리·파일에서 선택",
                            type=['jpg', 'jpeg', 'png', 'webp', 'heic', 'heif'],
                            key="pt_up", accept_multiple_files=True)
                    from pages_lib.receipt_page import inject_native_camera as _inj_cam, _image_for_ai
                    _inj_cam("가격표 촬영")
                    st.caption("가격표의 **좌측 상단 상품번호**와 **최종가**가 선명하게 나오도록 가까이 찍어주세요.")

                    _pt_ups = list(_pt_shots or []) + list(_pt_files or [])
                    _pt_cache = st.session_state.setdefault('_pt_multi', {})
                    _todo_pt = [u for u in _pt_ups
                                if f"{getattr(u, 'name', '?')}|{getattr(u, 'size', 0)}" not in _pt_cache]
                    if _todo_pt:
                        _pbar = st.progress(0.0, text="가격표 판독 중...")
                        for _i, _u in enumerate(_todo_pt, 1):
                            _pbar.progress(_i / len(_todo_pt), text=f"가격표 판독 중... ({_i}/{len(_todo_pt)})")
                            _sig = f"{getattr(_u, 'name', '?')}|{getattr(_u, 'size', 0)}"
                            _img, _ierr = _image_for_ai(_u)
                            if _ierr:
                                _pt_cache[_sig] = {'_error': _ierr, '_name': getattr(_u, 'name', '사진')}
                                continue
                            _info, _perr = _ai_pt.analyze_price_tag(_pt_key, _img[0], _img[1],
                                                                    gemini_key=_pt_gkey)
                            _pt_cache[_sig] = ({'_error': _perr or '판독 실패',
                                                '_name': getattr(_u, 'name', '사진')}
                                               if (_perr or not _info)
                                               else dict(_info, _name=getattr(_u, 'name', '사진')))
                        _pbar.empty()

                    _pt_done = [(k, v) for k, v in _pt_cache.items()
                                if not v.get('_error') and not v.get('_saved')]
                    _pt_bad = [(k, v) for k, v in _pt_cache.items() if v.get('_error')]
                    for _bk, _bv in _pt_bad:
                        _bc1, _bc2 = st.columns([4, 1])
                        _bc1.error(f"⚠️ {_bv.get('_name', '사진')} — {_bv['_error']}")
                        if _bc2.button("🔄 재시도", key=f"pt_retry_{abs(hash(_bk))}"):
                            _pt_cache.pop(_bk, None); st.rerun()

                    if len(_pt_done) > 1:
                        # 여러 장 → 표로 한눈에 보고 일괄 저장
                        _rows_pt = []
                        for _k, _v in _pt_done:
                            _sp0 = _sp_by_pno.get(_v.get('product_no', ''))
                            _rows_pt.append({
                                '상품번호': _v.get('product_no', '') or '—',
                                '상품명': (_sp0 or {}).get('costco_name') or _v.get('product_name', ''),
                                '현재 매입가': int((_sp0 or {}).get('unit_price') or 0),
                                '판독 가격': int(_v.get('price') or 0),
                                '구분': '수정' if _sp0 else ('신규' if _v.get('product_no') else '번호없음'),
                            })
                        st.dataframe(pd.DataFrame(_rows_pt), use_container_width=True, hide_index=True)
                        _ok_pt = [(k, v) for k, v in _pt_done
                                  if v.get('product_no') and int(v.get('price') or 0) > 0]
                        if st.button(f"💾 {len(_ok_pt)}건 제품가격 DB에 일괄 저장",
                                     key="pt_save_all", type="primary", use_container_width=True,
                                     disabled=not _ok_pt):
                            _n_pt = 0
                            for _k, _v in _ok_pt:
                                _save_price(_v['product_no'], _sp_by_pno.get(_v['product_no']),
                                            int(_v['price']), name=_v.get('product_name', ''),
                                            barcode=(_v.get('barcode') or None))
                                _pt_cache[_k]['_saved'] = True
                                _n_pt += 1
                            st.success(f"✅ {_n_pt}건 저장 완료")
                            st.rerun()

                    # 1장이면 종전처럼 개별 확인·저장 (신규 등록 시 상품명 입력 필요)
                    _r = _pt_done[0][1] if len(_pt_done) == 1 else None
                    if _r:
                        _pno = _r['product_no']; _sp = _sp_by_pno.get(_pno)
                        st.markdown(f"**판독 결과** — 상품번호 `{_pno or '?'}` · 가격 **{fmt(_r['price'])}원** · "
                                    f"{str(_r['product_name'])[:34]}"
                                    + (f" · 바코드 `{_r.get('barcode')}`" if _r.get('barcode') else ""))
                        if not _pno:
                            st.warning("상품번호를 못 읽었습니다. 가격표(좌상단 번호)가 선명하게 나오도록 다시 촬영하세요.")
                        elif _sp:
                            st.markdown(f"공유DB: **{str(_sp['costco_name'])[:30]}** · 현재 매입가 "
                                        f"{fmt(int(_sp.get('unit_price') or 0))}원")
                            _np = st.number_input("새 매입가", value=int(_r['price']), min_value=0, step=100, key="pt_np")
                            if st.button("💾 매입가 수정", key="pt_save", type="primary"):
                                _save_price(_pno, _sp, _np, barcode=(_r.get('barcode') or None))
                                st.session_state['_pt_multi'] = {}
                                st.success(f"✅ {str(_sp['costco_name'])[:20]} 매입가 → {fmt(_np)}원"); st.rerun()
                        else:
                            st.warning(f"공유DB에 상품번호 {_pno}가 없습니다 — 신규로 등록합니다.")
                            _nm = st.text_input("상품명", value=_r['product_name'], key="pt_addname")
                            _np = st.number_input("매입가", value=int(_r['price']), min_value=0, step=100, key="pt_addprice")
                            if st.button("➕ 공유DB 신규 등록", key="pt_add", type="primary") and _np > 0:
                                _save_price(_pno, None, _np, name=_nm,
                                            barcode=(_r.get('barcode') or None))
                                st.session_state['_pt_multi'] = {}
                                st.success(f"✅ {_pno} 신규 등록 {fmt(_np)}원"); st.rerun()

            with _tab_scan:
                st.caption("블루투스 바코드 스캐너(키보드형)로 스캔하면 번호가 자동 입력됩니다. 없으면 직접 입력.")
                _sc = st.text_input("바코드 스캔 / 상품번호", key="pt_scan_no",
                                    placeholder="예: 713160 (스캔 시 자동입력)")
                _sc = "".join(ch for ch in (_sc or '') if ch.isdigit())
                if _sc:
                    # 상품번호로 먼저, 없으면 바코드로 찾는다. 코스트코 진열 라벨의
                    # 바코드 숫자는 상품번호와 다를 수 있어 둘 다 봐야 한다.
                    _sp = _sp_by_pno.get(_sc) or find_shared_by_code(_sc)
                    if _sp and str(_sp.get('product_no') or '') != _sc:
                        st.info(f"🏷 바코드 {_sc} → 상품번호 "
                                f"**{_sp.get('product_no')}** 로 찾았습니다.")
                    if _sp:
                        st.markdown(f"**{str(_sp['costco_name'])[:34]}** · 현재 매입가 "
                                    f"{fmt(int(_sp.get('unit_price') or 0))}원")
                        _np = st.number_input("새 매입가", value=int(_sp.get('unit_price') or 0),
                                              min_value=0, step=100, key="pt_scan_np")
                        _cur_bc = str(_sp.get('barcode') or '')
                        _new_bc = st.text_input(
                            "바코드 (비어 있으면 이번 스캔값을 저장)", value=_cur_bc,
                            key="pt_scan_bc",
                            help="다음부터 이 바코드만 찍어도 이 상품이 바로 나옵니다.")
                        if st.button("💾 매입가 수정", key="pt_scan_save", type="primary"):
                            _bc = "".join(ch for ch in (_new_bc or '') if ch.isdigit())
                            if not _bc and _sc != str(_sp.get('product_no') or ''):
                                _bc = _sc          # 스캔값이 상품번호가 아니면 바코드로 본다
                            _save_price(str(_sp.get('product_no') or _sc), _sp, _np,
                                        barcode=(_bc or None))
                            st.success(f"✅ 매입가 → {fmt(_np)}원"
                                       + (f" · 바코드 {_bc} 저장" if _bc else ""))
                            st.rerun()
                    else:
                        st.warning(f"공유DB에 상품번호·바코드 {_sc}가 없습니다 — 신규로 등록합니다.")
                        _nm = st.text_input("상품명", key="pt_scan_name")
                        _c1s, _c2s = st.columns(2)
                        _pn_in = _c1s.text_input("코스트코 상품번호", value=_sc,
                                                 key="pt_scan_pno",
                                                 help="스캔값이 바코드라면 여기에 라벨 좌측 상단 "
                                                      "상품번호를 넣으세요.")
                        _bc_in = _c2s.text_input("바코드", value=_sc, key="pt_scan_bcnew")
                        _np = st.number_input("매입가", min_value=0, step=100, key="pt_scan_addprice")
                        if st.button("➕ 신규 등록", key="pt_scan_add", type="primary") and _np > 0:
                            _pn2 = "".join(ch for ch in (_pn_in or '') if ch.isdigit()) or _sc
                            _bc2 = "".join(ch for ch in (_bc_in or '') if ch.isdigit())
                            _save_price(_pn2, None, _np, name=_nm, barcode=(_bc2 or None))
                            st.success(f"✅ {_pn2} 신규 등록 {fmt(_np)}원"
                                       + (f" · 바코드 {_bc2}" if _bc2 else ""))
                            st.rerun()

        # ── 🛒 카페24 상품 가격 수정 (라이브 스토어 반영) ────────────
        _cf_mall = _gs('cafe24_mall_id'); _cf_cid = _gs('cafe24_client_id'); _cf_tok = _gs('cafe24_access_token')
        if _cf_mall and _cf_cid and _cf_tok:
            with st.expander("🛒 카페24 상품 가격 수정 — 검색 후 새 가격 입력·변경 (라이브 반영)", expanded=False):
                import cafe24_api
                _cf_creds = {'mall_id': _cf_mall, 'client_id': _cf_cid,
                             'client_secret': _gs('cafe24_client_secret'),
                             'access_token': _cf_tok, 'refresh_token': _gs('cafe24_refresh_token'),
                             'expires_at': _gs('cafe24_token_expires_at')}
                def _cf_save(t):
                    set_setting(USERNAME, 'cafe24_access_token', t.get('access_token', ''))
                    set_setting(USERNAME, 'cafe24_refresh_token', t.get('refresh_token', ''))
                    set_setting(USERNAME, 'cafe24_token_expires_at', t.get('expires_at', ''))
                _cq1, _cq2 = st.columns([4, 1])
                _cf_q = _cq1.text_input("상품명 검색", key="cf_price_q",
                                        placeholder="상품명 일부 입력 (비우면 최근 등록 상품)",
                                        label_visibility="collapsed")
                if _cq2.button("🔎 조회", key="cf_price_search", use_container_width=True):
                    with st.spinner("카페24 상품 조회 중..."):
                        _prods, _perr = cafe24_api.search_products(_cf_creds, _cf_q, save_tokens=_cf_save)
                    st.session_state['_cf_prods'] = [] if _perr else (_prods or [])
                    if _perr:
                        st.error(f"조회 실패: {_perr}")
                _cf_prods = st.session_state.get('_cf_prods') or []
                _cf_flash = st.session_state.pop('_cf_price_flash', None)
                if _cf_flash:
                    st.success(_cf_flash)   # rerun 후에도 완료 메시지 유지
                if _cf_prods:
                    st.caption(f"{len(_cf_prods)}개 — 새 가격 입력 후 '가격변경'을 누르면 카페24 스토어에 즉시 반영됩니다.")
                    for _p in _cf_prods[:30]:
                        _pno = _p['product_no']
                        _pc1, _pc2, _pc3 = st.columns([4, 1.6, 1.2])
                        _pc1.markdown(
                            f"<div style='padding-top:6px'>{str(_p['product_name'])[:42]} "
                            f"<span style='color:#999;font-size:11px'>#{_pno} · 현재 {fmt(int(_p['price']))}원</span></div>",
                            unsafe_allow_html=True)
                        _new_price = _pc2.number_input("새가격", value=int(_p['price']), min_value=0,
                                                       step=100, key=f"cfp_{_pno}",
                                                       label_visibility="collapsed")
                        if _pc3.button("가격변경", key=f"cfpb_{_pno}", use_container_width=True):
                            with st.spinner("변경 중..."):
                                _ok, _uerr = cafe24_api.update_product_price(
                                    _cf_creds, _pno, _new_price, save_tokens=_cf_save)
                            if _ok:
                                _p['price'] = int(_new_price)   # 목록 캐시 갱신
                                st.session_state['_cf_price_flash'] = (
                                    f"✅ {str(_p['product_name'])[:20]} → {fmt(int(_new_price))}원 변경 완료")
                                st.rerun()
                            else:
                                _pc3.error("실패"); st.error(f"가격변경 실패: {_uerr}")
                else:
                    st.caption("상품명으로 검색하거나 빈 칸으로 조회하면 카페24 상품이 나타납니다.")

    # ── 네이버 상품 등록 폼 ─────────────────────────────────────────
    _nreg_sp_id = st.session_state.get('naver_reg_sp_id')
    if _nreg_sp_id is not None:
        _nreg_kw = st.session_state.get('naver_reg_kw', '')
        conn_auth = sqlite3.connect(AUTH_DB)
        conn_auth.row_factory = sqlite3.Row
        _sp = conn_auth.execute("SELECT * FROM shared_products WHERE id=?", (_nreg_sp_id,)).fetchone()
        conn_auth.close()

        if _sp:
            _sp = dict(_sp)
            with st.expander(f"🛍 네이버 스마트스토어 상품 등록 — {_sp['costco_name']}", expanded=True):
                if not HAS_NAVER_API:
                    st.error("naver_api.py 없음")
                elif not api_id or not api_secret:
                    st.warning("⚙️ 설정 탭에서 네이버 API 키를 먼저 입력하세요.")
                else:
                    _saved_cat = _sp.get('naver_category_id') or _gs('naver_default_category') or ''
                    _saved_as  = _gs('naver_as_tel') or ''

                    _reg_name = st.text_input("상품명", value=_sp['costco_name'][:100], key="nreg_name")

                    # ── 카테고리 검색 UI ──────────────────────────────────
                    st.markdown("**네이버 카테고리**")
                    _cat_col1, _cat_col2 = st.columns([4, 1])
                    _cat_kw = _cat_col1.text_input(
                        "카테고리 키워드 검색",
                        placeholder="예: 냉동, 건강식품, 피자",
                        key="nreg_cat_kw",
                        label_visibility="collapsed",
                    )
                    _cat_search_btn = _cat_col2.button("🔍 검색", key="nreg_cat_search")

                    if _cat_search_btn and _cat_kw.strip():
                        with st.spinner("카테고리 검색 중..."):
                            _cat_results, _cat_err = naver_api.search_naver_categories(
                                api_id, api_secret, _cat_kw.strip()
                            )
                        if _cat_err:
                            st.warning(f"카테고리 검색 오류: {_cat_err}")
                            st.session_state['nreg_cat_results'] = []
                        elif not _cat_results:
                            st.info("검색 결과 없음")
                            st.session_state['nreg_cat_results'] = []
                        else:
                            st.session_state['nreg_cat_results'] = _cat_results

                    _cat_results_now = st.session_state.get('nreg_cat_results', [])
                    if _cat_results_now:
                        _cat_options = [f"{c['id']} — {c['full_name']}" for c in _cat_results_now]
                        _cat_sel_idx = 0
                        if _saved_cat:
                            _match = next((i for i, c in enumerate(_cat_results_now) if c['id'] == _saved_cat), None)
                            if _match is not None:
                                _cat_sel_idx = _match
                        _cat_chosen = st.selectbox(
                            "카테고리 선택",
                            options=_cat_options,
                            index=_cat_sel_idx,
                            key="nreg_cat_select",
                        )
                        _reg_cat = _cat_chosen.split(" — ")[0].strip() if _cat_chosen else _saved_cat
                        st.caption(f"선택된 카테고리 ID: `{_reg_cat}`")
                    else:
                        _reg_cat = st.text_input(
                            "카테고리 ID 직접 입력",
                            value=_saved_cat,
                            placeholder="예: 50000803",
                            key="nreg_cat",
                            label_visibility="collapsed",
                        )
                        if _saved_cat:
                            st.caption(f"저장된 카테고리 ID: `{_saved_cat}`")
                        else:
                            st.caption("키워드 검색 후 선택하거나 ID를 직접 입력하세요.")

                    _cat_refresh_col1, _cat_refresh_col2 = st.columns([6, 1])
                    if _cat_refresh_col2.button("🔄 카테고리 갱신", key="nreg_cat_refresh", help="네이버 카테고리 캐시를 강제 갱신합니다"):
                        with st.spinner("카테고리 목록 갱신 중..."):
                            _rf_cats, _rf_err = naver_api.load_naver_category_cache(api_id, api_secret, force_refresh=True)
                        if _rf_err:
                            st.error(f"갱신 실패: {_rf_err}")
                        else:
                            st.success(f"✅ {len(_rf_cats):,}개 카테고리 갱신 완료")
                    # ─────────────────────────────────────────────────────

                    rc3, rc4, rc5 = st.columns(3)
                    _up = next((x for x in cached_merged(USERNAME) if x.get('shared_id') == _nreg_sp_id), {})
                    _def_price = int(_up.get('sale_price') or 0) or int(_sp.get('unit_price') or 0)
                    _def_fee   = int(_up.get('shipping_fee') or 0)
                    _reg_price = rc3.number_input("판매가 (원)", value=_def_price, step=100, key="nreg_price")
                    _reg_fee   = rc4.number_input("배송비 (0=무료)", value=_def_fee, step=500, key="nreg_fee")
                    _reg_stock = rc5.number_input("재고 수량", value=100, step=10, key="nreg_stock")

                    rc6, rc7 = st.columns(2)
                    _reg_as   = rc6.text_input("A/S 전화번호", value=_saved_as, placeholder="010-0000-0000", key="nreg_as")
                    _reg_orig = rc7.selectbox("원산지", ["국내산 (03)", "해외산 (04)"], key="nreg_orig")
                    _orig_code = "03" if "03" in _reg_orig else "04"

                    _image_src = _sp.get('local_image') or _sp.get('image_url') or ''
                    if _image_src:
                        st.image(_image_src, width=80, caption="등록 이미지")
                    else:
                        st.warning("이미지 없음 — 크롤링 후 재시도 권장")

                    btn_c1, btn_c2 = st.columns([1, 4])
                    if btn_c2.button("✖ 취소", key="nreg_cancel"):
                        st.session_state.pop('naver_reg_sp_id', None)
                        st.session_state.pop('naver_reg_kw', None)
                        st.rerun()

                    if btn_c1.button("🛍 네이버 등록", key="nreg_submit", type="primary"):
                        if not _reg_cat.strip():
                            st.error("카테고리 ID를 입력하세요.")
                        elif not _reg_price:
                            st.error("판매가를 입력하세요.")
                        elif not _image_src:
                            st.error("이미지가 없습니다. 먼저 크롤링을 실행하세요.")
                        else:
                            with st.spinner("이미지 업로드 중..."):
                                _cdn_url, _err = naver_api.upload_product_image(api_id, api_secret, _image_src)
                            if _err or not _cdn_url:
                                st.error(f"이미지 업로드 실패: {_err}")
                            else:
                                with st.spinner("네이버 상품 등록 중..."):
                                    _result, _err2 = naver_api.register_product(api_id, api_secret, {"reg_user": USERNAME,  # 수량을 셀 계정
                                        "name": _reg_name,
                                        "sale_price": _reg_price,
                                        "image_url": _cdn_url,
                                        "category_id": _reg_cat.strip(),
                                        "stock": _reg_stock,
                                        "shipping_fee": _reg_fee,
                                        "after_service_tel": _reg_as,
                                        "origin_code": _orig_code,
                                    })
                                if _err2 or not _result:
                                    st.error(f"상품 등록 실패: {_err2}")
                                else:
                                    _npno = _result.get("origin_product_no", "")
                                    # 사용자 products 테이블에 네이버 등록 정보 저장
                                    # - costco_name = 사용자가 입력한 네이버 상품명 (_reg_name)
                                    # - sale_price/shipping_fee = 네이버 등록 가격
                                    # - from_naver=1 → 네이버 등록 상품 필터에서 표시
                                    upsert_user_private(USERNAME, _nreg_kw,
                                                        _reg_name,
                                                        sale_price=int(_reg_price or 0),
                                                        shipping_fee=int(_reg_fee or 0),
                                                        naver_product_no=_npno,
                                                        from_naver=1,
                                                        naver_origin_pno=_npno)
                                    # 카테고리 ID를 shared_products 및 사용자 기본값으로 저장
                                    try:
                                        _ca = sqlite3.connect(AUTH_DB)
                                        _ca.execute("UPDATE shared_products SET naver_category_id=? WHERE id=?",
                                                    (_reg_cat.strip(), _nreg_sp_id))
                                        _ca.commit(); _ca.close()
                                    except Exception:
                                        pass
                                    set_setting(USERNAME, 'naver_default_category', _reg_cat.strip())
                                    set_setting(USERNAME, 'naver_as_tel', _reg_as)
                                    st.success(f"✅ 등록 완료! 네이버 상품번호: {_npno}")
                                    st.session_state.pop('naver_reg_sp_id', None)
                                    st.session_state.pop('naver_reg_kw', None)
                                    st.rerun()
        else:
            st.session_state.pop('naver_reg_sp_id', None)
            st.session_state.pop('naver_reg_kw', None)

    # ── 저장 완료 결과 요약 ─────────────────────────
    _ni_res = st.session_state.pop('_naver_import_result', None)
    if _ni_res:
        st.success(
            f"✅ **총 {_ni_res['total']}개 상품 저장 완료**  &nbsp;|&nbsp;  "
            f"✅ 판매중 {_ni_res['sale']}개  &nbsp;  "
            f"🟠 품절 {_ni_res['oos']}개  &nbsp;  "
            f"🚫 판매중지 {_ni_res['susp']}개"
        )
        st.info("🛍 네이버 등록 상품 필터로 이동했습니다.")

    # ── 네이버 스마트스토어 상품 가져오기 ─────────────────────────
    render_naver_import_section(USERNAME, api_id, api_secret, channel_seller_id, invalidate_data_cache)

    # ── 배송 설정 (등록 시 일괄 적용) ─────────────────────────────
    _render_delivery_section(USERNAME)

    # ── 구매/리뷰 혜택 일괄 적용 ──────────────────────────────────
    _render_benefit_section(USERNAME, api_id, api_secret)

    # ── 기존 네이버 상품 카테고리 일괄 적용 ───────────────────────
    _all_prods_for_cat = cached_merged(USERNAME)
    _no_cat_naver = [p for p in (_all_prods_for_cat or [])
                     if int(p.get('from_naver') or 0) == 1 and not p.get('category', '')]
    if _no_cat_naver:
        with st.expander(f"🏷 기존 네이버 상품 카테고리 일괄 적용 ({len(_no_cat_naver)}개 미분류)", expanded=False):
            st.caption(
                f"카테고리가 없는 네이버 상품 {len(_no_cat_naver)}개가 있습니다. "
                "상품명 키워드로 카테고리를 자동 추정해 저장합니다."
            )
            if st.button("🏷 상품명으로 카테고리 자동 분류", key="bulk_cat_btn", type="primary"):
                _cat_map = {}
                _ok = _skip = 0
                for _bp in _no_cat_naver:
                    _pid = _bp.get('private_id')
                    if not _pid:
                        _skip += 1
                        continue
                    _guessed = guess_category_from_name(_bp.get('costco_name', ''))
                    if _guessed:
                        _cat_map[_pid] = _guessed
                        _ok += 1
                    else:
                        _skip += 1
                if _cat_map:
                    bulk_update_category(USERNAME, _cat_map)
                    invalidate_data_cache()
                st.success(f"✅ {_ok}개 분류 완료, {_skip}개 키워드 미매칭 (미분류 유지)")
                st.rerun()

    # ── 네이버 ↔ 매장가격 상품 매칭 ───────────────────────────────
    _all_for_match = cached_merged(USERNAME)
    # 미연결 네이버 상품: from_naver=1 이고 shared_id가 없는 것 (user-only)
    _unlinked_naver = [p for p in (_all_for_match or [])
                       if int(p.get('from_naver') or 0) == 1
                       and p.get('shared_id') is None
                       and p.get('private_id') is not None]
    # 공유DB 상품 (매장가격 있는 것 우선 정렬)
    _shared_all = cached_shared_products() if callable(cached_shared_products) else get_shared_products()

    if _unlinked_naver and _shared_all:
        from utils import ProductMatcher
        
        # 속도 향상을 위해 공유DB 특징 미리 추출
        for sp in _shared_all:
            if 'features' not in sp:
                sp['features'] = ProductMatcher.extract_features(sp['costco_name'])

        _shared_names = {sp['id']: sp['costco_name'] for sp in _shared_all}

        with st.expander(f"🔗 네이버 상품 ↔ 매장 상품 매칭 ({len(_unlinked_naver)}개 미연결)", expanded=False):
            st.caption(
                "네이버에서 가져온 상품과 영수증으로 등록된 매장 상품을 연결합니다. "
                "네이버 상품명의 수량/용량이 매장 상품과 다르면 매칭에서 제외됩니다."
            )
            # 검색 필터
            _mq = st.text_input("🔍 네이버 상품명 검색", placeholder="상품명 일부 입력",
                                key="match_search_q", label_visibility="visible")
            _disp_list = _unlinked_naver
            if _mq.strip():
                _mql = _mq.strip().lower()
                _disp_list = [p for p in _unlinked_naver if
                              _mql in (p.get('naver_name') or p.get('costco_name', '')).lower()]
            st.caption(f"검색 결과: {len(_disp_list)}개")

            # 페이지네이션
            _MP = 20
            _mp_total = max(1, (len(_disp_list) + _MP - 1) // _MP)
            if 'match_page' not in st.session_state:
                st.session_state['match_page'] = 1
            if st.session_state['match_page'] > _mp_total:
                st.session_state['match_page'] = 1
            _mp_cur = st.session_state['match_page']
            _page_items = _disp_list[(_mp_cur - 1) * _MP: _mp_cur * _MP]

            for _np in _page_items:
                _nname = _np.get('naver_name') or _np.get('costco_name', '')
                _pid   = _np['private_id']
                _npno  = _np.get('naver_origin_pno') or _np.get('naver_product_no') or ''
                
                # 네이버 상품명 특징 추출 (1회)
                _nf = ProductMatcher.extract_features(_nname)

                # 이름 유사도로 상위 10개 제안 (수량 불일치 시 0.1 페널티 적용됨)
                _matches = []
                for sp in _shared_all:
                    si = ProductMatcher.get_score_from_features(_nf, sp['features'])
                    if si['total'] > 0.1:  # 최소 임계값 (0.1 이하는 수량 mismatch 가능성 높음)
                        _matches.append((sp, si['total']))
                
                _matches.sort(key=lambda x: x[1], reverse=True)
                _top10_tuples = _matches[:10]
                _top10 = [t[0] for t in _top10_tuples]
                
                _best = _top10[0] if _top10 and _top10_tuples[0][1] >= 0.3 else None

                _mc1, _mc2, _mc3 = st.columns([4, 4, 1])
                _pno_tag = f"<span style='color:#999;font-size:11px'> #{_npno}</span>" if _npno else ''
                _mc1.markdown(
                    f"<div style='padding:6px 8px;background:#f0f7ff;border-radius:6px;"
                    f"border-left:3px solid #3498db;font-size:13px'>"
                    f"🛍 <b>{_nname}</b>{_pno_tag}</div>",
                    unsafe_allow_html=True
                )

                # 셀렉트박스 옵션: 유사도 상위10
                _sel_opts = ["— 선택 안 함 —"] + [
                    f"{sp['costco_name']} (#{sp['id']}) [점수:{int(sc*100)}%]" 
                    for sp, sc in _top10_tuples
                ]
                _default_idx = 1 if _best else 0
                _sel = _mc2.selectbox(
                    "연결할 매장 상품",
                    _sel_opts,
                    index=_default_idx,
                    key=f"match_sel_{_pid}",
                    label_visibility="collapsed"
                )

                if _mc3.button("🔗", key=f"match_btn_{_pid}", use_container_width=True,
                               help="연결"):
                    if _sel and _sel != "— 선택 안 함 —":
                        try:
                            _linked_sid = int(_sel.split("(#")[-1].split(")")[0])
                            link_naver_to_shared(USERNAME, _pid, _linked_sid)
                            invalidate_data_cache()
                            st.success(f"✅ 연결 완료: {_nname} → {_shared_names.get(_linked_sid, '')}")
                            st.rerun()
                        except Exception as _le:
                            st.error(f"연결 실패: {_le}")

            # 페이지 이동 버튼
            if _mp_total > 1:
                _pa, _pb, _pc = st.columns([1, 4, 1])
                if _pa.button("◀ 이전", key="match_prev", disabled=(_mp_cur <= 1)):
                    st.session_state['match_page'] = _mp_cur - 1
                    st.rerun()
                _pb.caption(f"페이지 {_mp_cur} / {_mp_total}")
                if _pc.button("다음 ▶", key="match_next", disabled=(_mp_cur >= _mp_total)):
                    st.session_state['match_page'] = _mp_cur + 1
                    st.rerun()

    # ── 이미 연결된 상품 연결 해제 버튼 (네이버 등록 필터에서만 표시) ──
    # (아래 제품 목록의 각 행 수정 폼에서 처리)

    products = cached_merged(USERNAME)
    if products:
        # ── 분류 버튼 (카운트 포함) ──
        _cnt_online = sum(1 for p in products if (p.get('price_type') or '') == '온라인')
        _cnt_naver  = sum(1 for p in products
                          if int(p.get('from_naver') or 0) == 1
                          or (p.get('naver_product_no') and str(p.get('naver_product_no', '')).strip())
                          or (p.get('naver_origin_pno') and str(p.get('naver_origin_pno', '')).strip()))
        _cnt_oos    = sum(1 for p in products if (p.get('status') or 'SALE').upper() in ('OUTOFSTOCK', 'SOLD_OUT', 'SOLDOUT'))
        _cnt_susp   = sum(1 for p in products if (p.get('status') or 'SALE').upper() in ('SUSPENSION', 'STOP', 'PAUSE', 'CLOSE', 'PROHIBITION'))
        _cnt_total  = len(products)
        # 🛠 네이버 자체등록 = 코스트코 상품번호 없이 네이버번호로만 등록된 상품(코스트코 미매칭).
        #    (과거 '소분판매' 라벨 — 실제론 자체등록 상품이라 이름 정정. 87%가 걸려 소분과 무관.)
        def _is_selfreg(p):
            return (not str(p.get('product_no') or '').strip()) and bool(
                str(p.get('naver_channel_pno') or '').strip()
                or str(p.get('naver_origin_pno') or '').strip())
        # 🔵 소분 = 코스트코 묶음을 N개로 나눠 파는 상품(split_qty>1). 사용자가 소분수를 지정한 것만.
        def _is_split(p):
            return int(p.get('split_qty', 1) or 1) > 1
        _cnt_selfreg = sum(1 for p in products if _is_selfreg(p))
        _cnt_split   = sum(1 for p in products if _is_split(p))
        # ⭐ 기본 = 주문이 있었던 내 상품 + 실제로 산(영수증) 상품. 공용 가격표의 92%는
        #   온라인몰에서 긁어 온 카탈로그, 내 제품표 대부분은 한 번도 안 팔린 등록 상품이라
        #   전체를 기본으로 보이면 찾는 상품이 묻힌다(10/27 점검).
        try:
            from db_products import price_db_focus as _focus
            _ordered, _bought = _focus(USERNAME)
        except Exception:
            _ordered, _bought = set(), set()

        def _is_focus(p):
            return (str(p.get('product_no') or '').strip() in _bought
                    or bool({str(p.get(k) or '').strip() for k in
                             ('naver_channel_pno', 'naver_origin_pno', 'naver_product_no')} & _ordered))
        _cnt_focus = sum(1 for p in products if _is_focus(p))
        _filter_opts = [
            f"⭐ 팔았거나 산 상품 ({_cnt_focus})",
            f"전체 ({_cnt_total})",
            f"🌐 코스트코 온라인 ({_cnt_online})",
            f"🛍 네이버 등록 상품 ({_cnt_naver})",
            f"🛠 네이버 자체등록 ({_cnt_selfreg})",
            f"🔵 소분 ({_cnt_split})",
            f"🟠 품절 ({_cnt_oos})",
            f"🚫 판매중지 ({_cnt_susp})",
        ]
        _prev_filter = st.session_state.get('_db_filter_prev', _filter_opts[0])
        _db_filter = st.radio(
            "상품 분류", _filter_opts, horizontal=True,
            key="db_product_filter", label_visibility="collapsed"
        ) or _filter_opts[0]
        # 분류 변경 시 모든 탭 페이지 리셋
        if _db_filter != _prev_filter:
            for _rk in list(st.session_state.keys()):
                if _rk.startswith('ppage_t') or _rk.startswith('db_pills_t'):
                    st.session_state[_rk] = 1
            st.session_state['_db_filter_prev'] = _db_filter
        # 라벨에서 카운트 부분 제거하여 핵심 키워드로 분기
        _is_filter_focus  = "팔았거나 산" in _db_filter
        _is_filter_online = "코스트코 온라인" in _db_filter
        _is_filter_naver  = "네이버 등록" in _db_filter
        _is_filter_selfreg = "자체등록" in _db_filter
        _is_filter_split  = "소분" in _db_filter
        _is_filter_oos    = "품절" in _db_filter
        _is_filter_susp   = "판매중지" in _db_filter
        if _is_filter_focus:
            products = [p for p in products if _is_focus(p)]
        elif _is_filter_online:
            products = [p for p in products if (p.get('price_type') or '') == '온라인']
        elif _is_filter_naver:
            products = [p for p in products
                        if int(p.get('from_naver') or 0) == 1
                        or (p.get('naver_product_no') and str(p.get('naver_product_no', '')).strip())
                        or (p.get('naver_origin_pno') and str(p.get('naver_origin_pno', '')).strip())]
        elif _is_filter_selfreg:
            products = [p for p in products if _is_selfreg(p)]
        elif _is_filter_split:
            products = [p for p in products if _is_split(p)]
        elif _is_filter_oos:
            products = [p for p in products if (p.get('status') or 'SALE').upper() in ('OUTOFSTOCK', 'SOLD_OUT', 'SOLDOUT')]
        elif _is_filter_susp:
            products = [p for p in products if (p.get('status') or 'SALE').upper() in ('SUSPENSION', 'STOP', 'PAUSE', 'CLOSE', 'PROHIBITION')]

        st.caption(f"{_db_filter} 표시 중 — {len(products)}개"
                   + (" · 온라인 카탈로그·안 팔린 등록 상품까지 보려면 '전체'" if _is_filter_focus else ""))

        # ── 🔗 코스트코 번호 연결 제안 — 정산 이력으로 번호가 하나로 정해지는 내 상품 ──
        try:
            from db_products import suggest_costco_links as _sugg
            _links = _sugg(USERNAME)
        except Exception:
            _links = []
        if _links:
            with st.expander(f"🔗 코스트코 번호 연결 제안 {len(_links)}건 — 영수증 정산에서 확인된 번호",
                             expanded=False):
                st.caption("코스트코 번호가 빈 내 상품 중, 지난 영수증 정산에서 그 상품의 주문이 항상 같은 "
                           "코스트코 번호로 청구된 것입니다. 연결하면 원가·정산이 이름 추정 대신 번호로 맞춰집니다.")
                import pandas as _pd5
                _lk_df = _pd5.DataFrame([{'연결': True, '내 상품(네이버)': l['name'][:40], '네이버번호': l['naver_no'],
                                          '코스트코번호': l['costco_no'], '코스트코 상품명': l['costco_name'][:30],
                                          '정산 횟수': l['times']} for l in _links])
                _lk_ed = st.data_editor(_lk_df, hide_index=True, use_container_width=True, key="pdb_link_ed",
                                        disabled=['내 상품(네이버)', '네이버번호', '코스트코번호', '코스트코 상품명', '정산 횟수'])
                _lk_pick = [r for r in _lk_ed.to_dict('records') if r.get('연결')]
                if st.button(f"🔗 {len(_lk_pick)}건 연결", key="pdb_link_go", disabled=not _lk_pick):
                    from db_products import link_costco_to_naver as _lnk
                    _n = sum(_lnk(USERNAME, r['네이버번호'], r['코스트코번호']) for r in _lk_pick)
                    try:
                        invalidate_data_cache()
                    except Exception:
                        pass
                    st.success(f"✅ {_n}개 상품에 코스트코 번호를 연결했습니다.")
                    st.rerun()

        # ── 🧪 코스트코 번호 점검·자동 등록 ──
        _render_costco_audit(USERNAME)

        # ── 옵션별 코스트코번호 매핑 ──
        _render_option_map(USERNAME, IS_ADMIN)

        # ── 카테고리 탭 ──
        _all_cats = sorted({p.get('category', '') for p in products if p.get('category', '')})
        _has_uncat = any(not p.get('category', '') for p in products)
        _tab_names = ["전체"] + _all_cats + (["(미분류)"] if _has_uncat else [])
        _db_tabs = st.tabs(_tab_names)

        # 기준은 코스트코 상품번호. 소분판매는 코스트코번호가 없어 네이버 상품번호로 식별한다.
        # (코스트코 온라인몰가 열은 제거 — 매입 원가는 '매장가격'이고, 온라인가는 매일 바뀌어 혼동만 준다)
        # 소분은 ✏️ — 수정 버튼을 눌러 '🔵 소분 판매'를 켜면 낱개 원가가 자동 계산된다.
        _HDR_DATA_LABELS = ['코스트코 상품번호', '네이버 상품번호', '상품명', '매장가격🔒', '소분✏️',
                            '네이버 판매가격✏️', '고객배송비✏️', '업데이트']
        _HDR_DATA_WIDTHS = [120, 120, 300, 100, 60, 115, 95, 85]

        for _ti, (_dtab, _tname) in enumerate(zip(_db_tabs, _tab_names)):
            with _dtab:
                # 탭별 상품 필터
                if _tname == "전체":
                    _filtered = list(products)
                elif _tname == "(미분류)":
                    _filtered = [p for p in products if not p.get('category', '')]
                else:
                    _filtered = [p for p in products if p.get('category', '') == _tname]

                # 검색
                # 검색 — 띄어쓰기·기호·브랜드 한↔영을 무시한다('그래놀라바' → 'KS 그래놀라 바').
                #   예전엔 글자가 그대로 들어 있어야만 찾아서, 있는 상품도 0개로 나왔다.
                with st.form(key=f"psearch_f{_ti}", border=False):
                    _sc, _sb, _ = st.columns([2, 0.6, 2.4])
                    _sq = _sc.text_input("\U0001f50d 검색", placeholder="상품명 또는 상품번호 (띄어쓰기 상관없음)",
                                         key=f"psearch_t{_ti}")
                    _sb.markdown("<div style='height:28px'></div>", unsafe_allow_html=True)
                    _sb.form_submit_button("🔎 검색", use_container_width=True)
                if _sq and _sq.strip():
                    from product_search import matcher as _matcher
                    _hit = _matcher(_sq)
                    _filtered = [p for p in _filtered if _hit(
                        (p.get('costco_name'), p.get('naver_name')),
                        (p.get('product_no'), p.get('naver_origin_pno'), p.get('naver_product_no'),
                         p.get('naver_channel_pno')))]
                    # 가격DB에 없거나 이 분류에 안 보이는 것 — 영수증 구매이력에서 찾아 보여 준다
                    if _ti == 0:
                        try:
                            from product_search import search_products as _sp_search
                            _have = {str(p.get('product_no') or '').strip() for p in _filtered}
                            _extra = [h for h in _sp_search(_sq, limit=30,
                                                            only_owner=None if IS_ADMIN else USERNAME)
                                      if h.get('receipt_date') and h['product_no'] not in _have]
                        except Exception:
                            _extra = []
                        if _extra:
                            st.caption(f"🧾 구매이력에만 있는 상품 {len(_extra)}개 — 가격DB 목록에는 없습니다")
                            st.dataframe([{'코스트코 상품번호': h['product_no'], '상품명(영수증)': h['name'],
                                           '최근 구입가': h['paid'], '정가': h['list'],
                                           '최근 구입일': h['receipt_date']} for h in _extra],
                                         hide_index=True, use_container_width=True)

                _tot  = len(_filtered)
                _pp   = 10  # 페이지당 10개로 축소 (속도 최적화)
                _tp   = max(1, (_tot + _pp - 1) // _pp)
                _pkey = f"ppage_t{_ti}"
                if _pkey not in st.session_state:
                    st.session_state[_pkey] = 1
                if st.session_state[_pkey] > _tp:
                    st.session_state[_pkey] = 1
                _pg = st.session_state[_pkey]

                _si2 = (_pg - 1) * _pp
                _ei2 = min(_si2 + _pp, _tot)
                _page_prods = _filtered[_si2:_ei2]

                st.caption(f"총 {_tot}개 제품 (페이지 {_pg}/{_tp})")

                # 헤더 — 데이터 행과 동일한 st.columns([10, 2]) 구조로 정렬
                _hdr_disp, _hdr_btn = st.columns([10, 2])
                _hdr_labels = list(_HDR_DATA_LABELS)
                if _is_filter_naver:
                    _hdr_labels[0] = '네이버번호 / 코스트코번호'
                    _hdr_labels[1] = '네이버 상품명'
                _hdr_cells = ''.join(
                    f'<th style="width:{w}px;text-align:left;padding:5px 8px;font-size:13px;'
                    f'color:#555;background:#fafafa;border-bottom:1px solid #dee2e6">{lbl}</th>'
                    for lbl, w in zip(_hdr_labels, _HDR_DATA_WIDTHS)
                )
                _hdr_disp.markdown(
                    f'<table style="width:100%;border-collapse:collapse;table-layout:fixed">'
                    f'<thead><tr>{_hdr_cells}</tr></thead></table>',
                    unsafe_allow_html=True
                )
                _hb1, _hb2, _hb3 = _hdr_btn.columns(3)
                _hb1.markdown("<div style='font-size:12px;color:#555;text-align:center'>수정</div>", unsafe_allow_html=True)
                _hb2.markdown("<div style='font-size:12px;color:#555;text-align:center'>🛍등록</div>", unsafe_allow_html=True)
                _hb3.markdown("<div style='font-size:12px;color:#555;text-align:center'>삭제</div>", unsafe_allow_html=True)

                editing_kw  = st.session_state.get('editing_product_kw')
                editing_tab = st.session_state.get('editing_product_tab', 0)

                for _idx, p in enumerate(_page_prods):
                    kw        = p['match_keyword']
                    # 위젯 key 충돌 방지용 unique row id (같은 match_keyword 다중 행 대비)
                    _uid      = p.get('private_id') or p.get('shared_id') or _idx
                    is_shared = p.get('shared_id') is not None
                    sq_val    = int(p.get('split_qty', 1) or 1)
                    fee_val   = int(p.get('shipping_fee', 0) or 0)
                    sale_val  = int(p.get('sale_price', 0) or 0)
                    # 가격 분리 상태: costco_no_display 있으면 분리됨 (product_no는 'BASE (N)' suffix)
                    _split_disp_loop = (p.get('costco_no_display') or '').strip()
                    _is_split_loop   = bool(_split_disp_loop)

                    if editing_kw == kw and editing_tab == _ti:
                        st.markdown(
                            "<div style='background:#eaf4fb;border:1px solid #aed6f1;border-radius:6px;"
                            "padding:10px 12px;margin:4px 0'>",
                            unsafe_allow_html=True
                        )
                        if is_shared:
                            st.caption(f"🔗 공유 제품 — 매입가·상품명은 읽기전용 (관리자 탭에서 수정) | 소분·판매가·배송비는 직접 수정 가능")
                            fc = st.columns([3.0, 1.3, 1.3, 1.0, 0.8])
                            fc[0].markdown(
                                f"**{p.get('naver_name') or p['costco_name']}**  "
                                f"<span style='color:#888;font-size:13px'>({p.get('product_no','') or '-'})</span><br>"
                                f"<span style='color:#888;font-size:12px'>매입가(팩 단가): {fmt(p.get('unit_price',0))}원</span>",
                                unsafe_allow_html=True
                            )
                            e_sale = fc[1].number_input("판매가(네이버)", value=sale_val, min_value=0, step=100,
                                                        key=f"e_sale_t{_ti}_{kw}_{_uid}", label_visibility="visible")
                            e_fee  = fc[2].number_input("고객배송비 (0=무료)", value=fee_val, min_value=0, step=100,
                                                        key=f"e_fee_t{_ti}_{kw}_{_uid}", label_visibility="visible")
                            e_sq   = _split_editor(f"sp_t{_ti}_{kw}_{_uid}", sq_val,
                                                   int(p.get('unit_price', 0) or 0),
                                                   p.get('product_no', ''),
                                                   p.get('naver_origin_pno') or p.get('naver_channel_pno') or '')
                            _cur_ncat = p.get('naver_category_id') or ''
                            e_ncat = st.text_input(
                                "네이버 카테고리 ID (제품별 고정, 비워두면 카테고리 기본값 사용)",
                                value=_cur_ncat, placeholder="예: 50000803",
                                key=f"e_ncat_t{_ti}_{kw}_{_uid}",
                            )
                            if fc[3].button("✅ 저장", key=f"e_save_t{_ti}_{kw}_{_uid}",
                                            use_container_width=True, type="primary"):
                                upsert_user_private(USERNAME, kw, p['costco_name'],
                                                    sale_price=e_sale, shipping_fee=e_fee,
                                                    split_qty=e_sq)
                                if p.get('shared_id'):
                                    _ca_edit = sqlite3.connect(AUTH_DB)
                                    _ca_edit.execute(
                                        "UPDATE shared_products SET naver_category_id=? WHERE id=?",
                                        (e_ncat.strip(), p['shared_id'])
                                    )
                                    _ca_edit.commit(); _ca_edit.close()
                                st.session_state.pop('editing_product_kw', None)
                                st.session_state.pop('editing_product_tab', None)
                                st.rerun()
                            if fc[4].button("✖ 취소", key=f"e_cancel_t{_ti}_{kw}_{_uid}",
                                            use_container_width=True):
                                st.session_state.pop('editing_product_kw', None)
                                st.session_state.pop('editing_product_tab', None)
                                st.rerun()
                        else:
                            # 가격 분리된 행: 해제 옵션을 폼 상단에 한 줄 추가
                            if _is_split_loop:
                                _uc1, _uc2 = st.columns([6, 1])
                                _uc1.warning(
                                    f"🔒 가격 분리됨 — 코스트코 번호 매칭에서 제외 (원본: {_split_disp_loop})"
                                )
                                if _uc2.button("🔓 해제", key=f"unlock_t{_ti}_{kw}_{_uid}",
                                               use_container_width=True,
                                               help="이 행을 원래 코스트코 번호 매칭으로 복귀"):
                                    pid_un = p.get('private_id')
                                    if pid_un:
                                        conn_u = get_user_db(USERNAME)
                                        conn_u.execute(
                                            "UPDATE products SET product_no=?, costco_no_display='' WHERE id=?",
                                            (_split_disp_loop, pid_un)
                                        )
                                        conn_u.commit(); conn_u.close()
                                        invalidate_data_cache()
                                        st.success(f"✅ 분리 해제 — {_split_disp_loop} 매칭 복귀")
                                        st.session_state.pop('editing_product_kw', None)
                                        st.session_state.pop('editing_product_tab', None)
                                        st.rerun()

                            fc = st.columns([0.9, 4.6, 1.3, 1.2, 1.1, 1.0, 0.8])
                            pid_legacy = p.get('private_id')
                            e_pno  = fc[0].text_input("상품번호", value=p.get('product_no', ''),
                                                      key=f"e_pno_t{_ti}_{kw}_{_uid}",
                                                      label_visibility="collapsed", placeholder="상품번호")
                            e_name = fc[1].text_input("상품명", value=p['costco_name'],
                                                      key=f"e_name_t{_ti}_{kw}_{_uid}",
                                                      label_visibility="collapsed")
                            e_price= fc[2].number_input("매입가", value=int(p.get('unit_price', 0) or 0),
                                                        step=100, key=f"e_price_t{_ti}_{kw}_{_uid}",
                                                        label_visibility="collapsed")
                            e_sale = fc[3].number_input("판매가", value=sale_val, min_value=0, step=100,
                                                        key=f"e_sale2_t{_ti}_{kw}_{_uid}",
                                                        label_visibility="collapsed")
                            e_fee  = fc[4].number_input("배송비", value=fee_val, min_value=0, step=100,
                                                        key=f"e_fee2_t{_ti}_{kw}_{_uid}",
                                                        label_visibility="collapsed")
                            # 매입가·상품번호 위젯값이 확정된 뒤라 입력 즉시 낱개 원가가 반영된다
                            e_sq   = _split_editor(f"pv_t{_ti}_{kw}_{_uid}", sq_val,
                                                   int(e_price or 0), e_pno,
                                                   p.get('naver_origin_pno') or p.get('naver_channel_pno') or '')
                            if fc[5].button("✅ 저장", key=f"e_save2_t{_ti}_{kw}_{_uid}",
                                            use_container_width=True, type="primary"):
                                if pid_legacy:
                                    conn_u = get_user_db(USERNAME)
                                    conn_u.execute(
                                        "UPDATE products SET product_no=?, costco_name=?, match_keyword=?, "
                                        "unit_price=?, split_qty=?, sale_price=?, shipping_fee=?, updated_at=? WHERE id=?",
                                        (e_pno, e_name, kw, e_price, e_sq, e_sale, e_fee,
                                         datetime.now().strftime("%Y-%m-%d %H:%M"), pid_legacy)
                                    )
                                    conn_u.commit(); conn_u.close()
                                st.session_state.pop('editing_product_kw', None)
                                st.session_state.pop('editing_product_tab', None)
                                st.rerun()
                            if fc[6].button("✖", key=f"e_cancel2_t{_ti}_{kw}_{_uid}",
                                            use_container_width=True):
                                st.session_state.pop('editing_product_kw', None)
                                st.session_state.pop('editing_product_tab', None)
                                st.rerun()
                        st.markdown("</div>", unsafe_allow_html=True)

                    else:
                        # ── 일반 표시 행 (HTML 일괄 렌더 + 액션 버튼만 분리) ──
                        _store  = int(p.get('store_price') or 0)
                        _online = int(p.get('online_price') or 0)
                        if _store == 0 and _online == 0 and p.get('unit_price'):
                            if (p.get('price_type') or '매장') == '온라인':
                                _online = int(p.get('unit_price') or 0)
                            else:
                                _store = int(p.get('unit_price') or 0)
                        # ⚠️ 예전엔 온라인가가 있으면 매장가를 숨겼는데, 크롤러가 거의 모든 상품에
                        #    온라인가를 채우면서 정작 '구입가격'(매장 실단가)이 화면에서 사라졌다.
                        #    매장가는 수익계산·장보기·구매내역정산이 쓰는 원가라 항상 보여야 한다.
                        #    (열은 매장가🔒 / 온라인가🔒 로 이미 분리돼 있어 나란히 표시된다)
                        # 소분 상품은 매장가(팩값) 밑에 실제 원가인 낱개값을 같이 보여준다.
                        #   두 숫자가 따로 놀면 '팩 22,790인데 왜 11,395로 계산되나' 혼동이 난다.
                        store_disp  = (f"<span style='font-weight:600;color:#2e7d32'>{fmt(_store)}원</span>"
                                       if _store > 0 else "<span style='color:#ccc'>—</span>")
                        if sq_val > 1 and _store > 0:
                            store_disp += (f"<br><span style='color:#1565C0;font-size:11px'>"
                                           f"낱개 {fmt(_store // sq_val)}원</span>")
                        online_disp = (f"<span style='font-weight:600;color:#1565c0'>🌐 {fmt(_online)}원</span>"
                                       if _online > 0 else "<span style='color:#ccc'>—</span>")
                        sq_disp     = (f"<span style='color:#1565C0;font-weight:bold'>÷{sq_val}</span>"
                                       if sq_val > 1 else "<span style='color:#888'>-</span>")
                        sale_disp   = (f"<span style='color:#1a237e;font-weight:600'>{sale_val:,}원</span>"
                                       if sale_val > 0 else "<span style='color:#ccc'>-</span>")
                        fee_disp    = ("<span style='color:#2e7d32;font-weight:600'>무료</span>"
                                       if fee_val == 0 else f"<span style='color:#555'>{fee_val:,}원</span>")
                        updated_str = (p.get('shared_updated_at') or '')[:10]

                        _thumb = p.get('image_url', '')
                        _img_html = (
                            f"<img src='{_thumb}' width='40' height='40' "
                            f"style='object-fit:cover;border-radius:4px;vertical-align:middle;margin-right:6px;border:1px solid #eee'>"
                            if _thumb else ""
                        )
                        _ps = (p.get('status') or 'SALE').upper()
                        _is_oos  = _ps in ('OUTOFSTOCK', 'SOLD_OUT', 'SOLDOUT')
                        _is_susp = _ps in ('SUSPENSION', 'STOP', 'PAUSE', 'CLOSE', 'PROHIBITION')
                        _badge = ""
                        if _is_oos:
                            _badge = " <span style='color:#f39c12;font-size:11px;font-weight:600;background:#fff5e6;padding:1px 5px;border-radius:3px;border:1px solid #f39c12'>🟠 품절</span>"
                        elif _is_susp:
                            _badge = " <span style='color:#e74c3c;font-size:11px;font-weight:600;background:#fee;padding:1px 5px;border-radius:3px;border:1px solid #e74c3c'>🚫 판매중지</span>"
                        _name_color = "#999" if (_is_oos or _is_susp) else "#222"
                        # 상품명: 네이버 등록 필터에서는 naver_name 우선
                        _naver_name = p.get('naver_name') or ''
                        if _is_filter_naver:
                            if _naver_name:
                                _display_name = _naver_name
                            else:
                                # naver_name 없음 — 코스트코명 + 배지 표시
                                _display_name = (
                                    f"{p['costco_name']} "
                                    f"<span style='color:#e67e22;font-size:11px;background:#fff3e0;"
                                    f"padding:1px 5px;border-radius:3px;border:1px solid #e67e22'>"
                                    f"네이버명 없음</span>"
                                )
                        else:
                            _display_name = _naver_name if _naver_name else p['costco_name']
                            if _naver_name and _naver_name != p['costco_name']:
                                _display_name = f"{_naver_name} <span style='color:#aaa;font-size:12px'>({p['costco_name']})</span>"

                        # 분리된 행: costco_no_display 있음 (product_no는 'BASE (N)' 형태)
                        _split_disp = (p.get('costco_no_display') or '').strip()
                        _is_split   = bool(_split_disp)
                        _split_badge = (
                            "<br><span style='color:#c0392b;font-size:10px;font-weight:600;"
                            "background:#fdeded;padding:1px 5px;border-radius:3px;border:1px solid #f5b7b1' "
                            "title='가격 수정으로 분리된 행 — 코스트코 번호 매칭에서 제외됨'>🔒 가격분리</span>"
                        ) if _is_split else ""

                        # ── 번호 2열 ── 기준=코스트코번호, 소분판매는 네이버번호로 식별
                        _costco_no = _split_disp if _is_split else str(p.get('product_no', '') or '').strip()
                        _nv_no = (str(p.get('naver_product_no') or '').strip()
                                  or str(p.get('naver_channel_pno') or '').strip()
                                  or str(p.get('naver_origin_pno') or '').strip())
                        # 코스트코번호 칸에 11자리 이상(=네이버번호)이 들어간 오등록은 표시로 알린다.
                        _cno_bad = _costco_no.isdigit() and len(_costco_no) >= 9
                        if not _costco_no or _cno_bad:
                            _c_txt = ("<span style='color:#e67e22;font-size:11px' "
                                      "title='코스트코 상품번호는 6~7자리입니다. 네이버번호가 잘못 들어갔거나 미등록'>"
                                      + ("⚠ " + _costco_no if _cno_bad else "—") + "</span>")
                        else:
                            _c_txt = _costco_no
                        _no_disp = f"{_c_txt}{_split_badge}"
                        if _nv_no:
                            _nv_disp = (f"<span style='color:#3498db' title='네이버 스토어 상품번호'>🛍 {_nv_no}</span>"
                                        + ("<br><span style='color:#1565C0;font-size:10px;font-weight:600'>소분 기준</span>"
                                           if sq_val > 1 else ""))
                        else:
                            _nv_disp = "<span style='color:#ccc'>—</span>"

                        # 행 표시(8개 셀)을 HTML 한 덩어리로 + 액션 3 버튼은 별도 컬럼
                        row_cell_style = "padding:6px 8px;border-bottom:1px solid #f5f5f5;font-size:14px;vertical-align:middle;overflow:hidden;text-overflow:ellipsis"
                        _row_html = (
                            f'<table style="width:100%;border-collapse:collapse;table-layout:fixed">'
                            f'<tr>'
                            f'<td style="{row_cell_style};width:120px;color:#888">{_no_disp}</td>'
                            f'<td style="{row_cell_style};width:120px;font-size:12px">{_nv_disp}</td>'
                            f'<td style="{row_cell_style};width:340px;color:{_name_color}">{_img_html}{_display_name}{_badge}</td>'
                            f'<td style="{row_cell_style};width:100px">{store_disp}</td>'
                            f'<td style="{row_cell_style};width:60px">{sq_disp}</td>'
                            f'<td style="{row_cell_style};width:110px">{sale_disp}</td>'
                            f'<td style="{row_cell_style};width:100px">{fee_disp}</td>'
                            f'<td style="{row_cell_style};width:90px;color:#888;font-size:12px">{updated_str}</td>'
                            f'</tr></table>'
                        )

                        disp_col, btn_col = st.columns([10, 2])
                        disp_col.markdown(_row_html, unsafe_allow_html=True)
                        bc1, bc2, bc3 = btn_col.columns(3)
                        if bc1.button("✏️", key=f"edit_btn_t{_ti}_{kw}_{_uid}", use_container_width=True):
                            st.session_state['editing_product_kw']  = kw
                            st.session_state['editing_product_tab'] = _ti
                            st.rerun()
                        _n_registered = bool(p.get('naver_product_no'))
                        _n_label = "✅" if _n_registered else "🛍"
                        if bc2.button(_n_label, key=f"nreg_btn_t{_ti}_{kw}_{_uid}", use_container_width=True,
                                      help="네이버 등록" if not _n_registered else f"등록됨 ({p.get('naver_product_no')})"):
                            st.session_state['naver_reg_sp_id'] = p.get('shared_id')
                            st.session_state['naver_reg_kw'] = kw
                            st.rerun()
                        if bc3.button("🗑", key=f"del_btn_t{_ti}_{kw}_{_uid}", use_container_width=True):
                            pid_del = p.get('private_id')
                            if pid_del:
                                conn_u = get_user_db(USERNAME)
                                conn_u.execute("DELETE FROM products WHERE id=?", (pid_del,))
                                conn_u.commit(); conn_u.close()
                                invalidate_data_cache()
                            st.session_state.pop('editing_product_kw', None)
                            st.rerun()

                # ── 페이지 네비게이션 ──
                if _tp > 1:
                    # 현재 페이지 중심으로 9개 윈도우, 경계에서 한쪽으로 붙임
                    _half = 4
                    _ds = max(1, _pg - _half)
                    _de = _ds + 8
                    if _de > _tp:
                        _de = _tp
                        _ds = max(1, _de - 8)
                    _db_pnums = list(range(_ds, _de + 1))
                    # 9슬롯 미만이면 빈 슬롯으로 채워 항상 9개 유지
                    while len(_db_pnums) < 9:
                        _db_pnums.append(None)

                    # ── 핵심: 모든 요소를 st.button으로 통일 ──
                    # 이전 방식(button/markdown 혼용)은 DOM 구조가 달라 레이아웃이 계속 틀어짐
                    # 전부 st.button + use_container_width=True 로 통일하면 구조가 동일
                    # 현재 페이지 = type="primary", 비활성 = disabled=True
                    st.markdown("""<style>
[data-testid="stHorizontalBlock"]:has(.sp-pg-marker) { gap: 0 !important; }
[data-testid="stHorizontalBlock"]:has(.sp-pg-marker) [data-testid="stButton"] {
    padding: 0 !important; margin: 0 !important;
}
/* 마커 wrapper를 normal flow에서 완전히 제거 → 이전 버튼 밀림 방지 */
[data-testid="stMarkdown"]:has(.sp-pg-marker),
[data-testid="stElementContainer"]:has(.sp-pg-marker),
.element-container:has(.sp-pg-marker) {
    position: absolute !important;
    width: 0 !important; height: 0 !important;
    overflow: hidden !important;
    margin: 0 !important; padding: 0 !important;
    opacity: 0 !important; pointer-events: none !important;
}
[data-testid="stHorizontalBlock"]:has(.sp-pg-marker) [data-testid="stBaseButton-secondary"] {
    background: transparent !important;
    border: none !important;
    box-shadow: none !important;
    color: #333 !important;
    font-size: 14px !important;
    font-weight: 400 !important;
}
[data-testid="stHorizontalBlock"]:has(.sp-pg-marker) [data-testid="stBaseButton-secondary"]:hover:not(:disabled) {
    color: #e74c3c !important;
    background: transparent !important;
}
[data-testid="stHorizontalBlock"]:has(.sp-pg-marker) [data-testid="stBaseButton-secondary"]:disabled {
    background: transparent !important;
    border: none !important;
    box-shadow: none !important;
    color: #ccc !important;
    opacity: 1 !important;
}
[data-testid="stHorizontalBlock"]:has(.sp-pg-marker) [data-testid="stBaseButton-primary"] {
    background: transparent !important;
    border: 1.5px solid #e74c3c !important;
    box-shadow: none !important;
    color: #e74c3c !important;
    font-size: 14px !important;
    font-weight: 600 !important;
}
[data-testid="stHorizontalBlock"]:has(.sp-pg-marker) [data-testid="stBaseButton-primary"]:hover {
    background: transparent !important;
}
.sp-pg-marker { display: none !important; }
</style>""", unsafe_allow_html=True)

                    _PSLOTS = 9
                    _fcs = st.columns([1.5] + [1] * _PSLOTS + [1.5, 8], vertical_alignment="center")
                    _fcs[0].markdown('<div class="sp-pg-marker"></div>', unsafe_allow_html=True)

                    with _fcs[0]:
                        if _pg > 1:
                            if st.button('‹ 이전', key=f'db_prev_t{_ti}', use_container_width=True):
                                st.session_state[_pkey] = _pg - 1
                                st.rerun()
                        else:
                            st.button('‹ 이전', key=f'db_prev_t{_ti}',
                                      use_container_width=True, disabled=True)

                    for _si in range(_PSLOTS):
                        with _fcs[1 + _si]:
                            _dp = _db_pnums[_si]
                            if _dp is None:
                                pass
                            elif _dp == _pg:
                                st.button(str(_dp), key=f'db_pg_{_ti}_{_dp}',
                                          use_container_width=True, type="primary")
                            else:
                                if st.button(str(_dp), key=f'db_pg_{_ti}_{_dp}',
                                             use_container_width=True):
                                    st.session_state[_pkey] = _dp
                                    st.rerun()

                    with _fcs[1 + _PSLOTS]:
                        if _pg < _tp:
                            if st.button('다음 ›', key=f'db_next_t{_ti}', use_container_width=True):
                                st.session_state[_pkey] = _pg + 1
                                st.rerun()
                        else:
                            st.button('다음 ›', key=f'db_next_t{_ti}',
                                      use_container_width=True, disabled=True)
    else:
        st.info("등록된 제품이 없습니다. 영수증 등록 메뉴에서 추가하세요.")

    # ── 가격 변동 이력 ──────────────────────────────────────────
    st.divider()
    st.subheader("📈 코스트코 가격 변동 이력")
    ph_rows = get_price_change_history(USERNAME, limit=100)
    if ph_rows:
        ph_df = pd.DataFrame(ph_rows)
        ph_df['변동'] = ph_df.apply(
            lambda r: f"{'🔺' if r['diff'] > 0 else '🔻'} {int(r['diff']):+,}원 ({r['diff_pct']:+.1f}%)", axis=1
        )
        ph_df['고객배송비'] = ph_df['shipping_fee'].apply(lambda f: "무료" if int(f or 0) == 0 else f"{int(f):,}원")
        ph_df['알림'] = ph_df['notified'].apply(lambda x: "✅" if x else "-")
        ph_df['네이버적용'] = ph_df['naver_updated'].apply(lambda x: "✅" if x else "-")
        display_cols = {
            'created_at': '일시', 'costco_name': '상품명',
            'old_cost': '이전가', 'new_cost': '새 매입가',
            '변동': '변동', '고객배송비': '고객배송비', '알림': '알림발송', '네이버적용': '네이버적용'
        }
        ph_show = ph_df[[c for c in display_cols.keys() if c in ph_df.columns] + ['변동', '고객배송비', '알림', '네이버적용']].copy()
        ph_show = ph_show.rename(columns=display_cols)
        if '이전가' in ph_show.columns:
            ph_show['이전가'] = ph_show['이전가'].apply(lambda x: f"{int(x):,}원")
        if '새 매입가' in ph_show.columns:
            ph_show['새 매입가'] = ph_show['새 매입가'].apply(lambda x: f"{int(x):,}원")
        st.dataframe(ph_show, use_container_width=True, hide_index=True)

        if st.button("🗑 이력 전체 삭제", key="del_price_history"):
            conn = get_user_db(USERNAME)
            conn.execute("DELETE FROM price_change_history")
            conn.commit(); conn.close()
            st.success("이력 삭제 완료")
            st.rerun()
    else:
        st.info("아직 가격 변동 이력이 없습니다. 영수증을 업로드하면 자동으로 감지됩니다.")


    # ═══════════════════════════════════════
    # 탭 6: 관리자
    # ═══════════════════════════════════════
