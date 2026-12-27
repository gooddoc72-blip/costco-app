"""순위 자동 측정 예약 — 코코비즈 화면에서 정하고 크롬 확장이 받아 간다(12/27).

예전엔 예약 시각을 확장 아이콘 창에서만 정할 수 있었다. 이제 코코비즈 순위체크 화면에서
정하면 사용자 설정(rank_ext_schedule)에 저장되고, 확장이 30분마다·크롬을 켤 때·코코비즈
화면을 열 때 받아 가서 자기 예약(chrome.alarms)을 맞춘다.
확장은 맞춘 결과(다음 실행·마지막 자동 측정·확장 버전)를 rank_ext_status로 돌려준다 —
화면에서 '확장에 반영됐는지'를 볼 수 있게.

측정 자체는 여전히 사용자 PC의 크롬에서 한다(서버 수집은 네이버 IP 제한으로 중단).
"""
import json
import re
from datetime import datetime

SCHED_KEY = 'rank_ext_schedule'
STATUS_KEY = 'rank_ext_status'
DEFAULT = {'enabled': False, 'time': '09:00', 'max_page': 10, 'updated_at': ''}
_TIME = re.compile(r'^([01]\d|2[0-3]):[0-5]\d$')


def _now():
    return datetime.now().strftime('%Y-%m-%d %H:%M:%S')


def _load(username, key):
    from db import get_setting
    try:
        v = json.loads(get_setting(username, key) or '{}')
        return v if isinstance(v, dict) else {}
    except Exception:
        return {}


def get_schedule(username):
    """{enabled, time 'HH:MM', max_page, updated_at} — 저장 전이면 기본값(꺼짐)."""
    s = dict(DEFAULT)
    s.update({k: v for k, v in _load(username, SCHED_KEY).items() if k in DEFAULT})
    return s


def set_schedule(username, enabled, time, max_page):
    """검사 후 저장. 잘못된 값은 ValueError."""
    t = str(time or '').strip()
    if len(t) == 4 and t[1] == ':':
        t = '0' + t
    if not _TIME.match(t):
        raise ValueError('시각은 HH:MM 형식이어야 합니다 (예: 09:00)')
    try:
        mp = int(max_page)
    except (TypeError, ValueError):
        raise ValueError('확인할 페이지 수가 숫자가 아닙니다')
    if not 1 <= mp <= 20:
        raise ValueError('확인할 페이지 수는 1~20 사이입니다 (1페이지 = 40위)')
    from db import set_setting
    s = {'enabled': bool(enabled), 'time': t, 'max_page': mp, 'updated_at': _now()}
    set_setting(username, SCHED_KEY, json.dumps(s, ensure_ascii=False))
    return s


def record_status(username, info):
    """확장이 보낸 지금 상태를 남긴다. 받는 값만 골라 저장."""
    info = info or {}
    st = {
        'ext_version': str(info.get('ext_version') or '')[:20],
        'enabled': bool(info.get('enabled')),
        'time': str(info.get('time') or '')[:5],
        'max_page': int(info.get('max_page') or 0) if str(info.get('max_page') or '').isdigit() else 0,
        'next_run': str(info.get('next_run') or '')[:19],          # 'YYYY-MM-DD HH:MM'
        'last_run_date': str(info.get('last_run_date') or '')[:10],
        'applied_at': str(info.get('applied_at') or '')[:19],      # 확장이 반영한 서버 예약의 updated_at
        'reported_at': _now(),
    }
    from db import set_setting
    set_setting(username, STATUS_KEY, json.dumps(st, ensure_ascii=False))
    return st


def get_status(username):
    return _load(username, STATUS_KEY)


def describe(username):
    """화면 한 줄 요약용 — (level, 문장). level: ok | wait | warn | none."""
    s, st = get_schedule(username), get_status(username)
    if not st:
        return 'none', ('아직 확장프로그램이 예약을 받아 간 기록이 없습니다. 크롬에 최신 확장(0.21 이상)을 '
                        '설치하고 코코비즈에 로그인한 채로 두면 30분 안에 받아 갑니다.')
    seen = f"확장 v{st.get('ext_version') or '?'} · {str(st.get('reported_at') or '')[5:16]} 확인"
    if s.get('updated_at') and st.get('applied_at') != s.get('updated_at'):
        return 'wait', f"저장한 예약을 확장이 아직 받아 가지 않았습니다 (마지막 {seen}). 크롬이 켜져 있으면 30분 안에 반영됩니다."
    if not st.get('enabled'):
        return 'ok', f"자동 측정 꺼짐 — {seen}"
    nxt = str(st.get('next_run') or '')[5:16]
    last = st.get('last_run_date') or '-'
    return 'ok', f"확장에 반영됨 — 매일 {st.get('time')} · 다음 실행 {nxt or '-'} · 마지막 측정일 {last} ({seen})"
