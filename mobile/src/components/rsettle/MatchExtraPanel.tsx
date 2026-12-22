'use client';
/**
 * 🔗 수동 매칭 · ➕ 관리자 항목 추가 (Streamlit '수동 매칭'·'관리자 항목 추가'와 같은 일).
 *
 * 수동 매칭: 영수증에 없는 발송건에 그날 영수증 품목을 골라 잇는다 — 그 실단가로,
 *   소분·묶음 반영(청구액을 적으면 그 값). 영수증 잔량·재고 계산에도 들어간다.
 * 관리자 항목 추가: 주문 목록에 없는 청구(교환 재발송·누락분·대신 산 물건).
 *   영수증 품목을 고르면 그 품목 남은 수량에서 빠지고, 안 고르면 금액만 청구.
 * 계산·저장은 파이썬(receipt_settle_service.manual_match / admin_add).
 */
import { useState } from 'react';
import { rsettle, RsView } from '@/lib/client/rsettle';
import { num } from '@/lib/fmt';

interface MP { cno: string; qty: number; amount: number }

export default function MatchExtraPanel({ v, day, busy, setBusy, onErr, onDone }: {
  v: RsView; day: string; busy: boolean; setBusy: (b: boolean) => void;
  onErr: (m: string) => void; onDone: (nv: RsView, msg: string) => void;
}) {
  const opts = v.receipt_opts || [];
  const un = v.unmatched_orders || [];
  const [mp, setMp] = useState<Record<string, MP>>({});
  const [ad, setAd] = useState({ username: '', cno: '', name: '', qty: 1, amount: 0, memo: '' });
  const k = (o: { username: string; order_no: string }) => `${o.username}\t${o.order_no}`;
  const users = Object.entries(v.names).sort((a, b) => a[1].localeCompare(b[1]));
  const optOf = (c: string) => opts.find(o => o.costco_no === c);

  const picks = un.filter(o => mp[k(o)]?.cno);
  const estAmt = picks.reduce((s, o) => {
    const x = mp[k(o)]; const op = optOf(x.cno);
    return s + (x.amount > 0 ? x.amount : (op?.price || 0) * x.qty);
  }, 0);

  const doMatch = async () => {
    if (!picks.length) return;
    setBusy(true); onErr('');
    try {
      const r = await rsettle.manualMatch(day, picks.map(o => ({ username: o.username, order_no: o.order_no,
        costco_no: mp[k(o)].cno, qty: mp[k(o)].qty, amount: mp[k(o)].amount || undefined })));
      setMp({});
      onDone(r, `🔗 수동 매칭 ${r.result.added}건 · ${num(r.result.amount)}원을 청구에 넣었습니다.`);
    } catch (e: any) { onErr('수동 매칭 실패: ' + (e.message || e)); }
    finally { setBusy(false); }
  };

  const doAdd = async () => {
    setBusy(true); onErr('');
    try {
      const r = await rsettle.adminAdd(day, { username: ad.username, costco_no: ad.cno, name: ad.name,
        qty: ad.qty, amount: ad.amount || undefined, memo: ad.memo });
      const nm = v.names[ad.username] || ad.username;
      setAd(a => ({ ...a, cno: '', name: '', qty: 1, amount: 0, memo: '' }));
      onDone(r, `➕ ${nm}에게 '${r.result.name}' ${num(r.result.amount)}원 추가 — 잘못 넣었으면 배치 상세에서 ✂️ 끊기.`);
    } catch (e: any) { onErr('항목 추가 실패: ' + (e.message || e)); }
    finally { setBusy(false); }
  };

  const adOpt = optOf(ad.cno);
  const adAmt = ad.amount || (adOpt ? adOpt.price * ad.qty : 0);

  return (
    <>
      {!!un.length && !!opts.length && (
        <details className="bg-white rounded-xl shadow-sm">
          <summary className="px-3 py-2 cursor-pointer text-sm font-bold">🔗 수동 매칭 — 영수증에 없는 발송건 {un.length}건에 아무 영수증 품목 잇기</summary>
          <div className="p-3 space-y-2 text-sm">
            <div className="text-xs text-gray-600">자동으로 못 붙은 주문(번호 없음·이름 다름)에 그날 <b>영수증 품목을 골라</b> 잇습니다. 청구액은 그 품목 실단가에 소분·묶음을 반영해 계산되고,
              직접 적으면 그 값이 우선입니다. '배치 N건'은 그 품목에 이미 붙은 주문 수 — 영수증 수량보다 많이 붙이면 넘침 경고가 뜹니다.</div>
            <div className="overflow-x-auto">
              <table className="w-full text-xs">
                <thead className="bg-gray-50 text-gray-500"><tr>
                  <th className="text-left p-1">판매자</th><th className="text-left p-1">주문번호</th><th className="text-left p-1">상품명</th>
                  <th className="text-left p-1">영수증 품목</th><th className="p-1">수량</th><th className="p-1">청구액(직접)</th>
                </tr></thead>
                <tbody>{un.map(o => {
                  const x = mp[k(o)] || { cno: '', qty: o.qty || 1, amount: 0 };
                  const set = (y: Partial<MP>) => setMp(m => ({ ...m, [k(o)]: { ...x, ...y } }));
                  return (
                    <tr key={k(o)} className="border-t">
                      <td className="p-1 whitespace-nowrap">{o.name}</td><td className="p-1 font-mono">{o.order_no}</td>
                      <td className="p-1 max-w-[14rem] truncate" title={o.product_name}>{o.product_name}</td>
                      <td className="p-1"><select value={x.cno} onChange={e => set({ cno: e.target.value })} className="border rounded px-1 py-1 bg-white max-w-[16rem]">
                        <option value="">— 선택 —</option>
                        {opts.map(op => <option key={op.costco_no} value={op.costco_no}>
                          {op.costco_no} · {op.name.slice(0, 16)} · {num(op.price)}원 · 영수증 {op.qty}개 · 배치 {op.used}건</option>)}
                      </select></td>
                      <td className="p-1"><input type="number" min={1} value={x.qty} onChange={e => set({ qty: Math.max(1, +e.target.value || 1) })}
                        className="w-14 border rounded px-1 py-1 text-right" /></td>
                      <td className="p-1"><input type="number" min={0} step={100} value={x.amount || ''} placeholder="자동"
                        onChange={e => set({ amount: Math.max(0, +e.target.value || 0) })} className="w-24 border rounded px-1 py-1 text-right" /></td>
                    </tr>);
                })}</tbody>
              </table>
            </div>
            <div className="flex items-center gap-2">
              <button disabled={busy || !picks.length} onClick={doMatch}
                className="px-3 py-1.5 rounded-lg bg-primary text-white text-xs font-bold disabled:opacity-40">🔗 {picks.length}건 매칭해서 청구에 넣기</button>
              {!!picks.length && <span className="text-xs text-gray-500">대략 {num(estAmt)}원(소분·묶음 반영 전) — 정확한 금액은 넣은 뒤 배치 상세에서 확인</span>}
            </div>
          </div>
        </details>)}

      <details className="bg-white rounded-xl shadow-sm">
        <summary className="px-3 py-2 cursor-pointer text-sm font-bold">➕ 관리자 항목 추가 — 주문 목록에 없는 청구(교환 재발송·누락분·대신 산 물건)</summary>
        <div className="p-3 space-y-2 text-sm">
          <div className="text-xs text-gray-600">영수증 품목을 고르면 상품명·단가가 채워지고 그 품목 남은 수량에서 빠집니다. 고르지 않으면 금액만 청구합니다.</div>
          <div className="grid md:grid-cols-3 gap-2">
            <select value={ad.username} onChange={e => setAd(a => ({ ...a, username: e.target.value }))} className="border rounded-lg px-2 py-1.5 bg-white">
              <option value="">사용자 선택</option>
              {users.map(([u, n]) => <option key={u} value={u}>{n}</option>)}
            </select>
            <select value={ad.cno} onChange={e => setAd(a => ({ ...a, cno: e.target.value }))} className="border rounded-lg px-2 py-1.5 bg-white md:col-span-2">
              <option value="">(영수증 품목 아님)</option>
              {opts.map(op => <option key={op.costco_no} value={op.costco_no}>{op.costco_no} · {op.name.slice(0, 24)} · {num(op.price)}원</option>)}
            </select>
            <input value={ad.name} onChange={e => setAd(a => ({ ...a, name: e.target.value }))} placeholder={adOpt ? adOpt.name : '상품명·항목 (예: 교환 재발송)'}
              className="border rounded-lg px-2 py-1.5 md:col-span-2" />
            <div className="flex gap-2">
              <label className="text-xs flex items-center gap-1">수량(팩)<input type="number" min={1} value={ad.qty}
                onChange={e => setAd(a => ({ ...a, qty: Math.max(1, +e.target.value || 1) }))} className="w-14 border rounded px-1 py-1 text-right" /></label>
              <label className="text-xs flex items-center gap-1">청구액<input type="number" min={0} step={100} value={ad.amount || ''} placeholder={adOpt ? '자동' : ''}
                onChange={e => setAd(a => ({ ...a, amount: Math.max(0, +e.target.value || 0) }))} className="w-24 border rounded px-1 py-1 text-right" /></label>
            </div>
            <input value={ad.memo} onChange={e => setAd(a => ({ ...a, memo: e.target.value }))} placeholder="메모 — 왜 청구하는지"
              className="border rounded-lg px-2 py-1.5 md:col-span-2" />
            <button disabled={busy || !ad.username || !(ad.name.trim() || ad.cno) || adAmt <= 0} onClick={doAdd}
              className="px-3 py-1.5 rounded-lg bg-primary text-white text-sm font-bold disabled:opacity-40">➕ 추가 {adAmt ? `${num(adAmt)}원` : ''}</button>
          </div>
        </div>
      </details>
    </>
  );
}
