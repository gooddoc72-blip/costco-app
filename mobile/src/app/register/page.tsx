'use client';
/**
 * 🛍 상품등록 — 채널별 입구 (PC '상품등록' 탭과 같은 채널 목록: 파이썬 channels.py).
 * 네이버는 사진 등록 화면(/naver-register)으로 간다. 나머지 채널은 연결 상태와
 * 등록에 필요한 것을 보여 주고, 등록 기능이 생기면 그 화면으로 잇는다.
 */
import { useEffect, useState } from 'react';
import Link from 'next/link';
import clsx from 'clsx';
import Header from '@/components/Header';
import BottomNav from '@/components/BottomNav';
import { nreg, Channel } from '@/lib/client/nreg';

const READY_HREF: Record<string, string> = { naver: '/naver-register', coupang: '/naver-register' };

export default function RegisterHub() {
  const [chs, setChs] = useState<Channel[] | null>(null);
  const [err, setErr] = useState('');
  useEffect(() => { nreg.channels().then(r => setChs(r.channels)).catch(e => setErr((e as Error).message)); }, []);

  return (
    <>
      <Header title="🛍 상품등록" subtitle="채널을 골라 등록합니다" />
      <main className="px-4 pt-3 pb-24 space-y-3">
        {err && <div className="bg-red-50 text-red-700 p-3 rounded-lg text-sm">❌ {err}</div>}
        {!chs && !err && <div className="text-sm text-gray-500">불러오는 중…</div>}
        {chs?.map(c => {
          const href = c.register === 'ready' ? READY_HREF[c.key] : undefined;
          const body = (
            <div className={clsx('bg-white rounded-xl border p-3 space-y-1', href ? 'active:bg-gray-50' : 'opacity-90')}>
              <div className="flex items-center justify-between">
                <span className="font-semibold">{c.icon} {c.name}</span>
                <span className={clsx('text-[11px] rounded-full px-2 py-0.5',
                  c.register === 'ready' ? 'bg-green-100 text-green-800' : 'bg-gray-100 text-gray-600')}>
                  {c.register === 'ready' ? '등록 가능' : '준비 중'}
                </span>
              </div>
              {c.note && <div className="text-xs text-gray-500">{c.note}</div>}
              <div className="text-xs">{c.connected ? '🔑 API 키 연결됨' : '🔑 API 키 미연결'}</div>
              {c.register !== 'ready' && !!c.needs.length && (
                <ul className="text-[11px] text-gray-500 list-disc pl-4">
                  {c.needs.map(n => <li key={n}>{n}</li>)}
                </ul>
              )}
              {href && <div className="text-xs text-blue-700">📷 사진으로 등록하기 →</div>}
            </div>
          );
          return href ? <Link key={c.key} href={href} className="block">{body}</Link> : <div key={c.key}>{body}</div>;
        })}
      </main>
      <BottomNav />
    </>
  );
}
