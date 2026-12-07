'use client';
/**
 * 🏷 브랜드 키트 (관리자, 기획안 E단계).
 * 자체 브랜드·사입 상품을 같은 목소리·같은 색으로 — 기획안 프롬프트(말투·꼭 넣을 문구·금지어)와
 * 디자인 이미지 색(강조·보조·배경)에 적용된다. 키트의 금지어는 공통 금지어에 더해 검사된다.
 */
import { useEffect, useState } from 'react';
import Header from '@/components/Header';
import BottomNav from '@/components/BottomNav';
import { ddesign, BrandKit } from '@/lib/client/ddesign';

const EMPTY: BrandKit = { id: '', name: '', story: '', voice: '', must: [], banned: [], accent: '', accent2: '', bg: '' };
const inp = 'mt-1 w-full border rounded-lg px-2 py-1.5 text-sm';

export default function BrandKitsPage() {
  const [kits, setKits] = useState<BrandKit[]>([]);
  const [k, setK] = useState<BrandKit>(EMPTY);
  const [must, setMust] = useState('');
  const [banned, setBanned] = useState('');
  const [msg, setMsg] = useState('');
  const [err, setErr] = useState('');

  const load = () => ddesign.kits().then(r => setKits(r.kits)).catch(e => setErr((e as Error).message));
  useEffect(() => { load(); }, []);

  function edit(x: BrandKit) { setK(x); setMust(x.must.join(', ')); setBanned(x.banned.join(', ')); setMsg(''); setErr(''); }
  async function save() {
    setMsg(''); setErr('');
    try {
      const split = (s: string) => s.split(/[,\n]/).map(w => w.trim()).filter(Boolean);
      const r = await ddesign.saveKit({ ...k, must: split(must), banned: split(banned) });
      setMsg(`✅ '${r.kit.name}' 저장 — 다음 기획안부터 적용`); edit(r.kit); load();
    } catch (e) { setErr((e as Error).message); }
  }
  async function del(x: BrandKit) {
    if (!confirm(`'${x.name}' 키트를 지울까요?`)) return;
    try { await ddesign.deleteKit(x.id); if (k.id === x.id) edit(EMPTY); load(); } catch (e) { setErr((e as Error).message); }
  }
  const color = (key: 'accent' | 'accent2' | 'bg', label: string) => (
    <label className="text-xs text-gray-500">{label}
      <div className="flex gap-1 items-center mt-1">
        <input type="color" value={k[key] || '#ffffff'} onChange={e => setK({ ...k, [key]: e.target.value })} className="w-9 h-8 border rounded" />
        <input value={k[key]} onChange={e => setK({ ...k, [key]: e.target.value })} placeholder="비우면 톤 색" className="flex-1 border rounded px-1 py-1 text-xs font-mono" />
      </div>
    </label>
  );

  return (
    <>
      <Header title="🏷 브랜드 키트" subtitle="자체 브랜드·사입 상품의 말투·문구·색 (관리자)" />
      <main className="px-4 pt-3 pb-24 space-y-3">
        <section className="bg-white rounded-xl border p-3 space-y-1">
          <div className="text-xs font-semibold">키트 목록</div>
          {!kits.length && <div className="text-xs text-gray-400">아직 없습니다 — 아래에서 만드세요</div>}
          {kits.map(x => (
            <div key={x.id} className="flex items-center gap-2 text-sm border-b py-1">
              <span className="w-4 h-4 rounded-full border" style={{ background: x.bg || '#fff', boxShadow: `inset 0 0 0 4px ${x.accent || '#ccc'}` }} />
              <button onClick={() => edit(x)} className="flex-1 text-left">{x.name} <span className="text-[11px] text-gray-400">{x.voice.slice(0, 30)}</span></button>
              <button onClick={() => del(x)} className="text-xs text-red-600">삭제</button>
            </div>
          ))}
          <button onClick={() => edit(EMPTY)} className="text-xs text-violet-700 underline">+ 새 키트</button>
        </section>

        <section className="bg-white rounded-xl border p-3 space-y-2">
          <div className="text-xs font-semibold">{k.id ? `✏️ ${k.name} 고치기` : '➕ 새 키트'}</div>
          <label className="text-xs text-gray-500 block">브랜드 이름
            <input value={k.name} onChange={e => setK({ ...k, name: e.target.value })} className={inp} placeholder="예: 코코살림" />
          </label>
          <label className="text-xs text-gray-500 block">브랜드 이야기 (사실만)
            <textarea value={k.story} onChange={e => setK({ ...k, story: e.target.value })} rows={2} className={inp} placeholder="예: 대용량을 소분해 1인 가구에 맞춘 생활용품" />
          </label>
          <label className="text-xs text-gray-500 block">말투
            <textarea value={k.voice} onChange={e => setK({ ...k, voice: e.target.value })} rows={2} className={inp} placeholder="예: 친근한 존댓말, 짧은 문장, 느낌표 쓰지 않기" />
          </label>
          <label className="text-xs text-gray-500 block">꼭 넣을 문구 (쉼표로 구분 — 사실일 때만 쓰임)
            <input value={must} onChange={e => setMust(e.target.value)} className={inp} placeholder="예: 소분 당일 발송" />
          </label>
          <label className="text-xs text-gray-500 block">쓰지 않는 표현 (공통 금지어에 더해 검사)
            <input value={banned} onChange={e => setBanned(e.target.value)} className={inp} placeholder="예: 최저가, 정품보장" />
          </label>
          <div className="grid grid-cols-3 gap-2">{color('accent', '강조색')}{color('accent2', '보조색')}{color('bg', '배경색')}</div>
          <button onClick={save} disabled={!k.name.trim()} className="w-full bg-violet-700 text-white rounded-lg py-2 text-sm disabled:opacity-40">💾 저장</button>
          {msg && <div className="text-xs text-green-700">{msg}</div>}
          {err && <div className="text-xs text-red-700 bg-red-50 rounded p-2">❌ {err}</div>}
        </section>
      </main>
      <BottomNav />
    </>
  );
}
