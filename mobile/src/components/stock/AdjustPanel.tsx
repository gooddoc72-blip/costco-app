'use client';
/**
 * 🛠 수동 입출고 (관리자) — 실물과 장부가 다를 때 ± 로 맞춘다. 사유 필수.
 * 파손·분실·반품, 매장에서 더 사 온 것, 세어 보니 다른 것. 정상 흐름(영수증 배정·판매 차감)으로
 * 맞출 수 있으면 그쪽이 낫다. 규칙은 파이썬 stock_ops.adjust(Streamlit 수동 입출고와 같음).
 *   − : 그 사람 그 상품의 오래된 입고부터 뺀다(남은 것보다 많이 못 뺀다)
 *   + : 새 입고. 기존 상품이면 1개 원가로, 새 상품이면 1팩 가격·소분수로 넣는다.
 */
import { useEffect, useState } from 'react';
import { stock, StOwnerItem, StProduct } from '@/lib/client/stock';
import { num } from '@/lib/fmt';
import OwnerPicker, { UserOpt } from './OwnerPicker';

const KINDS: ['fix' | 'self' | 'bill', string, string][] = [
  ['fix', '수량 정정 — 청구 없음(나갈 때 청구)', '예전처럼 나갈 때 구입가로 청구합니다.'],
  ['self', '본인이 직접 구매 — 청구 없음', "'결제됨' 재고가 되어 본인 주문으로 나갈 때 다시 청구하지 않습니다."],
  ['bill', '관리자가 대신 구매 — 구매비용 지금 청구', '오늘 날짜 청구서에 구매비용을 넣습니다.'],
];

export default function AdjustPanel() {
  const [open, setOpen] = useState(false);
  const [users, setUsers] = useState<UserOpt[]>([]);
  const [owner, setOwner] = useState('');
  const [items, setItems] = useState<StOwnerItem[] | null>(null);
  const [pick, setPick] = useState(-1);          // -1 = 새 상품
  const [q, setQ] = useState('');
  const [hits, setHits] = useState<StProduct[] | null>(null);
  const [pno, setPno] = useState('');
  const [name, setName] = useState('');
  const [cost, setCost] = useState(0);
  const [split, setSplit] = useState(1);
  const [qty, setQty] = useState(0);
  const [why, setWhy] = useState('');
  const [kind, setKind] = useState<'fix' | 'self' | 'bill'>('fix');
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState('');
  const [msg, setMsg] = useState('');

  useEffect(() => { if (open && !users.length) stock.users().then(r => setUsers(r.rows)).catch(e => setErr(e.message || String(e))); }, [open, users.length]);
  const loadItems = (o: string) => {
    setItems(null); setPick(-1);
    if (o) stock.ownerItems(o).then(r => setItems(r.rows)).catch(e => setErr(e.message || String(e)));
  };
  useEffect(() => { loadItems(owner); }, [owner]);

  const cur = pick >= 0 && items ? items[pick] : null;
  const find = async () => {
    if (!q.trim()) return;
    try {
      const r = await stock.products(q.trim()); setHits(r.rows);
      if (r.rows[0]) applyHit(r.rows[0]);
    } catch (e: any) { setErr(e.message || String(e)); }
  };
  const applyHit = (h: StProduct | null) => {
    if (!h) return;
    setPno(h.product_no || ''); setName(h.name || ''); setCost(Number(h.paid || h.store || 0));
  };

  const thePno = cur ? cur.product_no : pno.trim();
  const theName = cur ? cur.product_name : name.trim();
  const can = !!owner && !!thePno && qty !== 0 && !!why.trim() && !(qty < 0 && (!cur || -qty > cur.qty_left));
  const ownerName = users.find(u => u.username === owner)?.name || owner;

  const go = async () => {
    setBusy(true); setErr(''); setMsg('');
    try {
      const r = await stock.adjust({
        owner, pno: thePno, qty, reason: why.trim(), name: theName,
        cost: cur ? cur.unit_cost : cost, split: cur ? 1 : split, kind: qty > 0 ? kind : 'fix',
      });
      setMsg(`🛠 ${ownerName} · ${theName.slice(0, 24) || thePno} — ${r.msg}`
        + (r.billed ? ` · 구매비용 ${num(r.billed)}원 청구` : '') + (r.bill_error ? ` · ⚠️ 구매비용 청구 실패: ${r.bill_error}` : ''));
      setQty(0); setWhy(''); loadItems(owner);
    } catch (e: any) { setErr(e.message || String(e)); } finally { setBusy(false); }
  };

  const inp = 'border rounded px-2 py-1.5 text-sm w-full';
  return (
    <div className="bg-white rounded-xl border text-sm">
      <button onClick={() => setOpen(!open)} className="w-full text-left p-3 font-bold">{open ? '▾' : '▸'} 🛠 수동 입출고 — 수량이 틀렸을 때 ± 로 맞추기</button>
      {open && (
        <div className="px-3 pb-3 space-y-3">
          <div className="text-xs text-gray-500">
            실물과 장부가 다를 때만 쓰세요 — 파손·분실·반품, 매장에서 더 사 온 것, 세어 보니 다른 것.
            <b> 수량은 소분 단위(개)</b>입니다. 입고 자체를 잘못 넣었다면 아래 <b>입고 되돌리기</b>로 통째로 지우세요.
          </div>
          {err && <div className="bg-red-50 text-red-700 p-2 rounded">❌ {err}</div>}
          {msg && <div className="bg-green-50 text-green-800 p-2 rounded">{msg}</div>}

          <OwnerPicker users={users} value={owner} onChange={setOwner} label="보유자" />
          {owner && (
            <label className="block">상품
              <select className={inp} value={pick} onChange={e => setPick(Number(e.target.value))}>
                <option value={-1}>(새 상품 입고 — 직접 찾기)</option>
                {(items || []).map((it, i) => <option key={i} value={i}>{it.product_no} · {it.product_name.slice(0, 30)} (남음 {it.qty_left})</option>)}
              </select>
            </label>
          )}
          {owner && !items && <div className="text-xs text-gray-500">재고 불러오는 중…</div>}

          {owner && !cur && (
            <div className="space-y-2 bg-gray-50 rounded p-2">
              <div className="flex gap-2">
                <input className={inp} value={q} onChange={e => setQ(e.target.value)} onKeyDown={e => { if (e.key === 'Enter') find(); }}
                  placeholder="🔍 상품명·상품번호로 찾기" />
                <button onClick={find} disabled={!q.trim()} className="px-3 rounded bg-gray-800 text-white disabled:opacity-40 shrink-0">찾기</button>
              </div>
              {hits && hits.length > 0 && (
                <select className={inp} onChange={e => applyHit(hits[Number(e.target.value)])}>
                  {hits.map((h, i) => <option key={i} value={i}>{h.product_no || '번호없음'} · {h.name.slice(0, 40)} · {num(h.paid || h.store)}원</option>)}
                </select>
              )}
              {hits && !hits.length && <div className="text-xs text-gray-500">찾지 못했습니다 — 아래에 직접 입력하세요.</div>}
              <div className="grid grid-cols-4 gap-2">
                <label>코스트코번호<input className={inp} value={pno} onChange={e => setPno(e.target.value)} /></label>
                <label className="col-span-2">상품명<input className={inp} value={name} onChange={e => setName(e.target.value)} /></label>
                <label title="영수증 최근 실결제가(없으면 매장가). 다르면 고치세요.">팩단가(원)
                  <input type="number" min={0} step={100} className={inp} value={cost} onChange={e => setCost(Math.max(0, Number(e.target.value) || 0))} /></label>
              </div>
              <label className="block w-32">소분수<input type="number" min={1} className={inp} value={split} onChange={e => setSplit(Math.max(1, Number(e.target.value) || 1))} /></label>
            </div>
          )}
          {cur && <div className="text-xs">선택: <b>{cur.product_name.slice(0, 40)}</b> · 남은 수량 <b>{cur.qty_left}개</b> · 1개 원가 {num(cur.unit_cost)}원</div>}

          {owner && (
            <div className="grid grid-cols-4 gap-2">
              <label>수량 (+입고 / −출고)
                <input type="number" step={1} className={inp} value={qty} onChange={e => setQty(Math.trunc(Number(e.target.value) || 0))} /></label>
              <label className="col-span-3">사유 (필수)
                <input className={inp} value={why} onChange={e => setWhy(e.target.value)} placeholder="예: 아이스박스 파손 2개 폐기 / 매장 추가구매 5개" /></label>
            </div>
          )}
          {cur && qty < 0 && -qty > cur.qty_left && <div className="text-xs text-red-700">남은 재고 {cur.qty_left}개보다 많이 뺄 수 없습니다.</div>}
          {!cur && qty < 0 && <div className="text-xs text-amber-700">새 상품은 뺄 재고가 없습니다 — 위 목록에서 상품을 고르세요.</div>}

          {qty > 0 && (
            <div className="space-y-1">
              <div>입고 종류</div>
              {KINDS.map(([k, l, h]) => (
                <label key={k} className="flex items-start gap-2">
                  <input type="radio" className="mt-1" checked={kind === k} onChange={() => setKind(k)} />
                  <span>{l}<span className="block text-xs text-gray-500">{h}</span></span>
                </label>
              ))}
            </div>
          )}

          {owner && qty !== 0 && thePno && (
            <div className="text-sm bg-blue-50 rounded p-2">
              <b>{ownerName}</b> · {thePno} {theName.slice(0, 24)} 재고를 <b>{qty > 0 ? '+' : ''}{qty}개</b> 조정합니다.
            </div>
          )}
          <button onClick={go} disabled={busy || !can} className="w-full py-2 rounded-lg bg-blue-600 text-white font-bold disabled:opacity-40">
            {busy ? '적용 중…' : '🛠 조정 적용'}
          </button>
        </div>
      )}
    </div>
  );
}
