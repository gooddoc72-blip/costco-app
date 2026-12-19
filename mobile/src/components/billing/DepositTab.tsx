'use client';
/**
 * 💳 예치금 — 잔액 현황 · 판매자별 내역(그때그때 잔액) · 예치 등록 · 수동 조정 ·
 * 잘못 올린 예치 삭제 · 재고 판매 적립 바로잡기 · 예치금↔청구 대조.
 * 잔액은 파이썬 원장 합계에서만 나온다(여기서 계산하지 않는다).
 */
import { useCallback, useEffect, useState } from 'react';
import clsx from 'clsx';
import { ApiError, billing, CreditOrder, DepHistResp, DepResp, ReconRow } from '@/lib/client/billing';
import { useUrlState } from '@/hooks/useUrlState';
import { num } from '@/lib/fmt';
import { Btn } from './DayTab';

function today(): string {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}
function daysAgo(n: number): string {
  const d = new Date(); d.setDate(d.getDate() - n);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}
const PERIODS: Record<string, () => [string, string]> = {
  '전체 기간': () => ['', ''],
  '최근 30일': () => [daysAgo(29), today()],
  '최근 90일': () => [daysAgo(89), today()],
  '이번 달': () => [today().slice(0, 8) + '01', today()],
};

export default function DepositTab() {
  const [data, setData] = useState<DepResp | null>(null);
  const [err, setErr] = useState('');
  const [msg, setMsg] = useState('');
  const [onlyUsed, setOnlyUsed] = useState(true);
  // 고른 판매자는 주소에 남긴다(새로고침해도 그 사람 내역이 열려 있게)
  const [pick, setPick] = useUrlState('du', '');
  const [again, setAgain] = useState(false);
  const [adj, setAdj] = useState({ username: '', amount: 0, memo: '' });
  const [period, setPeriod] = useState('전체 기간');
  const [hist, setHist] = useState<DepHistResp | null>(null);
  const [form, setForm] = useState({ username: '', amount: 0, tx_date: today(), memo: '' });
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try { setErr(''); setData(await billing.deposits()); } catch (e: any) { setErr(e.message || String(e)); }
  }, []);
  useEffect(() => { load(); }, [load]);

  const loadHist = useCallback(async (u: string, p: string) => {
    if (!u) { setHist(null); return; }
    const [f, t] = PERIODS[p]();
    try { setHist(await billing.depositHistory(u, f, t)); } catch (e: any) { setErr(e.message || String(e)); }
  }, []);
  useEffect(() => { loadHist(pick, period); }, [pick, period, loadHist]);

  const rows = (data?.rows || []).filter(r => !onlyUsed || r.charged || r.spent || r.balance || r.adjusted || r.returned || r.stock_sold);
  const tt = data?.totals || {};
  const neg = (data?.rows || []).filter(r => r.balance < 0);

  const charge = async () => {
    if (!form.username || form.amount <= 0) return;
    const name = data?.rows.find(r => r.username === form.username)?.name || form.username;
    if (!window.confirm(`${name}에게 ${num(form.amount)}원 예치를 등록합니다 (입금일 ${form.tx_date}).`)) return;
    setBusy(true); setErr(''); setMsg('');
    try {
      const r = await billing.charge(form.username, form.amount, form.tx_date, form.memo, again);
      setMsg(`✅ ${name} ${num(form.amount)}원 예치 — 잔액 ${num(r.balance)}원`);
      setForm(f => ({ ...f, amount: 0, memo: '' }));
      setAgain(false);
      await load();
      if (pick === form.username) await loadHist(pick, period);
    } catch (e: any) {
      setErr(e instanceof ApiError && e.status === 409 ? `⚠️ ${e.message}` : `예치 등록 실패: ${e.message || e}`);
    }
    finally { setBusy(false); }
  };

  const doAdjust = async () => {
    if (!adj.username || !adj.amount || !adj.memo.trim()) return;
    const r0 = data?.rows.find(r => r.username === adj.username);
    const name = r0?.name || adj.username;
    if (!window.confirm(`${name} 예치금을 ${adj.amount > 0 ? '+' : '−'}${num(Math.abs(adj.amount))}원 조정합니다.\n`
      + `지금 잔액 ${num(r0?.balance || 0)}원 → ${num((r0?.balance || 0) + adj.amount)}원\n사유: ${adj.memo}`)) return;
    setBusy(true); setErr(''); setMsg('');
    try {
      const r = await billing.adjust(adj.username, adj.amount, adj.memo.trim());
      setMsg(`✅ ${name} 조정 ${num(adj.amount)}원 — 잔액 ${num(r.balance)}원`);
      setAdj({ username: '', amount: 0, memo: '' });
      await load();
      if (pick === adj.username) await loadHist(pick, period);
    } catch (e: any) { setErr(`조정 실패: ${e.message || e}`); }
    finally { setBusy(false); }
  };

  const doDelete = async (id: number, label: string) => {
    if (!window.confirm(`이 내역을 지웁니다 — 되돌릴 수 없습니다.\n${label}`)) return;
    setBusy(true); setErr(''); setMsg('');
    try {
      const r = await billing.deleteEntry(id);
      setMsg(`🗑 ${r.msg} — ${label}`);
      await load();
      await loadHist(pick, period);
    } catch (e: any) { setErr(`삭제 실패: ${e.message || e}`); }
    finally { setBusy(false); }
  };
  const pickRow = data?.rows.find(r => r.username === pick);

  return (
    <div className="space-y-4">
      {err && <div className="bg-red-50 text-red-700 p-3 rounded-lg text-sm">❌ {err}</div>}
      {msg && <div className="bg-green-50 text-green-800 p-3 rounded-lg text-sm">{msg}</div>}

      <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
        <Card label="예치 입금 총액" v={tt.charged || 0} />
        <Card label="구매 차감 누계" v={tt.spent || 0} />
        <Card label="예치금 총잔액" v={tt.net || 0} />
        <Card label="마이너스" v={neg.reduce((a, r) => a + r.balance, 0)} sub={`${neg.length}명`} red={neg.length > 0} />
      </div>
      <div className="text-xs text-gray-600">
        {num(tt.charged || 0)}원 입금 − {num(tt.spent || 0)}원 차감
        {tt.adjusted ? ` ${tt.adjusted > 0 ? '+' : '−'} 관리자 조정 ${num(Math.abs(tt.adjusted))}원` : ''}
        {tt.returned ? ` + 매장반품 적립 ${num(tt.returned)}원` : ''}
        {tt.stock_sold ? ` + 재고 판매 적립 ${num(tt.stock_sold)}원` : ''}
        {` = 잔액 ${num(tt.net || 0)}원`}
        {tt.refunded ? <span className="text-gray-400"> · 되돌린 차감 {num(tt.refunded)}원은 원래 차감과 짝이라 식에 안 들어갑니다</span> : null}
      </div>
      {!!tt.gap && (
        <div className="text-xs bg-yellow-50 text-yellow-800 p-2 rounded">⚠️ 위 식이 {num(tt.gap)}원 어긋납니다 — 원장에 예상하지 못한 종류의 행이 있습니다. 판매자 예치금 내역을 확인하세요.</div>
      )}
      {neg.length > 0 && (
        <div className="text-xs text-red-600">⚠️ 추가 예치가 필요한 판매자: {neg.map(r => `${r.name} ${num(-r.balance)}원`).join(' · ')}</div>
      )}

      <div className="bg-white rounded-xl border overflow-x-auto">
        <div className="flex items-center justify-between p-2 text-xs text-gray-500">
          <span>👆 판매자를 누르면 아래에 그 사람 예치금 내역이 펼쳐집니다.</span>
          <label className="flex items-center gap-1"><input type="checkbox" checked={onlyUsed} onChange={e => setOnlyUsed(e.target.checked)} /> 예치금 쓰는 사람만</label>
        </div>
        <table className="w-full text-sm">
          <thead className="bg-gray-50 text-gray-600 text-xs">
            <tr>
              <th className="p-2 text-left">판매자</th><th className="p-2 text-right">누적 입금</th>
              <th className="p-2 text-right">예치금 차감</th><th className="p-2 text-right hidden md:table-cell">조정</th>
              <th className="p-2 text-right hidden md:table-cell">반품 적립</th>
              <th className="p-2 text-right hidden md:table-cell">재고 판매 적립</th><th className="p-2 text-right">잔액</th>
              <th className="p-2 text-right hidden md:table-cell">청구 합계</th><th className="p-2 text-right hidden md:table-cell">예치금 외 결제</th>
              <th className="p-2 text-left hidden md:table-cell">최근 입금일</th>
            </tr>
          </thead>
          <tbody>
            {rows.map(r => (
              <tr key={r.username} onClick={() => setPick(pick === r.username ? '' : r.username)}
                className={clsx('border-t cursor-pointer hover:bg-gray-50', pick === r.username && 'bg-blue-50')}>
                <td className="p-2 font-medium whitespace-nowrap">{r.name}</td>
                <td className="p-2 text-right">{num(r.charged)}</td>
                <td className="p-2 text-right">{num(r.spent)}</td>
                <td className="p-2 text-right hidden md:table-cell">{num(r.adjusted)}</td>
                <td className="p-2 text-right hidden md:table-cell">{num(r.returned)}</td>
                <td className="p-2 text-right hidden md:table-cell">{num(r.stock_sold)}</td>
                <td className={clsx('p-2 text-right font-semibold', r.balance < 0 && 'text-red-600')}>{num(r.balance)}</td>
                <td className="p-2 text-right hidden md:table-cell">{num(r.billed)}</td>
                <td className="p-2 text-right hidden md:table-cell">{num(r.other_paid)}</td>
                <td className="p-2 hidden md:table-cell text-xs text-gray-500">{r.last_charge}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <div className="p-2">
          <button onClick={() => billing.depositExcel().catch(e => setErr(`엑셀 받기 실패: ${e.message || e}`))}
            className="border rounded px-2 py-1 text-xs bg-white">📥 전체 예치금 내역 엑셀 (판매자별 누적 잔액 포함)</button>
        </div>
        <div className="p-2 text-[11px] text-gray-500">
          잔액 = 누적 입금 − 예치금 차감 (± 조정 + 반품 적립 + 재고 판매 적립). 청구 합계에서 빼는 것이 아닙니다 — 계좌로 받았거나 아직 못 받은 청구는 예치금에서 빠지지 않습니다(예치금 외 결제).
        </div>
      </div>

      {pick && hist && (
        <div className="bg-white rounded-xl border p-3 space-y-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="font-semibold">💳 {hist.name} 예치금 내역 · 현재 잔액 <span className={clsx(hist.balance < 0 && 'text-red-600')}>{num(hist.balance)}원</span></div>
            <div className="flex items-center gap-2">
              <select value={period} onChange={e => setPeriod(e.target.value)} className="border rounded px-2 py-1 text-sm">
                {Object.keys(PERIODS).map(k => <option key={k}>{k}</option>)}
              </select>
              <button onClick={() => { const [f, t] = PERIODS[period](); billing.depositExcel(pick, f, t).catch(e => setErr(`엑셀 받기 실패: ${e.message || e}`)); }}
                className="border rounded px-2 py-1 text-sm bg-white">📥 엑셀</button>
            </div>
          </div>
          <div className="text-xs text-gray-600">
            기간 예치 입금 {num(hist.period.charged)}원 · 구매 차감 {num(hist.period.spent)}원 · 적립·조정 {num(hist.period.adjusted)}원
          </div>
          {hist.rows.length === 0 ? <div className="text-xs text-gray-500">이 기간 움직임이 없습니다.</div> : (
            <div className="overflow-x-auto">
              <table className="w-full text-xs">
                <thead className="bg-gray-50 text-gray-600">
                  <tr><th className="p-1.5 text-left">날짜</th><th className="p-1.5 text-left">구분</th>
                    <th className="p-1.5 text-right">금액</th><th className="p-1.5 text-right">잔액</th>
                    <th className="p-1.5 text-left">정산일</th><th className="p-1.5 text-left">메모</th><th className="p-1.5 text-left hidden md:table-cell">처리자</th><th className="p-1.5"></th></tr>
                </thead>
                <tbody>
                  {hist.rows.map(r => (
                    <tr key={r.id} className="border-t">
                      <td className="p-1.5 whitespace-nowrap">{r.date}</td>
                      <td className="p-1.5 whitespace-nowrap">{r.kind_label}</td>
                      <td className={clsx('p-1.5 text-right', r.amount < 0 ? 'text-red-600' : 'text-green-700')}>{num(r.amount)}</td>
                      <td className="p-1.5 text-right">{num(r.balance)}</td>
                      <td className="p-1.5">{r.settle_date}</td>
                      <td className="p-1.5">{r.memo}</td>
                      <td className="p-1.5 hidden md:table-cell">{r.by}</td>
                      <td className="p-1.5 text-right">
                        {(r.kind === 'charge' || r.kind === 'adjust') && (
                          <button disabled={busy} title="잘못 올린 예치·조정 지우기"
                            onClick={() => doDelete(r.id, `${r.date} · ${hist.name} · ${r.kind_label} ${num(r.amount)}원 · ${r.memo}`)}
                            className="text-gray-400 hover:text-red-600">🗑</button>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
              <div className="text-[11px] text-gray-500 mt-1">최신순 · 잔액 = 그 시점까지 누적 · '차감 취소됨'은 '차감 되돌림'과 짝을 이뤄 상쇄됩니다 · 🗑는 예치·조정 줄만(차감은 일별에서 입금완료 취소).</div>
            </div>
          )}
          {pickRow && <Recon u={pick} row={pickRow} />}
          <CreditFix u={pick} name={hist.name} onDone={async () => { await load(); await loadHist(pick, period); }} />
        </div>
      )}

      <div className="bg-white rounded-xl border p-3 space-y-2">
        <div className="font-semibold">➕ 예치 등록</div>
        <div className="text-xs text-gray-500">판매자가 보낸 돈을 확인하고 올립니다. 입금일은 통장에 찍힌 날로 두세요.</div>
        <div className="grid grid-cols-1 md:grid-cols-4 gap-2">
          <select value={form.username} onChange={e => setForm(f => ({ ...f, username: e.target.value }))} className="border rounded px-2 py-2 text-sm">
            <option value="">판매자 선택</option>
            {(data?.rows || []).slice().sort((a, b) => a.name.localeCompare(b.name, 'ko')).map(r => <option key={r.username} value={r.username}>{r.name}</option>)}
          </select>
          <input type="number" min={0} step={10000} placeholder="예치 금액" value={form.amount || ''}
            onChange={e => setForm(f => ({ ...f, amount: Math.max(0, Number(e.target.value) || 0) }))} className="border rounded px-2 py-2 text-sm" />
          <input type="date" value={form.tx_date} onChange={e => setForm(f => ({ ...f, tx_date: e.target.value }))} className="border rounded px-2 py-2 text-sm" />
          <input placeholder="메모 (은행·입금자명)" value={form.memo} onChange={e => setForm(f => ({ ...f, memo: e.target.value }))} className="border rounded px-2 py-2 text-sm" />
        </div>
        <label className="flex items-center gap-1 text-xs text-gray-600">
          <input type="checkbox" checked={again} onChange={e => setAgain(e.target.checked)} />
          한 번 더 등록 (같은 날 같은 금액이 실제로 두 번 입금된 경우만)
        </label>
        <Btn primary disabled={busy || !form.username || form.amount <= 0} onClick={charge}>➕ 예치 등록</Btn>
      </div>

      <details className="bg-white rounded-xl border p-3">
        <summary className="font-semibold cursor-pointer">🛠 예치금 수동 조정</summary>
        <div className="text-xs text-gray-500 my-2">
          오입금·과입금을 바로잡을 때만 씁니다. 사유는 필수입니다 — 나중에 &apos;왜 이 잔액이 되었나&apos;에 답할 근거가 이 메모뿐입니다.
          구매 차감을 되돌리는 것은 여기가 아니라 <b>일별 › 입금완료 취소</b>입니다.
        </div>
        <div className="grid grid-cols-1 md:grid-cols-3 gap-2">
          <select value={adj.username} onChange={e => setAdj(a => ({ ...a, username: e.target.value }))} className="border rounded px-2 py-2 text-sm">
            <option value="">판매자 선택</option>
            {(data?.rows || []).slice().sort((a, b) => a.name.localeCompare(b.name, 'ko')).map(r => <option key={r.username} value={r.username}>{r.name} (잔액 {num(r.balance)})</option>)}
          </select>
          <input type="number" step={1000} placeholder="조정 금액 (+늘림 / −줄임)" value={adj.amount || ''}
            onChange={e => setAdj(a => ({ ...a, amount: Number(e.target.value) || 0 }))} className="border rounded px-2 py-2 text-sm" />
          <input placeholder="조정 사유 (필수)" value={adj.memo} onChange={e => setAdj(a => ({ ...a, memo: e.target.value }))} className="border rounded px-2 py-2 text-sm" />
        </div>
        <div className="mt-2">
          <Btn disabled={busy || !adj.username || !adj.amount || !adj.memo.trim()} onClick={doAdjust}>🛠 조정 적용</Btn>
        </div>
      </details>
    </div>
  );
}

/** 🧮 예치금 ↔ 청구 대조 — 차액(예치금 외 결제)이 어느 날 건인지 */
function Recon({ u, row }: { u: string; row: { charged: number; spent: number; adjusted: number; returned: number; stock_sold: number; balance: number; billed: number; other_paid: number } }) {
  const [open, setOpen] = useState(false);
  const [rows, setRows] = useState<ReconRow[] | null>(null);
  const [err, setErr] = useState('');
  useEffect(() => { setRows(null); setOpen(false); }, [u]);
  const toggle = async () => {
    if (open) { setOpen(false); return; }
    setOpen(true);
    if (!rows) { try { setRows((await billing.recon(u)).rows); } catch (e: any) { setErr(e.message || String(e)); } }
  };
  const gap = row.charged - row.spent + row.adjusted + row.returned + row.stock_sold - row.balance;
  const sum = (st: string) => (rows || []).filter(r => r.status === st).reduce((a, r) => a + r.amount, 0);
  return (
    <div className="border-t pt-2">
      <button onClick={toggle} className="text-sm font-medium">{open ? '▾' : '▸'} 🧮 예치금 ↔ 청구 대조 — 차액이 어디서 왔나</button>
      {open && (
        <div className="mt-2 space-y-2 text-xs">
          <div>{num(row.charged)} − {num(row.spent)}{row.adjusted ? ` ${row.adjusted > 0 ? '+' : '−'} ${num(Math.abs(row.adjusted))}` : ''}
            {row.returned ? ` + 반품적립 ${num(row.returned)}` : ''}{row.stock_sold ? ` + 재고판매적립 ${num(row.stock_sold)}` : ''} = {num(row.balance)}
            {gap ? <b className="text-yellow-700"> · ⚠️ {num(gap)}원 어긋남</b> : <span className="text-green-700"> · ✅ 잔액과 일치</span>}</div>
          <div><b>청구 합계 {num(row.billed)}원</b> 중 예치금으로 낸 것 {num(row.spent)}원 · 그 밖 <b>{num(row.other_paid)}원</b></div>
          {err && <div className="text-red-600">{err}</div>}
          {!rows ? <div className="text-gray-500">불러오는 중…</div> : rows.length === 0 ? (
            <div className="text-gray-500">예치금 밖 결제 건이 없습니다 — 청구가 전부 예치금으로 결제됐습니다.</div>
          ) : (
            <>
              <table className="w-full">
                <thead className="bg-gray-50 text-gray-600"><tr><th className="p-1 text-left">정산일</th><th className="p-1 text-left">결제</th><th className="p-1 text-right">금액</th><th className="p-1 text-left">입금일시</th></tr></thead>
                <tbody>{rows.map(r => (
                  <tr key={r.date} className="border-t"><td className="p-1">{r.date}</td>
                    <td className="p-1">{r.status === 'paid' ? '🏦 계좌입금' : r.status === 'billed' ? '🔴 미입금' : '⚪ 청구 전'}</td>
                    <td className="p-1 text-right">{num(r.amount)}</td><td className="p-1 text-gray-500">{r.paid_at}</td></tr>
                ))}</tbody>
              </table>
              <div className="text-gray-600">🏦 계좌입금 {num(sum('paid'))}원 · 🔴 미입금 {num(sum('billed'))}원 · ⚪ 청구 전 {num(sum('draft'))}원 — 이 금액들은 예치금 잔액과 무관합니다.</div>
            </>
          )}
        </div>
      )}
    </div>
  );
}

/** 🛠 재고 판매 적립 바로잡기 — 주문별 적립 합을 맞는 금액으로(차액만 정정 줄로 남김) */
function CreditFix({ u, name, onDone }: { u: string; name: string; onDone: () => Promise<void> }) {
  const [open, setOpen] = useState(false);
  const [rows, setRows] = useState<CreditOrder[] | null>(null);
  const [sel, setSel] = useState('');
  const [newNo, setNewNo] = useState('');
  const [tgt, setTgt] = useState(0);
  const [why, setWhy] = useState('');
  const [msg, setMsg] = useState('');
  const [err, setErr] = useState('');
  const [busy, setBusy] = useState(false);
  const NEW = '__new__';
  const load = useCallback(async () => {
    try { setRows((await billing.creditOrders(u)).rows); } catch (e: any) { setErr(e.message || String(e)); }
  }, [u]);
  useEffect(() => { setRows(null); setOpen(false); setSel(''); }, [u]);
  const toggle = async () => { if (open) { setOpen(false); return; } setOpen(true); if (!rows) await load(); };
  const bad = (o: CreditOrder) => o.billed !== null && o.billed !== o.net;
  const cur = rows?.find(o => o.order_no === sel);
  const pickOrder = (v: string) => {
    setSel(v); setMsg(''); setErr('');
    const o = rows?.find(x => x.order_no === v);
    setTgt(o ? (o.billed ?? o.net) : 0);
  };
  const orderNo = sel === NEW ? newNo.trim() : sel;
  const diff = tgt - (cur?.net || 0);
  const save = async () => {
    if (!orderNo || !diff || !why.trim()) return;
    if (!window.confirm(`주문 ${orderNo}: 지금 ${num(cur?.net || 0)}원 → ${num(tgt)}원\n예치금 ${diff > 0 ? '+' : '−'}${num(Math.abs(diff))}원 정정 줄을 남깁니다.`)) return;
    setBusy(true); setErr(''); setMsg('');
    try {
      const r = await billing.creditFix(u, orderNo, tgt, why.trim());
      setMsg(`✅ 주문 ${orderNo} 적립을 ${num(tgt)}원으로 맞췄습니다 (${r.diff > 0 ? '+' : '−'}${num(Math.abs(r.diff))}원) — 잔액 ${num(r.balance)}원`);
      setWhy(''); setSel(''); setNewNo('');
      await load(); await onDone();
    } catch (e: any) { setErr(`정정 실패: ${e.message || e}`); }
    finally { setBusy(false); }
  };
  const nBad = (rows || []).filter(bad).length;
  return (
    <div className="border-t pt-2">
      <button onClick={toggle} className="text-sm font-medium">
        {open ? '▾' : '▸'} 🛠 {name} 재고 판매 적립 바로잡기{rows ? ` — 주문 ${rows.length}건${nBad ? ` · ⚠️ ${nBad}건` : ''}` : ''}
      </button>
      {open && (
        <div className="mt-2 space-y-2 text-xs">
          <div className="text-gray-500">주문마다 지금 적립된 합(적립 − 취소)과 그 주문을 다른 사용자에게 청구한 금액을 나란히 봅니다. 다르면 ⚠️.
            영수증+재고로 나눈 주문은 청구액에 영수증 몫이 섞여 다를 수 있으니 확인하고 고치세요. 줄을 지우지 않고 차액만큼 정정 줄이 남습니다.</div>
          {err && <div className="text-red-600">{err}</div>}
          {msg && <div className="text-green-700">{msg}</div>}
          {!rows ? <div className="text-gray-500">불러오는 중…</div> : (
            <div className="overflow-x-auto max-h-72">
              <table className="w-full">
                <thead className="bg-gray-50 text-gray-600 sticky top-0"><tr><th className="p-1"></th><th className="p-1 text-left">주문번호</th><th className="p-1 text-left">내용</th>
                  <th className="p-1 text-right">지금 적립</th><th className="p-1 text-right">정산 청구액</th><th className="p-1 text-right">기록 줄</th><th className="p-1 text-left">마지막</th></tr></thead>
                <tbody>{rows.map(o => (
                  <tr key={o.order_no} onClick={() => pickOrder(o.order_no)}
                    className={clsx('border-t cursor-pointer hover:bg-gray-50', sel === o.order_no && 'bg-blue-50')}>
                    <td className="p-1">{bad(o) ? '⚠️' : ''}</td><td className="p-1">{o.order_no}</td>
                    <td className="p-1 min-w-[200px]">{o.memo}</td><td className="p-1 text-right">{num(o.net)}</td>
                    <td className="p-1 text-right">{o.billed === null ? '—' : num(o.billed)}</td><td className="p-1 text-right">{o.rows}</td>
                    <td className="p-1 text-gray-500">{o.last_date}</td></tr>
                ))}</tbody>
              </table>
            </div>
          )}
          <div className="flex flex-wrap gap-2 items-center">
            <select value={sel} onChange={e => pickOrder(e.target.value)} className="border rounded px-2 py-1">
              <option value="">고칠 주문 선택 (위 표에서 눌러도 됩니다)</option>
              {(rows || []).map(o => <option key={o.order_no} value={o.order_no}>{bad(o) ? '⚠️ ' : ''}{o.order_no} · 지금 {num(o.net)}원</option>)}
              <option value={NEW}>➕ 목록에 없는 주문 (직접 입력)</option>
            </select>
            {sel === NEW && <input className="border rounded px-2 py-1 w-44" placeholder="주문번호" value={newNo} onChange={e => setNewNo(e.target.value)} />}
            {sel && <>
              <input type="number" min={0} step={100} className="border rounded px-2 py-1 w-28 text-right" value={tgt}
                onChange={e => setTgt(Math.max(0, Number(e.target.value) || 0))} title="맞는 적립액(원)" />
              <input className="border rounded px-2 py-1 w-64" placeholder="사유 (예: 12/11 빌려 출고 재정산 때 적립 취소됨)" value={why} onChange={e => setWhy(e.target.value)} />
              <Btn primary disabled={busy || !orderNo || !diff || !why.trim()} onClick={save}>🛠 적립 정정 저장</Btn>
            </>}
          </div>
          {sel && orderNo && !!diff && (
            <div className="text-blue-800">주문 {orderNo}: 지금 {num(cur?.net || 0)}원 → {num(tgt)}원 · 예치금 {diff > 0 ? '+' : '−'}{num(Math.abs(diff))}원 정정 줄을 남깁니다.</div>
          )}
        </div>
      )}
    </div>
  );
}

function Card({ label, v, sub, red }: { label: string; v: number; sub?: string; red?: boolean }) {
  return (
    <div className={clsx('bg-white rounded-xl p-3 border-l-4 shadow-sm', red ? 'border-red-500' : 'border-blue-500')}>
      <div className="text-xs text-gray-500">{label}</div>
      <div className={clsx('text-lg font-bold', red && 'text-red-600')}>{num(v)}원</div>
      {sub && <div className="text-[11px] text-gray-500">{sub}</div>}
    </div>
  );
}
