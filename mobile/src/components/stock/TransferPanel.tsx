'use client';
/**
 * 🔁 재고 넘기기 (관리자) — 보유자 재고를 다른 판매자가 가져가 보냈을 때 돈까지 한 번에 정리.
 * 영수증 정산을 안 거치는 경우(직접구매 계정, 이미 '빌린 재고'로 청구만 된 건)에 쓴다.
 * 보유자 재고 −, 보유자 예치금 + '재고 판매 적립', 필요하면 가져간 판매자 예치금 −.
 * 1개 금액 기본값 = 할인가로 산 재고면 할인가+1,000원, 정상가면 산 값(정산과 같은 규칙).
 * 규칙은 파이썬 stock_ops.transfer (Streamlit 재고 넘기기와 같음).
 */
import { useEffect, useState } from 'react';
import { stock, StOwnerItem } from '@/lib/client/stock';
import { num } from '@/lib/fmt';
import OwnerPicker, { UserOpt } from './OwnerPicker';

export default function TransferPanel() {
  const [open, setOpen] = useState(false);
  const [users, setUsers] = useState<UserOpt[]>([]);
  const [owner, setOwner] = useState('');
  const [items, setItems] = useState<StOwnerItem[] | null>(null);
  const [pick, setPick] = useState(-1);
  const [to, setTo] = useState('');
  const [qty, setQty] = useState(1);
  const [unit, setUnit] = useState(0);
  const [ref, setRef] = useState('');
  const [deduct, setDeduct] = useState(true);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState('');
  const [msg, setMsg] = useState('');

  useEffect(() => { if (open && !users.length) stock.users().then(r => setUsers(r.rows)).catch(e => setErr(e.message || String(e))); }, [open, users.length]);
  const load = (o: string) => {
    setItems(null); setPick(-1);
    if (o) stock.ownerItems(o).then(r => setItems(r.rows.filter(x => !x.product_no.startsWith('BORROW-')))).catch(e => setErr(e.message || String(e)));
  };
  useEffect(() => { load(owner); }, [owner]);

  const cur = pick >= 0 && items ? items[pick] : null;
  useEffect(() => { if (cur) { setUnit(cur.xfer_unit || cur.unit_cost); setQty(1); } }, [pick, items]); // eslint-disable-line react-hooks/exhaustive-deps

  const nm = (u: string) => { const n = users.find(x => x.username === u)?.name; return n && n !== u ? `${n} (${u})` : u; };
  const amt = unit * qty;
  const can = !!owner && !!cur && !!to && to !== owner && qty >= 1 && !!cur && qty <= cur.qty_left && amt > 0;
  const xs = cur ? (cur.xfer_unit || 0) - cur.unit_cost : 0;

  const go = async () => {
    if (!cur) return;
    setBusy(true); setErr(''); setMsg('');
    try {
      const r = await stock.transfer({ owner, pno: cur.product_no, to, qty, unit, order_ref: ref.trim(), deduct });
      let m = `✅ ${nm(owner)} 재고 ${qty}개를 ${nm(to)}에게 — 보유자 예치금 +${num(r.credited)}원`;
      if (deduct) m += r.deducted ? ` · 판매자 예치금 −${num(r.deducted)}원` : ` · ⚠️ 판매자 예치금 차감 실패: ${r.deduct_error}`;
      setMsg(m); setRef(''); load(owner);
    } catch (e: any) { setErr(e.message || String(e)); } finally { setBusy(false); }
  };

  const inp = 'border rounded px-2 py-1.5 text-sm w-full';
  return (
    <div className="bg-white rounded-xl border text-sm">
      <button onClick={() => setOpen(!open)} className="w-full text-left p-3 font-bold">{open ? '▾' : '▸'} 🔁 재고 넘기기 — 다른 판매자에게 준 재고를 예치금으로 정산</button>
      {open && (
        <div className="px-3 pb-3 space-y-3">
          <div className="text-xs text-gray-500">
            보유자 재고가 줄고, 그 금액이 <b>보유자 예치금에 '재고 판매 적립'</b>으로 들어갑니다.
            가져간 판매자는 예치금에서 빼거나(직접구매 계정 등), 이미 영수증 정산에서 청구됐으면 빼지 않습니다.
          </div>
          {err && <div className="bg-red-50 text-red-700 p-2 rounded">❌ {err}</div>}
          {msg && <div className="bg-green-50 text-green-800 p-2 rounded">{msg}</div>}

          <OwnerPicker users={users} value={owner} onChange={setOwner} label="보유자 (재고 주인)" />
          {owner && !items && <div className="text-xs text-gray-500">재고 불러오는 중…</div>}
          {items && !items.length && <div className="text-xs text-gray-500">이 사람에게 남은 재고가 없습니다.</div>}
          {items && items.length > 0 && (
            <label className="block">상품
              <select className={inp} value={pick} onChange={e => setPick(Number(e.target.value))}>
                <option value={-1}>— 고르세요 —</option>
                {items.map((it, i) => <option key={i} value={i}>{it.product_no} · {it.product_name.slice(0, 36)} · 남은 {it.qty_left}개</option>)}
              </select>
            </label>
          )}

          {cur && (
            <>
              <OwnerPicker users={users.filter(u => u.username !== owner)} value={to} onChange={setTo} label="가져간 판매자" />
              <div className="grid grid-cols-2 gap-2">
                <label>수량 (최대 {cur.qty_left})
                  <input type="number" min={1} max={cur.qty_left} className={inp} value={qty}
                    onChange={e => setQty(Math.max(1, Math.min(cur.qty_left, Math.trunc(Number(e.target.value) || 1))))} /></label>
                <label>1개 금액(원)
                  <input type="number" min={0} step={100} className={inp} value={unit} onChange={e => setUnit(Math.max(0, Number(e.target.value) || 0))} /></label>
              </div>
              <div className="text-xs text-gray-500">
                {xs > 0 ? '할인가로 산 재고 — 할인가 + 1,000원' : '정상가로 산 재고 — 산 값 그대로'} (구입가 {num(cur.unit_cost)}원 · 정가 {num(cur.list_price || cur.unit_cost)}원)
              </div>
              <label className="block">주문번호 (선택)
                <input className={inp} value={ref} onChange={e => setRef(e.target.value)} placeholder="가져간 판매자의 주문번호 — 적어 두면 나중에 찾기 쉽습니다" /></label>
              <div className="space-y-1">
                <div>가져간 판매자 쪽</div>
                <label className="flex items-start gap-2"><input type="radio" className="mt-1" checked={deduct} onChange={() => setDeduct(true)} />
                  <span>예치금에서 빼기<span className="block text-xs text-gray-500">직접구매 계정처럼 영수증 정산을 안 거치는 판매자</span></span></label>
                <label className="flex items-start gap-2"><input type="radio" className="mt-1" checked={!deduct} onChange={() => setDeduct(false)} />
                  <span>빼지 않음 — 이미 정산에서 청구됨<span className="block text-xs text-gray-500">영수증 정산에서 빌린 재고로 이미 청구된 경우</span></span></label>
              </div>
              <div className="bg-blue-50 rounded p-2">
                <b>{nm(owner)}</b> 재고 {qty}개 → <b>{to ? nm(to) : '?'}</b> · 보유자 예치금 <b>+{num(amt)}원</b>
                {deduct && to && <> · 판매자 예치금 <b>−{num(amt)}원</b></>}
              </div>
              <button onClick={go} disabled={busy || !can} className="w-full py-2 rounded-lg bg-blue-600 text-white font-bold disabled:opacity-40">
                {busy ? '넘기는 중…' : '🔁 넘기기'}
              </button>
            </>
          )}
        </div>
      )}
    </div>
  );
}
