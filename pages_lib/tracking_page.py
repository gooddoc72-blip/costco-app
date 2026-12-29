"""📮 송장번호 등록 페이지 — pages_lib 자동 추출."""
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
    import coupang_api
    HAS_COUPANG_API = True
except ImportError:
    HAS_COUPANG_API = False
    coupang_api = None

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


def _build_fail_table(username, result, result_df):
    """실패 목록을 '어느 주문인지 알아볼 수 있는' 표로 만든다.

    API가 주는 건 상품주문번호와 사유뿐이라, 그것만 보고는 어떤 건을 다시 처리해야
    할지 알 수 없다. 업로드한 송장 파일(result_df)에서 송장번호를, 주문이력에서
    수취인·상품명을 끌어와 붙인다.
    """
    items = result.get('fail_items') or []
    if not items:
        return None
    df = pd.DataFrame(items)
    df['상품주문번호'] = df['상품주문번호'].astype(str).str.strip()

    # 송장번호 — 업로드 파일에서
    try:
        if result_df is not None and '상품주문번호' in result_df.columns:
            _t = result_df.copy()
            _t['상품주문번호'] = _t['상품주문번호'].astype(str).str.split('.').str[0].str.strip()
            _cols = ['상품주문번호'] + [c for c in ('송장번호', '택배사') if c in _t.columns]
            df = df.merge(_t[_cols].drop_duplicates(subset=['상품주문번호']),
                          on='상품주문번호', how='left')
    except Exception:
        pass

    # 수취인·상품명 — 주문이력에서 (없으면 빈칸으로 둔다)
    try:
        from db import get_user_db
        conn = get_user_db(username)
        rows = conn.execute(
            "SELECT order_no, recipient, product_name, qty FROM order_history").fetchall()
        conn.close()
        info = {str(r[0]).strip(): (r[1], r[2], r[3]) for r in rows}
        df['수취인'] = df['상품주문번호'].map(lambda k: (info.get(k) or ('', '', ''))[0])
        df['상품명'] = df['상품주문번호'].map(lambda k: (info.get(k) or ('', '', ''))[1])
        df['수량'] = df['상품주문번호'].map(lambda k: (info.get(k) or ('', '', ''))[2])
    except Exception:
        pass

    order = [c for c in ('구분', '상품주문번호', '수취인', '상품명', '수량',
                         '송장번호', '택배사', '사유') if c in df.columns]
    return df[order]


def _log_dispatch_attempt(username, platform, total, result, err, excluded=None, note=''):
    """발송 시도 결과를 data/dispatch_attempts.jsonl에 한 줄로 남긴다.

    화면에 뜬 실패 사유는 새로고침하면 사라진다. oxo 9/29 오전 일괄발송이 8건 중
    7건 실패했을 때 원인을 되짚을 기록이 어디에도 없어 추정밖에 할 수 없었다.
    기록 실패가 발송 흐름을 끊지는 않는다.
    """
    try:
        import json as _json, os as _os
        from db_core import DATA_DIR
        _r = result or {}
        _rec = {
            'at': datetime.now().strftime("%Y-%m-%d %H:%M:%S"), 'user': username,
            'platform': platform, 'sent': int(total or 0),
            'success': int(_r.get('success') or 0), 'fail': int(_r.get('fail') or 0),
            'success_ids': list(_r.get('success_order_ids') or []),
            'fail_items': list(_r.get('fail_items') or []),
            'fail_details': list(_r.get('fail_details') or [])[:50],
            'excluded': list(excluded or []), 'note': str(note or ''), 'error': str(err or ''),
        }
        with open(_os.path.join(DATA_DIR, 'dispatch_attempts.jsonl'), 'a', encoding='utf-8') as _f:
            _f.write(_json.dumps(_rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _show_dispatch_result(container, result, err, total, username=None, result_df=None):
    """발송처리 API 결과를 container(st.columns 셀 등)에 표시."""
    if err:
        container.error(f"❌ {err}")
        return
    if not result:
        return
    ok   = result.get('success', 0)
    fail = result.get('fail', 0)
    sent = result.get('sent_count', total)
    if ok > 0:
        container.success(f"✅ 성공 {ok}건 / 실패 {fail}건 (전송 {sent}건)")
    else:
        container.error(f"❌ 전체 실패 {fail}건 (전송 {sent}건)")
    if not fail:
        return

    _tbl = _build_fail_table(username, result, result_df) if username else None
    with container.expander(f"📋 실패 {fail}건 — 상세", expanded=True):
        if _tbl is not None and not _tbl.empty:
            st.dataframe(_tbl, use_container_width=True, hide_index=True)
            # 재작업용 다운로드 — 화면은 새로고침하면 사라진다
            try:
                _buf = io.BytesIO()
                with pd.ExcelWriter(_buf, engine='openpyxl') as _w:
                    _tbl.to_excel(_w, index=False, sheet_name='발송실패')
                _buf.seek(0)
                st.download_button(
                    f"📥 실패 목록 엑셀 ({len(_tbl)}건)", data=_buf.getvalue(),
                    file_name=f"발송실패_{datetime.now().strftime('%Y%m%d_%H%M')}.xlsx",
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    key=f"dl_fail_{id(result)}")
            except Exception as _xe:
                st.caption(f"엑셀 생성 실패: {_xe}")
            _reasons = _tbl['사유'].value_counts() if '사유' in _tbl.columns else None
            if _reasons is not None and len(_reasons) > 1:
                st.caption("사유별: " + " · ".join(
                    f"{r[:28]} {n}건" for r, n in _reasons.head(4).items()))
        # 원문도 함께 남긴다 (400 오류의 전체 메시지 등 표에 안 담기는 정보가 있다)
        for d in (result.get('fail_details') or []):
            st.text(d)


def _prepare_dispatch_rows(username, result_df, success_order_ids):
    """발송 성공건을 dispatch_log row 리스트로 가공 (저장 대기용)."""
    from db import search_order_history
    if not success_order_ids:
        return []
    success_set = {str(x).strip() for x in success_order_ids}

    # 정산예정금액 보강을 위해 order_history에서 매칭
    _hist = search_order_history(username, date_from='', date_to='', limit=5000)
    _hist_by_no = {str(r.get('order_no', '')): r for r in (_hist or [])}

    rows = []
    for _, r in result_df.iterrows():
        po = str(r.get('상품주문번호', '')).split('.')[0].strip()
        if po not in success_set:
            continue
        _h = _hist_by_no.get(po, {})
        rows.append({
            'order_no':              po,
            'recipient':             _h.get('recipient') or r.get('수취인명') or '',
            'product_name':          _h.get('product_name') or r.get('상품명') or '',
            'expected_settlement':   int(_h.get('settlement') or 0),
            'customer_shipping_fee': int(_h.get('shipping_fee') or 0),
            'tracking_no':           str(r.get('송장번호', '')).replace('-', '').strip(),
            'courier':               str(r.get('택배사', '')).strip(),
        })
    return rows


def _uploaded_order_nos(result_df, resolved_map=None):
    """업로드한 발송 파일에 들어 있는 상품주문번호 전체 (네이버 변환분까지 포함).

    이 집합이 '오늘 실제로 택배가 나간 주문'이다. 발송 성공/실패와 무관하게
    파일에 있으면 물건은 나갔으므로 남긴다.
    """
    keep = set()
    for _, r in result_df.iterrows():
        v = str(r.get('상품주문번호', '') or '').split('.')[0].strip()
        if not v:
            continue
        keep.add(v)
        for _po in (resolved_map or {}).get(v, []):   # 주문번호 → 상품주문번호 변환분
            if str(_po).strip():
                keep.add(str(_po).strip())
    return keep


def _fetch_and_save_dispatched_details(username, api_id, api_secret, order_nos, container):
    """발송건 상세를 네이버에서 받아 order_history에 저장.

    수익계산은 dispatch_log ⋈ order_history라, 주문 수집을 안 돌린 상태로 발송하면
    상품명·수량·정산예정금액이 전부 빈 채로 뜬다. 발송 직후 여기서 채워 둔다.
    """
    _ids = [str(x).strip() for x in (order_nos or []) if str(x).strip()]
    if not (_ids and api_id and api_secret and HAS_NAVER_API):
        return 0
    try:
        _rows, _err = naver_api.fetch_order_details_by_ids(api_id, api_secret, _ids)
    except Exception as e:
        container.warning(f"주문 상세 수집 실패 — 수익계산 금액이 빌 수 있습니다: {e}")
        return 0
    if not _rows:
        if _err:
            container.warning(f"주문 상세 수집 실패 — 수익계산 금액이 빌 수 있습니다: {_err}")
        return 0
    save_order_history(username, pd.DataFrame(_rows))
    container.caption(f"📥 주문이력 {len(_rows)}건 자동 등록 — 수익계산에 바로 반영됩니다")
    return len(_rows)


def _cleanup_undispatched(username, keep_nos, container):
    """발송 파일에 없는 활성 주문을 order_history에서 영구 삭제.

    플랫폼(네이버·쿠팡·카페24) 구분 없이 상품주문번호 기준으로 판단한다.

    blocklist=False가 핵심이다. 미발송 주문은 네이버·쿠팡에 그대로 살아 있어서
    다음날 수집하면 다시 들어온다. 기본값(blocklist=True)으로 지우면
    excluded_orders에 등록돼 save_order_history가 재삽입을 막아버려서,
    내일 보낼 주문이 영영 사라진다.
    """
    from db import get_active_orders, delete_orders_from_history
    # 과거에 한 번이라도 발송된 건은 지우지 않는다 — order_history가 사라지면
    #   그 날짜 수익계산(dispatch_log ⋈ order_history)의 상품명·금액이 통째로 빈다.
    #   (오늘 파일에 없다고 어제 발송분을 지우면 어제 정산이 깨진다)
    _conn = get_user_db(username)
    try:
        _dispatched = {str(r[0]).strip() for r in
                       _conn.execute("SELECT order_no FROM dispatch_log")}
    except Exception:
        _dispatched = set()
    _conn.close()

    _active = get_active_orders(username) or []
    _drop = [str(o.get('order_no', '') or '').strip() for o in _active]
    _drop = [o for o in _drop if o and o not in keep_nos and o not in _dispatched]
    if not _drop:
        container.caption("🧹 발송 파일에 없는 미발송 주문 없음 — 정리할 것이 없습니다.")
        return 0
    _n = delete_orders_from_history(username, _drop, blocklist=False)
    container.info(
        f"🧹 미발송 {_n}건을 일일 주문건 수집에서 정리했습니다 — 발송된 건만 남습니다. "
        f"네이버·쿠팡에 주문이 살아 있으므로 다음 수집 때 다시 들어옵니다."
    )
    with container.expander(f"삭제된 주문번호 {len(_drop)}건 보기", expanded=False):
        st.code(", ".join(_drop[:300]) + (" …" if len(_drop) > 300 else ""))
    return _n


def _refresh_daily_orders_session(username, keep_nos, container):
    """일일 주문 수집 목록을 '이번에 업로드한 발송건'으로 교체.

    그 목록은 order_history가 아니라 st.session_state['orders']로 그려진다
    (order_upload_page는 세션이 비었을 때만 DB에서 복원한다). order_history만
    지우면 화면은 그대로라 '삭제가 안 된 것'처럼 보인다.

    발송 직후 네이버 주문 상태는 배송중으로 바뀌어 get_active_orders에서도
    빠지므로, DB 복원에 맡기지 않고 발송건으로 직접 채운다.
    """
    from db import db_rows_to_orders_df
    _nos = [str(x).strip() for x in (keep_nos or []) if str(x).strip()]
    if not _nos:
        return 0
    _conn = get_user_db(username)
    _rows = []
    for i in range(0, len(_nos), 900):
        _chunk = _nos[i:i + 900]
        _ph = ",".join("?" * len(_chunk))
        _rows += [dict(r) for r in _conn.execute(
            f"SELECT * FROM order_history WHERE order_no IN ({_ph})", _chunk)]
    _conn.close()
    if not _rows:
        return 0
    _df = db_rows_to_orders_df(_rows)
    if _df is None or _df.empty:
        return 0
    _df['플랫폼'] = _df['상품주문번호'].apply(
        lambda x: ('🔴 11번가' if str(x).startswith('11ST_') else '🟩 G마켓' if str(x).startswith('GM_')
                   else '🟩 옥션' if str(x).startswith('AU_') else '🟡 쿠팡' if '-' in str(x) else '🟢 네이버'))
    for _c in ['수량', '최종 상품별 총 주문금액', '배송비 합계',
               '제주/도서 추가배송비', '정산예정금액']:
        if _c in _df.columns:
            _df[_c] = pd.to_numeric(_df[_c], errors='coerce').fillna(0).astype(int)
    _df = _df.sort_values('상품명').reset_index(drop=True)
    st.session_state['orders'] = _df
    st.session_state['orders_unsaved'] = False
    st.session_state.pop('_orders_cleared', None)
    st.session_state.pop('_cutoff_deferred_n', None)
    container.caption(f"📋 일일 주문 수집 목록을 발송건 {len(_df)}건으로 교체했습니다")
    return len(_df)


def _save_dispatch_rows(username, rows, platform, container):
    """대기 중인 row들을 dispatch_log에 실제 insert (수동 저장 버튼이 호출)."""
    from db import log_dispatch_success
    from datetime import datetime as _dt
    if not rows:
        # 발송은 성공했는데 저장할 행이 없다 = 성공 번호와 업로드 파일의 번호가
        # 서로 다른 모양이라는 뜻이다. 조용히 0건으로 끝나면 발송은 됐는데
        # 정산 매칭에는 영영 안 잡힌다(쿠팡 발송이 전 사용자 0건이었던 원인).
        container.error(
            "⚠️ **발송은 됐는데 dispatch_log에 저장할 건이 없습니다.** "
            "업로드 파일의 상품주문번호와 발송 성공 번호가 서로 다른 모양입니다. "
            "이대로 두면 영수증 정산의 **출고 기준 매칭에 잡히지 않습니다** — "
            "관리자에게 알려 주세요.")
        return 0
    # 발송일은 '버튼 누른 날'이 아니라 영업일 기준이다. 자정을 넘겨 처리해도
    # 그날 발송으로 잡아야 택배비 청구가 하루씩 어긋나지 않는다.
    from db import business_dispatch_date as _bdd
    today = _bdd()
    _real = _dt.now().strftime("%Y-%m-%d")
    saved = log_dispatch_success(username, rows, today, platform=platform)
    container.caption(
        f"💾 dispatch_log: {saved}건 저장됨 ({today}) — 정산 매칭에 사용"
        + (f"  ·  ⏰ 지금은 {_real} 새벽이라 **전날({today})** 발송으로 기록했습니다"
           if today != _real else ""))
    return saved


def render(USERNAME: str, IS_ADMIN: bool, settings: dict):
    """📮 송장번호 등록 탭 렌더링."""
    def _gs(k, default=""):
        return settings.get(k) or default
    api_id = _gs("api_client_id")
    api_secret = _gs("api_client_secret")
    channel_seller_id = _gs("channel_seller_id")
    excel_pw = _gs("excel_password")

    st.header("📮 송장 일괄 등록")
    st.caption("택배사 PIDPIC/접수파일을 업로드하면 네이버 스마트스토어 일괄 송장 등록 파일을 생성하거나 API로 자동 발송처리합니다.")

    _ship_c1, _ship_c2 = st.columns([4, 1])
    pidpic_files = _ship_c1.file_uploader(
        "택배사 파일 업로드 (xlsx/xls/csv) — 여러 개 한번에 가능, 롯데PIDPIC·CJ파일접수상세내역 모두 지원",
        type=['xlsx', 'xls', 'csv'], key="track_pidpic",
        accept_multiple_files=True,
    )
    courier = _ship_c2.selectbox("택배사", ["CJ대한통운", "롯데택배", "한진택배", "우체국택배", "로젠택배"])

    # ── 플랫폼 레지스트리 (항상 렌더, 향후 스토어 추가 시 dict 1개 추가) ──────
    cq_access = _gs('coupang_access_key')
    cq_secret = _gs('coupang_secret_key')
    cq_vendor = _gs('coupang_vendor_id')
    try:
        import market_orders_api as _mapi
        _mkt_keys = _mapi.market_keys(settings)
    except Exception:
        _mapi, _mkt_keys = None, (None, None)

    _PLATFORMS = [
        {
            "id": "naver",
            "label": "네이버 스마트스토어",
            "available": HAS_NAVER_API and bool(api_id) and bool(api_secret),
            "unavail_tip": "설정 > 네이버 커머스 API 키 입력 필요",
            "courier_map": {
                "CJ대한통운": "CJGLS", "롯데택배": "HYUNDAI",
                "한진택배": "HANJIN", "우체국택배": "EPOST", "로젠택배": "KGB",
            },
            "code_hint": "CJGLS / HYUNDAI / HANJIN / EPOST / KGB",
        },
        {
            "id": "coupang",
            "label": "쿠팡 Wing",
            "available": HAS_COUPANG_API and bool(cq_access) and bool(cq_secret) and bool(cq_vendor),
            "unavail_tip": "설정 > 쿠팡 Wing API 키 입력 필요",
            "courier_map": {
                "CJ대한통운": "CJGLS", "롯데택배": "HDEXP",
                "한진택배": "HANJIN", "우체국택배": "EPOST", "로젠택배": "KGB",
                "경동택배": "KDEXP", "대신택배": "DAESIN",
            },
            "code_hint": "CJGLS / HDEXP / HANJIN / EPOST / KGB / KDEXP",
        },
        {
            "id": "market",
            "label": "11번가 · G마켓/옥션",
            "available": any(_mkt_keys),
            "unavail_tip": "설정 > 11번가 · G마켓/옥션 키 입력 필요",
            "courier_map": {},
            "code_hint": "택배사 이름 그대로 보냅니다 (11번가는 CJ대한통운만)",
        },
    ]

    # CJ 안내
    if courier == "CJ대한통운":
        with st.expander("ℹ️ CJ대한통운 파일 안내", expanded=False):
            st.markdown("""
**CJ대한통운 파일 사용 방법:**
1. CJ e-Shipping(또는 스마트택배) → **파일접수** 또는 **PIDPIC 다운로드**
2. 파일에서 **A열(고객주문번호) = 네이버 상품주문번호**, **운송장번호 열** 확인
3. 아래에 파일 업로드 후 컬럼 선택

> 💡 '고객주문번호' 열이 A열에 있고, 운송장번호가 별도 열에 있어야 합니다.
            """)

    # ── 파일 파싱 결과 (파일 있을 때만) ─────────────────────────────────────
    result_df = None  # 항상 초기화 — 아래 발송 섹션에서 None 체크

    if pidpic_files:
        # 키워드 우선순위 순으로 탐색 — CJ 파일엔 '고객주문번호'(스토어 상품주문번호)와
        #   CJ 자체 '주문번호'(접수번호)가 함께 있어, 컬럼 순서대로 잡으면 접수번호를
        #   집어 네이버가 '처리권한이 없는 상품주문번호'로 전량 거부한다.
        _order_kws = ['상품주문번호', '고객주문', '주문번호', '주문 번호', 'ORDER']
        _track_kws = ['운송장', '송장', 'TRACKING', '운송 장', '운송번호',
                      'waybill', 'WAYBILL', '운송No', '배송번호']

        _per_file_results = []   # [{name, count, df}]
        _per_file_errors  = []   # [str]

        for _pf in pidpic_files:
            _pdf, _perr = read_excel_auto(_pf)
            if _pdf is None:
                _per_file_errors.append(f"❌ {_pf.name}: 읽기 실패 — {_perr}")
                continue
            _cols = [str(c) for c in _pdf.columns]
            _co = next((c for kw in _order_kws for c in _cols if kw in c), None)
            _ct = next((c for c in _cols if any(kw in c for kw in _track_kws)), None)
            if not _co or not _ct or _co == _ct:
                _per_file_errors.append(
                    f"⚠️ {_pf.name}: 주문번호/운송장 컬럼을 자동 인식하지 못했습니다 — "
                    f"발견된 컬럼: {', '.join(_cols)}"
                )
                continue
            _pdf['_주문번호']   = _pdf[_co].apply(to_id_str)
            _pdf['_운송장번호'] = _pdf[_ct].apply(to_id_str)
            _valid = _pdf[
                (_pdf['_주문번호'].str.len() > 5) &
                (_pdf['_운송장번호'].str.len() > 5) &
                (_pdf['_운송장번호'] != 'nan')
            ].copy()
            if _valid.empty:
                _per_file_errors.append(f"⚠️ {_pf.name}: 유효 행 없음")
                continue
            _file_df = pd.DataFrame({
                '상품주문번호': _valid['_주문번호'].values,
                '배송방법': '택배,등기,소포',
                '택배사': courier,
                '송장번호': _valid['_운송장번호'].values,
            })
            _same = (_file_df['상품주문번호'] == _file_df['송장번호']).mean()
            if _same > 0.5:
                _per_file_errors.append(
                    f"⛔ {_pf.name}: 송장번호가 주문번호와 동일 비율 {int(_same*100)}% — 컬럼 인식 오류 의심"
                )
                continue
            _per_file_results.append({'name': _pf.name, 'count': len(_file_df),
                                       'col_order': _co, 'col_track': _ct, 'df': _file_df})

        # 파일별 처리 결과 표시
        if _per_file_results:
            with st.expander(f"📋 파일별 인식 결과 ({len(_per_file_results)}개 성공"
                              + (f" / {len(_per_file_errors)}개 실패" if _per_file_errors else "")
                              + ")", expanded=bool(_per_file_errors)):
                for _r in _per_file_results:
                    st.success(f"✅ {_r['name']}: {_r['count']}건 — 주문번호: **{_r['col_order']}** / 운송장: **{_r['col_track']}**")
                for _e in _per_file_errors:
                    st.error(_e)
        elif _per_file_errors:
            for _e in _per_file_errors:
                st.error(_e)

        # 모든 파일의 valid 행을 합산 + 중복 주문번호 제거(첫 번째 우선)
        if _per_file_results:
            result_df = pd.concat([r['df'] for r in _per_file_results], ignore_index=True)
            _before = len(result_df)
            result_df = result_df.drop_duplicates(subset=['상품주문번호'], keep='first').reset_index(drop=True)
            _dup_dropped = _before - len(result_df)
            if _dup_dropped > 0:
                st.caption(f"💡 중복 주문번호 {_dup_dropped}건 제거됨 (첫 번째 파일의 송장 사용)")

        if result_df is not None:
            st.metric("처리 가능 건수", f"{len(result_df)}건")
            st.dataframe(result_df, use_container_width=True, hide_index=True)
            st.divider()

            # ── 반자동: XLSX 다운로드 ─────────────────────────
            st.subheader("📥 반자동 — 파일 다운로드 후 스마트스토어에 직접 업로드")
            _xl_out = io.BytesIO()
            import xlsxwriter as _xlsxwriter
            _wb = _xlsxwriter.Workbook(_xl_out, {'in_memory': True})
            _ws = _wb.add_worksheet('발송처리')
            for _ci, _h in enumerate(['상품주문번호', '배송방법', '택배사', '송장번호']):
                _ws.write(0, _ci, _h)
            for _ri, (_, _row) in enumerate(result_df.iterrows(), 1):
                _ws.write(_ri, 0, str(_row['상품주문번호']))
                _ws.write(_ri, 1, str(_row['배송방법']))
                _ws.write(_ri, 2, str(_row['택배사']))
                _ws.write(_ri, 3, str(_row['송장번호']))
            _wb.close()
            _xl_out.seek(0)
            st.download_button(
                label=f"📥 송장번호_일괄_등록.xlsx 다운로드 ({len(result_df)}건)",
                data=_xl_out,
                file_name=f"tracking_upload_{datetime.today().strftime('%Y%m%d')}.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                use_container_width=True,
            )

    # ══════════════════════════════════════════════════════════════════════
    # 🚀 자동 발송처리 — 항상 노출 (파일 없으면 안내 메시지, 있으면 버튼 활성)
    # ══════════════════════════════════════════════════════════════════════
    st.divider()
    st.subheader("🚀 자동 발송처리")
    st.caption("발송할 플랫폼을 선택하세요 (복수 동시 발송 가능)")

    # ── 체크박스 행 ──────────────────────────────────────────────────────
    _plat_check_cols = st.columns(len(_PLATFORMS) + 3)
    _plat_checked = {}
    for _pi, _p in enumerate(_PLATFORMS):
        with _plat_check_cols[_pi]:
            if _p["available"]:
                _plat_checked[_p["id"]] = st.checkbox(
                    _p["label"], value=True, key=f"plat_{_p['id']}"
                )
            else:
                st.checkbox(_p["label"], value=False, disabled=True, key=f"plat_{_p['id']}_dis")
                st.caption(f"⚙️ {_p['unavail_tip']}")
                _plat_checked[_p["id"]] = False

    # ── 아직 발송할 수 없어도 버튼은 미리 보여준다 (눌리지 않음) ─────────
    for _p in _PLATFORMS:
        if _p["available"] and (result_df is not None or not _plat_checked.get(_p["id"])):
            continue
        _wc1, _wc2, _wc3 = st.columns([2, 1, 4], vertical_alignment="center")
        _wc1.markdown(f"**{_p['label']}**")
        _wc2.button("🚀 발송처리", key=f"btn_wait_{_p['id']}", disabled=True, use_container_width=True)
        _wc3.caption("택배사 파일을 올리면 누를 수 있습니다." if _p["available"] else f"⚙️ {_p['unavail_tip']}")

    # ── 데이터 없으면 안내 ───────────────────────────────────────────────
    if result_df is None:
        st.info("맨 위 '택배사 파일 업로드'에 송장 파일을 올리면 발송처리 버튼을 누를 수 있습니다.")
    else:
        # ── 체크된 플랫폼별 발송 카드 ─────────────────────────────────
        #   11번가·G마켓·옥션 주문(11ST_/GM_/AU_)은 그 카드로만, 나머지는 네이버·쿠팡 카드로.
        _df_all = result_df
        _is_mk = _df_all['상품주문번호'].astype(str).str.strip().str.startswith(('11ST_', 'GM_', 'AU_'))
        for _p in _PLATFORMS:
            if not _plat_checked.get(_p["id"]):
                continue
            result_df = _df_all[_is_mk] if _p["id"] == "market" else _df_all[~_is_mk]
            if _p["id"] == "market" and result_df.empty:
                continue

            st.markdown(
                f"<div style='background:#f8f9fa;border-left:4px solid #e74c3c;"
                f"padding:12px 16px;border-radius:4px;margin:8px 0'>"
                f"<b style='font-size:15px'>{_p['label']}</b></div>",
                unsafe_allow_html=True
            )
            _auto_code = _p["courier_map"].get(courier, courier)
            _dc1, _dc2, _dc3 = st.columns([2, 1, 4])
            _dc1.caption("API 택배사 코드")
            _code_val = _dc1.text_input(
                "코드", value=_auto_code, key=f"code_{_p['id']}",
                label_visibility="collapsed", help=_p["code_hint"],
            )
            _dc2.write(""); _dc2.write("")

            if _p["id"] == "naver":
                if _dc2.button("🚀 발송처리", key=f"btn_{_p['id']}", type="primary", use_container_width=True):
                    _raw = [(str(r['상품주문번호']).split('.')[0].strip(),
                             str(r['송장번호']).replace('-','').strip())
                            for _, r in result_df.iterrows()]
                    # 합배송 — 송장 하나에 담겨 나간 다른 주문(같은 주문번호, 또는 수취인·
                    #   연락처·주소가 같은 미발송 주문)도 같은 송장으로 함께 발송처리한다.
                    #   택배 파일엔 상자마다 대표 주문 하나만 찍혀 나머지가 발송 대기로 남았다.
                    try:
                        from dispatch_upload import combined_siblings as _cmb
                        _sib = _cmb(USERNAME, [o for o, _ in _raw])
                    except Exception:
                        _sib = {}
                    if _sib:
                        _add_rows = []
                        for _, r in result_df.iterrows():
                            _po0 = str(r['상품주문번호']).split('.')[0].strip()
                            for _a in _sib.get(_po0, []):
                                _nr = r.copy()
                                _nr['상품주문번호'] = str(_a['order_no'])
                                _add_rows.append(_nr)
                                _raw.append((str(_a['order_no']),
                                             str(r['송장번호']).replace('-', '').strip()))
                        result_df = pd.concat([result_df, pd.DataFrame(_add_rows)],
                                              ignore_index=True)
                        _dc3.info(f"📦 합배송 {len(_add_rows)}건을 같은 송장으로 함께 보냅니다 — "
                                  + ", ".join(str(x['상품주문번호']) for x in _add_rows[:4])
                                  + (" …" if len(_add_rows) > 4 else ""))
                    # 택배사 파일 고객주문번호에 '주문번호'가 들어온 경우 → 상품주문번호로 자동 변환.
                    #   (둘 다 16자리·끝자리 1이라 육안 구분이 안 되고, 주문번호를 보내면
                    #    네이버가 '처리 권한이 없는 상품 주문 번호'로 배치 전량을 거부한다)
                    with st.spinner("상품주문번호 확인 중..."):
                        _map, _unres, _rerr = naver_api.resolve_product_order_ids(
                            api_id, api_secret, [o for o, _ in _raw])
                    if _rerr and not _map:
                        _dc3.warning(f"번호 확인 실패 — 원본 그대로 전송합니다: {_rerr}")
                        _map, _unres = {o: [o] for o, _ in _raw}, []
                    elif _rerr:
                        # 일부만 한도로 확인 못 한 경우 — 변환 결과는 살리고 알리기만 한다
                        _dc3.caption(f"ℹ️ {_rerr}")
                    _conv = sum(1 for o, v in _map.items() if v != [o])
                    if _conv:
                        _dc3.info(f"🔄 주문번호 {_conv}건을 상품주문번호로 자동 변환했습니다.")
                    if _unres:
                        _dc3.error(
                            f"⛔ 이 스토어 주문이 아니거나 조회 불가 {len(_unres)}건 — 전송 제외: "
                            + ", ".join(_unres[:5]) + (" …" if len(_unres) > 5 else "")
                        )
                    _items = [{"productOrderId": _po, "택배사": _code_val, "trackingNumber": _tn}
                              for _o, _tn in _raw for _po in _map.get(_o, [])]
                    if not _items:
                        _dc3.error("전송할 상품주문번호가 없습니다.")
                        st.stop()
                    # dispatch_log 매칭은 '변환된' 상품주문번호 기준이어야 한다
                    _nv_df = result_df.copy()
                    _nv_df['상품주문번호'] = _nv_df['상품주문번호'].apply(
                        lambda v: _map.get(str(v).split('.')[0].strip(), [str(v)]))
                    _nv_df = _nv_df.explode('상품주문번호').reset_index(drop=True)
                    with st.spinner(f"네이버에 {len(_items)}건 발송처리 중..."):
                        _res, _err = naver_api.ship_orders(api_id, api_secret, _items)
                    _log_dispatch_attempt(USERNAME, 'naver', len(_items), _res, _err,
                                          excluded=_unres, note=_rerr or '')
                    _show_dispatch_result(_dc3, _res, _err, len(_items),
                                          username=USERNAME, result_df=_nv_df)
                    if _res and _res.get('success_order_ids'):
                        # ① 발송건 상세를 먼저 주문이력에 채운다 — dispatch_log 저장 시
                        #    정산예정금액을 여기서 읽어가고, 수익계산도 이 JOIN을 쓴다.
                        _fetch_and_save_dispatched_details(
                            USERNAME, api_id, api_secret, _res['success_order_ids'], _dc3)
                        # ② 발송처리 성공 시 dispatch_log에 자동 저장 (홈 달력 즉시 반영)
                        _drows = _prepare_dispatch_rows(USERNAME, _nv_df, _res['success_order_ids'])
                        _save_dispatch_rows(USERNAME, _drows, 'naver', _dc3)
                        # ③ 발송 파일에 없는 미발송 주문 정리 → 목록에 발송건만 남긴다
                        _keep = _uploaded_order_nos(result_df, _map)
                        _cleanup_undispatched(USERNAME, _keep, _dc3)
                        _refresh_daily_orders_session(USERNAME, _keep, _dc3)

            elif _p["id"] == "coupang":
                _dc3.caption("💡 쿠팡 상품주문번호 형식: `주문번호-아이템번호` — CJ 고객주문번호에 이 값 입력")
                if _dc2.button("🚀 발송처리", key=f"btn_{_p['id']}", type="primary", use_container_width=True):
                    # 업로드값이 orderId만(하이픈 없음)이면 order_history의 전체 상품주문번호
                    # (orderId-vendorItemId)로 해결 — CJ에 orderId만 넣은 경우도 발송 가능하게.
                    from db import search_order_history as _soh
                    _cp_full = {}
                    for _h in (_soh(USERNAME, date_from='', date_to='', limit=5000) or []):
                        _ono = str(_h.get('order_no', '') or '')
                        if '-' in _ono and not _ono.endswith('-None'):
                            _cp_full.setdefault(_ono.split('-')[0], _ono)

                    def _resolve_cp(_v):
                        _v = str(_v).split('.')[0].strip()
                        return _v if '-' in _v else _cp_full.get(_v, _v)

                    _items = [{"productOrderId": _resolve_cp(r['상품주문번호']),
                                "courierCode": _code_val,
                                "trackingNumber": str(r['송장번호']).replace('-','').strip()}
                               for _, r in result_df.iterrows()]
                    # 쿠팡에 보낼 때 orderId → orderId-vendorItemId 로 바꿔 놓고,
                    # 저장할 때는 원본 df로 대조하고 있었다. 파일에 orderId만 들어온
                    # 날은 성공 번호와 한 건도 안 맞아 dispatch_log가 통째로 비었다
                    # (전 사용자 쿠팡 발송 기록 0건의 원인). 네이버 쪽처럼 변환된
                    # 번호를 실은 df를 만들어 결과 표시·저장에 함께 쓴다.
                    _cp_df = result_df.copy()
                    _cp_df['상품주문번호'] = _cp_df['상품주문번호'].apply(_resolve_cp)
                    with st.spinner(f"쿠팡 Wing에 {len(_items)}건 발송처리 중..."):
                        _res, _err = coupang_api.dispatch_orders(cq_access, cq_secret, cq_vendor, _items)
                    _log_dispatch_attempt(USERNAME, 'coupang', len(_items), _res, _err)
                    _show_dispatch_result(_dc3, _res, _err, len(_items),
                                          username=USERNAME, result_df=_cp_df)
                    if _res and _res.get('success_order_ids'):
                        # 발송처리 성공 시 dispatch_log에 자동 저장
                        _drows = _prepare_dispatch_rows(USERNAME, _cp_df, _res['success_order_ids'])
                        _save_dispatch_rows(USERNAME, _drows, 'coupang', _dc3)
                        # 발송 파일에 없는 미발송 주문 정리 (플랫폼 무관, 상품주문번호 기준)
                        #   쿠팡은 orderId만 올라온 경우 _resolve_cp가 만든 전체번호도 유지 대상.
                        _cp_keep = _uploaded_order_nos(result_df)
                        _cp_keep |= {str(v) for v in _cp_df['상품주문번호']}
                        _cleanup_undispatched(USERNAME, _cp_keep, _dc3)
                        _refresh_daily_orders_session(USERNAME, _cp_keep, _dc3)

            elif _p["id"] == "market":
                _dc3.caption(f"💡 {len(result_df)}건 — G마켓·옥션은 주문확인 후 발송처리, "
                             "11번가는 발주확인 후 발송처리합니다(11번가는 CJ대한통운만).")
                if _dc2.button("🚀 발송처리", key=f"btn_{_p['id']}", type="primary", use_container_width=True):
                    _items = [{'order_no': str(r['상품주문번호']).split('.')[0].strip(),
                               'tracking_no': str(r['송장번호']).replace('-', '').strip()}
                              for _, r in result_df.iterrows()]
                    with st.spinner(f"11번가·G마켓에 {len(_items)}건 발송처리 중..."):
                        _res, _errs = _mapi.ship_market(USERNAME, _items, courier)
                    _err = ' / '.join(_errs) or None
                    _log_dispatch_attempt(USERNAME, 'market', len(_items), _res, _err)
                    if _err:
                        _dc3.warning(f"⚠️ {_err}")
                    _show_dispatch_result(_dc3, _res, None, len(_items),
                                          username=USERNAME, result_df=result_df)
                    for _pl in ('st11', 'gmarket', 'auction'):
                        _ids = [o for o in (_res.get('success_order_ids') or [])
                                if _mapi.platform_of(o) == _pl]
                        if _ids:
                            _drows = _prepare_dispatch_rows(USERNAME, result_df, _ids)
                            _save_dispatch_rows(USERNAME, _drows, _pl, _dc3)

            # ── 저장 대기 (수동 저장 버튼) — 같은 플랫폼 카드 안에 표시 ──
            _pkey = f"dispatch_pending_{_p['id']}"
            _pending = st.session_state.get(_pkey)
            if _pending and _pending.get('rows'):
                _sc1, _sc2 = st.columns([3, 1])
                _sc1.info(
                    f"💾 저장 대기 — 성공 {_pending['count']}건. "
                    f"'저장' 버튼을 누르면 dispatch_log에 기록되어 정산 매칭에 사용됩니다."
                )
                _sc2.write(""); _sc2.write("")
                if _sc2.button("💾 저장", key=f"save_{_p['id']}", type="primary", use_container_width=True):
                    _save_dispatch_rows(USERNAME, _pending['rows'], _p['id'], _sc1)
                    st.session_state.pop(_pkey, None)
                    st.rerun()

    # ═══════════════════════════════════════
    # 수동 송장 입력 — 미발송 주문에 직접 입력 → dispatch_log 저장
    # ═══════════════════════════════════════
    st.divider()
    st.subheader("✏️ 수동 송장 입력")
    st.caption("미발송 주문 목록에 송장번호를 직접 입력합니다. 저장하면 dispatch_log에 기록되어 **정산 매칭**에 사용됩니다.")

    from db import get_active_orders, db_rows_to_orders_df, log_dispatch_success
    from db_core import get_user_db as _get_user_db

    _active_rows = get_active_orders(USERNAME)
    if not _active_rows:
        st.info("미발송 주문이 없습니다. 주문 수집 탭에서 먼저 주문을 수집해주세요.")
    else:
        _mdf = db_rows_to_orders_df(_active_rows)
        _show = ['상품주문번호', '수취인명', '상품명', '수량', '정산예정금액']
        _edit_df = _mdf[[c for c in _show if c in _mdf.columns]].copy()
        _edit_df['택배사'] = courier
        _edit_df['송장번호'] = ''

        _edited = st.data_editor(
            _edit_df,
            column_config={
                '상품주문번호': st.column_config.TextColumn("주문번호", disabled=True, width='medium'),
                '수취인명':    st.column_config.TextColumn("수취인", disabled=True),
                '상품명':      st.column_config.TextColumn("상품명", disabled=True, width='large'),
                '수량':        st.column_config.NumberColumn("수량", disabled=True, width='small'),
                '정산예정금액': st.column_config.NumberColumn("정산예정", disabled=True),
                '택배사':      st.column_config.TextColumn("택배사", width='small'),
                '송장번호':    st.column_config.TextColumn("송장번호", width='medium'),
            },
            hide_index=True,
            use_container_width=True,
            key="manual_tracking_editor",
        )

        _filled = _edited[_edited['송장번호'].astype(str).str.strip().str.len() > 5].copy()
        if not _filled.empty:
            _mi1, _mi2 = st.columns([3, 1])
            _mi1.info(f"송장번호 입력된 주문 **{len(_filled)}건** — 저장하면 정산 매칭에 활용됩니다.")
            _mi2.write(""); _mi2.write("")
            if _mi2.button("💾 발송 완료 저장", type="primary", use_container_width=True, key="manual_disp_save"):
                from db import business_dispatch_date as _bdd2
                _today = _bdd2()      # 새벽 처리는 전날 발송으로
                _save_rows = []
                for _, _r in _filled.iterrows():
                    _pno = str(_r.get('상품주문번호', '')).strip()
                    _trk = str(_r.get('송장번호', '')).replace('-', '').strip()
                    if not _pno or not _trk:
                        continue
                    _save_rows.append({
                        'order_no':              _pno,
                        'recipient':             str(_r.get('수취인명', '')),
                        'product_name':          str(_r.get('상품명', '')),
                        'expected_settlement':   int(_r.get('정산예정금액', 0) or 0),
                        'customer_shipping_fee': 0,
                        'tracking_no':           _trk,
                        'courier':               str(_r.get('택배사', '')).strip(),
                    })
                if _save_rows:
                    # 플랫폼 판별: 11번가·G마켓·옥션은 앞머리, 쿠팡은 '-' 포함
                    def _pl_of(_o):
                        _m = _mapi.platform_of(_o) if _mapi else None
                        return _m or ('coupang' if '-' in _o else 'naver')
                    _pls = {_pl_of(r['order_no']) for r in _save_rows}
                    _plat = _pls.pop() if len(_pls) == 1 else 'mixed'
                    _saved = log_dispatch_success(USERNAME, _save_rows, _today, platform=_plat)
                    # order_history.tracking_no 갱신
                    _conn = _get_user_db(USERNAME)
                    for _r in _save_rows:
                        try:
                            _conn.execute(
                                "UPDATE order_history SET tracking_no=?, courier=? WHERE order_no=?",
                                (_r['tracking_no'], _r['courier'], _r['order_no'])
                            )
                        except Exception:
                            pass
                    _conn.commit()
                    _conn.close()
                    st.success(f"✅ {_saved}건 저장 완료 ({_today}) — 정산 매칭 탭에서 {_today} 발송일로 조회하세요.")
                    st.rerun()

    # ═══════════════════════════════════════
    # 📋 발송내역 (dispatch_log 기록)
    # ═══════════════════════════════════════
    st.divider()
    st.subheader("📋 발송내역")
    st.caption("발송처리되어 dispatch_log에 기록된 내역입니다. (정산 매칭에 사용)")
    from db import get_dispatch_dates, get_dispatched_orders_with_details
    _disp_dates = get_dispatch_dates(USERNAME, limit=30)
    if not _disp_dates:
        st.info("아직 발송내역이 없습니다. 위에서 발송처리(또는 수동 송장 저장) 시 자동 기록됩니다.")
    else:
        _hc1, _hc2 = st.columns([1.5, 3])
        _sel_dd = _hc1.selectbox("발송일 선택", _disp_dates, key="track_hist_date")
        _hrows = get_dispatched_orders_with_details(USERNAME, _sel_dd)
        if _hrows:
            _hc2.metric(f"{_sel_dd} 발송", f"{len(_hrows)}건")
            _df_h = pd.DataFrame(_hrows)
            _show = [c for c in ['platform', 'order_no', 'recipient', 'product_name',
                                 'tracking_no', 'courier', 'settlement'] if c in _df_h.columns]
            _df_h = _df_h[_show]
            _rename = {'platform': '플랫폼', 'order_no': '주문번호', 'recipient': '수취인',
                       'product_name': '상품명', 'tracking_no': '송장번호',
                       'courier': '택배사', 'settlement': '정산예정'}
            _df_h.columns = [_rename.get(c, c) for c in _show]
            st.dataframe(_df_h, use_container_width=True, hide_index=True)
        else:
            st.caption("해당 발송일에 기록이 없습니다.")

    # ═══════════════════════════════════════
    # 탭 2: 영수증 등록
    # ═══════════════════════════════════════
