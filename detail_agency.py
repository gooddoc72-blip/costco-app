"""🏢 에이전시 모드 (기획안 D단계) — 기획안을 'AI 회의'로 만든다.

빠른 모드는 AI 한 번(사진+사실표 → 기획안)이다. 에이전시 모드는 역할을 나눈다.
  ① 리서처: 사진·사실표 → 살 사람·구매 상황·걱정·팔 포인트(사실 번호와 함께) 정리(brief)
  ② 기획·카피: 빠른 모드와 같은 프롬프트 + brief → 기획안
  ③ 검수: 다른 AI(가능하면 Claude)가 사실표와 대조해 과장·사실표 밖 내용·약한 첫 화면을 지적
  ④ 수정: 검수가 통과시키지 않으면 지적을 반영해 한 번 다시 쓴다(최대 1회 — 비용·시간 한도)
마지막 금지어·숫자 검사는 빠른 모드와 같이 detail_design.check가 한다(AI 판단을 믿지 않는 코드 검사).
비용은 빠른 모드의 약 3~4배(AI 3~4회). 회의록은 detail_design_log.meeting_json에 남는다.
"""
import json

BRIEF_SYS = """너는 쇼핑몰 상세페이지 에이전시의 리서처다. 카피를 쓰지 않는다. 기획자가 쓸 재료만 정리한다.
규칙: 사실표와 사진에 있는 것만 근거로 삼는다. 효능·인증·수상·순위를 지어내지 않는다.
고객이 주인공이다 — 성분·스펙이 아니라 '어떤 상황에서 이 상품을 떠올리는가'로 정리한다.
[출력 형식 — 이 JSON 하나만]
{"buyer": "살 사람 (한 문장)",
 "situations": ["구매·사용 상황 — 구체적인 장면 (3개 이내)"],
 "worries": ["살 사람이 망설이는 이유 (3개 이내)"],
 "points": [{"point": "기능 — 그래서 고객에게 좋은 점", "facts": ["F1"]}],
 "not_for": ["이 상품이 맞지 않는 사람과 대안 (사실표 근거, 2개 이내, 없으면 빈 배열)"],
 "avoid": ["이 상품에서 특히 조심할 표현과 이유"],
 "tone_hint": "어울리는 톤과 이유 (한 문장)"}"""

REVIEW_SYS = """너는 쇼핑몰 상세페이지 에이전시의 검수자다. 기획안을 사실표와 한 줄씩 대조한다.
지적할 것:
1) 사실표에 없는 사실·숫자·효능·인증·비교 표현 (가장 중요)
2) 과장·단정 표현(최고·완벽·100% 등)과 의약품 오인 표현
3) 첫 화면(headline·subcopy)이 이 상품을 왜 사야 하는지 말하지 못함
4) 섹션 순서·중복(같은 말 반복), 너무 긴 문장
5) 스토리 흐름: 첫 화면 → 공감 → 해결 → 증명 → 안심 순서가 아니거나, 공감 없이 스펙부터 나열함
6) 특징이 기능만 나열하고 고객에게 좋은 점이 없음
7) 손실 압박·가짜 긴급성·근거 없는 선택 비율이나 만족도 숫자
좋은 기획안이면 억지로 지적하지 않는다. 5)·6)만 있으면 pass는 true로 두고 issues에만 적는다.
[출력 형식 — 이 JSON 하나만]
{"pass": true 또는 false, "score": 1~10,
 "issues": [{"where": "headline 또는 섹션 제목", "problem": "무엇이 문제인가", "fix": "어떻게 고치나"}]}
사실표 밖 내용이나 위반 소지가 하나라도 있으면 pass는 false."""


def _short(v, n=400):
    s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
    return s if len(s) <= n else s[:n] + '…'


def _review(ak, gk, plan, facts_txt, banned):
    import ai_service
    user = ('[사실표]\n' + facts_txt + '\n\n[쓰지 않는 표현]\n' + ', '.join(banned)
            + '\n\n[기획안]\n' + json.dumps(plan, ensure_ascii=False) + '\n\n검수 JSON만 출력하라.')
    txt, err, prov = None, '', ''
    if ak:      # 기획과 다른 AI가 보게 — Claude 우선
        txt, err = ai_service.claude_complete(ak, REVIEW_SYS, user, max_tokens=1500,
                                              model=ai_service.VISION_MODEL, feature='detail')
        prov = 'claude'
    if not txt:
        txt, err, prov = ai_service.ai_complete(REVIEW_SYS, user, gemini_key=gk, anthropic_key=ak,
                                                max_tokens=1500, feature='detail')
    r = ai_service._extract_json(txt, where='detail_agency_review') if txt else None
    if not isinstance(r, dict):
        return None, prov, err or '검수 응답을 읽지 못했습니다'
    issues = [i for i in (r.get('issues') or []) if isinstance(i, dict)][:10]
    return {'pass': r.get('pass') is True or not issues, 'score': r.get('score'), 'issues': issues}, prov, ''


def run(ak, gk, img, mt, cfg, source, cat_key, facts, extra, kit, banned, log):
    """반환 (raw_plan, provider, meeting[]). 실패면 ValueError."""
    import ai_service
    import detail_design as dd
    meeting = []
    facts_txt = dd.facts_text(facts)

    # ① 리서처
    log('🔎 리서처: 살 사람·상황 정리 중… (1/4)')
    t, e, p1 = ai_service.ai_vision(BRIEF_SYS, '[사실표]\n' + facts_txt + '\n\n첨부 사진은 이 상품의 대표 사진이다.',
                                    img, mt, gemini_key=gk, anthropic_key=ak, max_tokens=1500, feature='detail')
    brief = ai_service._extract_json(t, where='detail_agency_brief') if t else None
    if isinstance(brief, dict):
        meeting.append({'role': '리서처', 'provider': p1, 'out': brief})
    else:
        brief = None
        meeting.append({'role': '리서처', 'provider': p1, 'out': {'note': f'정리 실패 — 빠른 모드처럼 진행 ({e or "응답 없음"})'}})

    # ② 기획·카피
    log('✍️ 기획·카피: 기획안 쓰는 중… (2/4)')
    system, user = dd.build_prompt(cfg, source, cat_key, facts, extra, kit)
    if brief:
        user += ('\n\n[리서처 정리 — 참고용. 사실표에 없는 내용은 쓰지 말 것]\n'
                 + json.dumps(brief, ensure_ascii=False))
    t, e, prov = ai_service.ai_vision(system, user, img, mt, gemini_key=gk, anthropic_key=ak,
                                      max_tokens=3500, feature='detail')
    plan = ai_service._extract_json(t, where='detail_design') if t else None
    if not isinstance(plan, dict):
        raise ValueError(f'기획안 생성 실패: {e or "AI 응답을 읽지 못했습니다"}')
    meeting.append({'role': '기획·카피', 'provider': prov,
                    'out': {'headline': plan.get('headline'), 'subcopy': plan.get('subcopy'),
                            'sections': [x.get('title') for x in plan.get('sections') or [] if isinstance(x, dict)]}})

    # ③ 검수
    log('🧐 검수: 사실표와 대조 중… (3/4)')
    rv, p3, e3 = _review(ak, gk, plan, facts_txt, banned)
    if not rv:
        meeting.append({'role': '검수', 'provider': p3, 'out': {'note': f'검수 실패 — 코드 검사만 합니다 ({e3})'}})
        return plan, prov, meeting
    meeting.append({'role': '검수', 'provider': p3, 'out': rv})
    if rv['pass']:
        return plan, prov, meeting

    # ④ 수정 1회
    log('🔧 수정: 검수 지적 반영 중… (4/4)')
    fix_user = (user + '\n\n[직전 기획안]\n' + json.dumps(plan, ensure_ascii=False)
                + '\n\n[검수 지적 — 모두 반영해 기획안 전체를 다시 출력]\n'
                + '\n'.join(f"- {i.get('where', '')}: {i.get('problem', '')} → {i.get('fix', '')}"
                            for i in rv['issues']))
    t, e, p4 = ai_service.ai_vision(system, fix_user, img, mt, gemini_key=gk, anthropic_key=ak,
                                    max_tokens=3500, feature='detail')
    plan2 = ai_service._extract_json(t, where='detail_design') if t else None
    if isinstance(plan2, dict) and plan2.get('sections'):
        meeting.append({'role': '수정', 'provider': p4,
                        'out': {'headline': plan2.get('headline'), 'note': f"지적 {len(rv['issues'])}건 반영"}})
        return plan2, p4 or prov, meeting
    meeting.append({'role': '수정', 'provider': p4, 'out': {'note': f'수정 실패 — 처음 기획안을 씁니다 ({_short(e, 120)})'}})
    return plan, prov, meeting
