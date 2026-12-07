'use client';
/**
 * 🔁 기존 상세페이지 진단·리뉴얼 (기획안 G단계).
 * 상품번호 → 불러오기·진단 → 기획안(사실표 = 네이버에 있는 정보 + 기존 상세 글, 새 사실 금지)
 * → 디자인(톤·연출사진) → 교체. 교체 전 기존 상세 HTML을 서버가 백업하고, 아래 이력에서 되돌린다.
 */
import { useEffect, useMemo, useRef, useState } from 'react';
import clsx from 'clsx';
import Header from '@/components/Header';
import BottomNav from '@/components/BottomNav';
import AiGate from '@/components/detail/AiGate';
import DesignPlan, { DesignHook } from '@/components/detail/DesignPlan';
import { ddesign, RenewalProduct, RenewalBackup } from '@/lib/client/ddesign';
import { num } from '@/lib/fmt';

async function urlFile(u: string, i: number): Promise<File> {
  const { data } = await ddesign.renewalImg(u);
  const blob = await (await fetch(data)).blob();
  return new File([blob], `n${i}.${blob.type.includes('png') ? 'png' : 'jpg'}`, { type: blob.type || 'image/jpeg' });
}

const LV: Record<string, string> = { bad: 'bg-red-50 text-red-700', warn: 'bg-amber-50 text-amber-800', info: 'bg-gray-50 text-gray-600', good: 'bg-green-50 text-green-800' };
const IC: Record<string, string> = { bad: '⛔', warn: '⚠️', info: 'ℹ️', good: '✅' };

function RenewalPageInner() {
  const [no, setNo] = useState('');
  const [p, setP] = useState<RenewalProduct | null>(null);
  const [files, setFiles] = useState<File[]>([]);
  const [busy, setBusy] = useState('');
  const [err, setErr] = useState('');
  const [done, setDone] = useState('');
  const [keepOld, setKeepOld] = useState(true);
  const [hist, setHist] = useState<RenewalBackup[]>([]);
  const design = useRef<DesignHook | null>(null);
  const [dN, setDN] = useState(0);
  const thumb = useMemo(() => (files[0] ? URL.createObjectURL(files[0]) : ''), [files]);

  const loadHist = () => ddesign.renewalHistory().then(r => setHist(r.items)).catch(() => {});
  useEffect(() => { loadHist(); }, []);

  async function load() {
    if (!no.trim()) return;
    setBusy('상품 불러오는 중…'); setErr(''); setDone(''); setP(null); setFiles([]);
    try {
      const r = await ddesign.renewalLoad(no.trim());
      setP(r);
      setBusy('사진 받는 중…');
      const fs: File[] = [];
      for (let i = 0; i < Math.min(4, r.photos.length); i++) {
        try { fs.push(await urlFile(r.photos[i], i)); } catch { /* 한 장 못 받아도 계속 */ }
      }
      setFiles(fs);
      if (!fs.length) setErr('상품 사진을 받지 못했습니다 — 디자인에 사진이 빠집니다');
    } catch (e) { setErr((e as Error).message); }
    finally { setBusy(''); }
  }

  async function apply() {
    if (!p || !design.current) return;
    if (!confirm(`#${p.origin_no} ${p.name}\n상세페이지를 새 디자인으로 바꿀까요?\n(기존 상세는 백업되고, 아래 이력에서 되돌릴 수 있습니다)`)) return;
    setBusy('준비 중…'); setErr(''); setDone('');
    try {
      const d = await design.current.make(setBusy);
      setBusy('네이버 상세페이지 교체 중…');
      const r = await ddesign.renewalApply({ origin_no: p.origin_no, design_imgs: d.imgs, design_text: d.text,
        keep_old: keepOld, log_id: d.log_id, tone: d.tone });
      setDone(`✅ 교체했습니다 — #${r.origin_no} · 디자인 ${d.imgs.length}장 · 백업 #${r.backup_id}. 휴대폰으로 상품 화면을 확인하세요.`);
      loadHist();
    } catch (e) { setErr((e as Error).message); }
    finally { setBusy(''); }
  }

  async function restore(b: RenewalBackup) {
    if (!confirm(`#${b.origin_no} ${b.name}\n${b.created_at} 교체 전 상세페이지로 되돌릴까요?`)) return;
    setBusy('되돌리는 중…'); setErr('');
    try { await ddesign.renewalRestore(b.id); setDone(`↩ #${b.origin_no} 예전 상세페이지로 되돌렸습니다`); loadHist(); }
    catch (e) { setErr((e as Error).message); }
    finally { setBusy(''); }
  }

  const vol = (p?.name.match(/\d+(?:\.\d+)?\s*(?:kg|g|ml|mL|L|l|개입|개|매|팩|병|캔|봉|포)/) || [''])[0];

  return (
    <>
      <Header title="🔁 상세페이지 리뉴얼" subtitle="이미 올린 네이버 상품의 상세페이지를 진단하고 새 디자인으로" />
      <main className="px-4 pt-3 pb-24 space-y-3">
        <form className="flex gap-2" onSubmit={e => { e.preventDefault(); load(); }}>
          <input value={no} onChange={e => setNo(e.target.value.replace(/\D/g, ''))} inputMode="numeric"
            placeholder="네이버 상품번호 (원상품·스토어 번호 모두 가능)" className="flex-1 border rounded-lg px-3 py-2 text-sm" />
          <button disabled={!!busy || !no} className="bg-gray-900 text-white rounded-lg px-4 text-sm disabled:opacity-40">불러오기</button>
        </form>
        {busy && <div className="text-sm text-gray-500">⏳ {busy}</div>}
        {err && <div className="bg-red-50 text-red-700 p-3 rounded-lg text-sm">❌ {err}</div>}
        {done && <div className="bg-green-50 text-green-800 p-3 rounded-lg text-sm">{done}</div>}

        {p && (
          <section className="bg-white rounded-xl border p-3 space-y-3">
            <div className="flex gap-3">
              {/* eslint-disable-next-line @next/next/no-img-element */}
              {thumb && <img src={thumb} alt="" className="w-20 h-20 object-cover rounded border" />}
              <div className="text-sm">
                <div className="font-semibold">{p.name}</div>
                <div className="text-xs text-gray-500">#{p.origin_no} · {num(p.sale)}원 · {p.cat_full || '카테고리 미확인'}</div>
                <div className="text-xs text-gray-500">{[p.brand, p.manufacturer].filter(Boolean).join(' · ')}</div>
              </div>
            </div>
            <div>
              <div className="text-xs font-semibold mb-1">🩺 지금 상세페이지 진단</div>
              <ul className="space-y-0.5">
                {p.diagnosis.map((d, i) => <li key={i} className={clsx('text-xs rounded px-2 py-1', LV[d.level])}>{IC[d.level]} {d.msg}</li>)}
              </ul>
            </div>
            <details className="text-xs">
              <summary className="cursor-pointer text-gray-500">📄 기존 상세 글 보기 ({p.detail_text.length.toLocaleString()}자) — 기획안은 이 글과 상품 정보만 근거로 씁니다</summary>
              <pre className="whitespace-pre-wrap bg-gray-50 border rounded p-2 mt-1 max-h-64 overflow-y-auto">{p.detail_text || '(글 없음 — 이미지만 있는 상세)'}</pre>
            </details>

            <DesignPlan key={p.origin_no} disabled={!!busy} openInit designOnly
              input={{ photo: files[0], name: p.name, volume: vol, brand: p.brand, manufacturer: p.manufacturer,
                cat_full: p.cat_full, sale: p.sale, delivery: null, rows: [], photos: files, extra_facts: p.extra_facts }}
              onUseText={() => {}}
              onDesign={d => { design.current = d; setDN(d ? d.count : 0); }} />

            <label className="flex items-start gap-2 text-sm">
              <input type="checkbox" className="mt-1" checked={keepOld} onChange={e => setKeepOld(e.target.checked)} />
              <span>기존 상세 내용을 새 디자인 아래에 남기기 <span className="text-[11px] text-gray-500 block">(권장 — 표시사항 표·안내가 사라지지 않게. 끄면 디자인 + 상단·하단 공통 이미지만)</span></span>
            </label>
            <button onClick={apply} disabled={!!busy || !dN}
              className="w-full bg-violet-700 text-white rounded-lg py-3 font-medium disabled:opacity-40">
              {dN ? `🔁 이 디자인(${dN}장)으로 상세페이지 교체` : '디자인 미리보기 후 "이 디자인으로 교체하기"를 켜세요'}
            </button>
          </section>
        )}

        <section className="bg-white rounded-xl border p-3 space-y-1">
          <div className="text-xs font-semibold">🗂 교체 이력 · 되돌리기</div>
          {!hist.length && <div className="text-xs text-gray-400">아직 없습니다</div>}
          {hist.map(h => (
            <div key={h.id} className="flex items-center justify-between gap-2 text-xs border-b py-1">
              <span className="min-w-0 truncate">{h.created_at.slice(5, 16)} · #{h.origin_no} {h.name}
                <span className="text-gray-400"> · {h.status === 'applied' ? '교체됨' : h.status === 'restored' ? '되돌림' : h.status === 'failed' ? '실패' : '진행 중'}</span></span>
              {h.status === 'applied' && <button onClick={() => restore(h)} disabled={!!busy} className="shrink-0 border rounded px-2 py-0.5">↩ 되돌리기</button>}
            </div>
          ))}
        </section>
      </main>
      <BottomNav />
    </>
  );
}

// 🎨 관리자 + 관리자가 오픈한 사용자만 (12/7)
export default function RenewalPage() {
  return <AiGate title="🔁 상세페이지 리뉴얼" kind="design"><RenewalPageInner /></AiGate>;
}
