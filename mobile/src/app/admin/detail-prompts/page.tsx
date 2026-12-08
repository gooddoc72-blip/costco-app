'use client';
/**
 * ⚙️ 상세페이지 프롬프트 관리 (관리자) — 기획안 §14 '프롬프트 층'.
 *
 * 관리자가 고치는 것: 1 역할 지시 · 2 공통 규칙 · 3 출처별 · 4 카테고리별 · 톤 선택 기준 · 쓰지 않는 표현.
 * 상품 입력(사실표)과 출력 형식(JSON)은 코드가 고정한다 — 여기서 고쳐도 화면이 깨지지 않는다.
 * 저장할 때마다 버전이 오르고, 이전 버전으로 되돌릴 수 있다(되돌리기도 새 버전으로 저장).
 */
import { useEffect, useState } from 'react';
import clsx from 'clsx';
import Header from '@/components/Header';
import BottomNav from '@/components/BottomNav';
import { ddesign, PromptCfg, PromptLayers, DesignMeta } from '@/lib/client/ddesign';

const ta = 'mt-1 w-full border rounded-lg px-2 py-1.5 text-xs font-mono leading-relaxed';

export default function DetailPromptsPage() {
  const [meta, setMeta] = useState<DesignMeta | null>(null);
  const [cfg, setCfg] = useState<PromptCfg | null>(null);
  const [def, setDef] = useState<PromptCfg | null>(null);
  const [hist, setHist] = useState<{ version: number; at: string; by: string }[]>([]);
  const [layers, setLayers] = useState<PromptLayers | null>(null);
  const [banned, setBanned] = useState('');
  const [tab, setTab] = useState<'common' | 'source' | 'category' | 'banned' | 'preview'>('common');
  const [msg, setMsg] = useState('');
  const [err, setErr] = useState('');
  const [saving, setSaving] = useState(false);
  const [pv, setPv] = useState<{ system: string; user: string } | null>(null);
  const [pvSrc, setPvSrc] = useState('costco');
  const [pvCat, setPvCat] = useState('food');

  function load() {
    ddesign.prompts().then(r => {
      setCfg(r.cfg); setDef(r.default); setHist(r.history);
      setLayers(r.cfg.layers); setBanned(r.cfg.banned.join(', '));
    }).catch(e => setErr((e as Error).message));
  }
  useEffect(() => { load(); ddesign.meta().then(setMeta).catch(() => {}); }, []);

  const dirty = !!cfg && !!layers && (JSON.stringify(layers) !== JSON.stringify(cfg.layers)
    || banned !== cfg.banned.join(', '));

  async function save() {
    if (!layers) return;
    setSaving(true); setMsg(''); setErr('');
    try {
      const words = banned.split(/[,\n]/).map(w => w.trim()).filter(Boolean);
      const r = await ddesign.save(layers, words);
      setMsg(`✅ v${r.cfg.version}로 저장했습니다 — 다음 기획안부터 적용`); load();
    } catch (e) { setErr((e as Error).message); }
    finally { setSaving(false); }
  }
  async function rollback(v: number) {
    if (!confirm(`v${v} 내용으로 되돌릴까요? (새 버전으로 저장됩니다)`)) return;
    try { const r = await ddesign.rollback(v); setMsg(`✅ v${v} 내용을 v${r.cfg.version}로 저장했습니다`); load(); }
    catch (e) { setErr((e as Error).message); }
  }
  async function preview() {
    if (dirty && !confirm('저장하지 않은 수정은 미리보기에 반영되지 않습니다. 계속할까요?')) return;
    try { setPv(await ddesign.preview(pvSrc, pvCat)); } catch (e) { setErr((e as Error).message); }
  }

  const L = layers;
  const setL = (p: Partial<PromptLayers>) => setLayers(x => x && { ...x, ...p });
  const reset = (path: 'role' | 'common' | 'story' | 'tone_guide' | 'scene' | 'brief' | 'artdir' | 'review') => def && setL({ [path]: def.layers[path] } as Partial<PromptLayers>);

  return (
    <>
      <Header title="⚙️ 상세페이지 프롬프트" subtitle="관리자 전용 · 층별로 고치고 버전을 남깁니다" />
      <main className="px-4 pt-3 pb-24 space-y-3">
        {err && <div className="bg-red-50 text-red-700 p-3 rounded-lg text-sm">❌ {err}</div>}
        {msg && <div className="bg-green-50 text-green-800 p-3 rounded-lg text-sm">{msg}</div>}
        {cfg && (
          <div className="text-xs text-gray-500 px-1">
            지금 v{cfg.version}{cfg.at ? ` · ${cfg.at} ${cfg.by}` : ' (기본값)'}
            {' · '}사실표(상품 입력)와 출력 형식(JSON)은 코드가 고정합니다.
          </div>
        )}

        <div className="flex gap-1 overflow-x-auto">
          {([['common', '역할·공통'], ['source', '출처별'], ['category', '카테고리별'], ['banned', '쓰지 않는 표현'], ['preview', '미리보기·이력']] as const).map(([k, v]) => (
            <button key={k} onClick={() => setTab(k)}
              className={clsx('shrink-0 text-xs rounded-full px-3 py-1.5 border', tab === k ? 'bg-gray-900 text-white border-gray-900' : 'bg-white')}>{v}</button>
          ))}
        </div>

        {L && tab === 'common' && (
          <section className="bg-white rounded-xl border p-3 space-y-3">
            {([['role', '1 역할 지시', 10], ['common', '2 공통 규칙 — 모든 상품', 12], ['story', '📖 스토리 규칙 — 흐름·공감·기능→이득', 12], ['tone_guide', '톤 선택 기준', 5], ['scene', '🪄 연출사진 지침 (AI 이미지)', 7], ['brief', '🏢 에이전시 ① 플래너 — 브리프', 12], ['artdir', '🏢 에이전시 ③ 아트디렉터 — 컷 지시', 8], ['review', '🏢 에이전시 ④ CD 검수 — 통과/불통과 항목', 14]] as const).map(([k, lbl, rows]) => (
              <label key={k} className="block text-xs text-gray-600">
                <span className="flex justify-between"><b>{lbl}</b>
                  <button type="button" onClick={() => reset(k)} className="underline text-gray-400">기본값</button></span>
                <textarea value={L[k]} rows={rows} onChange={e => setL({ [k]: e.target.value } as Partial<PromptLayers>)} className={ta} />
              </label>
            ))}
            {meta && <div className="text-[11px] text-gray-400">톤 키: {Object.keys(meta.tones).join(', ')}</div>}
          </section>
        )}

        {L && tab === 'source' && (
          <section className="bg-white rounded-xl border p-3 space-y-3">
            {Object.entries(meta?.sources || {}).map(([k, v]) => (
              <label key={k} className="block text-xs text-gray-600"><b>3 출처 — {v}</b>
                <textarea value={L.source[k] || ''} rows={4} className={ta}
                  onChange={e => setL({ source: { ...L.source, [k]: e.target.value } })} />
              </label>
            ))}
          </section>
        )}

        {L && tab === 'category' && (
          <section className="bg-white rounded-xl border p-3 space-y-3">
            <div className="text-[11px] text-gray-500">네이버 카테고리 이름으로 자동 선택합니다(건강기능식품 → 화장품·미용 → 출산·육아 → 주방 → 식품 → 나머지 생활).</div>
            {Object.entries(meta?.categories || {}).map(([k, v]) => (
              <label key={k} className="block text-xs text-gray-600"><b>4 카테고리 — {v}</b>
                <textarea value={L.category[k] || ''} rows={4} className={ta}
                  onChange={e => setL({ category: { ...L.category, [k]: e.target.value } })} />
              </label>
            ))}
          </section>
        )}

        {L && tab === 'banned' && (
          <section className="bg-white rounded-xl border p-3 space-y-2">
            <div className="text-xs text-gray-600">쉼표나 줄바꿈으로 구분합니다. 프롬프트에 들어가고, 생성 뒤 코드가 다시 찾아 빨간색으로 표시합니다.
              사실표(라벨 등)에 그대로 있는 표현은 '확인'으로 낮춰 표시합니다.</div>
            <textarea value={banned} rows={8} onChange={e => setBanned(e.target.value)} className={ta} />
            {def && <button onClick={() => setBanned(def.banned.join(', '))} className="text-xs underline text-gray-400">기본 목록으로</button>}
          </section>
        )}

        {tab === 'preview' && (
          <section className="bg-white rounded-xl border p-3 space-y-2">
            <div className="text-xs font-semibold">조립된 프롬프트 미리보기 (저장된 버전 · 예시 사실표)</div>
            <div className="grid grid-cols-3 gap-2">
              <select value={pvSrc} onChange={e => setPvSrc(e.target.value)} className="border rounded px-2 py-1 text-xs">
                {Object.entries(meta?.sources || {}).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
              </select>
              <select value={pvCat} onChange={e => setPvCat(e.target.value)} className="border rounded px-2 py-1 text-xs">
                {Object.entries(meta?.categories || {}).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
              </select>
              <button onClick={preview} className="border rounded text-xs">👁 보기</button>
            </div>
            {pv && <pre className="text-[11px] whitespace-pre-wrap bg-gray-50 border rounded p-2 max-h-96 overflow-y-auto">{pv.system}{'\n\n──── 사용자 입력 ────\n'}{pv.user}</pre>}
            <div className="text-xs font-semibold pt-2">이전 버전</div>
            {!hist.length && <div className="text-xs text-gray-400">아직 없습니다</div>}
            {hist.map(h => (
              <div key={h.version} className="flex justify-between items-center text-xs border-b py-1">
                <span>v{h.version} · {h.at} {h.by}</span>
                <button onClick={() => rollback(h.version)} className="border rounded px-2 py-0.5">↩ 되돌리기</button>
              </div>
            ))}
          </section>
        )}

        {tab !== 'preview' && (
          <button onClick={save} disabled={!dirty || saving}
            className="w-full bg-gray-900 text-white rounded-lg py-2.5 text-sm disabled:opacity-40">
            {saving ? '저장 중…' : dirty ? `💾 v${(cfg?.version || 0) + 1}로 저장` : '수정 사항 없음'}
          </button>
        )}
      </main>
      <BottomNav />
    </>
  );
}
