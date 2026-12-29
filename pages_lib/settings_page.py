"""⚙️ 설정 페이지 — app.py에서 분리된 첫 번째 멀티페이지 모듈."""
import streamlit as st
import pandas as pd

from db import (
    set_setting, change_password, get_user_db,
    get_global_setting, set_global_setting,
)
from utils import fmt
from pages_lib import guide_page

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


def _render_settings_content(USERNAME: str, _gs, IS_ADMIN: bool = False):
    # ── 엑셀 비밀번호 ─────────────────────────────────────
    st.subheader("🔓 엑셀 비밀번호")
    st.caption("네이버 스마트스토어에서 다운받은 엑셀 파일의 비밀번호를 저장하면 자동으로 해제됩니다.")
    current_pw = _gs('excel_password')
    new_pw = st.text_input("엑셀 비밀번호", value=current_pw, type="password", key="excel_pw_input")
    if st.button("비밀번호 저장", key="save_pw"):
        set_setting(USERNAME, 'excel_password', new_pw)
        st.success("✅ 엑셀 비밀번호 저장 완료!")

    # ── 네이버 커머스 API ──────────────────────────────────
    st.divider()
    st.subheader("🔗 네이버 커머스 API")
    st.caption("커머스API센터에서 발급받은 키를 입력하면 주문 자동 조회 + 발송 자동 처리가 가능합니다.")
    api_id_val = _gs('api_client_id')
    api_secret_val = _gs('api_client_secret')
    c1, c2 = st.columns(2)
    new_api_id = c1.text_input("애플리케이션 ID", value=api_id_val, key="api_id_input")
    new_api_secret = c2.text_input("애플리케이션 시크릿", value=api_secret_val, type="password", key="api_secret_input")
    new_channel_seller_id = st.text_input(
        "API 연동용 판매자ID (채널 API)",
        value=_gs('channel_seller_id'),
        placeholder="예: ncp_1o30xr_01  (스마트스토어 센터 > 외부서비스 연동 > API 관리)",
        key="channel_seller_id_input"
    )
    st.caption("상품 목록 전체 조회 시 사용됩니다. 스마트스토어 센터 → 외부서비스 연동 → API 관리에서 확인")
    if st.button("API 키 저장", key="save_api"):
        set_setting(USERNAME, 'api_client_id', new_api_id)
        set_setting(USERNAME, 'api_client_secret', new_api_secret)
        set_setting(USERNAME, 'channel_seller_id', new_channel_seller_id.strip())
        st.success("✅ API 키 저장 완료!")
        if HAS_NAVER_API and new_api_id and new_api_secret:
            with st.spinner("API 연결 테스트 중..."):
                token, err = naver_api.get_token(new_api_id, new_api_secret)
            if token:
                st.success("✅ API 연결 성공!")
            else:
                st.error(f"❌ API 연결 실패: {err}")
    if not HAS_NAVER_API:
        st.warning("naver_api.py 파일이 프로그램 폴더에 없습니다. 관리자에게 문의하세요.")

    # ── 네이버 상품 등록 기본값 ────────────────────────────
    st.divider()
    st.subheader("🛍 네이버 상품 등록 기본값")
    st.caption("제품 DB에서 '🛍등록' 버튼 클릭 시 자동 입력되는 기본값입니다.")
    _nc1, _nc2 = st.columns(2)
    _def_cat = _nc1.text_input("기본 카테고리 ID",
                                value=_gs('naver_default_category'),
                                placeholder="예: 50000803",
                                key="set_naver_cat")
    _def_as  = _nc2.text_input("A/S 전화번호",
                                value=_gs('naver_as_tel'),
                                placeholder="010-0000-0000",
                                key="set_naver_as")
    if st.button("상품 등록 기본값 저장", key="save_naver_reg_defaults"):
        set_setting(USERNAME, 'naver_default_category', _def_cat.strip())
        set_setting(USERNAME, 'naver_as_tel', _def_as.strip())
        st.success("✅ 저장 완료!")

    # ── 쿠팡 Wing API ─────────────────────────────────────
    st.divider()
    st.subheader("🛒 쿠팡 Wing Open API")
    st.caption("쿠팡 Wing에서 발급한 키를 입력하면 주문 자동 조회가 가능합니다.")

    cq_access = _gs('coupang_access_key')
    cq_secret = _gs('coupang_secret_key')
    cq_vendor = _gs('coupang_vendor_id')

    cq1, cq2 = st.columns(2)
    new_cq_access = cq1.text_input("Access Key",  value=cq_access, key="cq_access_in")
    new_cq_secret = cq2.text_input("Secret Key",  value=cq_secret, type="password", key="cq_secret_in")
    new_cq_vendor = st.text_input(
        "Vendor ID",
        value=cq_vendor,
        placeholder="예: A00012345  (Wing 대시보드 URL의 vendorId 값)",
        key="cq_vendor_in",
    )
    st.caption("발급 방법: wing.coupang.com → 개발자 센터 → Open API → Access Key 발급")
    st.info("📌 키 발급 화면의 **IP 주소** 칸에 코코비즈 서버 IP **15.164.36.30** 을 꼭 넣으세요. "
            "집·매장 PC IP를 넣으면 연결 오류(403)가 납니다.")

    if st.button("쿠팡 API 저장", key="save_coupang"):
        set_setting(USERNAME, 'coupang_access_key', new_cq_access.strip())
        set_setting(USERNAME, 'coupang_secret_key', new_cq_secret.strip())
        set_setting(USERNAME, 'coupang_vendor_id',  new_cq_vendor.strip())
        st.success("✅ 쿠팡 API 키 저장 완료!")
        if HAS_COUPANG_API and new_cq_access and new_cq_secret and new_cq_vendor:
            with st.spinner("API 연결 테스트 중..."):
                ok, msg = coupang_api.test_connection(
                    new_cq_access.strip(), new_cq_secret.strip(), new_cq_vendor.strip()
                )
            if ok:
                st.success(f"✅ {msg}")
            else:
                st.error(f"❌ {msg}")

    # ── 11번가 · G마켓/옥션 (주문 수집) ─────────────────────
    st.divider()
    st.subheader("🔴 11번가 · 🟩 G마켓/옥션 — 주문 수집")
    st.caption("키를 넣으면 📋 일일 주문 수집(/m/orders)에 11번가·G마켓·옥션 탭이 생깁니다. "
               "발송처리는 각 판매자센터에서 합니다.")
    e1, e2 = st.columns(2)
    _st11_key = e1.text_input("11번가 오픈API 키", value=_gs('st11_api_key'), type="password", key="st11_key_in")
    _st11_fee = e2.text_input("11번가 수수료율 % (정산 어림, 비우면 13)", value=_gs('st11_fee_rate'), key="st11_fee_in")
    st.caption("11번가 셀러오피스 › 오픈API 센터에서 발급. 호출 IP에 코코비즈 서버 IP 15.164.36.30을 넣으세요.")
    g1, g2 = st.columns(2)
    _esm_mid = g1.text_input("ESM 마스터 ID", value=_gs('esm_master_id'), key="esm_mid_in")
    _esm_key = g2.text_input("ESM Secret Key", value=_gs('esm_api_key'), type="password", key="esm_key_in")
    g3, g4 = st.columns(2)
    _esm_gid = g3.text_input("G마켓 판매자 ID (없으면 비움)", value=_gs('esm_gmarket_id'), key="esm_gid_in")
    _esm_aid = g4.text_input("옥션 판매자 ID (없으면 비움)", value=_gs('esm_auction_id'), key="esm_aid_in")
    st.caption("ESM API는 etapihelp@gmail.com 사용 신청 → 승인 후 Secret Key를 받습니다.")
    if st.button("11번가·G마켓 키 저장", key="save_market_keys"):
        for _k, _v in (('st11_api_key', _st11_key), ('st11_fee_rate', _st11_fee), ('esm_master_id', _esm_mid),
                       ('esm_api_key', _esm_key), ('esm_gmarket_id', _esm_gid), ('esm_auction_id', _esm_aid)):
            set_setting(USERNAME, _k, (_v or '').strip())
        st.success("✅ 저장했습니다. 📋 일일 주문 수집 화면에서 조회해 보세요.")

    # ── 카카오톡 알림 ─────────────────────────────────────
    st.divider()
    st.subheader("📱 카카오톡 알림")
    st.caption("장보기 목록을 카카오톡(나에게 보내기)으로 전송합니다.")

    kakao_api_key = _gs('kakao_api_key')
    kakao_secret = _gs('kakao_client_secret')
    kakao_token = _gs('kakao_access_token')
    kakao_refresh = _gs('kakao_refresh_token')

    new_kakao_api_key = st.text_input("REST API 키", value=kakao_api_key, key="kakao_api_key_input",
                                       help="카카오 개발자 콘솔 > 앱 > 플랫폼 키 > REST API 키")
    new_kakao_secret = st.text_input(
        "Client Secret (선택)", value=kakao_secret, key="kakao_client_secret_input",
        type="password",
        help="앱에 Client Secret이 '사용함'이면 입력하세요 (카카오 로그인 > 보안/고급). "
             "'사용 안 함'이면 비워두면 됩니다. 미입력+사용함이면 KOE010 오류 발생."
    )

    if st.button("REST API 키 저장", key="save_kakao_api_key"):
        set_setting(USERNAME, 'kakao_api_key', new_kakao_api_key.strip())
        set_setting(USERNAME, 'kakao_client_secret', new_kakao_secret.strip())
        st.success("✅ REST API 키 저장!")
        kakao_api_key = new_kakao_api_key.strip()
        kakao_secret = new_kakao_secret.strip()

    if kakao_api_key:
        # 인가 코드 발급 링크
        auth_url = f"https://kauth.kakao.com/oauth/authorize?client_id={kakao_api_key}&redirect_uri=http://localhost&response_type=code&scope=talk_message"
        st.markdown(f"**1단계:** [여기를 클릭하여 카카오 로그인]({auth_url}) → 동의 후 브라우저 주소창에서 `code=` 뒤의 값을 복사하세요.")
        st.caption("예: http://localhost?code=**abc123xyz** → `abc123xyz` 부분을 아래에 붙여넣기")

        auth_code = st.text_input("2단계: 인가 코드 붙여넣기", key="kakao_auth_code", placeholder="인가 코드를 여기에 붙여넣으세요")
        if st.button("🔑 토큰 발급받기", key="kakao_get_token"):
            if auth_code and HAS_NAVER_API:
                with st.spinner("토큰 발급 중..."):
                    access, refresh, err = naver_api.get_kakao_token_by_code(
                        kakao_api_key, auth_code, client_secret=kakao_secret)
                if access:
                    set_setting(USERNAME, 'kakao_access_token', access)
                    set_setting(USERNAME, 'kakao_refresh_token', refresh or '')
                    st.success(f"✅ 토큰 발급 성공! (길이: {len(access)}자)")
                    kakao_token = access
                    kakao_refresh = refresh or ''
                else:
                    st.error(f"❌ {err}")
            else:
                st.warning("인가 코드를 입력해주세요.")

    # 현재 토큰 상태 표시
    if kakao_token:
        st.info(f"✅ 액세스 토큰 설정됨 (길이: {len(kakao_token)}자)")
    else:
        st.warning("⚠️ 아직 토큰이 없습니다. 위의 과정을 진행해주세요.")

    if st.button("🔔 카카오톡 테스트 전송", key="test_kakao"):
        if kakao_token and HAS_NAVER_API:
            ok, err = naver_api.send_kakao(kakao_token, "✅ 코스트코핫딜 알림 테스트 성공!",
                                            rest_api_key=kakao_api_key, refresh_token=kakao_refresh,
                                            client_secret=kakao_secret)
            if ok:
                if err and "__TOKEN_REFRESHED__" in str(err):
                    parts = str(err).replace("__TOKEN_REFRESHED__", "").split("||")
                    set_setting(USERNAME, 'kakao_access_token', parts[0])
                    if len(parts) > 1:
                        set_setting(USERNAME, 'kakao_refresh_token', parts[1])
                    st.success("✅ 카카오톡 전송 성공! (토큰 자동 갱신됨)")
                else:
                    st.success("✅ 카카오톡 전송 성공!")
            else:
                st.error(f"❌ {err}")
        else:
            st.warning("토큰을 먼저 발급받아 주세요.")

    # ── 택배사 설정 ───────────────────────────────────────
    st.divider()
    st.subheader("🚛 택배사 설정")
    current_courier = _gs('default_courier') or 'CJGLS'
    courier_options = {"CJ대한통운": "CJGLS", "롯데택배": "HYUNDAI"}
    sel_courier = st.selectbox("기본 택배사", list(courier_options.keys()),
                                index=0 if current_courier == 'CJGLS' else 1)

    st.caption("CJ대한통운 API 접수 설정 (자동 송장 발급용)")
    cj_id = _gs('cj_api_id')
    cj_pw = _gs('cj_api_pw')
    cj_acc = _gs('cj_account_no')
    col1, col2, col3 = st.columns(3)
    new_cj_id = col1.text_input("CJ ID", value=cj_id)
    new_cj_pw = col2.text_input("CJ PW", value=cj_pw, type="password")
    new_cj_acc = col3.text_input("고객번호", value=cj_acc)

    if st.button("택배사 설정 저장", key="save_courier"):
        set_setting(USERNAME, 'default_courier', courier_options[sel_courier])
        set_setting(USERNAME, 'cj_api_id', new_cj_id)
        set_setting(USERNAME, 'cj_api_pw', new_cj_pw)
        set_setting(USERNAME, 'cj_account_no', new_cj_acc)
        st.success(f"✅ 택배사 설정 저장 완료! (기본: {sel_courier})")

    # ── 🤖 AI 설정 (Claude / Gemini) ───────────────────────────────
    st.divider()
    st.subheader("🤖 AI 설정 (Claude / Gemini)")
    st.caption("영수증 사진 판독 · 상품사진/가격표 판독 · 영수증 정산 AI 매칭 · 정산 브리핑에 사용합니다. "
               "**둘 중 하나만 있어도 동작**하며, Gemini 키가 있으면 Gemini를 우선 사용합니다(비용 약 1/5). "
               "**두 키를 모두 넣으면** 영수증은 Gemini 판독 → 금액·수량 자가검증 → "
               "실패한 사진만 Claude로 재판독합니다(권장).")
    _ai_c1, _ai_c2 = st.columns([3, 1])
    _new_ai_key = _ai_c1.text_input("Anthropic(Claude) API 키", value=_gs('anthropic_api_key'),
                                    type="password", key="ai_key_in",
                                    placeholder="sk-ant-...",
                                    help="발급: console.anthropic.com → API Keys")
    _ai_auto = _ai_c2.checkbox("정산수집 후 카톡 자동발송", key="ai_auto_in",
                               value=(_gs('ai_briefing_auto') == '1'),
                               help="자동화 주문수집·정산매칭 후 AI 브리핑을 카카오톡으로 발송")
    _new_gemini_key = st.text_input(
        "Gemini(Google) API 키", value=_gs('gemini_api_key'),
        type="password", key="gemini_key_in", placeholder="AIza...",
        help="발급: aistudio.google.com/apikey (무료 등급 있음). 사진 판독·AI 매칭에 우선 사용됩니다.")
    if st.button("AI 설정 저장", key="save_ai"):
        set_setting(USERNAME, 'anthropic_api_key', _new_ai_key.strip())
        set_setting(USERNAME, 'gemini_api_key', _new_gemini_key.strip())
        set_setting(USERNAME, 'ai_briefing_auto', '1' if _ai_auto else '0')
        st.success("✅ AI 설정 저장!")

    # ── 🛒 카페24 연동 (주문 수집 + 상품 가격 수정) ───────────
    st.divider()
    st.subheader("🛒 카페24 연동")
    st.caption("카페24 쇼핑몰의 주문을 수집하고 상품 가격을 수정합니다. "
               "[developers.cafe24.com](https://developers.cafe24.com)에서 앱 등록 후 "
               "Redirect URI `https://cocobiz.shop/`, 권한 `주문 읽기·상품 읽기/쓰기`로 설정하세요.")
    _cf1, _cf2, _cf3 = st.columns(3)
    _new_cf_mall = _cf1.text_input("쇼핑몰 ID", value=_gs('cafe24_mall_id'),
                                   key="cf_mall_in", placeholder="예: coco-busan",
                                   help="관리자주소 https://□□□.cafe24.com 의 □□□ 부분")
    _new_cf_cid = _cf2.text_input("Client ID", value=_gs('cafe24_client_id'),
                                  key="cf_cid_in")
    _new_cf_sec = _cf3.text_input("Client Secret", value=_gs('cafe24_client_secret'),
                                  type="password", key="cf_sec_in")
    if st.button("💾 카페24 키 저장", key="save_cafe24"):
        set_setting(USERNAME, 'cafe24_mall_id', _new_cf_mall.strip())
        set_setting(USERNAME, 'cafe24_client_id', _new_cf_cid.strip())
        set_setting(USERNAME, 'cafe24_client_secret', _new_cf_sec.strip())
        st.success("✅ 카페24 키 저장! 아래 '카페24 인증'을 진행하세요.")
        st.rerun()

    # 인증 상태 + 인증 버튼
    _cf_mall = _gs('cafe24_mall_id')
    _cf_cid = _gs('cafe24_client_id')
    _cf_tok = _gs('cafe24_access_token')
    if _cf_mall and _cf_cid:
        if _cf_tok:
            st.success("🔗 카페24 인증됨 — 주문 수집·가격 수정 사용 가능 "
                       "(토큰 만료 시 자동 갱신)")
            st.caption("스토어를 바꾸거나 인증이 풀리면 아래 버튼으로 재인증하세요.")
        try:
            import cafe24_api
            _sid = st.session_state.get('_sid') or USERNAME
            _auth_url = cafe24_api.get_authorize_url(_cf_mall, _cf_cid, _sid)
            st.link_button("🔗 카페24 인증하기" + (" (재인증)" if _cf_tok else ""),
                           _auth_url, use_container_width=False)
            st.caption("클릭 → 카페24 로그인·동의 → 자동으로 이 앱에 인증 코드가 등록됩니다.")
        except Exception as _ce:
            st.error(f"인증 URL 생성 실패: {_ce}")
    else:
        st.info("쇼핑몰 ID와 Client ID/Secret을 입력·저장하면 '카페24 인증' 버튼이 나타납니다.")

    # ── 순위 체크 수집 설정 (로그인 세션 + 프록시) ─────────
    st.divider()
    st.subheader("📈 순위 체크 수집 설정")
    st.caption("네이버가 2026년 쇼핑 검색 API를 폐지하고 비로그인 접근도 차단해, "
               "순위 체크는 로그인 세션으로 검색 페이지를 직접 읽습니다.")
    try:
        import naver_shop_crawler as _nsc
        _ok, _msg = _nsc.session_status()
        (st.success if _ok else st.warning)(
            f"{'✅' if _ok else '⚠️'} 네이버 로그인 세션: {_msg}")
        if not _ok:
            st.caption("로컬 PC에서 `naver_session_setup.py` 실행 → 생성된 "
                       "`data/naver_session.json` 을 서버 `/opt/costco-app/data/` 에 업로드")
    except Exception as _se:
        st.info(f"세션 상태 확인 불가: {_se}")

    if IS_ADMIN:
        _px_now = get_global_setting('naver_crawl_proxy') or ''
        _new_px = st.text_input(
            "프록시 주소 (전체 사용자 공용)", value=_px_now, key="crawl_proxy_in",
            placeholder="http://아이디:비밀번호@호스트:포트  (비우면 서버 IP로 직접 접속)")
        st.caption("네이버는 짧은 시간에 요청이 몰린 IP의 접속을 일시 제한합니다. "
                   "통신사 유동IP(주거용) 프록시를 권장하며, 데이터센터·VPN 대역은 차단될 수 있습니다.")
        if st.button("프록시 저장", key="save_crawl_proxy"):
            set_global_setting('naver_crawl_proxy', _new_px.strip())
            st.success("✅ 프록시 설정 저장 완료!")

        # ── 저빈도 순환 설정 ──────────────────────────────────
        #   전체 키워드를 한 번에 돌면 "짧은 시간 내 과다 요청 IP"로 차단된다.
        #   회차마다 일부만 돌고 며칠에 걸쳐 한 바퀴 돈다.
        st.markdown("**⏱ 수집 빈도 (IP 차단 회피)**")
        _rb1, _rb2, _rb3 = st.columns(3)
        _cur_batch = int(get_global_setting('naver_rank_batch') or 8)
        _cur_gmin = int(get_global_setting('naver_rank_gap_min') or 30)
        _cur_gmax = int(get_global_setting('naver_rank_gap_max') or 60)
        _new_batch = _rb1.number_input("회차당 키워드 수", min_value=1, max_value=100,
                                       value=_cur_batch, step=1, key="rank_batch_in")
        _new_gmin = _rb2.number_input("최소 간격(초)", min_value=5, max_value=600,
                                      value=_cur_gmin, step=5, key="rank_gmin_in")
        _new_gmax = _rb3.number_input("최대 간격(초)", min_value=5, max_value=900,
                                      value=_cur_gmax, step=5, key="rank_gmax_in")
        _cur_cursor = int(get_global_setting('naver_rank_cursor') or 0)
        st.caption(f"현재 진행 위치: {_cur_cursor + 1}번 키워드부터 · "
                   "차단이 감지되면 그 회차는 즉시 중단하고 위치를 유지합니다.")
        _sb1, _sb2 = st.columns([1, 3])
        if _sb1.button("빈도 저장", key="save_rank_freq"):
            set_global_setting('naver_rank_batch', str(int(_new_batch)))
            set_global_setting('naver_rank_gap_min', str(int(min(_new_gmin, _new_gmax))))
            set_global_setting('naver_rank_gap_max', str(int(max(_new_gmin, _new_gmax))))
            st.success("✅ 저장 완료!")
        if _sb2.button("↩ 진행 위치 처음으로", key="reset_rank_cursor"):
            set_global_setting('naver_rank_cursor', '0')
            st.success("✅ 다음 회차부터 1번 키워드로 시작합니다.")

    # ── 네이버 Open API ───────────────────────────────────
    st.divider()
    st.subheader("🔍 네이버 Open API (검색량·트렌드용)")
    st.caption("데이터랩 12개월 추이·성별/연령 조회에 사용됩니다. "
               "개발자센터(developers.naver.com) 키와 NAVER API HUB(ncloud.com) 키 모두 인식합니다. "
               "쇼핑 검색 API는 폐지돼 순위 체크에는 더 이상 쓰이지 않습니다.")
    _oc1, _oc2 = st.columns(2)
    _new_open_cid  = _oc1.text_input("Client ID",     value=_gs('naver_open_client_id'),  key="open_cid_in")
    _new_open_csec = _oc2.text_input("Client Secret", value=_gs('naver_open_client_secret'), type="password", key="open_csec_in")
    if st.button("Open API 저장", key="save_open_api"):
        set_setting(USERNAME, 'naver_open_client_id',     _new_open_cid)
        set_setting(USERNAME, 'naver_open_client_secret', _new_open_csec)
        st.success("✅ Open API 키 저장 완료!")

    # ── 네이버 검색광고 API (키워드 검색량·연관검색어용) ─────────
    st.divider()
    st.subheader("📊 네이버 검색광고 API (키워드 검색량·연관검색어용)")
    st.caption("searchad.naver.com(광고주센터) > 도구 > **API 사용 관리**에서 발급. "
               "월간 검색량·연관검색어 조회에 사용됩니다. Open API·커머스 API와 별개입니다.")
    _ac1, _ac2, _ac3 = st.columns(3)
    _new_ad_key  = _ac1.text_input("API_KEY (액세스라이선스)", value=_gs('naver_ad_api_key'), key="ad_key_in")
    _new_ad_sec  = _ac2.text_input("SECRET_KEY (비밀키)", value=_gs('naver_ad_secret'), type="password", key="ad_sec_in")
    _new_ad_cust = _ac3.text_input("고객 ID (CUSTOMER_ID)", value=_gs('naver_ad_customer_id'), key="ad_cust_in")
    if st.button("검색광고 API 저장", key="save_ad_api"):
        set_setting(USERNAME, 'naver_ad_api_key',     _new_ad_key.strip())
        set_setting(USERNAME, 'naver_ad_secret',      _new_ad_sec.strip())
        set_setting(USERNAME, 'naver_ad_customer_id', _new_ad_cust.strip())
        st.success("✅ 검색광고 API 키 저장 완료!")

    # ── 고정 비용 ─────────────────────────────────────────
    st.divider()
    st.subheader("📦 고정 비용")
    c1, c2, c3 = st.columns(3)
    # 택배비·박스비는 관리자가 사용자별로 정한다 (관리자 페이지 > 사용자 목록).
    #   단가 협상 결과라 사용자가 임의로 바꾸면 정산·수익이 실제와 어긋난다.
    new_ship = c1.number_input("택배비 (원)", value=int(_gs('shipping_cost') or 2000), step=100,
                               disabled=not IS_ADMIN,
                               help=None if IS_ADMIN else "관리자가 설정합니다. 변경이 필요하면 관리자에게 문의하세요.")
    new_box = c2.number_input("박스비 (원)", value=int(_gs('box_cost') or 300), step=50,
                              disabled=not IS_ADMIN,
                              help=None if IS_ADMIN else "관리자가 설정합니다. 변경이 필요하면 관리자에게 문의하세요.")
    new_naver_ship_fee_rate = c3.number_input(
        "네이버 배송비 수수료율 (%)",
        value=float(_gs('naver_ship_fee_commission_rate') or 4.0),
        min_value=0.0, max_value=20.0, step=0.1,
        help="네이버가 고객결제 배송비에 부과하는 수수료율 (보통 3~5%). "
             "실정산 배송비 = 고객결제 배송비 × (1 - 수수료율) 로 수익계산에 반영"
    )
    if not IS_ADMIN:
        st.caption("🔒 택배비·박스비는 **관리자가 설정**합니다. 변경이 필요하면 관리자에게 문의하세요.")
    if st.button("비용 저장", key="save_cost"):
        if IS_ADMIN:
            set_setting(USERNAME, 'shipping_cost', new_ship)
            set_setting(USERNAME, 'box_cost', new_box)
        set_setting(USERNAME, 'naver_ship_fee_commission_rate', new_naver_ship_fee_rate)
        st.success(
            (f"✅ 택배비 {fmt(new_ship)}원, 박스비 {fmt(new_box)}원, "
             f"배송비 수수료율 {new_naver_ship_fee_rate}% 저장") if IS_ADMIN
            else f"✅ 배송비 수수료율 {new_naver_ship_fee_rate}% 저장 (택배비·박스비는 관리자 설정)"
        )

    # ── 주문 마감시각 ─────────────────────────────────────
    st.divider()
    st.subheader("⏰ 주문 마감시각")
    st.caption("이 시각까지 들어온 주문만 그날 장보기·수집 대상입니다. "
               "마감 이후 주문은 다음날 수집분에 포함됩니다. (0 = 마감 없음, 전부 수집)")
    _cut_cur = str(_gs('order_cutoff_hour') or '').strip()
    try:
        _cut_val = int(float(_cut_cur)) if _cut_cur else 12
    except Exception:
        _cut_val = 12
    _cc1, _cc2 = st.columns([1, 2])
    _new_cut = _cc1.number_input("마감 시각 (시)", value=max(0, min(23, _cut_val)),
                                 min_value=0, max_value=23, step=1, key="order_cutoff_in")
    _cc2.write("")
    _cc2.write(f"현재: **{'마감 없음' if _new_cut == 0 else f'{int(_new_cut):02d}:00 마감'}**")
    if st.button("마감시각 저장", key="save_order_cutoff"):
        set_setting(USERNAME, 'order_cutoff_hour', int(_new_cut))
        st.success("✅ 마감 없음 (모든 주문 수집)" if _new_cut == 0
                   else f"✅ 주문 마감시각 {int(_new_cut):02d}:00 저장")

    # ── 가격 자동 조정 ────────────────────────────────────
    st.divider()
    st.subheader("💰 가격 자동 조정")
    st.caption("적자 상품 감지 시 스마트스토어 판매가를 자동으로 조정합니다.")
    c1, c2 = st.columns(2)
    new_margin = c1.number_input("목표 마진율 (%)", value=int(_gs('target_margin') or 10),
                                  min_value=1, max_value=50, step=1)
    new_max_inc = c2.number_input("최대 인상폭 (%)", value=int(_gs('max_increase_pct') or 20),
                                   min_value=5, max_value=50, step=5)
    st.caption(
        f"예시: 원가 10,000원 + 택배비 {fmt(new_ship)}원 + 박스비 {fmt(new_box)}원 → "
        f"최소 판매가 약 {fmt(int((10000+new_ship+new_box) * (1+new_margin/100) / 0.945 / 100) * 100)}원"
    )
    if st.button("마진 설정 저장", key="save_margin"):
        set_setting(USERNAME, 'target_margin', new_margin)
        set_setting(USERNAME, 'max_increase_pct', new_max_inc)
        st.success(f"✅ 목표 마진 {new_margin}%, 최대 인상폭 {new_max_inc}% 저장")

    # ── 가격 변경 이력 ────────────────────────────────────
    conn = get_user_db(USERNAME)
    history = conn.execute("SELECT * FROM price_history ORDER BY created_at DESC LIMIT 20").fetchall()
    conn.close()
    if history:
        st.divider()
        st.subheader("📋 가격 변경 이력")
        hdf = pd.DataFrame([dict(h) for h in history])[
            ['created_at', 'product_name', 'old_price', 'new_price',
             'cost_price', 'reason', 'status']
        ]
        hdf.columns = ['일시', '상품명', '변경전', '변경후', '원가', '사유', '상태']
        st.dataframe(hdf, use_container_width=True, hide_index=True)

    # ── 비밀번호 변경 ─────────────────────────────────────
    st.divider()
    st.subheader("🔑 비밀번호 변경")
    new_login_pw = st.text_input("새 로그인 비밀번호", type="password", key="new_login_pw")
    new_login_pw2 = st.text_input("비밀번호 확인", type="password", key="new_login_pw2")
    if st.button("비밀번호 변경", key="change_pw"):
        if new_login_pw and new_login_pw == new_login_pw2:
            change_password(USERNAME, new_login_pw)
            st.success("✅ 비밀번호 변경 완료!")
        elif new_login_pw != new_login_pw2:
            st.error("비밀번호가 일치하지 않습니다.")


def render(USERNAME: str, _gs, IS_ADMIN: bool = False):
    st.header("⚙️ 설정")
    _tab_settings, _tab_guide = st.tabs(["⚙️ 설정", "📖 설정 가이드"])
    with _tab_settings:
        _render_settings_content(USERNAME, _gs, IS_ADMIN)
    with _tab_guide:
        guide_page.render(USERNAME)
