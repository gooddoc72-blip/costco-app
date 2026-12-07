'use client';
/**
 * 🎨 상세페이지 기획안 — 사진 등록 미리보기 안의 ③ 단계 (기획안 A단계).
 *
 * 화면 값(상품명·용량·한글표시사항·배송 설정…) → 서버가 사실표(F1~)를 만들고 AI 기획안을 받는다.
 * 금지어·사실표에 없는 숫자는 서버가 검사해 경고로 보여 준다(막지는 않는다).
 * 고친 뒤 '상세설명 채우기'로 지금 등록 흐름의 상세설명 글에 넣는다 —
 * 또는 🖼 디자인 이미지(B단계)를 그려 등록 때 상세페이지로 쓴다(onDesign).
 */
import { useEffect, useMemo, useRef, useState } from 'react';
import clsx from 'clsx';
import Link from 'next/link';
import { shrinkJpegB64 } from '@/lib/client/ptag';
import { waitJob, Delivery } from '@/lib/client/nreg';
import { ddesign, Plan, Section, Check, Fact, PlanResult, DesignMeta, Meeting } from '@/lib/client/ddesign';
import { renderDesign, designText, filePic, THEMES, Rendered } from '@/lib/client/detailRender';
import VideoPanel from './VideoPanel';

export interface DesignInput {
  photo: File | undefined; name: string; volume: string; brand: string; manufacturer: string;
  cat_full: string; sale: number; delivery: Delivery | null; rows: [string, string][];
  photos: File[];
  extra_facts?: { k: string; v: string; src?: string }[];   // 🔁 리뉴얼: 기존 상세 글(새 사실 금지의 근거)
}

/** 등록 직전에 부모(등록 화면)가 부른다 — 최신 기획안으로 다시 그려 한 장씩 올리고 주소를 돌려준다. */
export interface DesignOut { imgs: string[]; text: string; log_id: number | null; tone: string }
export interface DesignHook { count: number; make: (onMsg: (m: string) => void) => Promise<DesignOut> }

const inp = 'w-full border border-gray-200 rounded px-2 py-1 text-xs';
/** 🪄 AI 연출사진을 넣을 수 있는 섹션 — 실제 제품 사진 자리(hero·photo·size)와 표·안내(spec·notice·costco)는 뺀다 */
const SCENE_TYPES = ['lifestyle', 'howto', 'recipe', 'empathy', 'features', 'problem', 'story'];
/** 🍳 단계(items)마다 이미지를 만들 수 있는 섹션 */
const STEP_TYPES = ['howto', 'recipe'];

const ROLE_IC: Record<string, string> = { '리서처': '🔎', '기획·카피': '✍️', '검수': '🧐', '수정': '🔧' };
function MeetingLine({ m }: { m: Meeting }) {
  const o = m.out as Record<string, unknown>;
  const issues = Array.isArray(o.issues) ? (o.issues as { where?: string; problem?: string; fix?: string }[]) : null;
  return (
    <li className="border-l-2 border-violet-200 pl-2">
      <b>{ROLE_IC[m.role] || '•'} {m.role}</b> <span className="text-gray-400">{m.provider}</span>
      {issues ? (
        <div>{o.pass ? '✅ 통과' : '❌ 고칠 점 있음'}{o.score != null && ` · ${o.score}점`}
          {issues.map((x, i) => <div key={i} className="text-gray-600">- {x.where}: {x.problem} → {x.fix}</div>)}</div>
      ) : (
        <pre className="whitespace-pre-wrap text-gray-600 font-sans">{Object.entries(o).map(([k, v]) =>
          `${k}: ${Array.isArray(v) ? v.map(x => typeof x === 'object' ? JSON.stringify(x) : x).join(' / ') : typeof v === 'object' ? JSON.stringify(v) : v}`).join('\n')}</pre>
      )}
    </li>
  );
}

export default function DesignPlan({ input, disabled, onUseText, onDesign, openInit, designOnly, onView, initSource }: {
  input: DesignInput; disabled: boolean; onUseText: (t: string) => void;
  onDesign?: (d: DesignHook | null) => void;
  openInit?: boolean; designOnly?: boolean;   // 리뉴얼 화면: 처음부터 펼침 · '상세설명 채우기' 숨김
  onView?: (v: { imgs: string[]; text: string } | null) => void;   // 🧪 스튜디오: 그린 이미지를 부모가 내려받게
  initSource?: string;
}) {
  const [meta, setMeta] = useState<DesignMeta | null>(null);
  const [source, setSource] = useState(initSource || 'costco');
  const [mode, setMode] = useState<'quick' | 'agency'>('quick');
  const [kitId, setKitId] = useState('');
  // 📦 포장 사진에서 읽은 즐기는 법·특징 → 사실표에 더한다
  const [pkgSel, setPkgSel] = useState<number[]>([]);
  const [pkgFacts, setPkgFacts] = useState<{ k: string; v: string; src: string }[]>([]);
  const [pkgBusy, setPkgBusy] = useState('');
  const [visBusy, setVisBusy] = useState<number | null>(null);
  const thumbs = useMemo(() => input.photos.map(f => URL.createObjectURL(f)), [input.photos]);
  const [extra, setExtra] = useState('');
  const [busy, setBusy] = useState('');
  const [err, setErr] = useState('');
  const [res, setRes] = useState<PlanResult | null>(null);
  const [plan, setPlan] = useState<Plan | null>(null);
  const [checks, setChecks] = useState<Check[]>([]);
  const [used, setUsed] = useState('');
  // 🖼 디자인 이미지 (B단계)
  const [view, setView] = useState<Rendered[] | null>(null);
  const [rbusy, setRbusy] = useState(false);
  const [mix, setMix] = useState(true);
  const [useD, setUseD] = useState(false);
  const [sceneBusy, setSceneBusy] = useState<Record<number, string>>({});   // 🪄 연출사진 만드는 중(섹션 번호별)
  const anyScene = Object.keys(sceneBusy).length > 0;
  const kit = meta?.kits?.find(k => k.id === kitId) || null;
  const live = useRef({ plan, res, mix, photos: input.photos, kit });
  live.current = { plan, res, mix, photos: input.photos, kit };

  async function renderNow() {
    const L = live.current;
    if (!L.plan) throw new Error('기획안이 없습니다');
    const pics = await Promise.all(L.photos.slice(0, 6).map(f => filePic(f)));
    return renderDesign(L.plan, pics, { mix: L.mix, kit: L.kit });
  }
  async function draw() {
    setRbusy(true); setErr('');
    try { setView(await renderNow()); } catch (e) { setErr('디자인 그리기 실패: ' + (e as Error).message); }
    finally { setRbusy(false); }
  }
  // 미리보기를 연 뒤에는 고칠 때마다 0.8초 뒤 다시 그린다
  useEffect(() => {
    if (!view) return;
    const t = setTimeout(() => { renderNow().then(setView).catch(() => {}); }, 800);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [plan, mix, kitId]);
  useEffect(() => {
    onView?.(view && plan ? { imgs: view.map(r => r.jpeg), text: designText(plan) } : null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [view]);

  const hook = useRef<DesignHook['make']>(async (onMsg) => {
    onMsg('디자인 이미지 그리는 중…');
    const r = await renderNow();
    const L = live.current;
    if (!r.length || !L.plan) throw new Error('디자인 이미지가 없습니다');
    const imgs: string[] = [];
    for (let i = 0; i < r.length; i++) {
      onMsg(`디자인 이미지 올리는 중… ${i + 1}/${r.length}`);
      imgs.push((await ddesign.upload(r[i].jpeg.split(',')[1] || '', i)).url);
    }
    return { imgs, text: designText(L.plan), log_id: L.res?.log_id ?? null, tone: L.plan.tone };
  });
  useEffect(() => {
    onDesign?.(useD && view?.length ? { count: view.length, make: hook.current } : null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [useD, view?.length]);
  function toggleUse(on: boolean) {
    const bad = checks.filter(c => c.level === 'bad').length;
    if (on && bad && !confirm(`위반 소지 ${bad}건이 남아 있습니다. 그래도 이 디자인으로 등록할까요?`)) return;
    setUseD(on);
  }

  useEffect(() => { ddesign.meta().then(setMeta).catch(() => {}); }, []);

  async function make() {
    if (!input.photo) return;
    setBusy('사진 올리는 중…'); setErr(''); setUsed('');
    try {
      const { job } = await ddesign.plan({
        image: { name: 'p0.jpg', content_b64: await shrinkJpegB64(input.photo, 1600) },
        name: input.name, volume: input.volume, brand: input.brand, manufacturer: input.manufacturer,
        cat_full: input.cat_full, sale_price: input.sale, delivery: input.delivery,
        spec_rows: input.rows.filter(([k, v]) => k.trim() && v.trim()), source, extra,
        extra_facts: [...(input.extra_facts || []), ...pkgFacts.filter(x => x.v.trim())], mode, kit_id: kitId,
      });
      const r = await waitJob<PlanResult>(job, setBusy);
      setRes(r); setPlan(r.plan); setChecks(r.checks);
    } catch (e) { setErr((e as Error).message); }
    finally { setBusy(''); }
  }

  // 고칠 때마다 0.7초 뒤 다시 검사
  const first = useRef(true);
  useEffect(() => {
    if (!plan || !res) return;
    if (first.current) { first.current = false; return; }
    const t = setTimeout(() => {
      ddesign.check(plan, res.facts, kitId).then(r => setChecks(r.checks)).catch(() => {});
    }, 700);
    return () => clearTimeout(t);
  }, [plan, res]);

  async function useText() {
    if (!plan || !res) return;
    const bad = checks.filter(c => c.level === 'bad').length;
    if (bad && !confirm(`위반 소지 ${bad}건이 남아 있습니다. 그래도 상세설명에 넣을까요?`)) return;
    try {
      const r = await ddesign.text(plan, res.facts);
      onUseText(r.text); setUsed('✅ 상세설명에 넣었습니다 — 위 📝 상세설명에서 확인하세요');
    } catch (e) { setErr((e as Error).message); }
  }

  async function readPkg() {
    if (!pkgSel.length) return;
    setPkgBusy('사진 올리는 중…'); setErr('');
    try {
      const imgs = await Promise.all(pkgSel.map(async (n, j) => ({ name: `pkg${j}.jpg`, content_b64: await shrinkJpegB64(input.photos[n], 1600) })));
      const { job } = await ddesign.pkg(imgs);
      const r = await waitJob<{ facts: { k: string; v: string; src: string }[]; errors: string[] }>(job, setPkgBusy);
      setPkgFacts(r.facts);
      if (r.errors.length) setErr('일부 사진을 못 읽었습니다: ' + r.errors.join(' · '));
    } catch (e) { setErr('포장 사진: ' + (e as Error).message); }
    finally { setPkgBusy(''); }
  }

  async function fillVisual(i: number) {
    const s = plan?.sections[i];
    if (!plan || !s) return;
    setVisBusy(i); setErr('');
    try {
      const r = await ddesign.visual({ name: input.name, type: s.type, title: s.title,
        body: [s.body, ...s.items].filter(x => x && x.trim()).join('\n'), tone: plan.tone, ref: s.ref != null || !!s.refData });
      setSec(i, { visual: r.visual });
    } catch (e) { setErr('연출 지시: ' + (e as Error).message); }
    finally { setVisBusy(null); }
  }

  /** 섹션의 참고 사진(붙인 사진 우선, 아니면 고른 제품 사진) → base64 */
  async function refImg(s: Section): Promise<{ name: string; content_b64: string } | null> {
    if (s.refData) return { name: 'ref.jpg', content_b64: s.refData.split(',')[1] || '' };
    const f = s.ref != null ? input.photos[s.ref] : undefined;
    return f ? { name: 'ref.jpg', content_b64: await shrinkJpegB64(f, 1280) } : null;
  }

  async function attachRef(i: number, f: File | undefined) {
    if (!f) return;
    try { setSec(i, { refData: 'data:image/jpeg;base64,' + await shrinkJpegB64(f, 1280), ref: undefined }); }
    catch (e) { setErr('사진: ' + (e as Error).message); }
  }

  /** 📖 참고 사진에서 이 섹션 글 채우기 — 사진에서 읽은 사실은 사실표(📦 포장 사실)에도 더한다 */
  async function readSection(i: number) {
    const s = plan?.sections[i];
    if (!plan || !s) return;
    const say = (m: string) => setSceneBusy(b => ({ ...b, [i]: m }));
    say('사진 올리는 중…'); setErr('');
    try {
      const img = await refImg(s);
      if (!img) throw new Error('먼저 사진을 붙이거나 고르세요');
      const { job } = await ddesign.sectionRead(img, input.name, s.type);
      const r = await waitJob<{ title: string; body: string; items: string[]; visual: string; facts: { k: string; v: string; src: string }[] }>(job, say);
      const cur = plan.sections[i];
      if ((cur.title || cur.body || cur.items.some(x => x.trim()))
          && !confirm('이 섹션에 쓴 글을 사진에서 읽은 글로 바꿀까요?')) return;
      setSec(i, { title: r.title || cur.title, body: r.body, items: r.items, visual: r.visual || cur.visual });
      if (r.facts.length) {
        setPkgFacts(xs => [...xs, ...r.facts.filter(f => !xs.some(x => x.v === f.v))]);
        // 이번 기획안의 사실표에도 더한다 — 다시 검사할 때 '450ml'·'3분' 같은 숫자가 근거 없는 숫자로 잡히지 않게
        setRes(x => x && { ...x, facts: [...x.facts, ...r.facts.filter(f => !x.facts.some(o => o.v === f.v))
          .map((f, j) => ({ id: `F${x.facts.length + j + 1}`, ...f }))] });
      }
    } catch (e) { setErr('사진 읽기: ' + (e as Error).message); }
    finally { setSceneBusy(b => { const x = { ...b }; delete x[i]; return x; }); }
  }

  async function makeScene(i: number) {
    const s = plan?.sections[i];
    if (!plan || !s || !input.photo) return;
    const say = (m: string) => setSceneBusy(b => ({ ...b, [i]: m }));
    say('사진 올리는 중…'); setErr('');
    try {
      const { job } = await ddesign.scene({ name: 'p0.jpg', content_b64: await shrinkJpegB64(input.photo, 1024) },
        input.name, s.visual || s.title, plan.tone,
        [s.title, s.body, ...s.items].filter(x => x && x.trim()).join(' / '),
        await refImg(s));
      const r = await waitJob<{ jpeg: string }>(job, say);
      setSec(i, { image: r.jpeg });
    } catch (e) { setErr('연출사진: ' + (e as Error).message); }
    finally { setSceneBusy(b => { const x = { ...b }; delete x[i]; return x; }); }
  }

  /** 🍳 단계마다 연출사진 1장(장당 약 55원) — 붙인 사진(포장 조리법 면)이 있으면 그 순서를 따른다 */
  async function makeSteps(i: number) {
    const s = plan?.sections[i];
    if (!plan || !s || !input.photo) return;
    const st = s.items.map(x => x.trim()).filter(Boolean);
    if (!st.length) { setErr('단계(항목)를 먼저 한 줄씩 적으세요'); return; }
    if (!confirm(`단계 ${st.length}개마다 이미지를 만들까요?\n약 ${st.length * 55}원 · 장당 10~30초 걸립니다.`)) return;
    const say = (m: string) => setSceneBusy(b => ({ ...b, [i]: m }));
    say('사진 올리는 중…'); setErr('');
    try {
      const { job } = await ddesign.steps({ name: 'p0.jpg', content_b64: await shrinkJpegB64(input.photo, 1024) },
        input.name, st, s.title, plan.tone, await refImg(s));
      const r = await waitJob<{ steps: string[]; errors: string[] }>(job, say);
      setSec(i, { steps: r.steps });
      if (r.errors.length) setErr('일부 단계 이미지 실패: ' + r.errors.join(' · '));
    } catch (e) { setErr('단계 이미지: ' + (e as Error).message); }
    finally { setSceneBusy(b => { const x = { ...b }; delete x[i]; return x; }); }
  }

  /** 🍳 레시피(식품)·활용법 추천 → recipe 섹션으로 더한다(지울 것은 지우면 된다) */
  const [usesBusy, setUsesBusy] = useState('');
  async function suggestUses() {
    if (!plan || !res) return;
    setUsesBusy('시작…'); setErr('');
    try {
      const facts = res.facts.map(f => `${f.k}: ${f.v}`);
      const { job } = await ddesign.uses(input.name, res.cat_key, facts, 2);
      const r = await waitJob<{ ideas: { title: string; body: string; items: string[]; visual: string }[] }>(job, setUsesBusy);
      setPlan(x => {
        if (!x) return x;
        const add = r.ideas.map(d => ({ type: 'recipe', title: d.title, body: d.body, items: d.items,
          overlay: '', visual: d.visual, facts: [] as string[] }));
        // 조리법(howto) 바로 뒤, 없으면 증명(photo·size·spec) 앞에 넣는다
        const a = [...x.sections];
        let at = a.findIndex(z => z.type === 'howto');
        at = at >= 0 ? at + 1 : (() => { const k = a.findIndex(z => ['photo', 'size', 'spec', 'costco', 'notice'].includes(z.type)); return k >= 0 ? k : a.length; })();
        a.splice(at, 0, ...add);
        return { ...x, sections: a };
      });
    } catch (e) { setErr('레시피·활용법: ' + (e as Error).message); }
    finally { setUsesBusy(''); }
  }

  const set = (p: Partial<Plan>) => setPlan(x => x && { ...x, ...p });
  const setSec = (i: number, p: Partial<Section>) =>
    setPlan(x => x && { ...x, sections: x.sections.map((s, j) => j === i ? { ...s, ...p } : s) });
  const move = (i: number, d: number) => setPlan(x => {
    if (!x) return x;
    const a = [...x.sections]; const j = i + d;
    if (j < 0 || j >= a.length) return x;
    [a[i], a[j]] = [a[j], a[i]]; return { ...x, sections: a };
  });
  const del = (i: number) => setPlan(x => x && { ...x, sections: x.sections.filter((_, j) => j !== i) });
  const add = (type: string) => setPlan(x => x && {
    ...x, sections: [...x.sections, { type, title: '', body: '', items: [], overlay: '', visual: '', facts: [] }],
  });

  const nBad = checks.filter(c => c.level === 'bad').length;
  const nWarn = checks.filter(c => c.level === 'warn').length;

  return (
    <details open={openInit} className="border border-violet-200 rounded-lg p-2 text-sm">
      <summary className="text-xs font-semibold cursor-pointer text-violet-800">
        🎨 상세페이지 기획안 <span className="font-normal text-gray-500">(선택 · AI가 구성·카피를 제안)</span>
        {plan && <span className={clsx('ml-1 font-normal', nBad ? 'text-red-600' : 'text-green-700')}>
          · {nBad ? `위반 소지 ${nBad}` : '위반 소지 없음'}{nWarn ? ` · 확인 ${nWarn}` : ''}</span>}
      </summary>
      <div className="space-y-2 mt-2">
        <div className="text-[11px] text-gray-500">
          화면 값으로 <b>사실표</b>를 만들고, AI는 사실표 안의 내용만 씁니다. 금지어와 사실표에 없는 숫자는 빨간색으로 표시됩니다.
          {meta?.is_admin && <> · <Link href="/admin/detail-prompts" className="underline text-violet-700">⚙️ 프롬프트 관리</Link></>}
        </div>
        <div className="grid grid-cols-2 gap-2">
          <label className="text-xs text-gray-500">상품 출처
            <select value={source} onChange={e => setSource(e.target.value)} className={inp}>
              {Object.entries(meta?.sources || { costco: '코스트코 상품' }).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
            </select>
          </label>
          <label className="text-xs text-gray-500">추가 요청 (선택)
            <input value={extra} onChange={e => setExtra(e.target.value)} placeholder="예: 캠핑용으로 강조" className={inp} />
          </label>
          <label className="text-xs text-gray-500">만드는 방식
            <select value={mode} onChange={e => setMode(e.target.value as 'quick' | 'agency')} className={inp}>
              <option value="quick">⚡ 빠른 모드 (AI 1회)</option>
              <option value="agency">🏢 에이전시 모드 (리서치·기획·검수, 약 1분·3~4배 비용)</option>
            </select>
          </label>
          <label className="text-xs text-gray-500">브랜드 키트 {meta?.is_admin && <Link href="/admin/brand-kits" className="underline text-violet-700">관리</Link>}
            <select value={kitId} onChange={e => setKitId(e.target.value)} className={inp}>
              <option value="">없음 (제품별 톤)</option>
              {(meta?.kits || []).map(k => <option key={k.id} value={k.id}>{k.name}</option>)}
            </select>
          </label>
        </div>
        {input.photos.length > 1 && (
          <div className="border border-dashed border-violet-200 rounded p-2 space-y-1">
            <div className="text-xs font-semibold">📦 포장 사진에서 즐기는 법·특징 읽기 <span className="font-normal text-gray-500">(선택 · 뒷면·옆면 사진을 고르세요, 장당 AI 1회)</span></div>
            <div className="flex gap-1 overflow-x-auto">
              {thumbs.map((u, n) => n > 0 && (
                <button key={n} onClick={() => setPkgSel(a => a.includes(n) ? a.filter(x => x !== n) : [...a, n].slice(0, 4))}
                  className={clsx('relative shrink-0 rounded border-2', pkgSel.includes(n) ? 'border-violet-600' : 'border-transparent opacity-70')}>
                  {/* eslint-disable-next-line @next/next/no-img-element */}
                  <img src={u} alt="" className="w-14 h-14 object-cover rounded" />
                  <span className="absolute top-0 left-0 text-[10px] bg-black/60 text-white px-1 rounded-br">{n + 1}</span>
                </button>
              ))}
            </div>
            <button onClick={readPkg} disabled={!pkgSel.length || !!pkgBusy || disabled}
              className="w-full text-xs border border-violet-400 text-violet-800 rounded py-1.5 disabled:opacity-40">
              {pkgBusy ? `⏳ ${pkgBusy}` : `📖 고른 사진 ${pkgSel.length}장 읽기`}
            </button>
            {!!pkgFacts.length && (
              <div className="space-y-0.5">
                <div className="text-[11px] text-gray-500">아래 내용이 사실표에 더해집니다 — 틀린 글자는 고치고, 필요 없는 줄은 ✕. 그다음 기획안을 만드세요.</div>
                {pkgFacts.map((x, j) => (
                  <div key={j} className="flex gap-1">
                    <input value={x.k} onChange={e => setPkgFacts(a => a.map((y, m) => m === j ? { ...y, k: e.target.value } : y))} className="w-20 shrink-0 border rounded px-1 py-0.5 text-xs" />
                    <input value={x.v} onChange={e => setPkgFacts(a => a.map((y, m) => m === j ? { ...y, v: e.target.value } : y))} className="flex-1 border rounded px-1 py-0.5 text-xs" />
                    <button onClick={() => setPkgFacts(a => a.filter((_, m) => m !== j))} className="text-xs text-gray-400 px-1">✕</button>
                  </div>
                ))}
              </div>
            )}
          </div>
        )}
        <button onClick={make} disabled={disabled || !!busy || !input.photo || !input.name.trim()}
          className="w-full bg-violet-600 text-white rounded-lg py-2 text-sm disabled:opacity-40">
          {busy ? `⏳ ${busy}` : plan ? '🔄 기획안 다시 만들기' : '✨ 기획안 만들기'}
        </button>
        {err && <div className="text-xs text-red-700 bg-red-50 rounded p-2">❌ {err}</div>}

        {plan && res && (
          <div className="space-y-2">
            <div className="text-[11px] text-gray-400">프롬프트 v{res.version} · {res.provider || 'AI'} · 카테고리 규칙: {meta?.categories[res.cat_key] || res.cat_key}
              {res.mode === 'agency' && ' · 🏢 에이전시'}{res.kit && ` · 🏷 ${res.kit.name}`}</div>
            {!!res.meeting?.length && (
              <details className="text-xs">
                <summary className="cursor-pointer text-violet-800">🏢 회의록 ({res.meeting.length}단계)</summary>
                <ul className="mt-1 space-y-1">{res.meeting.map((m, i) => <MeetingLine key={i} m={m} />)}</ul>
              </details>
            )}

            {!!checks.length && (
              <ul className="text-xs space-y-0.5">
                {checks.map((c, i) => (
                  <li key={i} className={clsx('rounded px-2 py-1',
                    c.level === 'bad' ? 'bg-red-50 text-red-700' : c.level === 'warn' ? 'bg-amber-50 text-amber-800' : 'bg-gray-50 text-gray-500')}>
                    {c.level === 'bad' ? '⛔' : c.level === 'warn' ? '⚠️' : 'ℹ️'} {c.where}: {c.msg}
                  </li>
                ))}
              </ul>
            )}

            <div className="grid grid-cols-2 gap-2">
              <label className="text-xs text-gray-500">톤
                <select value={plan.tone} onChange={e => set({ tone: e.target.value })} className={inp}>
                  {Object.entries(meta?.tones || {}).map(([k, v]) => <option key={k} value={k}>{v.split(' — ')[0]}</option>)}
                </select>
              </label>
              <label className="text-xs text-gray-500">타깃
                <input value={plan.target} onChange={e => set({ target: e.target.value })} className={inp} />
              </label>
            </div>
            <label className="block text-xs text-gray-500">헤드카피
              <input value={plan.headline} onChange={e => set({ headline: e.target.value })} className={clsx(inp, 'font-semibold text-sm')} />
            </label>
            {!!plan.headline_alts.length && (
              <div className="flex flex-wrap gap-1">
                {plan.headline_alts.map((h, i) => (
                  <button key={i} className="text-[11px] border rounded-full px-2 py-0.5 text-gray-600"
                    onClick={() => set({ headline: h, headline_alts: plan.headline_alts.map((x, j) => j === i ? plan.headline : x) })}>
                    ↔ {h}
                  </button>
                ))}
              </div>
            )}
            <label className="block text-xs text-gray-500">서브카피
              <input value={plan.subcopy} onChange={e => set({ subcopy: e.target.value })} className={inp} />
            </label>

            {plan.sections.map((s, i) => (
              <div key={i} className="border rounded-lg p-2 space-y-1 bg-gray-50/50">
                <div className="flex items-center justify-between gap-1">
                  <span className="text-xs font-semibold">{i + 1}. {s.type} <span className="font-normal text-gray-400">{meta?.sections[s.type]?.split(' (')[0]}</span></span>
                  <span className="flex gap-1">
                    <button onClick={() => move(i, -1)} disabled={anyScene} className="text-xs border rounded px-1.5 disabled:opacity-30">▲</button>
                    <button onClick={() => move(i, 1)} disabled={anyScene} className="text-xs border rounded px-1.5 disabled:opacity-30">▼</button>
                    <button onClick={() => del(i)} disabled={anyScene} className="text-xs border rounded px-1.5 text-gray-500 disabled:opacity-30">✕</button>
                  </span>
                </div>
                <input value={s.title} onChange={e => setSec(i, { title: e.target.value })} placeholder="제목" className={inp} />
                {(s.body || !s.items.length || s.type === 'hero') && (
                  <textarea value={s.body} rows={2} onChange={e => setSec(i, { body: e.target.value })} placeholder="본문" className={inp} />
                )}
                {(!!s.items.length || ['hero', 'empathy', 'features', 'howto', 'fit'].includes(s.type)) && (
                  <textarea value={s.items.join('\n')} rows={Math.max(2, s.items.length)} placeholder="항목 (한 줄에 하나)"
                    onChange={e => setSec(i, { items: e.target.value.split('\n') })} className={inp} />
                )}
                <div className="grid grid-cols-2 gap-1">
                  <input value={s.overlay} onChange={e => setSec(i, { overlay: e.target.value })} placeholder="이미지 위 문구" className={inp} />
                  <input value={s.visual} onChange={e => setSec(i, { visual: e.target.value })} placeholder="사진 연출 지시" className={inp} />
                </div>
                {s.type !== 'hero' && (
                  <div className="flex gap-1 items-center">
                    <label className="text-xs border border-gray-300 rounded px-2 py-1 cursor-pointer shrink-0">
                      📷 사진 붙이기
                      <input type="file" accept="image/*" className="hidden"
                        onChange={e => { const f = e.target.files?.[0]; e.target.value = ''; attachRef(i, f); }} />
                    </label>
                    {(s.refData || s.ref != null) && (
                      <button onClick={() => readSection(i)} disabled={!!sceneBusy[i] || disabled}
                        className="flex-1 text-xs bg-emerald-600 text-white rounded py-1 disabled:opacity-40"
                        title="사진(포장의 조리법·주의사항 면 등)에서 이 섹션 글을 읽어 채웁니다 · AI 1회">
                        📖 사진에서 이 섹션 글 채우기
                      </button>
                    )}
                    {s.refData && <button onClick={() => setSec(i, { refData: undefined })} className="text-xs text-gray-500 px-1">✕</button>}
                  </div>
                )}
                {/* eslint-disable-next-line @next/next/no-img-element */}
                {s.refData && <img src={s.refData} alt="붙인 사진" className="h-20 rounded border" />}
                {SCENE_TYPES.includes(s.type) && (
                  <div className="space-y-1">
                    <div className="flex gap-1">
                      <button onClick={() => fillVisual(i)} disabled={visBusy != null || disabled}
                        className="flex-1 text-xs border border-violet-300 text-violet-800 rounded py-1 disabled:opacity-40">
                        {visBusy === i ? '⏳ 쓰는 중…' : '✨ 본문으로 연출 지시 채우기'}
                      </button>
                      {input.photos.length > 1 && (
                        <select value={s.ref ?? ''} onChange={e => setSec(i, { ref: e.target.value === '' ? undefined : Number(e.target.value) })}
                          className="text-xs border rounded px-1" title="포장의 사용법 그림 같은 사진을 함께 보내 장면을 따라 만들게 합니다">
                          <option value="">참고 사진 없음</option>
                          {input.photos.map((_, n) => n > 0 && <option key={n} value={n}>참고: 사진 {n + 1}</option>)}
                        </select>
                      )}
                    </div>
                    {/* eslint-disable-next-line @next/next/no-img-element */}
                    {s.ref != null && thumbs[s.ref] && <img src={thumbs[s.ref]} alt="참고" className="h-16 rounded border" />}
                    {/* eslint-disable-next-line @next/next/no-img-element */}
                    {s.image && <img src={s.image} alt="연출사진" className="w-full rounded border" />}
                    <div className="flex gap-1">
                      <button onClick={() => makeScene(i)} disabled={!!sceneBusy[i] || !input.photo || disabled}
                        className="flex-1 text-xs bg-violet-600 text-white rounded py-1.5 disabled:opacity-40">
                        {sceneBusy[i] ? `⏳ ${sceneBusy[i]}` : s.image ? '🔄 다시 만들기' : '🪄 연출사진 만들기'}
                      </button>
                      {s.image && <button onClick={() => setSec(i, { image: undefined })} className="text-xs border rounded px-2">🗑 빼기</button>}
                    </div>
                    <div className="text-[10px] text-gray-500">대표 사진 속 상품을 &apos;사진 연출 지시&apos; 장면에 넣습니다(제목·본문도 함께 보냄) · 1장 약 55원 ·
                      이미지 아래에 &apos;연출 이미지&apos;가 표시됩니다. 포장 글자·모양이 실제와 다르면 다시 만들거나 빼세요.</div>
                  </div>
                )}
                {STEP_TYPES.includes(s.type) && (
                  <div className="space-y-1 border-t border-dashed pt-1">
                    {!!s.steps?.some(Boolean) && (
                      <div className="grid grid-cols-3 gap-1">
                        {s.steps.map((u, n) => u ? (
                          <div key={n} className="relative">
                            {/* eslint-disable-next-line @next/next/no-img-element */}
                            <img src={u} alt={`${n + 1}단계`} className="w-full rounded border" />
                            <span className="absolute top-0.5 left-0.5 text-[10px] bg-black/60 text-white rounded px-1">{n + 1}</span>
                          </div>
                        ) : <div key={n} className="text-[10px] text-gray-400 border rounded flex items-center justify-center">{n + 1} 없음</div>)}
                      </div>
                    )}
                    <div className="flex gap-1">
                      <button onClick={() => makeSteps(i)} disabled={!!sceneBusy[i] || !input.photo || disabled || !s.items.some(x => x.trim())}
                        className="flex-1 text-xs bg-orange-600 text-white rounded py-1.5 disabled:opacity-40">
                        {sceneBusy[i] ? `⏳ ${sceneBusy[i]}` : `🍳 단계별 이미지 ${s.steps?.some(Boolean) ? '다시 ' : ''}만들기 (${s.items.filter(x => x.trim()).length}장 · 약 ${s.items.filter(x => x.trim()).length * 55}원)`}
                      </button>
                      {s.steps?.some(Boolean) && <button onClick={() => setSec(i, { steps: undefined })} className="text-xs border rounded px-2">🗑 빼기</button>}
                    </div>
                    <div className="text-[10px] text-gray-500">단계 칸마다 그 장면 사진이 들어갑니다. 📷 붙인 사진(포장의 조리법 면)이 있으면 그 순서·도구를 따릅니다.
                      단계 글을 바꾸면 다시 만드세요.</div>
                  </div>
                )}
                {!!s.facts.length && <div className="text-[10px] text-gray-400">근거: {s.facts.join(', ')}</div>}
              </div>
            ))}
            <button onClick={suggestUses} disabled={!!usesBusy || disabled || !res}
              className="w-full text-xs border border-orange-300 text-orange-800 bg-orange-50 rounded py-1.5 disabled:opacity-40"
              title="식품은 이 상품으로 만드는 레시피, 그 외는 활용법 2개를 섹션으로 더합니다 · 글 AI 1회">
              {usesBusy ? `⏳ ${usesBusy}` : res?.cat_key === 'food' ? '🍳 레시피 추천 받아 섹션 더하기' : '💡 활용법 추천 받아 섹션 더하기'}
            </button>
            <select value="" onChange={e => e.target.value && add(e.target.value)} className={inp}>
              <option value="">+ 섹션 추가</option>
              {Object.entries(meta?.sections || {}).map(([k, v]) => <option key={k} value={k}>{k} — {v}</option>)}
            </select>

            {!!plan.missing.length && (
              <div className="text-xs bg-blue-50 text-blue-900 rounded p-2">
                <b>사실표에 없어 못 쓴 정보</b> — 알고 있으면 한글표시사항에 항목으로 더한 뒤 다시 만드세요
                <ul className="list-disc pl-4">{plan.missing.map((m, i) => <li key={i}>{m}</li>)}</ul>
              </div>
            )}
            {!!plan.risk_notes.length && (
              <div className="text-xs bg-amber-50 text-amber-900 rounded p-2">
                <b>AI가 짚은 확인 사항</b>
                <ul className="list-disc pl-4">{plan.risk_notes.map((m, i) => <li key={i}>{m}</li>)}</ul>
              </div>
            )}
            <details className="text-xs">
              <summary className="cursor-pointer text-gray-500">📋 사실표 ({res.facts.length}개) — AI가 쓸 수 있는 근거</summary>
              <ul className="mt-1 space-y-0.5">
                {res.facts.map(f => <li key={f.id}><b>{f.id}</b> {f.k}: {f.v} <span className="text-gray-400">({f.src})</span></li>)}
              </ul>
            </details>

            <div className="border-t border-violet-100 pt-2 space-y-2">
              <div className="text-xs font-semibold">🖼 디자인 이미지 <span className="font-normal text-gray-500">(860px · 섹션마다 한 장)</span></div>
              <div className="flex flex-wrap gap-1">
                {Object.entries(THEMES).map(([k, v]) => (
                  <button key={k} onClick={() => set({ tone: k })}
                    className={clsx('text-[11px] rounded-full pl-1.5 pr-2 py-0.5 border flex items-center gap-1',
                      plan.tone === k ? 'border-violet-600 bg-violet-50 font-semibold' : 'border-gray-200')}>
                    <span className="w-3 h-3 rounded-full border" style={{ background: v.bg, borderColor: v.accent, boxShadow: `inset 0 0 0 3px ${v.accent}` }} />
                    {v.label}
                  </button>
                ))}
              </div>
              <label className="flex items-center gap-1 text-xs text-gray-600">
                <input type="checkbox" checked={mix} onChange={e => setMix(e.target.checked)} /> 제품 사진의 대표색을 보조색으로 섞기
              </label>
              <button onClick={draw} disabled={rbusy || !input.photos.length}
                className="w-full bg-violet-100 text-violet-900 rounded-lg py-2 text-sm disabled:opacity-40">
                {rbusy ? '⏳ 그리는 중…' : view ? '🔄 디자인 다시 그리기' : '🖼 디자인 미리보기'}
              </button>
              {view && (
                <>
                  <div className="text-[11px] text-gray-500">
                    {view.length}장 · 약 {Math.round(view.reduce((a, r) => a + r.jpeg.length * 0.75, 0) / 1024)}KB ·
                    아래 크기가 손님 휴대폰에서 보이는 크기입니다. 고치면 자동으로 다시 그립니다.
                    {plan.sections.some(s => s.type === 'lifestyle' && !s.image) && ' 연출사진을 만들지 않은 lifestyle 섹션은 빠집니다.'}
                  </div>
                  <div className="rounded-lg overflow-hidden border">
                    {/* eslint-disable-next-line @next/next/no-img-element */}
                    {view.map((r, i) => <img key={i} src={r.jpeg} alt={r.title || r.type} className="block w-full" />)}
                  </div>
                  {onDesign && <label className={clsx('flex items-start gap-2 rounded-lg p-2 text-sm', useD ? 'bg-violet-100' : 'bg-violet-50')}>
                    <input type="checkbox" className="mt-1" checked={useD} onChange={e => toggleUse(e.target.checked)} />
                    {designOnly ? <span><b>이 디자인으로 교체하기</b><br />
                      <span className="text-[11px] text-gray-600">켜면 아래 교체 버튼이 열립니다. 교체 직전에 디자인 이미지를 한 장씩 네이버에 올립니다.</span></span>
                    : <span><b>등록할 때 이 디자인으로 상세페이지 만들기</b><br />
                      <span className="text-[11px] text-gray-600">등록 버튼을 누르면 디자인 이미지를 한 장씩 네이버에 올리고, 상세설명 글 대신 이 디자인이 들어갑니다.
                        디자인 아래에 찍은 제품 사진 전부·제품 상세정보 표·상단·하단 공통 이미지가 그대로 붙습니다.</span></span>}
                  </label>}
                </>
              )}
            </div>

            <VideoPanel photo={input.photo} name={input.name} plan={plan} disabled={disabled} />

            {!designOnly && <button onClick={useText} className="w-full border border-violet-400 text-violet-800 rounded-lg py-2 text-sm">
              📝 이 기획안으로 상세설명 채우기 <span className="text-[11px]">(디자인 없이 글만)</span>
            </button>}
            {used && <div className="text-xs text-green-700">{used}</div>}
          </div>
        )}
      </div>
    </details>
  );
}
