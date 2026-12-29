'use client';
import { useEffect, useState } from 'react';
import Header from '@/components/Header';
import BottomNav from '@/components/BottomNav';
import { Upload, Save } from 'lucide-react';
import { useTrackingUpload } from '@/hooks/useTrackingUpload';
import { oc, waitJob, type ShipPreview, type ShipResult } from '@/lib/client/oc';

const COURIERS = ['CJ대한통운', '롯데택배', '한진택배', '우체국택배', '로젠택배'] as const;

function todayStr() { return new Date().toISOString().slice(0, 10); }

export default function TrackingPage() {
  const [dispatchDate, setDispatchDate] = useState(todayStr());
  const [courier, setCourier] = useState<typeof COURIERS[number]>('CJ대한통운');
  const [platform, setPlatform] = useState<'naver' | 'coupang'>('naver');
  const u = useTrackingUpload();
  const [pv, setPv] = useState<ShipPreview | null>(null);
  const [off, setOff] = useState<Record<string, boolean>>({});
  const [agree, setAgree] = useState(false);
  const [busy, setBusy] = useState(false);
  const [line, setLine] = useState('');
  const [res, setRes] = useState<ShipResult | null>(null);
  const [err, setErr] = useState('');
  useEffect(() => { setPv(null); setRes(null); setOff({}); setAgree(false); setErr(''); }, [u.rows]);
  const shipRows = () => u.rows.map(r => ({ order_no: r.orderNo, tracking_no: r.trackingNo || '' }));
  const check = async () => {
    setBusy(true); setErr(''); setRes(null);
    try { setPv(await oc.shipPreview(shipRows())); } catch (e: any) { setErr(e.message || String(e)); }
    finally { setBusy(false); }
  };
  const nComb = pv ? pv.combined.filter(c => !off[c.order_no]).length : 0;
  const nSend = pv ? pv.sendable + (pv.naver_key ? nComb : 0) : 0;
  const doShip = async () => {
    setBusy(true); setErr(''); setLine('');
    try {
      const { job } = await oc.ship(shipRows(), courier, dispatchDate, Object.keys(off).filter(k => off[k]));
      setRes(await waitJob<ShipResult>(job, setLine)); setAgree(false); setPv(null);
    } catch (e: any) { setErr('발송처리 실패: ' + (e.message || e)); }
    finally { setBusy(false); }
  };

  return (
    <>
      <Header title="📮 송장등록" subtitle="택배사 파일 → 스토어 발송처리" />
      <main className="px-4 pt-4 pb-32 space-y-4">

        <section className="bg-white rounded-xl p-4 shadow-sm border space-y-3">
          <div>
            <label className="block text-xs text-gray-600 mb-1">발송일</label>
            <input type="date" value={dispatchDate} onChange={e => setDispatchDate(e.target.value)}
              className="w-full px-3 py-2 border border-gray-200 rounded-lg text-sm" />
          </div>
          <div className="grid grid-cols-2 gap-2">
            <div>
              <label className="block text-xs text-gray-600 mb-1">택배사</label>
              <select value={courier} onChange={e => setCourier(e.target.value as any)}
                className="w-full px-3 py-2 border border-gray-200 rounded-lg text-sm">
                {COURIERS.map(c => <option key={c}>{c}</option>)}
              </select>
            </div>
            <div>
              <label className="block text-xs text-gray-600 mb-1">플랫폼</label>
              <select value={platform} onChange={e => setPlatform(e.target.value as any)}
                className="w-full px-3 py-2 border border-gray-200 rounded-lg text-sm">
                <option value="naver">네이버 스마트스토어</option>
                <option value="coupang">쿠팡 Wing</option>
              </select>
            </div>
          </div>
        </section>

        <section className="bg-white rounded-xl p-4 shadow-sm border">
          <div className="flex items-center gap-2 mb-2 text-sm font-medium text-gray-900">
            <Upload size={16} /> 택배사 CSV 업로드
          </div>
          <input type="file" accept=".csv,.txt"
            onChange={(e) => e.target.files?.[0] && u.parseFile(e.target.files[0])}
            className="block w-full text-xs" />
          <p className="text-[10px] text-gray-500 mt-1">
            "주문번호" / "송장번호" 컬럼 자동 인식 (롯데 PIDPIC, CJ 접수내역 등)
          </p>
          {u.fileName && <div className="text-xs text-gray-600 mt-1">📄 {u.fileName}</div>}
          {u.parseError && <div className="text-xs text-red-600 mt-1">❌ {u.parseError}</div>}
          {u.rows.length > 0 && <div className="text-xs text-green-700 mt-1">✅ {u.rows.length}건 인식</div>}
        </section>

        {u.rows.length > 0 && (
          <section className="bg-white rounded-xl p-3 shadow-sm border">
            <div className="text-sm font-medium text-gray-900 mb-2">검토 ({u.rows.length}건)</div>
            <div className="max-h-80 overflow-y-auto">
              <table className="w-full text-xs">
                <thead className="bg-gray-50">
                  <tr><th className="p-1 text-left">주문번호</th><th className="p-1 text-left">송장번호</th></tr>
                </thead>
                <tbody>
                  {u.rows.slice(0, 200).map((r, i) => (
                    <tr key={i} className="border-b border-gray-100">
                      <td className="p-1 font-mono">{r.orderNo}</td>
                      <td className="p-1 font-mono">{r.trackingNo}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              {u.rows.length > 200 && <p className="text-[10px] text-gray-400 mt-1">({u.rows.length - 200}건 더 있음)</p>}
            </div>
          </section>
        )}

        {u.rows.length > 0 && (
          <section className="bg-white rounded-xl p-4 shadow-sm border-2 border-blue-200 space-y-3">
            <div className="text-base font-bold text-gray-900">🚀 스토어 발송처리</div>
            <p className="text-xs text-gray-600">파일의 송장번호를 내 <b>네이버·쿠팡·11번가·G마켓</b> 스토어에 등록하고 발송 기록도 남깁니다. 이미 발송처리된 주문은 빼고 보냅니다.</p>
            {!pv && <button onClick={check} disabled={busy} className="w-full py-2.5 rounded-lg border-2 border-blue-600 text-blue-700 font-bold disabled:opacity-40">
              {busy ? '확인 중…' : '① 보낼 건 확인'}</button>}
            {pv && (<>
              <div className="grid grid-cols-3 gap-2 text-center text-sm">
                <div className="rounded bg-green-50 p-2">🟢 네이버<br /><b>{pv.naver}</b>{!pv.naver_key && pv.naver > 0 && <div className="text-[10px] text-orange-600">키 없음</div>}</div>
                <div className="rounded bg-yellow-50 p-2">🟡 쿠팡<br /><b>{pv.coupang}</b>{!pv.coupang_key && pv.coupang > 0 && <div className="text-[10px] text-orange-600">키 없음</div>}</div>
                <div className="rounded bg-red-50 p-2">11번가·G마켓<br /><b>{pv.market}</b>{pv.market > pv.market_ok && <div className="text-[10px] text-orange-600">키 없음 {pv.market - pv.market_ok}</div>}</div>
              </div>
              {(pv.done > 0 || pv.no_trk > 0) && <div className="text-xs text-gray-500">이미 발송처리됨 {pv.done}건 · 송장 없음 {pv.no_trk}건은 빼고 보냅니다.</div>}
              {pv.combined.length > 0 && (
                <div className="border rounded p-2">
                  <div className="text-xs font-semibold mb-1">📦 합배송 {pv.combined.length}건 — 같은 송장으로 함께 보냅니다. <b>같이 안 나간 건은 체크를 끄세요.</b></div>
                  {pv.combined.map(c => (
                    <label key={c.order_no} className="flex items-start gap-2 text-xs py-1 border-t">
                      <input type="checkbox" className="mt-0.5" checked={!off[c.order_no]} onChange={e => setOff({ ...off, [c.order_no]: !e.target.checked })} />
                      <span>{c.recipient} · {c.product_name}<br /><span className="text-gray-400 font-mono">{c.order_no} (대표 {c.with})</span></span>
                    </label>))}
                </div>)}
              <label className="flex items-start gap-2 text-xs"><input type="checkbox" className="mt-0.5" checked={agree} onChange={e => setAgree(e.target.checked)} />
                <span>스토어 주문이 <b>배송중으로 바뀌고 고객에게 발송 알림</b>이 갑니다 — 되돌릴 수 없음을 확인했습니다</span></label>
              {busy && line && <div className="text-xs text-gray-600">⏳ {line}</div>}
              <button onClick={doShip} disabled={busy || !agree || !nSend} className="w-full py-3 rounded-lg bg-blue-600 text-white text-base font-bold disabled:bg-gray-300">
                {busy ? '발송처리 중…' : `② ${nSend}건 스토어 발송처리`}</button>
            </>)}
            {err && <div className="text-sm text-red-600">❌ {err}</div>}
            {res && (
              <div className="text-sm space-y-1">
                <div className={(res.naver_fail + res.coupang_fail + res.market_fail) ? 'text-orange-700' : 'text-green-700'}>
                  ✅ 성공 {res.naver_ok + res.coupang_ok + res.market_ok}건 · 실패 {res.naver_fail + res.coupang_fail + res.market_fail}건
                  <span className="text-xs text-gray-500"> (네이버 {res.naver_ok}/{res.naver_fail} · 쿠팡 {res.coupang_ok}/{res.coupang_fail} · 11번가·G마켓 {res.market_ok}/{res.market_fail})</span></div>
                {res.errors.map((x, i) => <div key={i} className="text-xs text-red-600">⚠️ {x}</div>)}
                {res.fails.length > 0 && <details open className="text-xs"><summary>실패 {res.fails.length}건 상세</summary>
                  {res.fails.map((f, i) => <div key={i} className="border-t py-1">{f['스토어'] || ''} {f['상품주문번호'] || f['productOrderId'] || ''} — {f['사유'] || f['reason'] || JSON.stringify(f)}</div>)}</details>}
              </div>)}
          </section>
        )}

        <div className="fixed bottom-16 left-0 right-0 p-3 bg-white border-t z-10">
          {u.saveMsg && <div className="text-sm mb-2 whitespace-pre-wrap">{u.saveMsg}</div>}
          <button onClick={() => u.save(dispatchDate, courier, platform)}
            disabled={u.rows.length === 0 || u.saving}
            className="w-full bg-white border border-gray-300 text-gray-700 text-sm py-2 rounded-lg flex items-center justify-center gap-1 disabled:opacity-40">
            <Save size={16} /> {u.saving ? '저장 중...' : `스토어 발송 없이 기록만 저장 (${u.rows.length}건)`}
          </button>
        </div>
      </main>
      <BottomNav />
    </>
  );
}
