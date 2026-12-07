'use client';
/**
 * 🧪 상세페이지 스튜디오 (기획안 E단계) — 네이버 등록 없이 상세페이지 이미지만 만든다.
 * 사입·자체 브랜드 상품처럼 사진과 정보가 따로 있는 경우: 사진·상품명·정보 행 → 기획안(브랜드 키트 선택)
 * → 디자인 → 이미지 내려받기·글 복사. 어느 쇼핑몰에든 올릴 수 있다.
 */
import { useMemo, useState } from 'react';
import Header from '@/components/Header';
import BottomNav from '@/components/BottomNav';
import AiGate from '@/components/detail/AiGate';
import DesignPlan from '@/components/detail/DesignPlan';

function StudioPageInner() {
  const [files, setFiles] = useState<File[]>([]);
  const [name, setName] = useState('');
  const [volume, setVolume] = useState('');
  const [brand, setBrand] = useState('');
  const [maker, setMaker] = useState('');
  const [cat, setCat] = useState('');
  const [sale, setSale] = useState('');
  const [rows, setRows] = useState<[string, string][]>([['', ''], ['', ''], ['', '']]);
  const [out, setOut] = useState<{ imgs: string[]; text: string } | null>(null);
  const [copied, setCopied] = useState('');
  const thumbs = useMemo(() => files.map(f => URL.createObjectURL(f)), [files]);
  const base = (name.replace(/[\\/:*?"<>|\s]+/g, '_').slice(0, 30) || 'detail');

  function down(u: string, i: number) {
    const a = document.createElement('a');
    a.href = u; a.download = `${base}_${String(i + 1).padStart(2, '0')}.jpg`; a.click();
  }
  async function downAll() {
    if (!out) return;
    for (let i = 0; i < out.imgs.length; i++) { down(out.imgs[i], i); await new Promise(r => setTimeout(r, 350)); }
  }
  const inp = 'mt-1 w-full border rounded-lg px-2 py-1.5 text-sm';

  return (
    <>
      <Header title="🧪 상세페이지 스튜디오" subtitle="사입·자체 브랜드 상품 — 상세페이지 이미지 만들어 내려받기" />
      <main className="px-4 pt-3 pb-24 space-y-3">
        <section className="bg-white rounded-xl border p-3 space-y-2">
          <label className="text-xs text-gray-500 block">제품 사진 (첫 장이 대표, 최대 6장)
            <input type="file" accept="image/*" multiple onChange={e => setFiles(Array.from(e.target.files || []).slice(0, 6))} className="mt-1 block text-sm" />
          </label>
          {!!thumbs.length && <div className="flex gap-1 overflow-x-auto">
            {/* eslint-disable-next-line @next/next/no-img-element */}
            {thumbs.map((u, i) => <img key={i} src={u} alt="" className="w-16 h-16 object-cover rounded border" />)}
          </div>}
          <label className="text-xs text-gray-500 block">상품명<input value={name} onChange={e => setName(e.target.value)} className={inp} /></label>
          <div className="grid grid-cols-2 gap-2">
            <label className="text-xs text-gray-500">용량·수량<input value={volume} onChange={e => setVolume(e.target.value)} className={inp} placeholder="예: 500g x 2" /></label>
            <label className="text-xs text-gray-500">판매가<input value={sale} onChange={e => setSale(e.target.value.replace(/\D/g, ''))} inputMode="numeric" className={inp} /></label>
            <label className="text-xs text-gray-500">브랜드<input value={brand} onChange={e => setBrand(e.target.value)} className={inp} /></label>
            <label className="text-xs text-gray-500">제조사<input value={maker} onChange={e => setMaker(e.target.value)} className={inp} /></label>
          </div>
          <label className="text-xs text-gray-500 block">카테고리 (예: 식품&gt;과자 — 카테고리 규칙 선택에 쓰임)<input value={cat} onChange={e => setCat(e.target.value)} className={inp} /></label>
          <div className="text-xs text-gray-500">상품 정보 (원재료·소재·크기·보관법 등 — AI는 여기 있는 사실만 씁니다)</div>
          {rows.map(([k, v], i) => (
            <div key={i} className="flex gap-1">
              <input value={k} onChange={e => setRows(r => r.map((x, j) => j === i ? [e.target.value, x[1]] : x))} placeholder="항목" className="w-1/3 border rounded px-2 py-1 text-sm" />
              <input value={v} onChange={e => setRows(r => r.map((x, j) => j === i ? [x[0], e.target.value] : x))} placeholder="내용" className="flex-1 border rounded px-2 py-1 text-sm" />
            </div>
          ))}
          <button onClick={() => setRows(r => [...r, ['', '']])} className="text-xs text-violet-700 underline">+ 행 추가</button>
        </section>

        <DesignPlan disabled={false} openInit designOnly initSource="sourcing"
          input={{ photo: files[0], name, volume, brand, manufacturer: maker, cat_full: cat, sale: Number(sale) || 0,
            delivery: null, rows, photos: files }}
          onUseText={() => {}} onView={setOut} />

        {out && (
          <section className="bg-white rounded-xl border p-3 space-y-2">
            <div className="text-xs font-semibold">⬇️ 내려받기 ({out.imgs.length}장)</div>
            <button onClick={downAll} className="w-full bg-violet-700 text-white rounded-lg py-2 text-sm">⬇️ 이미지 모두 내려받기</button>
            <div className="flex flex-wrap gap-1">
              {out.imgs.map((u, i) => <button key={i} onClick={() => down(u, i)} className="text-xs border rounded px-2 py-0.5">{i + 1}번</button>)}
            </div>
            <button onClick={() => navigator.clipboard.writeText(out.text).then(() => setCopied('✅ 글을 복사했습니다 — 이미지 아래 대체 글(검색용)로 붙이세요'))}
              className="w-full border border-violet-400 text-violet-800 rounded-lg py-2 text-sm">📋 상세 글 복사</button>
            {copied && <div className="text-xs text-green-700">{copied}</div>}
          </section>
        )}
      </main>
      <BottomNav />
    </>
  );
}

// 🎨 관리자 + 관리자가 오픈한 사용자만 (12/7)
export default function StudioPage() {
  return <AiGate title="🧪 상세페이지 스튜디오" kind="design"><StudioPageInner /></AiGate>;
}
