'use client';
/**
 * 📥 고객 반품 (관리자) · ↩️ 내 반품 (판매자) — Streamlit 재고 관리의 같은 탭을 옮겼다.
 * 관리자: 반품입고 등록(판매자 몰라도 전 판매자 주문 검색) → 정리 대기에서 수정·재고로 되돌림·
 *        매장 반품 완료(건별 환불액 = 판매자 예치금 적립)·삭제 → 정리된 건 처리 취소·미적립 적립.
 * 판매자: 창고에 있는 내 반품에 매장 반품 요청/취소, 처리 완료 내역.
 * 청구서는 자동으로 바뀌지 않는다. 규칙은 파이썬 returns_ops / db_customer_return.
 */
import { useCallback, useEffect, useMemo, useState } from 'react';
import clsx from 'clsx';
import { RefreshCw } from 'lucide-react';
import { stock, StReturn, StRetHit, StRetSum } from '@/lib/client/stock';
import { num } from '@/lib/fmt';

const kst = (d = 0) => new Date(Date.now() + 9 * 3600e3 - d * 86400e3).toISOString().slice(0, 10);
const inp = 'border rounded px-2 py-1.5 w-full';
const btn = 'px-3 py-1.5 rounded border text-sm disabled:opacity-50';
const pri = 'px-3 py-1.5 rounded bg-blue-600 text-white text-sm font-bold disabled:opacity-50';
const ageDot = (d: number) => (d >= 30 ? '🔴' : d >= 21 ? '🟠' : '🟢') + ` ${d}일`;

export default function ReturnsTab({ admin }: { admin: boolean }) {
  const [err, setErr] = useState('');
  const [msg, setMsg] = useState('');
  const say = useCallback((m: string) => { setMsg(m); setErr(''); }, []);
  const fail = useCallback((e: any) => { setErr(e?.message || String(e)); setMsg(''); }, []);
  const report = useCallback((head: string, errors: string[]) => {
    if (errors.length) { setErr(errors.slice(0, 4).join(' / ')); setMsg(head); } else say(head);
  }, [say]);
  return (
    <div className="space-y-3 text-sm">
      {err && <div className="bg-red-50 text-red-700 p-2 rounded">❌ {err}</div>}
      {msg && <div className="bg-green-50 text-green-800 p-2 rounded">{msg}</div>}
      {admin ? <Admin say={say} fail={fail} report={report} /> : <Mine say={say} fail={fail} />}
    </div>
  );
}

type Cb = { say: (m: string) => void; fail: (e: any) => void; report: (h: string, e: string[]) => void };

// ── 관리자 ──────────────────────────────────────────────────
function Admin({ say, fail, report }: Cb) {
  const [view, setView] = useState('received');
  const [data, setData] = useState<{ rows: StReturn[]; summary: Record<string, StRetSum>; reasons: string[]; names: Record<string, string>; sellers: string[] } | null>(null);
  const load = useCallback(() => {
    stock.returns(view).then(r => setData(r)).catch(fail);
  }, [view, fail]);
  useEffect(() => { load(); }, [load]);
  const who = (u: string) => { const n = data?.names[u]; return n && n !== u ? n : u; };
  const sm = data?.summary || {};
  const z = { count: 0, qty: 0, amount: 0 };
  const cards: [string, string][] = [
    ['received', `🧺 정리 대기 ${(sm.received || z).count}건 · ${num((sm.received || z).amount)}원 묶임`],
    ['restocked', `📦 재고로 되돌림 ${(sm.restocked || z).count}건`],
    ['store_returned', `↩️ 매장 반품 완료 ${(sm.store_returned || z).count}건`],
  ];

  return (
    <>
      <div className="bg-white rounded-xl border p-3 space-y-2">
        <div className="flex items-center gap-2">
          <b>📥 고객 반품 입고·정리</b>
          <button onClick={load} className="ml-auto p-1 border rounded"><RefreshCw size={14} /></button>
        </div>
        <div className="text-xs text-gray-500">
          고객에게서 되돌아온 물건을 등록하고 <b>재고로 되돌릴지 매장에 반품할지</b> 정합니다.
          청구서는 자동으로 바뀌지 않고, <b>매장 반품 환불액은 그 주문 판매자의 예치금에 자동 적립</b>됩니다.
        </div>
        <div className="grid grid-cols-1 md:grid-cols-3 gap-2">
          {cards.map(([k, l]) => (
            <button key={k} onClick={() => setView(k)}
              className={clsx('rounded-lg border p-2 text-left', view === k ? 'bg-blue-600 text-white font-bold' : 'bg-gray-50')}>{l}</button>
          ))}
        </div>
      </div>
      {data && <AddForm sellers={data.sellers} who={who} reasons={data.reasons} open={!(sm.received || z).count}
        onDone={() => { say('📥 반품입고 등록 — 아래 정리 대기에서 재고로 되돌리거나 매장 반품으로 넘기세요.'); setView('received'); load(); }} fail={fail} />}
      {!data && <div className="text-gray-500">불러오는 중…</div>}
      {data && view === 'received' && <OpenList rows={data.rows} reasons={data.reasons} sellers={data.sellers} who={who} reload={load} report={report} fail={fail} />}
      {data && view !== 'received' && <DoneList view={view} rows={data.rows} who={who} reload={load} report={report} fail={fail}
        toOpen={() => setView('received')} />}
    </>
  );
}

function AddForm({ sellers, who, reasons, open, onDone, fail }: {
  sellers: string[]; who: (u: string) => string; reasons: string[]; open: boolean; onDone: () => void; fail: (e: any) => void;
}) {
  const [show, setShow] = useState(open);
  const [q, setQ] = useState({ u: '', kw: '', pn: '', dfrom: kst(60), dto: kst() });
  const [hits, setHits] = useState<StRetHit[] | null>(null);
  const [h, setH] = useState<StRetHit | null>(null);
  const [f, setF] = useState({ qty: 1, unit_cost: 0, costco_no: '', returned_at: kst(), reason: '단순변심', memo: '' });
  const [busy, setBusy] = useState(false);

  const search = async () => {
    if (!q.kw.trim() && !q.pn.trim()) return fail('수취인·주문번호·송장번호 또는 상품명을 넣으세요');
    setBusy(true);
    try { const r = await stock.returnOrders(q.u, q.kw, q.pn, q.dfrom, q.dto); setHits(r.rows); setH(null); }
    catch (e) { fail(e); } finally { setBusy(false); }
  };
  const pick = (x: StRetHit) => { setH(x); setF({ qty: x.qty, unit_cost: x.unit_cost, costco_no: x.costco_no, returned_at: kst(), reason: '단순변심', memo: '' }); };
  const byU = useMemo(() => {
    const m: Record<string, number> = {};
    (hits || []).forEach(x => { m[x.username] = (m[x.username] || 0) + 1; });
    return Object.entries(m).sort((a, b) => b[1] - a[1]);
  }, [hits]);
  const add = async () => {
    if (!h) return;
    setBusy(true);
    try {
      await stock.returnAdd({ ...f, username: h.username, order_no: h.order_no, order_date: h.order_date, recipient: h.recipient, product_name: h.product_name, naver_no: h.naver_no });
      setH(null); setHits(null); onDone();
    } catch (e) { fail(e); } finally { setBusy(false); }
  };

  return (
    <section className="bg-white rounded-xl border">
      <button onClick={() => setShow(!show)} className="w-full text-left p-3 font-bold">{show ? '▼' : '▶'} ➕ 반품입고 등록 — 주문을 찾아 넣습니다</button>
      {show && (
        <div className="p-3 pt-0 space-y-2">
          <div className="grid grid-cols-1 md:grid-cols-3 gap-2">
            <label>판매자 (모르면 전체)
              <select className={inp} value={q.u} onChange={e => setQ({ ...q, u: e.target.value })}>
                <option value="">(전체)</option>
                {sellers.map(u => <option key={u} value={u}>{who(u)}</option>)}
              </select>
            </label>
            <label className="md:col-span-2">수취인 · 구매자 · 주문번호 · 송장번호
              <input className={inp} value={q.kw} placeholder="홍길동 / 2026000123456 / 6890-1234-5678"
                onChange={e => setQ({ ...q, kw: e.target.value })} onKeyDown={e => e.key === 'Enter' && search()} />
            </label>
            <label className="md:col-span-1">상품명 (일부·축약어 가능)
              <input className={inp} value={q.pn} placeholder="KS메이플시럽1L" onChange={e => setQ({ ...q, pn: e.target.value })} onKeyDown={e => e.key === 'Enter' && search()} />
            </label>
            <label>주문일 시작<input type="date" className={inp} value={q.dfrom} onChange={e => setQ({ ...q, dfrom: e.target.value })} /></label>
            <label>주문일 끝<input type="date" className={inp} value={q.dto} onChange={e => setQ({ ...q, dto: e.target.value })} /></label>
          </div>
          <button className={btn} disabled={busy} onClick={search}>{busy ? '찾는 중…' : '🔍 주문 찾기'}</button>
          <div className="text-xs text-gray-500">송장번호는 우리가 보낸 발송 송장으로 찾습니다(반품 회수 송장은 번호가 다릅니다). 상품명만 넣어도 어느 판매자 주문인지 찾아 줍니다.</div>
          {hits && !hits.length && <div className="text-orange-700 text-xs">조건에 맞는 주문이 없습니다. 기간을 넓히거나 상품명을 더 짧게 넣어 보세요.</div>}
          {hits && hits.length > 0 && !h && (
            <>
              {!q.u && byU.length > 1 && <div className="text-xs">🔎 여러 판매자에서 찾았습니다 — {byU.map(([u, n]) => `${who(u)} ${n}건`).join(' · ')}</div>}
              <div className="max-h-72 overflow-y-auto border rounded divide-y">
                {hits.map(x => (
                  <button key={x.username + x.order_no} onClick={() => pick(x)} className="block w-full text-left px-2 py-1.5 hover:bg-blue-50">
                    <b>{who(x.username)}</b> · {x.order_date || '-'} · {x.recipient || '-'} · {x.product_name.slice(0, 32)} · {x.qty}개 · <span className="text-gray-500">{x.order_no}</span>
                  </button>
                ))}
              </div>
            </>
          )}
          {h && (
            <div className="border rounded-lg p-2 space-y-2 bg-blue-50/40">
              <div className="flex gap-2 items-center">
                <div>➡️ <b>{who(h.username)}</b> 판매자의 주문 — {h.product_name} · {h.recipient} · {h.order_no}</div>
                <button className="ml-auto text-xs underline" onClick={() => setH(null)}>다시 고르기</button>
              </div>
              {h.prev.length > 0 && <div className="bg-yellow-50 text-yellow-800 rounded p-2 text-xs">⚠️ 이 주문은 이미 반품이 등록돼 있습니다 — {h.prev.map(p => `${p.returned_at} ${p.qty}개 (${p.status})`).join(' · ')}. 나눠 들어온 반품이면 그대로 등록하세요.</div>}
              <div className="grid grid-cols-2 md:grid-cols-4 gap-2">
                <label>반품 수량(개)<input type="number" min={1} max={h.qty} className={inp} value={f.qty} onChange={e => setF({ ...f, qty: Math.min(h.qty, Math.max(1, +e.target.value || 1)) })} /></label>
                <label>반품입고일<input type="date" className={inp} value={f.returned_at} onChange={e => setF({ ...f, returned_at: e.target.value })} /></label>
                <label>개당 구입가(원)<input type="number" min={0} className={inp} value={f.unit_cost} onChange={e => setF({ ...f, unit_cost: Math.max(0, +e.target.value || 0) })} /></label>
                <label>코스트코 상품번호<input className={inp} value={f.costco_no} onChange={e => setF({ ...f, costco_no: e.target.value })} /></label>
                <label>반품 사유
                  <select className={inp} value={f.reason} onChange={e => setF({ ...f, reason: e.target.value })}>{reasons.map(r => <option key={r}>{r}</option>)}</select>
                </label>
                <label className="col-span-1 md:col-span-3">메모<input className={inp} value={f.memo} placeholder="예: 박스만 개봉, 재판매 가능" onChange={e => setF({ ...f, memo: e.target.value })} /></label>
              </div>
              <div className="text-xs text-gray-500">
                {h.order_cost <= 0 && h.store_price > 0 && <>ℹ️ 영수증 정산 전이라 구입가가 없어 코스트코 매장가 {num(h.store_price)}원으로 채웠습니다. 실제 결제가와 다르면 고쳐 주세요. </>}
                {h.order_cost <= 0 && !h.store_price && <>⚠️ 구입가가 아직 없고(영수증 정산 전) 매장가도 없습니다. 개당 구입가를 직접 넣어 주세요. </>}
                {h.order_cost > 0 && h.qty > 1 && <>ℹ️ 구입가 {num(h.order_cost)}원 ÷ 주문 {h.qty}개 = 개당 {num(Math.round(h.order_cost / h.qty))}원. </>}
                {!f.costco_no && <>ℹ️ 코스트코 번호가 없으면 재고로 되돌리기는 안 되고 매장 반품 완료만 할 수 있습니다.</>}
              </div>
              <button className={pri + ' w-full'} disabled={busy} onClick={add}>📥 반품입고 등록</button>
            </div>
          )}
        </div>
      )}
    </section>
  );
}

type Edit = { qty?: number; unit_cost?: number; costco_no?: string; reason?: string; refund_amount?: number };

function FillZero({ rows, reload, report, fail }: { rows: StReturn[]; reload: () => void; report: Cb['report']; fail: Cb['fail'] }) {
  const zero = rows.filter(r => !r.unit_cost);
  if (!zero.length) return null;
  const can = zero.filter(r => (r.fill_price || 0) > 0);
  const go = async () => {
    try { const r = await stock.returnFill(can.map(x => x.id)); report(`💲 ${r.ok}건 구입가를 매장가로 채웠습니다`, r.errors); reload(); } catch (e) { fail(e); }
  };
  return (
    <div className="bg-yellow-50 text-yellow-900 rounded p-2 text-xs space-y-1">
      <div>💲 구입가 0원 {zero.length}건 — 영수증 정산 전에 등록돼 구입가가 비었습니다.
        {can.length > 0 && ' ' + can.slice(0, 6).map(r => `#${r.id} ${r.product_name.slice(0, 12)} → 매장가 ${num(r.fill_price || 0)}원`).join(' · ')}
        {zero.length > can.length && ` · 코스트코번호가 없거나 매장가를 못 찾은 건: ${zero.filter(r => !r.fill_price).slice(0, 8).map(r => '#' + r.id).join(' ')} — 직접 입력하세요.`}
      </div>
      {can.length > 0 && <button className={btn + ' bg-white'} onClick={go}>💲 {can.length}건 매장가로 채우기</button>}
    </div>
  );
}

function OpenList({ rows, reasons, sellers, who, reload, report, fail }: {
  rows: StReturn[]; reasons: string[]; sellers: string[]; who: (u: string) => string; reload: () => void; report: Cb['report']; fail: Cb['fail'];
}) {
  const [sel, setSel] = useState<Set<number>>(new Set());
  const [ed, setEd] = useState<Record<number, Edit>>({});
  const [refund, setRefund] = useState<Record<number, number>>({});
  const [sameOwner, setSameOwner] = useState(true);
  const [owner, setOwner] = useState('');
  const [busy, setBusy] = useState(false);
  useEffect(() => { setSel(new Set()); setEd({}); setRefund({}); }, [rows]);
  const selRows = rows.filter(r => sel.has(r.id));
  const nReq = rows.filter(r => r.store_req).length;
  const v = (r: StReturn, k: keyof Edit) => (ed[r.id]?.[k] ?? (r as any)[k]);
  const setV = (r: StReturn, k: keyof Edit, val: any) => setEd(p => ({ ...p, [r.id]: { ...p[r.id], [k]: val } }));
  const changed = Object.entries(ed).filter(([id, e]) => {
    const r = rows.find(x => x.id === +id);
    return r && Object.entries(e).some(([k, val]) => String(val ?? '') !== String((r as any)[k] ?? ''));
  });
  const toggle = (id: number) => setSel(p => { const n = new Set(p); n.has(id) ? n.delete(id) : n.add(id); return n; });
  const run = async (fn: () => Promise<void>) => { setBusy(true); try { await fn(); } catch (e) { fail(e); } finally { setBusy(false); } };

  const save = () => run(async () => {
    const r = await stock.returnUpdate(changed.map(([id, e]) => ({ id: +id, ...e })));
    report(`💾 ${r.ok}건 수정 저장`, r.errors); reload();
  });
  const noCno = selRows.filter(r => !String(r.costco_no || '').trim());
  const reqSel = selRows.filter(r => r.store_req);
  const restock = () => run(async () => {
    if (!confirm(`${selRows.length}건을 ${sameOwner ? '원래 판매자' : who(owner)} 재고로 되돌릴까요?`)) return;
    const r = await stock.returnRestock(selRows.map(x => x.id), sameOwner ? '' : owner);
    report(`📦 ${r.ok}건을 재고로 되돌렸습니다`, r.errors); reload();
  });
  const refundOf = (r: StReturn) => refund[r.id] ?? r.purchase_total;
  const storeGo = () => run(async () => {
    const amounts = Object.fromEntries(selRows.map(r => [r.id, refundOf(r)]));
    if (!confirm(`${selRows.length}건 매장 반품 완료 · 예치금 적립 ${num(Object.values(amounts).reduce((a, b) => a + b, 0))}원 — 진행할까요?`)) return;
    const r = await stock.returnStore(selRows.map(x => x.id), amounts);
    report(`↩️ ${r.ok}건 매장 반품 완료 · 예치금 적립 ${r.credited.length}건 ${num(r.credited.reduce((a, c) => a + c.amount, 0))}원`
      + (r.credited.length ? ' — ' + r.credited.slice(0, 6).map(c => `${who(c.username)} ${num(c.amount)}원`).join(', ') : ''), r.errors);
    reload();
  });
  const del = () => run(async () => {
    if (!confirm(`선택한 ${selRows.length}건을 삭제할까요? (잘못 입력한 것만)`)) return;
    const r = await stock.returnDelete(selRows.map(x => x.id));
    report(`🗑 ${r.deleted}건 삭제` + (r.skipped ? ` · 이미 정리된 ${r.skipped}건은 남았습니다` : ''), []); reload();
  });

  return (
    <section className="bg-white rounded-xl border p-3 space-y-2">
      <b>🧺 정리 대기 {rows.length}건{nReq ? ` · 🙋 매장 반품 요청 ${nReq}건` : ''}</b>
      {!rows.length && <div className="bg-green-50 text-green-800 p-2 rounded">정리할 반품이 없습니다.</div>}
      {rows.length > 0 && (
        <>
          <div className="text-xs text-gray-500">물건이 창고에 있는 상태입니다. 매장 반품 기한(30일)은 원래 구매일부터 흐르므로 오래된 주문일수록 먼저 처리하세요. ✏️ 칸은 바로 고치고 💾 저장을 누르세요.</div>
          <div className="overflow-x-auto">
            <table className="w-full text-xs whitespace-nowrap">
              <thead><tr className="text-gray-500 border-b">
                <th className="p-1"><input type="checkbox" checked={sel.size === rows.length} onChange={e => setSel(e.target.checked ? new Set(rows.map(r => r.id)) : new Set())} /></th>
                <th className="p-1">번호</th><th className="p-1">요청</th><th className="p-1">반품입고일</th><th className="p-1">보관</th><th className="p-1">판매자</th>
                <th className="p-1">수취인</th><th className="p-1 text-left">상품명</th><th className="p-1">수량✏️</th><th className="p-1">구입가(개당)✏️</th>
                <th className="p-1">코스트코번호✏️</th><th className="p-1">사유✏️</th><th className="p-1">주문번호</th>
              </tr></thead>
              <tbody>
                {rows.map(r => (
                  <tr key={r.id} className={clsx('border-b', sel.has(r.id) && 'bg-blue-50')}>
                    <td className="p-1 text-center"><input type="checkbox" checked={sel.has(r.id)} onChange={() => toggle(r.id)} /></td>
                    <td className="p-1 text-center">{r.id}</td>
                    <td className="p-1 text-center">{r.store_req ? '🙋 매장반품' : ''}</td>
                    <td className="p-1 text-center">{r.returned_at}</td>
                    <td className="p-1 text-center">{ageDot(r.age)}</td>
                    <td className="p-1">{who(r.username)}</td>
                    <td className="p-1">{r.recipient}</td>
                    <td className="p-1 max-w-[16rem] truncate" title={r.product_name}>{r.product_name}</td>
                    <td className="p-1"><input type="number" min={1} className="border rounded px-1 w-14" value={v(r, 'qty')} onChange={e => setV(r, 'qty', Math.max(1, +e.target.value || 1))} /></td>
                    <td className="p-1"><input type="number" min={0} step={100} className="border rounded px-1 w-24" value={v(r, 'unit_cost')} onChange={e => setV(r, 'unit_cost', Math.max(0, +e.target.value || 0))} /></td>
                    <td className="p-1"><input className="border rounded px-1 w-24" value={v(r, 'costco_no') || ''} onChange={e => setV(r, 'costco_no', e.target.value.trim())} /></td>
                    <td className="p-1"><select className="border rounded px-1" value={v(r, 'reason')} onChange={e => setV(r, 'reason', e.target.value)}>{reasons.map(x => <option key={x}>{x}</option>)}</select></td>
                    <td className="p-1 text-gray-500">{r.order_no}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {changed.length > 0 && (
            <div className="flex gap-2 items-center bg-blue-50 rounded p-2">
              ✏️ 수정한 건 {changed.length}건
              <button className={pri} disabled={busy} onClick={save}>💾 수정 저장</button>
              <button className={btn} onClick={() => setEd({})}>↩ 수정 취소</button>
            </div>
          )}
          <FillZero rows={rows} reload={reload} report={report} fail={fail} />

          <div className="font-bold pt-1">선택한 {selRows.length}건을 어떻게 정리할까요</div>
          <div className="grid md:grid-cols-2 gap-3">
            <div className="border rounded-lg p-2 space-y-2">
              <label className="flex items-center gap-1"><input type="checkbox" checked={sameOwner} onChange={e => setSameOwner(e.target.checked)} /> 원래 판매자 재고로</label>
              {!sameOwner && (
                <select className={inp} value={owner} onChange={e => setOwner(e.target.value)}>
                  <option value="">되돌릴 대상 고르기</option>
                  {sellers.map(u => <option key={u} value={u}>{who(u)}</option>)}
                </select>
              )}
              {reqSel.length > 0 && <div className="text-xs text-orange-700">⚠️ 사용자가 매장 반품을 요청한 건 {reqSel.map(r => '#' + r.id).join(' ')}이 섞여 있습니다 — 재고로 되돌리면 요청과 다르게 처리됩니다.</div>}
              {noCno.length > 0 && <div className="text-xs text-orange-700">⚠️ 코스트코 번호가 없는 건 {noCno.map(r => '#' + r.id).join(' ')} — 재고로 되돌릴 수 없습니다.</div>}
              <button className={btn + ' w-full'} disabled={busy || !selRows.length || noCno.length > 0 || (!sameOwner && !owner)} onClick={restock}>📦 {selRows.length}건 재고로 되돌림</button>
              <div className="text-xs text-gray-500">상태가 멀쩡해 다시 팔 수 있는 건. 그 사용자 재고로 입고됩니다.</div>
            </div>
            <div className="border rounded-lg p-2 space-y-2">
              {selRows.length > 0 && (
                <>
                  <div className="text-xs text-gray-500">💳 환불액은 그 주문 판매자의 예치금에 자동 적립됩니다. 매장에서 실제로 돌려받은 금액으로 고치세요.</div>
                  {selRows.map(r => (
                    <div key={r.id} className="flex items-center gap-2 text-xs">
                      <span className="flex-1 truncate">#{r.id} {who(r.username)} · {r.product_name.slice(0, 20)} · 구입가 {num(r.purchase_total)}원</span>
                      <input type="number" min={0} step={100} className="border rounded px-1 w-24" value={refundOf(r)} onChange={e => setRefund({ ...refund, [r.id]: Math.max(0, +e.target.value || 0) })} />
                    </div>
                  ))}
                  <div className="text-xs">구입가 합계 <b>{num(selRows.reduce((a, r) => a + r.purchase_total, 0))}원</b> · 환불·적립 합계 <b>{num(selRows.reduce((a, r) => a + refundOf(r), 0))}원</b></div>
                </>
              )}
              <button className={pri + ' w-full'} disabled={busy || !selRows.length} onClick={storeGo}>↩️ {selRows.length}건 매장 반품 완료 + 예치금 적립</button>
            </div>
          </div>
          <button className={btn} disabled={busy || !selRows.length} onClick={del}>🗑 선택한 {selRows.length}건 삭제 (잘못 입력)</button>
        </>
      )}
    </section>
  );
}

function DoneList({ view, rows, who, reload, report, fail, toOpen }: {
  view: string; rows: StReturn[]; who: (u: string) => string; reload: () => void; report: Cb['report']; fail: Cb['fail']; toOpen: () => void;
}) {
  const isStore = view === 'store_returned';
  const [sel, setSel] = useState<Set<number>>(new Set());
  const [ed, setEd] = useState<Record<number, Edit>>({});
  const [busy, setBusy] = useState(false);
  useEffect(() => { setSel(new Set()); setEd({}); }, [rows]);
  const toggle = (id: number) => setSel(p => { const n = new Set(p); n.has(id) ? n.delete(id) : n.add(id); return n; });
  const run = async (fn: () => Promise<void>) => { setBusy(true); try { await fn(); } catch (e) { fail(e); } finally { setBusy(false); } };
  const v = (r: StReturn, k: 'unit_cost' | 'refund_amount') => ed[r.id]?.[k] ?? (r[k] || 0);
  const changed = Object.entries(ed).filter(([id, e]) => {
    const r = rows.find(x => x.id === +id);
    return r && ((e.unit_cost != null && e.unit_cost !== r.unit_cost) || (e.refund_amount != null && e.refund_amount !== (r.refund_amount || 0)));
  });
  const unc = rows.filter(r => r.uncredited);
  const pick = unc.filter(r => sel.has(r.id));

  const save = () => run(async () => { const r = await stock.returnUpdate(changed.map(([id, e]) => ({ id: +id, ...e }))); report(`💾 ${r.ok}건 수정 저장`, r.errors); reload(); });
  const cancel = () => run(async () => {
    const what = isStore ? '적립했던 예치금은 같은 금액을 (−)로 되돌립니다' : '그때 넣은 재고를 같은 보유자 재고에서 다시 뺍니다(이미 팔려 모자라면 취소 안 됨)';
    if (!confirm(`선택한 ${sel.size}건을 정리 대기로 되돌립니다. ${what}. 진행할까요?`)) return;
    const r = await stock.returnCancel([...sel]);
    report(`↩ ${r.ok}건 처리 취소 — 정리 대기로 돌아갔습니다`, r.errors);
    if (r.ok && !r.errors.length) toOpen(); else reload();
  });
  const credit = () => run(async () => {
    if (!confirm(`선택한 ${pick.length}건 ${num(pick.reduce((a, r) => a + (r.refund_amount || 0), 0))}원을 예치금에 적립할까요?`)) return;
    const r = await stock.returnCredit(pick.map(x => x.id));
    report(`💳 ${r.ok}건 ${num(r.amount)}원 적립`, r.errors); reload();
  });

  return (
    <section className="bg-white rounded-xl border p-3 space-y-2">
      <b>{isStore ? '↩️ 매장 반품 완료' : '📦 재고로 되돌림'} {rows.length}건</b>
      {!rows.length && <div className="text-gray-500">해당하는 반품이 없습니다.</div>}
      {rows.length > 0 && (
        <>
          <div className="overflow-x-auto">
            <table className="w-full text-xs whitespace-nowrap">
              <thead><tr className="text-gray-500 border-b">
                <th className="p-1"></th><th className="p-1">번호</th><th className="p-1">반품입고일</th><th className="p-1">판매자</th><th className="p-1">수취인</th>
                <th className="p-1 text-left">상품명</th><th className="p-1">수량</th><th className="p-1">사유</th><th className="p-1">구입가(개당){isStore && '✏️'}</th><th className="p-1">구입가 합계</th>
                {isStore ? <><th className="p-1">환불액✏️</th><th className="p-1">예치금 적립</th></> : <><th className="p-1">재고 대상</th><th className="p-1">코스트코번호</th></>}
                <th className="p-1">처리일시</th><th className="p-1">처리자</th><th className="p-1">주문번호</th>
              </tr></thead>
              <tbody>
                {rows.map(r => (
                  <tr key={r.id} className={clsx('border-b', sel.has(r.id) && 'bg-blue-50')}>
                    <td className="p-1"><input type="checkbox" checked={sel.has(r.id)} onChange={() => toggle(r.id)} /></td>
                    <td className="p-1 text-center">{r.id}</td><td className="p-1">{r.returned_at}</td><td className="p-1">{who(r.username)}</td>
                    <td className="p-1">{r.recipient}</td><td className="p-1 max-w-[16rem] truncate" title={r.product_name}>{r.product_name}</td>
                    <td className="p-1 text-center">{r.qty}</td><td className="p-1">{r.reason}</td>
                    <td className="p-1 text-right">{isStore && !r.credited
                      ? <input type="number" min={0} step={100} className="border rounded px-1 w-24" value={v(r, 'unit_cost')} onChange={e => setEd(p => ({ ...p, [r.id]: { ...p[r.id], unit_cost: Math.max(0, +e.target.value || 0) } }))} />
                      : num(r.unit_cost)}</td>
                    <td className="p-1 text-right">{num(r.purchase_total)}</td>
                    {isStore ? (
                      <>
                        <td className="p-1 text-right">{!r.credited
                          ? <input type="number" min={0} step={100} className="border rounded px-1 w-24" value={v(r, 'refund_amount')} onChange={e => setEd(p => ({ ...p, [r.id]: { ...p[r.id], refund_amount: Math.max(0, +e.target.value || 0) } }))} />
                          : num(r.refund_amount || 0)}</td>
                        <td className="p-1">{r.credited ? `💳 ${num(r.deposit_amount || 0)}원` : (r.refund_amount ? '미적립' : '—')}</td>
                      </>
                    ) : (
                      <><td className="p-1">{who(r.restock_owner) || '—'}</td><td className="p-1">{r.costco_no}</td></>
                    )}
                    <td className="p-1">{r.done_at}</td><td className="p-1">{r.done_by}</td><td className="p-1 text-gray-500">{r.order_no}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {isStore && <div className="text-xs">매장 환불 누계 <b>{num(rows.reduce((a, r) => a + (r.refund_amount || 0), 0))}원</b> · 예치금 적립 누계 <b>{num(rows.filter(r => r.credited).reduce((a, r) => a + (r.deposit_amount || 0), 0))}원</b></div>}
          {changed.length > 0 && (
            <div className="flex gap-2 items-center bg-blue-50 rounded p-2">
              ✏️ 수정한 건 {changed.length}건 (예치금 적립 전인 건만 저장됩니다)
              <button className={pri} disabled={busy} onClick={save}>💾 수정 저장</button>
              <button className={btn} onClick={() => setEd({})}>↩ 수정 취소</button>
            </div>
          )}
          {isStore && <FillZero rows={rows.filter(r => !r.credited)} reload={reload} report={report} fail={fail} />}
          {isStore && unc.length > 0 && (
            <div className="bg-yellow-50 text-yellow-900 rounded p-2 text-xs space-y-1">
              <div>💳 예치금에 아직 적립 안 된 매장 반품 <b>{unc.length}건 · {num(unc.reduce((a, r) => a + (r.refund_amount || 0), 0))}원</b> — 표에서 선택한 뒤 적립하세요. 환불액이 맞는지 먼저 확인하세요.
                예전에 여러 건을 묶어 처리한 경우 합계가 첫 건에만 적혀 있습니다 — 판매자가 섞였으면 건별로 고친 뒤 적립하세요.</div>
              {pick.length > 0 && <div>적립 예정: {pick.map(r => `${who(r.username)} ${r.product_name.slice(0, 16)} ${num(r.refund_amount || 0)}원`).join(' · ')}</div>}
              {changed.length > 0 && <div>⚠️ 저장 안 한 수정이 있습니다 — 💾 수정 저장을 먼저 누르세요.</div>}
              <button className={pri} disabled={busy || !pick.length || changed.length > 0} onClick={credit}>💳 선택한 {pick.length}건 예치금에 적립</button>
            </div>
          )}
          <div className="text-xs text-gray-500">↩ 처리 취소 = 정리 대기로 되돌립니다. {isStore ? "적립했던 예치금은 같은 금액을 (−)로 되돌립니다(예치금 내역에 '적립 취소'로 남음)." : '그때 넣은 재고를 같은 보유자 재고에서 다시 뺍니다 — 이미 팔려 재고가 모자라면 취소되지 않습니다.'}</div>
          <button className={btn} disabled={busy || !sel.size} onClick={cancel}>↩ {sel.size}건 처리 취소</button>
        </>
      )}
    </section>
  );
}

// ── 판매자: ↩️ 내 반품 ───────────────────────────────────────
function Mine({ say, fail }: { say: Cb['say']; fail: Cb['fail'] }) {
  const [rows, setRows] = useState<StReturn[] | null>(null);
  const [labels, setLabels] = useState<Record<string, string>>({});
  const [sel, setSel] = useState<Set<number>>(new Set());
  const [busy, setBusy] = useState(false);
  const load = useCallback(() => { stock.returnsMine().then(r => { setRows(r.rows); setLabels(r.labels); setSel(new Set()); }).catch(fail); }, [fail]);
  useEffect(() => { load(); }, [load]);
  const open = (rows || []).filter(r => r.status === 'received');
  const done = (rows || []).filter(r => r.status !== 'received');
  const toReq = open.filter(r => sel.has(r.id) && !r.store_req);
  const toCancel = open.filter(r => sel.has(r.id) && r.store_req);
  const go = async (ids: number[], on: boolean) => {
    setBusy(true);
    try { const r = await stock.returnRequest(ids, on); say(on ? `🙋 ${r.ok}건 매장 반품을 요청했습니다 — 관리자가 처리합니다.` : `${r.ok}건 요청을 취소했습니다.`); load(); }
    catch (e) { fail(e); } finally { setBusy(false); }
  };
  const toggle = (id: number) => setSel(p => { const n = new Set(p); n.has(id) ? n.delete(id) : n.add(id); return n; });

  return (
    <>
      <section className="bg-white rounded-xl border p-3 space-y-2">
        <div className="flex items-center gap-2"><b>↩️ 내 반품</b><button onClick={load} className="ml-auto p-1 border rounded"><RefreshCw size={14} /></button></div>
        <div className="text-xs text-gray-500">고객이 반품해 <b>관리자에게 돌아온 내 주문</b>입니다. 아직 창고에 있는 건은 <b>매장 반품을 요청</b>할 수 있고, 관리자가 코스트코 매장에 반품합니다.</div>
        {!rows && <div className="text-gray-500">불러오는 중…</div>}
        {rows && (
          <div className="grid grid-cols-3 gap-2 text-center">
            <div className="bg-gray-50 rounded p-2">창고 보관 중<br /><b className="text-lg">{open.length}건</b></div>
            <div className="bg-gray-50 rounded p-2">내 재고로 되돌림<br /><b className="text-lg">{done.filter(r => r.status === 'restocked').length}건</b></div>
            <div className="bg-gray-50 rounded p-2">매장 반품 완료<br /><b className="text-lg">{done.filter(r => r.status === 'store_returned').length}건</b></div>
          </div>
        )}
      </section>
      {rows && (
        <section className="bg-white rounded-xl border p-3 space-y-2">
          <b>📦 창고 보관 중 {open.length}건</b>
          {!open.length && <div className="text-gray-500">창고에 남은 반품이 없습니다.</div>}
          {open.length > 0 && (
            <>
              <div className="text-xs text-gray-500">매장 반품 기한(30일)은 원래 구매일부터 흐릅니다 — 반품할 거라면 빨리 요청하세요. 요청하지 않은 건은 관리자가 상태를 보고 내 재고로 되돌리거나 매장에 반품합니다.</div>
              <div className="overflow-x-auto">
                <table className="w-full text-xs whitespace-nowrap">
                  <thead><tr className="text-gray-500 border-b"><th className="p-1"></th><th className="p-1">상태</th><th className="p-1">반품입고일</th><th className="p-1">주문일</th><th className="p-1">수취인</th><th className="p-1 text-left">상품명</th><th className="p-1">수량</th><th className="p-1">사유</th><th className="p-1">주문번호</th></tr></thead>
                  <tbody>
                    {open.map(r => (
                      <tr key={r.id} className={clsx('border-b', sel.has(r.id) && 'bg-blue-50')}>
                        <td className="p-1"><input type="checkbox" checked={sel.has(r.id)} onChange={() => toggle(r.id)} /></td>
                        <td className="p-1">{r.store_req ? '🙋 매장 반품 요청함' : '📥 입고 확인됨'}</td>
                        <td className="p-1">{r.returned_at}</td><td className="p-1">{r.order_date}</td><td className="p-1">{r.recipient}</td>
                        <td className="p-1 max-w-[16rem] truncate" title={r.product_name}>{r.product_name}</td>
                        <td className="p-1 text-center">{r.qty}</td><td className="p-1">{r.reason}</td><td className="p-1 text-gray-500">{r.order_no}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <div className="flex gap-2">
                <button className={pri} disabled={busy || !toReq.length} onClick={() => go(toReq.map(r => r.id), true)}>🙋 {toReq.length}건 매장 반품 요청</button>
                <button className={btn} disabled={busy || !toCancel.length} onClick={() => go(toCancel.map(r => r.id), false)}>↩ {toCancel.length}건 요청 취소</button>
              </div>
            </>
          )}
        </section>
      )}
      {rows && done.length > 0 && (
        <details className="bg-white rounded-xl border p-3">
          <summary className="font-bold cursor-pointer">📋 처리 완료 {done.length}건</summary>
          <div className="overflow-x-auto mt-2">
            <table className="w-full text-xs whitespace-nowrap">
              <thead><tr className="text-gray-500 border-b"><th className="p-1">처리</th><th className="p-1">처리일</th><th className="p-1">반품입고일</th><th className="p-1">수취인</th><th className="p-1 text-left">상품명</th><th className="p-1">수량</th><th className="p-1">구입가 합계</th><th className="p-1">예치금 적립</th><th className="p-1">사유</th><th className="p-1">주문번호</th></tr></thead>
              <tbody>
                {done.map(r => (
                  <tr key={r.id} className="border-b">
                    <td className="p-1">{labels[r.status] || r.status}</td><td className="p-1">{(r.done_at || '').slice(0, 10)}</td><td className="p-1">{r.returned_at}</td>
                    <td className="p-1">{r.recipient}</td><td className="p-1 max-w-[16rem] truncate" title={r.product_name}>{r.product_name}</td><td className="p-1 text-center">{r.qty}</td>
                    <td className="p-1 text-right">{num(r.purchase_total)}</td><td className="p-1 text-right">{r.deposit_amount != null ? num(r.deposit_amount) : ''}</td>
                    <td className="p-1">{r.reason}</td><td className="p-1 text-gray-500">{r.order_no}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="text-xs text-gray-500 mt-1">'재고로 되돌림'은 📦 내 재고에 수량이 다시 잡힌 건입니다. '매장 반품 완료'는 돌려받은 금액이 💳 예치금에 '매장반품 적립'으로 남습니다.</div>
        </details>
      )}
    </>
  );
}
