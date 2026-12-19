'use client';
/**
 * 📚 정산 이력 — 원장에 남은 그대로(최근 30일). 날짜별 청구서 · 청구 근거 분해 · 정산 취소.
 */
import { useCallback, useEffect, useState } from 'react';
import { ChevronDown, ChevronRight } from 'lucide-react';
import { billing, HistoryDate } from '@/lib/client/billing';
import { num } from '@/lib/fmt';

const ST: Record<string, string> = { draft: '정산완료', billed: '청구됨', paid: '입금완료' };

export default function HistoryTab({ onGoDay }: { onGoDay?: (d: string) => void }) {
  const [dates, setDates] = useState<HistoryDate[] | null>(null);
  const [open, setOpen] = useState('');
  const [err, setErr] = useState('');
  const [msg, setMsg] = useState('');
  const [busy, setBusy] = useState(false);
  const [ok, setOk] = useState('');

  const load = useCallback(() => {
    setErr('');
    billing.history().then(r => setDates(r.dates)).catch(e => setErr(e.message || String(e)));
  }, []);
  useEffect(() => { load(); }, [load]);

  const act = async (fn: () => Promise<string>) => {
    setBusy(true); setErr(''); setMsg('');
    try { setMsg(await fn()); setOk(''); load(); } catch (e: any) { setErr(e.message || String(e)); } finally { setBusy(false); }
  };
  const cancel = (d: string) => act(async () => {
    const r = await billing.historyCancel(d);
    return `🗑 ${d} 정산 취소 — 사용자 ${r.deleted}명` + (r.kept.length ? ` · 입금완료라 남긴 사용자: ${r.kept.join(', ')}` : '');
  });
  const cleanup = () => act(async () => {
    const r = await billing.historyCleanup();
    return r.removed ? `✅ 삭제된 주문 ${r.removed}건을 정산 내역에서 정리했습니다 (검사 ${r.checked}건)` : `정리할 항목이 없습니다 (검사 ${r.checked}건 — 모두 유효)`;
  });

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between">
        <div className="text-xs text-gray-500">여기 보이는 값이 곧 청구되는 값입니다(날짜×사용자 청구서 하나뿐).</div>
        <button disabled={busy} onClick={cleanup} className="text-xs px-2 py-1 border rounded bg-white disabled:opacity-40"
          title="사용자가 삭제한(더 이상 없는) 주문을 정산 내역에서 정리합니다">🧹 삭제된 주문 정리</button>
      </div>
      {err && <div className="bg-red-50 text-red-700 p-3 rounded-lg text-sm">❌ {err}</div>}
      {msg && <div className="bg-blue-50 text-blue-800 p-3 rounded-lg text-sm">{msg}</div>}
      {!dates && !err && <div className="text-sm text-gray-500">불러오는 중…</div>}
      {dates && !dates.length && <div className="text-sm text-gray-500">아직 정산한 날짜가 없습니다.</div>}
      {dates?.map(b => {
        const keys = Array.from(new Set(b.basis.flatMap(x => Object.keys(x.by)))).sort();
        return (
          <div key={b.settle_date} className="bg-white rounded-xl border text-sm">
            <button onClick={() => setOpen(open === b.settle_date ? '' : b.settle_date)} className="w-full text-left p-3 flex items-center gap-1">
              {open === b.settle_date ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
              {b.settle_date} · 사용자 {b.users}명 · 총 {num(b.total)}원
              {b.paid > 0 && <span className="text-green-700"> · 🟢 입금 {b.paid}명</span>}
              {b.billed > 0 && <span className="text-amber-700"> · 🟡 미입금 {b.billed}명</span>}
            </button>
            {open === b.settle_date && (
              <div className="px-3 pb-3 space-y-3 text-xs">
                <table className="w-full">
                  <thead className="bg-gray-50 text-gray-600"><tr>
                    <th className="p-1 text-left">상태</th><th className="p-1 text-left">사용자</th>
                    <th className="p-1 text-right">품목수</th><th className="p-1 text-right">청구액(물건값)</th>
                  </tr></thead>
                  <tbody>{b.invoices.map(i => (
                    <tr key={i.username} className="border-t">
                      <td className="p-1">{ST[i.status] || i.status}</td><td className="p-1">{i.name}</td>
                      <td className="p-1 text-right">{i.item_count}</td><td className="p-1 text-right">{num(i.total)}</td>
                    </tr>
                  ))}</tbody>
                </table>
                {b.basis.length > 0 && (
                  <div className="overflow-x-auto">
                    <div className="font-medium mb-1">🧾 청구 근거 분해</div>
                    <table className="w-full">
                      <thead className="bg-gray-50 text-gray-600"><tr>
                        <th className="p-1 text-left">사용자</th>{keys.map(k => <th key={k} className="p-1 text-right">{k}</th>)}
                      </tr></thead>
                      <tbody>{b.basis.map(x => (
                        <tr key={x.name} className="border-t">
                          <td className="p-1">{x.name}</td>
                          {keys.map(k => <td key={k} className="p-1 text-right">{x.by[k] ? `${x.by[k].n}건 · ${num(x.by[k].amount)}원` : '-'}</td>)}
                        </tr>
                      ))}</tbody>
                    </table>
                    <div className="text-gray-500 mt-1">영수증 = 그날 영수증 실단가 · 재고 = 이전 구입분 단가 · 수동/직접청구 = 관리자가 지정한 단가</div>
                  </div>
                )}
                <div className="flex flex-wrap items-center gap-2 border-t pt-2">
                  {onGoDay && <button onClick={() => onGoDay(b.settle_date)} className="px-2 py-1 border rounded">📋 이 날짜 일별 화면</button>}
                  <label className="flex items-center gap-1 text-gray-600">
                    <input type="checkbox" checked={ok === b.settle_date} onChange={e => setOk(e.target.checked ? b.settle_date : '')} />
                    정산 취소 확인 (입금완료 사용자는 남습니다)
                  </label>
                  <button disabled={busy || ok !== b.settle_date} onClick={() => cancel(b.settle_date)}
                    className="px-2 py-1 border border-red-300 text-red-700 rounded disabled:opacity-40">🗑 이 날짜 정산 취소</button>
                </div>
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}
