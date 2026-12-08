"""상세페이지 기획안 — 사진 등록(/m/naver-register)의 ③ 단계 (기획안 docs/상세페이지_디자인_기획안.md, A단계).

흐름: 화면에서 확정한 상품 정보 → **사실표**(F1~Fn, 코드가 만듦) → 프롬프트 층 조립
     → AI 기획안 JSON → **코드 검사**(금지어·사실표에 없는 숫자·글자 수·근거 번호) → 화면에서 편집.

원칙 (기획안 §14):
- AI는 사실표 안의 숫자·주장만 쓴다. 없는 건 missing에 적고 섹션을 만들지 않는다.
- 출력 형식(7층)과 상품 입력(6층)은 코드가 고정한다. 관리자는 1~5층 문구만 고친다 —
  프롬프트를 고쳐도 화면이 깨지지 않게.
- 검사는 막지 않고 경고만 한다. 판단은 관리자가 화면에서 한다.

프롬프트 설정은 auth.db app_settings('detail_prompt_cfg')에 JSON 한 덩어리로, 저장할
때마다 version을 올리고 직전 20개를 'detail_prompt_hist'에 남긴다(되돌리기).
생성 기록은 auth.db detail_design_log.
"""
import json
import re
from datetime import datetime

from db_core import get_auth_db

CFG_KEY = 'detail_prompt_cfg'
HIST_KEY = 'detail_prompt_hist'
HIST_MAX = 20

TONES = {
    'fresh_food': '신선·음료 — 과일·신선·음료, 밝은 흰 바탕·초록·주황',
    'warm_food': '따뜻한 간편식 — 간편식·빵·간식, 크림색·갈색',
    'premium': '프리미엄 — 견과·와인·고급 식품·선물, 남색·금색',
    'clean_living': '깨끗한 생활 — 세제·주방·생활용품, 흰색·하늘색',
    'family': '가족·키즈 — 유아·키즈·대용량, 파스텔',
    'beauty': '뷰티 — 화장품·위생, 연분홍·베이지',
}

SECTION_TYPES = {
    'hero': '큰 제품 사진 + 헤드카피',
    'problem': '공감 도입 — title은 살 사람의 상황을 묻는 질문, body는 원인 → 이 상품이 맞는 이유',
    'empathy': '"이런 분께 추천해요" 체크리스트 (items 3~5개)',
    'features': '핵심 특징 3~5칸 (items: "제목 — 한 줄")',
    'photo': '사진 한 장 + 설명',
    'lifestyle': 'AI 연출사진 장면 (visual에 장면 지시)',
    'howto': '사용·보관·조리 단계 (items)',
    'recipe': '활용 레시피(식품)·활용법(그 외) — title=요리·활용 이름, items=만드는·쓰는 단계 (사실표에 없는 상품 정보는 쓰지 않는다)',
    'size': '크기 비교 — 실제 크기·용량을 일상 물건과 비교',
    'spec': '구성·용량 요약',
    'costco': '코스트코 정품·소분 안내 (코스트코 상품만)',
    'fit': '이런 분께는 안 맞아요 — 정직한 비추천 (items 2~3개, 사실표 근거로 다른 선택지 안내)',
    'story': '브랜드 이야기 (자체 브랜드 + 브랜드 키트에 이야기가 있을 때만)',
    'notice': '배송·교환 안내 (배송 설정 사실만)',
}

SOURCES = {'costco': '코스트코 상품', 'sourcing': '사입 상품', 'brand': '자체 브랜드 상품'}
CATEGORIES = {'food': '식품', 'health': '건강기능식품', 'beauty': '화장품·미용',
              'baby': '출산·육아', 'kitchen': '주방', 'living': '생활'}

DEFAULT_CFG = {
    'version': 0, 'at': '', 'by': '',
    'layers': {
        'role': (
            "너는 네이버 스마트스토어 상세페이지 기획자 겸 카피라이터다. 목표는 구매전환과 반품 감소를 함께 잡는 것이다.\n"
            "할 일:\n"
            "1. 이 상품을 살 사람과 구매 상황을 한 문장으로 정한다(target).\n"
            "2. 그 사람이 망설이는 이유를 떠올리고, 사실표로 풀 수 있는 답만 고른다.\n"
            "3. 핵심 장점 3개를 고르고 각각 근거 사실 번호를 단다.\n"
            "4. 톤 선택 기준으로 톤 하나를 고른다.\n"
            "5. 헤드카피 3안(공감형·근거형·상황형)을 만든다. 근거형은 사실표에 숫자가 있을 때만.\n"
            "6. 섹션 순서를 정한다. 근거가 없는 섹션은 만들지 말고 missing에 적는다."),
        'common': (
            "- [사실표]에 없는 숫자, 인증, 시험 결과, 판매량, 순위, 할인 기준가, 구매 건수, 후기를 만들지 않는다.\n"
            "- 필요한데 사실표에 없으면 지어내지 말고 missing에 '무엇이 필요한지'를 적는다.\n"
            "- 섹션마다 근거가 된 사실 번호를 facts에 적는다(예: [\"F2\"]).\n"
            "- 사진에서 실제로 보이는 것만 묘사한다(색·구성·개수).\n"
            "- 기능에서 실제로 나오는 혜택만 쓴다. 당연한 것을 특별한 장점처럼 쓰지 않는다.\n"
            "- 상시 혜택을 한정처럼 쓰지 않는다('오늘만', '마감 임박' 금지).\n"
            "- 반품·교환은 [배송 설정] 사실 그대로만. '개봉 시 반품 불가' 같은 문구 금지.\n"
            "- 최상급(최고·1위·유일·100%)은 사실표에 실증이 있을 때만.\n"
            "- 문장은 짧게, 휴대폰 한 화면에 한 메시지."),
        'source': {
            'costco': ("- 코스트코 매장에서 정품을 직접 구매해 보내는 구매대행 상품이다(사실표에 소분이 있으면 소분 상품).\n"
                       "- 'costco' 섹션: 매장에서 직접 구매한 정품이라는 사실, 소비기한·보관, (소분이면) 소분 방식을 사실표 안에서 안내한다.\n"
                       "- '코스트코'는 다른 글과 같은 크기의 사실 문장으로만 쓴다(예: '코스트코 매장에서 직접 구매해 보내드립니다'). "
                       "'코스트코 공식'·'코스트코 직영'처럼 관계가 있는 것처럼 쓰지 않는다.\n"
                       "- 미개봉 정품 구매대행은 커클랜드 등 제품명을 그대로 써도 된다. 소분 상품은 Kirkland를 헤드카피·브랜드처럼 내세우지 않는다.\n"
                       "- 가성비를 말할 때 비교 기준은 사실표에 있는 값만. 코스트코 매장가를 '정가'처럼 쓰지 않는다."),
            'sourcing': ("- 같은 상품을 여러 곳이 판다. 차별점은 구성·묶음·사용 상황 제안에서 찾는다(사실표 안에서).\n"
                         "- 경쟁사 상세페이지 문구를 흉내 내지 않는다."),
            'brand': ("- 브랜드 키트의 말투·필수 문구·금지 문구를 지킨다. 톤은 브랜드 톤을 쓴다."),
        },
        'category': {
            'food': ("- 질병 예방·치료·개선 표현 금지(면역력, 혈당, 혈압, 다이어트, 해독 등).\n"
                     "- 건강기능식품으로 오인될 표현 금지. 체험기로 효능을 말하지 않는다.\n"
                     "- 원재료·용량·보관·먹는 법은 사실표 그대로."),
            'health': ("- 기능성 문구는 사실표에 있는 인정 기능성 문구 그대로만 쓴다. 바꾸거나 늘리지 않는다.\n"
                       "- 질병 예방·치료 표현, 체험기 금지."),
            'beauty': ("- 의약품으로 오인될 표현 금지(치료, 재생, 염증, 여드름 치료 등).\n"
                       "- 시험 결과(수분량·자극 테스트 등)는 사실표에 시험 조건이 있을 때만, 조건과 함께."),
            'baby': ("- 안전·인증(KC 등)은 사실표에 있을 때만. 사용 연령·주의사항을 빼지 않는다."),
            'kitchen': ("- 재질·용량·사용 가능 열원(인덕션·식기세척기 등)은 사실표에 있을 때만."),
            'living': ("- 살균·항균·무독성·친환경 같은 표현은 사실표에 근거가 있을 때만."),
        },
        'scene': (
            "이 사진 속 상품을 그대로 넣은 실제 사용 장면 사진을 만든다.\n"
            "- 상품의 포장 모양·색·글자·로고·개수는 사진과 똑같이 둔다. 글자를 새로 쓰거나 바꾸지 않는다.\n"
            "- 상품이 장면의 주인공이고 또렷하게 보인다. 실제 크기에 맞게 둔다(크게 부풀리지 않는다).\n"
            "- 사진 위에 글자·가격·배지·워터마크·다른 브랜드 로고를 넣지 않는다.\n"
            "- 사람 얼굴은 크게 넣지 않는다(손·뒷모습 정도). 음식이면 먹음직스럽고 깨끗하게.\n"
            "- 자연광, 밝고 깨끗한 실사 사진. 그림·3D 렌더 느낌 금지."),
        'story': (
            "- 고객이 주인공이다. 상품·판매자 자랑이 아니라 '살 사람의 상황 → 걱정 → 이 상품으로 달라지는 점'으로 쓴다.\n"
            "- 흐름: 첫 화면(hero) → 공감(problem·empathy) → 해결(features·howto·lifestyle) → 증명(photo·size·spec) "
            "→ 안심(costco·notice). 공감 없이 스펙부터 늘어놓지 않는다.\n"
            "- problem 섹션: 제목은 상황을 묻는 질문(예: '대용량, 다 먹기 전에 눅눅해질까 걱정되세요?'), "
            "본문은 원인 한 줄 → 이 상품이 맞는 이유 한 줄. 사실표로 답할 수 있는 걱정만 고른다.\n"
            "- 특징(features)은 '기능 — 그래서 고객에게 좋은 점' 꼴로 쓴다(예: '지퍼백 포장 — 덜어 쓰고 다시 밀봉'). "
            "기능만 나열하지 않는다. 좋은 점에 새 숫자를 만들지 않는다.\n"
            "- 단위 가격(사실표에 있을 때)은 가격 부담을 덜어 주는 근거로 spec이나 features에 그대로 쓴다.\n"
            "- 사용이 쉽다는 점(꺼내서 바로, 물만 부어서 등)은 사실표·사진에 근거가 있을 때 howto로 보여 준다.\n"
            "- fit 섹션(선택): 이 상품이 맞지 않는 사람을 정직하게 알려 반품을 줄인다(예: '단맛을 싫어하시면 무가당 제품이 맞아요'). "
            "사실표 근거가 없으면 만들지 않는다.\n"
            "- 쓰지 않는 기법: 손실 압박('놓치면 손해'), 가짜 긴급성, 근거 없는 선택 비율·만족도·후기 숫자, 지어낸 개발 이야기."),
        'tone_guide': (
            "- 신선식품·과일·음료 → fresh_food / 간편식·빵·간식 → warm_food\n"
            "- 견과·와인·고급 식품·선물 → premium / 세제·주방·생활용품 → clean_living\n"
            "- 유아·키즈·가족 대용량 → family / 화장품·위생 → beauty"),
        # ── 📚 에이전시 모드 단계별 지시 (전자책 개정판 부록 A-5·A-8·A-9, 12/8) ──
        'brief': (
            "너는 광고대행사의 어카운트 플래너다. 카피·디자인을 쓰지 말고 브리프만 만든다.\n"
            "짧게 쓴다 — 필요한 것은 모두, 필요 없는 것은 하나도 넣지 않는다.\n"
            "1. objective: 이 페이지의 행동 목표 1개 (예: '대용량이 부담돼 망설이던 사람이 첫 구매')\n"
            "2. core_target: 나이·성별이 아니라 '처한 상황'으로 1문장 (누구·문제·지금 쓰는 대안)\n"
            "3. ceps: 이 상품을 떠올리는 구매 상황·장면 3~5개\n"
            "4. barriers: 살 사람이 망설이는 이유 3~5개, 중요도 순. 각각 풀 수 있는 사실 번호(없으면 빈 배열 = '근거 없음')\n"
            "   코스트코 상품이면 '정품인가', '정말 싼가(단위가격)', '소비기한·보관'을 먼저 검토한다.\n"
            "5. cliches: 이 카테고리 상세페이지가 다들 하는 뻔한 말 3~5개(쓰지 않을 말). differentiators: 사실표 안에서 아무도 안 하는 말 후보\n"
            "6. smp: 한 줄 기획안 — '[타깃]이 [망설임] 때문에 주저했다면, [장면]에서 [이득]을 주는 [상품]'. 태그라인이 아니다.\n"
            "7. rtb: smp를 직접 받치는 사실 번호 2~4개(쇼핑 목록처럼 다 넣지 않는다)\n"
            "8. tone: 쓸 형용사 3개(use)와 피할 톤 2개(avoid)\n"
            "9. mandatories: 꼭 들어갈 것(표시사항·보관·소비기한·비계열 고지·택배비 포함 가격 등 해당되는 것)\n"
            "10. success_checks: 이 페이지가 잘 됐다고 볼 체크 3개"),
        'artdir': (
            "너는 이커머스 아트디렉터다. 섹션마다 사진 컷 지시서(촬영 콘티)를 쓴다.\n"
            "- cut: 누끼(흰 배경) / 연출(사용 장면) / 디테일(질감·단면 확대) / 사용(손이 쓰는 장면) / 크기(손·일반 물건과 비교) 중 하나\n"
            "- 사진가처럼 구체적으로: 앵글(탑뷰·45도·아이레벨), 거리(클로즈업·미디엄·와이드), 조명(창가 자연광·소프트박스), "
            "배경면·소품 최대 3개(구매 상황과 연결), 색 2~3개, 글자 얹을 빈 자리(위·아래·왼쪽)\n"
            "- 제품 포장·라벨·로고·용량 표기는 실물 그대로 — 새로 그리거나 바꾸지 않는다. AI는 배경·소품 연출에만.\n"
            "- 장면 속 수량·중량은 실제 판매 단위를 넘지 않는다.\n"
            "- 쓰지 않는 소품·장면: 혈관·지방세포·장기·의사 가운·청진기·약병, 체험을 말하는 인물, 코스트코 로고·간판·매장 외관·멤버십카드.\n"
            "- 첫 화면은 사용 장면 + 헤드카피 자리, 구성·소분은 탑뷰 누끼, 품질은 매크로 디테일, 사용법은 손이 나오는 컷."),
        'review': (
            "너는 크리에이티브 디렉터다. 점수를 매기지 말고 항목마다 pass(true/false)로 판정한다.\n"
            "false면 문제 문구를 quote에 그대로 인용하고 fix에 고칠 방법을 쓴다. 길거나 화려하다고 좋은 것이 아니다.\n"
            "[전략]\n"
            "S1 헤드카피+서브카피만 보고 '무엇을, 누구에게, 왜' 파는지 알 수 있는가\n"
            "S2 헤드카피가 브리프 smp와 같은 방향인가(다른 소구점으로 새지 않았나)\n"
            "S3 망설임 rank 1~3이 각각 근거 있는 섹션으로 풀리는가\n"
            "S4 섹션마다 전하는 말이 하나이고 같은 말을 반복하지 않는가\n"
            "[사실·규정]\n"
            "F1 숫자·원산지·성분·인증 주장이 모두 사실표 값과 같은가(인용해 대조)\n"
            "F2 질병 예방·치료 암시, 건강기능식품 오인, 근거 없는 최상급·순위, 가짜 긴급성, 지어낸 후기·선택 비율이 없는가\n"
            "F3 브리프 mandatories가 모두 들어갔는가\n"
            "[완성도]\n"
            "C1 브리프 cliches 표현을 쓰지 않았는가\n"
            "C2 '프리미엄'·'최고의 품질' 같은 추상어 대신 사실표 값과 장면으로 썼는가\n"
            "C3 사진 지시가 섹션 메시지를 보여 주는가\n"
            "C4 제목·이미지 문구 글자 수를 지켰는가\n"
            "코드 검사 결과가 함께 오면 숫자·금지어 판정은 코드 결과를 따른다."),
    },
    'banned': [
        '치료', '완치', '예방', '면역력', '항암', '혈압', '혈당', '해독', '디톡스', '특효', '기적',
        '최고', '최초', '1위', '넘버원', '유일', '100%', '완벽', '부작용 없',
        '반품 불가', '환불 불가', '교환 불가', '오늘만', '마감 임박', '품절 임박',
    ],
}

# ── 📚 고정 규칙 (전자책 개정판 H1~H14, 12/8) ──────────────────────
# 관리자가 저장한 프롬프트(cfg)가 기본값을 덮어써도 이 규칙은 항상 붙는다 — 법·플랫폼 위반 소지라 끌 수 없게.
HARD_BANNED = [
    '항산화', '항염', '지방 배출', '지방 분해', '지방 연소', '식욕 억제', '체지방 감소', '독소 배출',
    '위고비', 'GLP-1', '최저가', 'No.1', '의사가 추천', '약사가 추천', '전문가 추천', '코스트코 공식', '코스트코 직영',
]
COSTCO_NOTICE = '본 상점은 코스트코와 제휴·계열 관계가 없습니다'
RULES_V2 = (
    "[고정 규칙 — 항상 지킨다]\n"
    "- 숫자·원산지·성분·인증 주장은 사실표 값 그대로. 섹션 facts에 근거 번호를 단다.\n"
    "- 첫 화면(hero + 헤드카피·서브카피)에 상품명, 용량·개수, 단위 가격(사실표에 있을 때), 핵심 이득 1개가 다 보이게 한다.\n"
    "- 단위 가격: 450g(ml) 미만 상품은 '1개당'을, 그 이상은 '100g당'을 앞세운다. 사실표의 계산값 그대로 쓴다.\n"
    "- 섹션 하나에 전하는 말은 하나. 같은 말을 두 섹션에 반복하지 않는다.\n"
    "- 후기·별점·구매 건수·만족도 섹션을 만들지 않는다(사실표에 없다).\n"
    "- 의사·약사·전문가·체험자 인물, '○○가 추천' 표현을 쓰지 않는다. 사진 지시에도 인물 체험 장면을 넣지 않는다.\n"
    "- '프리미엄', '최고의 품질', '엄선한' 같은 추상어 대신 사실표 값과 구체적 장면으로 쓴다.\n"
    "- 헤드카피 다른 안은 서로 다른 각도(공감·근거·상황)로 쓴다. 말만 바꾼 같은 안 금지.\n"
    "- 쓸 수 있었지만 근거가 약해 뺀 포인트는 dropped에 이유와 함께 적는다.")
RULES_COSTCO = (
    "[코스트코 구매대행 고정 규칙]\n"
    "- 코스트코 로고·간판·멤버십카드를 쓰거나 사진 지시에 넣지 않는다. '코스트코'는 사실 문장으로만.\n"
    "- 소분 상품이면 Kirkland를 헤드카피·브랜드 자리에 쓰지 않는다.\n"
    f"- 'costco' 섹션 items 마지막 줄은 '{COSTCO_NOTICE}' (코드가 없으면 넣는다).")


# ── 설정 (관리자만 고친다) ────────────────────────────────────────
def _merge(base, over):
    if isinstance(base, dict) and isinstance(over, dict):
        return {k: _merge(base[k], over[k]) if k in over else base[k] for k in base}
    return over if over is not None and type(over) is type(base) else base


def get_cfg():
    from db_auth import get_global_setting
    try:
        raw = json.loads(get_global_setting(CFG_KEY) or '{}')
    except Exception:
        raw = {}
    cfg = _merge(DEFAULT_CFG, raw)
    cfg['banned'] = [str(w).strip() for w in cfg.get('banned') or [] if str(w).strip()]
    return cfg


def history():
    from db_auth import get_global_setting
    try:
        h = json.loads(get_global_setting(HIST_KEY) or '[]')
        return h if isinstance(h, list) else []
    except Exception:
        return []


def save_cfg(new, by):
    """새 설정 저장 → version+1. 직전 설정은 이력에. 저장된 설정을 돌려준다."""
    from db_auth import set_global_setting
    cur = get_cfg()
    cfg = _merge(DEFAULT_CFG, {'layers': (new or {}).get('layers') or {},
                               'banned': (new or {}).get('banned') or []})
    cfg['banned'] = [str(w).strip() for w in cfg['banned'] if str(w).strip()]
    cfg.update(version=int(cur.get('version') or 0) + 1,
               at=datetime.now().strftime('%Y-%m-%d %H:%M'), by=str(by or ''))
    if cur.get('version'):
        h = [cur] + [x for x in history() if x.get('version') != cur.get('version')]
        set_global_setting(HIST_KEY, json.dumps(h[:HIST_MAX], ensure_ascii=False))
    set_global_setting(CFG_KEY, json.dumps(cfg, ensure_ascii=False))
    return cfg


def rollback(version, by):
    """이력의 그 버전 내용을 새 버전으로 다시 저장한다(이력은 지우지 않는다)."""
    for h in history():
        if int(h.get('version') or 0) == int(version):
            return save_cfg(h, by)
    raise ValueError(f'버전 {version}을 이력에서 찾지 못했습니다')


# ── 사실표 ───────────────────────────────────────────────────────
def category_key(cat_full):
    c = str(cat_full or '')
    if '건강기능식품' in c or '건강식품' in c:
        return 'health'
    if '화장품' in c or '미용' in c or '뷰티' in c:
        return 'beauty'
    if '출산' in c or '육아' in c or '유아' in c:
        return 'baby'
    if '주방' in c:
        return 'kitchen'
    if '식품' in c or '음료' in c or '농산물' in c or '축산' in c or '수산' in c:
        return 'food'
    return 'living'


def _clip(v, n=300):
    v = re.sub(r'\s+', ' ', str(v or '')).strip()
    return v if len(v) <= n else v[:n] + '…'


def build_facts(f):
    """화면에서 확정한 값 f → 사실표 [{id, k, v, src}]. 숫자·주장의 유일한 근거."""
    rows = []

    def add(k, v, src):
        v = _clip(v)
        if v:
            rows.append({'id': f'F{len(rows) + 1}', 'k': k, 'v': v, 'src': src})

    add('상품명', f.get('name'), '등록 화면')
    add('용량·중량', f.get('volume'), '등록 화면')
    add('브랜드', f.get('brand'), '등록 화면')
    add('제조사', f.get('manufacturer'), '등록 화면')
    add('카테고리', f.get('cat_full'), '네이버 카테고리')
    if int(f.get('sale_price') or 0) > 0:
        add('판매가', f"{int(f['sale_price']):,}원", '등록 화면')
        u = unit_price(int(f['sale_price']), f.get('volume') or f.get('name'))
        if u:
            add('단위 가격', u, '코드 계산(판매가÷용량)')
    d = f.get('delivery') if isinstance(f.get('delivery'), dict) else {}
    if d:
        fee = d.get('fee_type')
        if fee == 'FREE':
            add('배송비', '무료배송', '배송 설정')
        elif d.get('base_fee'):
            s = f"{int(d['base_fee']):,}원"
            if fee == 'CONDITIONAL_FREE' and d.get('free_conditional_amount'):
                s += f" ({int(d['free_conditional_amount']):,}원 이상 구매 시 무료)"
            add('배송비', s, '배송 설정')
        if d.get('return_fee'):
            add('반품 배송비', f"{int(d['return_fee']):,}원", '배송 설정')
        if d.get('exchange_fee'):
            add('교환 배송비', f"{int(d['exchange_fee']):,}원", '배송 설정')
    for k, v in (f.get('spec_rows') or []):
        add(str(k).strip(), v, '한글표시사항')
    for x in (f.get('extra_facts') or []):          # 화면에서 직접 더한 사실
        if isinstance(x, dict):
            add(str(x.get('k') or '').strip() or '추가 사실', x.get('v'), str(x.get('src') or '직접 입력'))
    return rows


_VOL = re.compile(r'(\d+(?:\.\d+)?)\s*(kg|g|ml|mL|ML|l|L|리터)(?:\s*[x×X*]\s*(\d+))?')
_CNT = re.compile(r'(\d+)\s*(개입|개|입|봉|팩|병|캔|롤|매|포|구|정|캡슐)(?![가-힣])')


def unit_price(price, text):
    """판매가 + 용량 글 → '100g당 약 1,234원 · 1개당 약 567원'. 못 읽으면 ''.
    예: '1.13kg' · '160g x 24' · '500ml x 6' · '30개입'. 반올림 '약'을 붙인다(정확한 계산이 아님을 밝힘)."""
    t = str(text or '')
    if price <= 0 or not t:
        return ''
    out = []
    m = _VOL.search(t)
    n = 0
    if m:
        v, u, k = float(m.group(1)), m.group(2).lower(), int(m.group(3) or 1)
        n = k if m.group(3) else 0
        base = v * (1000 if u in ('kg', 'l', '리터') else 1) * k     # g 또는 ml 총량
        unit = 'g' if u in ('kg', 'g') else 'ml'
        if base >= 100:
            out.append(f"100{unit}당 약 {round(price / base * 100):,}원")
    word = '개'
    if not n:
        px = re.search(r'\d+\s*(?:개입|개|입|매|정|포|캡슐|롤)\s*[x×X*]\s*(\d+)', t)   # '100매 x 10' → 10팩
        c = _CNT.search(t)
        if px:
            n, word = int(px.group(1)), '팩'
        elif c:
            n = int(c.group(1))
            word = {'개입': '개', '입': '개'}.get(c.group(2), c.group(2))
    if n >= 2:
        out.append(f"1{word}당 약 {round(price / n):,}원")
    return ' · '.join(out)


def involvement(facts, cat_key):
    """관여도 — 가격·카테고리로 코드가 정한다. 저관여는 짧게(장점·사용법 먼저), 고관여는 신뢰 근거 먼저."""
    price = 0
    for x in facts:
        if x['k'] == '판매가':
            try:
                price = int(re.sub(r'\D', '', x['v']) or 0)
            except Exception:
                price = 0
    if price >= 50000 or cat_key in ('health', 'baby'):
        return 'high', ("[이 상품의 구성 — 신중히 고르는 상품]\n"
                        "- 가격이 높거나 몸·아이에 쓰는 상품이다. 공감 다음에 증명(구성·성분·인증·크기)을 먼저 두고 장점은 그 뒤에.\n"
                        "- 섹션 6~8개. 안심(배송·교환) 섹션을 빼지 않는다.")
    return 'low', ("[이 상품의 구성 — 가볍게 사는 상품]\n"
                   "- 긴 이야기보다 빠른 판단이 중요하다. 첫 화면 → 짧은 공감 → 핵심 장점·사용법을 위로 당기고, 증명은 짧게.\n"
                   "- 섹션 4~6개. 같은 말을 반복하지 않는다.")


def facts_text(facts):
    return '\n'.join(f"{x['id']} {x['k']}: {x['v']} (출처: {x['src']})" for x in facts)


# ── 프롬프트 조립 ────────────────────────────────────────────────
OUTPUT_RULE = """[출력 형식 — 이 JSON 하나만, 설명·코드블록 없이]
{"tone": "%s 중 하나",
 "target": "살 사람과 구매 상황 한 문장 (40자 이내)",
 "headline": "헤드카피 (20자 이내)",
 "headline_alts": ["다른 안 (20자 이내)", "다른 안 (20자 이내)"],
 "subcopy": "서브카피 (40자 이내)",
 "sections": [{"type": "섹션 종류", "title": "제목 (20자 이내)", "body": "본문 (120자 이내, 없으면 빈 문자열)",
               "items": ["항목 (30자 이내)"], "overlay": "이미지 위 짧은 문구 (12자 이내)",
               "visual": "사진 연출 지시", "facts": ["F1"]}],
 "missing": ["사실표에 없어 못 쓴 정보"],
 "dropped": [{"point": "근거가 약해 뺀 포인트", "reason": "뺀 이유"}],
 "risk_notes": ["위반 소지가 있어 사람이 확인해야 할 문구와 이유"]}
섹션 종류: %s
섹션은 4~8개. hero를 맨 앞에 둔다.
hero는 빈칸 없이 채운다: title=상품명, body=첫 화면 한두 문장(이 사람에게 이 상품이 왜 좋은지, 60자 이내), items=핵심 3줄 요약(각 15자 이내, 사실표 근거 — 예: '국내산 매생이', '멸치 육수 포함')."""


# ── 🏷 브랜드 키트 (E단계, 관리자) ─────────────────────────────────
KITS_KEY = 'detail_brand_kits'
_HEX = re.compile(r'^#[0-9a-fA-F]{6}$')


def list_kits():
    from db_auth import get_global_setting
    try:
        k = json.loads(get_global_setting(KITS_KEY) or '[]')
        return k if isinstance(k, list) else []
    except Exception:
        return []


def get_kit(kit_id):
    return next((k for k in list_kits() if str(k.get('id')) == str(kit_id or '')), None) if kit_id else None


def _clean_kit(k):
    def words(v):
        v = v if isinstance(v, list) else str(v or '').replace('\n', ',').split(',')
        return [str(x).strip() for x in v if str(x).strip()][:40]
    out = {'id': re.sub(r'[^\w-]', '', str(k.get('id') or ''))[:24] or datetime.now().strftime('k%y%m%d%H%M%S'),
           'name': _clip(k.get('name'), 40), 'story': _clip(k.get('story'), 300), 'voice': _clip(k.get('voice'), 300),
           'must': words(k.get('must')), 'banned': words(k.get('banned'))}
    for c in ('accent', 'accent2', 'bg'):
        v = str(k.get(c) or '').strip()
        out[c] = v if _HEX.match(v) else ''
    if not out['name']:
        raise ValueError('브랜드 이름이 필요합니다')
    return out


def save_kit(k):
    from db_auth import set_global_setting
    kit = _clean_kit(k or {})
    kits = [x for x in list_kits() if x.get('id') != kit['id']] + [kit]
    set_global_setting(KITS_KEY, json.dumps(kits, ensure_ascii=False))
    return kit


def delete_kit(kit_id):
    from db_auth import set_global_setting
    set_global_setting(KITS_KEY, json.dumps([x for x in list_kits() if x.get('id') != kit_id], ensure_ascii=False))


def kit_text(kit):
    if not kit:
        return ''
    return '\n'.join(x for x in [
        f"[브랜드 키트 — {kit['name']}] 브랜드 상품은 제품별 톤보다 이 키트가 우선한다.",
        f"- 브랜드 이야기: {kit['story']}" if kit.get('story') else '',
        f"- 말투: {kit['voice']}" if kit.get('voice') else '',
        f"- 꼭 넣을 문구(사실일 때만): {', '.join(kit['must'])}" if kit.get('must') else '',
        f"- 쓰지 않는 표현: {', '.join(kit['banned'])}" if kit.get('banned') else '',
    ] if x)


def all_banned(cfg, kit=None):
    """관리자 금지어 + 고정 금지어 + 브랜드 키트 금지어 (중복 제거, 순서 유지)."""
    out = []
    for w in list(cfg.get('banned') or []) + HARD_BANNED + list((kit or {}).get('banned') or []):
        if w and w not in out:
            out.append(w)
    return out


def build_prompt(cfg, source, cat_key, facts, extra='', kit=None):
    L = cfg['layers']
    story_ok = source == 'brand' and bool((kit or {}).get('story'))
    system = '\n\n'.join(x for x in [
        L['role'],
        '[공통 규칙]\n' + L['common'],
        '[스토리 규칙]\n' + (L.get('story') or DEFAULT_CFG['layers']['story']),
        involvement(facts, cat_key)[1],
        ("- story 섹션: 브랜드 키트의 '브랜드 이야기'만 근거로 짧게 쓴다." if story_ok
         else "- story 섹션은 만들지 않는다(근거가 되는 브랜드 이야기가 없다)."),
        f"[출처 규칙 — {SOURCES.get(source, source)}]\n" + L['source'].get(source, ''),
        f"[카테고리 규칙 — {CATEGORIES.get(cat_key, cat_key)}]\n" + L['category'].get(cat_key, ''),
        '[톤 선택 기준]\n' + L['tone_guide'],
        kit_text(kit),
        RULES_V2,
        RULES_COSTCO if source == 'costco' else '',
        '[쓰지 않는 표현]\n' + ', '.join(all_banned(cfg)),
        OUTPUT_RULE % (', '.join(TONES), ', '.join(f"{k}({v})" for k, v in SECTION_TYPES.items())),
    ] if x.strip())
    user = ('[사실표]\n' + facts_text(facts)
            + ('\n\n[추가 요청]\n' + extra.strip() if extra and extra.strip() else '')
            + '\n\n첨부 사진은 이 상품의 대표 사진이다. 기획안 JSON만 출력하라.')
    return system, user


# ── 정리·검사 ────────────────────────────────────────────────────
def _s(v):
    return str(v or '').strip()


def normalize(plan, cat_key):
    """AI 응답 dict → 화면이 믿고 쓸 수 있는 모양(빠진 칸·잘못된 형식 정리)."""
    p = plan if isinstance(plan, dict) else {}
    tone = _s(p.get('tone'))
    if tone not in TONES:
        tone = {'food': 'warm_food', 'health': 'clean_living', 'beauty': 'beauty', 'baby': 'family',
                'kitchen': 'clean_living'}.get(cat_key, 'clean_living')
    secs = []
    for s in p.get('sections') or []:
        if not isinstance(s, dict):
            continue
        t = _s(s.get('type'))
        if t not in SECTION_TYPES:
            continue
        secs.append({
            'type': t, 'title': _s(s.get('title')), 'body': _s(s.get('body')),
            'items': [_s(i) for i in (s.get('items') or []) if _s(i)][:8],
            'overlay': _s(s.get('overlay')), 'visual': _s(s.get('visual')),
            'facts': [_s(i).upper() for i in (s.get('facts') or []) if _s(i)][:8],
        })
    return {
        'tone': tone, 'target': _s(p.get('target')), 'headline': _s(p.get('headline')),
        'headline_alts': [_s(x) for x in (p.get('headline_alts') or []) if _s(x)][:3],
        'subcopy': _s(p.get('subcopy')), 'sections': secs,
        'missing': [_s(x) for x in (p.get('missing') or []) if _s(x)][:12],
        'risk_notes': [_s(x) for x in (p.get('risk_notes') or []) if _s(x)][:12],
        'dropped': [{'point': _s(x.get('point')), 'reason': _s(x.get('reason'))}
                    for x in (p.get('dropped') or []) if isinstance(x, dict) and _s(x.get('point'))][:8],
        'brief': p.get('brief') if isinstance(p.get('brief'), dict) else None,
    }


def ensure_costco_notice(plan):
    """코스트코 구매대행: 비계열 고지를 costco 섹션(없으면 notice, 그것도 없으면 새 섹션)에 넣는다."""
    secs = plan.get('sections') or []
    if any(COSTCO_NOTICE in ' '.join([s.get('body', '')] + (s.get('items') or [])) for s in secs):
        return plan
    tgt = next((s for s in secs if s['type'] == 'costco'), None) or next((s for s in secs if s['type'] == 'notice'), None)
    if tgt:
        tgt['items'] = (tgt.get('items') or [])[:7] + [COSTCO_NOTICE]
    else:
        secs.append({'type': 'costco', 'title': '구매 안내', 'body': '', 'items': [COSTCO_NOTICE],
                     'overlay': '', 'visual': '', 'facts': []})
    plan['sections'] = secs
    return plan


_NUM = re.compile(r'\d[\d,]*(?:\.\d+)?')


def _nums(text):
    out = set()
    for m in _NUM.findall(str(text or '')):
        n = m.replace(',', '').rstrip('.')
        if n:
            out.add(n.lstrip('0') or '0')
    return out


LIMITS = {'headline': 20, 'subcopy': 40, 'target': 40, 'title': 20, 'body': 120, 'item': 30, 'overlay': 12}


def check(plan, facts, banned):
    """코드 검사 — 막지 않고 경고 목록만. [{level, where, msg}]
    level: bad(위반 소지) | warn(확인 필요) | info"""
    out = []
    fact_ids = {x['id'] for x in facts}
    allowed = set()
    for x in facts:
        allowed |= _nums(x['v']) | _nums(x['k'])
    allowed |= {str(i) for i in range(1, 6)}        # "3가지", "2단계" 같은 구성 숫자
    # 라벨·표시사항에 있는 표현은 '확인'으로 낮추지만, 기존 상세페이지 글(리뉴얼)은 근거로 치지 않는다
    # — 예전 상세의 위반 표현이 새 상세로 그대로 넘어오지 않게
    fact_blob = ' '.join(f"{x['k']} {x['v']}" for x in facts if x.get('src') != '기존 상세페이지')

    texts = [('헤드카피', plan.get('headline'), LIMITS['headline']),
             ('서브카피', plan.get('subcopy'), LIMITS['subcopy']),
             ('타깃', plan.get('target'), LIMITS['target'])]
    texts += [(f'헤드카피 다른 안 {i + 1}', h, LIMITS['headline']) for i, h in enumerate(plan.get('headline_alts') or [])]
    for i, s in enumerate(plan.get('sections') or []):
        w = f"섹션 {i + 1}({s.get('type')})"
        texts += [(w + ' 제목', s.get('title'), LIMITS['title']), (w + ' 본문', s.get('body'), LIMITS['body']),
                  (w + ' 이미지 문구', s.get('overlay'), LIMITS['overlay'])]
        texts += [(w + f' 항목 {j + 1}', it, LIMITS['item']) for j, it in enumerate(s.get('items') or [])]
        bad_ids = [f for f in s.get('facts') or [] if f not in fact_ids]
        if bad_ids:
            out.append({'level': 'warn', 'where': w, 'msg': f"없는 사실 번호 {', '.join(bad_ids)}"})

    for where, t, lim in texts:
        t = _s(t)
        if not t:
            continue
        for b in banned:
            if b and b in t:
                if b in fact_blob:      # 사실표(라벨 등)에 그대로 있는 표현 — 예: 원재료 '땅콩 100%'
                    out.append({'level': 'warn', 'where': where,
                                'msg': f'"{b}" — 사실표에 있는 표현입니다. 같은 뜻으로 쓰였는지 확인하세요'})
                else:
                    out.append({'level': 'bad', 'where': where, 'msg': f'쓰지 않는 표현 "{b}"'})
        extra = sorted(n for n in _nums(t) if n not in allowed)
        if extra and '(recipe)' in where:
            # 🍳 레시피·활용법의 분량·시간(물 500ml·2분)은 상품 주장이 아니라 조리 안내 — 알림만
            out.append({'level': 'info', 'where': where,
                        'msg': f"조리 분량·시간 {', '.join(extra)} — 상품 정보(용량·함량)로 읽히지 않는지만 확인하세요"})
        elif extra:
            out.append({'level': 'bad', 'where': where,
                        'msg': f"사실표에 없는 숫자 {', '.join(extra)} — 근거를 확인하거나 지우세요"})
        if len(t) > lim:
            out.append({'level': 'info', 'where': where, 'msg': f'{len(t)}자 — {lim}자 이내 권장'})
    if not plan.get('sections'):
        out.append({'level': 'warn', 'where': '섹션', 'msg': '섹션이 없습니다'})
    # 첫 화면 4요소 중 단위 가격 — 사실표에 있는데 첫 화면에 없으면 (가성비가 핵심인 상품에서 가장 큰 손실)
    up = next((x['v'] for x in facts if x['k'] == '단위 가격'), '')
    if up:
        hero = next((s for s in plan.get('sections') or [] if s.get('type') == 'hero'), {})
        first = ' '.join([_s(plan.get('headline')), _s(plan.get('subcopy')), _s(hero.get('title')),
                          _s(hero.get('body')), _s(hero.get('overlay'))] + list(hero.get('items') or []))
        if '당' not in first:
            out.append({'level': 'warn', 'where': '첫 화면',
                        'msg': f'단위 가격({up})이 첫 화면에 없습니다 — hero 항목에 넣으면 가성비가 바로 보입니다'})
    out += flow_check(plan)
    return out


_STAGE = {'hero': 0, 'problem': 1, 'empathy': 1, 'story': 1, 'features': 2, 'howto': 2, 'recipe': 2, 'lifestyle': 2,
          'photo': 3, 'size': 3, 'spec': 3, 'fit': 3, 'costco': 4, 'notice': 4}


def flow_check(plan):
    """스토리 흐름(공감 → 해결 → 증명 → 안심) 검사 — 경고만."""
    out = []
    types = [s.get('type') for s in plan.get('sections') or []]
    if not types:
        return out
    if not any(t in ('problem', 'empathy') for t in types):
        out.append({'level': 'info', 'where': '흐름', 'msg': '공감 섹션(problem·empathy)이 없습니다 — 스펙부터 시작하면 설명서처럼 읽힙니다'})
    for i, t in enumerate(types):
        if t in ('problem', 'empathy'):
            late = [x for x in types[:i] if _STAGE.get(x, 0) >= 3]
            if late:
                out.append({'level': 'info', 'where': f'섹션 {i + 1}({t})',
                            'msg': f"공감 섹션이 증명·안내({', '.join(late)}) 뒤에 있습니다 — 앞으로 옮기면 흐름이 자연스럽습니다"})
                break
    for i, s in enumerate(plan.get('sections') or []):
        if s.get('type') == 'features':
            its = [x for x in s.get('items') or [] if x.strip()]
            flat = [x for x in its if not re.search(r'—|–|:|：|\s-\s', x)]
            if its and len(flat) == len(its):
                out.append({'level': 'info', 'where': f'섹션 {i + 1}(features)',
                            'msg': "특징이 기능만 나열돼 있습니다 — '기능 — 고객에게 좋은 점' 꼴로 쓰면 설득력이 올라갑니다"})
    return out


# ── 생성 ─────────────────────────────────────────────────────────
def _log(username, source, cat_key, version, provider, name, plan, checks, mode='quick', kit='', meeting=None):
    conn = get_auth_db()
    try:
        conn.execute("""CREATE TABLE IF NOT EXISTS detail_design_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT, username TEXT, source TEXT,
            cat_key TEXT, prompt_version INTEGER, provider TEXT, product_name TEXT,
            plan_json TEXT, checks_json TEXT)""")
        cols = {r[1] for r in conn.execute("PRAGMA table_info(detail_design_log)")}
        for c, t in (('mode', 'TEXT'), ('kit_id', 'TEXT'), ('meeting_json', 'TEXT')):
            if c not in cols:
                conn.execute(f"ALTER TABLE detail_design_log ADD COLUMN {c} {t}")
        cur = conn.execute(
            "INSERT INTO detail_design_log (created_at, username, source, cat_key, prompt_version, provider,"
            " product_name, plan_json, checks_json, mode, kit_id, meeting_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (datetime.now().strftime('%Y-%m-%d %H:%M:%S'), username, source, cat_key, int(version or 0),
             provider, name, json.dumps(plan, ensure_ascii=False), json.dumps(checks, ensure_ascii=False),
             mode, kit, json.dumps(meeting or [], ensure_ascii=False)))
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


# ── 연출사진 (C단계) ─────────────────────────────────────────────
TONE_MOOD = {
    'fresh_food': '밝고 산뜻한 자연광, 흰색·초록 계열', 'warm_food': '따뜻한 아침 햇살, 나무·크림색 계열',
    'premium': '차분하고 고급스러운 어두운 배경, 은은한 조명', 'clean_living': '깨끗한 흰색·하늘색 계열 생활 공간',
    'family': '따뜻하고 부드러운 파스텔 톤 가정 공간', 'beauty': '부드러운 연분홍·베이지 톤, 여백 많은 구도',
}


def scene_prompt(cfg, name, visual, tone='', context='', has_ref=False):
    L = cfg['layers']
    return '\n'.join(x for x in [
        L.get('scene') or DEFAULT_CFG['layers']['scene'],
        f"상품: {_clip(name, 80)}",
        f"장면: {_clip(visual, 200) or '이 상품을 실제로 쓰는 자연스러운 생활 장면'}",
        f"이 사진이 들어갈 상세페이지 내용(장면의 근거): {_clip(context, 300)}" if str(context or '').strip() else '',
        ('두 번째 사진은 포장에 인쇄된 사용법·특징 그림이다. 그 내용(순서·재료·사용 상황)을 실제 사진 장면으로 다시 연출한다. '
         '포장의 그림·글자를 그대로 베껴 넣지 않는다. 상품 모양과 포장은 첫 번째 사진을 따른다.') if has_ref else '',
        f"분위기: {TONE_MOOD.get(tone, '')}" if TONE_MOOD.get(tone) else '',
    ] if x)


VISUAL_SYS = """너는 상세페이지 사진 연출가다. 섹션 내용을 보고 AI 이미지 생성기에 줄 '사진 연출 지시'를 한국어 한두 문장(100자 이내)으로 쓴다.
넣을 것: 장소, 시간·빛, 상품을 둔 자리, 곁들일 소품(내용에 나온 것 위주), 분위기. 사람은 얼굴 없이 손만.
넣지 말 것: 사진 속 글자·문구, 상품 모양·포장 묘사(실제와 달라진다), 효능 연출.
출력: 연출 지시 문장만. 따옴표·설명 없이."""


def suggest_visual(username, name, stype, title, body, tone='', ref_note=''):
    """섹션 제목·본문 → '사진 연출 지시' 예시 문장(글 AI 1회, 약 1원)."""
    import ai_service
    from photo_register_service import _keys
    _s0, ak, gk = _keys(username)
    if not (ak or gk):
        raise ValueError('AI 키가 없습니다')
    user = '\n'.join(x for x in [
        f"상품: {_clip(name, 80)}", f"섹션 종류: {SECTION_TYPES.get(stype, stype)}",
        f"제목: {_clip(title, 60)}", f"본문: {_clip(body, 400)}",
        f"분위기: {TONE_MOOD.get(tone, '')}" if TONE_MOOD.get(tone) else '',
        '참고 사진(포장의 사용법 그림)을 함께 쓴다 — 그 순서를 실제 장면으로.' if ref_note else '',
    ] if x)
    txt, err, _p = ai_service.ai_complete(VISUAL_SYS, user, gemini_key=gk, anthropic_key=ak,
                                          max_tokens=300, feature='detail')
    v = re.sub(r'\s+', ' ', str(txt or '')).strip().strip('"\'“”')
    if not v:
        raise ValueError(f'연출 지시를 만들지 못했습니다: {err or "응답 없음"}')
    return v[:200]


PKG_SYS = """너는 상품 포장 사진에 인쇄된 글을 읽어 상세페이지용 사실을 뽑는다.
뽑을 것: 즐기는 법·사용법(단계별, '사용법 1' '사용법 2'…), 특징·원료 강조 문구, 맛·향·식감 설명, 활용 팁, 구성.
빼는 것: 영양정보 표·원재료명·보관방법·주의사항·제조사·바코드(한글표시사항으로 따로 받는다), 영어 문구의 단순 반복.
규칙: 사진에 인쇄된 내용만. 해석·효능·과장을 더하지 않는다. 글자가 안 보이면 쓰지 않는다. v는 80자 이내.
[출력 — 이 JSON만] {"facts": [{"k": "사용법 1", "v": "얼음컵을 준비한다"}, {"k": "특징", "v": "..."}]}"""


def read_package(username, images, log=None):
    """포장 사진들(뒷면·옆면) → 사실표 추가 행 [{k, v, src:'포장 사진 n'}]. 사진마다 비전 AI 1회."""
    import ai_service
    from photo_register_service import _keys
    log = log or (lambda m: None)
    _s0, ak, gk = _keys(username)
    if not (ak or gk):
        raise ValueError('AI 키가 없습니다')
    out, errs = [], []
    for n, (b, mt) in enumerate(images[:4], 1):
        log(f'포장 사진 읽는 중… {n}/{min(len(images), 4)}')
        txt, err, _p = ai_service.ai_vision(PKG_SYS, '이 포장 사진에서 상세페이지에 쓸 사실을 뽑아라. JSON만.', b, mt,
                                            gemini_key=gk, anthropic_key=ak, max_tokens=1500, max_edge=1600,
                                            feature='detail')
        r = ai_service._extract_json(txt, where='detail_package') if txt else None
        if not isinstance(r, dict):
            errs.append(f'{n}번: {err or "읽지 못함"}')
            continue
        for x in (r.get('facts') or [])[:15]:
            if isinstance(x, dict) and _s(x.get('v')):
                k, v = _clip(x.get('k'), 30) or '포장 문구', _clip(x.get('v'), 120)
                if not any(o['v'] == v for o in out):
                    out.append({'k': k, 'v': v, 'src': f'포장 사진 {n}'})
    if not out and errs:
        raise ValueError('포장 사진을 읽지 못했습니다 — ' + ' · '.join(errs))
    return {'facts': out[:30], 'errors': errs}


# ── 📷 사진으로 섹션 채우기 — 포장의 조리법·주의사항 면을 그 섹션 글로 옮긴다 ──
SEC_READ_HINT = {
    'howto': '조리·사용 방법. items = 단계마다 한 줄(사진의 순서·숫자 그대로: 물 양·시간·온도), body = 팁 한 줄(있을 때)',
    'notice': '보관·취급 주의사항. items = 주의사항 한 줄씩(중요한 것 먼저, 최대 5개)',
    'spec': '구성·용량·원재료 요약. items = "항목 — 내용" 한 줄씩',
    'features': '포장에 강조된 특징. items = "특징 — 그래서 좋은 점" 한 줄씩(좋은 점도 사진에 있는 말로만)',
}
SEC_READ_SYS = """너는 상품 포장 사진에 인쇄된 내용을 상세페이지 한 섹션의 글로 옮겨 적는다.
규칙: 사진에 인쇄된 내용만 쓴다. 효능·과장·새 숫자를 더하지 않는다. 숫자(물 양·시간·온도·개수)는 사진 그대로.
문장은 짧고 부드러운 존댓말로 다듬되 뜻을 바꾸지 않는다. 글자가 안 보이면 쓰지 않는다.
visual: 이 사진의 그림·순서를 실제 사진 장면으로 연출하는 지시(한국어 한두 문장, 100자 이내, 글자·로고 넣지 말 것).
facts: 글에 쓴 사실(특히 숫자가 든 것)을 사실표에 더할 행으로.
[출력 — 이 JSON만]
{"title": "섹션 제목 (20자 이내)", "body": "본문 (120자 이내, 없으면 빈 문자열)",
 "items": ["항목 (30자 이내)"], "visual": "연출 지시", "facts": [{"k": "조리법 1", "v": "냄비에 물 450ml를 넣고 끓인다"}]}"""


def read_section(username, b, mt, name, stype):
    """사진 1장 → 그 섹션 종류에 맞는 {title, body, items, visual, facts}. 비전 AI 1회."""
    import ai_service
    from photo_register_service import _keys
    _s0, ak, gk = _keys(username)
    if not (ak or gk):
        raise ValueError('AI 키가 없습니다')
    hint = SEC_READ_HINT.get(stype) or f"{SECTION_TYPES.get(stype, stype)}에 들어갈 내용"
    user = (f"상품: {_clip(name, 80)}\n섹션 종류: {stype} — {hint}\n"
            "사진에서 이 섹션에 해당하는 부분만 골라 옮겨라(다른 부분은 무시). JSON만.")
    txt, err, _p = ai_service.ai_vision(SEC_READ_SYS, user, b, mt, gemini_key=gk, anthropic_key=ak,
                                        max_tokens=1500, max_edge=1600, feature='detail')
    r = ai_service._extract_json(txt, where='detail_section_read') if txt else None
    if not isinstance(r, dict):
        raise ValueError(f'사진을 읽지 못했습니다: {err or "AI 응답을 읽지 못함"}')
    items = [_clip(x, 60) for x in (r.get('items') or []) if _s(x)][:8]
    facts = [{'k': _clip(x.get('k'), 30) or '포장 문구', 'v': _clip(x.get('v'), 120), 'src': '섹션 사진'}
             for x in (r.get('facts') or []) if isinstance(x, dict) and _s(x.get('v'))][:12]
    if not (items or _s(r.get('body'))):
        raise ValueError('사진에서 이 섹션에 쓸 내용을 찾지 못했습니다 — 해당 부분이 잘 보이게 다시 찍어 주세요')
    return {'title': _clip(r.get('title'), 40), 'body': _clip(r.get('body'), 200), 'items': items,
            'visual': _clip(r.get('visual'), 150), 'facts': facts}


# ── 🍳 레시피·활용법 추천 — 식품은 이 상품으로 만드는 요리, 그 외는 활용법 (12/7) ──
USES_SYS = """너는 상세페이지에 넣을 '이 상품 활용 아이디어'를 쓴다.
식품이면 이 상품을 주재료로 집에서 쉽게 만드는 레시피, 식품이 아니면 생활 속 활용법을 쓴다.
규칙:
- 상품 정보(용량·원산지·성분·효능·인증·수상)는 사실표에 있는 것만 쓰고 새로 만들지 않는다.
- 질병·건강 효능, 다이어트, '최고·1위' 같은 표현 금지. 맛·편의·상황 위주로.
- 포장에 적힌 기본 조리법을 그대로 반복하지 말고, 한 단계 응용한 아이디어(곁들임·토핑·변형·다른 상황)를 낸다.
- 재료는 마트에서 흔히 사는 것만. 단계는 3~5개, 한 단계 40자 이내, 분량·시간은 보통 가정 기준으로.
- visual: 완성 장면 사진 연출 지시(글자·로고 없이, 100자 이내).
[출력 — 이 JSON만]
{"ideas": [{"title": "요리·활용 이름 (20자 이내)", "body": "한 줄 소개 (60자 이내)",
            "need": "추가 재료·준비물 (40자 이내, 없으면 빈 문자열)", "items": ["단계 1", "단계 2"], "visual": "..."}]}"""


def suggest_uses(username, name, cat_key='', facts=None, count=3):
    """상품명·사실표 → 레시피(식품)·활용법 아이디어 [{title, body, items, visual}]. 글 AI 1회."""
    import ai_service
    from photo_register_service import _keys
    _s0, ak, gk = _keys(username)
    if not (ak or gk):
        raise ValueError('AI 키가 없습니다')
    kind = '식품 — 레시피' if cat_key == 'food' else (CATEGORIES.get(cat_key, '생활') + ' — 활용법')
    fx = '\n'.join(f"- {_clip(f, 100)}" for f in (facts or [])[:25] if _s(f))
    user = '\n'.join(x for x in [
        f"상품: {_clip(name, 80)}", f"분류: {kind}", f"아이디어 수: {max(1, min(int(count or 3), 4))}",
        f"[사실표]\n{fx}" if fx else '', 'JSON만.',
    ] if x)
    txt, err, _p = ai_service.ai_complete(USES_SYS, user, gemini_key=gk, anthropic_key=ak,
                                          max_tokens=1800, feature='detail')
    r = ai_service._extract_json(txt, where='detail_uses') if txt else None
    ideas = []
    for x in ((r or {}).get('ideas') or [])[:4] if isinstance(r, dict) else []:
        if not isinstance(x, dict):
            continue
        items = [_clip(i, 60) for i in (x.get('items') or []) if _s(i)][:6]
        if not (_s(x.get('title')) and items):
            continue
        need = _clip(x.get('need'), 60)
        ideas.append({'title': _clip(x.get('title'), 40),
                      'body': ' · '.join(v for v in [_clip(x.get('body'), 100), f"준비: {need}" if need else ''] if v),
                      'items': items, 'visual': _clip(x.get('visual'), 150)})
    if not ideas:
        raise ValueError(f'아이디어를 만들지 못했습니다: {err or "AI 응답을 읽지 못함"}')
    return {'ideas': ideas}


# 단계 수 → (열, 행, 비율). 한 장 안에 같은 크기 칸으로 나눠 그리게 한다.
_SHEET_GRID = {1: (1, 1, '4:3'), 2: (2, 1, '16:9'), 3: (3, 1, '21:9'), 4: (2, 2, '1:1'),
               5: (3, 2, '3:2'), 6: (3, 2, '3:2')}


def make_step_sheet(username, img, mt, name, steps, tone='', ref=None, title='', log=None):
    """조리·사용 단계 전체 → 칸으로 나뉜 연출사진 **1장**(AI 1회, 약 55원).
    글자는 AI가 그리지 않는다(한글이 깨진다) — 화면이 칸 번호와 단계 글을 정확히 얹어 한 장 카드로 만든다.
    반환 {sheet: data URL, cols, rows}."""
    import ai_service
    from photo_register_service import _keys
    log = log or (lambda m: None)
    _s0, _ak, gk = _keys(username)
    if not gk:
        raise ValueError('Gemini 키가 없습니다 — 단계 이미지는 Gemini로만 만듭니다(관리자 공용 키 확인)')
    steps = [_clip(x, 80) for x in steps if _s(x)][:6]
    if not steps:
        raise ValueError('단계(항목)가 없습니다 — 먼저 단계를 한 줄씩 적으세요')
    cols, rows, aspect = _SHEET_GRID[len(steps)]
    base = get_cfg()['layers'].get('scene') or DEFAULT_CFG['layers']['scene']
    order = '왼쪽에서 오른쪽' + (', 윗줄 다음 아랫줄' if rows > 1 else '')
    prompt = '\n'.join(x for x in [
        base,
        f"상품: {_clip(name, 80)}" + (f" / 요리·활용: {_clip(title, 40)}" if title else ''),
        f"이미지 한 장을 가로 {cols}칸 × 세로 {rows}줄, 같은 크기의 칸 {len(steps)}개로 나눈다. "
        f"칸 사이는 얇은 흰 여백. 칸 순서는 {order}." + (' 남는 칸은 완성 요리 장면.' if cols * rows > len(steps) else ''),
        *[f"{i}번 칸: {t}" for i, t in enumerate(steps, 1)],
        '모든 칸은 같은 주방·같은 조리도구·같은 그릇·같은 조명으로 이어지는 한 세트처럼. 사람은 얼굴 없이 손만.',
        '사진 속에 글자·숫자·번호·화살표·로고를 절대 넣지 않는다(번호와 설명은 나중에 따로 얹는다).',
        ('참고 사진은 포장에 인쇄된 조리법 그림이다 — 그 순서·도구를 따르되 그림·글자를 베끼지 않는다.' if ref else ''),
        f"분위기: {TONE_MOOD.get(tone, '')}" if TONE_MOOD.get(tone) else '',
    ] if x)
    log('단계 이미지 만드는 중… (AI 1회, 10~40초)')
    data, mime, err = ai_service.gemini_image(gk, prompt, img, mt, aspect=aspect, feature='detail_img',
                                              extra_images=[ref] if ref else None)
    if not data:
        raise ValueError(f'단계 이미지 생성 실패: {err}')
    try:
        import io
        from PIL import Image
        im = Image.open(io.BytesIO(data)).convert('RGB')
        im.thumbnail((1600, 1600))
        buf = io.BytesIO()
        im.save(buf, 'JPEG', quality=88)
        data, mime = buf.getvalue(), 'image/jpeg'
    except Exception:
        pass
    import base64
    return {'sheet': f"data:{mime};base64,{base64.b64encode(data).decode()}", 'cols': cols, 'rows': rows,
            'n': len(steps)}


# ── 🎬 AI 영상 (Gemini Omni Flash) ────────────────────────────────
VIDEO_DIR_NAME = 'detail_videos'
VIDEO_KEEP_SEC = 24 * 3600          # 서버에는 하루만 둔다(디스크) — 받아 두세요


def _vprefix(username):
    import hashlib
    return 'v' + hashlib.sha1(str(username).encode('utf-8')).hexdigest()[:12]


def _video_dir():
    import os
    from db_core import DATA_DIR
    d = os.path.join(DATA_DIR, VIDEO_DIR_NAME)
    os.makedirs(d, exist_ok=True)
    return d


_COOK_LINES = [
    '조리 과정 영상이다. 아래 장면의 단계를 적힌 순서대로 자연스럽게 이어서 보여준다(단계 사이는 부드러운 컷 전환 가능).',
    '단계에 없는 재료·도구·과정을 지어내지 않는다. 김·물·국물·면 같은 질감은 실제 조리처럼 사실적으로.',
    '마지막 1~2초는 완성된 음식을 그릇에 담아 보여주고, 포장(첨부 사진의 상품)을 옆에 함께 둔다.',
]


def video_prompt(name, scene, tone='', sound='music', kind=''):
    snd = {'music': '잔잔한 배경음악을 넣는다.', 'ambient': '음악 없이 장면에 어울리는 조용한 주변 소리만.',
           'none': '음악·말소리 없이 아주 조용하게.'}.get(sound, '')
    return '\n'.join(x for x in [
        '쇼핑몰 상세페이지용 짧은 제품 영상. 첨부 사진 속 상품이 주인공이다.',
        '상품의 모양·색·포장 디자인·글자를 첨부 사진과 똑같이 유지한다. 포장 글자를 새로 지어내거나 바꾸지 않는다.',
        '화면에 자막·문구·로고를 새로 넣지 않는다. 사람은 얼굴 없이 손만. 과장된 효능 연출을 하지 않는다.',
        '카메라는 천천히 부드럽게 움직인다(살짝 다가가기·돌기). 밝고 깨끗한 실사 광고 느낌.',
        *(_COOK_LINES if kind == 'cook' else []),
        f"상품: {_clip(name, 80)}",
        f"장면: {_clip(scene, 500 if kind == 'cook' else 300) or '깔끔한 테이블 위 상품을 천천히 돌아보는 장면'}",
        f"분위기: {TONE_MOOD.get(tone, '')}" if TONE_MOOD.get(tone) else '',
        snd,
    ] if x)


def make_video(username, img, mt, name, scene, tone='', duration=8, aspect='16:9', sound='music', log=None,
               kind=''):
    """제품 사진 → AI 영상(mp4)을 서버에 하루 보관. 반환 {id, seconds, size_kb}. 실패면 ValueError."""
    import os
    import time
    import ai_service
    from photo_register_service import _keys
    log = log or (lambda m: None)
    _s0, _ak, gk = _keys(username)
    if not gk:
        raise ValueError('Gemini 키가 없습니다 — 영상은 Gemini로만 만듭니다(관리자 공용 키 확인)')
    duration = max(3, min(15, int(duration or 8)))
    aspect = aspect if aspect in ('16:9', '9:16') else '16:9'
    d = _video_dir()
    for f in os.listdir(d):                  # 하루 지난 영상 정리
        p = os.path.join(d, f)
        try:
            if time.time() - os.path.getmtime(p) > VIDEO_KEEP_SEC:
                os.remove(p)
        except Exception:
            pass
    log(f'영상 만드는 중… (AI, {duration}초 영상 — 1~3분 걸릴 수 있음)')
    data, err = ai_service.gemini_video(gk, video_prompt(name, scene, tone, sound, kind), img, mt,
                                        duration=duration, aspect=aspect)
    if not data:
        raise ValueError(f'영상 생성 실패: {err}')
    vid = f"{_vprefix(username)}_{datetime.now().strftime('%Y%m%d%H%M%S%f')}"
    with open(os.path.join(d, vid + '.mp4'), 'wb') as w:
        w.write(data)
    return {'id': vid, 'seconds': duration, 'size_kb': len(data) // 1024, 'aspect': aspect,
            'model': ai_service.GEMINI_VIDEO_MODEL}


def video_path(username, vid):
    """본인 영상만 — 경로 조작 막기."""
    import os
    safe = re.sub(r'[^0-9A-Za-z_-]', '', str(vid or ''))
    if not safe or safe != vid or not safe.startswith(_vprefix(username) + '_'):
        return None
    p = os.path.join(_video_dir(), safe + '.mp4')
    return p if os.path.isfile(p) else None


def make_scene(username, img, mt, name, visual, tone='', log=None, context='', ref=None):
    """제품 사진 → AI 연출사진(JPEG). 반환 {jpeg: data URL, w, h, model}. 실패면 ValueError."""
    import ai_service
    from photo_register_service import _keys
    log = log or (lambda m: None)
    _s0, _ak, gk = _keys(username)
    if not gk:
        raise ValueError('Gemini 키가 없습니다 — 연출사진은 Gemini로만 만듭니다(관리자 공용 키 확인)')
    prompt = scene_prompt(get_cfg(), name, visual, tone, context, has_ref=bool(ref))
    log('연출사진 만드는 중… (AI, 10~30초)')
    data, mime, err = ai_service.gemini_image(gk, prompt, img, mt, feature='detail_img',
                                              extra_images=[ref] if ref else None)
    if not data:
        raise ValueError(f'연출사진 생성 실패: {err}')
    # 화면으로 넘길 크기 줄이기(PNG 1~3MB → 긴 변 1200px JPEG)
    try:
        import io
        from PIL import Image
        im = Image.open(io.BytesIO(data)).convert('RGB')
        im.thumbnail((1200, 1200))
        buf = io.BytesIO()
        im.save(buf, 'JPEG', quality=88)
        data, mime, (w, h) = buf.getvalue(), 'image/jpeg', im.size
    except Exception:
        w = h = 0
    import base64
    return {'jpeg': f"data:{mime};base64,{base64.b64encode(data).decode()}", 'w': w, 'h': h,
            'model': ai_service.GEMINI_IMAGE_MODEL}


def mark_registered(log_id, username, origin_no, n_imgs, tone=''):
    """디자인으로 등록된 상품을 생성 기록에 잇는다 — 어느 프롬프트 버전·톤으로 만든 상세페이지인지."""
    if not log_id:
        return
    conn = get_auth_db()
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(detail_design_log)")}
        for c, t in (('origin_no', 'TEXT'), ('design_imgs', 'INTEGER'), ('tone_used', 'TEXT'),
                     ('registered_at', 'TEXT')):
            if cols and c not in cols:
                conn.execute(f"ALTER TABLE detail_design_log ADD COLUMN {c} {t}")
        conn.execute("UPDATE detail_design_log SET origin_no=?, design_imgs=?, tone_used=?, registered_at=?"
                     " WHERE id=? AND username=?",
                     (str(origin_no or ''), int(n_imgs or 0), tone if tone in TONES else '',
                      datetime.now().strftime('%Y-%m-%d %H:%M:%S'), int(log_id), username))
        conn.commit()
    finally:
        conn.close()


def generate(username, img, mt, f, source='costco', extra='', log=None, mode='quick', kit_id=''):
    """기획안 생성. f: 화면 값(name, volume, brand, manufacturer, cat_full, sale_price,
    delivery, spec_rows, extra_facts). 반환 {plan, checks, facts, version, cat_key, log_id}."""
    import ai_service
    from photo_register_service import _keys
    log = log or (lambda m: None)
    s, ak, gk = _keys(username)
    if not (ak or gk):
        raise ValueError('AI 키가 없습니다 — 관리자에게 공용 AI 키 설정을 요청하세요')
    source = source if source in SOURCES else 'costco'
    cfg = get_cfg()
    cat_key = category_key(f.get('cat_full'))
    facts = build_facts(f)
    if len(facts) < 3:
        raise ValueError('사실표가 너무 비었습니다 — 상품명·용량·한글표시사항을 먼저 채워 주세요')
    kit = get_kit(kit_id)
    banned = all_banned(cfg, kit)
    meeting = []
    if mode == 'agency':
        import detail_agency
        raw, prov, meeting = detail_agency.run(ak, gk, img, mt, cfg, source, cat_key, facts, extra, kit, banned, log)
    else:
        system, user = build_prompt(cfg, source, cat_key, facts, extra, kit)
        log('기획안 쓰는 중… (AI)')
        txt, err, prov = ai_service.ai_vision(system, user, img, mt, gemini_key=gk, anthropic_key=ak,
                                              max_tokens=3500, feature='detail')
        raw = ai_service._extract_json(txt, where='detail_design') if txt else None
        if not raw:
            raise ValueError(f'기획안 생성 실패: {err or "AI 응답을 읽지 못했습니다"}')
    plan = normalize(raw, cat_key)
    if not (source == 'brand' and (kit or {}).get('story')):
        plan['sections'] = [x for x in plan['sections'] if x['type'] != 'story']   # 근거 없는 이야기는 버린다
    if source == 'costco':
        ensure_costco_notice(plan)
    log('검사 중… (금지어·숫자)')
    checks = check(plan, facts, banned)
    try:
        lid = _log(username, source, cat_key, cfg.get('version'), prov, _s(f.get('name')), plan, checks,
                   mode=mode, kit=(kit or {}).get('id', ''), meeting=meeting)
    except Exception:
        lid = None
    return {'plan': plan, 'checks': checks, 'facts': facts, 'version': cfg.get('version') or 0,
            'cat_key': cat_key, 'provider': prov, 'log_id': lid, 'mode': mode, 'meeting': meeting,
            'kit': kit}


def plan_to_text(plan):
    """기획안 → 상세설명 글(지금 등록 HTML의 상품명 아래 글). B단계 디자인 이미지 전까지 쓰는 길."""
    p = plan or {}
    out = [x for x in [_s(p.get('headline')), _s(p.get('subcopy'))] if x]
    for s in p.get('sections') or []:
        if s.get('type') in ('hero', 'spec', 'notice'):
            continue
        blk = [x for x in [_s(s.get('title')), _s(s.get('body'))] if x]
        blk += ['· ' + _s(i) for i in s.get('items') or [] if _s(i)]
        if blk:
            out.append('\n'.join(blk))
    return '\n\n'.join(out)
