'use client';
/**
 * 👤 주문 받는 분 찾기 — 받는 분 이름으로 이 주문이 누구(판매자) 것인지 (관리자, 읽기 전용).
 * 수집된 주문·일별 주문에서 찾으므로 아직 발송 안 된 주문도 나온다.
 */
import { useState } from 'react';
import { Search } from 'lucide-react';
import Header from '@/components/Header';
import BottomNav from '@/components/BottomNav';
import { orderWho, OwResult } from '@/lib/client/dsearch';
import { num } from '@/lib/fmt';

const day = (ago: number) =>       // 한국 날짜
  new Date(Date.now() - ago * 86400000 + 9 * 3600000).toISOString().slice(0, 10);

export default function OrderWhoPage() {
  const [rcv, setRcv] = useState('');
  const [from, setFrom] = useState(() => day(60));
  const [to, setTo] = useState(() => day(0));
  const [user, setUser] = useState('');
  const [res, setRes] = useState<OwResult | null>(null);
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState('');

  const run = async (e?: React.FormEvent) => {
    e?.preventDefault();
    if (!rcv.trim()) { setErr('받는 분 이름을 넣어 주세요'); return; }
    setLoading(true); setErr(''); setUser('');
    try { setRes(await orderWho(rcv.trim(), from, to)); }
    catch (x) { setErr(x instanceof Error ? x.message : String(x)); setRes(null); }
    finally { setLoading(false); }
  };

  const rows = res ? res.rows.filter(r => !user || r.username === user) : [];

  return (
    <>
      <Header title="👤 주문 받는 분 찾기" />
      <main className="p-3 space-y-3 pb-24">
        <form onSubmit={run} className="bg-white rounded-xl border p-3 space-y-2">
          <div className="text-xs text-gray-500">받는 분 이름으로 누구(판매자) 주문인지 찾습니다. 발송 안 된 주문도 나옵니다.</div>
          <div className="flex flex-wrap gap-2 items-center">
            <input value={rcv} onChange={e => setRcv(e.target.value)} placeholder="받는 분 이름 (일부만 넣어도 됨)"
              className="border rounded-lg px-3 py-2 text-base flex-1 min-w-48" autoFocus />
            <input type="date" value={from} onChange={e => setFrom(e.target.value)} className="border rounded-lg px-2 py-2 text-sm" />
            <span className="text-gray-400">~</span>
            <input type="date" value={to} onChange={e => setTo(e.target.value)} className="border rounded-lg px-2 py-2 text-sm" />
            <button disabled={loading} className="bg-blue-600 text-white rounded-lg px-4 py-2 flex items-center gap-1 disabled:opacity-50">
              <Search size={16} /> {loading ? '찾는 중…' : '찾기'}
            </button>
          </div>
        </form>

        {err && <div className="bg-red-50 text-red-700 p-3 rounded-lg text-sm">❌ {err}</div>}
        {res && res.errors.length > 0 &&
          <div className="bg-orange-50 text-orange-700 p-3 rounded-lg text-sm">
            ⚠️ 못 읽은 판매자 {res.errors.length}명 — {res.errors.slice(0, 3).join(' · ')}</div>}

        {res && !err && (
          <>
            <div className="text-sm">
              <b>‘{res.recipient}’</b> · {res.date_from} ~ {res.date_to} · 주문 <b>{num(res.total)}건</b> · 판매자 <b>{res.sellers.length}명</b>
            </div>
            {res.sellers.length > 0 && (
              <div className="bg-white rounded-xl border p-3">
                <div className="font-semibold text-sm mb-2">👤 이 분 주문을 가진 판매자 — 누르면 그 사람 것만</div>
                <div className="flex flex-wrap gap-2">
                  <button onClick={() => setUser('')}
                    className={`border rounded-full px-3 py-1.5 text-sm ${!user ? 'bg-blue-600 text-white border-blue-600' : 'bg-white'}`}>
                    전체 {res.total}</button>
                  {res.sellers.map(s => (
                    <button key={s.username} onClick={() => setUser(s.username)}
                      className={`border rounded-full px-3 py-1.5 text-sm ${user === s.username ? 'bg-blue-600 text-white border-blue-600' : 'bg-white'}`}>
                      <b>{s.name}</b> {s.n}건 <span className="opacity-70">(발송 {s.sent})</span>
                    </button>
                  ))}
                </div>
              </div>
            )}
            {rows.length === 0
              ? <div className="text-sm text-gray-500 bg-white rounded-xl border p-4">찾은 주문이 없습니다. 기간을 넓혀 보세요.</div>
              : (
                <div className="bg-white rounded-xl border overflow-x-auto">
                  <table className="w-full text-sm">
                    <thead className="bg-gray-50 text-gray-600 text-xs">
                      <tr>{['판매자', '받는 분', '주문일', '상품', '수량', '발송', '주문번호'].map(h =>
                        <th key={h} className="px-2 py-2 text-left whitespace-nowrap">{h}</th>)}</tr>
                    </thead>
                    <tbody>{rows.map((r, i) => (
                      <tr key={`${r.username}-${r.order_no}-${i}`} className="border-t align-top">
                        <td className="px-2 py-2 whitespace-nowrap font-semibold">{r.name}</td>
                        <td className="px-2 py-2 whitespace-nowrap">{r.recipient}</td>
                        <td className="px-2 py-2 whitespace-nowrap">{r.order_date}</td>
                        <td className="px-2 py-2 min-w-56">{r.product_name}
                          {r.option_info && <div className="text-xs text-gray-500">{r.option_info}</div>}
                          {r.status && <div className="text-xs text-gray-400">{r.status}</div>}</td>
                        <td className="px-2 py-2 text-right">{r.qty}</td>
                        <td className="px-2 py-2 whitespace-nowrap">
                          {r.dispatched_at
                            ? <span className="text-green-700">✅ {r.dispatched_at}<div className="text-xs text-gray-500">{r.tracking_no}</div></span>
                            : <span className="text-orange-600">미발송</span>}</td>
                        <td className="px-2 py-2 whitespace-nowrap text-xs text-gray-500">{r.order_no}</td>
                      </tr>
                    ))}</tbody>
                  </table>
                </div>
              )}
          </>
        )}
      </main>
      <BottomNav />
    </>
  );
}
