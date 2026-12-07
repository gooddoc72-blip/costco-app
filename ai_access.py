"""AI 기능 사용 권한 — 사용자별 오픈/숨김 (12/7). 두 가지를 따로 연다.

  photo  : 📷 사진으로 상품등록 (PC 상품등록 › 네이버의 '제품사진 + 가격사진 신상품 등록',
           /m/naver-register 사진 판독·등록)
  design : 🎨 상세페이지 제작 (기획안·디자인·연출사진·영상·리뉴얼·스튜디오·성과)

둘 다 관리자 공용 AI 키를 쓴다. 관리자는 늘 쓰고, 다른 사용자는 '사용 요청 → (관리자가 입금 확인)
→ 관리자가 오픈' 해야 쓴다. 카페24 메뉴(cafe24_menu_open)와 같은 방식으로 사용자 설정에 둔다.
사용한 AI 실비는 사용자별로 기록돼 포장 관리 › AI비로 잡힌다(db_ai_usage).
"""
from datetime import datetime

KINDS = {
    'photo': {'open': 'photo_reg_open', 'req': 'photo_reg_req', 'label': '📷 사진으로 상품등록'},
    'design': {'open': 'ai_design_open', 'req': 'ai_design_req', 'label': '🎨 상세페이지 제작'},
}


def _k(kind):
    if kind not in KINDS:
        raise ValueError(f'알 수 없는 권한: {kind}')
    return KINDS[kind]


def is_open(username, is_admin=False, kind='design'):
    if is_admin:
        return True
    from db import get_setting
    try:
        return get_setting(username, _k(kind)['open']) == '1'
    except Exception:
        return False


def kind_status(username, is_admin=False, kind='design'):
    from db import get_setting
    try:
        req = get_setting(username, _k(kind)['req']) or ''
    except Exception:
        req = ''
    return {'open': is_open(username, is_admin, kind), 'requested_at': req}


def status(username, is_admin=False):
    """{admin, photo: {open, requested_at}, design: {...}}"""
    return {'admin': bool(is_admin), **{k: kind_status(username, is_admin, k) for k in KINDS}}


def request(username, kind='design'):
    from db import set_setting
    at = datetime.now().strftime('%Y-%m-%d %H:%M')
    set_setting(username, _k(kind)['req'], at)
    return at


def set_open(username, on, kind='design'):
    from db import set_setting
    set_setting(username, _k(kind)['open'], '1' if on else '0')
    if on:
        set_setting(username, _k(kind)['req'], '')     # 처리된 요청은 지운다
