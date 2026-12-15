"""🛒 카페24 — 대행 등록 + 코스트코 매칭·동기화 (관리자 전용)."""
import streamlit as st
import pandas as pd

from db import (
    get_global_setting, set_global_setting,
    get_all_users, get_all_settings, get_shared_products, set_setting,
)
from utils import fmt, calc_match_score

try:
    import naver_api
    HAS_NAVER_API = True
except ImportError:
    HAS_NAVER_API = False
    naver_api = None


def _disp_name(username):
    """사용자명 → 표시 이름(없으면 사용자명 그대로)."""
    for u in (get_all_users() or []):
        if u.get('username') == username:
            return u.get('display_name') or username
    return username


def render(USERNAME: str, IS_ADMIN: bool, settings: dict):
    st.title("🛒 카페24")
    # 관리자 또는 관리자가 이 사용자에게 '카페24 메뉴'를 오픈한 경우만.
    #   (관리자 페이지 › 사용자 목록에서 cafe24_menu_open 체크로 오픈/숨김)
    from db import get_setting
    if not (IS_ADMIN or get_setting(USERNAME, 'cafe24_menu_open') == '1'):
        st.warning("접근 권한이 없는 메뉴입니다. 관리자에게 문의하세요.")
        return

    # ── 🛒 카페24 → 사용자 스토어 대행 등록 ──────────────────────────
    st.subheader("🛒 카페24 → 사용자 스토어 대행 등록")
    st.caption("대상 사용자를 고르고, 공용 카페24 카탈로그에서 상품을 불러와 그 사용자의 네이버 스토어에 대행 등록합니다.")

    _ag_cf = {_k: (get_global_setting('cafe24_' + _k) or '') for _k in
              ('mall_id', 'client_id', 'client_secret', 'access_token', 'refresh_token', 'token_expires_at')}
    if not (_ag_cf['mall_id'] and _ag_cf['client_id'] and _ag_cf['access_token']):
        st.info("공용 카페24 자격증명이 없습니다. 설정 탭에서 카페24를 먼저 연결하세요(관리자 계정).")
    elif not HAS_NAVER_API:
        st.error("naver_api 없음 — 관리자에게 문의하세요.")
    else:
        import cafe24_api
        import cafe24_register_service as c24reg
        import db_cafe24_queue as _c24q
        _ag_creds = {'mall_id': _ag_cf['mall_id'], 'client_id': _ag_cf['client_id'],
                     'client_secret': _ag_cf['client_secret'], 'access_token': _ag_cf['access_token'],
                     'refresh_token': _ag_cf['refresh_token'], 'expires_at': _ag_cf['token_expires_at']}

        def _ag_save(t):
            for _k, _v in (('cafe24_access_token', t.get('access_token', '')),
                           ('cafe24_refresh_token', t.get('refresh_token', '')),
                           ('cafe24_token_expires_at', t.get('expires_at', ''))):
                set_global_setting(_k, _v)

        # 대상 후보 — 빈/손상 계정(username 공백) 제외. 각 사용자 커머스 API 보유 여부를
        # 미리 확인해 라벨에 표시하고 '키 있는 사용자'를 위로 정렬(기본 선택이 등록 가능 계정).
        _ag_all = [u for u in get_all_users()
                   if (not u.get('is_admin')) and u.get('status', 'active') == 'active'
                   and str(u.get('username') or '').strip()]
        _ag_meta = []
        for u in _ag_all:
            _us = get_all_settings(u['username']) or {}
            _has = bool(str(_us.get('api_client_id') or '').strip()
                        and str(_us.get('api_client_secret') or '').strip())
            _ag_meta.append((u['username'], u.get('display_name', '') or '', _has, _us))
        _ag_meta.sort(key=lambda t: (not t[2], t[0]))  # 키 보유자 먼저, 그다음 이름순
        if not _ag_meta:
            st.info("등록 대상이 될 일반 사용자가 없습니다.")
        else:
            _ag_labelmap = {}  # 표시라벨 → (username, settings)
            _ag_opts = []
            for _un, _dn, _has, _us in _ag_meta:
                _lbl = (f"{'✅' if _has else '⚠️'} {_un} · {_dn}"
                        + ('' if _has else ' — 커머스API 없음'))
                _ag_labelmap[_lbl] = (_un, _us)
                _ag_opts.append(_lbl)
            _n_ready = sum(1 for t in _ag_meta if t[2])
            _agc1, _agc2 = st.columns([2, 1])
            _ag_pick = _agc1.selectbox(
                f"🎯 등록 대상 사용자 (커머스API 보유 {_n_ready}/{len(_ag_meta)}명)",
                _ag_opts, key="ag_target",
                help="✅ = 네이버 커머스 API 등록됨(대행등록 가능). ⚠️ = 키 없음(그 사용자 설정 탭에서 입력 필요).")
            # 가격 방식 — 카페24 가격에 이미 마진·배송비가 반영된 몰이면
            # 그대로 쓰는 게 맞다(중복으로 얹지 않는다).
            _ag_pmode_lbl = _agc2.radio(
                "판매가", ["카페24 가격 그대로", "마진 계산"], horizontal=True,
                index=0 if (get_global_setting('cafe24_price_mode') or 'asis') == 'asis' else 1,
                key="ag_pmode")
            _ag_price_mode = 'asis' if _ag_pmode_lbl == "카페24 가격 그대로" else 'calc'
            _ag_margin = 0
            if _ag_price_mode == 'calc':
                _ag_margin = _agc2.number_input(
                    "마진율 %", min_value=0, max_value=300, step=5,
                    value=int(get_global_setting('cafe24_naver_margin') or 10),
                    key="ag_margin")
            _ag_tuser, _ag_ts = _ag_labelmap[_ag_pick]
            _ag_tid = _ag_ts.get('api_client_id', ''); _ag_tsecret = _ag_ts.get('api_client_secret', '')
            _ag_tas = _ag_ts.get('naver_as_tel') or '1588-1234'
            _ag_oc = settings.get('naver_open_client_id', ''); _ag_os = settings.get('naver_open_client_secret', '')
            _ag_ai = get_global_setting('anthropic_api_key') or settings.get('anthropic_api_key', '')
            _ag_gai = get_global_setting('gemini_api_key') or settings.get('gemini_api_key', '')
            # 검색광고 API (연관키워드 조회수 기반 상품명용) — 관리자 키 글로벌 우선
            _ad_key = get_global_setting('naver_ad_api_key') or settings.get('naver_ad_api_key', '')
            _ad_sec = get_global_setting('naver_ad_secret') or settings.get('naver_ad_secret', '')
            _ad_cust = get_global_setting('naver_ad_customer_id') or settings.get('naver_ad_customer_id', '')
            _ad_creds = (_ad_key, _ad_sec, _ad_cust) if all((_ad_key, _ad_sec, _ad_cust)) else None

            # ── 📦 배치 상태 한 줄 — 계정을 바꾼 즉시 확인할 수 있어야 한다 ──
            # 크론이 보는 값은 위 드롭다운(_ag_tuser)이 아니라 별개 설정
            # cafe24_register_target이다. 둘이 다르면 담아놔도 영영 등록되지
            # 않는데, 지금은 아래 '📦 대기열 배치 등록'을 펼쳐 스크롤해야만
            # 알 수 있다. 실제로 이 불일치로 몇 시간을 날린 적이 있어 여기로 끌어올린다.
            _bt_on = get_global_setting('cafe24_register_enabled') == '1'
            _bt_tgt = str(get_global_setting('cafe24_register_target') or '').strip()
            _bt_list = [u for u in (x.strip() for x in _bt_tgt.split(',')) if u]
            try:
                _bt_max = int(get_global_setting('cafe24_register_max') or 30)
            except (TypeError, ValueError):
                _bt_max = 30
            _bt_pend = _c24q.counts(_ag_tuser)['pending']
            if not _bt_on:
                _bt_msg = "⏸ **자동 배치 꺼짐** — 대기열에 담아둬도 등록되지 않습니다."
            elif not _bt_list:
                _bt_msg = ("⚠️ **전체 모드** — 대기열이 있는 "
                           f"{len(_c24q.all_counts() or [])}개 계정 전부에 실제 등록이 나갑니다.")
            elif _ag_tuser not in _bt_list:
                _bt_msg = (f"🔴 **'{_ag_tuser}'는 배치 대상이 아닙니다** — "
                           f"현재 대상 {len(_bt_list)}곳: "
                           + ", ".join(f"{u}·{_disp_name(u)}" for u in _bt_list)
                           + ". 이 계정 대기열은 크론이 건드리지 않습니다.")
            elif not _bt_pend:
                _bt_msg = ("🟡 **배치 대상이지만 대기열이 비어 있습니다** — "
                           "아래에서 상품을 먼저 담으세요.")
            else:
                # 앞 순번 스토어가 회당 예산을 먼저 쓴다 - 내 앞의 대기 건수까지 더해
                # 소요 시간을 잡아야 실제와 맞는다(순차 처리).
                _bt_ahead = sum(_c24q.counts(u)['pending']
                                for u in _bt_list[:_bt_list.index(_ag_tuser)])
                _bt_hr = (_bt_ahead + _bt_pend + _bt_max - 1) // max(1, _bt_max)
                _bt_msg = (f"🟢 **배치 대상 · 대기 {_bt_pend}건** — "
                           f"매시 {_bt_max}건씩 약 {_bt_hr}시간 소요 예정"
                           + (f" (앞 순번 {_bt_ahead}건 먼저 처리)" if _bt_ahead else "")
                           + f" · 목록 {len(_bt_list)}곳 중 "
                           f"{_bt_list.index(_ag_tuser) + 1}번째.")
            st.markdown(f"📦 배치: {_bt_msg}")
            st.caption("⏰ 자동 실행은 **매시 30분**이며 **서버에서 돕니다 — 이 컴퓨터를 "
                       "켜둘 필요가 없습니다**(브라우저를 닫아도 계속 진행됩니다). "
                       "설정·대기열은 아래 **📦 대기열 배치 등록**에서 다룹니다.")

            if not (_ag_tid and _ag_tsecret):
                st.warning(f"⚠️ '{_ag_tuser}'의 네이버 커머스 API 키가 없어 등록할 수 없습니다. "
                           "그 사용자 설정 탭에 네이버 키를 먼저 입력하세요.")
            else:
                if not (_ag_oc and _ag_os):
                    st.info("💡 카테고리 자동판단에 관리자 네이버 Open API 키가 필요합니다(설정 탭).")
                st.caption("등록 시 자동 적용: ✅ 상품명은 카페24 원본 그대로 · ✅ 태그ID 자동 · "
                           "✅ 카페24 속성(제조사/모델/원산지)")
                # 상세페이지 방식 — 기본은 '카페24 원본 그대로'.
                # 이미지 스택은 원본 레이아웃(텍스트·표·순서)을 잃는다.
                _ag_dmode = st.radio(
                    "🖼 상세페이지 방식", ["카페24 원본 그대로", "이미지만 쌓기"],
                    horizontal=True, key="ag_dmode",
                    help="원본 그대로: 카페24 상세 HTML의 구조·텍스트를 유지하고 이미지만 "
                         "네이버 CDN으로 옮깁니다(이미지는 리사이즈 없이 원본 업로드). "
                         "이미지만 쌓기: 상세이미지를 순서대로 나열합니다(편집은 쉽지만 원본 레이아웃 손실).")
                _ag_detail_mode = 'html' if _ag_dmode == "카페24 원본 그대로" else 'image'
                # 공통 상단/하단 고정 이미지 — 대상 사용자 설정 우선, 없으면 관리자 것
                _ag_top = (str(_ag_ts.get('naver_detail_top_img') or '').strip()
                           or str(settings.get('naver_detail_top_img') or '').strip())
                _ag_bot = (str(_ag_ts.get('naver_detail_bottom_img') or '').strip()
                           or str(settings.get('naver_detail_bottom_img') or '').strip())
                # 어느 쪽 이미지가 쓰이는지 보여 준다 — 대상 사용자 것이 없으면
                # 관리자 스토어 브랜딩이 남의 스토어에 들어가므로 눈에 띄어야 한다.
                _ag_top_own = bool(str(_ag_ts.get('naver_detail_top_img') or '').strip())
                _ag_bot_own = bool(str(_ag_ts.get('naver_detail_bottom_img') or '').strip())

                def _ag_src(_url, _own):
                    if not _url:
                        return '— 없음'
                    return '✅ 대상 사용자' if _own else '⚠️ 관리자 이미지로 대체 중'

                with st.expander(f"🖼 상단/하단 고정이미지 — 상단 {_ag_src(_ag_top, _ag_top_own)} · "
                                 f"하단 {_ag_src(_ag_bot, _ag_bot_own)}",
                                 expanded=bool(_ag_top and not _ag_top_own)):
                    st.caption(f"여기서 올린 이미지는 '{_ag_tuser}' 설정에 저장되어, 이 사용자의 "
                               "대행등록(즉시·대기열)과 네이버 등록 모두에 적용됩니다. "
                               "이미 등록된 상품은 바뀌지 않습니다.")
                    _ag_i1, _ag_i2 = st.columns(2)
                    if _ag_top:
                        _ag_i1.image(_ag_top, caption=f"현재 상단 ({_ag_src(_ag_top, _ag_top_own)})",
                                     width=200)
                    if _ag_bot:
                        _ag_i2.image(_ag_bot, caption=f"현재 하단 ({_ag_src(_ag_bot, _ag_bot_own)})",
                                     width=200)
                    _ag_up_top = _ag_i1.file_uploader("상단 이미지 교체", type=['jpg', 'jpeg', 'png', 'webp'],
                                                      key=f"ag_top_up_{_ag_tuser}")
                    _ag_up_bot = _ag_i2.file_uploader("하단 이미지 교체", type=['jpg', 'jpeg', 'png', 'webp'],
                                                      key=f"ag_bot_up_{_ag_tuser}")

                    def _ag_upload(_f):
                        """업로드 파일 → 대상 스토어 키로 네이버 CDN 업로드. 배너라 크롭 금지."""
                        import tempfile, os as _os_up
                        _ext = _os_up.path.splitext(_f.name)[1].lower() or '.jpg'
                        _fd, _tp = tempfile.mkstemp(suffix=_ext); _os_up.close(_fd)
                        try:
                            with open(_tp, 'wb') as _w:
                                _w.write(_f.getvalue())
                            return naver_api.upload_product_image(_ag_tid, _ag_tsecret, _tp, square=False)
                        finally:
                            try: _os_up.remove(_tp)
                            except Exception: pass

                    _ag_b1, _ag_b2 = st.columns(2)
                    if _ag_b1.button("💾 이미지 저장", key="ag_img_save", type="primary",
                                     use_container_width=True):
                        _ag_msgs, _ag_errs = [], []
                        with st.spinner("네이버 CDN 업로드 중..."):
                            for _f, _key, _lbl in ((_ag_up_top, 'naver_detail_top_img', '상단'),
                                                   (_ag_up_bot, 'naver_detail_bottom_img', '하단')):
                                if not _f:
                                    continue
                                _u, _ue = _ag_upload(_f)
                                if _u:
                                    # 옛 상단 주소를 남겨 둔다 — 이미 등록된 상품의
                                    # 일괄 교체가 이 주소로 옛 이미지를 찾는다.
                                    _prev = str(_ag_ts.get(_key) or '').strip()
                                    if _key == 'naver_detail_top_img' and _prev:
                                        import json as _json_im
                                        try:
                                            _hist = _json_im.loads(_ag_ts.get('naver_detail_top_img_history') or '[]')
                                        except Exception:
                                            _hist = []
                                        if _prev not in _hist:
                                            _hist.append(_prev)
                                        set_setting(_ag_tuser, 'naver_detail_top_img_history',
                                                    _json_im.dumps(_hist[-20:]))
                                    set_setting(_ag_tuser, _key, _u); _ag_msgs.append(_lbl)
                                else:
                                    _ag_errs.append(f"{_lbl}: {str(_ue or '')[:100]}")
                        for _e in _ag_errs:
                            st.error(f"업로드 실패 — {_e}")
                        if _ag_msgs:
                            st.success(f"✅ '{_ag_tuser}' {'·'.join(_ag_msgs)} 이미지 저장 — 다음 등록부터 적용")
                            st.rerun()
                        elif not _ag_errs:
                            st.warning("교체할 이미지를 선택하세요.")
                    if _ag_b2.button("🗑 이 사용자 이미지 해제", key="ag_img_clear",
                                     use_container_width=True,
                                     disabled=not (_ag_top_own or _ag_bot_own)):
                        set_setting(_ag_tuser, 'naver_detail_top_img', '')
                        set_setting(_ag_tuser, 'naver_detail_bottom_img', '')
                        st.success("해제했습니다 — 관리자 이미지가 있으면 그것으로 대체됩니다.")
                        st.rerun()

                    # ── 이미 등록된 상품의 상단이미지 일괄 교체 ──
                    st.markdown("---")
                    st.markdown(f"**🔁 '{_ag_tuser}' 스토어의 기존 상품 상단이미지 일괄 교체**")
                    import detail_image_replace as _dir
                    import json as _json_rp
                    try:
                        _rp_hist = _json_rp.loads(_ag_ts.get('naver_detail_top_img_history') or '[]')
                    except Exception:
                        _rp_hist = []
                    # 옛 이미지 후보: 관리자 상단(대체로 들어간 것) + 이 사용자의 이전 상단들
                    _rp_admin_top = str(settings.get('naver_detail_top_img') or '').strip()
                    _rp_olds = [u for u in dict.fromkeys([_rp_admin_top] + list(_rp_hist)) if u]
                    _rp_new = str(_ag_ts.get('naver_detail_top_img') or '').strip()
                    _rp_olds = [u for u in _rp_olds if u != _rp_new]
                    if not _rp_new:
                        st.info("먼저 위에서 이 사용자의 새 상단 이미지를 저장하세요. "
                                "그 이미지로 기존 상품의 옛 상단이미지를 바꿉니다.")
                    else:
                        st.caption("상세페이지 안에서 **아래 옛 이미지와 주소가 똑같은 이미지만** 새 "
                                   "상단 이미지로 바꿉니다. 상품명·가격·본문·태그는 그대로입니다. "
                                   "바꾸기 전 상세는 서버에 백업되어 되돌릴 수 있습니다.")
                        _rp_c1, _rp_c2 = st.columns([1, 3])
                        _rp_c1.image(_rp_new, caption="새 상단", width=160)
                        with _rp_c2:
                            if _rp_olds:
                                st.caption(f"찾을 옛 이미지 {len(_rp_olds)}개")
                                st.image(_rp_olds[:6], width=120)
                            _rp_extra = st.text_area(
                                "추가로 찾을 옛 이미지 주소 (한 줄에 하나, 선택)",
                                key=f"rp_extra_{_ag_tuser}", height=68,
                                help="네이버 상품 상세에서 옛 상단 이미지를 우클릭 → 이미지 주소 복사")
                        _rp_olds_all = list(dict.fromkeys(
                            _rp_olds + [l.strip() for l in (_rp_extra or '').splitlines()
                                        if l.strip().startswith('http')]))
                        _rp_ins = st.checkbox("옛 상단이미지가 없는 상품은 맨 위에 새로 넣기",
                                              key=f"rp_ins_{_ag_tuser}", value=False)
                        _rp_job = _dir.JOBS.get(_ag_tuser)
                        _rp_busy = _dir.is_running(_ag_tuser)
                        _rp_b1, _rp_b2 = st.columns(2)
                        if _rp_b1.button("🧪 5개만 먼저 교체", key="rp_test", use_container_width=True,
                                         disabled=_rp_busy or not (_rp_olds_all or _rp_ins)):
                            _dir.start_replace(_ag_tuser, _ag_tid, _ag_tsecret, _rp_olds_all,
                                               _rp_new, _rp_ins, limit=5)
                            st.rerun()
                        if _rp_b2.button("🔁 전체 상품 교체 시작", key="rp_all", type="primary",
                                         use_container_width=True,
                                         disabled=_rp_busy or not (_rp_olds_all or _rp_ins)):
                            _dir.start_replace(_ag_tuser, _ag_tid, _ag_tsecret, _rp_olds_all,
                                               _rp_new, _rp_ins, limit=0)
                            st.rerun()

                        if _rp_job:
                            _mode = '되돌리기' if _rp_job['mode'] == 'restore' else '교체'
                            _st = {'running': '⏳ 진행 중', 'done': '✅ 완료',
                                   'error': '❌ 중단'}.get(_rp_job['state'], _rp_job['state'])
                            _tot = _rp_job['total'] or 0
                            st.markdown(f"{_st} ({_mode}) — {_rp_job['done']}/{_tot or '?'}건 · "
                                        f"시작 {_rp_job['started']}"
                                        + (f" · 종료 {_rp_job['finished']}" if _rp_job['finished'] else ""))
                            if _tot:
                                st.progress(min(1.0, _rp_job['done'] / _tot))
                            if _rp_job['mode'] == 'restore':
                                st.caption(f"되돌림 {_rp_job['replaced']} · 실패 {_rp_job['fail']}")
                            else:
                                st.caption(f"교체 {_rp_job['replaced']} · 새로 넣음 {_rp_job['inserted']} · "
                                           f"이미 새 이미지 {_rp_job['already']} · "
                                           f"옛 이미지 없음(건너뜀) {_rp_job['none']} · 실패 {_rp_job['fail']}")
                            if _rp_job['message']:
                                st.warning(_rp_job['message'])
                            if _rp_job['errors']:
                                with st.expander(f"실패 {len(_rp_job['errors'])}건 보기"):
                                    st.text("\n".join(_rp_job['errors']))
                            _rq1, _rq2 = st.columns(2)
                            if _rp_busy:
                                _rq1.button("🔄 진행 새로고침", key="rp_refresh", use_container_width=True)
                                if _rq2.button("⏹ 중지", key="rp_stop", use_container_width=True):
                                    _dir.stop(_ag_tuser); st.rerun()
                                st.caption("백그라운드에서 돕니다 — 다른 화면으로 가도 계속 진행됩니다. "
                                           "서버 재시작으로 끊기면 다시 누르세요(이미 바뀐 상품은 건너뜁니다).")

                        _rp_bk = _dir.list_backups(_ag_tuser)
                        if _rp_bk:
                            with st.expander("↩ 교체 되돌리기 (백업에서 원래 상세로 복원)"):
                                _rp_pick = st.selectbox(
                                    "백업", _rp_bk, format_func=lambda b: f"{b[1]} — {b[2]}건",
                                    key=f"rp_bk_{_ag_tuser}")
                                if st.button("↩ 이 백업으로 되돌리기", key="rp_restore",
                                             disabled=_rp_busy):
                                    _dir.start_restore(_ag_tuser, _ag_tid, _ag_tsecret, _rp_pick[0])
                                    st.rerun()
                # 구매/리뷰 혜택 — 대상 사용자 프리셋 우선, 없으면 관리자 것.
                # 등록 시점에 같이 걸어야 나중에 일괄 적용을 다시 안 돌린다.
                import json as _json_bn
                _ag_benefits = {}
                for _src in (_ag_ts, settings):
                    try:
                        _bp = _json_bn.loads(str(_src.get('naver_benefit_preset') or '') or '{}')
                    except Exception:
                        _bp = {}
                    if any((_bp or {}).values()):
                        _ag_benefits = _bp
                        break
                # 배송 프리셋 — 대상 사용자 우선, 없으면 관리자 것
                _ag_delivery = {}
                for _src in (_ag_ts, settings):
                    try:
                        _dp = _json_bn.loads(str(_src.get('naver_delivery_preset') or '') or '{}')
                    except Exception:
                        _dp = {}
                    if _dp:
                        _ag_delivery = _dp
                        break
                _ag_dv = naver_api.merge_delivery(_ag_delivery)

                # 카페24 대행등록에서도 배송 정책을 바로 바꿀 수 있게 한다.
                # 저장 위치는 대상 사용자 설정이며, 다음 등록부터 같은 정책을 쓴다.
                with st.expander("🚚 배송비 설정", expanded=not bool(_ag_delivery)):
                    st.caption("이 설정은 선택한 대상 사용자의 네이버 등록 상품에 적용됩니다.")
                    _ag_types = list(naver_api.FEE_TYPES)
                    _ag_d1, _ag_d2 = st.columns(2)
                    _ag_fee_type = _ag_d1.selectbox(
                        "배송비 유형", _ag_types,
                        index=_ag_types.index(_ag_dv['fee_type']),
                        format_func=lambda t: naver_api.FEE_TYPE_LABELS.get(t, t),
                        key="ag_dv_type")
                    _ag_comp_codes = list(naver_api.DELIVERY_COMPANIES.keys())
                    _ag_comp = _ag_d2.selectbox(
                        "택배사", _ag_comp_codes,
                        index=(_ag_comp_codes.index(_ag_dv['company'])
                               if _ag_dv['company'] in _ag_comp_codes else 0),
                        format_func=lambda c: f"{naver_api.DELIVERY_COMPANIES[c]} ({c})",
                        key="ag_dv_comp")

                    _ag_ship_cost, _ag_base_fee = 0, 0
                    _ag_repeat = int(_ag_dv['repeat_quantity'])
                    _ag_free_amt = int(_ag_dv['free_conditional_amount'])
                    _ag_f1, _ag_f2 = st.columns(2)
                    if _ag_fee_type == 'FREE':
                        _ag_ship_cost = _ag_f1.number_input(
                            "택배비 (판매가에 포함)", min_value=0, max_value=50000,
                            step=500, value=int(_ag_dv['ship_cost']), key="ag_dv_ship")
                    else:
                        _ag_base_fee = _ag_f1.number_input(
                            "구매자 부담 배송비", min_value=10, max_value=50000,
                            step=500, value=max(10, int(_ag_dv['base_fee'] or 3000)),
                            key="ag_dv_base")
                        if _ag_fee_type == 'UNIT_QUANTITY_PAID':
                            _ag_repeat = _ag_f2.number_input(
                                "반복부과 수량", min_value=1, max_value=1000, step=1,
                                value=max(1, _ag_repeat), key="ag_dv_repeat")
                        elif _ag_fee_type == 'CONDITIONAL_FREE':
                            _ag_free_amt = _ag_f2.number_input(
                                "무료 조건금액", min_value=0, max_value=10000000,
                                step=1000, value=int(_ag_free_amt or 50000),
                                key="ag_dv_free")
                    _ag_f3, _ag_f4 = st.columns(2)
                    _ag_return = _ag_f3.number_input(
                        "반품 배송비", min_value=0, max_value=50000, step=500,
                        value=int(_ag_dv['return_fee']), key="ag_dv_return")
                    _ag_exchange = _ag_f4.number_input(
                        "교환 배송비", min_value=0, max_value=50000, step=500,
                        value=int(_ag_dv['exchange_fee']), key="ag_dv_exchange")
                    _ag_f5, _ag_f6 = st.columns(2)
                    _ag_jeju = _ag_f5.number_input(
                        "제주 추가 배송비", min_value=0, max_value=50000, step=500,
                        value=int(_ag_dv['jeju_fee']), key="ag_dv_jeju")
                    _ag_island = _ag_f6.number_input(
                        "제주 외 도서산간 추가 배송비", min_value=0, max_value=50000,
                        step=500, value=int(_ag_dv['island_fee']), key="ag_dv_island")
                    _ag_new_delivery = {
                        'ship_cost': int(_ag_ship_cost), 'fee_type': _ag_fee_type,
                        'base_fee': int(_ag_base_fee), 'repeat_quantity': int(_ag_repeat),
                        'free_conditional_amount': int(_ag_free_amt),
                        'return_fee': int(_ag_return), 'exchange_fee': int(_ag_exchange),
                        'company': _ag_comp,
                        'jeju_fee': int(_ag_jeju), 'island_fee': int(_ag_island),
                    }
                    if _ag_fee_type == 'FREE' and int(_ag_ship_cost) == 0:
                        st.warning("무료배송이며 판매가에도 택배비가 포함되지 않습니다.")
                    if st.button("💾 배송비 설정 저장", key="ag_dv_save"):
                        set_setting(_ag_tuser, 'naver_delivery_preset',
                                    _json_bn.dumps(_ag_new_delivery, ensure_ascii=False))
                        _ag_delivery = _ag_new_delivery
                        st.success("배송비 설정을 저장했습니다. 다음 등록부터 적용됩니다.")
                        st.rerun()
                    _ag_delivery = _ag_new_delivery
                _ag_dv = naver_api.merge_delivery(_ag_delivery)
                _ag_ship_in_price = (_ag_dv['ship_cost']
                                     if _ag_dv['fee_type'] == 'FREE' else 0)
                _dv_kind = naver_api.FEE_TYPE_LABELS.get(_ag_dv['fee_type'], _ag_dv['fee_type'])
                if _ag_dv['fee_type'] == 'UNIT_QUANTITY_PAID':
                    _dv_kind += " %s원/%d개마다" % (format(_ag_dv['base_fee'], ','),
                                                  _ag_dv['repeat_quantity'])
                elif _ag_dv['fee_type'] == 'CONDITIONAL_FREE':
                    _dv_kind += " %s원(%s원↑무료)" % (
                        format(_ag_dv['base_fee'], ','),
                        format(_ag_dv['free_conditional_amount'], ','))
                elif _ag_dv['fee_type'] == 'PAID':
                    _dv_kind += " %s원" % format(_ag_dv['base_fee'], ',')
                _dv_comp = naver_api.DELIVERY_COMPANIES.get(_ag_dv['company'], _ag_dv['company'])
                st.caption(
                    "🚚 배송 — %s · 택배비 판매가 포함 %s원 · 반품 %s / 교환 %s · %s%s" % (
                        _dv_kind, format(_ag_ship_in_price, ','),
                        format(_ag_dv['return_fee'], ','),
                        format(_ag_dv['exchange_fee'], ','), _dv_comp,
                        "" if _ag_delivery else "  (기본값 — ‘제품 DB’ 탭 › 배송 설정에서 변경)"))
                if (_ag_price_mode == 'calc' and _ag_ship_in_price == 0
                        and _ag_dv['fee_type'] == 'FREE'):
                    st.warning("⚠️ 무료배송인데 택배비가 판매가에 안 들어갑니다 — "
                               "건당 배송비만큼 손해입니다.")
                # 혜택도 배송비처럼 여기서 바로 고친다. '제품 DB' 탭까지 건너가
                # 저장하고 돌아오는 동선이 길어, 등록 직전에 확인·수정이 안 됐다.
                # 저장 위치는 배송 설정과 같은 '대상 사용자' 설정이다.
                with st.expander("🎁 구매/리뷰 혜택 (스마트스토어 포인트)",
                                 expanded=not bool(_ag_benefits)):
                    st.caption(
                        f"**'{_ag_tuser}'** 에 저장되며, 등록 시점에 함께 걸립니다 — "
                        "나중에 '혜택 일괄 적용'을 다시 돌리지 않아도 됩니다. "
                        "0은 지급 안 함입니다.")
                    _bn_new = {}
                    _bn_cols = st.columns(3)
                    for _bi, _bk in enumerate(naver_api.BENEFIT_KEYS):
                        # 위젯 key에 계정명을 넣는다 — 고정 key만 쓰면 대상 사용자를
                        # 바꿔도 Streamlit이 이전 계정 값을 그대로 들고 있어서,
                        # 남의 혜택을 저장해 버린다.
                        _bn_new[_bk] = _bn_cols[_bi % 3].number_input(
                            naver_api.BENEFIT_LABELS.get(_bk, _bk),
                            min_value=0, max_value=100000, step=10,
                            value=int(_ag_benefits.get(_bk) or 0),
                            key=f"ag_bn_{_ag_tuser}_{_bk}")
                    if not any(_bn_new.values()):
                        st.info("모두 0 — 혜택 없이 등록됩니다.")
                    _bn_b1, _bn_b2 = st.columns([1, 2])
                    if _bn_b1.button("💾 혜택 저장", key="ag_bn_save"):
                        set_setting(_ag_tuser, 'naver_benefit_preset',
                                    _json_bn.dumps(_bn_new, ensure_ascii=False))
                        st.success(f"'{_ag_tuser}' 혜택을 저장했습니다. "
                                   "다음 등록부터 적용됩니다.")
                        st.rerun()
                    if _ag_benefits and _bn_b2.button(
                            "🧹 혜택 설정 지우기 (관리자 기본값으로 되돌림)",
                            key="ag_bn_clear"):
                        set_setting(_ag_tuser, 'naver_benefit_preset', '')
                        st.warning(f"'{_ag_tuser}' 혜택 설정을 지웠습니다.")
                        st.rerun()
                    # 저장을 안 눌러도 이번 등록에는 화면 값이 쓰인다(배송비와 동일).
                    _ag_benefits = {_k: _v for _k, _v in _bn_new.items() if _v}
                if _ag_benefits:
                    _bl = ", ".join(
                        f"{naver_api.BENEFIT_LABELS.get(_k, _k)} {_v}"
                        for _k, _v in _ag_benefits.items() if _v)
                    st.caption(f"🎁 구매/리뷰 혜택 — {_bl}")
                else:
                    st.caption("🎁 구매/리뷰 혜택 — 설정 없음 (위 🎁 칸에서 값을 넣고 "
                               "저장하면 등록 시 자동으로 함께 걸립니다)")
                _ag_photo_ai = st.checkbox(
                    "📷 AI 제품사진 분석으로 카테고리·속성 판단 (상품명은 바꾸지 않음)",
                    value=bool(_ag_ai or _ag_gai), key="ag_photoai",
                    disabled=not (_ag_ai or _ag_gai),
                    help="대표 제품이미지를 AI 비전(Gemini 우선·Claude 폴백)으로 분석해 원산지·브랜드를 뽑고 "
                         "카테고리 판단에 참고합니다. 등록 상품명은 카페24 원본 그대로입니다.")
                # 인증대상 아님 — 화면과 크론(대기열)이 같은 전역 설정을 쓴다
                _ag_cert_cur = (get_global_setting('naver_cert_exclude') or '1') == '1'
                _ag_cert_ex = st.checkbox(
                    "🏷 인증 대상 카테고리면 '인증대상 아님'으로 표시해 등록 (KC·어린이·친환경·생활화학)",
                    value=_ag_cert_cur, key="ag_cert_ex",
                    help="네이버가 '인증정보 필요'로 거부한 상품만 '인증대상 아님'을 표시해 "
                         "한 번 더 등록합니다(스마트스토어센터의 '대상 아님' 체크와 같음). "
                         "인증과 무관한 상품에는 붙지 않습니다. ⚠️ 실제 인증 대상 상품을 "
                         "'아님'으로 표시하면 판매자 책임입니다. 대기열(자동) 등록에도 적용됩니다.")
                if _ag_cert_ex != _ag_cert_cur:
                    set_global_setting('naver_cert_exclude', '1' if _ag_cert_ex else '0')
                # 조회 방식: 상품명 검색 / 카테고리 (카페24 분류)
                _ag_mode = st.radio("조회 방식",
                                    ["상품명 검색", "카테고리", "메인 진열"],
                                    horizontal=True,
                                    key="ag_mode", label_visibility="collapsed")
                _ag_q, _ag_cat_no, _ag_disp_no = "", None, None
                if _ag_mode == "메인 진열":
                    # 쇼핑몰 메인의 진열 영역(신상품·MD추천·베스트 등).
                    # 몰마다 이름·번호가 달라 하드코딩하지 않고 실제 목록을 읽어 고르게 한다.
                    _disps = st.session_state.get('_ag_disps')
                    if _disps is None:
                        with st.spinner("카페24 메인 진열 목록 불러오는 중..."):
                            _disps, _derr = cafe24_api.list_main_displays(
                                _ag_creds, save_tokens=_ag_save)
                        if _derr:
                            st.warning(f"진열 목록을 못 불러왔습니다: {_derr}")
                            _disps = []
                        st.session_state['_ag_disps'] = _disps
                    _dc1, _dc2 = st.columns([4, 1])
                    if _disps:
                        _dmap = {f"{d['name']} (#{d['display_group']})": d['display_group']
                                 for d in _disps}
                        _dpick = _dc1.selectbox("메인 진열 영역", list(_dmap.keys()),
                                                key="ag_disp")
                        _ag_disp_no = _dmap.get(_dpick)
                    else:
                        _ag_disp_no = _dc1.number_input("진열그룹 번호(직접 입력)",
                                                        min_value=0, step=1,
                                                        key="ag_disp_no") or None
                    if _dc2.button("🔄 새로고침", key="ag_disp_reload"):
                        st.session_state.pop('_ag_disps', None)
                        st.rerun()
                    st.caption("⚠️ 이름이 비슷한 영역이 여럿일 수 있습니다(예: '신상품'과 "
                               "'이번주 신상품'). 조회해서 건수를 보고 고르세요.")
                elif _ag_mode == "카테고리":
                    _cats = st.session_state.get('_ag_cats')
                    if not _cats:                      # 실패는 캐시하지 않음(재인증 후 바로 반영)
                        with st.spinner("카페24 분류 불러오는 중..."):
                            _cats, _cerr = cafe24_api.list_categories(_ag_creds, save_tokens=_ag_save)
                        if _cerr:
                            st.warning(f"분류 목록을 못 불러왔습니다: {_cerr}")
                            if 'insufficient_scope' in str(_cerr) or '403' in str(_cerr):
                                st.caption("→ 설정 탭에서 **카페24 인증**을 다시 하면 분류 조회 권한이 추가됩니다. "
                                           "(카페24 개발자센터 앱 권한에 '상품분류(Category) 읽기'가 추가되어 있어야 합니다)")
                            _cats = []
                        else:
                            st.session_state['_ag_cats'] = _cats
                    elif st.button("🔄 분류 목록 새로고침", key="ag_cat_reload"):
                        st.session_state.pop('_ag_cats', None)
                        st.rerun()
                    if _cats:
                        _cmap = {f"{c['name']} (#{c['category_no']})": c['category_no'] for c in _cats}
                        _cpick = st.selectbox("카페24 분류", list(_cmap.keys()), key="ag_cat")
                        _ag_cat_no = _cmap.get(_cpick)
                    else:
                        _ag_cat_no = st.number_input("분류 번호(직접 입력)", min_value=0, step=1,
                                                     key="ag_cat_no") or None
                else:
                    _ag_q = st.text_input("카페24 상품명 검색(비우면 최근)", key="ag_q",
                                          label_visibility="collapsed",
                                          placeholder="카페24 상품명 일부 — 예: 콩국, 소갈비찜")

                # ── 📦 배치 대기열 — 300건 규모는 여기로 ──────────────
                # UI 루프는 브라우저를 켜둬야 진행되고 건당 15~60초라
                # 수백 건엔 못 쓴다. 분류째로 대기열에 담아 크론이 나눠 소화한다.
                with st.expander("📦 대기열 배치 등록 (수백 건은 이쪽)", expanded=False):
                    _qc = _c24q.counts(_ag_tuser)
                    _qm1, _qm2, _qm3, _qm4 = st.columns(4)
                    _qm1.metric("대기", _qc['pending'])
                    _qm2.metric("등록완료", _qc['done'])
                    _qm3.metric("중복스킵", _qc['skipped'])
                    _qm4.metric("실패", _qc['failed'])

                    # ── 처리 대상 지정 — 여러 계정에 대기열이 남아 있을 때
                    #    엉뚱한 스토어에 등록되는 걸 막는다.
                    _q_all = _c24q.all_counts() or []
                    # ── 계정별 대기열 현황·삭제 ──
                    # 삭제를 '등록 대상 사용자' 드롭다운에만 묶어두면, 그 목록에 없는
                    # 계정의 대기열은 지울 수가 없다. 여기서 계정 단위로 정리한다.
                    _q_users = _c24q.all_queue_users() or []
                    if _q_users:
                        st.markdown("**계정별 대기열**")
                        st.dataframe(pd.DataFrame([
                            {'계정': r['user'], '이름': _disp_name(r['user']),
                             '대기': r['pending'], '완료': r['done'],
                             '중복스킵': r['skipped'], '실패': r['failed'],
                             '합계': r['total']} for r in _q_users]),
                            use_container_width=True, hide_index=True)
                        _du1, _du2 = st.columns([2, 1])
                        _dmapq = {f"{r['user']} · {_disp_name(r['user'])} "
                                  f"(합계 {r['total']}건)": r['user'] for r in _q_users}
                        _dpick = _du1.selectbox("정리할 계정", list(_dmapq.keys()),
                                                key="ag_q_del_user")
                        _duser = _dmapq.get(_dpick)
                        _dcnt = next((r['total'] for r in _q_users if r['user'] == _duser), 0)
                        _dok = _du2.checkbox(f"삭제 확인 ({_dcnt}건)", key="ag_q_del_ok")
                        if _du2.button(f"🗑 '{_duser}' 대기열 삭제", key="ag_q_del_btn",
                                       disabled=not (_dcnt and _dok)):
                            _n = _c24q.clear(_duser)
                            # 지운 계정이 배치 대상 목록에 있으면 그 계정만 빼낸다.
                            # 예전처럼 통째로 ''로 만들면 목록이 전부 날아가고,
                            # ''는 '전체 모드'라 오히려 모든 계정에 등록이 나간다.
                            _cur_l = [u for u in (x.strip() for x in str(
                                get_global_setting('cafe24_register_target') or ''
                            ).split(',')) if u]
                            if _duser in _cur_l:
                                _left = [u for u in _cur_l if u != _duser]
                                set_global_setting('cafe24_register_target',
                                                   ",".join(_left))
                                if _left:
                                    st.info(f"'{_duser}'를 배치 대상 목록에서 뺐습니다 "
                                            f"(남은 대상: {', '.join(_left)}).")
                                else:
                                    # 목록이 비면 '전체 모드'가 되어버린다 - 의도치 않은
                                    # 전체 등록을 막으려고 자동 스위치까지 내린다.
                                    set_global_setting('cafe24_register_enabled', '0')
                                    st.info(f"'{_duser}'가 마지막 배치 대상이어서 "
                                            "목록이 비었습니다 — 의도치 않은 전체 "
                                            "등록을 막으려고 **자동 배치도 껐습니다.**")
                            st.warning(f"'{_duser}' 대기열 {_n}건을 삭제했습니다.")
                            st.rerun()
                        st.divider()
                    # -- 배치 처리 대상: 스토어를 '목록'으로 등록한다 --
                    # 예전엔 한 계정만 고를 수 있어, 스토어 여러 곳을 돌리려면
                    # 하나가 끝날 때까지 기다렸다 손으로 바꿔야 했다. 저장 형식은
                    # 쉼표 구분 문자열이라 단일 계정만 저장된 옛 값도 그대로 읽힌다.
                    _tgt_cur = [u for u in (x.strip() for x in str(
                        get_global_setting('cafe24_register_target') or '').split(','))
                        if u]
                    # 후보는 '등록 가능한 전 계정' + '대기열만 남은 계정'. 아직 아무것도
                    # 담지 않은 계정도 미리 목록에 넣어둘 수 있어야 한다.
                    _tgt_opts = [t[0] for t in _ag_meta]
                    _tgt_opts += [u for u in ([x for x, _ in _q_all] + _tgt_cur)
                                  if u not in _tgt_opts]
                    _tgt_pend = {u: _c24q.counts(u)['pending'] for u in _tgt_opts}
                    _tgt_labels = {
                        u: (f"{u} · {_disp_name(u)}"
                            + (f" — 대기 {_tgt_pend[u]}건" if _tgt_pend[u]
                               else " — 대기 없음"))
                        for u in _tgt_opts}
                    _lbl2user = {l: u for u, l in _tgt_labels.items()}
                    _q_tgt_lbls = st.multiselect(
                        "🎯 배치 처리 대상 — "
                        "자동 등록할 스토어 목록",
                        [_tgt_labels[u] for u in _tgt_opts],
                        default=[_tgt_labels[u] for u in _tgt_cur if u in _tgt_labels],
                        key="ag_q_target",
                        help="여기 등록한 스토어의 대기열만 자동 등록합니다. 목록에 없는 "
                             "계정은 대기열이 남아 있어도 건드리지 않습니다. 여러 개를 "
                             "넣으면 먼저 넣은 순서대로 처리하며, 회당 건수를 앞 "
                             "스토어부터 순차로 씁니다. 비워두면 '전체'가 됩니다.")
                    _q_targets = [_lbl2user[l] for l in _q_tgt_lbls]
                    _q_target = ",".join(_q_targets)     # 저장 형식(쉼표 구분)
                    if not _q_targets:
                        st.warning("⚠️ **비어 있음 = 전체 모드** — 대기열이 있는 "
                                   f"계정 {len(_q_all)}곳 전부의 실제 스토어에 등록이 "
                                   "나갑니다. 특정 스토어만 돌리려면 위에서 골라 넣으세요.")
                    else:
                        _tot_pend = sum(_tgt_pend.get(u, 0) for u in _q_targets)
                        _nokey = [u for u in _q_targets
                                  if not next((m[2] for m in _ag_meta if m[0] == u), False)]
                        st.caption(
                            f"→ 스토어 {len(_q_targets)}곳 · 대기 합계 "
                            f"**{_tot_pend}건** · 처리 순서: "
                            + " → ".join(_q_targets)
                            + (f"   ⚠️ 커머스키 없음: {', '.join(_nokey)}"
                               if _nokey else ""))

                    _q_on = st.checkbox(
                        "🟢 자동 배치 등록 켜기 (크론이 매시간 대기열을 소화)",
                        value=get_global_setting('cafe24_register_enabled') == '1',
                        key="ag_q_on",
                        help="꺼두면 대기열에 담아만 두고 등록은 진행되지 않습니다. "
                             "실제 스토어에 상품이 올라가므로 기본은 꺼짐입니다.")
                    _q_max = st.number_input(
                        "회당 최대 등록 건수", min_value=5, max_value=200, step=5,
                        value=int(get_global_setting('cafe24_register_max') or 30),
                        key="ag_q_max",
                        help="한 번에 몰아치면 네이버 API 한도와 서버 메모리에 걸립니다. "
                             "매시간 30건이면 300건을 약 10시간에 소화합니다.")
                    # ── 지금 실행 — 크론(:30)을 기다리지 않고 바로 돌린다 ──
                    st.markdown("**지금 실행**")
                    _rn_user = (_q_targets[0] if _q_targets else _ag_tuser)
                    _rn1, _rn2 = st.columns([1, 2])
                    _rn_cnt = _rn1.number_input(
                        "시험 건수", min_value=1, max_value=20, step=1, value=3,
                        key="ag_run_n",
                        help="처음엔 적게 돌려 스마트스토어에서 결과를 확인하고 늘리세요. "
                             "건당 20~60초 걸립니다.")
                    if _rn2.button(f"▶ 지금 '{_rn_user}' {int(_rn_cnt)}건 시험 등록",
                                   key="ag_run_now", type="primary"):
                        import subprocess as _sp, sys as _sys, os as _os
                        _py = _sys.executable
                        _sc = _os.path.join(
                            _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))),
                            'auto_task.py')
                        with st.spinner(f"'{_rn_user}' {int(_rn_cnt)}건 등록 중... "
                                        f"(최대 {int(_rn_cnt) * 60}초)"):
                            _r = _sp.run(
                                [_py, _sc, '--task', 'cafe24reg', '--user', USERNAME,
                                 '--target', _rn_user, '--limit', str(int(_rn_cnt)),
                                 '--force'],
                                capture_output=True, text=True, encoding='utf-8',
                                errors='replace', timeout=max(180, int(_rn_cnt) * 90))
                        _out = ((_r.stdout or '') + (_r.stderr or '')).strip()
                        _lines = [l for l in _out.splitlines()
                                  if any(k in l for k in ('✅', '❌', '⏭', '처리', '완료'))]
                        if _r.returncode == 0:
                            st.success("실행 완료 — 아래 결과와 위 카운터를 확인하세요.")
                        else:
                            st.error(f"실행 오류(코드 {_r.returncode})")
                        if _lines:
                            st.code("\n".join(_lines[-14:]), language=None)
                        st.rerun()
                    st.caption("⏰ 자동 실행은 **매시 30분**이며 **서버(cocobiz.shop)에서 "
                               "돕니다 — 이 컴퓨터를 켜둘 필요가 없습니다.** 브라우저를 닫아도, "
                               "PC를 꺼도 계속 진행됩니다. 위 버튼은 그와 별개로 지금 1회만 "
                               "돌립니다(자동 스위치가 꺼져 있어도 실행되며, 실행 중 페이지를 "
                               "닫으면 결과 표시를 못 봅니다).")
                    st.divider()

                    if st.button("💾 배치 설정 저장", key="ag_q_save"):
                        set_global_setting('cafe24_register_enabled', '1' if _q_on else '0')
                        set_global_setting('cafe24_register_target', _q_target)
                        set_global_setting('cafe24_register_max', str(int(_q_max)))
                        set_global_setting('cafe24_naver_margin', str(int(_ag_margin)))
                        set_global_setting('cafe24_price_mode', _ag_price_mode)
                        set_global_setting('cafe24_register_detail_mode', _ag_detail_mode)
                        set_global_setting('cafe24_register_photo_ai',
                                           '1' if _ag_photo_ai else '0')
                        st.success("저장했습니다. 마진·상세이미지·AI사진분석은 위 설정을 따릅니다.")

                    st.markdown("**통째로 대기열에 담기**")
                    if _ag_mode == "상품명 검색":
                        st.caption("↑ 조회 방식을 '카테고리' 또는 '메인 진열'로 바꾸면 "
                                   "그 묶음 전체를 한 번에 담을 수 있습니다.")
                    else:
                        _is_disp = (_ag_mode == "메인 진열")
                        # 담을 계정을 여기서 직접 고른다. 페이지 최상단 드롭다운만
                        # 있으면 담기 버튼에서 어느 계정인지 확인·변경할 수 없다.
                        _enq_opts = [t[0] for t in _ag_meta]
                        _enq_lbl = {u: ("%s · %s%s" % (
                            u, _disp_name(u),
                            "" if next((m[2] for m in _ag_meta if m[0] == u), False)
                            else "  ⚠️커머스키 없음")) for u in _enq_opts}
                        _eq1, _eq2 = st.columns([2, 1])
                        _enq_pick = _eq1.selectbox(
                            "📥 담을 계정", [_enq_lbl[u] for u in _enq_opts],
                            index=_enq_opts.index(_ag_tuser) if _ag_tuser in _enq_opts else 0,
                            key="ag_q_enq_user",
                            help="이 계정의 대기열에 담깁니다. 위쪽 '등록 대상 사용자'와 "
                                 "따로 고를 수 있습니다.")
                        _enq_user = next(u for u in _enq_opts if _enq_lbl[u] == _enq_pick)
                        _qcap = _eq2.number_input("최대 담을 건수", min_value=10, max_value=3000,
                                                  step=50, value=300, key="ag_q_cap")
                        _enq_has_key = next((m[2] for m in _ag_meta if m[0] == _enq_user), False)
                        if not _enq_has_key:
                            st.warning(f"⚠️ '{_enq_user}'는 네이버 커머스 API 키가 없어 "
                                       "담아도 등록되지 않습니다(배치가 건너뜁니다).")
                        _enq_now = _c24q.counts(_enq_user)
                        if _enq_now['total']:
                            st.caption(f"'{_enq_user}' 기존 대기열 — 대기 {_enq_now['pending']}건 "
                                       f"· 합계 {_enq_now['total']}건")
                        # -- 담을 계정이 배치 대상 목록에 없으면 크론이 영영 안 본다 --
                        # 이 화면에서 가장 흔한 사고라 담기 전에 여기서 막는다.
                        if _q_targets and _enq_user not in _q_targets:
                            st.error(f"🔴 담을 계정 **'{_enq_user}'** 이 배치 대상 "
                                     f"목록에 없습니다(현재 목록: {', '.join(_q_targets)}) "
                                     "— 지금 담으면 크론이 이 대기열을 건드리지 "
                                     "않습니다. 위 **배치 처리 대상**에 "
                                     f"'{_enq_user}'를 추가하고 **배치 설정 저장**을 누르세요.")
                        elif not _q_targets:
                            st.warning("⚠️ 배치 처리 대상이 **전체**입니다 — "
                                       "대기열이 있는 모든 계정의 실제 스토어에 등록이 "
                                       "나갑니다.")
                        elif _bt_tgt != _q_target:
                            st.warning(f"⚠️ 배치 대상 목록을 바꾸셨지만 아직 저장되지 "
                                       f"않았습니다(저장된 값: '{_bt_tgt or '전체'}' / "
                                       f"화면 값: '{_q_target or '전체'}'). 담기 전에 "
                                       "**배치 설정 저장**을 누르세요.")
                        _qlabel = ("➕ 이 진열영역 전체를" if _is_disp else "➕ 이 분류 전체를")
                        if st.button(f"{_qlabel} '{_enq_user}' 대기열에 담기",
                                     key="ag_q_fill",
                                     disabled=not (_ag_disp_no if _is_disp else _ag_cat_no)):
                            with st.spinner("카페24 상품 조회 중..."):
                                if _is_disp:
                                    _qp, _qerr = cafe24_api.get_main_display_products(
                                        _ag_creds, _ag_disp_no, save_tokens=_ag_save,
                                        max_total=int(_qcap))
                                else:
                                    _qp, _qerr = cafe24_api.search_all_products(
                                        _ag_creds, category_no=_ag_cat_no,
                                        save_tokens=_ag_save, max_total=int(_qcap))
                            if _qerr:
                                st.error(f"조회 실패: {_qerr}")
                            else:
                                _na, _ns = _c24q.enqueue(_enq_user, _qp or [])
                                st.success(f"'{_enq_user}' 대기열 — 조회 {len(_qp or [])}개 → "
                                           f"새로 담음 {_na}건 / 이미 있음 {_ns}건")
                                st.rerun()

                    # ── 실패 사유별 분류 — '실패 12건'만으로는 조치를 못 한다 ──
                    if _qc['failed']:
                        st.markdown("**❌ 실패 사유별 분류**")
                        _rc = _c24q.fail_reason_counts(_ag_tuser)
                        st.dataframe(pd.DataFrame([
                            {'사유': c24reg.reason_label(_code), '건수': _n,
                             '조치': c24reg.reason_hint(_code)}
                            for _code, _n in _rc]),
                            use_container_width=True, hide_index=True)
                        _rmap = {f"{c24reg.reason_label(c)} ({n}건)": c for c, n in _rc}
                        _rpick = st.selectbox("사유 선택 — 목록 보기 / 그 사유만 재시도",
                                              list(_rmap.keys()), key="ag_q_reason")
                        _rcode = _rmap.get(_rpick)
                        _rr1, _rr2 = st.columns(2)
                        if _rr1.button(f"🔁 이 사유만 다시 대기로", key="ag_q_retry_one"):
                            _n = _c24q.requeue_failed(_ag_tuser, reason=_rcode)
                            st.success(f"{_n}건을 대기 상태로 되돌렸습니다."); st.rerun()
                        _frows = _c24q.list_rows(_ag_tuser, 'failed', limit=500,
                                                 reason=_rcode)
                        if _frows:
                            _fdf = pd.DataFrame([
                                {'상품번호': r['product_no'],
                                 '상품명': r['product_name'],
                                 '사유': (r['detail'] or ''), '갱신': r['updated_at']}
                                for r in _frows])
                            st.dataframe(_fdf, use_container_width=True, hide_index=True)
                            _rr2.download_button(
                                "⬇️ 이 목록 CSV", _fdf.to_csv(index=False).encode('utf-8-sig'),
                                file_name=f"실패_{_rcode}_{_ag_tuser}.csv",
                                mime="text/csv", key="ag_q_csv")
                        else:
                            st.caption("사유 코드가 없는 과거 기록입니다 — 아래 '대기열 보기'에서 확인하세요.")
                        st.divider()

                    # 삭제·되돌리기는 모두 '등록 대상 사용자'(_ag_tuser) 기준이다.
                    # 라벨에 계정명을 박아둔다 — 어느 계정이 지워지는지 모르고 누르면
                    # 되돌릴 수 없다(대기열을 다시 담아야 한다).
                    # 정리 대상도 여기서 직접 고른다. 맨 위 드롭다운만 따라가면
                    # '담을 계정'과 달라져, 비어 있는 계정을 지우려다 실패로 오해한다.
                    _cl_opts = [t[0] for t in _ag_meta]
                    _cl_now = {u: _c24q.counts(u)['total'] for u in _cl_opts}
                    _cl_lbl = {u: f"{u} · {_disp_name(u)} ({_cl_now[u]}건)" for u in _cl_opts}
                    _cl_pick = st.selectbox(
                        "🧹 정리할 계정", [_cl_lbl[u] for u in _cl_opts],
                        index=_cl_opts.index(_ag_tuser) if _ag_tuser in _cl_opts else 0,
                        key="ag_q_clean_user")
                    _cl_user = next(u for u in _cl_opts if _cl_lbl[u] == _cl_pick)
                    _qc = _c24q.counts(_cl_user)      # 이후 버튼들은 이 계정 기준
                    _ag_tuser_clean = _cl_user
                    if not _qc['total']:
                        st.caption(f"'{_cl_user}' 대기열은 비어 있습니다 — 지울 것이 없습니다.")
                    _qb1, _qb2 = st.columns(2)
                    if _qb1.button(f"🔁 '{_cl_user}' 실패 {_qc['failed']}건 다시 대기로",
                                   key="ag_q_retry", disabled=not _qc['failed']):
                        _n = _c24q.requeue_failed(_cl_user)
                        st.success(f"{_n}건을 대기 상태로 되돌렸습니다."); st.rerun()
                    if _qb2.button(
                            f"🧹 '{_cl_user}' 처리완료분 비우기 "
                            f"({_qc['done'] + _qc['skipped']}건)",
                            key="ag_q_clean",
                            disabled=not (_qc['done'] or _qc['skipped']),
                            help="완료·중복스킵 건만 지웁니다. 대기·실패는 남습니다."):
                        _n = _c24q.clear(_cl_user, 'done') + _c24q.clear(_cl_user, 'skipped')
                        st.success(f"{_n}건 삭제했습니다."); st.rerun()

                    # 전체 삭제는 되돌릴 수 없어 확인 체크를 하나 둔다
                    _wipe_ok = st.checkbox(
                        f"🗑 '{_cl_user}' 대기열 **전체 {_qc['total']}건** 삭제를 확인합니다",
                        key="ag_q_wipe_ok", disabled=not _qc['total'])
                    if st.button(f"🗑 '{_cl_user}' 대기열 전체 삭제", key="ag_q_wipe",
                                 disabled=not (_qc['total'] and _wipe_ok)):
                        _n = _c24q.clear(_cl_user)
                        st.warning(f"'{_cl_user}' 대기열 {_n}건을 삭제했습니다."); st.rerun()

                    _qview = st.selectbox(f"'{_cl_user}' 대기열 보기",
                                          ["failed", "pending", "done", "skipped"],
                                          key="ag_q_view",
                                          format_func=lambda v: {
                                              'failed': '❌ 실패', 'pending': '⏳ 대기',
                                              'done': '✅ 완료', 'skipped': '⏭ 중복스킵'}[v])
                    _qrows = _c24q.list_rows(_cl_user, _qview, limit=300)
                    if _qrows:
                        st.dataframe(pd.DataFrame([
                            {'상품번호': r['product_no'], '상품명': r['product_name'][:40],
                             '분류': c24reg.reason_label(r.get('reason')) if r.get('reason') else '',
                             '사유': (r['detail'] or '')[:70], '갱신': r['updated_at']}
                            for r in _qrows]), use_container_width=True, hide_index=True)
                    else:
                        st.caption("해당 상태의 건이 없습니다.")

                if st.button("🔎 카페24 조회", key="ag_search"):
                    set_global_setting('cafe24_naver_margin', str(int(_ag_margin)))
                    with st.spinner("카페24 상품 조회 중..."):
                        if _ag_mode == "메인 진열":
                            # 진열 영역은 페이징이 없다 — 그 영역 전부를 한 번에 받는다.
                            _prods, _perr = cafe24_api.get_main_display_products(
                                _ag_creds, _ag_disp_no, save_tokens=_ag_save)
                            _tot = len(_prods or [])
                        else:
                            _prods, _perr = cafe24_api.search_products(
                                _ag_creds, _ag_q, limit=100, save_tokens=_ag_save,
                                category_no=_ag_cat_no)
                            _tot, _ = cafe24_api.count_products(
                                _ag_creds, save_tokens=_ag_save,
                                category_no=_ag_cat_no, keyword=_ag_q)
                    st.session_state['_ag_prods'] = [] if _perr else (_prods or [])
                    st.session_state['_ag_total'] = _tot
                    st.session_state['_ag_last_q'] = (_ag_q, _ag_cat_no)
                    if _perr:
                        st.error(f"조회 실패: {_perr}")
                _ag_list = st.session_state.get('_ag_prods') or []
                if _ag_list:
                    _tot_n = st.session_state.get('_ag_total')
                    st.caption(f"{len(_ag_list)}개 불러옴"
                               + (f" / 조건에 맞는 전체 {_tot_n}개" if _tot_n else "")
                               + f" — 체크 후 아래 버튼으로 '{_ag_tuser}' 스토어에 등록")

                    # ── 추가 로딩 — 카페24 API는 1회 100개가 상한이라 offset으로 이어 받는다
                    if _ag_mode != "메인 진열" and _tot_n and len(_ag_list) < _tot_n:
                        _ld1, _ld2 = st.columns(2)
                        _lq, _lc = st.session_state.get('_ag_last_q', ("", None))
                        if _ld1.button(f"⬇️ 다음 100개 ({len(_ag_list)}/{_tot_n})",
                                       key="ag_more"):
                            with st.spinner("추가 조회 중..."):
                                _more, _merr = cafe24_api.search_products(
                                    _ag_creds, _lq, limit=100, save_tokens=_ag_save,
                                    category_no=_lc, offset=len(_ag_list))
                            if _merr:
                                st.error(f"추가 조회 실패: {_merr}")
                            else:
                                st.session_state['_ag_prods'] = _ag_list + (_more or [])
                                st.rerun()
                        if _ld2.button(f"⏬ 전체 {_tot_n}개 한 번에 불러오기", key="ag_all_load"):
                            with st.spinner(f"전체 {_tot_n}개 조회 중... (100개씩 나눠 받습니다)"):
                                _allp, _aerr = cafe24_api.search_all_products(
                                    _ag_creds, _lq, category_no=_lc,
                                    save_tokens=_ag_save, max_total=int(_tot_n))
                            if _aerr:
                                st.error(f"전체 조회 실패: {_aerr}")
                            else:
                                st.session_state['_ag_prods'] = _allp or []
                                st.rerun()

                    # ── 표시 페이지네이션 — 불러온 건 전부 선택 가능해야 한다.
                    # 예전엔 _ag_list[:100]으로 잘라 그려서 101번째부터는 체크박스가
                    # 아예 없었다(더 불러와도 선택이 안 됐다). 다만 한 화면에 수백 개
                    # 체크박스를 그리면 Streamlit이 느려져 페이지로 나눈다.
                    _PAGE = 100
                    _npages = max(1, (len(_ag_list) + _PAGE - 1) // _PAGE)
                    _pg = 1
                    if _npages > 1:
                        _pg = st.number_input(
                            f"페이지 (1~{_npages}, 한 쪽 {_PAGE}개)",
                            min_value=1, max_value=_npages, step=1, value=1,
                            key="ag_page",
                            help="선택은 페이지를 넘겨도 유지됩니다. "
                                 "아래 등록 버튼은 전체 페이지의 선택을 모두 반영합니다.")
                    _start = (int(_pg) - 1) * _PAGE
                    _ag_show = _ag_list[_start:_start + _PAGE]

                    # 전체 선택 토글 — 변화 감지 시 개별 체크박스 일괄 설정(위젯 생성 전에 세팅)
                    _sc1, _sc2 = st.columns([1, 1])
                    _ag_all = _sc1.checkbox(f"✅ 이 페이지 전체 선택 ({len(_ag_show)}개)",
                                            key="ag_all_toggle")
                    if _ag_all != st.session_state.get('_ag_all_prev'):
                        for _p in _ag_show:
                            st.session_state[f"ag_ck_{_p['product_no']}"] = _ag_all
                        st.session_state['_ag_all_prev'] = _ag_all
                    if _npages > 1:
                        if _sc2.button(f"☑️ 불러온 {len(_ag_list)}개 모두 선택", key="ag_all_pages"):
                            for _p in _ag_list:
                                st.session_state[f"ag_ck_{_p['product_no']}"] = True
                            st.rerun()
                        if _sc2.button("◻️ 선택 모두 해제", key="ag_none_pages"):
                            for _p in _ag_list:
                                st.session_state[f"ag_ck_{_p['product_no']}"] = False
                            st.session_state['_ag_all_prev'] = False
                            st.rerun()

                    # 마진·배송비 설정을 바꾸면 자동 계산가가 달라진다. 그때는 손으로
                    # 고쳐 둔 값을 모두 버리고 새 자동가로 되돌린다 — 설정을 바꿨는데
                    # 옛 수정값이 남아 있으면 어느 것이 반영된 값인지 알 수 없다.
                    _px_sig = f"{_ag_margin}|{_ag_ship_in_price}|{_ag_price_mode}"
                    if st.session_state.get('_ag_px_sig') != _px_sig:
                        for _p in _ag_list:
                            st.session_state.pop(f"ag_px_{_p['product_no']}", None)
                        st.session_state['_ag_px_sig'] = _px_sig

                    st.caption("네이버 판매가는 마진 설정으로 자동 계산됩니다. "
                               "**오른쪽 칸에서 건별로 고칠 수 있습니다** — 고친 값 그대로 "
                               "등록됩니다. (마진·배송비 설정을 바꾸면 자동가로 되돌아갑니다)")

                    # 코스트코 번호·매장가 미리보기 — 카페24 자체상품코드(=코스트코 번호)로
                    # 가격DB(shared_products)를 찾아 매장가를 옆에 보여 준다. 등록 때
                    # 판매자상품코드에 들어갈 번호도 이것이다(없으면 register_one이
                    # 상품명 매칭을 시도한다). 여기서는 무거운 상품명 매칭은 하지 않는다.
                    _ag_px_db = {}
                    try:
                        for _s in (get_shared_products() or []):
                            _sno = str(_s.get('product_no') or '').strip()
                            if _sno and int(_s.get('store_price') or 0) > 0:
                                _ag_px_db[_sno] = _s
                    except Exception:
                        _ag_px_db = {}

                    def _ag_store(_p):
                        """(코스트코번호, 매장가 행 or None)"""
                        _cc = str(_p.get('custom_product_code') or '').strip()
                        return _cc, _ag_px_db.get(_cc) if _cc else None

                    # 매장가 기준으로 이 페이지 판매가 채우기 — 위젯을 그리기 전에 값을 넣는다.
                    #   가격DB에는 카톤/묶음 전체가가 단품가처럼 들어간 행이 있다(수십~수백배).
                    #   카페24 기준 자동가의 2배를 넘으면 그런 행으로 보고 건드리지 않는다.
                    _ag_st_rows = [(_p, _ag_store(_p)[1]) for _p in _ag_show]
                    _ag_st_n = sum(1 for _p, _s in _ag_st_rows if _s)
                    if _ag_st_n and st.button(
                            f"🏬 이 페이지 매장가 있는 {_ag_st_n}개 → 매장가 기준으로 판매가 채우기",
                            key="ag_px_from_store",
                            help="(매장가 + 택배비) × (1+마진%) ÷ 0.945 로 계산해 오른쪽 칸에 "
                                 "넣습니다. 카페24 기준 자동가의 2배를 넘는 건은 카톤가 "
                                 "의심으로 건너뜁니다. 넣은 뒤에도 칸에서 고칠 수 있습니다."):
                        _set, _skip = 0, 0
                        for _p, _s in _ag_st_rows:
                            if not _s:
                                continue
                            _base = c24reg.calc_sale_price(int(_p.get('price') or 0), _ag_margin,
                                                           _ag_ship_in_price, mode=_ag_price_mode)
                            _sv = c24reg.calc_sale_price(int(_s['store_price']), _ag_margin,
                                                         _ag_ship_in_price, mode='calc')
                            if _sv <= 0 or (_base > 0 and _sv > _base * 2):
                                _skip += 1
                                continue
                            st.session_state[f"ag_px_{_p['product_no']}"] = int(_sv)
                            _set += 1
                        st.success(f"매장가 기준으로 {_set}개 채움"
                                   + (f" · {_skip}개는 카톤가 의심으로 건너뜀" if _skip else ""))

                    # 현재 페이지만 체크박스를 그린다
                    for _p in _ag_show:
                        _pno = _p['product_no']; _pr = int(_p.get('price') or 0)
                        _npr = c24reg.calc_sale_price(_pr, _ag_margin, _ag_ship_in_price,
                                                     mode=_ag_price_mode)
                        _pxk = f"ag_px_{_pno}"
                        st.session_state.setdefault(_pxk, int(_npr))
                        _cc1, _cc2 = st.columns([5.5, 1.3])
                        _cc1.checkbox(
                            f"{str(_p.get('product_name', ''))[:42]} · 카페24 {fmt(_pr)}원 → 네이버",
                            key=f"ag_ck_{_pno}")
                        _ccode, _srow = _ag_store(_p)
                        _help = f"자동 계산가 {fmt(_npr)}원 — 고치면 이 값으로 등록됩니다."
                        if _srow:
                            _sp = int(_srow['store_price'])
                            _spx = c24reg.calc_sale_price(_sp, _ag_margin, _ag_ship_in_price,
                                                          mode='calc')
                            _sq = int(_srow.get('split_qty') or 1)
                            _cc1.caption(
                                f"　🏷 코스트코 {_ccode} · 🏬 매장가 **{fmt(_sp)}원**"
                                + (f" ({_sq}개 묶음)" if _sq > 1 else "")
                                + f" → 매장가 기준 {fmt(_spx)}원"
                                + (f" · 가격DB {str(_srow.get('store_updated_at') or '')[:10]}"
                                   if _srow.get('store_updated_at') else ""))
                            _help += f" 매장가 기준 계산가 {fmt(_spx)}원."
                        elif _ccode:
                            _cc1.caption(f"　🏷 코스트코 {_ccode} · 가격DB에 매장가 없음")
                        else:
                            _cc1.caption("　⚠️ 코스트코 번호 없음 — 등록 때 상품명 매칭을 "
                                         "시도하고, 못 찾으면 판매자상품코드는 비워 둡니다")
                        _cc2.number_input(
                            "네이버 판매가", min_value=0, step=10, key=_pxk,
                            label_visibility="collapsed", help=_help)

                    # 선택분은 '전체 목록'에서 모은다 — 다른 페이지 선택이 빠지면 안 된다
                    #   아직 안 그린 페이지는 수정값이 없으므로 자동 계산가를 쓴다.
                    _ag_sel, _ag_edited = [], 0
                    for _p in _ag_list:
                        if not st.session_state.get(f"ag_ck_{_p['product_no']}"):
                            continue
                        _auto = c24reg.calc_sale_price(int(_p.get('price') or 0),
                                                       _ag_margin, _ag_ship_in_price,
                                                       mode=_ag_price_mode)
                        _use = int(st.session_state.get(f"ag_px_{_p['product_no']}") or _auto)
                        if _use != int(_auto):
                            _ag_edited += 1
                        _ag_sel.append((_p, _use))
                    if _ag_edited:
                        st.info(f"✏️ 판매가를 손으로 고친 상품 **{_ag_edited}개**가 선택에 "
                                "들어 있습니다 — 고친 값으로 등록됩니다.")
                    if _npages > 1:
                        st.caption(f"페이지 {int(_pg)}/{_npages} 표시 중 · "
                                   f"전체 선택 {len(_ag_sel)}개")

                    # -- 고른 상품을 '대기열에 담기' --
                    # 여기엔 즉시 등록 버튼밖에 없어서, 목록을 눈으로 확인하고
                    # 고른 뒤 배치에 맡기는 경로가 끊겨 있었다. 즉시 등록은 건당
                    # 20~60초라 브라우저를 켜둬야 하고 수십 건이 한계다.
                    _eq_user = (_q_targets[0] if _q_targets else _ag_tuser)
                    _eqc1, _eqc2 = st.columns([2, 1])
                    _eq_pick = _eqc2.selectbox(
                        "담을 스토어", [t[0] for t in _ag_meta],
                        index=([t[0] for t in _ag_meta].index(_eq_user)
                               if _eq_user in [t[0] for t in _ag_meta] else 0),
                        format_func=lambda u: f"{u} · {_disp_name(u)}",
                        key="ag_sel_enq_user")
                    if _eqc1.button(
                            f"📥 선택 {len(_ag_sel)}개 → '{_eq_pick}' "
                            "대기열에 담기",
                            key="ag_sel_enq", disabled=not _ag_sel,
                            help="지금 등록하지 않고 대기열에만 넣습니다. 서버가 매시 "
                                 "30분에 회당 건수만큼 자동으로 등록합니다 — "
                                 "브라우저를 닫아도 됩니다."):
                        _eq_added, _eq_skip = _c24q.enqueue(
                            _eq_pick, [_p for _p, _px in _ag_sel])
                        st.success(f"'{_eq_pick}' 대기열 — 새로 담음 {_eq_added}건 / "
                                   f"이미 있음 {_eq_skip}건")
                        if _eq_pick not in (_q_targets or []):
                            st.warning(f"⚠️ '{_eq_pick}'는 배치 대상 목록에 "
                                       "없습니다 — 위 **배치 처리 대상**에 추가하고 "
                                       "**배치 설정 저장**을 눌러야 자동 등록됩니다.")
                        st.rerun()
                    st.caption("ℹ️ 대기열에 담으면 손으로 고친 판매가는 "
                               "반영되지 않습니다(등록 시점에 마진 설정으로 다시 "
                               "계산됩니다). 고친 값을 쓰려면 아래 즉시 등록을 쓰세요.")
                    if st.button(f"🚀 선택 {len(_ag_sel)}개 → '{_ag_tuser}' 스토어 등록", type="primary",
                                 key="ag_reg", disabled=not (_ag_sel and _ag_oc and _ag_os)):
                        _ag_rows = []; _agprog = st.progress(0.0)
                        _ag_prog = _agprog                  # 완료 후 정리용
                        _ag_live = st.empty()               # 진행 중 건별 결과 표시

                        def _ag_tick(_idx, _label, _status):
                            """건별 처리 결과를 진행 중에 바로 보여준다(마지막에 몰아 보지 않게)."""
                            _n_ok = sum(1 for _r in _ag_rows if str(_r.get('상태', '')).startswith('✅'))
                            _ag_live.markdown(
                                f"`{_idx}/{len(_ag_sel)}` {_status} **{_label[:34]}** "
                                f"— 누적 성공 {_n_ok} / 실패 {len(_ag_rows) - _n_ok}")

                        # 중복 등록 방지 — 대상 스토어의 기존 상품을 1회 조회해
                        # 판매자상품코드(코스트코 번호)와 상품명을 대조한다.
                        _ag_have_code, _ag_have_name = set(), set()
                        with st.spinner(f"'{_ag_tuser}' 스토어 기존 상품 확인 중..."):
                            _exist, _eerr = naver_api.get_product_list(_ag_tid, _ag_tsecret)
                        if _eerr:
                            st.warning(f"기존 상품 조회 실패 — 중복 검사 없이 진행합니다: {str(_eerr)[:80]}")
                        else:
                            for _e in (_exist or []):
                                _sc = str(_e.get('sellerManagementCode') or '').strip()
                                if _sc:
                                    _ag_have_code.add(_sc)
                                _nm2 = str(_e.get('productName') or '').strip()
                                if _nm2:
                                    _ag_have_name.add(_nm2)
                            st.caption(f"기존 상품 {len(_exist or [])}개 확인 — 중복은 건너뜁니다.")
                        # 판매자상품코드(코스트코 번호) 결정은 register_one이 한다.
                        # 상품명 매칭에 쓸 공용 코스트코 DB만 여기서 1회 읽어 넘긴다.
                        _ag_shared = get_shared_products() or []

                        _ag_opts = {
                            'detail_mode': _ag_detail_mode,
                            'top_img': _ag_top, 'bottom_img': _ag_bot,
                            'delivery': _ag_delivery,
                            'price_mode': _ag_price_mode,
                            'benefits': _ag_benefits,
                            'photo_ai': _ag_photo_ai,
                            'cert_exclude': _ag_cert_ex,
                            'gen_tags': True, 'opt_name': True,
                            'ai_key': _ag_ai, 'gemini_key': _ag_gai,
                            'ad_creds': _ad_creds,
                            'actor': USERNAME,   # 대행 집계용(등록 몫은 대상 사용자)
                        }
                        _ag_target = {'api_id': _ag_tid, 'api_secret': _ag_tsecret,
                                      'as_tel': _ag_tas}
                        for _i, (_p, _npr) in enumerate(_ag_sel):
                            _agprog.progress((_i + 1) / len(_ag_sel))
                            # 화면에서 고친 판매가를 그대로 실어 보낸다 — 안 넘기면
                            # register_one이 마진으로 다시 계산해 화면과 달라진다.
                            _res = c24reg.register_one(
                                _ag_creds, _ag_save,
                                {**_p, 'sale_price_override': int(_npr or 0)},
                                _ag_margin, _ag_target, _ag_opts,
                                have_code=_ag_have_code, have_name=_ag_have_name,
                                shared=_ag_shared, target_user=_ag_tuser)
                            _icon = {'ok': '✅', 'skip': '⏭'}.get(_res['status'], '❌')
                            _ag_rows.append({
                                '상품': _res['name'][:24], '코드': _res['code'],
                                '코드출처': _res['code_src'],
                                '카테고리': _res['category'][:20], '태그': _res['tags'],
                                '판매가': _res['price'],
                                '상태': f"{_icon} {_res['detail'][:120]}"})
                            _ag_tick(_i + 1, _res['name'], _icon)
                        _ag_prog.empty()
                        _ok = sum(1 for r in _ag_rows if str(r.get('상태', '')).startswith('✅'))
                        _fail_rows = [r for r in _ag_rows if not str(r.get('상태', '')).startswith('✅')]
                        _msg = (f"🛒 '{_ag_tuser}' 스토어 대행 등록 — "
                                f"성공 {_ok}건 / 실패 {len(_fail_rows)}건 (전체 {len(_ag_rows)}건)")
                        if not _fail_rows:
                            st.success(_msg)
                        elif _ok:
                            st.warning(_msg)
                        else:
                            st.error(_msg)
                        if _fail_rows:
                            with st.expander(f"❌ 실패 {len(_fail_rows)}건 — 사유 보기", expanded=True):
                                # 사유별로 묶어 원인 파악이 쉽도록 표시
                                _by_reason = {}
                                for _r in _fail_rows:
                                    _by_reason.setdefault(str(_r.get('상태', '')), []).append(
                                        str(_r.get('상품', '')))
                                for _reason, _names in sorted(
                                        _by_reason.items(), key=lambda kv: -len(kv[1])):
                                    st.markdown(f"**{_reason}** — {len(_names)}건")
                                    st.caption(" · ".join(_names[:20])
                                               + (f" 외 {len(_names) - 20}건" if len(_names) > 20 else ""))
                        st.dataframe(pd.DataFrame(_ag_rows), use_container_width=True, hide_index=True)

    # ── 🔗 카페24 ↔ 코스트코 매칭 & 동기화 ──────────────────────────
    st.divider()
    st.subheader("🔗 카페24 ↔ 코스트코 매칭 & 동기화")
    st.caption("카페24 전 상품에 코스트코 번호 매칭(자체상품코드) → 매입가 동기화 → 품절/판매종료 반영. "
               "상시 자동 반영은 스케줄 태스크(--task cafe24sync)로 설정하세요.")

    # ── ⏱ 자동 동기화 스케줄 (품절·매입가 상시 반영) ──
    with st.expander("⏱ 자동 동기화 스케줄 — 품절/판매종료·매입가 상시 반영", expanded=False):
        _sc_en = st.checkbox("자동 동기화 활성화", key="sc_en",
                             value=(get_global_setting('cafe24sync_enabled') == '1'))
        _sc_iv = st.number_input("실행 간격(시간)", min_value=1, max_value=24, step=1,
                                 value=int(get_global_setting('cafe24sync_interval_hours') or 3), key="sc_iv")
        st.caption(f"마지막 실행: {get_global_setting('cafe24sync_last_run') or '없음'} · "
                   "서버 크론이 매시간 확인하여 설정한 간격마다 자동 실행합니다.")
        if st.button("💾 스케줄 저장", key="sc_save"):
            set_global_setting('cafe24sync_enabled', '1' if _sc_en else '0')
            set_global_setting('cafe24sync_interval_hours', str(int(_sc_iv)))
            st.success(f"저장됨 — {'활성' if _sc_en else '비활성'} · {int(_sc_iv)}시간 간격")

    _sy_cf = {_k: (get_global_setting('cafe24_' + _k) or '') for _k in
              ('mall_id', 'client_id', 'client_secret', 'access_token', 'refresh_token', 'token_expires_at')}
    if not (_sy_cf['mall_id'] and _sy_cf['client_id'] and _sy_cf['access_token']):
        st.info("공용 카페24 자격증명이 없습니다. 설정 탭에서 카페24를 먼저 연결하세요.")
    else:
        import cafe24_api as _c24
        import costco_crawler as _cc
        _sy_creds = {'mall_id': _sy_cf['mall_id'], 'client_id': _sy_cf['client_id'],
                     'client_secret': _sy_cf['client_secret'], 'access_token': _sy_cf['access_token'],
                     'refresh_token': _sy_cf['refresh_token'], 'expires_at': _sy_cf['token_expires_at']}

        def _sy_save(t):
            for _k, _v in (('cafe24_access_token', t.get('access_token', '')),
                           ('cafe24_refresh_token', t.get('refresh_token', '')),
                           ('cafe24_token_expires_at', t.get('expires_at', ''))):
                set_global_setting(_k, _v)

        if st.button("📥 카페24 전체 불러오기 + 자동매칭", key="sy_load"):
            with st.spinner("카페24 전체 상품 조회 중..."):
                _prods, _e = _c24.get_all_products(_sy_creds, save_tokens=_sy_save, max_total=3000)
            if _e:
                st.error(f"조회 실패: {_e}")
            else:
                _shared = get_shared_products()
                _by_no = {str(s['product_no'] or '').strip(): s
                          for s in _shared if str(s['product_no'] or '').strip()}
                with st.spinner(f"{len(_prods or [])}개 자동 매칭 중..."):
                    _rows = []
                    for _p in (_prods or []):
                        _cur = str(_p.get('custom_product_code') or '').strip()
                        if _cur and _cur in _by_no:
                            _s = _by_no[_cur]
                            _no, _nm, _pr, _scv = _cur, str(_s['costco_name']), int(_s['unit_price'] or 0), 999
                        else:
                            _best, _bs = None, 0
                            for _s in _shared:
                                _sc = calc_match_score(_p['product_name'], _s['costco_name'])
                                if _sc > _bs:
                                    _bs, _best = _sc, _s
                            if _best and _bs >= 2:
                                _no, _nm, _pr, _scv = (str(_best['product_no'] or ''),
                                                       str(_best['costco_name']),
                                                       int(_best['unit_price'] or 0), _bs)
                            else:
                                _no, _nm, _pr, _scv = '', '', 0, 0
                        _rows.append({
                            'cafe24번호': _p['product_no'],
                            '카페24상품명': str(_p['product_name'])[:40],
                            '현재코드': _cur,
                            '코스트코번호': (_cur or _no),
                            '코스트코명': _nm[:30],
                            '원가': _pr,
                            '카페24매입가': int(_p.get('supply_price') or 0),
                            '점수': _scv,
                        })
                st.session_state['_sy_rows'] = _rows
                st.success(f"{len(_rows)}개 불러옴 · 자동매칭 "
                           f"{sum(1 for r in _rows if r['코스트코번호'])}건")

        _sy_rows = st.session_state.get('_sy_rows') or []
        if _sy_rows:
            _flt = st.radio("보기", ["전체", "미매칭만", "매칭만"], horizontal=True, key="sy_flt")
            if _flt == "미매칭만":
                _view = [r for r in _sy_rows if not r['코스트코번호']]
            elif _flt == "매칭만":
                _view = [r for r in _sy_rows if r['코스트코번호']]
            else:
                _view = _sy_rows
            st.caption(f"{len(_view)}행 · '코스트코번호' 열 직접 수정 가능(점수=이름유사도, 999=코드일치). "
                       "표에 보이는 행만 저장·동기화됩니다.")
            _edited = st.data_editor(
                pd.DataFrame(_view), use_container_width=True, hide_index=True, height=420,
                key="sy_editor",
                disabled=['cafe24번호', '카페24상품명', '현재코드', '코스트코명', '원가', '카페24매입가', '점수'])

            _o1, _o2 = st.columns(2)
            _do_price = _o1.checkbox("매입가를 코스트코 현재가로 동기화", value=True, key="sy_doprice")
            _do_stock = _o2.checkbox("품절/판매종료면 판매중지 처리", value=True, key="sy_dostock")

            if st.button("💾 매칭 저장 + 동기화 실행", type="primary", key="sy_run"):
                _res, _prog = [], st.progress(0.0)
                _tot = max(1, len(_edited))
                for _i, _r in _edited.reset_index(drop=True).iterrows():
                    _prog.progress((_i + 1) / _tot)
                    _no = str(_r['코스트코번호'] or '').strip()
                    _c24no = _r['cafe24번호']
                    if not _no:
                        continue
                    _msg = []
                    if _no != str(_r['현재코드'] or '').strip():
                        _ok, _er = _c24.update_custom_product_code(_sy_creds, _c24no, _no, save_tokens=_sy_save)
                        _msg.append('코드저장' if _ok else f'코드실패({str(_er)[:20]})')
                    if _do_price or _do_stock:
                        _cs = _cc.fetch_costco_status(_no)
                        if _cs['exists'] is False:
                            if _do_stock:
                                _ok, _er = _c24.update_selling_status(_sy_creds, _c24no, selling=False, save_tokens=_sy_save)
                                _msg.append('판매종료→중지' if _ok else f'중지실패({str(_er)[:20]})')
                        elif _cs['exists'] is True:
                            if _do_stock and _cs['available'] is False:
                                _ok, _er = _c24.update_selling_status(_sy_creds, _c24no, selling=False, save_tokens=_sy_save)
                                _msg.append('품절→중지' if _ok else f'중지실패({str(_er)[:20]})')
                            if _do_price and int(_cs['price'] or 0) > 0:
                                _ok, _er = _c24.update_supply_price(_sy_creds, _c24no, _cs['price'], save_tokens=_sy_save)
                                _msg.append(f"매입가={fmt(_cs['price'])}" if _ok else f'매입가실패({str(_er)[:20]})')
                        else:
                            _msg.append('상태확인불가(건너뜀)')
                    _res.append({'카페24': str(_r['카페24상품명'])[:24], '코스트코': _no,
                                 '결과': ' · '.join(_msg) or '변경없음'})
                st.session_state.pop('_sy_rows', None)   # 다음 조회 시 최신값 반영
                st.success(f"동기화 완료 — {len(_res)}건 처리 (다시 불러오면 최신 반영)")
                if _res:
                    st.dataframe(pd.DataFrame(_res), use_container_width=True, hide_index=True)

    # ── 🔢 등록된 네이버 상품에 코스트코 번호 입력 (판매자상품코드 소급) ──
    st.divider()
    st.subheader("🔢 등록된 네이버 상품에 코스트코 번호 입력")
    st.caption("카페24로 대행등록한 네이버 상품 중 판매자상품코드가 빈 것에, 카페24 자체상품코드"
               "(= 위 매칭에서 저장한 코스트코 번호)를 채워 넣습니다. 네이버에 이미 다른 코드가 "
               "있으면 건드리지 않고 '충돌'로만 보여 줍니다. 먼저 위 매칭 저장을 끝내세요.")
    _sc_cf = {_k: (get_global_setting('cafe24_' + _k) or '') for _k in
              ('mall_id', 'client_id', 'client_secret', 'access_token', 'refresh_token', 'token_expires_at')}
    if not (_sc_cf['mall_id'] and _sc_cf['client_id'] and _sc_cf['access_token']):
        st.info("공용 카페24 자격증명이 없습니다.")
        return
    if not HAS_NAVER_API:
        return
    import cafe24_register_service as _c24s
    _sc_creds = {'mall_id': _sc_cf['mall_id'], 'client_id': _sc_cf['client_id'],
                 'client_secret': _sc_cf['client_secret'], 'access_token': _sc_cf['access_token'],
                 'refresh_token': _sc_cf['refresh_token'], 'expires_at': _sc_cf['token_expires_at']}

    def _sc_save(t):
        for _k, _v in (('cafe24_access_token', t.get('access_token', '')),
                       ('cafe24_refresh_token', t.get('refresh_token', '')),
                       ('cafe24_token_expires_at', t.get('expires_at', ''))):
            set_global_setting(_k, _v)

    _sc_users = {}
    for u in get_all_users():
        _un = str(u.get('username') or '').strip()
        if not _un or u.get('is_admin') or u.get('status', 'active') != 'active':
            continue
        _us = get_all_settings(_un) or {}
        if str(_us.get('api_client_id') or '').strip() and str(_us.get('api_client_secret') or '').strip():
            _sc_users[f"{_un} · {u.get('display_name', '') or ''}"] = (_un, _us)
    if not _sc_users:
        st.info("커머스 API 키가 있는 사용자가 없습니다.")
        return
    _scc1, _scc2 = st.columns([2, 1])
    _sc_pick = _scc1.selectbox("대상 사용자", list(_sc_users), key="sc_user")
    _sc_lim = _scc2.number_input("이번에 입력할 최대 건수", min_value=1, max_value=500,
                                 value=100, step=10, key="sc_lim")
    _sc_un, _sc_us = _sc_users[_sc_pick]
    _sc_tid, _sc_tsec = _sc_us.get('api_client_id', ''), _sc_us.get('api_client_secret', '')

    if st.button("🔍 대상 확인 (미리보기 — 아직 입력 안 함)", key="sc_preview"):
        with st.spinner("네이버 상품목록·카페24 자체상품코드 조회 중..."):
            _rows, _err = _c24s.seller_code_targets(_sc_creds, _sc_save, _sc_un, _sc_tid, _sc_tsec)
        if _err:
            st.error(_err)
            st.session_state.pop('_sc_rows', None)
        else:
            st.session_state['_sc_rows'] = (_sc_un, _rows)

    _sc_state = st.session_state.get('_sc_rows')
    if _sc_state and _sc_state[0] == _sc_un:
        _rows = _sc_state[1]
        if not _rows:
            st.info("이 사용자의 카페24 등록 기록(네이버 번호 포함)이 없습니다.")
            return
        _lbl = {'ready': '✅ 입력 대상', 'same': '⏭ 이미 같음', 'conflict': '⚠️ 충돌(네이버에 다른 코드)',
                'no_code': '❔ 코스트코 번호 없음', 'gone': '🗑 네이버에 없음'}
        _cnt = {k: sum(1 for r in _rows if r['state'] == k) for k in _lbl}
        st.markdown(" · ".join(f"{_lbl[k]} **{_cnt[k]}**" for k in _lbl))
        if _cnt['no_code']:
            st.caption("❔ 코스트코 번호 없음 = 카페24 자체상품코드가 비었거나 형식이 아님 → "
                       "위 매칭에서 번호를 저장한 뒤 다시 확인하세요.")
        st.dataframe(pd.DataFrame([{
            '상태': _lbl[r['state']], '네이버번호': r['origin_no'], '카페24번호': r['cafe24_no'],
            '상품명': r['name'], '넣을 코스트코번호': r['costco_no'], '네이버 현재코드': r['remote'],
        } for r in sorted(_rows, key=lambda r: list(_lbl).index(r['state']))]),
            use_container_width=True, hide_index=True, height=360)
        if _cnt['ready'] and st.button(
                f"💾 입력 실행 ({min(_cnt['ready'], int(_sc_lim))}건)", type="primary", key="sc_run"):
            _pb = st.progress(0.0)
            _res = _c24s.push_seller_codes(
                _sc_tid, _sc_tsec, _rows, limit=int(_sc_lim),
                progress=lambda i, n: _pb.progress(i / max(1, n)))
            st.session_state.pop('_sc_rows', None)   # 다시 확인하면 최신 상태
            st.success(f"완료 — 입력 {_res['ok']}건 · 실패 {_res['failed']}건")
            for _m in _res['errors'][:20]:
                st.caption(f"❌ {_m}")
