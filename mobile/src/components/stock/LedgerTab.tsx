'use client';
/**
 * 💳 타인 재고 판매 정산 장부 (관리자) — 판매자에게 받아 재고 보유자에게 줄 것.
 * 금액 = 구입가 × 수량 + 웃돈(할인가로 산 재고는 개당 1,000원, 예전 건은 기록된 웃돈).
 * 영수증 정산에서 확정된 건은 보유자 예치금에 자동 적립되고 여기서 닫힌다.
 * 규칙은 파이썬 stock_ops.ledger_list / ledger_settle (Streamlit 정산 장부와 같음).
 */
import { useCallback, useEffect, useState } from 'react';
import { RefreshCw } from 'lucide-react';
import { stock, StLedgerRow } from '@/lib/client/stock';
import { num } from '@/lib/fmt';

export default function LedgerTab() {
  const [rows, setRows] = useState<StLedgerRow[] | null>(null);
  const [total, setTotal] = useState(0);
  const [names, setNames] = useState<Record<string, string>>({});
  const [openKey, setOpenKey] = useState('');
  const [busy, setBusy] = useState('');
  const [err, setErr] = useState('');
  const [msg, setMsg] = useState('');

  const load = useCallback(() => {
    stock.ledger().then(r => { setRows(r.rows); setTotal(r.total); setNames(r.names); })
      .catch(e => setErr(e.message || String(e)));
  }, []);
  useEffect(() => { load(); }, [load]);

  const who = (u: string) => { const n = names[u]; return n && n !== u ? `${n} (${u})` : u; };
  const keyOf = (r: StLedgerRow) => `${r.owner}|${r.seller}|${r.product_no}`;

  const settle = async (r: StLedgerRow) => {
    if (!confirm(`${who(r.seller)} → ${who(r.owner)} · ${num(r.payable)}원을 정산완료로 닫을까요?`)) return;
    const k = keyOf(r);
    setBusy(k); setErr(''); setMsg('');
    try {
      const x = await stock.ledgerSettle(r.owner, r.seller, r.product_no);
      setMsg(`✅ ${who(r.seller)} → ${who(r.owner)} ${num(r.payable)}원 정산완료 (${x.settled}건)`);
      load();
    } catch (e: any) { setErr(e.message || String(e)); } finally { setBusy(''); }
  };

  return (
    <div className="space-y-3 text-sm">
      <div className="bg-white rounded-xl border p-3 space-y-1">
        <div className="flex items-center gap-2">
          <b>💳 타인 재고 판매 정산</b>
          <button onClick={load} className="ml-auto p-1 border rounded"><RefreshCw size={14} /></button>
        </div>
        <div className="text-xs text-gray-500">
          판매자에게 받아 재고 보유자에게 줍니다. 금액 = 구입가 × 수량 + 웃돈(할인가로 산 재고는 개당 1,000원, 예전 건은 기록된 웃돈).
          영수증 정산에서 확정된 건은 보유자 예치금에 자동 적립되고 여기서 닫힙니다.
        </div>
        {rows && rows.length > 0 && <div className="text-lg font-bold">정산 대기 총액 {num(total)}원</div>}
      </div>
      {err && <div className="bg-red-50 text-red-700 p-2 rounded">❌ {err}</div>}
      {msg && <div className="bg-green-50 text-green-800 p-2 rounded">{msg}</div>}
      {!rows && <div className="text-gray-500">불러오는 중…</div>}
      {rows && !rows.length && <div className="bg-green-50 text-green-800 p-3 rounded">정산할 건이 없습니다.</div>}

      {(rows || []).map(r => {
        const k = keyOf(r);
        return (
          <div key={k} className="bg-white rounded-xl border p-3 space-y-2">
            <div className="flex items-start gap-2">
              <div className="flex-1">
                <div><b>{who(r.seller)}</b> 님이 판매 → <b>{who(r.owner)}</b> 님 재고</div>
                <div className="text-xs text-gray-500">{r.product_name.slice(0, 34) || r.product_no} · 상품번호 {r.product_no} · {r.qty}개 (웃돈 {num(r.surcharge)}원 포함)</div>
              </div>
              <div className="text-lg font-bold whitespace-nowrap">{num(r.payable)}원</div>
              <button onClick={() => settle(r)} disabled={!!busy}
                className="px-3 py-1.5 rounded bg-blue-600 text-white font-bold disabled:opacity-40 whitespace-nowrap">
                {busy === k ? '…' : '정산완료'}
              </button>
            </div>
            <button onClick={() => setOpenKey(openKey === k ? '' : k)} className="text-xs text-blue-700">
              {openKey === k ? '▾' : '▸'} 🔍 내역 보기 · {r.moves.length}건
            </button>
            {openKey === k && (
              <div className="overflow-x-auto">
                <table className="w-full text-xs">
                  <thead><tr className="bg-gray-50 text-left">
                    <th className="p-1">발송일</th><th className="p-1">주문번호</th><th className="p-1">상품명</th>
                    <th className="p-1 text-right">수량</th><th className="p-1 text-right">구입가(개당)</th><th className="p-1 text-right">웃돈</th>
                    <th className="p-1 text-right">금액</th><th className="p-1">재고 입고일</th><th className="p-1">판매처</th>
                  </tr></thead>
                  <tbody>
                    {r.moves.map((m, i) => (
                      <tr key={i} className="border-t">
                        <td className="p-1 whitespace-nowrap">{m.dispatched_at}</td>
                        <td className="p-1 break-all">{m.order_no}</td>
                        <td className="p-1">{m.product_name.slice(0, 34)}</td>
                        <td className="p-1 text-right">{m.qty}</td>
                        <td className="p-1 text-right">{num(m.unit_cost)}</td>
                        <td className="p-1 text-right">{num(m.surcharge)}</td>
                        <td className="p-1 text-right">{num(m.amount)}</td>
                        <td className="p-1 whitespace-nowrap">{m.lot_received_at}</td>
                        <td className="p-1">{m.platform}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                <div className="text-xs text-gray-500 mt-1">금액 = 구입가 × 수량 + 웃돈 · 합계 <b>{num(r.moves.reduce((a, m) => a + m.amount, 0))}원</b></div>
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}
