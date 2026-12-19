'use client';
/**
 * 📋 일별 정산·청구 — 정산리스트 · 품목 내역 · 청구 · 예치금 차감 · 입금완료 · 입금 취소.
 *
 * 화면 전체를 다시 그리지 않는다. 체크·금액 입력은 이 표 안에서만 바뀌고,
 * 버튼을 눌렀을 때만 서버에 저장한 뒤 이 날짜 표를 다시 받아 온다.
 */
import { useCallback, useEffect, useMemo, useState } from 'react';
import clsx from 'clsx';
import { ChevronDown, ChevronRight, RefreshCw } from 'lucide-react';
import { billing, DayCredit, DayResp, DayRow, ItemsResp } from '@/lib/client/billing';
import ItemEditor, { ReceiptOriginalView } from './ItemEditor';
import { num } from '@/lib/fmt';
import InvoiceMoney from './InvoiceMoney';

const ST_LABEL: Record<string, string> = { draft: '정산완료(청구 전)', billed: '청구됨', paid: '입금완료' };
const ST_CLS: Record<string, string> = {
  draft: 'bg-gray-100 text-gray-700', billed: 'bg-yellow-100 text-yellow-800', paid: 'bg-green-100 text-green-800',
};

function yesterday(): string {
  const d = new Date(); d.setDate(d.getDate() - 1);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}

export default function DayTab({ initialDay, onDayChange }: { initialDay?: string; onDayChange?: (d: string) => void }) {
  const [day, setDayRaw] = useState(initialDay || yesterday());
  const setDay = (d: string) => { setDayRaw(d); onDayChange?.(d); };
  const [data, setData] = useState<DayResp | null>(null);
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState('');
  const [msg, setMsg] = useState('');
  const [busy, setBusy] = useState(false);
  const [sel, setSel] = useState<Set<string>>(new Set());
  const [payAmt, setPayAmt] = useState<Record<string, number>>({});
  const [open, setOpen] = useState<string>('');
  const [items, setItems] = useState<Record<string, ItemsResp>>({});

  const load = useCallback(async (d: string) => {
    setLoading(true); setErr('');
    try {
      const r = await billing.day(d);
      setData(r); setSel(new Set()); setPayAmt({}); setItems({}); setOpen('');
    } catch (e: any) { setErr(e.message || String(e)); setData(null); }
    finally { setLoading(false); }
  }, []);

  useEffect(() => { load(day); }, [day, load]);

  const rows = data?.rows || [];
  const picked = rows.filter(r => sel.has(r.username));
  const toBill = picked.filter(r => r.status === 'draft' && r.total_amount > 0);
  const toDeduct = picked.filter(r => r.status !== 'paid' && r.total_amount > 0 && !r.deducted);
  const toPay = picked.filter(r => r.status === 'billed');
  const short = toDeduct.filter(r => r.balance < r.total_amount);
  const sum = (xs: DayRow[], f: (r: DayRow) => number = r => r.total_amount) => xs.reduce((a, r) => a + f(r), 0);

  const toggle = (u: string) => setSel(s => { const n = new Set(s); n.has(u) ? n.delete(u) : n.add(u); return n; });
  const toggleAll = () => setSel(s => s.size === rows.length ? new Set() : new Set(rows.map(r => r.username)));

  const openItems = async (u: string) => {
    if (open === u) { setOpen(''); return; }
    setOpen(u);
    if (!items[u]) {
      try { const r = await billing.items(day, u); setItems(m => ({ ...m, [u]: r })); }
      catch (e: any) { setErr(e.message || String(e)); }
    }
  };

  const reloadUser = async (u: string, m: string) => {
    setMsg(`✅ ${m}`);
    await load(day);
    try { const r = await billing.items(day, u); setItems({ [u]: r }); setOpen(u); }
    catch (e: any) { setErr(e.message || String(e)); }
  };

  const run = async (label: string, confirmText: string, fn: () => Promise<string>) => {
    if (!window.confirm(confirmText)) return;
    setBusy(true); setErr(''); setMsg('');
    try { const m = await fn(); setMsg(`✅ ${label} — ${m}`); await load(day); }
    catch (e: any) { setErr(`${label} 실패: ${e.message || e}`); }
    finally { setBusy(false); }
  };

  const doBill = () => run('청구', `${toBill.length}명에게 ${num(sum(toBill))}원을 청구합니다.`,
    async () => { const r = await billing.bill(day, toBill.map(x => x.username)); return `${r.billed}명 · ${num(r.amount)}원`; });
  const doDeduct = () => run('예치금 차감',
    `${toDeduct.length}명 예치금에서 ${num(sum(toDeduct))}원을 차감하고 입금완료로 처리합니다.`
      + (short.length ? `\n\n⚠️ 잔액이 모자란 ${short.length}명은 마이너스가 됩니다.` : ''),
    async () => { const r = await billing.deduct(day, toDeduct.map(x => x.username)); return `${r.deducted.length}명 · ${num(r.amount)}원`; });
  const doPaid = () => run('입금완료',
    `${toPay.length}명 입금완료 처리합니다 (입금액 합계 ${num(sum(toPay, r => payAmt[r.username] ?? r.total_amount))}원).`,
    async () => {
      const r = await billing.paid(day, toPay.map(x => ({ username: x.username, paid_amount: payAmt[x.username] ?? x.total_amount })));
      return `${r.paid}명`;
    });
  const doUnpay = (r: DayRow) => run('입금완료 취소',
    `${r.name} 입금완료를 취소하고 '청구됨'으로 되돌립니다.`
      + (r.pay_method === 'deposit' ? `\n💳 예치금으로 결제한 건이라 ${num(r.deducted)}원이 예치금으로 돌아갑니다.` : ''),
    async () => {
      const x = await billing.unpay(day, r.username);
      return x.deposit_refunded ? `예치금 반환(잔액 ${num(x.deposit_refunded.balance)}원)` : '청구됨으로 되돌림';
    });

  const s = data?.summary;
  return (
    <div className="space-y-4">
      {/* 날짜 */}
      <div className="flex flex-wrap items-center gap-2">
        <input type="date" value={day} onChange={e => e.target.value && setDay(e.target.value)}
          className="border rounded-lg px-3 py-2 text-sm bg-white" />
        <button onClick={() => load(day)} className="p-2 border rounded-lg bg-white" title="새로고침">
          <RefreshCw size={16} className={clsx(loading && 'animate-spin')} />
        </button>
        {data?.recent?.slice(0, 7).map(r => (
          <button key={r.date} onClick={() => setDay(r.date)}
            className={clsx('text-xs px-2 py-1 rounded-full border',
              r.date === day ? 'bg-primary text-white border-primary' : 'bg-white text-gray-600')}>
            {r.date.slice(5)} · {r.users}명 {num(r.total)}원
          </button>
        ))}
      </div>

      {err && <div className="bg-red-50 text-red-700 p-3 rounded-lg text-sm whitespace-pre-wrap">❌ {err}</div>}
      {msg && <div className="bg-green-50 text-green-800 p-3 rounded-lg text-sm">{msg}</div>}

      {s && (
        <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
          <Kpi label="총 청구액" value={s.total} sub={`${s.users}명`} />
          <Kpi label="청구 전" value={s.draft} sub={`${s.draft_n}명`} />
          <Kpi label="청구·미입금" value={s.billed} sub={`${s.billed_n}명`} warn={s.billed_n > 0} />
          <Kpi label="입금완료" value={s.paid} sub={`${s.paid_n}명 · 예치금 ${s.deposit_n}명`} ok />
        </div>
      )}

      {data && <DayCredits day={day} />}

      {!loading && data && rows.length === 0 && (
        <div className="bg-white rounded-xl p-6 text-center text-sm text-gray-500 border">
          {day} 정산 내역이 없습니다. 영수증 정산에서 그날 영수증을 매칭해 정산하세요.
        </div>
      )}

      {rows.length > 0 && (
        <div className="bg-white rounded-xl border overflow-x-auto">
          <table className="w-full text-sm">
            <thead className="bg-gray-50 text-gray-600 text-xs">
              <tr>
                <th className="p-2 w-8"><input type="checkbox" checked={sel.size === rows.length} onChange={toggleAll} /></th>
                <th className="p-2 text-left">판매자</th>
                <th className="p-2 text-left">상태</th>
                <th className="p-2 text-right">품목</th>
                <th className="p-2 text-right">청구액</th>
                <th className="p-2 text-left">결제</th>
                <th className="p-2 text-right">입금액</th>
                <th className="p-2 text-right">예치금 잔액</th>
                <th className="p-2 text-left hidden md:table-cell">청구·입금 일시</th>
                <th className="p-2"></th>
              </tr>
            </thead>
            <tbody>
              {rows.map(r => (
                <RowFrag key={r.username} r={r} checked={sel.has(r.username)} onCheck={() => toggle(r.username)}
                  open={open === r.username} onOpen={() => openItems(r.username)} items={items[r.username]}
                  payAmt={payAmt[r.username]} onPayAmt={v => setPayAmt(m => ({ ...m, [r.username]: v }))}
                  showPayInput={sel.has(r.username) && r.status === 'billed'}
                  onUnpay={() => doUnpay(r)} busy={busy} day={day}
                  onEdited={m => reloadUser(r.username, m)} />
              ))}
            </tbody>
          </table>
        </div>
      )}

      {rows.length > 0 && (
        <div className="bg-white rounded-xl border p-3 space-y-2 sticky bottom-2 shadow-md">
          <div className="text-xs text-gray-500">
            선택 {picked.length}명 — 판매자를 체크한 뒤 할 일을 누르세요. 청구액은 <b>물건값만</b>입니다(택배·포장비 별도).
          </div>
          {short.length > 0 && (
            <div className="text-xs text-red-600">
              ⚠️ 예치금이 모자란 판매자: {short.map(r => `${r.name} ${num(r.total_amount - r.balance)}원 부족`).join(' · ')}
            </div>
          )}
          <div className="flex flex-wrap gap-2">
            <Btn disabled={busy || !toBill.length} onClick={doBill} primary>
              📨 청구 {toBill.length}명 ({num(sum(toBill))}원)
            </Btn>
            <Btn disabled={busy || !toDeduct.length} onClick={doDeduct}>
              💳 예치금 차감 {toDeduct.length}명 ({num(sum(toDeduct))}원)
            </Btn>
            <Btn disabled={busy || !toPay.length} onClick={doPaid}>
              💰 입금완료 {toPay.length}명
            </Btn>
          </div>
        </div>
      )}

      {rows.some(r => r.status === 'draft') && (
        <ResetDrafts day={day} names={rows.filter(r => r.status === 'draft').map(r => r.name)}
          kept={rows.filter(r => r.status !== 'draft').map(r => r.name)} onDone={m => { setMsg(`✅ ${m}`); load(day); }} />
      )}
    </div>
  );
}

/** 📦 그날 남의 재고(빌려 출고 포함)를 쓴 주문 → 보유자 적립. 청구액과 적립액이 다르면 펼쳐 보인다. */
function DayCredits({ day }: { day: string }) {
  const [rows, setRows] = useState<DayCredit[] | null>(null);
  const [open, setOpen] = useState(false);
  useEffect(() => {
    setRows(null);
    billing.dayCredits(day).then(r => { setRows(r.rows); setOpen(r.rows.some(x => x.net !== x.billed)); }).catch(() => setRows([]));
  }, [day]);
  if (!rows || !rows.length) return null;
  const bad = rows.filter(x => x.net !== x.billed);
  const by: Record<string, number> = {};
  rows.forEach(x => { by[x.owner_name] = (by[x.owner_name] || 0) + x.net; });
  return (
    <div className={clsx('bg-white rounded-xl border p-3 text-sm', bad.length && 'border-amber-400')}>
      <button onClick={() => setOpen(!open)} className="w-full text-left flex items-center gap-1">
        {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
        📦 재고 보유자 적립 ({rows.length}건) — {Object.entries(by).map(([n, v]) => `${n} ${num(v)}원`).join(' · ')}
        {bad.length > 0 && <span className="text-amber-700"> · ⚠️ 확인 {bad.length}건</span>}
      </button>
      {open && (
        <div className="mt-2 overflow-x-auto">
          <table className="w-full text-xs">
            <thead className="bg-gray-50 text-gray-600"><tr>
              <th className="p-1 text-left">확인</th><th className="p-1 text-left">재고 보유자</th><th className="p-1 text-left">판매자</th>
              <th className="p-1 text-left">품목</th><th className="p-1 text-right">수량</th><th className="p-1 text-right">청구액</th>
              <th className="p-1 text-right">적립액</th><th className="p-1 text-left">주문번호</th>
            </tr></thead>
            <tbody>
              {rows.map(x => (
                <tr key={x.owner + x.order_no} className={clsx('border-t', x.net !== x.billed && 'bg-amber-50')}>
                  <td className="p-1 whitespace-nowrap">{x.net === x.billed ? '✅' : x.net <= 0 ? '⚠️ 적립 없음' : '⚠️ 금액 다름'}</td>
                  <td className="p-1">{x.owner_name}</td><td className="p-1">{x.seller_name}</td>
                  <td className="p-1">{x.product}</td><td className="p-1 text-right">{x.qty}</td>
                  <td className="p-1 text-right">{num(x.billed)}</td><td className="p-1 text-right font-medium">{num(x.net)}</td>
                  <td className="p-1 text-gray-500">{x.order_no}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {bad.length > 0 && (
            <div className="text-xs text-amber-700 mt-1">⚠️ 줄은 💳 예치금 탭 › 그 보유자 › 🛠 재고 판매 적립 바로잡기에서 맞춥니다.</div>
          )}
        </div>
      )}
    </div>
  );
}

/** 🗑 청구 전 초기화 — 청구 전(draft)만 지운다. 청구됨·입금완료는 남는다. */
function ResetDrafts({ day, names, kept, onDone }: { day: string; names: string[]; kept: string[]; onDone: (m: string) => void }) {
  const [open, setOpen] = useState(false);
  const [ok, setOk] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState('');
  const go = async () => {
    setBusy(true); setErr('');
    try { const r = await billing.resetDrafts(day); setOk(false); setOpen(false); onDone(`청구 전 정산 ${r.deleted}줄을 지웠습니다. 영수증 정산에서 다시 정산하세요.`); }
    catch (e: any) { setErr(e.message || String(e)); } finally { setBusy(false); }
  };
  return (
    <div className="bg-white rounded-xl border p-3 text-sm">
      <button onClick={() => setOpen(!open)} className="text-left flex items-center gap-1 text-gray-600">
        {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />} 🗑 청구 전 초기화 (이 날 정산을 처음부터 다시 할 때)
      </button>
      {open && (
        <div className="mt-2 space-y-2 text-xs">
          <div>지울 것 — 청구 전 {names.length}명: {names.join(', ')}</div>
          {kept.length > 0 && <div className="text-gray-500">남는 것 — 청구됨·입금완료 {kept.length}명: {kept.join(', ')}</div>}
          <label className="flex items-center gap-1"><input type="checkbox" checked={ok} onChange={e => setOk(e.target.checked)} />
            {day} 청구 전 정산을 지우는 것을 확인했습니다</label>
          <button disabled={!ok || busy} onClick={go} className="px-3 py-1.5 rounded border border-red-300 text-red-700 bg-white disabled:opacity-40">🗑 지우기</button>
          {err && <div className="text-red-600">❌ {err}</div>}
        </div>
      )}
    </div>
  );
}

function RowFrag(p: {
  r: DayRow; checked: boolean; onCheck: () => void; open: boolean; onOpen: () => void;
  items?: ItemsResp; payAmt?: number; onPayAmt: (v: number) => void; showPayInput: boolean;
  onUnpay: () => void; busy: boolean; day: string; onEdited: (m: string) => void;
}) {
  const { r } = p;
  return (
    <>
      <tr className={clsx('border-t', p.checked && 'bg-blue-50')}>
        <td className="p-2 text-center"><input type="checkbox" checked={p.checked} onChange={p.onCheck} /></td>
        <td className="p-2 font-medium whitespace-nowrap">{r.name}</td>
        <td className="p-2"><span className={clsx('text-[11px] px-2 py-0.5 rounded-full whitespace-nowrap', ST_CLS[r.status])}>{ST_LABEL[r.status] || r.status}</span></td>
        <td className="p-2 text-right">{r.item_count}</td>
        <td className="p-2 text-right font-semibold whitespace-nowrap">{num(r.total_amount)}</td>
        <td className="p-2 whitespace-nowrap text-xs">{r.pay_method === 'deposit' ? '💳 예치금' : r.pay_method === 'account' ? '🏦 계좌입금' : ''}</td>
        <td className="p-2 text-right whitespace-nowrap">
          {p.showPayInput ? (
            <input type="number" className="w-28 border rounded px-1 py-0.5 text-right"
              value={p.payAmt ?? r.total_amount} min={0}
              onChange={e => p.onPayAmt(Math.max(0, Number(e.target.value) || 0))} title="실입금액 (부분 입금이면 고치세요)" />
          ) : (r.paid_amount ? num(r.paid_amount) : '')}
        </td>
        <td className={clsx('p-2 text-right whitespace-nowrap', r.balance < 0 && 'text-red-600')}>{num(r.balance)}</td>
        <td className="p-2 text-[11px] text-gray-500 hidden md:table-cell whitespace-nowrap">
          {r.billed_at && <>청구 {r.billed_at.slice(5)}<br /></>}{r.paid_at && <>입금 {r.paid_at.slice(5)}</>}
        </td>
        <td className="p-2 whitespace-nowrap text-right">
          {r.status === 'paid' && (
            <button disabled={p.busy} onClick={p.onUnpay} className="text-[11px] text-gray-500 underline mr-2">입금 취소</button>
          )}
          <button onClick={p.onOpen} className="text-blue-600 inline-flex items-center text-xs">
            {p.open ? <ChevronDown size={14} /> : <ChevronRight size={14} />} 내역
          </button>
        </td>
      </tr>
      {p.open && (
        <tr className="border-t bg-gray-50">
          <td colSpan={10} className="p-2">
            {!p.items ? <div className="text-xs text-gray-500 p-2">불러오는 중…</div> : <Items it={p.items} day={p.day} username={r.username} onEdited={p.onEdited} />}
          </td>
        </tr>
      )}
    </>
  );
}

function Items({ it, day, username, onEdited }: { it: ItemsResp; day: string; username: string; onEdited: (m: string) => void }) {
  const [orig, setOrig] = useState(false);
  const nDisc = it.items.filter(x => x.discount_per_pack > 0).length;
  const saved = it.items.reduce((a, x) => a + x.discount_per_pack * x.qty, 0);
  const diff = it.goods_total - it.invoice_total;
  return (
    <div className="space-y-2">
      <ItemEditor day={day} username={username} items={it.items} status={it.status} onDone={onEdited} />
      <div className="text-xs text-gray-600">
        물건값 합계 {num(it.goods_total)}원 = 청구액 {num(it.invoice_total)}원 — 택배비·포장비는 별도 청구합니다.
        {nDisc > 0 && <span className="text-green-700"> · 💰 할인 반영 {nDisc}품목 {num(saved)}원</span>}
      </div>
      {diff !== 0 && (
        <div className="text-xs text-red-600">
          ⚠️ 물건값 합계와 청구액이 {num(Math.abs(diff))}원 다릅니다 — 입금완료 뒤 품목이 바뀌었거나 청구서가 다시 계산되지 않았습니다.
        </div>
      )}
      <InvoiceMoney it={it} />
      <button onClick={() => setOrig(!orig)} className="text-xs text-blue-600 inline-flex items-center">
        {orig ? <ChevronDown size={14} /> : <ChevronRight size={14} />} 🧾 영수증 원본
      </button>
      {orig && <ReceiptOriginalView day={day} username={username} />}
    </div>
  );
}

function Kpi({ label, value, sub, warn, ok }: { label: string; value: number; sub?: string; warn?: boolean; ok?: boolean }) {
  return (
    <div className={clsx('bg-white rounded-xl p-3 border-l-4 shadow-sm',
      warn ? 'border-yellow-400' : ok ? 'border-green-500' : 'border-primary')}>
      <div className="text-xs text-gray-500">{label}</div>
      <div className="text-lg font-bold">{num(value)}원</div>
      {sub && <div className="text-[11px] text-gray-500">{sub}</div>}
    </div>
  );
}

export function Btn({ children, onClick, disabled, primary }: { children: React.ReactNode; onClick: () => void; disabled?: boolean; primary?: boolean }) {
  return (
    <button onClick={onClick} disabled={disabled}
      className={clsx('px-3 py-2 rounded-lg text-sm font-medium border disabled:opacity-40 disabled:cursor-not-allowed',
        primary ? 'bg-primary text-white border-primary' : 'bg-white text-gray-800 hover:bg-gray-50')}>
      {children}
    </button>
  );
}
