"""🎨 상세페이지 AI 사용 권한 — 사용자별 오픈/숨김 (12/7).

상세페이지 기능(사진 등록 AI·기획안·디자인·연출사진·영상·리뉴얼·스튜디오·성과)은 관리자 공용
AI 키를 쓴다. 그래서 관리자는 늘 쓰고, 다른 사용자는 '사용 요청 → (관리자가 비용 확인) →
관리자가 오픈' 해야 쓴다. 카페24 메뉴(cafe24_menu_open)와 같은 방식으로 사용자 설정에 둔다.
사용한 AI 실비는 그대로 사용자별로 기록돼 포장 관리 › AI비로 잡힌다(db_ai_usage).
"""
from datetime import datetime

OPEN_KEY = 'ai_design_open'      # '1'이면 오픈
REQ_KEY = 'ai_design_req'        # 사용 요청 시각(빈값=요청 없음)


def is_open(username, is_admin=False):
    if is_admin:
        return True
    from db import get_setting
    try:
        return get_setting(username, OPEN_KEY) == '1'
    except Exception:
        return False


def status(username, is_admin=False):
    from db import get_setting
    try:
        req = get_setting(username, REQ_KEY) or ''
    except Exception:
        req = ''
    return {'open': is_open(username, is_admin), 'admin': bool(is_admin), 'requested_at': req}


def request(username):
    from db import set_setting
    at = datetime.now().strftime('%Y-%m-%d %H:%M')
    set_setting(username, REQ_KEY, at)
    return at


def set_open(username, on):
    from db import set_setting
    set_setting(username, OPEN_KEY, '1' if on else '0')
    if on:
        set_setting(username, REQ_KEY, '')     # 처리된 요청은 지운다
