"""🛍 상품등록 — 채널별 탭(네이버 · 쿠팡 · 11번가 · G마켓·옥션 · 오늘의집).

채널 목록은 channels.py 한 곳에 있다(모바일 /m/register와 같다).
네이버 탭은 기존 네이버 등록 화면(naver_register_page) 그대로다.
나머지 채널은 연결 상태와 등록에 필요한 것을 보여 주고, 등록 기능이 생기면 그 탭에 붙인다.
"""
import streamlit as st

import channels
from pages_lib import naver_register_page


def _planned(c, connected):
    st.subheader(f"{c['icon']} {c['name']}")
    if c.get('note'):
        st.caption(c['note'])
    if connected:
        st.success("🔑 API 키 연결됨")
    else:
        st.info("🔑 API 키 미연결 — 계정과 키가 준비되면 설정에서 넣습니다")
    if c['register'] == 'ready':
        st.success("✅ 모바일 /m 상품등록 › 사진 등록에서 '🟠 쿠팡에도 등록'을 켜면 네이버와 함께 등록됩니다.")
        return
    st.warning("🛠 이 채널의 상품 등록은 준비 중입니다.")
    if c.get('needs'):
        st.markdown("**등록 기능에 필요한 것**\n" + "\n".join(f"- {n}" for n in c['needs']))


def render(USERNAME: str, IS_ADMIN: bool, settings: dict):
    # 🎨 상세페이지 기능(기획안·디자인·연출사진·에이전시·리뉴얼·성과)은 새 화면(/m)에만 있다 — PC에서도 브라우저로 연다
    #   관리자 공용 AI 키를 쓰는 기능이라 관리자 + 관리자가 오픈한 사용자에게만 보인다(12/7, ai_access).
    import ai_access
    if ai_access.is_open(USERNAME, IS_ADMIN):
        st.markdown(
            "🎨 **상세페이지 디자인** (새 화면, PC 브라우저에서도 됩니다) — "
            "[📷 사진 등록 + 기획안·디자인](/m/naver-register) · [🔁 리뉴얼](/m/renewal) · "
            "[🧪 스튜디오](/m/studio) · [📈 성과](/m/detail-perf)")
    stat = {x['key']: x for x in channels.status(settings)}
    labels = []
    for c in channels.CHANNELS:
        tag = '' if c['register'] == 'ready' else ' (준비 중)'
        labels.append(f"{c['icon']} {c['short']}{tag}")
    tabs = st.tabs(labels)
    for tab, c in zip(tabs, channels.CHANNELS):
        with tab:
            if c['key'] == 'naver':
                naver_register_page.render(USERNAME, IS_ADMIN, settings)
            else:
                _planned(c, stat[c['key']]['connected'])
