"""🏢 에이전시 모드 — 기획안을 광고대행사 회의처럼 만든다 (전자책 개정판 부록 A, 12/8 개편).

빠른 모드는 AI 한 번(사진+사실표 → 기획안)이다. 에이전시 모드는 역할을 나눈다.
  ① 플래너: 사진·사실표 → 브리프(목표·타깃 상황·구매 상황·망설임 순위·뻔한 말·한 줄 기획안 smp·근거·필수 항목)
  ② 기획·카피: 빠른 모드와 같은 프롬프트 + 브리프 → 기획안 (smp를 헤드카피 방향으로, 망설임 1~3을 섹션으로 푼다)
  ③ 아트디렉터: 섹션마다 컷 종류·앵글·조명·소품을 정해 visual(사진 지시)을 채운다 (글만, 사진은 안 봄)
  ④ CD 검수: 다른 AI(가능하면 Claude)가 S·F·C 항목을 통과/불통과로 판정, 불통과는 문구 인용 + 고칠 방법.
     코드 검사(금지어·사실표에 없는 숫자)의 '위반' 결과를 함께 넘긴다 — 숫자·금지어는 코드 판정이 우선.
  ⑤ 수정: 불통과가 있으면 지적을 반영해 한 번 다시 쓴다(최대 1회 — 비용·시간 한도)
단계별 지시문은 관리자 프롬프트 화면의 brief·artdir·review 층(detail_design.DEFAULT_CFG)이고,
출력 JSON 형식은 화면이 믿고 읽어야 하므로 여기 코드에 고정한다.
비용은 빠른 모드의 약 4~5배(AI 4~5회). 회의록은 detail_design_log.meeting_json에 남는다.
"""
import json

BRIEF_OUT = """[출력 형식 — 이 JSON 하나만, 설명·코드블록 없이]
{"objective": "행동 목표 1문장",
 "core_target": "처한 상황으로 정의한 타깃 1문장",
 "ceps": ["구매 상황·장면"],
 "barriers": [{"barrier": "망설이는 이유", "rank": 1, "facts": ["F1"]}],
 "cliches": ["쓰지 않을 뻔한 말"],
 "differentiators": ["사실표 안의 차별 포인트 후보"],
 "smp": "한 줄 기획안",
 "rtb": ["F2"],
 "tone": {"use": ["형용사"], "avoid": ["피할 톤"]},
 "mandatories": ["꼭 들어갈 것"],
 "success_checks": ["잘 됐다고 볼 체크"]}
규칙: 사실표와 사진에 있는 것만 근거로 삼는다. 효능·인증·수상·순위를 지어내지 않는다."""

ARTDIR_OUT = """[출력 형식 — 이 JSON 하나만]
{"cuts": [{"i": 0, "cut": "누끼|연출|디테일|사용|크기", "visual": "사진 지시 (한국어 1~2문장, 120자 이내)"}]}
i는 섹션 번호(0부터). 표·안내 섹션(spec·notice·costco)은 빼도 된다."""

REVIEW_OUT = """[출력 형식 — 이 JSON 하나만]
{"checks": [{"id": "S1", "pass": true, "quote": "문제 문구 그대로(불통과일 때)", "fix": "고칠 방법(불통과일 때)"}]}
S1~S4, F1~F3, C1~C4 열한 항목을 모두 판정한다. 근거가 애매하면 통과로 두고 억지로 지적하지 않는다."""

_CHECK_NAME = {
    'S1': '무엇·누구·왜', 'S2': 'smp 방향', 'S3': '망설임 해소', 'S4': '섹션당 한 메시지',
    'F1': '사실표 대조', 'F2': '과장·위반 표현', 'F3': '필수 항목',
    'C1': '뻔한 말', 'C2': '추상어', 'C3': '사진 지시', 'C4': '글자 수',
}


def _short(v, n=400):
    s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
    return s if len(s) <= n else s[:n] + '…'


def _layer(cfg, key):
    import detail_design as dd
    return (cfg.get('layers') or {}).get(key) or dd.DEFAULT_CFG['layers'][key]


def _text_call(ak, gk, system, user, max_tokens, where, claude_first=False):
    """글만 보는 호출. claude_first면 기획과 다른 AI가 보게 Claude 먼저."""
    import ai_service
    txt, err, prov = None, '', ''
    if claude_first and ak:
        txt, err = ai_service.claude_complete(ak, system, user, max_tokens=max_tokens,
                                              model=ai_service.VISION_MODEL, feature='detail')
        prov = 'claude'
    if not txt:
        txt, err, prov = ai_service.ai_complete(system, user, gemini_key=gk, anthropic_key=ak,
                                                max_tokens=max_tokens, feature='detail')
    r = ai_service._extract_json(txt, where=where) if txt else None
    return (r if isinstance(r, dict) else None), prov, err or ('' if txt else '응답 없음')


def _plan_brief(plan):
    """회의록용 요약."""
    return {'headline': plan.get('headline'), 'subcopy': plan.get('subcopy'),
            'sections': [x.get('title') for x in plan.get('sections') or [] if isinstance(x, dict)]}


def _artdir(ak, gk, cfg, plan, brief, source):
    secs = [s for s in plan.get('sections') or [] if isinstance(s, dict)]
    if not secs:
        return 0, '', '섹션 없음'
    lines = [f"{i}. [{s.get('type')}] {s.get('title', '')} — {_short(s.get('body', ''), 120)}"
             + (f" / 지금 지시: {s.get('visual')}" if s.get('visual') else '') for i, s in enumerate(secs)]
    user = ('[브리프]\n' + (json.dumps(brief, ensure_ascii=False) if brief else '(없음)')
            + f"\n\n[상품 출처] {'코스트코 매장 구매대행' if source == 'costco' else source}"
            + '\n\n[섹션]\n' + '\n'.join(lines) + '\n\n컷 지시 JSON만 출력하라.')
    r, prov, err = _text_call(ak, gk, _layer(cfg, 'artdir') + '\n\n' + ARTDIR_OUT, user, 2000, 'detail_agency_artdir')
    if not r:
        return 0, prov, err
    n = 0
    for c in r.get('cuts') or []:
        try:
            i = int(c.get('i'))
        except Exception:
            continue
        v = str(c.get('visual') or '').strip()
        if 0 <= i < len(secs) and v:
            cut = str(c.get('cut') or '').strip()
            secs[i]['visual'] = (f'[{cut}] ' if cut else '') + v[:160]
            n += 1
    return n, prov, ''


def _review(ak, gk, cfg, plan, brief, facts_txt, banned, code_bad):
    user = ('[사실표]\n' + facts_txt + '\n\n[쓰지 않는 표현]\n' + ', '.join(banned)
            + '\n\n[브리프]\n' + (json.dumps(brief, ensure_ascii=False) if brief else '(없음 — S2·S3·F3·C1은 기획안만 보고 판정)')
            + '\n\n[코드 검사에서 위반으로 잡힌 것]\n' + ('\n'.join(code_bad) if code_bad else '(없음)')
            + '\n\n[기획안]\n' + json.dumps(plan, ensure_ascii=False) + '\n\n검수 JSON만 출력하라.')
    r, prov, err = _text_call(ak, gk, _layer(cfg, 'review') + '\n\n' + REVIEW_OUT, user, 2000,
                              'detail_agency_review', claude_first=True)
    if not r:
        return None, prov, err or '검수 응답을 읽지 못했습니다'
    fails = []
    for c in r.get('checks') or []:
        if isinstance(c, dict) and c.get('pass') is False:
            cid = str(c.get('id') or '').upper()
            fails.append({'where': f"{cid} {_CHECK_NAME.get(cid, '')}".strip(),
                          'problem': _short(str(c.get('quote') or ''), 120), 'fix': _short(str(c.get('fix') or ''), 160)})
    # 코드 위반은 AI 판정과 상관없이 불통과로 넣는다
    fails += [{'where': '코드 검사', 'problem': b, 'fix': '사실표 값으로 바꾸거나 지운다'} for b in code_bad]
    n = len([c for c in r.get('checks') or [] if isinstance(c, dict)])
    return {'pass': not fails, 'score': f'{n - len(fails) + len(code_bad)}/{n} 통과' if n else None,
            'issues': fails[:14]}, prov, ''


def run(ak, gk, img, mt, cfg, source, cat_key, facts, extra, kit, banned, log):
    """반환 (raw_plan, provider, meeting[]). 실패면 ValueError. raw_plan['brief']에 브리프를 붙인다."""
    import ai_service
    import detail_design as dd
    meeting = []
    facts_txt = dd.facts_text(facts)

    # ① 플래너 — 브리프
    log('🧭 플래너: 브리프(타깃·망설임·한 줄 기획안) 정리 중… (1/5)')
    t, e, p1 = ai_service.ai_vision(_layer(cfg, 'brief') + '\n\n' + BRIEF_OUT,
                                    '[사실표]\n' + facts_txt
                                    + f"\n\n[상품 출처] {dd.SOURCES.get(source, source)}"
                                    + (('\n\n[추가 요청]\n' + extra.strip()) if extra and extra.strip() else '')
                                    + '\n\n첨부 사진은 이 상품의 대표 사진이다. 브리프 JSON만 출력하라.',
                                    img, mt, gemini_key=gk, anthropic_key=ak, max_tokens=2000, feature='detail')
    brief = ai_service._extract_json(t, where='detail_agency_brief') if t else None
    if isinstance(brief, dict):
        meeting.append({'role': '플래너', 'provider': p1,
                        'out': {k: brief.get(k) for k in ('smp', 'core_target', 'barriers', 'cliches', 'mandatories')
                                if brief.get(k)}})
    else:
        brief = None
        meeting.append({'role': '플래너', 'provider': p1, 'out': {'note': f'브리프 실패 — 빠른 모드처럼 진행 ({e or "응답 없음"})'}})

    # ② 기획·카피
    log('✍️ 기획·카피: 기획안 쓰는 중… (2/5)')
    system, user = dd.build_prompt(cfg, source, cat_key, facts, extra, kit)
    if brief:
        user += ('\n\n[브리프 — 이 방향으로 쓴다. 사실표에 없는 내용은 쓰지 말 것]\n'
                 + json.dumps(brief, ensure_ascii=False)
                 + '\n- 헤드카피는 smp 방향으로. 망설임 rank 1~3을 각각 근거 있는 섹션으로 푼다.'
                 + '\n- cliches에 있는 말은 쓰지 않는다. mandatories는 빠짐없이 넣는다.')
    t, e, prov = ai_service.ai_vision(system, user, img, mt, gemini_key=gk, anthropic_key=ak,
                                      max_tokens=3500, feature='detail')
    plan = ai_service._extract_json(t, where='detail_design') if t else None
    if not isinstance(plan, dict):
        raise ValueError(f'기획안 생성 실패: {e or "AI 응답을 읽지 못했습니다"}')
    meeting.append({'role': '기획·카피', 'provider': prov, 'out': _plan_brief(plan)})

    def finish(p):
        if brief:
            p['brief'] = brief
        return p

    # ③ 아트디렉터
    log('📷 아트디렉터: 섹션별 사진 컷 지시 쓰는 중… (3/5)')
    n, p3, e3 = _artdir(ak, gk, cfg, plan, brief, source)
    meeting.append({'role': '아트디렉터', 'provider': p3,
                    'out': {'note': f'사진 지시 {n}개 채움' if n else f'컷 지시 실패 — 기획안의 지시를 그대로 씁니다 ({e3})'}})

    # ④ CD 검수 (코드 검사 '위반' 결과를 함께)
    log('🧐 CD 검수: 항목별 통과/불통과 판정 중… (4/5)')
    code_bad = [f"{c['where']}: {c['msg']}" for c in dd.check(dd.normalize(plan, cat_key), facts, banned)
                if c['level'] == 'bad'][:10]
    rv, p4, e4 = _review(ak, gk, cfg, plan, brief, facts_txt, banned, code_bad)
    if not rv:
        meeting.append({'role': 'CD 검수', 'provider': p4, 'out': {'note': f'검수 실패 — 코드 검사만 합니다 ({e4})'}})
        return finish(plan), prov, meeting
    meeting.append({'role': 'CD 검수', 'provider': p4, 'out': rv})
    if rv['pass']:
        return finish(plan), prov, meeting

    # ⑤ 수정 1회 — 사진 지시는 아트디렉터 것을 지키게 직전 기획안을 통째로 넘긴다
    log('🔧 수정: 검수 지적 반영 중… (5/5)')
    fix_user = (user + '\n\n[직전 기획안]\n' + json.dumps(plan, ensure_ascii=False)
                + '\n\n[CD 검수 불통과 — 모두 반영해 기획안 전체를 다시 출력. 지적 없는 섹션·사진 지시는 그대로 둔다]\n'
                + '\n'.join(f"- {i.get('where', '')}: {i.get('problem', '')} → {i.get('fix', '')}"
                            for i in rv['issues']))
    t, e, p5 = ai_service.ai_vision(system, fix_user, img, mt, gemini_key=gk, anthropic_key=ak,
                                    max_tokens=3500, feature='detail')
    plan2 = ai_service._extract_json(t, where='detail_design') if t else None
    if isinstance(plan2, dict) and plan2.get('sections'):
        meeting.append({'role': '수정', 'provider': p5,
                        'out': {'headline': plan2.get('headline'), 'note': f"지적 {len(rv['issues'])}건 반영"}})
        return finish(plan2), p5 or prov, meeting
    meeting.append({'role': '수정', 'provider': p5, 'out': {'note': f'수정 실패 — 처음 기획안을 씁니다 ({_short(e, 120)})'}})
    return finish(plan), prov, meeting
