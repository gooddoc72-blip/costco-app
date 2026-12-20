'use client';
/**
 * 🔁 빌려 출고 옮기기 (관리자)
 * 재고 출고 때 보유자를 골랐는데 주문 번호로 재고를 못 찾아 '빌려 출고'로 1회용 재고(BORROW-)를
 * 따로 만들어 뺀 기록 → 실제로 그 사람 실제 재고를 쓴 것이면 그 재고에서 뺀 것으로 옮긴다.
 * 주문·판매자·정산·예치금은 그대로, 실제 재고 남은 수량만 줄어든다.
 * 규칙은 파이썬 stock_ops.borrow_merge → db_inventory.merge_borrow_lots (Streamlit과 같음).
 */
import { useEffect, useState } from 'react';
import { stock, StBorrow, StOwnerItem } from '@/lib/client/stock';
import OwnerPicker, { UserOpt } from './OwnerPicker';

export default function BorrowPanel() {
  const [open, setOpen] = useState(false);
  const [users, setUsers] = useState<UserOpt[]>([]);
  const [owner, setOwner] = useState('');
  const [rows, setRows] = useState<StBorrow[] | null>(null);
  const [targets, setTargets] = useState<StOwnerItem[]>([]);
  const [pick, setPick] = useState<Record<number, string>>({});   // 기록 id → 옮길 실제 재고 번호
  const [on, setOn] = useState<Record<number, boolean>>({});
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState('');
  const [msg, setMsg] = useState('');

  useEffect(() => { if (open && !users.length) stock.users().then(r => setUsers(r.rows)).catch(e => setErr(e.message || String(e))); }, [open, users.length]);
  const load = (o: string) => {
    setRows(null); setTargets([]); setPick({}); setOn({});
    if (!o) return;
    stock.borrow(o).then(r => {
      setRows(r.rows); setTargets(r.targets);
      const p: Record<number, string> = {}, c: Record<number, boolean> = {};
      r.rows.forEach(b => { p[b.id] = b.suggest; c[b.id] = !!b.suggest; });
      setPick(p); setOn(c);
    }).catch(e => setErr(e.message || String(e)));
  };
  useEffect(() => { load(owner); }, [owner]);

  const nm = (u: string) => users.find(x => x.username === u)?.name || u;
  const sel = (rows || []).filter(b => on[b.id]);
  const units = sel.reduce((a, b) => a + b.qty, 0);
  const missing = sel.some(b => !pick[b.id]);

  const go = async () => {
    setBusy(true); setErr(''); setMsg('');
    try {
      const r = await stock.borrowMerge(owner, sel.map(b => ({ id: b.id, pno: pick[b.id] })));
      let m = `✅ ${r.merged}건 ${r.units}개 옮김`;
      if (r.short.length) m += ` · ❌ 실제 재고가 모자라 못 옮김: ${r.short.join(', ')}`;
      if (r.skipped.length && !r.merged) m += ` · ❌ 못 옮김(${r.skipped.join(', ')})`;
      (r.merged && !r.short.length ? setMsg : setErr)(m);
      load(owner);
    } catch (e: any) { setErr(e.message || String(e)); } finally { setBusy(false); }
  };

  return (
    <div className="bg-white rounded-xl border text-sm">
      <button onClick={() => setOpen(!open)} className="w-full text-left p-3 font-bold">{open ? '▾' : '▸'} 🔁 빌려 출고 옮기기 — 따로 등록돼 뺀 기록을 실제 재고에서 뺀 것으로</button>
      {open && (
        <div className="px-3 pb-3 space-y-3">
          <div className="text-xs text-gray-500">
            재고 출고 때 보유자를 골랐는데 재고를 못 찾아 <b>1회용 재고(BORROW)를 따로 만들어 뺀 기록</b>입니다.
            실제로 그 사람 재고를 쓴 것이면 체크하고 옮기세요 — 주문·판매자·정산·예치금은 그대로이고,
            <b> 고른 실제 재고의 남은 수량만</b> 그만큼 줄어듭니다.
          </div>
          {err && <div className="bg-red-50 text-red-700 p-2 rounded">{err.startsWith('✅') ? err : `❌ ${err}`}</div>}
          {msg && <div className="bg-green-50 text-green-800 p-2 rounded">{msg}</div>}

          <OwnerPicker users={users} value={owner} onChange={setOwner} label="보유자" />
          {owner && !rows && <div className="text-xs text-gray-500">불러오는 중…</div>}
          {rows && !rows.length && <div className="text-xs text-gray-500">ℹ️ 이 사람 재고를 '빌려 출고'로 따로 등록해 뺀 기록이 없습니다.</div>}
          {rows && rows.length > 0 && !targets.length && <div className="text-xs text-amber-700">이 사람에게 남은 실제 재고가 없어 옮길 곳이 없습니다.</div>}

          {rows && rows.length > 0 && (
            <div className="overflow-x-auto">
              <table className="w-full text-xs">
                <thead><tr className="bg-gray-50 text-left">
                  <th className="p-1">옮기기</th><th className="p-1">날짜</th><th className="p-1">상품명</th>
                  <th className="p-1">판매자</th><th className="p-1">주문번호</th><th className="p-1 text-right">수량</th>
                  <th className="p-1">옮길 실제 재고</th>
                </tr></thead>
                <tbody>
                  {rows.map(b => (
                    <tr key={b.id} className="border-t align-top">
                      <td className="p-1"><input type="checkbox" checked={!!on[b.id]} onChange={e => setOn({ ...on, [b.id]: e.target.checked })} /></td>
                      <td className="p-1 whitespace-nowrap">{b.date.slice(5)}</td>
                      <td className="p-1">{b.product_name.slice(0, 30)}</td>
                      <td className="p-1">{b.sellers.map(nm).join(', ')}</td>
                      <td className="p-1 break-all">{b.orders.join(', ')}</td>
                      <td className="p-1 text-right">{b.qty}</td>
                      <td className="p-1">
                        <select className="border rounded px-1 py-1 w-full min-w-[10rem]" value={pick[b.id] || ''}
                          onChange={e => setPick({ ...pick, [b.id]: e.target.value })}>
                          <option value="">— 고르세요 —</option>
                          {targets.map(t => <option key={t.product_no} value={t.product_no}>{t.product_name.slice(0, 24)} ({t.product_no}) · 남은 {t.qty_left}</option>)}
                        </select>
                        {!b.suggest && <div className="text-[11px] text-gray-400">이름이 맞는 재고 없음 — 직접 고르세요</div>}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {missing && <div className="text-xs text-amber-700">체크한 기록 중 옮길 실제 재고를 안 고른 것이 있습니다.</div>}
          {rows && rows.length > 0 && (
            <button onClick={go} disabled={busy || !sel.length || missing} className="w-full py-2 rounded-lg bg-blue-600 text-white font-bold disabled:opacity-40">
              {busy ? '옮기는 중…' : `🔁 ${sel.length}건(${units}개) 실제 재고에서 뺀 것으로 옮기기`}
            </button>
          )}
        </div>
      )}
    </div>
  );
}
