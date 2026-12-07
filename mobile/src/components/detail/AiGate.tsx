'use client';
/**
 * AI 기능 권한 문 — 관리자 + 관리자가 오픈한 사용자만 안을 본다(12/7, 서버 ai_access).
 * 두 권한을 따로 연다 — 상품등록만 쓰고 상세페이지는 안 쓰는 사용자도 있다.
 *   photo  : 📷 사진으로 상품등록
 *   design : 🎨 상세페이지 제작 (기획안·디자인·연출사진·영상·리뉴얼·스튜디오·성과)
 * 닫혀 있으면 '사용 요청' 버튼만 보인다. 관리자는 비용을 확인한 뒤 PC 관리자 › 사용자 목록에서 연다.
 * 서버도 같은 권한으로 막으므로(403) 이 화면은 안내용이다.
 */
import { ReactNode, useEffect, useState } from 'react';
import Header from '@/components/Header';
import BottomNav from '@/components/BottomNav';
import { call } from '@/lib/client/billing';

export type AiKind = 'photo' | 'design';
export interface AiKindStatus { open: boolean; requested_at: string }
export interface AiAccess { admin: boolean; photo: AiKindStatus; design: AiKindStatus }
export const aiAccess = {
  get: () => call<AiAccess>('GET', '/api/nreg/access'),
  request: (kind: AiKind) => call<AiAccess>('POST', '/api/nreg/access/request', { kind }),
};

const INFO: Record<AiKind, { title: string; desc: string }> = {
  photo: {
    title: '📷 사진으로 상품등록 — 관리자 승인 필요',
    desc: '제품 사진·가격표 사진을 AI가 읽어 상품명·가격·카테고리·태그를 채워 등록합니다.',
  },
  design: {
    title: '🎨 상세페이지 제작 — 관리자 승인 필요',
    desc: '상세페이지 기획안·디자인·연출사진·영상·리뉴얼·스튜디오·성과 화면입니다.',
  },
};

export function AiRequestBox({ a, kind, onChange }: { a: AiAccess; kind: AiKind; onChange: (a: AiAccess) => void }) {
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState('');
  const k = a[kind];
  return (
    <div className="bg-white rounded-xl border p-4 space-y-2 text-sm">
      <div className="font-semibold">{INFO[kind].title}</div>
      <div className="text-xs text-gray-600 leading-relaxed">
        {INFO[kind].desc} 관리자 공용 AI를 쓰므로 사용을 요청하면 관리자가 비용을 안내하고, 확인 후 열어 드립니다.
        쓴 만큼의 AI 비용은 월말 정산 때 함께 청구됩니다.
      </div>
      {k.requested_at
        ? <div className="text-xs text-green-700">📩 {k.requested_at}에 요청했습니다 — 관리자가 열어 주면 바로 쓸 수 있습니다.</div>
        : <button disabled={busy} onClick={async () => {
            setBusy(true); setErr('');
            try { onChange(await aiAccess.request(kind)); } catch (e) { setErr((e as Error).message); }
            finally { setBusy(false); }
          }} className="w-full bg-violet-700 text-white rounded-lg py-2 disabled:opacity-40">📩 사용 요청하기</button>}
      {err && <div className="text-xs text-red-700">❌ {err}</div>}
    </div>
  );
}

export default function AiGate({ title, kind, children }: { title: string; kind: AiKind; children: ReactNode }) {
  const [a, setA] = useState<AiAccess | null>(null);
  const [err, setErr] = useState('');
  useEffect(() => { aiAccess.get().then(setA).catch(e => setErr((e as Error).message)); }, []);
  if (a?.[kind]?.open) return <>{children}</>;
  return (
    <>
      <Header title={title} subtitle="관리자 승인 후 쓸 수 있습니다" />
      <main className="px-4 pt-3 pb-24 space-y-3">
        {err && <div className="bg-red-50 text-red-700 p-3 rounded-lg text-sm">❌ {err}</div>}
        {!a && !err && <div className="text-sm text-gray-500">⏳ 확인 중…</div>}
        {a && <AiRequestBox a={a} kind={kind} onChange={setA} />}
      </main>
      <BottomNav />
    </>
  );
}
