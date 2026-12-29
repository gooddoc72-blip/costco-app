'use client';
/**
 * 🔎 상품별 발송조회 — 이 상품을 누가·언제·몇 개 보냈나 (관리자, 읽기 전용).
 * 검색어를 비우면 그 기간에 나간 상품을 많이 나간 순서로 보여 준다.
 */
import { useEffect, useRef, useState } from 'react';
import { Search } from 'lucide-react';
import Header from '@/components/Header';
import BottomNav from '@/components/BottomNav';
import { dsearch, DsResult } from '@/lib/client/dsearch';
import { num } from '@/lib/fmt';

const day = (ago: number) =>       // 한국 날짜
  new Date(Date.now() - ago * 86400000 + 9 * 3600000).toISOString().slice(0, 10);

export default function DispatchSearchPage() {
  const [q, setQ] = useState('');
  const [rcv, setRcv] = useState('');      // 받는 분 이름
  const [from, setFrom] = useState(() => day(30));
  const [to, setTo] = useState(() => day(0));
  const [user, setUser] = useState('');
  const [kind, setKind] = useState('');
  const [res, setRes] = useState<DsResult | null>(null);
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState('');
  const seq = useRef(0);
  // 🚚 건별 내역 표 안 필터 — 업체(판매자)별 · 발송일별 (불러온 건 안에서 거른다)
  const [rowName, setRowName] = useState('');
  const [rowDay, setRowDay] = useState('');

  const run = async (q2 = q, u2 = user, f2 = from, t2 = to, k2 = kind, r2 = rcv) => {
    const me = ++seq.current;            // 늦게 온 앞 검색 결과가 새 결과를 덮지 않게
    setLoading(true); setErr('');
    try {
      const r = await dsearch(q2.trim(), f2, t2, u2, k2, r2.trim());
      if (me === seq.current) { setRes(r); setRowName(''); setRowDay(''); }
    } catch (e: any) {
      if (me === seq.current) setErr(e.message || String(e));
    } finally {
      if (me === seq.current) setLoading(false);
    }
  };
  useEffect(() => {
    const p = new URLSearchParams(window.location.search).get('q') || '';
    setQ(p);
    run(p);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const range = (n: number) => { const f = day(n), t = day(0); setFrom(f); setTo(t); run(q, user, f, t); };
  const pickProduct = (key: string) => { setQ(key); run(key); window.scrollTo(0, 0); };
  const pickKind = (k: string) => { setKind(k); run(q, user, from, to, k); };
  const pickUser = (u: string) => { setUser(u); run(q, u); };

  return (
    <>
      <Header title="🔎 상품별 발송조회" subtitle="누가 · 언제 · 몇 개 보냈나" />
      <main className="px-3 md:px-6 pt-3 pb-24 space-y-3">
        <form className="bg-white rounded-xl shadow-sm p-3 flex flex-wrap gap-2 items-center"
          onSubmit={e => { e.preventDefault(); run(); }}>
          <input value={q} onChange={e => setQ(e.target.value)} maxLength={80}
            placeholder="상품명 · 코스트코번호 · 네이버번호 · 주문번호"
            className="border rounded-lg px-3 py-2 text-sm flex-1 min-w-[220px]" />
          <input value={rcv} onChange={e => setRcv(e.target.value)} maxLength={40}
            placeholder="받는 분 이름"
            className="border rounded-lg px-3 py-2 text-sm w-36" />
          <input type="date" value={from} onChange={e => setFrom(e.target.value)} className="border rounded-lg px-2 py-2 text-sm" />
          <input type="date" value={to} onChange={e => setTo(e.target.value)} className="border rounded-lg px-2 py-2 text-sm" />
          <select value={user} onChange={e => pickUser(e.target.value)} className="border rounded-lg px-2 py-2 text-sm bg-white">
            <option value="">전체 판매자</option>
            {Object.entries(res?.names || {}).sort((a, b) => a[1].localeCompare(b[1])).map(([u, n]) =>
              <option key={u} value={u}>{n}</option>)}
          </select>
          <button disabled={loading} className="bg-blue-600 text-white rounded-lg px-4 py-2 text-sm flex items-center gap-1 disabled:opacity-50">
            <Search size={14} /> {loading ? '찾는 중…' : '조회'}
          </button>
          <div className="flex gap-1 w-full text-xs">
            {([[7, '최근 7일'], [30, '최근 30일'], [90, '최근 90일'], [365, '최근 1년']] as [number, string][]).map(([n, l]) =>
              <button key={n} type="button" onClick={() => range(n)} className="border rounded-full px-3 py-1 text-gray-600">{l}</button>)}
          </div>
        </form>

        {err && <div className="bg-red-50 text-red-700 p-3 rounded-lg text-sm">❌ {err}</div>}
        {res && res.errors.length > 0 &&
          <div className="bg-orange-50 text-orange-700 p-3 rounded-lg text-sm">
            ⚠️ 못 읽은 판매자 {res.errors.length}명 — {res.errors.slice(0, 3).join(' · ')}</div>}
        {res && res.cut.length > 0 &&
          <div className="bg-orange-50 text-orange-700 p-3 rounded-lg text-sm">
            ⚠️ 건수가 너무 많아 일부만 셌습니다: {res.cut.join(', ')} — 기간을 줄이세요.</div>}

        {res && !err && (
          <>
            <div className="text-sm">
              {res.q ? <b>‘{res.q}’</b> : <b>전체 상품</b>} · {res.date_from} ~ {res.date_to} · 판매자 <b>{res.sellers.length}명</b> ·
              발송 <b>{num(res.total)}건</b> · 수량 <b>{num(res.qty)}개</b>
            </div>
            <div className="flex flex-wrap gap-1 text-xs">
              {[{ key: '', label: '전체', n: res.n_all }, ...res.kinds].map(k =>
                <button key={k.key} onClick={() => pickKind(k.key)}
                  className={`border rounded-full px-3 py-1.5 ${kind === k.key ? 'bg-blue-600 text-white border-blue-600' : 'bg-white text-gray-700'}`}>
                  {k.label} {num(k.n)}</button>)}
            </div>
            {res.total === 0 && <div className="bg-white rounded-xl p-4 text-sm text-gray-500">이 조건의 발송 기록이 없습니다.</div>}

            {res.sellers.length > 0 && (
              <Box title="👤 보낸 판매자 — 누르면 그 사람 것만">
                <table className="w-full text-sm">
                  <Head cols={['판매자', '건수', '수량', '처음', '마지막']} />
                  <tbody>{res.sellers.map(s => (
                    <tr key={s.username} onClick={() => pickUser(s.username)} className="border-t cursor-pointer hover:bg-blue-50">
                      <td className="px-3 py-1.5">{s.name}</td>
                      <Num v={s.n} /><Num v={s.qty} /><Day v={s.first} /><Day v={s.last} />
                    </tr>))}</tbody>
                </table>
              </Box>)}

            {res.products.length > 0 && (
              <Box title={`📦 상품별 ${num(res.n_products)}종${res.n_products > res.products.length ? ` (많이 나간 ${res.products.length}종만 표시)` : ''} — 누르면 그 상품만`}>
                <table className="w-full text-sm">
                  <Head cols={['상품', '건수', '수량', '처음', '마지막']} />
                  <tbody>{res.products.map(p => (
                    <tr key={p.key} onClick={() => pickProduct(p.key)} className="border-t cursor-pointer hover:bg-blue-50">
                      <td className="px-3 py-1.5">
                        <div>{p.name || '(상품명 없음)'} {p.costco_no && <span className="text-xs text-gray-400">{p.costco_no}</span>}</div>
                        <div className="text-xs text-gray-500">
                          {p.by.slice(0, 6).map(b => `${b.name} ${b.qty}`).join(' · ')}{p.by.length > 6 ? ` 외 ${p.by.length - 6}명` : ''}</div>
                      </td>
                      <Num v={p.n} /><Num v={p.qty} /><Day v={p.first} /><Day v={p.last} />
                    </tr>))}</tbody>
                </table>
              </Box>)}

            {res.rows.length > 0 && (() => {
              const cnt = (k: (r: DsResult['rows'][number]) => string) => {
                const m = new Map<string, number>();
                res.rows.forEach(r => { const v = k(r); if (v) m.set(v, (m.get(v) || 0) + 1); });
                return m;
              };
              const byName = cnt(r => r.name), byDay = cnt(r => (r.dispatched_at || '').slice(0, 10));
              const rows = res.rows.filter(r => (!rowName || r.name === rowName) && (!rowDay || (r.dispatched_at || '').slice(0, 10) === rowDay));
              const qty = rows.reduce((s, r) => s + (r.qty || 0), 0);
              return (
              <Box title={`🚚 건별 내역${res.total > res.rows.length ? ` (최근 ${res.rows.length}건만 표시)` : ''}`}>
                <div className="px-3 py-2 flex flex-wrap gap-2 items-center text-sm border-b bg-gray-50">
                  <select value={rowName} onChange={e => setRowName(e.target.value)} className="border rounded-lg px-2 py-1.5 bg-white">
                    <option value="">전체 업체 ({res.rows.length})</option>
                    {Array.from(byName).sort((a, b) => a[0].localeCompare(b[0])).map(([n, c]) => <option key={n} value={n}>{n} ({c})</option>)}
                  </select>
                  <select value={rowDay} onChange={e => setRowDay(e.target.value)} className="border rounded-lg px-2 py-1.5 bg-white">
                    <option value="">전체 발송일</option>
                    {Array.from(byDay).sort((a, b) => b[0].localeCompare(a[0])).map(([d, c]) => <option key={d} value={d}>{d} ({c})</option>)}
                  </select>
                  {(rowName || rowDay) && <button onClick={() => { setRowName(''); setRowDay(''); }} className="border rounded-full px-3 py-1 text-xs bg-white">✕ 필터 해제</button>}
                  <span className="text-xs text-gray-600">{num(rows.length)}건 · 수량 {num(qty)}개</span>
                </div>
                <table className="w-full text-sm">
                  <Head cols={['상품', '발송일', '어디서 나갔나', '판매자', '수량', '수취인', '송장', '주문번호']} />
                  <tbody>{rows.map((r, i) => (
                    <tr key={i} className="border-t">
                      <td className="px-3 py-1.5 min-w-[180px]">{r.product_name}
                        {r.option_info && <div className="text-xs text-gray-500">{r.option_info}</div>}</td>
                      <Day v={r.dispatched_at} />
                      <td className="px-2 py-1.5 text-xs min-w-[220px]">
                        <div className="flex flex-wrap gap-1">{r.kinds.map(k =>
                          <span key={k} className={`rounded px-1.5 py-0.5 ${TONE[k] || 'bg-gray-100 text-gray-600'}`}>
                            {res.kinds.find(x => x.key === k)?.label || k}</span>)}</div>
                        {r.detail.map((t, j) => <div key={j} className="text-gray-600">{t}</div>)}
                        {r.receipt.map((t, j) => <div key={'r' + j} className="text-gray-500">🧾 {t}</div>)}
                        {r.warn.map((t, j) => <div key={'w' + j} className="text-red-600">⚠️ {t}</div>)}
                      </td>
                      <td className="px-2 whitespace-nowrap text-right">{r.name}</td>
                      <Num v={r.qty} />
                      <td className="px-2 whitespace-nowrap text-right">{r.recipient}</td>
                      <td className="px-2 whitespace-nowrap text-right text-xs">{r.courier} {r.tracking_no}</td>
                      <td className="px-2 whitespace-nowrap text-right text-xs">{r.order_no}</td>
                    </tr>))}</tbody>
                </table>
              </Box>);
            })()}
            <p className="text-xs text-gray-500">발송일은 송장 등록·발송 파일로 남은 기록 기준입니다. 코스트코 온라인몰 직배송은
              나오지 않습니다. 나눠 보낸 주문의 수량은 한 번만 셉니다.
              ‘당일 영수증’은 발송일과 정산에 적힌 영수증 날짜가 같은 건입니다(영수증 날짜를 따로 적지 않은 정산은 정산일을 씁니다).</p>
          </>
        )}
      </main>
      <BottomNav />
    </>
  );
}

const TONE: Record<string, string> = {
  receipt: 'bg-green-100 text-green-800', receipt_other: 'bg-lime-100 text-lime-800',
  cross: 'bg-orange-100 text-orange-800', own: 'bg-blue-100 text-blue-800', none: 'bg-red-100 text-red-700',
};

function Box({ title, children }: { title: string; children: React.ReactNode }) {
  return <section className="bg-white rounded-xl shadow-sm overflow-x-auto">
    <div className="px-3 py-2 text-sm font-bold border-b">{title}</div>{children}</section>;
}
function Head({ cols }: { cols: string[] }) {
  return <thead className="bg-gray-50 text-xs text-gray-500"><tr>
    {cols.map((c, i) => <th key={c} className={i ? 'text-right px-2 py-1.5' : 'text-left px-3 py-1.5'}>{c}</th>)}</tr></thead>;
}
function Num({ v }: { v: number }) { return <td className="text-right px-2">{num(v)}</td>; }
function Day({ v }: { v: string }) { return <td className="text-right px-2 whitespace-nowrap text-xs">{(v || '').slice(0, 10)}</td>; }
