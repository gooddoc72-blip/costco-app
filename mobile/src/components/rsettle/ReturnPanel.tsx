'use client';
/**
 * ↩️ 반품요청 — 잘못 산 물건(청구에도 재고에도 안 들어감)이 매장에 돌아갔는지 챙긴다.
 * 그날 요청분 + 아직 안 가져간 지난 요청분. 코스트코 반품은 기한이 있어 잊으면 그대로 손실.
 * ✅ 반품완료 / ↩️ 요청 취소(배정 대기로 돌아옴 — 반품완료 건은 서버가 막는다).
 */
import { useEffect, useState } from 'react';
import clsx from 'clsx';
import { rret, RtView } from '@/lib/client/rsettle';
import { num } from '@/lib/fmt';

export default function ReturnPanel({ day, ver, busy, setBusy, onErr, onCancelled }: {
  day: string; ver: unknown; busy: boolean; setBusy: (b: boolean) => void;
  onErr: (m: string) => void; onCancelled: (msg: string) => Promise<void> | void;
}) {
  const [v, setV] = useState<RtView | null>(null);
  const [chk, setChk] = useState<Record<number, boolean>>({});
  const [note, setNote] = useState('');

  useEffect(() => {
    rret.list(day).then(r => { setV(r); setChk({}); }).catch(e => onErr(e.message || String(e)));
  }, [day, ver, onErr]);

  if (!v || !(v.rows.length || v.older.length)) return null;
  const all = [...v.rows, ...v.older];
  const pick = all.filter(r => chk[r.id]);
  const amt = v.rows.reduce((s, r) => s + r.amount, 0);
  const open = v.rows.filter(r => r.status === 'requested').length;
  const oAmt = v.older.reduce((s, r) => s + r.amount, 0);

  const act = async (kind: 'done' | 'cancel') => {
    const ids = pick.map(r => r.id);
    if (!ids.length) return;
    if (kind === 'cancel' && !window.confirm(`${ids.length}건 반품요청을 취소합니다.\n그 수량은 배정 대기(남은 영수증 품목)와 구입재고로 돌아옵니다.`)) return;
    setBusy(true); onErr('');
    try {
      if (kind === 'done') {
        const r = await rret.done(day, ids);
        setV(r); setChk({}); setNote(`✅ ${r.done}건을 반품완료로 바꿨습니다.`);
      } else {
        const r = await rret.cancel(day, ids);
        setV(r); setChk({});
        const t = `↩️ 반품요청 ${r.removed}건 취소 — 배정 대기로 돌아왔습니다.`;
        setNote(t);
        await onCancelled(t);
      }
    } catch (e: any) { onErr(e.message || String(e)); }
    finally { setBusy(false); }
  };

  return (
    <details open={!!open || !!v.older.length} className="bg-white rounded-xl shadow-sm">
      <summary className="px-3 py-2 cursor-pointer text-sm font-bold">
        ↩️ 반품요청 {v.rows.length}건 · {num(amt)}원{open ? <span className="text-orange-600"> (미완료 {open}건)</span> : null}
        {v.older.length ? <span className="text-red-600"> · 지난 미완료 {v.older.length}건</span> : null}
      </summary>
      <div className="p-3 space-y-2 text-sm">
        <div className="text-xs text-gray-600">잘못 산 물건입니다 — <b>청구에도 재고에도 들어가지 않습니다.</b> 매장에 돌려주고 환불까지 확인하면 <b>반품완료</b>,
          잘못 표시한 것은 <b>요청 취소</b>(배정 대기로 돌아옴).</div>
        {!!v.older.length && (
          <div className="bg-red-50 text-red-800 rounded-lg p-2 text-xs">
            ⏳ <b>아직 매장에 안 가져간 지난 반품요청 {v.older.length}건 · {num(oAmt)}원</b> — 코스트코 반품 기한을 넘기면 그대로 손실입니다. 아래 표에 함께 있습니다.
          </div>)}
        {note && <div className="bg-blue-50 text-blue-900 rounded-lg p-2 text-xs">{note}</div>}
        <div className="overflow-x-auto">
          <table className="w-full text-xs">
            <thead className="bg-gray-50 text-gray-500"><tr>
              <th className="p-1" /><th className="text-left p-1">요청일</th><th className="text-left p-1">상품번호</th>
              <th className="text-left p-1">상품명</th><th className="text-right p-1">수량(팩)</th><th className="text-right p-1">팩단가</th>
              <th className="text-right p-1">금액</th><th className="text-left p-1">사유</th><th className="text-left p-1">상태</th>
            </tr></thead>
            <tbody>{all.map(r => (
              <tr key={r.id} className={clsx('border-t', r.older && 'bg-red-50/50', chk[r.id] && 'bg-blue-50')}>
                <td className="p-1"><input type="checkbox" checked={!!chk[r.id]} onChange={e => setChk(m => ({ ...m, [r.id]: e.target.checked }))} /></td>
                <td className="p-1">{r.settle_date.slice(5)}</td><td className="p-1 font-mono">{r.costco_no}</td>
                <td className="p-1 max-w-[16rem] truncate" title={r.product_name}>{r.product_name}</td>
                <td className="p-1 text-right">{r.qty}</td><td className="p-1 text-right">{num(r.unit_price)}</td>
                <td className="p-1 text-right font-semibold">{num(r.amount)}</td><td className="p-1">{r.reason}</td>
                <td className={clsx('p-1', r.status === 'done' ? 'text-green-700' : 'text-orange-700')}>{r.status_label}</td>
              </tr>))}</tbody>
          </table>
        </div>
        <div className="flex flex-wrap gap-2">
          <button disabled={busy || !pick.length || pick.some(r => r.status !== 'requested')} onClick={() => act('done')}
            className="px-3 py-1.5 rounded-lg bg-green-600 text-white text-xs disabled:opacity-40">✅ 선택 {pick.length}건 반품완료</button>
          <button disabled={busy || !pick.length || pick.some(r => r.status !== 'requested')} onClick={() => act('cancel')}
            className="px-3 py-1.5 rounded-lg border bg-white text-xs disabled:opacity-40">↩️ 선택 {pick.length}건 요청 취소</button>
          {pick.some(r => r.status !== 'requested') && <span className="text-xs text-gray-500">반품완료된 건은 고를 수 없습니다.</span>}
        </div>
      </div>
    </details>
  );
}
