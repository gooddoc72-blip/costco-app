"""💬 고객 문자 — 안내 문구를 저장하고, 판매자 PC에 설치하는 발송 프로그램을 내려받는 화면.

실행 파일은 GitHub Release(order-sms)에 둔다. 파일만 바꿔 올리면 되므로 사이트를 재시작하지 않는다.
"""
import streamlit as st

from notice_texts import KINDS, bad_fields, get_texts, preview, save_texts, text_bytes

DOWNLOAD_URL = "https://github.com/gooddoc72-blip/costco-app/releases/download/order-sms/OrderSMS.exe"
ANDROID_APP_URL = "https://github.com/capcom6/android-sms-gateway/releases/download/v1.80.1/app-release.apk"


def _render_texts(username):
    saved = get_texts(username)
    st.write("여기에 저장한 문구를 PC 문자 발송 프로그램이 가져다 씁니다. **비워 둔 종류는 발송되지 않습니다.**")
    texts, bad = {}, []
    for kind, (name, who, fields) in KINDS.items():
        with st.container(border=True):
            st.markdown(f"**{name}** · {who}")
            left, right = st.columns(2)
            text = left.text_area(name, value=saved[kind], height=130, key=f"notice_text_{kind}", label_visibility="collapsed")
            left.caption("넣을 수 있는 항목: " + " ".join(f"`{{{f}}}`" for f in fields))
            texts[kind] = text.strip()
            wrong = bad_fields(kind, text)
            if wrong:
                bad.append(name)
                right.error("쓸 수 없는 항목: " + ", ".join(f"{{{w}}}" for w in wrong))
            elif texts[kind]:
                shown = preview(text)
                n = text_bytes(shown)
                right.caption(f"고객에게 보이는 모습 (예시) · {n}바이트" + (" · 긴 문자" if n > 90 else ""))
                right.text(shown)
            else:
                right.caption("문구가 비어 있어 발송되지 않습니다.")
    if texts != saved:
        st.warning("아직 저장하지 않은 내용이 있습니다.")
    if st.button("💾 문구 저장", type="primary", key="notice_text_save", disabled=bool(bad)):
        save_texts(username, texts)
        st.session_state["_notice_text_saved"] = True
        st.rerun()
    if st.session_state.pop("_notice_text_saved", False):
        st.success("저장했습니다. PC 프로그램에서 주문을 새로 불러오면 이 문구로 나갑니다. 자동 발송에도 다음 확인 때부터 적용됩니다.")
    st.caption("할인이나 행사 내용은 넣지 마세요. 광고 문자가 됩니다. 홍보는 PC 프로그램의 **홍보 문자** 탭에서 동의한 고객에게만 보내세요.")


def render(USERNAME, IS_ADMIN, settings=None):
    st.header("💬 고객 문자")
    tab_text, tab_app = st.tabs(["✏️ 문구 저장", "⬇️ 발송 프로그램"])
    with tab_text:
        _render_texts(USERNAME)
    with tab_app:
        _render_app()


def _render_app():
    st.write("내 PC에 설치해 **내 휴대폰 번호로** 내 주문 고객에게 안내 문자를 보냅니다. "
             "건당 발송 요금은 없고, 가입한 휴대폰 요금제로 나갑니다.")
    st.link_button("⬇️ 프로그램 다운로드 (Windows, 약 29MB)", DOWNLOAD_URL, type="primary")
    st.caption("처음 실행할 때 'Windows의 PC 보호' 창이 뜨면 **추가 정보 → 실행**을 누르세요. "
               "이미 쓰고 있다면 프로그램을 닫고 새 파일로 바꾸면 됩니다. 저장한 문구와 설정은 그대로 남습니다.")

    st.subheader("보낼 수 있는 문자")
    st.markdown("""
| 문자 | 받는 고객 | 자동 발송 |
|---|---|---|
| 발송 안내 | 송장이 등록된 주문 | 등록이 확인되는 대로 |
| 발송지연 | 당일발송 주문이 그날 못 나갔을 때 | 정한 시각 (기본 20:00) |
| 미출고 | 일반배송 주문이 발송기한까지 못 나갔을 때 | 정한 시각 (기본 20:00) |
| 입고 지연 | '입고 지연'으로 표시한 주문 | 표시하고 5분 뒤 |
| 품절 | 직접 체크한 고객만 | 자동으로 보내지 않음 |
| 홍보 문자 | 엑셀 명단에서 광고 수신에 동의한 고객만 | 자동으로 보내지 않음 |
""")

    st.subheader("시작하기")
    st.markdown("""
1. 프로그램을 실행하고 **설정**에서 코코비즈 아이디로 로그인합니다.
2. 휴대폰을 연결합니다. PC와 폰은 **같은 Wi-Fi**에 있어야 합니다. (아래 연결 방법)
3. 이 화면의 **문구 저장**에 보낼 문구를 입력해 둡니다. 프로그램이 자동으로 가져갑니다.
4. **오늘 보낼 문자**에서 주문을 불러와 받는 고객, 배송 구분, 발송기한이 맞는지 확인합니다.
5. **고른 문자를 본인에게 시험 발송**으로 먼저 받아 본 뒤 발송합니다.
6. 모두 맞으면 **자동 발송**을 켭니다. 켠 뒤에는 확인 없이 나갑니다.
""")
    with st.expander("📱 안드로이드 연결 방법"):
        st.markdown(f"""
1. 폰 브라우저에서 [SMS Gateway 앱 받기]({ANDROID_APP_URL})를 눌러 받은 파일을 설치하고 문자 권한을 허용합니다. 출처를 알 수 없는 앱 설치를 묻으면 허용합니다.
2. 앱에서 **Local Server**를 켜고 시작 버튼을 누릅니다.
3. 폰을 PC와 같은 Wi-Fi에 연결합니다.
4. 프로그램의 **설정**에 앱에 표시된 **비밀번호**만 입력하고 **저장하고 연결 확인**을 누릅니다. **폰 주소는 비워 두면 자동으로 찾습니다.** 사용자 이름은 `sms` 그대로 둡니다.
5. 폰 설정에서 이 앱을 배터리 최적화 대상에서 제외합니다. 그대로 두면 화면이 꺼졌을 때 발송이 멈출 수 있습니다.

폰을 찾지 못하면 Local Server가 켜져 있는지, 같은 Wi-Fi인지 확인하세요. 그래도 안 되면 앱에 표시된 주소를 직접 입력합니다.
""")
    with st.expander("📱 아이폰 연결 방법"):
        st.markdown("""
1. 프로그램의 **설정**에서 **아이폰 연결 QR 보기**를 누릅니다. 방화벽 창이 뜨면 개인 네트워크를 허용합니다.
2. 아이폰 카메라로 QR을 찍어 엽니다.
3. PC에서 발송을 시작하면 폰에 보낼 문자가 나옵니다. 아이폰은 **건마다 보내기를 직접 눌러야** 합니다.
""")
    with st.expander("✉️ 한 명에게 한 건만 보내는 방법"):
        st.markdown("""
목록에 없는 사람에게 한 통만 보낼 때 씁니다. 엑셀은 필요 없습니다.

1. 프로그램의 **엑셀로 보내기** 탭이나 **발송 내역** 탭에서 **한 건 보내기**를 누릅니다.
2. 받는 번호와 내용을 입력하고 안드로이드나 아이폰을 고른 뒤 **보내기**를 누릅니다.
3. 확인 창에서 번호와 내용을 확인합니다. 보낸 문자는 **발송 내역**에 남습니다.

주문 고객의 발송·지연·품절 안내는 **오늘 보낼 문자**에서 보내세요. 한 건 보내기로 보내면 안내 기록이 남지 않아 자동 발송이 같은 안내를 또 보낼 수 있습니다.
""")
    with st.expander("📣 홍보 문자 보내는 방법"):
        st.markdown("""
할인·신상품·쿠폰 안내는 광고입니다. **광고 수신에 동의한 고객에게만** 보내세요. 쇼핑몰 주문서의 번호는 배송용이라 동의 없이 홍보에 쓰면 안 됩니다.

1. 고객이 무료로 수신을 거부할 수 있는 **080 번호**를 통신사 등에서 먼저 신청합니다. 없으면 발송되지 않습니다.
2. 프로그램의 **홍보 문자** 탭에서 **빈 명단 양식**을 저장해 고객을 적습니다. 수신동의 칸에 `예`라고 적힌 고객에게만 나갑니다.
3. **동의 고객 명단 열기**로 파일을 열고 상호명, 연락처, 080 번호, 홍보 내용을 입력합니다. (광고) 표시와 수신거부 안내는 자동으로 붙습니다.
4. **시험 발송**으로 확인한 뒤 **홍보 문자 발송**을 누릅니다. 밤 9시부터 아침 8시까지는 나가지 않습니다.
5. 080으로 거부한 번호는 탭의 **홍보 수신거부 번호**에 직접 옮겨 적고 저장합니다. 주문 안내는 계속 나갑니다.
""")
    st.warning("""
- 자동 발송은 PC, 프로그램, 폰이 모두 켜져 있을 때만 나갑니다.
- 문자 무제한 요금제도 하루 발송량 제한이 있을 수 있습니다. 많이 보내기 전에 통신사에 확인하세요.
- 고객에게 문자를 보내도 네이버의 발송지연 처리는 되지 않습니다. 판매자센터에서 따로 하세요.
""")
