"""🔎 상품별 발송조회 · 👤 주문 받는 분 찾기 (관리자) — 새 화면(/m/...)을 PC 화면 안에 바로 띄운다."""
import streamlit as st
import streamlit.components.v1 as components


def _embed(path: str, height: int = 1500):
    _sid = str(st.session_state.get('_sid') or '')
    url = path + (f"?sid={_sid}" if _sid else "")
    components.iframe(url, height=height, scrolling=True)
    st.caption(f"화면이 안 보이면 [새 창으로 열기]({url})")


def render(USERNAME, IS_ADMIN, settings=None):
    if not IS_ADMIN:
        st.error("관리자 전용 화면입니다.")
        return
    _embed("/m/dispatch-search")


def render_order_who(USERNAME, IS_ADMIN, settings=None):
    if not IS_ADMIN:
        st.error("관리자 전용 화면입니다.")
        return
    _embed("/m/order-who")
