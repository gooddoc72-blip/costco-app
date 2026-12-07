"""AI 서비스 — Claude API 연동 (정산 브리핑 등).

anthropic SDK 없이 HTTPS 직접 호출 (서버 의존성 최소화).
API 키는 사용자 설정 'anthropic_api_key' (설정 탭 > AI 설정).
"""
import os
import json
import time
import base64
import requests
from datetime import datetime, timedelta

ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
DEFAULT_MODEL = "claude-haiku-4-5-20251001"   # 저비용 — 브리핑 1회 ≈ 1원 미만
VISION_MODEL = "claude-sonnet-5"               # 사진 판독(가격표 등)은 정확도 우선


# ── 사용량 귀속·기록·한도 ──────────────────────────────────────────
#   AI 키는 전 사용자 공용(관리자 전역키)이라 키로는 누가 썼는지 알 수 없다.
#   그래서 '지금 누구를 위해 도는 중인지'를 여기 들고 있는다.
#     · 앱: app.py가 로그인 직후 1회 세팅 (Streamlit은 세션별 스레드 → 서로 안 섞인다)
#     · 크론: auto_task가 태스크마다 대상 사용자로 세팅
#   세팅되지 않은 경로는 ''로 남아 '(미귀속)'으로 집계된다 — 막지는 않는다.
import threading as _threading

_CUR = _threading.local()


def set_current_user(username):
    """이후 이 스레드에서 나가는 AI 호출을 이 사용자 몫으로 기록한다."""
    _CUR.username = str(username or '')


def current_user():
    return getattr(_CUR, 'username', '') or ''


def _usage_gate(feature=''):
    """월 한도 초과면 사유 문자열, 통과면 None. db 모듈이 없으면 통과.
    feature 'detail*'(상세페이지 제작)은 별도 한도로 본다(12/7)."""
    try:
        import db_ai_usage
        return db_ai_usage.block_reason(current_user(), feature)
    except Exception:
        return None


def _track(provider, model, feature, *, in_tokens=0, out_tokens=0,
           cache_read=0, cache_write=0):
    """사용량 1건 기록. 기록 실패가 기능을 막아서는 안 되므로 전면 guard."""
    try:
        import db_ai_usage
        db_ai_usage.log_usage(current_user(), provider, model, feature=feature,
                              in_tokens=in_tokens, out_tokens=out_tokens,
                              cache_read=cache_read, cache_write=cache_write)
    except Exception:
        pass


def _track_claude(model, feature, body_json):
    """Claude 응답 JSON의 usage를 그대로 기록 — 추정이 아니라 실제 과금 토큰."""
    _u = (body_json or {}).get("usage") or {}
    _track('claude', model, feature,
           in_tokens=_u.get("input_tokens") or 0,
           out_tokens=_u.get("output_tokens") or 0,
           cache_read=_u.get("cache_read_input_tokens") or 0,
           cache_write=_u.get("cache_creation_input_tokens") or 0)


def _track_gemini(model, feature, body_json):
    """Gemini usageMetadata. 사고 토큰(thoughtsTokenCount)도 출력으로 과금된다."""
    _u = (body_json or {}).get("usageMetadata") or {}
    _track('gemini', model, feature,
           in_tokens=_u.get("promptTokenCount") or 0,
           out_tokens=(int(_u.get("candidatesTokenCount") or 0)
                       + int(_u.get("thoughtsTokenCount") or 0)))


def _claude_post(api_key, body, feature, timeout):
    """Claude 호출 1회 + **잘림 자동 복구**. 반환: (text, error).

    왜: 응답이 max_tokens에 걸려 잘리면 JSON 중괄호가 안 닫혀 파싱이 실패한다
    (가격표 판독의 30%가 한 번에 못 읽고 다른 모델을 또 부르던 주원인).
    Gemini 쪽에는 이미 같은 복구가 있는데(_gemini_post) Claude에만 없었다.
    → stop_reason이 'max_tokens'면 예산을 키워 한 번만 다시 부른다.
    재시도분도 과금되지만 실패해서 다른 모델을 또 부르는 것보다 싸다.
    """
    _headers = {"x-api-key": str(api_key).strip(),
                "anthropic-version": "2023-06-01",
                "content-type": "application/json"}

    def _once(_b):
        r = requests.post(ANTHROPIC_URL, headers=_headers, json=_b, timeout=timeout)
        if r.status_code != 200:
            try:
                _e = r.json().get("error", {}).get("message") or r.text[:200]
            except Exception:
                _e = r.text[:200]
            return None, f"[{r.status_code}] {_e}", None
        _j = r.json()
        _track_claude(_b.get("model"), feature, _j)
        _txt = "".join(b.get("text", "") for b in (_j.get("content") or [])
                       if b.get("type") == "text")
        return _txt.strip(), None, str(_j.get("stop_reason") or "")

    _text, _err, _stop = _once(body)
    if _err:
        return None, _err
    if _stop == "max_tokens":
        _cur = int(body.get("max_tokens") or 0)
        _b2 = dict(body)
        _b2["max_tokens"] = min(8192, max(_cur * 4, _cur + 1024))
        _t2, _e2, _s2 = _once(_b2)
        if not _e2 and _t2:
            if _s2 == "max_tokens":          # 두 배로도 모자라면 알려준다(조용한 절단 금지)
                return _t2, None
            return _t2, None
        if not _text:
            return None, _e2 or "빈 응답(출력 한도 초과)"
    return (_text or None), (None if _text else "빈 응답")


def claude_complete(api_key: str, system: str, user_msg: str,
                    max_tokens: int = 1200, model: str = DEFAULT_MODEL,
                    thinking: dict = None, feature: str = ''):
    """Claude 메시지 1회 호출. 반환: (text, error).
    thinking: {"type":"disabled"} 등 전달 시 요청에 포함 (단순작업은 사고 끄면 잘림 방지).
    feature: 사용량 집계용 용도 표시('category'·'name'·'desc'·'brief' 등)."""
    if not api_key:
        return None, "Anthropic API 키 미설정 (설정 탭 > 🤖 AI 설정)"
    _blocked = _usage_gate(feature)
    if _blocked:
        return None, _blocked
    try:
        _body = {
            "model": model,
            "max_tokens": max_tokens,
            "system": system,
            "messages": [{"role": "user", "content": user_msg}],
        }
        if thinking is not None:
            _body["thinking"] = thinking
        return _claude_post(api_key, _body, feature, 60)
    except Exception as e:
        return None, str(e)


# ── Gemini (Google) ────────────────────────────────────────
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
# ⚠️ 버전을 박으면 구글이 그 모델을 '신규 사용자에게만' 닫을 때 **새로 키를 발급한
#    사용자만** 404가 난다(2026-09 실측: gemini-2.5-flash가 그렇게 막혔고, 기존 키인
#    oxo·baremi542는 계속 됐다). 그래서 별칭을 기본으로 쓴다.
# 11/23 비용: 사진·글 기본은 3.1 Flash Lite(3.8 Flash의 약 1/6 단가). 정확도가 중요한
#  영수증·가격표·라벨은 Lite 결과가 검산/이상값 검사를 못 넘길 때만 GEMINI_VISION_MODEL(3.8)로
#  다시 읽는다. Lite가 막히면(404/429) _gemini_post가 예비 모델(3.8 …)로 넘어간다.
GEMINI_MODEL = "gemini-3.1-flash-lite"
# 참고: 'gemini-flash-latest' 별칭은 새 키(cocobiz)에서 404/429가 대부분이었다 → 예비 뒤쪽.
#: 글만 다루는 가벼운 일(키워드·상품명·태그 등 ai_complete) — 3.8 Flash보다 약 1/6 단가
#  (입력 $0.25 / 출력 $1.5 per 1M, SNS 자동화 단가표 기준). 막히면 아래 예비 모델로 넘어간다.
GEMINI_TEXT_MODEL = "gemini-3.1-flash-lite"
#: 모델이 막혔을 때(404/모델 없음) 순서대로 다시 시도할 후보.
#  2.5-flash를 3.7보다 앞에 둔다 — 2026-10-13 실측: 3.7-flash는 과부하로 응답에
#  176초가 걸리거나 시간초과였고(사진 한 장에 3분), 2.5-flash는 2~10초였다. 새 키에서
#  2.5가 404여도 0.3초 만에 떨어져 3.7로 넘어가므로 손해가 없다.
# 2026-11-23: 새 키는 2.5-flash가 404("no longer available to new users … use
#  gemini-3.8-flash")라 3.8을 앞에 둔다. 옛 키는 2.5가 여전히 되므로 뒤에 남긴다.
GEMINI_FALLBACK_MODELS = ("gemini-3.8-flash", "gemini-flash-latest", "gemini-2.5-flash")
#: 후보 모델(2번째부터)에 주는 대기 상한(초). 과부하 모델은 끊지 않고 몇 분씩 끈다.
GEMINI_FALLBACK_TIMEOUT = 60
# 영수증처럼 깨알글씨·부호(-T)·검산이 필요한 판독은 flash가 자주 틀린다.
# → pro로 먼저 읽고 실패 시 flash로 폴백. (pro는 느리고 비싸지만 여전히 Claude보다 저렴)
# ⚠️ 'gemini-2.5-pro'는 신규 사용자에게 404다. 버전이 바뀌어도 안 깨지도록 별칭을 쓴다.
#    (flash도 같은 이유로 별칭으로 되돌렸다 — 'gemini-flash-latest' 400은 옛 이야기이고
#     2026-09 실측에서 thinkingBudget=0을 포함해도 200이다)
# 11/23: pro-latest는 새 키에서 404/429로 헛호출만 했고 비싸다 → 두 번째 시도는 3.8 Flash.
GEMINI_VISION_MODEL = "gemini-3.8-flash"
#: pro 판독의 사고(thinking) 토큰 상한 — 사고 토큰도 출력 단가로 과금된다(11/23 비용 점검).
GEMINI_THINK_BUDGET = 3000


#: 이 키로는 못 쓰는 모델 — {(키 끝 6자, 모델): 다시 시도할 시각}. 프로세스 안 캐시.
#  무료 키는 pro 한도가 0이라(429 'limit: 0') 부를 때마다 실패한다. 한 번 확인되면
#  한 시간은 건너뛰어 사진마다 헛호출 한 번씩을 아낀다.
_GEMINI_SKIP = {}

#: 키 전체 일시 중지 — {키 끝 6자: (다시 시도할 시각, 사유)}.
#  402(결제 필요·지출 한도)·401/403(키 오류)은 모델을 바꿔도 똑같이 실패한다. 예전엔
#  사진 한 장마다 모델 4개 × (pro·flash) × 조각 판독으로 헛요청이 수십 번 나갔다
#  (2026-11 구글 화면: 성공률 0% 근처, 402·429가 대부분). 한 번 확인되면 잠시 쉬고
#  바로 Claude로 넘긴다.
_GEMINI_KEY_PAUSE = {}
_GEMINI_PAUSE_SECS = {402: 600, 401: 600, 403: 600}
#: 일반 429(분당 한도)는 그 모델만 잠깐 쉰다 — 한도가 0인 모델(limit: 0)은 위처럼 한 시간.
_GEMINI_429_SECS = 60


def gemini_pause_status(api_key):
    """(쉬는 중이면) '사유 · n분 남음' 문자열, 아니면 ''."""
    import time as _t
    _k = str(api_key or '').strip()[-6:]
    _p = _GEMINI_KEY_PAUSE.get(_k)
    if not _p or _p[0] <= _t.time():
        return ''
    return f"{_p[1]} · {max(1, int((_p[0] - _t.time()) // 60))}분 뒤 다시 시도"


def _gemini_post(api_key, model, body, timeout=60, feature=''):
    """Gemini 호출 1회 + 자가복구 재시도. 반환: (text, error).

    두 가지 함정을 여기서 흡수한다.
      · 모델이 막힘(404) — 버전 박힌 이름이 신규 사용자에게 닫히는 일이 실제로 있었다.
        → GEMINI_FALLBACK_MODELS를 순서대로 다시 시도.
      · thinkingBudget=0 거부(400) — gemini-3.6-flash는 thinking 끄기를 안 받는다
        (실측: 3.6은 400, 3.7·flash-latest는 200).
        → thinkingConfig를 빼고 1회 재시도.
      · 한도 초과(429)·과부하(503/500) — 모델마다 따로 걸린다. 2026-10-13 실측:
        무료 키에서 pro는 429(limit: 0), flash-latest·3.7-flash는 503인데
        2.5-flash는 200이었다. 예전엔 404가 아니면 거기서 포기해서, 되는 모델이
        있는데도 '이미지 인식 실패'가 됐다 → 다음 후보 모델로 넘어간다.
    """
    _blocked = _usage_gate(feature)
    if _blocked:
        return None, _blocked
    _paused = gemini_pause_status(api_key)
    if _paused:
        return None, f"[중지] Gemini 잠시 쉬는 중 — {_paused}"
    import copy as _copy
    tried, last_err, _bumped = [], None, False
    _errs = []                                  # [(모델, 사유)] — 화면에 모델별로 보여 준다
    queue = [model] + [m for m in GEMINI_FALLBACK_MODELS if m != model]
    _ktag = str(api_key or '').strip()[-6:]
    import time as _time
    for _m in queue:
        if _m in tried:
            continue
        if _GEMINI_SKIP.get((_ktag, _m), 0) > _time.time():
            last_err = last_err or f"[429] {_m} — 한도 초과로 잠시 건너뜀"
            continue
        # 첫 모델은 호출측 대기시간 그대로, 넘어간 후보는 짧게 끊는다
        _to = timeout if not tried else min(timeout, GEMINI_FALLBACK_TIMEOUT)
        tried.append(_m)
        for _drop_think in (False, True):
            _b = _copy.deepcopy(body)
            if _drop_think:
                _gc = _b.get("generationConfig") or {}
                if "thinkingConfig" not in _gc:
                    break                      # 뺄 게 없으면 재시도 무의미
                _gc.pop("thinkingConfig", None)
            try:
                r = requests.post(
                    GEMINI_URL.format(model=_m),
                    headers={"x-goog-api-key": str(api_key).strip(),
                             "content-type": "application/json"},
                    json=_b, timeout=_to)
            except Exception as e:
                # 시간초과·연결 끊김은 그 모델 사정이다 — [503]으로 표시해 다음 후보로 넘긴다
                last_err = f"[503] {_m} 응답 없음({type(e).__name__})"
                _errs.append((_m, f"응답 없음({type(e).__name__})"))
                break
            if r.status_code == 200:
                data = r.json()
                _track_gemini(_m, feature, data)
                cands = data.get("candidates") or []
                if not cands:
                    return None, "빈 응답(후보 없음 — 안전차단/키 확인)"
                parts = (cands[0].get("content") or {}).get("parts") or []
                text = "".join(p.get("text", "") for p in parts)
                # ⚠️ Gemini 3.x flash는 thinkingBudget=0을 무시하고 사고 토큰을 쓴다.
                #    그 토큰이 maxOutputTokens를 같이 깎아, 예산이 빠듯하면 본문이
                #    통째로 잘려 빈 응답/토막 응답이 된다(실측: 상품명 생성 120토큰
                #    → thoughts 116 소진 → finishReason=MAX_TOKENS, 본문 0자).
                #    → 예산을 키워 한 번만 다시 부른다. 사고 토큰도 과금되지만
                #      한 번에 수백 토큰이라 비용 영향은 무시할 수준이다.
                _fr = str(cands[0].get("finishReason") or "")
                if (not text.strip()) and _fr == "MAX_TOKENS" and not _bumped:
                    _bumped = True
                    _cur = int((_b.get("generationConfig") or {}).get("maxOutputTokens") or 0)
                    _b.setdefault("generationConfig", {})["maxOutputTokens"] = \
                        min(8192, max(_cur * 4, _cur + 1024))
                    body = _b               # 이후 재시도에도 넉넉한 예산 유지
                    r = requests.post(
                        GEMINI_URL.format(model=_m),
                        headers={"x-goog-api-key": str(api_key).strip(),
                                 "content-type": "application/json"},
                        json=_b, timeout=_to)
                    if r.status_code == 200:
                        _retry_json = r.json()
                        _track_gemini(_m, feature, _retry_json)   # 재시도분도 과금된다
                        cands = _retry_json.get("candidates") or []
                        parts = ((cands[0].get("content") or {}).get("parts") or []) if cands else []
                        text = "".join(p.get("text", "") for p in parts)
                if text.strip():
                    return text.strip(), None
                if _fr == "MAX_TOKENS":
                    return None, "빈 응답(출력 예산 초과 — 사고 토큰이 본문을 밀어냄)"
                return None, "빈 응답"
            try:
                _msg = r.json().get("error", {}).get("message") or r.text[:200]
            except Exception:
                _msg = r.text[:200]
            last_err = f"[{r.status_code}] {_msg}"
            _errs.append((_m, f"[{r.status_code}] {str(_msg)[:90]}"))
            if r.status_code == 404:
                # 이 키로는 닫힌 모델 — 하루 동안 건너뛴다(사진마다 헛호출 방지)
                _GEMINI_SKIP[(_ktag, _m)] = _time.time() + 86400
            if r.status_code in _GEMINI_PAUSE_SECS:
                _why = {402: '결제 필요(구글 지출 한도·결제 확인)',
                        401: 'API 키 오류', 403: 'API 키 권한 없음'}[r.status_code]
                _GEMINI_KEY_PAUSE[_ktag] = (_time.time() + _GEMINI_PAUSE_SECS[r.status_code],
                                            f"[{r.status_code}] {_why}")
                return None, f"[{r.status_code}] {_why}: {str(_msg)[:120]}"
            if r.status_code == 429:
                _GEMINI_SKIP[(_ktag, _m)] = _time.time() + (
                    3600 if "limit: 0" in str(_msg) else _GEMINI_429_SECS)
            if r.status_code == 400 and not _drop_think:
                continue                        # thinking 빼고 한 번 더
            break                               # 그 외에는 다음 모델로
        if last_err and not str(last_err).startswith(("[404]", "[429]", "[500]", "[503]")):
            # 모델 없음(404)·한도(429)·과부하(500/503)는 모델마다 달라 다음 후보로 넘어간다.
            # 그 밖(키 오류 401/403 등)은 모델을 바꿔도 소용없다.
            if not (str(last_err).startswith("[400]") and "model" in str(last_err).lower()):
                break
    if len(_errs) > 1:
        # 첫 글자 코드는 호출측 분기용으로 마지막 오류 것을 유지한다
        _code = str(last_err or '')[:5] if str(last_err or '').startswith('[') else ''
        return None, (_code + ' ' if _code else '') + ' / '.join(f"{m}: {e}" for m, e in _errs)
    return None, last_err or "빈 응답"


def gemini_complete(api_key: str, system: str, user_msg: str,
                    max_tokens: int = 1200, model: str = GEMINI_MODEL,
                    feature: str = ''):
    """Gemini 메시지 1회 호출. 반환: (text, error).
    ⚠️ 2.5+ flash는 기본 thinking이 출력토큰을 소진해 빈 응답이 나므로 thinkingBudget=0로 끈다."""
    if not api_key:
        return None, "Gemini API 키 미설정 (설정 탭 > 🤖 AI 설정)"
    try:
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": user_msg}]}],
            "generationConfig": {"maxOutputTokens": max_tokens, "temperature": 0,
                                 "thinkingConfig": {"thinkingBudget": 0}},
        }
        return _gemini_post(api_key, model, body, timeout=60, feature=feature)
    except Exception as e:
        return None, str(e)


def ai_complete(system: str, user_msg: str, *, gemini_key: str = '',
                anthropic_key: str = '', max_tokens: int = 1200,
                claude_model: str = None, feature: str = ''):
    """가용 키로 자동 선택 — Gemini 우선(있으면), 실패 시 Claude 폴백.
    claude_model: Claude 폴백 시 쓸 모델 (기본 DEFAULT_MODEL=haiku).
                  상품명 작문처럼 품질이 중요하면 VISION_MODEL을 넘긴다.
    반환: (text, error, provider)."""
    _cm = claude_model or DEFAULT_MODEL

    def _claude():
        return claude_complete(anthropic_key, system, user_msg, max_tokens=max_tokens,
                               model=_cm, thinking={"type": "disabled"},
                               feature=feature)

    if gemini_key:
        txt, err = gemini_complete(gemini_key, system, user_msg, max_tokens=max_tokens,
                                   model=GEMINI_TEXT_MODEL, feature=feature)
        if txt:
            return txt, '', 'gemini'
        if anthropic_key:
            t2, e2 = _claude()
            if t2:
                return t2, '', 'claude'
            return None, f"Gemini 실패({err}) · Claude 실패({e2})", ''
        return None, err, 'gemini'
    if anthropic_key:
        t2, e2 = _claude()
        return (t2, '', 'claude') if t2 else (None, e2, 'claude')
    return None, "AI 키 없음 (설정 탭 > 🤖 AI 설정에서 Gemini 또는 Claude 키 등록)", ''


def resolve_gemini_key(gemini_key=None):
    """gemini_key=None → 설정에서 자동 해석 / ''(빈 문자열) → 명시적 미사용.

    호출부가 여러 파일에 흩어져 있어, 각 함수가 내부에서 이걸 호출해
    '키를 안 넘긴 기존 호출도 Gemini 폴백을 타도록' 한다.
    """
    if gemini_key is None:
        try:
            return get_ai_keys()[1]
        except Exception:
            return ''
    return gemini_key


# ── 정산 브리핑 ────────────────────────────────────────────

def build_settlement_briefing_payload(username: str, date: str = "") -> dict:
    """브리핑용 정산 데이터 조립 (DB만 사용 — 외부 API 호출 없음)."""
    from db import (get_naver_settlements_in_range, get_settled_product_order_nos,
                    get_dispatch_log_by_date, get_daily_orders, get_setting)
    from db_dispatch_log import get_dispatch_by_order_nos
    from settlement_service import (reverse_engineer_settlement_stats,
                                    find_unsettled_dispatches)

    today = date or datetime.today().strftime("%Y-%m-%d")
    _from60 = (datetime.strptime(today, "%Y-%m-%d") - timedelta(days=60)).strftime("%Y-%m-%d")
    rows = get_naver_settlements_in_range(username, _from60, today) or []

    # 최근 7일 일별 입금(건별 합계, 공제 포함 순액)
    _daily7 = {}
    _from7 = (datetime.strptime(today, "%Y-%m-%d") - timedelta(days=6)).strftime("%Y-%m-%d")
    for r in rows:
        _d = str(r.get("settle_date", ""))
        if _d >= _from7:
            _daily7[_d] = _daily7.get(_d, 0) + int(r.get("settle_amount") or 0)

    # 역산 통계
    _pos = [str(r.get("product_order_no", "")) for r in rows]
    _disp = get_dispatch_by_order_nos(username, _pos, platform="naver") if _pos else {}
    stats = reverse_engineer_settlement_stats(rows, _disp) if rows else {}

    # 오늘 주문 발송 분류
    _td_orders = get_daily_orders(username, today) or []
    _td_disp = get_dispatch_log_by_date(username, today, platform="naver") or []
    _td_set = {str(d.get("order_no", "")) for d in _td_disp}
    _shipped = [o for o in _td_orders if str(o.get("order_no", "") or "") in _td_set]
    _pending = [o for o in _td_orders if str(o.get("order_no", "") or "") not in _td_set]

    # 미정산 (어제·그제 발송분) — 누락 의심 상위
    _settled_set = get_settled_product_order_nos(username)
    _mode = get_setting(username, "naver_settle_mode") or "normal"
    _thr = 10
    if stats:
        _p90 = stats.get("normal_lag_p90")
        if _p90 is not None:
            _thr = max(3, int(_p90) + 2)
    suspects = []
    unsettled_n = 0
    for _back in range(1, 15):
        _d = (datetime.strptime(today, "%Y-%m-%d") - timedelta(days=_back)).strftime("%Y-%m-%d")
        _dl = get_dispatch_log_by_date(username, _d, platform="naver") or []
        if not _dl:
            continue
        _us = find_unsettled_dispatches(_dl, _settled_set, today, delay_threshold=_thr,
                                        is_quick_seller=(_mode == "quick"),
                                        normal_lag=stats.get("normal_lag") if stats else None)
        unsettled_n += _us["summary"]["unsettled_n"]
        suspects += [u for u in _us["unsettled"] if u["status"] == "누락 의심"]

    return {
        "date": today,
        "정산방식": "빠른정산" if _mode == "quick" else "일반정산",
        "최근7일_일별입금원": _daily7,
        "오늘입금원": _daily7.get(today, 0),
        "실효수수료율pct": stats.get("comm_rate") if stats else None,
        "배송비정산율pct": stats.get("ship_rate") if stats else None,
        "발송정산소요일_중앙값": stats.get("normal_lag") if stats else None,
        "오늘주문건": len(_td_orders),
        "오늘발송건": len(_shipped),
        "오늘미발송건": len(_pending),
        "오늘발송_정산예정원": sum(int(o.get("settlement") or 0) for o in _shipped),
        "미발송_대기원": sum(int(o.get("settlement") or 0) for o in _pending),
        "최근14일_미정산건": unsettled_n,
        "누락의심건": [
            {"상품주문번호": s["product_order_no"], "상품명": str(s["product_name"])[:30],
             "발송일": s["ship_date"], "경과일": s["elapsed_days"],
             "정산예정원": s["expected_settlement"]}
            for s in suspects[:5]
        ],
        "누락의심_합계원": sum(s["expected_settlement"] for s in suspects),
    }


_BRIEF_SYSTEM = (
    "너는 한국 네이버 스마트스토어 셀러의 정산 담당 비서다. "
    "주어진 정산 데이터(JSON)를 바탕으로 한국어 브리핑을 작성한다.\n"
    "규칙:\n"
    "- 4~7줄, 카카오톡으로 읽기 좋게 짧은 문장. 마크다운 헤더 금지, 이모지 절제(줄당 최대 1개).\n"
    "- 반드시 포함: ①오늘 입금액과 최근 추세 ②오늘 발송/미발송과 정산 영향 "
    "③누락 의심건(있으면 상품명·금액 명시, 없으면 '누락 없음') ④수수료율 정상 여부.\n"
    "- 데이터에 없는 수치를 지어내지 말 것. null/0이면 '데이터 없음'으로 표현.\n"
    "- 금액은 천단위 콤마 + '원'."
)


def _shrink_for_ai(image_bytes, media_type, max_edge=1092):
    """AI 판독용 이미지 축소 — 긴 변을 max_edge로 제한(비율 유지, 크롭 없음).

    폰 원본(3000~4000px)을 그대로 보내면 이미지 토큰이 4~5배 → 등록 1건 80원.
    긴 변만 줄이면 글씨는 읽히면서 비용이 크게 준다.
    ⚠️ 정사각 크롭(resize_square_bytes)은 세로로 긴 식품라벨의 위·아래를 잘라
       원재료·영양성분이 사라지므로 AI 판독엔 절대 쓰지 않는다.
    반환: (bytes, media_type). PIL 없거나 실패·이미 작으면 원본 그대로.
    """
    try:
        from PIL import Image, ImageOps
        import io as _io
        with Image.open(_io.BytesIO(image_bytes)) as im0:
            # 폰 사진은 회전 정보를 EXIF에만 갖는다 — 세워서 보내야 AI가 글씨를 제대로 읽는다
            try:
                _rot = int((im0.getexif() or {}).get(274) or 1) != 1
            except Exception:
                _rot = False
            im = ImageOps.exif_transpose(im0) or im0
            w, h = im.size
            if max(w, h) <= max_edge and not _rot:
                return image_bytes, media_type   # 이미 작고 회전도 없음
            im = im.convert("RGB")
            scale = min(1.0, max_edge / float(max(w, h)))
            if scale < 1.0:
                im = im.resize((max(1, round(w * scale)), max(1, round(h * scale))),
                               Image.LANCZOS)
            buf = _io.BytesIO()
            im.save(buf, "JPEG", quality=88)
            return buf.getvalue(), "image/jpeg"
    except Exception:
        return image_bytes, media_type   # 실패 시 원본 유지 (절대 안 깨지게)


def claude_vision(api_key, image_bytes, media_type, system, user_text,
                  max_tokens=600, model=None, max_edge=1092, feature=''):
    """이미지 1장 + 텍스트 → Claude 멀티모달 응답. 반환: (text, error).

    max_edge: 판독 전 긴 변 상한(px). 식품라벨 등 깨알글씨는 크게(1568) 넘겨준다.
    feature: 사용량 집계용 용도 표시('receipt'·'photo'·'label'·'pricetag' 등).
    """
    if not api_key:
        return None, "Anthropic API 키 미설정"
    _blocked = _usage_gate(feature)
    if _blocked:
        return None, _blocked
    try:
        image_bytes, media_type = _shrink_for_ai(image_bytes, media_type, max_edge)
        _b64 = base64.standard_b64encode(image_bytes).decode("ascii")
        return _claude_post(api_key, {
            "model": model or VISION_MODEL, "max_tokens": max_tokens, "system": system,
            # 11/13: 사고(thinking)를 안 끄면 사고가 출력 한도를 다 써 JSON이 비었다
            # (영수증 판독 '빈 응답(출력 한도 초과)', Gemini 한도 초과로 Claude만 남았을 때).
            # 글자를 읽어 옮기는 일이라 사고가 필요 없다 — claude_complete처럼 끈다.
            "thinking": {"type": "disabled"},
            "messages": [{"role": "user", "content": [
                {"type": "image", "source": {"type": "base64",
                                             "media_type": media_type, "data": _b64}},
                {"type": "text", "text": user_text},
            ]}],
        }, feature, 90)
    except Exception as e:
        return None, str(e)


GEMINI_IMAGE_MODEL = "gemini-2.5-flash-image"     # 12/6 시험 호출: 1장 7.2초·약 55원


def gemini_image(api_key, prompt, image_bytes=None, media_type='image/jpeg', *,
                 model=GEMINI_IMAGE_MODEL, aspect='4:3', timeout=120, feature='detail_img',
                 extra_images=None):
    """Gemini 이미지 생성(참고 사진 1장 + 지시문) → (bytes, mime, err).
    _gemini_post는 글자만 꺼내므로 따로 둔다. 사용량은 같은 장부(ai_usage_log)에 적는다."""
    _blocked = _usage_gate(feature)
    if _blocked:
        return None, None, _blocked
    parts = [{"text": str(prompt)}]
    if image_bytes:
        parts.append({"inline_data": {"mime_type": media_type or 'image/jpeg',
                                      "data": base64.b64encode(image_bytes).decode()}})
    for _b, _mt in (extra_images or [])[:2]:      # 참고 사진(포장 사용법 그림 등)
        parts.append({"inline_data": {"mime_type": _mt or 'image/jpeg', "data": base64.b64encode(_b).decode()}})
    body = {"contents": [{"parts": parts}],
            "generationConfig": {"responseModalities": ["IMAGE"], "imageConfig": {"aspectRatio": aspect}}}
    last = None
    for _try in range(2):                       # 400이면 비율 지정을 빼고 한 번 더
        try:
            r = requests.post(GEMINI_URL.format(model=model),
                              headers={"x-goog-api-key": str(api_key).strip(),
                                       "content-type": "application/json"},
                              json=body, timeout=timeout)
        except Exception as e:
            return None, None, f"Gemini 응답 없음({type(e).__name__})"
        if r.status_code == 200:
            data = r.json()
            _track_gemini(model, feature, data)
            for c in data.get("candidates") or []:
                for p in (c.get("content") or {}).get("parts") or []:
                    d = p.get("inlineData") or p.get("inline_data")
                    if d and d.get("data"):
                        return (base64.b64decode(d["data"]),
                                d.get("mimeType") or d.get("mime_type") or "image/png", None)
            why = ((data.get("promptFeedback") or {}).get("blockReason")
                   or ((data.get("candidates") or [{}])[0].get("finishReason")) or "응답에 이미지 없음")
            return None, None, f"이미지가 오지 않았습니다 ({why})"
        try:
            last = f"[{r.status_code}] {(r.json().get('error') or {}).get('message', '')[:200]}"
        except Exception:
            last = f"[{r.status_code}] {r.text[:200]}"
        if r.status_code == 400 and "imageConfig" in body["generationConfig"]:
            body["generationConfig"].pop("imageConfig", None)
            continue
        break
    return None, None, last


GEMINI_VIDEO_MODEL = "gemini-omni-1.2-flash"      # Veo 3.1 Preview는 2026-10-22 종료 → 후속 Omni Flash
GEMINI_VIDEO_URL = "https://generativelanguage.googleapis.com/v1beta/interactions"
VIDEO_TOKENS_PER_SEC = 5792                         # 요금표: 720p 영상 1초 = 출력 5,792토큰(약 $0.07)


def gemini_video(api_key, prompt, image_bytes=None, media_type='image/jpeg', *, model=GEMINI_VIDEO_MODEL,
                 duration=8, aspect='16:9', resolution='720p', timeout=420, feature='detail_video'):
    """Gemini Omni Flash 영상(시작 사진 1장 + 지시문) → (mp4 bytes, err). 한 번 호출로 끝난다(폴링 없음).
    유료 등급 키에서만 된다. 소리는 기본으로 같이 만들어진다(끄는 옵션 없음 — 지시문으로만 조절)."""
    _blocked = _usage_gate(feature)
    if _blocked:
        return None, _blocked
    inp = []
    if image_bytes:
        inp.append({"type": "image", "data": base64.b64encode(image_bytes).decode(),
                    "mime_type": media_type or 'image/jpeg'})
    inp.append({"type": "text", "text": str(prompt)})
    body = {"model": model, "input": inp, "store": False, "background": False, "stream": False,
            "response_format": {"type": "video", "aspect_ratio": aspect, "resolution": resolution,
                                "duration": f"{int(duration)}s"}}
    try:
        r = requests.post(GEMINI_VIDEO_URL, headers={"x-goog-api-key": str(api_key).strip(),
                                                     "content-type": "application/json"},
                          json=body, timeout=timeout)
    except Exception as e:
        return None, f"Gemini 영상 응답 없음({type(e).__name__})"
    if r.status_code != 200:
        try:
            msg = (r.json().get('error') or {}).get('message', '')[:300]
        except Exception:
            msg = r.text[:300]
        return None, f"[{r.status_code}] {msg}"
    data = r.json()
    vid = None
    for st in data.get("steps") or []:
        for c in (st.get("content") or []) if isinstance(st, dict) else []:
            if isinstance(c, dict) and c.get("type") == "video" and c.get("data"):
                vid = base64.b64decode(c["data"])
    if not vid:
        return None, f"영상이 오지 않았습니다 (상태: {data.get('status') or '알 수 없음'})"
    u = data.get("usage") or data.get("usageMetadata") or {}
    _track('gemini', model, feature,
           in_tokens=int(u.get("input_tokens") or u.get("total_input_tokens") or u.get("promptTokenCount") or 0),
           out_tokens=int(u.get("output_tokens") or u.get("total_output_tokens") or 0)
           or VIDEO_TOKENS_PER_SEC * int(duration))
    return vid, None


def gemini_vision(api_key, image_bytes, media_type, system, user_text,
                  max_tokens=600, model=GEMINI_MODEL, max_edge=1092, thinking=False,
                  feature=''):
    """이미지 1장 + 텍스트 → Gemini 멀티모달 응답. 반환: (text, error).

    claude_vision과 동일한 시그니처 — ai_vision에서 서로 바꿔 끼울 수 있게 맞췄다.
    ⚠️ flash는 기본 thinking이 출력토큰을 다 먹어 빈 응답이 나므로 thinkingBudget=0.
    """
    if not api_key:
        return None, "Gemini API 키 미설정"
    try:
        image_bytes, media_type = _shrink_for_ai(image_bytes, media_type, max_edge)
        _b64 = base64.standard_b64encode(image_bytes).decode("ascii")
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [
                {"inline_data": {"mime_type": media_type, "data": _b64}},
                {"text": user_text},
            ]}],
            "generationConfig": {"maxOutputTokens": max_tokens, "temperature": 0},
        }
        # flash는 기본 thinking이 출력토큰을 다 먹어 빈 응답이 나므로 끈다.
        # pro(영수증 판독)는 thinking이 부호·검산 정확도를 올리므로 켜둔다.
        if not thinking:
            body["generationConfig"]["thinkingConfig"] = {"thinkingBudget": 0}
        else:
            # 사고 토큰도 maxOutputTokens에서 깎인다. 본문 예산(4000)만 주면 사고가
            # 다 먹고 JSON이 중간에 잘려, pro 판독이 매번 버려지고 flash로 넘어갔다
            # (10/17 영수증: pro 출력 3996/4000 4회 연속 → 전부 flash 결과 채택).
            # 본문 예산은 그대로 두고 사고 몫을 따로 얹는다.
            # 11/23 비용: 예전엔 사고를 12000까지 열어 둬 pro 한 번이 비쌌다 → 사고 상한
            #   GEMINI_THINK_BUDGET. 모델이 thinkingBudget을 거부(400)하면 _gemini_post가
            #   thinkingConfig를 빼고 다시 부르므로, 그때를 위해 여유를 조금 더 둔다.
            body["generationConfig"]["thinkingConfig"] = {"thinkingBudget": GEMINI_THINK_BUDGET}
            body["generationConfig"]["maxOutputTokens"] = max_tokens + GEMINI_THINK_BUDGET + 2000
        return _gemini_post(api_key, model, body, timeout=180 if thinking else 90,
                           feature=feature)
    except Exception as e:
        return None, str(e)


def ai_vision(system, user_text, image_bytes, media_type, *,
              gemini_key='', anthropic_key='', max_tokens=600, max_edge=1092,
              feature=''):
    """사진 판독 — Gemini 우선(있으면), 실패 시 Claude 폴백. 반환: (text, error, provider).

    ai_complete(텍스트)의 이미지 버전. 판독 비용은 Gemini가 약 1/5.
    """
    if gemini_key:
        _t, _e = gemini_vision(gemini_key, image_bytes, media_type, system, user_text,
                               max_tokens=max_tokens, max_edge=max_edge,
                               feature=feature)
        if _t:
            return _t, '', 'gemini'
        if anthropic_key:
            _t2, _e2 = claude_vision(anthropic_key, image_bytes, media_type, system,
                                     user_text, max_tokens=max_tokens, max_edge=max_edge,
                                     feature=feature)
            if _t2:
                return _t2, '', 'claude'
            return None, f"Gemini 실패({_e}) · Claude 실패({_e2})", ''
        return None, _e or "빈 응답", 'gemini'
    if anthropic_key:
        _t2, _e2 = claude_vision(anthropic_key, image_bytes, media_type, system,
                                 user_text, max_tokens=max_tokens, max_edge=max_edge,
                                 feature=feature)
        return (_t2, '', 'claude') if _t2 else (None, _e2 or "빈 응답", 'claude')
    return None, "AI 키 없음 (설정 탭 > 🤖 AI 설정에서 Gemini 또는 Claude 키 등록)", ''


PARSE_FAIL_LOG = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                              "data", "ai_parse_fail.log")


def log_parse_fail(where, text, reason=""):
    """AI 응답 파싱 실패를 **원문째로** 남긴다 (data/ai_parse_fail.log).

    왜: 지금까지 파싱 실패는 화면에 앞 120자만 떴다가 사라져, 무엇이 왜
    깨졌는지 확인할 방법이 없었다. 고쳐도 고쳐졌는지 알 수 없다는 뜻이다.
    응답 원문 4000자까지 남긴다(잘림·설명문 혼입 여부를 보려면 끝부분이 필요).
    """
    try:
        os.makedirs(os.path.dirname(PARSE_FAIL_LOG), exist_ok=True)
        if os.path.exists(PARSE_FAIL_LOG) and os.path.getsize(PARSE_FAIL_LOG) > 3 * 1024 * 1024:
            with open(PARSE_FAIL_LOG, encoding="utf-8", errors="replace") as _rf:
                _keep = _rf.readlines()[-1500:]
            with open(PARSE_FAIL_LOG, "w", encoding="utf-8") as _wf:
                _wf.writelines(_keep)
        _raw = str(text or "")
        with open(PARSE_FAIL_LOG, "a", encoding="utf-8", errors="replace") as _f:
            _f.write("[%s] %s%s · 응답 %d자 · 사용자 %s\n%s\n%s\n" % (
                time.strftime("%Y-%m-%d %H:%M:%S"), where,
                (" — " + reason) if reason else "", len(_raw), current_user() or "-",
                _raw[:4000], "-" * 60))
    except Exception:
        pass


def _extract_json(text, where=""):
    """모델 응답에서 JSON 본문만 추출 → dict. 실패 시 None.
    코드블록/설명이 앞뒤에 붙어 나와도 첫 '{' ~ 마지막 '}'만 잘라 파싱한다.
    where를 주면 실패 원문을 data/ai_parse_fail.log에 남긴다."""
    _s = (text or "").strip()
    _i, _j = _s.find("{"), _s.rfind("}")
    if _i >= 0 and _j > _i:
        _s = _s[_i:_j + 1]
    try:
        _d = json.loads(_s)
        if isinstance(_d, dict):
            return _d
        if where:
            log_parse_fail(where, text, "JSON이 dict가 아님(%s)" % type(_d).__name__)
        return None
    except Exception as e:
        if where:
            # 잘린 응답인지 바로 알아볼 수 있게 사유에 적는다
            _hint = "중괄호 안 닫힘(응답 잘림 의심)" if (_i >= 0 and _j <= _i) else str(e)[:80]
            log_parse_fail(where, text, _hint)
        return None


_KEYS_CACHE = {"t": 0.0, "v": None}   # 전역 키 조회 캐시 (DB 스캔 반복 방지)


def get_ai_keys(settings=None, ttl=20):
    """설정에서 (anthropic_key, gemini_key) 해석. 전역(관리자 공용키) 우선.

    AI 키는 공유 인프라 — 관리자가 다른 계정 설정에 저장했어도 찾도록 폴백 스캔한다.
    settings 없이 호출한 결과만 ttl초 캐시한다(설정 저장 직후 반영을 막지 않게 짧게).
    """
    import time as _time
    if settings is None and _KEYS_CACHE["v"] is not None \
            and (_time.time() - _KEYS_CACHE["t"]) < ttl:
        return _KEYS_CACHE["v"]
    _auto = settings is None
    settings = settings or {}

    def _one(name):
        try:
            from db import get_global_setting
            v = (get_global_setting(name) or '').strip()
            if v:
                return v
        except Exception:
            pass
        v = str(settings.get(name) or '').strip()
        if v:
            return v
        try:
            from db import get_all_users, get_all_settings
            for _u in get_all_users():
                vv = str((get_all_settings(_u['username']) or {}).get(name) or '').strip()
                if vv:
                    return vv
        except Exception:
            pass
        return ''

    _out = (_one('anthropic_api_key'), _one('gemini_api_key'))
    if _auto:
        import time as _time2
        _KEYS_CACHE.update(t=_time2.time(), v=_out)
    return _out


_DESC_SYSTEM = (
    "너는 네이버 스마트스토어 상세페이지 카피라이터다. 상품 사진과 정보를 보고 "
    "구매욕을 높이는 한국어 상세설명을 작성한다.\n"
    "규칙:\n"
    "- 3~5문장, 각 문장 간결하게. 제품 특징·용량/구성·활용법·코스트코 프리미엄 느낌 중심.\n"
    "- **한 문장마다 줄바꿈(엔터)해서 한 줄에 한 문장씩** 작성 (가운데 정렬로 읽기 좋게).\n"
    "- 사진에서 확인되는 사실 위주. 과장·허위·없는 정보 지어내기 금지.\n"
    "- 식품이면 효능·효과·다이어트·의학적 표현 금지(식품 과대광고 규제).\n"
    "- 이모지 1~3개 자연스럽게 사용 가능.\n"
    "- 출력은 설명 본문만 (제목·머리말·따옴표·마크다운 없이 평문)."
)


def _desc_to_lines(text):
    """상세설명을 문장 단위로 나누고 사이에 빈 줄(한 줄 띄움)을 넣어 정리.
    이미 줄바꿈 있으면 그 줄을, 없으면 문장부호(. ! ?)로 분리. 문장 사이는 빈 줄로 구분."""
    import re as _re
    t = (text or "").strip()
    if not t:
        return t
    if "\n" in t:   # AI가 이미 줄바꿈 → 비어있지 않은 줄만 추출
        _parts = [l.strip() for l in t.splitlines() if l.strip()]
    else:           # 한 덩어리면 문장 끝(. ! ?) 뒤에서 분리
        _parts = [p.strip() for p in _re.split(r'(?<=[.!?])\s+', t) if p.strip()]
    return "\n\n".join(_parts)   # 문장 사이 빈 줄


def generate_product_description(api_key, image_bytes, media_type, name="", category="",
                                 *, gemini_key=''):
    """상품 사진 + 상품명/카테고리로 상세페이지 설명 초안 생성 (문장별 줄바꿈). 반환: (text, error)."""
    if not (api_key or gemini_key):
        return None, "AI 키 미설정 (설정 탭 > 🤖 AI 설정)"
    _u = (f"상품명: {name or '(미상)'}\n카테고리: {category or '(미상)'}\n"
          "이 상품 사진을 보고 상세페이지에 넣을 상세설명을 작성해줘. 문장마다 줄바꿈해서.")
    _txt, _err, _prov = ai_vision(_DESC_SYSTEM, _u, image_bytes, media_type,
                                  feature='desc',
                                  gemini_key=gemini_key, anthropic_key=api_key,
                                  max_tokens=500)
    if _txt:
        return _desc_to_lines(_txt), None
    return None, _err


_PHOTO_SYSTEM = (
    "너는 네이버 스마트스토어 상품등록 전문가다. 상품 사진(가격표·라벨 포함 가능)을 분석해 "
    "등록용 정보를 JSON으로만 출력한다.\n"
    "출력 형식(JSON만, 설명 금지):\n"
    '{"name":"상품명","volume":"용량/수량","price":정수,"category":"카테고리키워드","origin":"원산지",'
    '"brand":"브랜드","manufacturer":"제조사","model_name":"모델명"}\n'
    "규칙:\n"
    "- volume: 포장에 표기된 용량·중량·수량을 반드시 읽어서 넣는다 "
    "(예: '260mL x 3개입', '1.5kg', '30개입', '500g x 2입', '1L x 6'). 정말 안 보이면 ''.\n"
    "- name: 브랜드+제품명+용량/수량을 모두 포함한 실제 판매용 상품명. **용량/수량을 절대 빠뜨리지 말 것.**\n"
    "- name 안의 용량 표기와 volume은 **글자까지 똑같이** 쓴다. "
    "name이 '18g x 120스틱'이면 volume도 '18g x 120스틱'이다 — "
    "'120개입'처럼 다른 말로 바꿔 적지 말 것(같은 규격이 상품명에 두 번 붙는다).\n"
    "- price: 사진 속 가격표/라벨에서 읽은 판매가(숫자만, 원 단위). 할인가가 있으면 할인가. 가격 안 보이면 0.\n"
    "- category: 상품 분류 키워드(예: 어묵, 키친타월, 견과류).\n"
    "- origin: 원산지(모르면 '국산'). brand: 브랜드(모르면 '').\n"
    "- manufacturer: 제조사·판매원·수입원(포장에 적힌 회사명. 모르면 브랜드와 같게, 그것도 모르면 '').\n"
    "- model_name: 용량/수량을 뺀 순수 제품명(예: '커클랜드 그릭요거트 플레인 무지방'). 모르면 ''.\n"
    "가격을 지어내지 말 것 — 안 보이면 반드시 0."
)


def _name_has_volume(name, vol):
    """상품명에 이미 그 용량/수량 표기가 들어있는지 판정.

    단순 부분문자열 비교로는 같은 규격을 다른 말로 적었을 때를 못 잡는다.
    실제 사고: name='본비호두아몬드율무차18GX120스틱', volume='18GX120개입'
    → 문자열이 다르다고 판단해 뒤에 또 붙여서
      '본비호두아몬드율무차18GX120스틱18GX120개입'이 등록됐다.

    판정 규칙(느슨한 쪽으로): 용량의 숫자가 모두 상품명에 이미 있고,
    그 중 첫 숫자+단위(예: '18g')가 그대로 있거나 두 자리 이상 숫자가 하나라도
    있으면 '같은 규격을 표기만 다르게 쓴 것'으로 본다.
    두 번째 조건은 '3종 세트' 상품명에 '3kg'를 안 붙이고 넘어가는 오판을 막는다.
    """
    import re as _re
    _n = (name or "").replace(" ", "").lower()
    _v = (vol or "").replace(" ", "").lower()
    if not _v:
        return True
    if _v in _n:
        return True
    # 단위 뒤의 x는 '1L x 6'처럼 곱셈 구분자다 — 단위에 붙여 읽으면 'lx'가 되어
    # 상품명의 '1l'과 안 맞는다. 뒤쪽 x는 떼고 본다.
    _pairs = [(_m.group(1), _m.group(2).rstrip("x")) for _m in
              _re.finditer(r"(\d+(?:\.\d+)?)([a-z가-힣]*)", _v)]
    _vnums = [_p[0] for _p in _pairs]
    if not _vnums:
        return False
    _nnums = set(_re.findall(r"\d+(?:\.\d+)?", _n))
    if not all(_x in _nnums for _x in _vnums):
        return False
    _first = _pairs[0][0] + _pairs[0][1]
    return (_first in _n) or any(len(_x.split(".")[0]) >= 2 for _x in _vnums)


def ensure_volume_in_name(name, volume, max_len=100):
    """상품명에 용량/수량 표기를 보장한다 (없으면 뒤에 붙임).

    네이버 상품명에 용량·수량은 필수다. 판독 단계에서 한 번 붙이지만,
    사용자가 상품명을 직접 고치거나 SEO 재생성을 거치면서 빠질 수 있어
    등록 직전에 다시 확인한다. 이미 같은 규격이 다른 표기로 들어있으면
    (_name_has_volume) 중복해서 붙이지 않는다.
    """
    _n = str(name or '').strip()
    _v = str(volume or '').strip()
    if not _v or _name_has_volume(_n, _v):
        return _n[:max_len]
    _joined = (_n + ' ' + _v).strip()
    if len(_joined) <= max_len:
        return _joined
    # 길이 초과 시 뒤(용량)를 자르면 안 된다 — 앞단 SEO 키워드를 낱말 단위로 덜어낸다.
    _toks = _n.split()
    while len(_toks) > 1 and len(' '.join(_toks) + ' ' + _v) > max_len:
        _toks.pop(0)
    return (' '.join(_toks) + ' ' + _v).strip()[:max_len]


def analyze_product_photo(api_key, image_bytes, media_type, *, gemini_key=''):
    """상품 사진 → {name, price, category, origin, brand}. 반환: (dict, error).

    Gemini 키가 있으면 Gemini 우선(비용 약 1/5), 실패 시 Claude 폴백.
    등록 직전 화면에서 사람이 확인·수정하는 값이라 판독 오류 비용이 낮다.
    """
    _txt, _err, _prov = ai_vision(_PHOTO_SYSTEM, "이 상품 사진을 분석해 등록용 JSON을 출력해줘.",
                                  image_bytes, media_type,
                                  gemini_key=gemini_key, anthropic_key=api_key,
                                  feature='photo')
    if _err or not _txt:
        return None, _err or "빈 응답"
    _d = _extract_json(_txt, where='photo(제품사진 분석)')
    if _d is None:
        return None, f"JSON 파싱 실패: {_txt[:120]}"
    try:
        _price = int(float(_d.get("price", 0) or 0))
    except Exception:
        _price = 0
    # 용량/수량이 상품명에 빠졌으면 자동으로 뒤에 붙임 (누락 방지)
    _name = str(_d.get("name", "") or "").strip()
    _vol = str(_d.get("volume", "") or "").strip()
    if _vol and not _name_has_volume(_name, _vol):
        _name = (_name + " " + _vol).strip()
    # 네이버 '속성'(브랜드·제조사·모델명)과 용량 — 등록 payload의
    # detailAttribute.naverShoppingSearchInfo 에 들어간다. 예전엔 volume을
    # 상품명에만 합치고 버려서 속성 칸이 비어 있었다.
    _brand = str(_d.get("brand", "") or "").strip()
    return {
        "name": _name[:100],
        "price": _price,
        "category": str(_d.get("category", "") or "").strip(),
        "origin": str(_d.get("origin", "") or "국산").strip(),
        "brand": _brand,
        "manufacturer": (str(_d.get("manufacturer", "") or "").strip() or _brand),
        "model_name": str(_d.get("model_name", "") or "").strip(),
        "volume": _vol,
        "_provider": _prov,
    }, None


_FOODLABEL_SYSTEM = (
    "너는 식품 표시사항(라벨) 판독 전문가다. 제품 뒷면 표시사항/영양성분 사진을 보고 "
    "JSON으로만 출력한다(설명 금지).\n"
    "출력 형식:\n"
    '{"food_type":"식품유형","volume":"내용량","ingredients":"원재료명",'
    '"storage":"보관방법","origin":"원산지","manufacturer":"제조사","importer":"수입원",'
    '"calories":"열량","nutrition":"영양성분","expiration":"소비기한"}\n'
    "규칙:\n"
    "- food_type: 식품유형 (예: '과자(유탕처리제품)').\n"
    "- volume: 내용량/총중량 (예: '680.4g').\n"
    "- ingredients: 원재료명 전체를 사진 그대로 (예: '감자 63.88%, 식물성유지(유채유,옥수수유,대두유,해바라기씨유), 정제소금, 대두 함유').\n"
    "- storage: 보관방법 (예: '직사광선을 피하고 실온에서 보관').\n"
    "- origin: 원산지 (예: '미국').\n"
    "- manufacturer: 제조사 (예: 'FRITO-LAY, INC').\n"
    "- importer: 수입원/판매원 (예: '(주)코스트코 코리아').\n"
    "- calories: 총 열량 + 기준 (예: '총 3,837kcal / 100g당 564kcal').\n"
    "- nutrition: 영양성분을 읽은 그대로 (예: '나트륨 490mg(25%), 탄수화물 54g(17%), 당류 3g(3%), 지방 36g(67%), 포화지방 5g(33%), 트랜스지방 0.5g 미만, 콜레스테롤 0mg(0%), 단백질 6g(11%)').\n"
    "- expiration: 소비/유통기한 표기 (예: '제품에 별도 표시').\n"
    "안 보이는 항목은 빈 문자열 ''. 없는 정보를 지어내지 말 것."
)


def analyze_food_label(api_key, image_bytes, media_type, *, gemini_key=''):
    """식품 표시사항 라벨 사진 → {food_type, volume, ingredients, storage, origin,
    manufacturer, importer, calories, nutrition, expiration}. 반환: (dict, error)."""
    if not (api_key or gemini_key):
        return None, "AI 키 미설정 (설정 탭 > 🤖 AI 설정)"
    # 식품 표시사항은 원재료·영양성분이 깨알글씨 → 축소 상한을 크게(1568) 잡아 가독성 보존
    _txt, _err, _prov = ai_vision(_FOODLABEL_SYSTEM,
                                  "이 식품 표시사항 사진을 분석해 JSON으로 출력해줘.",
                                  image_bytes, media_type,
                                  gemini_key=gemini_key, anthropic_key=api_key,
                                  max_tokens=700, max_edge=1568, feature='label')
    if _err or not _txt:
        return None, _err or "빈 응답"
    _d = _extract_json(_txt, where='label(식품 라벨 분석)')
    _keys = ("food_type", "volume", "ingredients", "storage", "origin",
             "manufacturer", "importer", "calories", "nutrition", "expiration")
    # Lite가 깨알글씨를 못 읽어 빈 칸이 많으면(JSON 실패 포함) 3.8로 한 번 더 읽는다
    if gemini_key and _prov == 'gemini' and (
            _d is None or sum(1 for _k in _keys if str(_d.get(_k, "") or "").strip()) < 3):
        _t2, _e2 = gemini_vision(gemini_key, image_bytes, media_type, _FOODLABEL_SYSTEM,
                                 "이 식품 표시사항 사진을 분석해 JSON으로 출력해줘.",
                                 max_tokens=700, max_edge=1568, model=GEMINI_VISION_MODEL,
                                 feature='label')
        _d2 = _extract_json(_t2, where='label(식품 라벨 분석)') if _t2 else None
        if _d2 is not None and (_d is None or sum(1 for _k in _keys if str(_d2.get(_k, "") or "").strip())
                                > sum(1 for _k in _keys if str(_d.get(_k, "") or "").strip())):
            _d, _txt = _d2, _t2
    if _d is None:
        return None, f"JSON 파싱 실패: {_txt[:120]}"
    # ⚠️ 반환 dict는 상세페이지 제품정보 표(_food_info_html)로 그대로 흘러가므로
    #    _provider 같은 부가 키를 넣지 않는다 (표에 노출됨).
    return {_k: str(_d.get(_k, "") or "").strip() for _k in _keys}, None


_PRICETAG_SYSTEM = (
    "너는 코스트코 매장 가격표(라벨) 판독 전문가다. 사진 속 가격표를 보고 JSON으로만 출력한다.\n"
    '출력(JSON만): {"product_no":"상품번호","barcode":"바코드숫자","price":정수,"product_name":"상품명",'
    '"list_price":정수,"discount":정수,"sale_end":"YYYY-MM-DD"}\n'
    "규칙:\n"
    "- product_no: 라벨 좌측 상단의 코스트코 상품번호(보통 6자리 숫자, 예: 713160). 숫자만.\n"
    "- barcode: 라벨 하단 바코드 **아래에 인쇄된 숫자**를 그대로 읽는다. 상품번호와 다를 수 있다. 숫자만. 안 보이면 ''.\n"
    "- price: 실제 지불 가격 = **가장 큰 최종 가격**(할인 적용가). 정가/할인액이 같이 있으면 "
    "맨 아래 큰 숫자(최종가)를 쓴다. 숫자만(콤마·원 제거).\n"
    "- product_name: 라벨의 영문/한글 상품명.\n"
    "- list_price: 할인 전 정가. 할인 표시가 없으면 price와 같은 값. 숫자만.\n"
    "- discount: 할인 금액(정가 − 최종가). 할인이 없으면 0.\n"
    "- sale_end: 할인 기간의 **끝 날짜**(예: '2026.11.03 ~ 2026.11.16' → '2026-11-16'). "
    "연도가 안 보이면 ''. 할인이 없거나 기간이 안 보이면 ''.\n"
    "숫자를 지어내지 말 것. 안 보이면 product_no는 '' , price는 0."
)


_PRICETAG_USER = "이 코스트코 가격표에서 상품번호와 최종 판매가를 읽어 JSON으로 출력해줘."


def _parse_price_tag_json(txt):
    """가격표 응답 → dict|None."""
    _d = _extract_json(txt, where='pricetag(가격표 판독)')
    if _d is None:
        return None
    try:
        _price = int(float(str(_d.get("price", 0)).replace(",", "") or 0))
    except Exception:
        _price = 0
    def _num(v):
        try:
            return max(0, int(float(str(v or 0).replace(",", "") or 0)))
        except Exception:
            return 0
    _list = max(_num(_d.get("list_price")), _price)   # 정가가 최종가보다 작으면 읽기 실수
    _disc = _num(_d.get("discount")) or (_list - _price)
    _end = str(_d.get("sale_end", "") or "").strip().replace(".", "-").replace("/", "-")
    import re as _re
    if not _re.fullmatch(r"\d{4}-\d{2}-\d{2}", _end):
        _end = ""
    return {
        "product_no": "".join(ch for ch in str(_d.get("product_no", "") or "") if ch.isdigit()),
        "barcode": "".join(ch for ch in str(_d.get("barcode", "") or "") if ch.isdigit()),
        "price": _price,
        "product_name": str(_d.get("product_name", "") or "").strip(),
        # 정가·할인·종료일 — 판매가는 정가 기준으로 잡는다. 할인은 기간 한정이라
        #   판매가로 굳히면 할인이 끝난 날부터 손해가 난다.
        "list_price": _list,
        "discount": _disc,
        "sale_end": _end,
    }


def analyze_price_tag(api_key, image_bytes, media_type, *, gemini_key=''):
    """코스트코 가격표 사진 → {product_no, price, product_name}. 반환: (dict, error).

    가격표 값은 제품 원가로 저장되므로 판독 실수 비용이 크다.
    → Gemini로 먼저 읽고, 결과가 수상하면(상품번호 6~7자리 아님 / 가격 0) Claude로 재판독.
    """
    def _suspicious(d):
        return (not d) or d.get("price", 0) <= 0 or not (6 <= len(d.get("product_no", "")) <= 7)

    _out, _g_err = None, ''
    if gemini_key:
        # 가격표는 영수증보다 단순해 flash로 대부분 끝난다.
        #   수상할 때만(번호 6~7자리 아님 / 가격 0) pro로 한 번 더 — Claude 없이도 자력 해결.
        for _gm, _think in ((GEMINI_MODEL, False), (GEMINI_VISION_MODEL, True)):
            _t, _e = gemini_vision(gemini_key, image_bytes, media_type,
                                   _PRICETAG_SYSTEM, _PRICETAG_USER,
                                   model=_gm, thinking=_think,
                                   max_tokens=800 if _think else 600,
                                   feature='pricetag')
            if not _t:
                _g_err = _g_err or f"{_gm}: {_e}"
                continue
            _cand = _parse_price_tag_json(_t)
            if not _cand:
                _g_err = _g_err or f"{_gm}: 응답이 JSON이 아님"
                continue
            if not _suspicious(_cand):
                _cand["_provider"] = "gemini"
                return _cand, None
            _out = _out or _cand          # 수상하지만 유일한 후보로 보관
        if not api_key:
            if _out:
                _out["_provider"] = "gemini"
                return _out, None
            return None, _g_err or "판독 실패"

    _txt, _err = claude_vision(api_key, image_bytes, media_type,
                               _PRICETAG_SYSTEM, _PRICETAG_USER, feature='pricetag')
    if _err or not _txt:
        # Claude 실패 시 Gemini 결과라도 있으면 그걸 반환 (완전 실패보다 낫다)
        if _out:
            _out["_provider"] = "gemini"
            return _out, None
        return None, _err or "빈 응답"
    _c = _parse_price_tag_json(_txt)
    if _c is None:
        if _out:
            _out["_provider"] = "gemini"
            return _out, None
        return None, f"JSON 파싱 실패: {_txt[:120]}"
    _c["_provider"] = "claude"
    return _c, None


_RECEIPT_SYSTEM = (
    "너는 한국 대형마트(코스트코 / 이마트 트레이더스) 영수증 판독 전문가다. "
    "휴대폰으로 찍은 영수증 사진을 보고 JSON으로만 출력한다(설명·마크다운 금지).\n"
    "출력 형식:\n"
    '{"rotate":0,"purchase_date":"YYYY-MM-DD","purchase_time":"HH:MM","store_type":"코스트코|트레이더스",'
    '"store_name":"지점 포함 매장명","total_qty":정수,"qty_subtotals":[정수],"item_kinds":정수,"total_amount":정수,'
    '"discount_amount":정수,"coupon_total":정수,"card_last4":"1234","cash_receipt_no":"승인번호","txn_no":"거래번호",'
    '"approval_no":"카드승인번호","member_no":"회원번호",'
    '"items":[{"product_no":"상품번호","name":"상품명","qty":정수,"unit_price":정수,'
    '"amount":정수,"discount":정수}]}\n'
    "규칙:\n"
    "- rotate: 사진 속 글자가 똑바로 서 있으면 0. 영수증이 **거꾸로(위아래 뒤집혀)** 찍혀 글자가 "
    "뒤집혀 보이면 180, 옆으로 누워 있으면 글자를 바로 세우려고 **시계 방향으로** 돌려야 하는 "
    "각도(90 또는 270). 0이 아니어도 품목은 평소처럼 읽어 넣는다.\n"
    "- purchase_date: **영수증 하단/상단의 '거래일시'(결제한 날짜)**. 2자리 연도는 20xx로. 안 보이면 ''.\n"
    "  ⚠️ 회원카드 만료일(유효기간·만료일·EXPIRE·MEMBER EXP 등)을 구매일자로 쓰면 절대 안 된다. "
    "미래 날짜는 거래일자가 아니다. 거래일시와 만료일이 함께 보이면 **과거/오늘 날짜 쪽**을 쓴다.\n"
    "  ⚠️ 코스트코 영수증 날짜는 **MM/DD/YYYY** 형식이다. 예 `08/05/2026` → 2026-08-05 "
    "(8월 5일, 2026년). **연도 4자리를 그대로** 읽을 것 — 2026을 2023/2020 등으로 바꾸지 말 것.\n"
    "- ⚠️ 아래 예시의 (상품명A) 같은 이름·번호·금액은 **형식 설명용 가짜**다. "
    "결과에는 **사진에 실제로 찍힌 글자만** 쓴다 — 예시 이름을 결과에 쓰면 안 된다.\n"
    "- ⚠️ **영수증 줄 구조 — 가장 중요**: 코스트코 코리아 영수증은 품목 하나가 **두 줄**이다.\n"
    "  첫 줄은 상품명, 둘째 줄은 `상품번호  수량  단가  금액 T` 다.\n"
    "  ```\n"
    "  (상품명A)\n"
    "  1111111     1     10,000      10,000 T\n"
    "  (상품명B)\n"
    "  222222      3      5,000      15,000 T\n"
    "  ```\n"
    "  → 상품번호 1111111 / 상품명 (A 자리에 찍힌 글자 그대로) / 수량 1 / 단가 10000 / 금액 10000\n"
    "  → 상품번호 222222 / 상품명 (B 자리에 찍힌 글자 그대로) / 수량 3 / 단가 5000 / 금액 15000\n"
    "  **수량은 상품번호 바로 오른쪽의 맨 앞 숫자**다. 매장에 따라 `555555  2×  12,000  24,000 T` 처럼 "
    "`2×`·`1x` 로 찍히기도 한다 — ×/x 앞 숫자가 수량이다(qty에는 숫자만).\n"
    "  `** Begin Bottom Of Basket`, `** Bottom Of Basket Item Count 4`, `---- 상품수 소계 : 9` 같은 줄은 "
    "품목이 아니다. 넣지 마라(그 사이에 있는 품목 줄은 평소대로 넣는다).\n"
    "  ⚠️ **'상품수 소계'는 영수증에 여러 번 나올 수 있다** — 바로 위 구간(앞 소계 줄 다음부터)의 "
    "수량 합이다. 예: `소계 : 4` 다음 품목들 뒤에 `소계 : 32` 면 총수량은 4+32=36이다. "
    "소계 값은 나온 순서대로 qty_subtotals에 넣고, **소계를 total_qty로 쓰지 마라**. "
    "소계에 맞추려고 품목 줄을 빼거나 수량을 바꾸지 마라 — 찍힌 그대로 읽는다.\n"
    "  ⚠️ **사진이 기울거나 종이가 휘면** 상품번호가 같은 줄의 수량·금액보다 아래로 처져 "
    "다음 상품명 높이에 보인다. 높이가 아니라 **순서**로 묶어라: 상품명 → 그 아래 첫 상품번호와 "
    "그 오른쪽 수량·단가·금액이 한 품목이다. 상품번호는 품목마다 하나씩 순서대로이고 하나도 "
    "건너뛰거나 밀리지 않는다(마지막 품목 번호가 남거나 첫 품목 번호가 비면 한 칸 밀린 것이다).\n"
    "  상품명은 영수증에 찍힌 글자 그대로 옮긴다 — 아는 다른 상품명으로 바꾸거나 다듬지 마라.\n"
    "  같은 상품이 **따로 두 줄**로 찍히기도 한다(각각 수량 1). 합치지 말고 **줄마다 그대로** 넣어라.\n"
    "- ⚠️ **할인(쿠폰) 줄**: `*** CPN` 이라는 줄이 나오면 **그 다음 두 줄이 할인**이다.\n"
    "  ```\n"
    "  (상품명C)\n"
    "  333333      1     16,000      16,000 T   ← 품목\n"
    "  *** CPN\n"
    "  (상품명C)\n"
    "  5234        1      3,500     - 3,500 T   ← 할인 3,500원\n"
    "  ```\n"
    "  · **마이너스는 금액 앞(`- 3,500 T`)이나 뒤(`5,000-T`)에 붙는다**. 어느 쪽이든 할인이다.\n"
    "  · `*** CPN` 대신 `CPN` 한 단어만 있는 줄도 같다. 예:\n"
    "    `(상품명D) / 444444 1× 20,000 20,000 T / CPN / (상품명D 약칭)IRC / 1351 1× 5,000 5,000-T`\n"
    "    → (상품명D) 1개 20,000원, discount 5000. IRC로 끝나는 줄은 품목이 아니다.\n"
    "  · 할인 줄의 앞 숫자(5234)는 **상품번호가 아니라 쿠폰코드**다. 쿠폰코드는 4~6자리 어느 것이든 될 수 있다 "
    "(예 `699091 1× 4,000 4,000-`). **금액 뒤나 앞에 `-`가 있으면 번호 길이와 상관없이 할인**이다. 이걸 상품번호로 넣으면 있지도 않은 상품이 생긴다. 절대 items에 넣지 마라.\n"
    "  · 할인 줄은 **바로 위 품목의 discount에 양수로** 넣는다. 상품명이 위 품목과 같거나 뒤에 IRC/CPN 이 붙는다.\n"
    "  · 그래서 item_kinds(품목 종수)와 total_qty(총수량)에 할인 줄은 세지 않는다.\n"
    "- 검산(반드시 계산해 보고 답할 것):\n"
    "  · 줄마다 **수량 × 단가 = 금액**. 안 맞으면 수량을 놓친 것이다.\n"
    "  · (품목 금액 합계) − (할인 합계) = **'합계 (VAT 포함)'** 금액.\n"
    "  · 할인 합계 = 영수증 하단 **'쿠폰합계'**.\n"
    "  · 수량 합계 = 영수증 하단 **'총 판매 상품 수'**(없으면 모든 '상품수 소계'의 합).\n"
    "  안 맞으면 줄을 다시 세어라 — 특히 같은 상품의 두 번째 줄을 빠뜨렸는지 확인.\n"
    "- coupon_total: 영수증 하단 **'쿠폰합계'**(또는 COUPON TOTAL) 옆의 **할인 합계 금액**(개수 아님). 예 `쿠폰합계 62,000` → 62000. 없으면 0.\n"
    "- item_kinds: 영수증에 '총 품목 수 : 20'처럼 적혀 있으면 그 숫자를 그대로.\n"
    "- 검산: (품목 금액 합계) − (할인 합계) = total_amount(합계/VAT 포함) 가 되어야 한다. "
    "안 맞으면 할인 줄을 품목으로 잘못 센 것이니 다시 확인할 것.\n"
    "- store_type: 로고/상호에 COSTCO·코스트코면 '코스트코', TRADERS·트레이더스면 '트레이더스'. "
    "판단 불가면 ''.\n"
    "- store_name: '코스트코 상봉점'처럼 매장명+지점. 지점 안 보이면 매장명만.\n"
    "- total_qty: 영수증 하단 **'총 판매 상품 수'**(또는 총수량/수량합계)가 찍혀 있을 때만 그 값. "
    "없으면 0. ('상품수 소계'는 total_qty가 아니다 — qty_subtotals)\n"
    "- qty_subtotals: '상품수 소계 : N' 줄의 N을 나온 순서대로. 없으면 [].\n"
    "- item_kinds: 품목 종수(줄 수).\n"
    "- total_amount: **'합계 (VAT 포함)'** 옆의 최종 결제금액(할인 반영 후). 숫자만.\n"
    "- discount_amount: 할인·쿠폰·즉시할인 합계. 없으면 0. 양수로.\n"
    "- card_last4: 카드번호 마스킹의 **끝 4자리 숫자만**. 현금결제면 ''.\n"
    "- cash_receipt_no: 현금영수증 승인번호(숫자). 없으면 ''.\n"
    "- txn_no: 바코드 옆 `MM/DD/YYYY 13:46 856 9 159 211` 줄에서 **시각 뒤의 숫자 전부**(공백 없이, "
    "예 '8569159211'). 그 줄이 안 보이면 카드 '승인번호:' 뒤 숫자. 둘 다 없으면 ''. "
    "같은 시각에 결제한 다른 영수증을 가려내는 번호다.\n"
    "- approval_no: 카드 결제 '승인번호:' 뒤 숫자만(예 '00272675'). 없으면 ''.\n"
    "- member_no: 위쪽 'MEMBER #' 뒤 숫자만(예 '97934744401'). 없으면 ''.\n"
    "- items: 품목 줄마다 1개. 상품번호(보통 6~7자리)가 있으면 넣고 없으면 ''. "
    "unit_price=단가, amount=금액. 안 보이는 값은 0.\n"
    "- 흐리거나 잘려서 안 보이는 값은 절대 지어내지 말고 빈 문자열/0으로 둔다."
)


_RECEIPT_USER = (
    "이 영수증에서 구매일자·매장(코스트코/트레이더스)·구매수량·구매금액·할인금액·"
    "카드 끝 4자리·현금영수증 승인번호와 품목 내역을 읽어 JSON으로 출력해줘."
)


def _parse_receipt_json(txt):
    """영수증 판독 응답(JSON 문자열) → 정규화 dict. 실패 시 None.

    dict = {purchase_date, purchase_time, store_type, store_name, total_qty,
            item_kinds, total_amount, discount_amount, card_last4,
            cash_receipt_no, items:[{상품번호,상품명,수량,단가,금액,할인}]}
    """
    _d = _extract_json(txt, where='receipt(영수증 판독)')
    if _d is None:
        return None

    def _num(v):
        _s = str(v if v is not None else "").replace(",", "").replace("원", "").strip()
        _s = _s.rstrip("Tt ").strip().rstrip("xX×* ").strip()   # 수량 '2×'·'2x'
        if _s.endswith("-"):                   # '5,000-T' — 마이너스가 뒤에 붙은 할인
            _s = "-" + _s[:-1].strip()
        try:
            return int(float(_s or 0))
        except (TypeError, ValueError):
            return 0

    _store = str(_d.get("store_type", "") or "").strip()
    if "트레이더스" in _store or "TRADERS" in _store.upper():
        _store = "트레이더스"
    elif "코스트코" in _store or "COSTCO" in _store.upper():
        _store = "코스트코"

    # 할인 줄을 품목으로 잘못 읽는 경우가 잦다(코스트코 영수증은 '-3,000' 형태).
    #   → 품목에서 빼고 할인으로 돌린다. 안 그러면 품목합·수량·종수가 전부 부풀어
    #     자가검증이 매번 불일치로 뜬다.
    #   10/27 부산점 영수증: 쿠폰 줄이 `스니커즈 펀IRC / 1351 1x 5,000 5,000-T` 로 찍혀
    #   (마이너스가 금액 '뒤', 이름 끝 IRC, 번호 4자리) 할인으로 안 걸러지고 없는 상품
    #   '스니커즈 펀IRC'가 생겼다. 쿠폰코드는 4자리(1351·5234)라 4자리 이하 번호도 할인으로 본다.
    #   걸러낸 할인은 **바로 위 품목**의 할인에 붙인다 — 영수증 전체 할인으로만 두면
    #   그 품목이 정가로 청구된다.
    _DISCOUNT_WORDS = ('할인', '쿠폰', '세일', 'DISCOUNT', 'COUPON', 'SALE', 'SAVING', '즉시',
                       'IRC', 'CPN')
    _items = []
    _extra_discount = 0
    for _it in (_d.get("items") or []):
        _name = str(_it.get("name", "") or "").strip()
        if not _name:
            continue
        _q = _num(_it.get("qty")) or 1
        _up = _num(_it.get("unit_price"))
        _amt = _num(_it.get("amount")) or _q * _up
        _upper = _name.upper()
        _pno = "".join(ch for ch in str(_it.get("product_no", "") or "") if ch.isdigit())
        _is_disc = (any(_w in _name or _w in _upper for _w in _DISCOUNT_WORDS)
                    or _amt < 0 or _up < 0)
        # 11/10 부산점: 쿠폰코드가 5자리(18351·20686)이고 이름도 IRC 없이 위 품목과 같게
        # 찍혔다(`용담삼면900G / 20686 1x 2,400 2,400-T`). AI가 마이너스를 빠뜨리면 없는
        # 상품이 된다. 5자리 상품번호(43607 케이크 등)도 진짜로 있으니, **바로 위 품목과
        # 이름 앞 3글자가 같고 금액이 더 작을 때만** 할인으로 본다.
        # 11/11: 4자리도 같은 규칙 — 예전엔 4자리면 무조건 쿠폰으로 봐서 진짜 상품
        # `CHOCMOD 트러플 / 3379 1x 26,490`이 위 품목(한우불고기)의 할인 26,490원이 됐다.
        # 11/17 부산점: 쿠폰코드가 **6자리**(699091·679391·660319·627955·661470)인 영수증이
        # 왔다 — 5자리 이하만 보던 규칙을 빠져나가 할인 4,000·5,000원이 '구매'로 더해졌다.
        # 6자리 이상은 진짜 상품번호와 구별이 더 어려우니 조건을 하나 더 건다: 수량 1에
        # 금액이 100원 단위로 딱 떨어질 것(할인은 4,000·3,100처럼 떨어지고, 코스트코
        # 판매가는 거의 ~90원으로 끝난다).
        if not _is_disc and _pno and _items:
            _pv = _items[-1]
            _k = lambda x: "".join(ch for ch in str(x) if ch.isalnum())[:3]
            if (_k(_name) and _k(_name) == _k(_pv["상품명"])
                    and 0 < _amt < (_pv["금액"] or 0)
                    and (len(_pno) <= 5 or (_q == 1 and _amt % 100 == 0))):
                _is_disc = True
        if _is_disc:
            _dv = abs(_amt) or abs(_up) * max(1, _q)
            # AI가 위 품목 discount에도 넣고 할인 줄도 따로 낸 경우는 두 번 빼지 않는다
            if _items and _items[-1]["할인"] != _dv:
                _items[-1]["할인"] += _dv
            elif not _items:
                _extra_discount += _dv
            continue
        _items.append({
            "상품번호": "".join(ch for ch in str(_it.get("product_no", "") or "") if ch.isdigit()),
            "상품명": _name,
            "수량": _q,
            "단가": _up,
            "금액": _amt,
            "할인": abs(_num(_it.get("discount"))),
        })

    _date = str(_d.get("purchase_date", "") or "").strip()[:10]
    # 날짜 오독이 두 갈래로 나온다:
    #   ① 회원카드 만료일을 구매일자로 (예: 2027-02-01) → 미래
    #   ② 연도만 틀리게 (예: 08/05/2026을 2023-08-05로) → 아주 먼 과거
    # 영수증 사진은 보통 당일~며칠 내라, 미래거나 400일 넘게 과거면 오독으로 본다.
    # ②는 월·일은 맞는 경우가 대부분이라 **월·일은 두고 연도만** 가장 가까운 과거로 당긴다.
    _date_note = ''
    try:
        if _date:
            _dt = datetime.strptime(_date, "%Y-%m-%d")
            _now = datetime.now()
            if _dt > _now + timedelta(days=1):
                _date_note = _date
                _date = _now.strftime("%Y-%m-%d")
            elif (_now - _dt).days > 400:
                _date_note = _date
                _y = _now.year
                try:
                    _cand = _dt.replace(year=_y)
                except ValueError:            # 2/29 등
                    _cand = _dt.replace(year=_y, day=28)
                if _cand > _now + timedelta(days=1):
                    _cand = _cand.replace(year=_y - 1)
                _date = _cand.strftime("%Y-%m-%d")
    except ValueError:
        pass
    _date, _sw = _swap_md_if_recent(_date)
    if _sw:
        _date_note = _date_note or _sw
    _rot = _num(_d.get("rotate"))
    return {
        "_rotate": _rot if _rot in (90, 180, 270) else 0,
        "purchase_date": _date,
        "_date_fixed_from": _date_note,   # 만료일을 읽었던 원본값 (있으면 검증에서 알림)
        "purchase_time": str(_d.get("purchase_time", "") or "").strip()[:5],
        "store_type": _store,
        "store_name": str(_d.get("store_name", "") or "").strip(),
        "total_qty": _num(_d.get("total_qty")) or sum(i["수량"] for i in _items),
        "qty_subtotals": ([_num(x) for x in _d.get("qty_subtotals") if _num(x) > 0]
                          if isinstance(_d.get("qty_subtotals"), list) else []),
        "item_kinds": _num(_d.get("item_kinds")) or len(_items),
        "total_amount": _num(_d.get("total_amount")),
        "discount_amount": abs(_num(_d.get("discount_amount"))) + _extra_discount,
        "card_last4": "".join(ch for ch in str(_d.get("card_last4", "") or "")
                              if ch.isdigit())[-4:],
        "cash_receipt_no": "".join(ch for ch in str(_d.get("cash_receipt_no", "") or "")
                                   if ch.isdigit()),
        "txn_no": "".join(ch for ch in str(_d.get("txn_no", "") or "") if ch.isdigit()),
        "approval_no": "".join(ch for ch in str(_d.get("approval_no", "") or "") if ch.isdigit()),
        "member_no": "".join(ch for ch in str(_d.get("member_no", "") or "") if ch.isdigit()),
        "items": _items,
    }


def validate_receipt(data, tolerance=1):
    """영수증 판독 결과 자가검증 — 영수증에 내장된 체크섬으로 판독 오류를 잡는다.

    영수증은 (품목 금액 합계 − 할인 = 결제금액), (품목 수량 합계 = 총수량),
    (품목 줄 수 = 품목 종수)라는 관계가 항상 성립한다. 이게 깨지면 AI가 숫자를
    잘못 읽었거나 지어냈다는 신호다.

    반환: (ok, issues). ok=False = 금액/수량이 안 맞는 '심각' 오류 → 재판독 대상.
    """
    import re as _re
    if not data:
        return False, ["판독 결과 없음"]
    _issues, _critical = [], False
    _items = data.get("items") or []
    if not _items:
        return False, ["품목 내역을 하나도 못 읽음"]

    _sum_amt = sum(int(i.get("금액") or 0) for i in _items)
    _sum_disc = sum(int(i.get("할인") or 0) for i in _items)
    _sum_qty = sum(int(i.get("수량") or 0) for i in _items)
    _total = int(data.get("total_amount") or 0)
    _disc = int(data.get("discount_amount") or 0)

    if _total > 0:
        # 할인이 품목별로 찍히는 영수증 / 합계로만 찍히는 영수증이 섞여 있어 둘 다 허용
        _cands = (_sum_amt, _sum_amt - _disc, _sum_amt - _sum_disc,
                  _sum_amt - _disc - _sum_disc)
        if not any(abs(_total - c) <= tolerance for c in _cands):
            _issues.append(f"금액 불일치 — 품목합 {_sum_amt:,}원"
                           f"(할인 {max(_disc, _sum_disc):,}원) vs 결제금액 {_total:,}원")
            _critical = True
    else:
        _issues.append("결제금액(합계)을 못 읽음")
        _critical = True

    _tq = int(data.get("total_qty") or 0)
    # '상품수 소계'가 여러 번 찍힌 영수증(11/10 부산점: 소계 4 + 소계 32 = 36개)은 AI가 소계 하나를
    # 총수량으로 쓰기 쉽다 — 그러면 맞게 읽어도 매번 불일치로 떠 재판독·조각 판독을 돌고, 더 나쁜
    # 결과로 바뀌기도 했다. 소계들의 합이 품목 수량 합과 맞으면 그걸 정답으로 본다.
    _subs = [int(x or 0) for x in (data.get("qty_subtotals") or []) if int(x or 0) > 0]
    _sub_ok = bool(_subs) and sum(_subs) == _sum_qty
    if _tq and _sum_qty and _tq != _sum_qty and not _sub_ok:
        _issues.append(f"수량 불일치 — 품목합 {_sum_qty}개 vs 총수량 {_tq}개"
                       + (f"(소계 {'+'.join(map(str, _subs))}={sum(_subs)})" if _subs else ""))
        _critical = True
    elif _subs and _sum_qty and not _sub_ok:
        _issues.append(f"수량 불일치 — 품목합 {_sum_qty}개 vs 상품수 소계 합 "
                       f"{'+'.join(map(str, _subs))}={sum(_subs)}개")
        _critical = True

    _kinds = int(data.get("item_kinds") or 0)
    if _kinds and _kinds != len(_items):
        _issues.append(f"품목 수 불일치 — 읽은 {len(_items)}종 vs 표기 {_kinds}종")

    for _i in _items:
        _q = int(_i.get("수량") or 0)
        _u = int(_i.get("단가") or 0)
        _a = int(_i.get("금액") or 0)
        if _q and _u and _a and abs(_q * _u - _a) > tolerance:
            _issues.append(f"'{str(_i.get('상품명', ''))[:16]}' "
                           f"단가×수량({_q * _u:,}) ≠ 금액({_a:,})")

    _fixed_from = str(data.get("_date_fixed_from") or "")
    if _fixed_from:
        _issues.append(f"구매일자를 {_fixed_from}(으)로 읽어 {data.get('purchase_date') or '오늘'}로 "
                       f"바로잡음 — 날짜를 확인하세요")

    _dt_s = str(data.get("purchase_date") or "")
    if not _re.match(r"^\d{4}-\d{2}-\d{2}$", _dt_s):
        _issues.append("구매일자를 못 읽음")
    else:
        try:
            if datetime.strptime(_dt_s, "%Y-%m-%d") > datetime.now() + timedelta(days=1):
                _issues.append(f"미래 날짜({_dt_s})")
        except Exception:
            _issues.append(f"구매일자 이상({_dt_s})")

    return (not _critical), _issues


def prep_receipt_image(image_bytes, media_type):
    """영수증 사진 전처리 — 회전 보정 + 흑백 + 대비 확장 + 선명화.

    폰으로 찍은 감열지 영수증은 (1) 종이가 누렇고 잉크가 흐려 대비가 낮고
    (2) 손그림자·형광등 반사로 밝기가 고르지 않다. 컬러 그대로 축소하면
    작은 숫자가 뭉개져 6과 8, 3과 9를 뒤바꿔 읽는다.
    흑백으로 바꿔 대비를 끝까지 늘리고 윤곽을 세우면 같은 해상도에서도
    숫자 획이 살아난다. 실패해도 원본을 그대로 돌려주므로 안전하다.
    반환: (bytes, media_type)
    """
    try:
        from PIL import Image, ImageOps, ImageFilter
        import io as _io
        with Image.open(_io.BytesIO(image_bytes)) as im0:
            im = ImageOps.exif_transpose(im0) or im0
            im = im.convert("L")
            im = ImageOps.autocontrast(im, cutoff=1)
            im = im.filter(ImageFilter.UnsharpMask(radius=1.6, percent=140, threshold=3))
            buf = _io.BytesIO()
            im.convert("RGB").save(buf, "JPEG", quality=92)
            return buf.getvalue(), "image/jpeg"
    except Exception:
        return image_bytes, media_type


def crop_receipt_paper(image_bytes, media_type):
    """사진에서 **영수증 종이만** 잘라 낸다. 반환: (bytes, media_type) — 못 찾으면 원본.

    11/11 '상품명이 엉망': 폰 사진(3213×5712)을 긴 변 1568px로 줄여 AI에 보내는데,
    나무 책상·자·키보드까지 함께 찍혀 영수증은 가로의 절반뿐이었다. 한글 한 글자가
    10px 남짓으로 뭉개져 AI가 모양만 비슷한 글자로 지어냈다('파마산치즈'→'바나나 라 질',
    '미니당근'→'마니쉬드'). 숫자는 단순해서 읽혔고 검산은 숫자만 보니 그대로 통과했다.
    종이만 남기면 같은 크기로 줄여도 글자가 두 배쯤 커진다.

    종이는 사진에서 가장 넓게 이어진 **밝은 세로 띠**다(감열지는 거의 흰색).
    """
    try:
        from PIL import Image, ImageOps
        import io as _io
        with Image.open(_io.BytesIO(image_bytes)) as im0:
            im = ImageOps.exif_transpose(im0) or im0
            g = ImageOps.autocontrast(im.convert("L"), cutoff=2)
            W, H = g.size
            sw = 240
            sh = max(1, round(H * sw / W))
            s = g.resize((sw, sh))
            px = s.load()

            def band(vals, lo=0.55):
                best, cur = (0, 0), None
                for i, v in enumerate(vals + [0]):
                    if v >= lo and cur is None:
                        cur = i
                    elif v < lo and cur is not None:
                        if i - cur > best[1] - best[0]:
                            best = (cur, i)
                        cur = None
                return best
            # 기준 150·30%: 종이 가장자리는 자·손 그림자로 어둡다 — 200으로 잡으면 상품번호가 찍힌
            # 왼쪽 끝이 잘렸다(11/11 실사진). 나무 책상(중앙값 40~100)과는 충분히 갈린다.
            cols = [sum(1 for y in range(sh) if px[x, y] >= 150) / sh for x in range(sw)]
            x0, x1 = band(cols, 0.3)
            if x1 - x0 < sw * 0.15:
                return image_bytes, media_type
            rows = [sum(1 for x in range(x0, x1) if px[x, y] >= 150) / (x1 - x0) for y in range(sh)]
            y0, y1 = band(rows, 0.3)
            if y1 - y0 < sh * 0.2:
                y0, y1 = 0, sh
            padx, pady = (x1 - x0) * 0.08, (y1 - y0) * 0.02
            box = (max(0, int((x0 - padx) * W / sw)), max(0, int((y0 - pady) * H / sh)),
                   min(W, int((x1 + padx) * W / sw)), min(H, int((y1 + pady) * H / sh)))
            if (box[2] - box[0]) * (box[3] - box[1]) > W * H * 0.85:
                return image_bytes, media_type            # 이미 종이가 대부분 — 그대로
            out = im.convert("RGB").crop(box)
            buf = _io.BytesIO()
            out.save(buf, "JPEG", quality=92)
            return buf.getvalue(), "image/jpeg"
    except Exception:
        return image_bytes, media_type


def detect_receipt_flip(image_bytes):
    """영수증이 **위아래 뒤집혀** 찍혔으면 180, 아니면 0 — AI 없이 글줄 정렬로 판단한다.

    11/17 '상품명 오류가 또 많다': 부산점 영수증이 종이째 거꾸로 찍혀 왔다. 뒤집힘은
    AI가 rotate로 알려 줄 때만 세웠는데, AI가 놓치면 뒤집힌 한글을 그대로 읽어
    상품명을 지어냈다(숫자는 맞아 검산도 통과). 그래서 AI 전에 사진만 보고 세운다.

    코스트코 영수증의 짧은 줄(상품명)은 **왼쪽 정렬**이고 긴 줄(번호…금액)은 폭을 다 쓴다.
    뒤집히면 짧은 줄이 오른쪽에 붙는다. 얇은 가로 띠마다 잉크의 왼끝·오른끝을 재서
    짧은 띠가 근처 긴 띠의 왼끝에 맞는지 오른끝에 맞는지 센다(기울어도 근처끼리만 비교).
    실사진 10장(뒤집힘 3장 포함)과 그 180° 회전본에서 모두 맞았다. 애매하면 0.
    """
    try:
        from PIL import Image, ImageOps
        import io as _io
        with Image.open(_io.BytesIO(image_bytes)) as im0:
            im = ImageOps.exif_transpose(im0) or im0
            g = ImageOps.autocontrast(im.convert("L"), cutoff=2)
        W, H = g.size
        sw = 900
        sh = max(1, round(H * sw / W))
        g = g.resize((sw, sh))
        # 종이 = 밝은 픽셀이 절반 가까이인 열이 가장 넓게 이어진 띠(자·책상 제외)
        br = g.point(lambda v: 255 if v >= 200 else 0)
        cols = [br.crop((x, 0, x + 1, sh)).histogram()[255] / sh for x in range(sw)]
        best, cur = (0, 0), None
        for i, v in enumerate(cols + [0]):
            if v >= 0.45 and cur is None:
                cur = i
            elif v < 0.45 and cur is not None:
                if i - cur > best[1] - best[0]:
                    best = (cur, i)
                cur = None
        x0, x1 = best
        if x1 - x0 < sw * 0.12:
            return 0
        m = int((x1 - x0) * 0.03)               # 종이 가장자리 그림자 제외
        ink = g.crop((x0 + m, 0, x1 - m, sh)).point(lambda v: 255 if v < 110 else 0)
        pw = ink.size[0]
        bands = []
        for y in range(0, sh - 5, 5):           # 한 줄 높이보다 얇은 띠
            strip = ink.crop((0, y, pw, y + 5))
            bb = strip.getbbox()
            if bb and strip.histogram()[255] >= 6:
                bands.append((y, bb[0], bb[2]))
        longs = [b for b in bands if b[2] - b[1] > pw * 0.7]
        if len(longs) < 10:
            return 0
        tol = pw * 0.04
        la = ra = 0
        for y, l, r in bands:
            if r - l > pw * 0.55:
                continue
            near = [b for b in longs if abs(b[0] - y) <= 80]
            if len(near) < 2:
                continue
            L = sorted(b[1] for b in near)[len(near) // 2]
            R = sorted(b[2] for b in near)[len(near) // 2]
            if abs(l - L) <= tol and abs(r - R) > tol * 3:
                la += 1
            elif abs(r - R) <= tol and abs(l - L) > tol * 3:
                ra += 1
        return 180 if (ra >= 8 and ra >= 2 * la + 4) else 0
    except Exception:
        return 0


def rotate_receipt_image(image_bytes, media_type, deg):
    """사진을 시계 방향으로 deg도 돌린다. 반환: (bytes, media_type) 또는 실패 시 None.

    11/10 부산점 영수증이 종이째 **거꾸로** 찍혀 왔다. EXIF 회전은 폰이 기록한 방향만
    고치므로 이런 사진은 뒤집힌 채 AI에 갔고, AI가 아래→위로 읽어 쿠폰 할인이 엉뚱한
    품목에 붙고(할인 줄은 품목 '다음'에 오는데 순서가 뒤집힘) 조각 판독도 순서가 꼬였다.
    """
    try:
        from PIL import Image
        import io as _io
        with Image.open(_io.BytesIO(image_bytes)) as im0:
            im = im0.convert("RGB").rotate(-int(deg), expand=True)   # PIL은 반시계
            buf = _io.BytesIO()
            im.save(buf, "JPEG", quality=92)
            return buf.getvalue(), "image/jpeg"
    except Exception:
        return None


def receipt_tiles(image_bytes, media_type, max_edge=1568, overlap=0.14, max_tiles=4):
    """긴 영수증을 세로로 겹쳐 자른 조각들로 나눈다. 반환: [(bytes, media_type), ...]

    핵심 문제: 코스트코 영수증은 세로로 아주 길다(폰 사진 3000~4000px).
    통째로 1568px에 맞춰 줄이면 글자 높이가 30px에서 12px로 떨어져 판독
    한계선 아래로 내려간다. 품목이 많을수록 더 심하다.
    세로로 2~4조각을 내면 조각마다 1568px을 다 쓰므로 글자가 2~3배 커진다.
    조각 경계에서 품목 줄이 잘리지 않도록 14%를 겹쳐 자르고,
    합칠 때 중복을 지운다.

    자를 필요가 없으면(짧거나 가로로 넓으면) 빈 리스트를 돌려준다 — 통판독으로 충분.
    """
    try:
        from PIL import Image, ImageOps
        import io as _io
        with Image.open(_io.BytesIO(image_bytes)) as im0:
            im = ImageOps.exif_transpose(im0) or im0
            im = im.convert("RGB")
            w, h = im.size
            if h < w * 1.5 or h <= max_edge * 1.25:
                return []                      # 세로로 길지 않거나 이미 작다
            n = min(max_tiles, max(2, int(round(h / float(max_edge)))))
            step = h / float(n)
            pad = step * overlap
            out = []
            for i in range(n):
                top = max(0, int(step * i - pad))
                bot = min(h, int(step * (i + 1) + pad))
                t = im.crop((0, top, w, bot))
                tw, th = t.size
                sc = min(1.0, max_edge / float(max(tw, th)))
                if sc < 1.0:
                    t = t.resize((max(1, round(tw * sc)), max(1, round(th * sc))),
                                 Image.LANCZOS)
                buf = _io.BytesIO()
                t.save(buf, "JPEG", quality=92)
                out.append((buf.getvalue(), "image/jpeg"))
            return out
    except Exception:
        return []


_TILE_USER = (
    "이 사진은 **긴 영수증을 세로로 자른 조각**이다. 여기 보이는 품목 줄만 빠짐없이 읽어라. "
    "잘려서 반만 보이는 줄은 넣지 마라. "
    "구매일자·매장·합계·총수량 등 헤더/푸터 값은 이 조각에 보일 때만 채우고 "
    "안 보이면 빈 문자열이나 0으로 둔다."
)


def _same_line(a, b):
    """조각 겹침 구간에서 같은 영수증 줄인가 — 번호가 둘 다 있으면 번호+금액, 없으면 이름+금액."""
    _na, _nb = str(a.get("상품번호") or ""), str(b.get("상품번호") or "")
    _aa, _ab = int(a.get("금액") or 0), int(b.get("금액") or 0)
    if _aa and _ab and _aa != _ab:
        return False
    if _na and _nb:
        if _na == _nb:
            return True
        # 두 조각에서 번호를 한 자리 다르게 읽은 같은 줄(11/11: 이어진 세 줄이 수량 2로
        # 나옴 — 겹친 줄이 안 지워진 뒤 번호 교정으로 같은 번호가 돼 수량이 더해졌다).
        # 금액까지 같을 때만 같은 줄로 본다.
        return bool(_aa and _ab and len(_na) == len(_nb)
                    and sum(x != y for x, y in zip(_na, _nb)) <= 1)
    return str(a.get("상품명") or "").replace(" ", "") == str(b.get("상품명") or "").replace(" ", "")


def _merge_tile_results(parts):
    """조각별 판독 결과를 하나로 합친다. 겹친 구간의 중복 품목은 지운다.

    같은 품목이 두 조각에 걸쳐 나오므로 (상품번호·상품명·수량·금액)이 같으면
    같은 줄로 본다. 다만 영수증에는 **똑같은 품목을 두 번 산 줄**도 실제로
    있으므로, 바로 앞 조각의 꼬리에서 본 것만 중복으로 처리한다.
    """
    if not parts:
        return None
    _out = {"items": []}
    for _idx, _d in enumerate(parts):
        if not _d:
            continue
        for _k in ("purchase_date", "purchase_time", "store_type", "store_name",
                   "card_last4", "cash_receipt_no", "txn_no", "approval_no", "member_no"):
            if not _out.get(_k) and _d.get(_k):
                _out[_k] = _d[_k]
        for _k in ("total_amount", "discount_amount", "coupon_total",
                   "total_qty", "item_kinds"):
            if not _out.get(_k) and int(_d.get(_k) or 0):
                _out[_k] = int(_d[_k])
        _its = list(_d.get("items") or [])
        if _idx and _out["items"]:
            # 앞 조각 꼬리 ↔ 이 조각 머리(겹친 구간)에서 같은 줄을 1:1로 지운다.
            # ⚠️ 전에는 상품명까지 같아야 같은 줄로 봤다 — 두 조각에서 이름을 조금만
            #    다르게 읽어도('LOTTE 빼빼로'/'롯데빼빼로') 중복이 안 지워져 그 품목
            #    수량이 두 배가 됐다. 번호가 있으면 번호+금액으로만 맞춘다.
            #    한 번 짝지은 줄은 다시 쓰지 않아, 같은 상품을 따로 두 줄 산 것은 남는다.
            _win = max(3, int(round(len(_its) * 0.35)))
            _tail = list(range(max(0, len(_out["items"]) - _win), len(_out["items"])))
            _used, _drop = set(), set()
            for _j, _it in enumerate(_its[:_win]):
                for _t in _tail:
                    if _t not in _used and _same_line(_out["items"][_t], _it):
                        _used.add(_t)
                        _drop.add(_j)
                        break
            _its = [x for _j, x in enumerate(_its) if _j not in _drop]
        _out["items"].extend(_its)
    return _out if _out["items"] else None


def repair_receipt_math(data, tolerance=1):
    """단가×수량 ≠ 금액인 줄을 금액 기준으로 바로잡는다.

    영수증에서 **금액이 가장 크고 진하게** 찍히고 단가는 작게 찍힌다.
    그래서 셋 중 하나가 틀렸다면 틀린 쪽은 대개 단가다.
    금액÷수량이 정수로 떨어지면 그 값을 단가로 고친다(떨어지지 않으면 손대지 않는다).
    청구는 단가로 계산되므로 이 한 줄이 매입가를 통째로 어긋나게 한다.
    반환: 고친 줄 수
    """
    if not data:
        return 0
    _n = 0
    for _i in (data.get("items") or []):
        _q = int(_i.get("수량") or 0)
        _u = int(_i.get("단가") or 0)
        _a = int(_i.get("금액") or 0)
        if not (_q and _a) or abs(_q * _u - _a) <= tolerance:
            continue
        # 수량 1로 읽었는데 금액이 단가로 딱 나눠떨어지면 개수를 놓친 것이다.
        # (`2x 18,395  36,790` 을 1개 36,790원으로 뭉개는 오독이 실제로 있었다)
        # 이걸 놓치면 단가가 배로 뛰어 그 사용자에게 두 배로 청구된다.
        if _q == 1 and _u and _a > _u and _a % _u == 0:
            _i["수량"] = _a // _u
        elif _a % _q == 0:
            _i["단가"] = _a // _q
        elif _u and _a == 0:
            _i["금액"] = _q * _u
        else:
            continue
        # 어느 쪽이 틀렸는지 모르고 고친 줄 — 상품DB 매입가로 한 번 더 검산한다
        # (receipt_settle._fix_by_catalog)
        _i["_수정"] = True
        _n += 1
    return _n


def _parse_receipt_whole(api_key, image_bytes, media_type, max_tokens=4000, *, gemini_key=''):
    """코스트코/트레이더스 영수증 사진 → 매입 정보 dict. 반환: (dict, error).

    비용/정확도 전략: Gemini로 먼저 읽고 validate_receipt로 자가검증 →
      · 검증 통과 → 그대로 채택 (판독 비용 약 1/5)
      · 검증 실패 → Claude로 재판독해 더 나은 쪽 채택
    선명한 사진은 대부분 Gemini에서 끝나고, 흐린 사진만 Claude가 받는다.

    결과 dict 부가 키: _provider('gemini'|'claude') · _check(경고 목록) · _verified(bool)
    영수증은 글씨가 작고 세로로 길어 축소 상한을 1568px로 둔다(가격표보다 크게).
    """
    def _tag(d, prov, issues, ok):
        d["_provider"] = prov
        d["_check"] = issues
        d["_verified"] = ok
        return d

    _g_data, _g_err = None, ''
    if gemini_key:
        # 11/23 비용: flash(싸고 빠름) → pro(정확·thinking) 순. 예전엔 pro를 먼저 불러
        #   영수증 한 장이 pro thinking 여러 번이 됐다. 검산을 통과하면 거기서 끝낸다.
        # 둘 다 검산을 못 넘기면 '경고가 더 적은 쪽'을 후보로 남긴다.
        _g_iss = None
        for _gm, _think in ((GEMINI_MODEL, False), (GEMINI_VISION_MODEL, True)):
            _gt, _e = gemini_vision(gemini_key, image_bytes, media_type, _RECEIPT_SYSTEM,
                                    _RECEIPT_USER, max_tokens=max_tokens, max_edge=1568,
                                    model=_gm, thinking=_think, feature='receipt')
            if not _gt:
                _g_err = _g_err or f"{_gm}: {_e}"
                continue
            _cand = _parse_receipt_json(_gt)
            if not _cand:
                _g_err = _g_err or f"{_gm}: 응답이 JSON이 아님"
                continue
            _cok, _ciss = validate_receipt(_cand)
            if int(_cand.get("_rotate") or 0):
                # 사진이 뒤집혀/누워 있다 — 이 사진으로 flash·Claude를 더 돌려 봐야 헛수고다.
                #   바로 돌려주고 parse_receipt_photo가 세워서 다시 읽는다(11/11 속도 개선).
                return _tag(_cand, 'gemini', _ciss, _cok), None
            if _cok:
                return _tag(_cand, 'gemini', _ciss, True), None
            if _g_data is None or len(_ciss) < len(_g_iss or []):
                _g_data, _g_iss = _cand, _ciss
        if not api_key:
            if _g_data:
                return _tag(_g_data, 'gemini', _g_iss or [], False), None
            return None, _g_err or "판독 실패"

    if not api_key:
        return None, "AI 키 없음 (설정 탭 > 🤖 AI 설정에서 Gemini 또는 Claude 키 등록)"

    _txt, _err = claude_vision(api_key, image_bytes, media_type, _RECEIPT_SYSTEM,
                               _RECEIPT_USER, max_tokens=max_tokens, max_edge=1568,
                               feature='receipt')
    _c_data = _parse_receipt_json(_txt) if _txt else None
    if _c_data is None:
        if _g_data is not None:   # Claude 실패 → 검증 못 넘긴 Gemini 결과라도 돌려준다
            _gok, _giss = validate_receipt(_g_data)
            return _tag(_g_data, 'gemini', _giss, _gok), None
        # Gemini도 실패했다면 두 오류를 함께 보여준다 — Claude 오류만 뜨면
        # "Gemini 키를 넣었는데 왜 Claude 오류가?"를 진단할 수 없다.
        _c_msg = _err or (f"JSON 파싱 실패: {_txt[:200]}" if _txt else "빈 응답")
        if gemini_key and _g_err:
            return None, f"Gemini 실패({_g_err}) · Claude 실패({_c_msg})"
        return None, _c_msg

    _cok, _ciss = validate_receipt(_c_data)
    if _g_data is not None and not _cok:
        # 둘 다 검증 실패 → 경고가 적은 쪽 채택 (동률이면 Claude)
        _gok, _giss = validate_receipt(_g_data)
        if _gok or len(_giss) < len(_ciss):
            return _tag(_g_data, 'gemini', _giss, _gok), None
    _d = _tag(_c_data, 'claude', _ciss, _cok)
    if gemini_key:
        # 왜 Gemini가 아니라 Claude로 읽었는지 화면에 남긴다(검증만 못 넘긴 경우 포함)
        _why = _g_err or ('Gemini 판독이 검산을 못 넘김' if _g_data is not None else '')
        if _why:
            _d["_check"] = list(_d.get("_check") or []) + [f"Gemini 대신 Claude로 읽음 — {str(_why)[:160]}"]
    return _d, None



def _read_one_tile(api_key, gemini_key, b, mt, max_tokens):
    """조각 1장 판독 — Gemini 우선, 없거나 실패하면 Claude."""
    if gemini_key:
        # 11/23 비용: 조각은 글자가 2~3배 커서 flash로 충분하다(예전엔 조각마다 pro thinking)
        _t, _e = gemini_vision(gemini_key, b, mt, _RECEIPT_SYSTEM, _TILE_USER,
                               max_tokens=max_tokens, max_edge=1568,
                               model=GEMINI_MODEL, thinking=False,
                               feature='receipt')
        _d = _parse_receipt_json(_t) if _t else None
        if _d:
            return _d
    if api_key:
        _t, _e = claude_vision(api_key, b, mt, _RECEIPT_SYSTEM, _TILE_USER,
                               max_tokens=max_tokens, max_edge=1568, feature='receipt')
        return _parse_receipt_json(_t) if _t else None
    return None


def in_user_thread(fn):
    """스레드로 돌릴 함수 — 부른 스레드의 AI 사용자(사용량 귀속)를 새 스레드에도 넘긴다."""
    _u = current_user()

    def _run(*a, **k):
        set_current_user(_u)
        return fn(*a, **k)
    return _run


# ── 판독 결과 캐시 — 같은 사진을 다시 올리면(초기화·재업로드) 바로 돌려준다 ──
#   검산을 통과한 결과만 둔다. '🔄 다시 판독'은 use_cache=False로 새로 읽는다.
#   프롬프트가 바뀌면 키가 달라져 옛 결과를 쓰지 않는다.
_RCACHE_DAYS = 14
_RCACHE_VER = 'flip-1117'   # 11/17: 뒤집힌 채 읽어 검산만 통과한 옛 결과를 버린다


def _rcache_key(image_bytes):
    import hashlib
    # 판독 방식이 바뀌면 _RCACHE_VER를 올려 옛 결과를 버린다
    return hashlib.sha1(bytes(image_bytes) + _RECEIPT_SYSTEM.encode('utf-8')
                        + _RCACHE_VER.encode()).hexdigest()


def _rcache_conn():
    from db_core import get_auth_db
    c = get_auth_db()
    c.execute("CREATE TABLE IF NOT EXISTS receipt_parse_cache (k TEXT PRIMARY KEY, "
              "data_json TEXT NOT NULL, created_at TEXT DEFAULT '')")
    return c


def _rcache_get(key):
    try:
        c = _rcache_conn()
        try:
            cut = (datetime.now() - timedelta(days=_RCACHE_DAYS)).strftime('%Y-%m-%d %H:%M:%S')
            r = c.execute("SELECT data_json FROM receipt_parse_cache WHERE k=? AND created_at>=?",
                          (key, cut)).fetchone()
        finally:
            c.close()
        return json.loads(r[0]) if r else None
    except Exception:
        return None


def _rcache_put(key, data):
    try:
        c = _rcache_conn()
        try:
            now = datetime.now()
            c.execute("INSERT OR REPLACE INTO receipt_parse_cache (k, data_json, created_at) VALUES (?,?,?)",
                      (key, json.dumps(data, ensure_ascii=False, default=str),
                       now.strftime('%Y-%m-%d %H:%M:%S')))
            c.execute("DELETE FROM receipt_parse_cache WHERE created_at<?",
                      ((now - timedelta(days=_RCACHE_DAYS)).strftime('%Y-%m-%d %H:%M:%S'),))
            c.commit()
        finally:
            c.close()
    except Exception:
        pass


def parse_receipt_photos(api_key, imgs, *, gemini_key='', use_cache=True, on_done=None,
                         max_workers=3):
    """사진 여러 장을 **동시에** 판독한다. imgs: [(bytes, media_type)] → [(data, err)] (같은 순서).

    예전엔 한 장씩 차례로 읽어 3장이면 3배를 기다렸다(11/11). 장마다 조각을 또 4개까지
    동시에 읽으므로 동시 판독은 3장으로 묶는다(AI 요청 한도).
    on_done(끝난 수, 전체 수)는 **부른 스레드에서** 불린다 — Streamlit 진행 표시를 그대로 쓴다.
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed
    imgs = list(imgs or [])
    out = [(None, '판독 안 함')] * len(imgs)
    if not imgs:
        return out
    _one = in_user_thread(parse_receipt_photo)
    with ThreadPoolExecutor(max_workers=max(1, min(max_workers, len(imgs)))) as ex:
        futs = {ex.submit(_one, api_key, b, mt, gemini_key=gemini_key, use_cache=use_cache): i
                for i, (b, mt) in enumerate(imgs)}
        for n, f in enumerate(as_completed(futs), 1):
            i = futs[f]
            try:
                out[i] = f.result()
            except Exception as e:
                out[i] = (None, f'판독 예외: {e}')
            if on_done:
                try:
                    on_done(n, len(imgs))
                except Exception:
                    pass
    return out


def _swap_md_if_recent(date_s, now=None):
    """월·일을 뒤바꿔 읽은 날짜를 되돌린다. 반환: (날짜, 원래 읽은 값 또는 '').

    12/04 영수증이 2026-04-12로 저장돼(12/4 모바일 14줄) 그날 영수증 목록에 없었다.
    영수증 사진은 보통 당일~며칠 안이다. 읽은 날짜가 60일 넘게 지난 것인데 월·일을
    바꾸면 최근 60일 안(내일까지)이 되는 경우만 바꾼다 — 둘 다 그럴듯하면 건드리지 않는다.
    """
    try:
        _dt = datetime.strptime(str(date_s or '')[:10], "%Y-%m-%d")
    except ValueError:
        return date_s, ''
    _now = now or datetime.now()
    _ok = lambda d: _now - timedelta(days=60) <= d <= _now + timedelta(days=1)
    if _ok(_dt) or _dt.day > 12 or _dt.day == _dt.month:
        return date_s, ''
    try:
        _sw = _dt.replace(month=_dt.day, day=_dt.month)
    except ValueError:
        return date_s, ''
    if _ok(_sw):
        return _sw.strftime("%Y-%m-%d"), str(date_s)[:10]
    return date_s, ''


def parse_receipt_photo(api_key, image_bytes, media_type, max_tokens=4000, *, gemini_key='',
                        use_cache=True):
    """영수증 사진 판독 + 캐시·걸린 시간(_secs). 실제 판독은 _parse_receipt_photo_core."""
    import time as _t
    _key = _rcache_key(image_bytes)
    if use_cache:
        _c = _rcache_get(_key)
        if _c:
            _c["_cached"] = True
            _c["_secs"] = 0
            # 저장해 둔 판독에 월·일이 뒤바뀐 날짜가 있으면 꺼낼 때도 바로잡는다
            _pd, _sw = _swap_md_if_recent(_c.get("purchase_date"))
            if _sw:
                _c["purchase_date"] = _pd
                _c["_date_fixed_from"] = _c.get("_date_fixed_from") or _sw
            return _c, None
    _t0 = _t.time()
    _data, _err = _parse_receipt_photo_core(api_key, image_bytes, media_type, max_tokens,
                                            gemini_key=gemini_key)
    if _data is not None:
        _data["_secs"] = int(round(_t.time() - _t0))
        if _data.get("_verified"):
            _rcache_put(_key, _data)
    return _data, _err


def _parse_receipt_photo_core(api_key, image_bytes, media_type, max_tokens=4000, *, gemini_key=''):
    """코스트코/트레이더스 영수증 사진 → 매입 정보 dict. 반환: (dict, error).

    정확도 3단: 값이 맞을 때까지만 비용을 더 쓴다.
      1) 전처리(흑백·대비·선명화) 후 통판독 → 검산 통과하면 끝 (대부분 여기서 끝난다)
      2) 검산 실패 → 산술 보정(금액÷수량으로 단가 교정) 후 재검산
      3) 그래도 실패하고 사진이 세로로 길면 → 세로 조각내기 재판독
         조각마다 1568px을 다 쓰므로 글자가 2~3배 커진다. 이게 흐린 사진에
         가장 크게 듣는다. 조각 결과가 더 나을 때만 바꾼다.

    부가 키: _provider · _check(경고) · _verified · _tiled(조각판독 여부) · _repaired(보정 줄 수)
    """
    _b, _mt = prep_receipt_image(image_bytes, media_type)
    # 영수증 종이만 남긴다 — 책상·자까지 보내면 글자가 반 크기로 뭉개져 상품명을 지어냈다(11/11)
    _b, _mt = crop_receipt_paper(_b, _mt)
    # 거꾸로 찍힌 영수증은 AI에 보내기 전에 세운다 — AI의 rotate 신호는 놓칠 때가 있다(11/17)
    if detect_receipt_flip(_b) == 180:
        _rb = rotate_receipt_image(_b, _mt, 180)
        if _rb:
            # 세운 뒤엔 AI의 rotate를 따르지 않는다 — 다시 뒤집어 버리면 원점이다
            _d, _e = _read_receipt_image(api_key, _rb[0], _rb[1], max_tokens, gemini_key,
                                         allow_rotate=False)
            if _d is not None:
                _d["_rotated"] = 180
            return _d, _e
    return _read_receipt_image(api_key, _b, _mt, max_tokens, gemini_key, allow_rotate=True)


def _read_receipt_image(api_key, _b, _mt, max_tokens, gemini_key, allow_rotate=True):
    """통판독과 (긴 영수증이면) 조각 판독을 **동시에** 돌려 나은 쪽을 쓴다.

    11/11: 예전엔 통판독이 검산을 통과하면 거기서 끝냈다. 그런데 검산은 숫자만 본다 —
    긴 영수증 통판독은 글자가 작아 한글 상품명을 지어내도(숫자는 맞음) 통과했다.
    조각은 글자가 2~3배 커서 이름을 제대로 읽는다. 그래서 긴 영수증은 처음부터 조각도
    함께 읽고, 조각 결과가 검산을 통과하면 **조각 결과를 우선** 쓴다(동시에 돌려 기다림은
    거의 같다). 짧은 영수증은 예전처럼 통판독만 한다.
    """
    # 11/23 비용: 통판독과 조각을 늘 동시에 돌리면 긴 영수증 한 장에 호출이 5번(뒤집히면
    #   10번)이었다. 이제 통판독을 먼저 하고, 검산을 못 넘겼을 때만 조각을 읽는다.
    #   뒤집힌 사진은 세운 뒤에만 조각을 읽는다(헛조각 없음).
    from concurrent.futures import ThreadPoolExecutor
    _data, _err = _parse_receipt_whole(api_key, _b, _mt, max_tokens, gemini_key=gemini_key)
    _rot0 = int((_data or {}).get("_rotate") or 0)
    _need_tiles = (_data is None or not _data.get("_verified")) and not (_rot0 and allow_rotate)
    _tiles = receipt_tiles(_b, _mt, max_edge=1568) if (_need_tiles and (api_key or gemini_key)) else []
    _ex = ThreadPoolExecutor(max_workers=max(1, len(_tiles)))
    try:
        _one = in_user_thread(_read_one_tile)
        _ft = [_ex.submit(_one, api_key, gemini_key, _tb, _tm, max_tokens) for _tb, _tm in _tiles]
        # 사진이 거꾸로/옆으로 찍혔다고 AI가 알려 주면 바로 세워 **처음부터 다시** 읽는다.
        # 검산을 통과했어도 다시 읽는다 — 뒤집힌 채 읽으면 금액 합은 맞아도 할인이
        # 다른 품목에 붙는다. 뒤집힌 사진의 조각 판독은 기다리지 않고 버린다.
        _rot = int((_data or {}).get("_rotate") or 0)
        if _rot and allow_rotate:
            _rb = rotate_receipt_image(_b, _mt, _rot)
            if _rb:
                _ex.shutdown(wait=False, cancel_futures=True)
                _d2, _e2 = _read_receipt_image(api_key, _rb[0], _rb[1], max_tokens, gemini_key,
                                               allow_rotate=False)
                if _d2 is not None:
                    _d2["_rotated"] = _rot
                    return _d2, _e2
        _parts = []
        for _f in _ft:
            try:
                _parts.append(_f.result())
            except Exception:
                _parts.append(None)
    finally:
        _ex.shutdown(wait=False)

    if _data is not None:
        _fix = repair_receipt_math(_data)
        if _fix:
            _ok, _iss = validate_receipt(_data)
            _data["_verified"], _data["_check"] = _ok, _iss
        _data["_repaired"] = _fix
        _data["_tiled"] = False

    _merged = _merge_tile_results([x for x in _parts if x]) if _parts else None
    if not _merged:
        return (_data, None) if _data is not None else (None, _err)

    # 조각에는 합계/일자가 안 보일 수 있다 — 통판독에서 읽은 헤더로 채운다
    if _data:
        for _k in ("purchase_date", "purchase_time", "store_type", "store_name",
                   "card_last4", "cash_receipt_no", "txn_no", "approval_no", "member_no"):
            if not _merged.get(_k) and _data.get(_k):
                _merged[_k] = _data[_k]
        for _k in ("total_amount", "discount_amount", "coupon_total",
                   "total_qty", "item_kinds"):
            if not int(_merged.get(_k) or 0) and int(_data.get(_k) or 0):
                _merged[_k] = int(_data[_k])
        # 수량 기준(총수량·소계)은 영수증 전체를 본 통판독 값을 쓴다 — 조각은 '소계 : 4' 같은
        # 구간 소계를 총수량으로 들고 오기 쉽다
        if _data.get("qty_subtotals"):
            _merged["qty_subtotals"] = list(_data["qty_subtotals"])
            _merged["total_qty"] = int(_data.get("total_qty") or 0)
        # 합계는 영수증 맨 아래 한 번 — 통판독 값을 기준으로 검산한다
        if int(_data.get("total_amount") or 0):
            _merged["total_amount"] = int(_data["total_amount"])
    _mfix = repair_receipt_math(_merged)
    _mok, _miss = validate_receipt(_merged)
    _merged.update({"_provider": "gemini" if gemini_key else "claude",
                    "_check": _miss, "_verified": _mok,
                    "_tiled": True, "_repaired": _mfix})

    if _data is None or _mok:
        return _merged, None                  # 조각이 검산 통과 → 이름까지 더 정확한 조각 결과
    if _data.get("_verified"):
        return _data, None
    if len(_miss) < len(_data.get("_check") or []):
        return _merged, None
    return _data, None


_CAT_SYSTEM = (
    "너는 네이버 쇼핑 카테고리 분류 전문가다. 상품명과 '후보 카테고리 경로' 목록을 보고 "
    "그 상품에 가장 정확한 카테고리 경로 하나만 고른다.\n"
    "규칙: 반드시 후보 목록 중 하나를 골라 'A>B>C>D' 형식 **그대로** 한 줄만 출력한다. "
    "설명·번호·따옴표 등 다른 텍스트는 절대 붙이지 않는다."
)


_CAT_TERM_SYSTEM = (
    "너는 네이버 쇼핑 카테고리 분류 전문가다. 상품명을 보고 네이버 쇼핑 카테고리 트리에서 "
    "그 상품이 속할 만한 **카테고리 이름 후보**를 3개까지 추정한다.\n"
    "규칙: 브랜드·용량·수량은 무시하고 품목의 일반명으로 답한다. "
    "네이버 카테고리에 실제로 쓰이는 일반적인 단어를 쓴다(예: 참치액→액젓, 소갈비찜→갈비, "
    "프레스앤씰→랩, 콩국→두유/콩국). 쉼표로 구분해 한 줄만 출력하고 다른 텍스트는 붙이지 않는다."
)


def suggest_category_terms(product_name, api_key=None, *, gemini_key=None):
    """상품명 → 네이버 카테고리 검색어 후보(최대 3개). 반환: ([term], err).
    쇼핑검색 API 폐지 후 카테고리 후보를 만들기 위한 1단계."""
    _gk = resolve_gemini_key(gemini_key)
    if not (api_key or _gk):
        return [], "AI 키 없음"
    _txt, _err, _ = ai_complete(_CAT_TERM_SYSTEM, f"상품명: {product_name}",
                                feature='category',
                                gemini_key=_gk, anthropic_key=api_key, max_tokens=60)
    if _err or not _txt:
        return [], _err or "응답 없음"
    line = _txt.strip().splitlines()[0]
    terms = [t.strip().strip('"').strip() for t in line.split(",")]
    return [t for t in terms if 1 < len(t) <= 20][:3], None


def suggest_naver_category(api_key, product_name, candidate_paths, *, gemini_key=None):
    """상품명 + 쇼핑검색 후보 카테고리 경로들 → 최적 경로 1개 선택.
    키 없거나 실패 시 최빈(majority) 경로로 폴백. 반환: (path, err)."""
    from collections import Counter
    _uniq = list(dict.fromkeys([p for p in candidate_paths if p]))
    if not _uniq:
        return None, "후보 카테고리 없음"
    _majority = Counter([p for p in candidate_paths if p]).most_common(1)[0][0]
    _gk = resolve_gemini_key(gemini_key)
    if not (api_key or _gk):
        return _majority, None
    _msg = (f"상품명: {product_name}\n\n후보 카테고리 경로:\n"
            + "\n".join(f"- {p}" for p in _uniq))
    _txt, _err, _ = ai_complete(_CAT_SYSTEM, _msg, gemini_key=_gk, feature='category',
                                anthropic_key=api_key, max_tokens=120)
    if _err or not _txt:
        return _majority, None
    _pick = _txt.strip().splitlines()[0].strip().strip('"').strip()
    # AI가 후보 밖 값을 내면 최빈으로 폴백 (안전)
    return (_pick if _pick in _uniq else _majority), None


_NAME_SYSTEM = (
    "너는 네이버 스마트스토어 상품명 SEO 전문가다. 코스트코에서 판매하는 상품의 원본명을 "
    "네이버 검색에 잘 걸리는 판매용 상품명으로 '재구성'한다. 단순히 띄어쓰기만 고치지 말고 "
    "구매자가 검색할 키워드를 반영해 적극적으로 최적화한다.\n"
    "구조: [브랜드] [핵심 제품명] [용량/수량/구성] [구매자가 실제 검색할 일반 키워드 1~3개]\n"
    "규칙:\n"
    "- 브랜드·용량/수량/구성은 반드시 유지. 영문 브랜드는 그대로.\n"
    "- 구매자가 검색할 일반 키워드(제품 유형·용도)를 1~3개 자연스럽게 추가. "
    "맥락상 도움되면 맨 앞에 '코스트코'를 넣어도 된다.\n"
    "- 100자 이내. 같은 단어 반복 금지. 특수문자·이모지·홍보문구(최고/정품/강추/무료 등) 금지.\n"
    "- 식품은 효능·효과·다이어트·의학적·최상급 표현 금지(과대광고).\n"
    "- 없는 사실 지어내기 금지. 출력은 상품명 한 줄만 (설명·따옴표·머리말 없이)."
)


def optimize_product_name(api_key, costco_name, category=""):
    """코스트코 원본 상품명 → 네이버 검색최적화 상품명. 실패 시 원본 반환.
    반환: (name, err)."""
    _orig = (costco_name or "").strip()
    if not api_key or not _orig:
        return _orig, None
    _msg = (f"원본 상품명: {_orig}\n카테고리: {category or '(미상)'}\n\n"
            "위 상품의 네이버 검색 최적화 상품명을 한 줄로 출력해줘.")
    # 상품명은 품질 중요 → Sonnet, 단 사고(thinking) 끔(잘림/비용 방지)
    _txt, _err = claude_complete(api_key, _NAME_SYSTEM, _msg, max_tokens=200,
                                 feature='name',
                                 model=VISION_MODEL, thinking={"type": "disabled"})
    if _err or not _txt:
        return _orig, _err
    # 줄바꿈을 공백으로 합침 (상품명은 한 줄) + 따옴표 제거. 너무 짧으면 원본 유지.
    _name = " ".join(str(_txt).split()).strip().strip('"').strip()
    if len(_name) < 4:
        return _orig, None
    return _name[:100], None


_DESC_TEXT_SYSTEM = (
    "너는 네이버 스마트스토어 상세페이지 카피라이터다. 코스트코 상품의 이름과 원본 설명(정리 안 됨)을 "
    "보고, 구매욕을 높이는 깔끔한 한국어 상세설명을 새로 작성한다.\n"
    "규칙:\n"
    "- 3~6문장. 각 문장은 간결하게, **한 문장마다 줄바꿈**(한 줄에 한 문장).\n"
    "- 제품 특징·용량/구성·활용법·코스트코 프리미엄 느낌 위주. 원본에 있는 사실만 사용.\n"
    "- 원본 설명이 부실하면 상품명에서 유추 가능한 일반적 사실만 간단히. 지어내기·과장 금지.\n"
    "- 식품은 효능·효과·다이어트·의학적 표현 금지(식품 과대광고 규제).\n"
    "- 이모지 0~2개까지 허용. 목록기호(•)·표·머리말·따옴표·마크다운 금지. 본문만 평문으로 출력."
)


def generate_description_from_costco(api_key, name, costco_text, category=""):
    """코스트코 상품명+원본설명(텍스트) → AI가 새로 작성한 깔끔한 상세설명(문장별 줄바꿈).
    실패 시 (None, err). 원본이 지저분한 HTML이어도 태그 제거 후 사용."""
    if not api_key or not (name or costco_text):
        return None, "입력 없음"
    import re as _re2
    _txt_in = _re2.sub(r"<[^>]+>", " ", str(costco_text or ""))
    _txt_in = _re2.sub(r"\s+", " ", _txt_in).strip()[:1500]
    _msg = (f"상품명: {name}\n카테고리: {category or '(미상)'}\n"
            f"원본 설명(정리 안 됨): {_txt_in or '(없음)'}\n\n"
            "위를 바탕으로 상세페이지용 상세설명을 문장마다 줄바꿈해서 새로 작성해줘.")
    _t, _e = claude_complete(api_key, _DESC_TEXT_SYSTEM, _msg, max_tokens=700,
                             model=VISION_MODEL, thinking={"type": "disabled"},
                             feature='desc')
    if _t:
        return _desc_to_lines(_t), None
    return None, _e


def generate_settlement_briefing(username: str, api_key: str, date: str = ""):
    """일일 정산 AI 브리핑 생성. 반환: (text, error)."""
    try:
        payload = build_settlement_briefing_payload(username, date)
    except Exception as e:
        return None, f"데이터 조립 실패: {e}"
    return claude_complete(
        api_key, _BRIEF_SYSTEM,
        "다음 정산 데이터로 오늘의 브리핑을 작성해줘:\n"
        + json.dumps(payload, ensure_ascii=False, default=str),
    )
