'use client';
/**
 * ➕ 입고 — 손으로 재고 넣기 + 잘못 넣은 입고 취소.
 * 규칙은 파이썬 stock_ops(Streamlit 재고 관리와 같은 규칙)가 정한다. 여기서는 입력·확인만.
 *
 * 관리자: 보유자·입고 종류(본인 구매/대신 구매·지금 청구/나갈 때 청구)를 고른다. 모든 입고 취소.
 * 판매자: 본인 앞으로 '본인이 직접 구매(청구 없음)'만. 본인이 직접 넣은 입고만 취소.
 */
import { useCallback, useEffect, useMemo, useState } from 'react';
import { stock, StProduct, StLotRow } from '@/lib/client/stock';
import { num } from '@/lib/fmt';

const today = () => {
  const d = new Date(); const z = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${z(d.getMonth() + 1)}-${z(d.getDate())}`;
};
const KIND: [string, 'self' | 'bill' | 'old', string][] = [
  ['본인이 직접 구매 — 청구 없음', 'self', '보유자가 자기 돈으로 산 재고. 본인 주문으로 나갈 때 청구하지 않습니다.'],
  ['관리자가 대신 구매 — 구매비용 지금 청구', 'bill', '입고와 함께 보유자에게 구매비용을 청구합니다(입고일 청구서).'],
  ['나갈 때 청구(예전 방식)', 'old', '입고 때는 청구하지 않고, 판매로 나갈 때 청구합니다.'],
];

function hitLabel(h: StProduct) {
  const p = h.product_no || '번호없음';
  const src = h.paid ? `🧾 최근구매 ${h.receipt_date} ${num(h.paid)}원`
    : h.owner ? `📦 ${h.owner} 제품DB ${num(h.store)}원`
      : h.online ? `🌐 온라인가 ${num(h.store)}원` : `🏷 가격DB ${num(h.store)}원`;
  return `${p} · ${h.name.slice(0, 40)} · ${src}`;
}

export default function IntakeTab({ admin, onDone }: { admin: boolean; onDone?: () => void }) {
  return (
    <div className="space-y-4">
      <IntakeForm admin={admin} onDone={onDone} />
      <UndoPanel admin={admin} />
    </div>
  );
}

// ── ➕ 입고 ────────────────────────────────────────────────
function IntakeForm({ admin, onDone }: { admin: boolean; onDone?: () => void }) {
  const [q, setQ] = useState('');
  const [hits, setHits] = useState<StProduct[] | null>(null);
  const [searching, setSearching] = useState(false);
  const [sel, setSel] = useState<StProduct | null>(null);
  const [users, setUsers] = useState<{ username: string; name: string }[]>([]);
  const [ownerQ, setOwnerQ] = useState('');
  const [owner, setOwner] = useState('');
  const [name, setName] = useState('');
  const [pno, setPno] = useState('');
  const [cost, setCost] = useState(0);
  const [lp, setLp] = useState(0);
  const [packs, setPacks] = useState(1);
  const [split, setSplit] = useState(1);
  const [date, setDate] = useState(today());
  const [kind, setKind] = useState<'self' | 'bill' | 'old'>('self');
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState('');
  const [msg, setMsg] = useState('');

  useEffect(() => { if (admin) stock.users().then(r => setUsers(r.rows)).catch(() => {}); }, [admin]);

  const find = async () => {
    if (!q.trim()) return;
    setSearching(true); setErr('');
    try { const r = await stock.products(q.trim()); setHits(r.rows); if (r.rows.length) pick(r.rows[0]); }
    catch (e: any) { setErr(e.message || String(e)); } finally { setSearching(false); }
  };
  const pick = (h: StProduct | null) => {
    setSel(h);
    if (!h) return;
    const price = Number(h.paid || h.store || 0);
    setName(h.name || ''); setPno(h.product_no || '');
    setCost(price); setLp(Number(h.list || price));
  };

  const ownerHits = useMemo(() => {
    const k = ownerQ.trim().toLowerCase();
    if (!k) return [];
    return users.filter(u => u.name.toLowerCase().includes(k) || u.username.toLowerCase().includes(k)).slice(0, 8);
  }, [ownerQ, users]);
  const ownerName = users.find(u => u.username === owner)?.name || owner;

  const units = packs * split;
  const submit = async () => {
    setErr(''); setMsg('');
    if (!name.trim() || !pno.trim() || (admin && !owner)) { setErr('상품명·상품번호' + (admin ? '·보유자를' : '를') + ' 채우세요.'); return; }
    if (!admin && cost <= 0) { setErr('구입가(1팩)를 넣으세요 — 다른 판매자가 빌려 쓸 때 이 값으로 정산됩니다.'); return; }
    setBusy(true);
    try {
      const r = await stock.lotAdd({ name: name.trim(), pno: pno.trim(), owner: admin ? owner : '', cost, list_price: lp || cost, packs, split, date, kind: admin ? kind : 'self' });
      setMsg(`✅ 입고 완료 — ${name.trim().slice(0, 30)} ${packs}팩(${r.units}개) → ${admin ? ownerName : '내 재고'}`
        + (r.billed ? ` · 💳 구매비용 ${num(r.billed)}원 청구` : '')
        + (r.bill_error ? ` · ⚠️ 구매비용 청구 실패: ${r.bill_error}` : ''));
      setQ(''); setHits(null); setSel(null); setName(''); setPno(''); setCost(0); setLp(0); setPacks(1); setSplit(1);
      onDone?.();
    } catch (e: any) { setErr(e.message || String(e)); } finally { setBusy(false); }
  };

  const inp = 'border rounded px-2 py-1.5 text-sm w-full';
  return (
    <div className="bg-white rounded-xl border p-3 space-y-3 text-sm">
      <div>
        <div className="font-bold">{admin ? '➕ 수동 재고 입고' : '➕ 내 재고 직접 입고'}</div>
        <div className="text-xs text-gray-500 mt-0.5">
          {admin ? '대량구매 추천건 없이 산 물건·예전 재고·남에게 받은 물건을 보유자 앞으로 넣습니다. 입고일부터 반품 기한이 계산됩니다.'
            : '내가 직접 사 둔 물건을 내 재고로 넣습니다. 청구는 없습니다. 내 주문으로 발송하면 자동으로 빠지고, 다른 판매자가 빌려 쓰면 관리자 확인 뒤 내 예치금으로 적립됩니다.'}
        </div>
      </div>
      {err && <div className="bg-red-50 text-red-700 p-2 rounded">❌ {err}</div>}
      {msg && <div className="bg-green-50 text-green-800 p-2 rounded">{msg}</div>}

      <div className="flex gap-2">
        <input className={inp} value={q} onChange={e => setQ(e.target.value)} onKeyDown={e => { if (e.key === 'Enter') find(); }}
          placeholder="🔍 상품명·상품번호로 찾기 — 예: 팬틴 / 854362" />
        <button onClick={find} disabled={searching || !q.trim()} className="px-3 rounded bg-gray-800 text-white disabled:opacity-40 shrink-0">찾기</button>
      </div>
      {hits && !hits.length && <div className="text-xs text-gray-500">공용 DB·영수증 구매이력에서 찾지 못했습니다 — 더 짧게 넣거나 아래에 직접 입력하세요.</div>}
      {hits && hits.length > 0 && (
        <select className={inp} value={sel ? hits.indexOf(sel) : -1} onChange={e => pick(Number(e.target.value) < 0 ? null : hits[Number(e.target.value)])}>
          <option value={-1}>(직접 입력)</option>
          {hits.map((h, i) => <option key={i} value={i}>{hitLabel(h)}</option>)}
        </select>
      )}
      {sel?.pno_from && <div className="text-xs text-blue-700">🔎 번호를 {sel.pno_guess ? '비슷한' : '같은'} 상품에서 찾아 넣었습니다 — {sel.pno_from}. 영수증·라벨 번호와 다르면 고쳐 주세요.</div>}
      {sel && !sel.product_no && <div className="text-xs text-amber-700">⚠️ 이 상품은 코스트코 상품번호 없이 저장돼 있습니다 — 영수증(또는 상품 라벨)의 번호를 직접 넣어 주세요.</div>}

      <div className="grid grid-cols-3 gap-2">
        <label className="col-span-2">상품명<input className={inp} value={name} onChange={e => setName(e.target.value)} /></label>
        <label>코스트코 상품번호<input className={inp} value={pno} onChange={e => setPno(e.target.value)} /></label>
      </div>

      {admin && (
        <div className="relative">
          <label>보유자 (구매자)
            <input className={inp} value={owner ? `${ownerName} (${owner})` : ownerQ}
              onChange={e => { setOwner(''); setOwnerQ(e.target.value); }} placeholder="이름 입력 — 예: 김미진" />
          </label>
          {!owner && ownerHits.length > 0 && (
            <div className="absolute z-10 bg-white border rounded shadow w-full mt-1">
              {ownerHits.map(u => (
                <button key={u.username} onClick={() => { setOwner(u.username); setOwnerQ(''); }}
                  className="block w-full text-left px-2 py-1.5 hover:bg-gray-100">{u.name} <span className="text-gray-400">({u.username})</span></button>
              ))}
            </div>
          )}
        </div>
      )}

      <div className="grid grid-cols-2 md:grid-cols-4 gap-2">
        <label title="상품을 고르면 최근 결제가(없으면 매장가)가 들어갑니다. 실제 결제가로 고치세요.">구입가(1팩)
          <input type="number" min={0} step={100} className={inp} value={cost} onChange={e => setCost(Math.max(0, Number(e.target.value) || 0))} /></label>
        <label title="할인 전 금액. 0이면 구입가와 같게 봅니다.">정가(1팩)
          <input type="number" min={0} step={100} className={inp} value={lp} onChange={e => setLp(Math.max(0, Number(e.target.value) || 0))} /></label>
        <label title="코스트코에서 산 개수 — 매장에서 파는 한 덩어리(박스·묶음)를 1팩으로 셉니다.">수량(팩)
          <input type="number" min={1} step={1} className={inp} value={packs} onChange={e => setPacks(Math.max(1, Number(e.target.value) || 1))} /></label>
        <label title="1팩을 몇 개로 나눠 파는지. 통째로 팔면 1.">소분수
          <input type="number" min={1} step={1} className={inp} value={split} onChange={e => setSplit(Math.max(1, Number(e.target.value) || 1))} /></label>
      </div>
      <div className="text-xs text-gray-600 bg-gray-50 rounded p-2">
        📦 재고로 들어가는 수량: <b>{packs}팩 × {split} = {units}개</b>
        {split > 1 && cost > 0 && <> · 1개 원가 {num(Math.floor(cost / split))}원</>} — 주문 1건(1개)이 나갈 때마다 1개씩 줄어듭니다.
      </div>
      <label className="block w-44">입고일<input type="date" className={inp} value={date} onChange={e => setDate(e.target.value)} /></label>

      {admin && (
        <div className="space-y-1">
          <div>입고 종류</div>
          {KIND.map(([l, k, h]) => (
            <label key={k} className="flex items-start gap-2" title={h}>
              <input type="radio" className="mt-1" checked={kind === k} onChange={() => setKind(k)} />
              <span>{l}<span className="block text-xs text-gray-500">{h}</span></span>
            </label>
          ))}
        </div>
      )}

      <button onClick={submit} disabled={busy} className="w-full py-2 rounded-lg bg-blue-600 text-white font-bold disabled:opacity-40">
        {busy ? '입고 중…' : `입고 — ${units}개`}
      </button>
    </div>
  );
}

// ── ↩️ 입고 취소 ───────────────────────────────────────────
function UndoPanel({ admin }: { admin: boolean }) {
  const [open, setOpen] = useState(!admin);
  const [rows, setRows] = useState<StLotRow[] | null>(null);
  const [dates, setDates] = useState<string[]>([]);
  const [date, setDate] = useState('');
  const [pick, setPick] = useState<Set<number>>(new Set());
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState('');
  const [msg, setMsg] = useState('');

  const load = useCallback(() => {
    setErr('');
    stock.lots('', admin ? date : '').then(r => {
      setRows(r.rows); if (r.dates.length) setDates(r.dates);
      if (admin && !date && r.dates.length) setDate(r.dates[0]);
    }).catch(e => setErr(e.message || String(e)));
  }, [admin, date]);
  useEffect(() => { if (open) load(); }, [open, load]);

  const toggle = (id: number) => setPick(p => { const n = new Set(p); n.has(id) ? n.delete(id) : n.add(id); return n; });
  const chosen = (rows || []).filter(r => pick.has(r.id));
  const blocked = chosen.filter(r => !r.can_delete);

  const del = async () => {
    setBusy(true); setErr(''); setMsg('');
    try {
      const r = await stock.lotDelete(chosen.map(x => x.id));
      let t = r.deleted ? `↩️ 입고 ${r.deleted}건을 취소했습니다` + (admin ? ' — 그만큼 배정 대기로 돌아왔습니다.' : '.') : '취소된 입고가 없습니다';
      if (r.unbilled) t += ` 입고 때 넣은 구매비용 청구 ${r.unbilled}건도 지웠습니다.`;
      if (r.kept_paid.length) t += ` ⚠️ 입금완료된 입고 청구 ${r.kept_paid.length}건은 남겨 두었습니다 — 환불·조정이 필요합니다.`;
      if (r.skipped.length) t += ` (건너뜀: ${r.skipped.map(s => `#${s.id} ${s.reason}`).join(' / ')})`;
      setMsg(t); setPick(new Set()); load();
    } catch (e: any) { setErr(e.message || String(e)); } finally { setBusy(false); }
  };
  const setPaid = async (r: StLotRow) => {
    setBusy(true); setErr('');
    try { await stock.lotPaid(r.id, !r.paid); load(); } catch (e: any) { setErr(e.message || String(e)); } finally { setBusy(false); }
  };

  return (
    <div className="bg-white rounded-xl border text-sm">
      <button onClick={() => setOpen(!open)} className="w-full text-left p-3 font-bold">
        {open ? '▾' : '▸'} ↩️ {admin ? '재고 입고 되돌리기 — 잘못 넣은 입고 취소' : '내가 넣은 입고 취소'}
      </button>
      {open && (
        <div className="px-3 pb-3 space-y-2">
          <div className="text-xs text-gray-500">
            이미 판매에 쓰였거나 일부라도 빠진 입고는 지울 수 없습니다 — {admin ? '그런 건은 수량 조정으로 맞추세요.' : '그런 건은 관리자에게 수량 조정을 요청하세요.'}
          </div>
          {admin && (
            <select className="border rounded px-2 py-1" value={date} onChange={e => { setDate(e.target.value); setPick(new Set()); }}>
              {dates.map(d => <option key={d} value={d}>{d}</option>)}
            </select>
          )}
          {err && <div className="bg-red-50 text-red-700 p-2 rounded">❌ {err}</div>}
          {msg && <div className="bg-blue-50 text-blue-800 p-2 rounded">{msg}</div>}
          {!rows && !err && <div className="text-gray-500">불러오는 중…</div>}
          {rows && !rows.length && <div className="text-gray-500">{admin ? '이 날 입고가 없습니다.' : '직접 넣은 입고가 없습니다.'}</div>}
          {rows && rows.length > 0 && (
            <div className="overflow-x-auto">
              <table className="w-full text-xs">
                <thead><tr className="border-b text-gray-500 text-left">
                  <th className="py-1">취소</th><th>입고일</th>{admin && <th>보유자</th>}<th>상품</th><th>출처</th>
                  <th className="text-right">팩</th><th className="text-right">입고/남음</th><th className="text-right">1팩</th>
                  {admin && <th className="text-center">결제됨</th>}<th>상태</th>
                </tr></thead>
                <tbody>
                  {rows.map(r => (
                    <tr key={r.id} className="border-b last:border-0">
                      <td className="py-1"><input type="checkbox" checked={pick.has(r.id)} onChange={() => toggle(r.id)} /></td>
                      <td>{r.received_at}</td>
                      {admin && <td>{r.owner}</td>}
                      <td><span className="text-gray-400">{r.product_no}</span> {r.product_name.slice(0, 30)}</td>
                      <td>{r.source}</td>
                      <td className="text-right">{r.packs}</td>
                      <td className="text-right">{r.qty_in}/{r.qty_left}</td>
                      <td className="text-right">{num(r.pack_cost)}</td>
                      {admin && <td className="text-center">
                        <input type="checkbox" checked={!!r.paid} disabled={busy} onChange={() => setPaid(r)}
                          title="보유자가 이미 구입비를 낸 재고(입고 때 청구했거나 본인이 직접 삼). 본인 주문으로 나갈 때 청구하지 않습니다." />
                      </td>}
                      <td className={r.can_delete ? 'text-green-700' : 'text-gray-400'}>
                        {r.can_delete ? '취소 가능' : r.used ? `판매 사용 ${r.used}건` : '일부 차감됨'}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {chosen.length > 0 && (
            <div className="space-y-1">
              {blocked.length > 0 && <div className="text-xs text-amber-700">⚠️ {blocked.length}건은 이미 판매에 쓰였거나 일부 차감돼 건너뜁니다.</div>}
              <button onClick={del} disabled={busy || chosen.length === blocked.length}
                className="px-3 py-1.5 rounded bg-red-600 text-white disabled:opacity-40">
                ↩️ 선택한 {chosen.length - blocked.length}건 입고 취소
              </button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
