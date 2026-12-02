"""🔎 상품별 발송조회 (관리자) — 코코비즈 메뉴에서 새 화면(/m/dispatch-search)을 여는 입구."""
import streamlit as st


def render(USERNAME, IS_ADMIN, settings=None):
    if not IS_ADMIN:
        st.error("관리자 전용 화면입니다.")
        return
    st.header("🔎 상품별 발송조회")
    st.caption("상품명이나 번호로 **누가 · 언제 · 몇 개** 보냈는지 전체 판매자에서 찾습니다.")
    _sid = str(st.session_state.get('_sid') or '')
    st.link_button("🔎 상품별 발송조회 열기",
                   "/m/dispatch-search" + (f"?sid={_sid}" if _sid else ""), type="primary")
