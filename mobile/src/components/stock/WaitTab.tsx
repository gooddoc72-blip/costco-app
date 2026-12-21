'use client';
/**
 * ⏳ 배정 대기 (관리자) — 영수증으로 샀는데 아직 주문에도 안 붙고 누구 재고로도 안 넘긴 물건.
 * Streamlit 재고 관리 › 배정 대기(receipt_settle_page._render_wait_pool)를 옮겼다.
 * 배정 대기는 저장된 표가 아니라 영수증에서 매번 계산하는 값이다.
 * 줄이는 길: 👤 사용자에게 배정 · ↩️ 반품요청 · 🧹 기준일 옮기기 / 영수증 삭제.
 * 규칙은 파이썬 wait_ops (수량은 서버에서 지금 남은 수량으로 다시 확인).
 */
import { useCallback, useEffect, useMemo, useState } from 'react';
import clsx from 'clsx';
import { RefreshCw } from 'lucide-react';
import { stock, StWait } from '@/lib/client/stock';
import { num } from '@/lib/fmt';

const kst = () => new Date(Date.now() + 9 * 3600e3).toISOString().slice(0, 10);
const inp = 'border rounded px-2 py-1.5';
const btn = 'px-3 py-1.5 rounded border text-sm disabled:opacity-50';
const pri = 'px-3 py-1.5 rounded bg-blue-600 text-white text-sm font-bold disabled:opacity-50';

export default function WaitTab() {
  const [d, setD] = useState<StWait | null>(null);
  const [onlyLeft, setOnlyLeft] = useState(true);
  const [sel, setSel] = useState<Record<string, number>>({});   // costco_no → 배정수량 (체크된 것만)
  const [owner, setOwner] = useState('');
  const [bill, setBill] = useState(true);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState('');
  const [msg, setMsg] = useState('');
  const fail = useCallback((e: any) => { setErr(e?.message || String(e)); setMsg(''); }, []);
  const load = useCallback(() => {
    stock.wait().then(r => { setD(r); setSel({}); }).catch(fail);
  }, [fail]);
  useEffect(() => { load(); }, [load]);

  const rows = d?.rows || [];
  const left = rows.filter(r => r.units_left > 0);
  const neg = rows.filter(r => r.units_left < 0);
  const view = onlyLeft ? left : rows;
  const users = useMemo(() => Object.entries(d?.names || {}).sort((a, b) => a[1].localeCompare(b[1])), [d]);
  const who = (u: string) => { const n = d?.names[u]; return n && n !== u ? `${n} (${u})` : u; };
  const picks = left.filter(r => sel[r.costco_no] != null).map(r => ({ r, units: sel[r.costco_no] }));
  const over = picks.filter(p => p.units > p.r.units_left || p.units <= 0);
  const pickAmt = picks.reduce((a, p) => a + Math.floor(p.r.price / Math.max(1, p.r.split_qty) * p.units), 0);
  const items = picks.map(p => ({ costco_no: p.r.costco_no, units: p.units }));

  const run = async (fn: () => Promise<void>) => { setBusy(true); setErr(''); setMsg(''); try { await fn(); } catch (e) { fail(e); } finally { setBusy(false); } };
  const assign = () => run(async () => {
    if (!confirm(`${who(owner)} 재고로 ${picks.length}종 · ${num(pickAmt)}원을 입고할까요?${bill ? ' (구매비용 지금 청구)' : ''}`)) return;
    const r = await stock.waitAssign(owner, items, bill);
    let m = `📦 ${who(owner)} 재고로 ${r.ok}종 입고했습니다.`;
    if (r.billed) m += ` 💳 구매비용 ${num(r.billed)}원 청구(${r.date}).`;
    if (r.skipped) m += ` (건너뜀 ${r.skipped}종)`;
    if (r.failed.length) m += ' · 실패: ' + r.failed.slice(0, 3).join(', ');
    setMsg(m); load();
  });
  const ret = () => run(async () => {
    if (!confirm(`${picks.length}종을 반품요청으로 뺄까요? 아무에게도 배정하지 않고 청구에도 들어가지 않습니다.`)) return;
    const r = await stock.waitReturn(items);
    setMsg(r.ok ? `↩️ ${r.ok}종을 반품요청으로 뺐습니다 — 배정 대기와 구입재고에서 빠집니다.` : '반품요청으로 뺄 항목이 없습니다.'); load();
  });
  const toggle = (c: string, units: number) => setSel(p => { const n = { ...p }; if (c in n) delete n[c]; else n[c] = units; return n; });

  return (
    <div className="space-y-3 text-sm">
      <div className="bg-white rounded-xl border p-3 space-y-2">
        <div className="flex items-center gap-2">
          <b>⏳ 배정 대기 — 영수증 남은 물건</b>
          <button onClick={load} className="ml-auto p-1 border rounded"><RefreshCw size={14} /></button>
        </div>
        <div className="text-xs text-gray-500">영수증으로 샀는데 아직 주문에도 안 붙고 누구 재고로도 안 넘긴 물건입니다. 단위는 소분 단위(낱개)입니다.{d?.start && <> 기준일 <b>{d.start}</b>부터 계산.</>}</div>
      </div>
      {err && <div className="bg-red-50 text-red-700 p-2 rounded">❌ {err}</div>}
      {msg && <div className="bg-green-50 text-green-800 p-2 rounded">{msg}</div>}
      {!d && !err && <div className="text-gray-500">불러오는 중…</div>}
      {d && !rows.length && <div className="bg-blue-50 p-3 rounded">영수증을 업로드하면 구입분이 여기 잡힙니다.</div>}

      {d && d.unapplied.length > 0 && (
        <div className="bg-red-50 text-red-800 rounded p-3 space-y-1">
          <b>🚨 정산하지 않은 영수증이 있습니다</b> — 그날 산 것이 통째로 배정 대기로 잡혀 있습니다.
          <ul className="list-disc pl-5">{d.unapplied.map(u => <li key={u.date}><b>{u.date}</b> 영수증 {u.n}종 · 정산 0건</li>)}</ul>
          <div className="text-xs">미리보기에서 매칭만 하고 <b>정산 요청</b>을 누르지 않으면 사용량이 0으로 남습니다. 그 날짜로 영수증 정산을 다시 열어 정산 요청까지 누르면 여기서 빠집니다.</div>
        </div>
      )}
      {d?.lots_error && <div className="bg-red-50 text-red-800 rounded p-2">🚫 <b>재고 배정 이력을 읽지 못했습니다.</b> '재고배정'이 0으로 보이고 배정 대기가 실제보다 크게 나옵니다 — 이 숫자로 판단하지 마세요. 잠시 뒤 다시 열어 보세요.</div>}

      {d && rows.length > 0 && (
        <>
          <div className="grid grid-cols-3 gap-2 text-center">
            <div className="bg-white border rounded p-2">배정 대기<br /><b className="text-lg">{left.length}종</b></div>
            <div className="bg-white border rounded p-2">묶인 금액<br /><b className="text-lg">{num(left.reduce((a, r) => a + r.amount, 0))}원</b></div>
            <div className="bg-white border rounded p-2">소진 품목<br /><b className="text-lg">{rows.length - left.length - neg.length}종</b></div>
          </div>
          {neg.length > 0 && <div className="bg-yellow-50 text-yellow-800 rounded p-2">⚠️ 사용량이 입고량을 넘은 품목 {neg.length}종 — 영수증 누락이 의심됩니다. 그날 구매한 영수증이 업로드됐는지 확인하세요.</div>}

          <section className="bg-white rounded-xl border p-3 space-y-2">
            <label className="flex items-center gap-1 w-fit"><input type="checkbox" checked={onlyLeft} onChange={e => setOnlyLeft(e.target.checked)} /> 잔량 있는 것만</label>
            <div className="overflow-x-auto">
              <table className="w-full text-xs whitespace-nowrap">
                <thead><tr className="text-gray-500 border-b">
                  <th className="p-1">배정</th><th className="p-1">코스트코번호</th><th className="p-1 text-left">상품명</th><th className="p-1">입고</th><th className="p-1">주문사용</th>
                  <th className="p-1">재고배정</th><th className="p-1">반품요청</th><th className="p-1">배정대기</th><th className="p-1">배정수량</th><th className="p-1">단가</th><th className="p-1">묶인금액</th>
                </tr></thead>
                <tbody>
                  {view.map(r => {
                    const on = sel[r.costco_no] != null;
                    return (
                      <tr key={r.costco_no} className={clsx('border-b', on && 'bg-blue-50', r.units_left < 0 && 'text-red-600')}>
                        <td className="p-1 text-center">{r.units_left > 0 && <input type="checkbox" checked={on} onChange={() => toggle(r.costco_no, r.units_left)} />}</td>
                        <td className="p-1">{r.costco_no}</td>
                        <td className="p-1 max-w-[18rem] truncate" title={r.name}>{r.name}</td>
                        <td className="p-1 text-right">{r.units_in}</td><td className="p-1 text-right">{r.units_used}</td>
                        <td className="p-1 text-right">{r.units_assigned}</td><td className="p-1 text-right">{r.units_returned}</td>
                        <td className="p-1 text-right font-bold">{r.units_left}</td>
                        <td className="p-1">{on && <input type="number" min={1} max={r.units_left} className="border rounded px-1 w-16" value={sel[r.costco_no]}
                          onChange={e => setSel(p => ({ ...p, [r.costco_no]: Math.max(0, +e.target.value || 0) }))} />}</td>
                        <td className="p-1 text-right">{num(r.price)}</td><td className="p-1 text-right">{num(r.amount)}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
            <div className="text-xs text-gray-500"><b>입고</b> = 영수증 구매 · <b>주문사용</b> = 정산에서 주문에 붙은 양 · <b>재고배정</b> = 사용자 재고로 넘긴 양 · <b>반품요청</b> = 잘못 사서 매장에 돌려줄 양 · <b>배정대기</b> = 남은 것. 1팩을 N개로 나눠 파는 상품은 낱개 기준입니다.</div>
          </section>

          {left.length > 0 && (
            <section className="bg-white rounded-xl border p-3 space-y-2">
              <b>👤 사용자에게 배정 — 남은 물건을 그 사람 재고로</b>
              <div className="text-xs text-gray-500">위 표에서 체크한 품목이 고른 사용자의 재고가 됩니다. 넘기면 배정 대기에서 빠지고, 그 사람이 그 상품을 팔 때 자동으로 차감됩니다. 받는 사람이 서로 다르면 나눠서 여러 번 하세요.</div>
              <select className={inp + ' w-full'} value={owner} onChange={e => setOwner(e.target.value)}>
                <option value="">배정할 사용자 고르기</option>
                {users.map(([u]) => <option key={u} value={u}>{who(u)}</option>)}
              </select>
              <label className="flex items-start gap-1"><input type="checkbox" className="mt-1" checked={bill} onChange={e => setBill(e.target.checked)} />
                <span>💳 입고할 때 구매비용 지금 청구 (관리자가 대신 사서 보관)<br /><span className="text-xs text-gray-500">켜면 구입가 × 수량을 그 사람에게 청구하고 재고를 '결제됨'으로 둡니다 — 본인 주문으로 나갈 때 다시 청구하지 않습니다. 끄면 청구 없이 넣고 나갈 때 구입가로 청구합니다.</span></span>
              </label>
              {over.length > 0 && <div className="text-red-700 text-xs">⚠️ 남은수량보다 많거나 0개인 품목 — {over.map(p => `${p.r.name.slice(0, 16)} (${p.units} / ${p.r.units_left})`).join(' · ')}</div>}
              {picks.length > 0 && <div><b>{owner ? who(owner) : '(사용자 미선택)'}</b> 에게 <b>{picks.length}종 · {num(pickAmt)}원</b></div>}
              <div className="grid grid-cols-3 gap-2">
                <button className={pri + ' col-span-2'} disabled={busy || !picks.length || over.length > 0 || !owner} onClick={assign}>📦 재고로 입고 ({picks.length}종)</button>
                <button className={btn} disabled={busy || !picks.length || over.length > 0} onClick={ret} title="잘못 산 물건 — 아무에게도 배정하지 않고 빼며, 청구에도 들어가지 않습니다">↩️ 반품요청 ({picks.length}종)</button>
              </div>
            </section>
          )}
        </>
      )}
      {d && <Reset start={d.start} reload={load} setMsg={m => { setMsg(m); setErr(''); }} fail={fail} />}
    </div>
  );
}

function Reset({ start, reload, setMsg, fail }: { start: string; reload: () => void; setMsg: (m: string) => void; fail: (e: any) => void }) {
  const [open, setOpen] = useState(false);
  const [nd, setNd] = useState(kst());
  const [rc, setRc] = useState<{ rows: { date: string; n: number }[]; word: string } | null>(null);
  const [pick, setPick] = useState<Set<string>>(new Set());
  const [typed, setTyped] = useState('');
  const [busy, setBusy] = useState(false);
  useEffect(() => { if (open && !rc) stock.waitReceipts().then(setRc).catch(fail); }, [open, rc, fail]);

  const setStart = async () => {
    if (!confirm(`기준일을 ${nd}로 바꿀까요? 그 이전 영수증은 재고 계산에서 빠집니다(데이터는 남음).`)) return;
    setBusy(true);
    try { const r = await stock.waitStart(nd); setMsg(`📅 기준일을 ${r.start}로 바꿨습니다 — 그 이전 영수증은 재고에서 빠집니다. (영수증 데이터는 그대로 있습니다)`); reload(); }
    catch (e) { fail(e); } finally { setBusy(false); }
  };
  const del = async () => {
    if (!confirm(`영수증 ${pick.size}일치를 진짜로 지웁니다. 되돌릴 수 없습니다. 진행할까요?`)) return;
    setBusy(true);
    try {
      const r = await stock.waitReceiptsDelete([...pick], typed);
      setMsg(r.deleted ? `🗑 영수증 ${pick.size}일치 · ${r.deleted}행을 삭제했습니다.` : '삭제된 영수증이 없습니다.');
      setPick(new Set()); setTyped(''); setRc(null); reload();
    } catch (e) { fail(e); } finally { setBusy(false); }
  };

  return (
    <section className="bg-white rounded-xl border">
      <button onClick={() => setOpen(!open)} className="w-full text-left p-3 font-bold">{open ? '▼' : '▶'} 🧹 배정 대기 목록 비우기</button>
      {open && (
        <div className="p-3 pt-0 space-y-3">
          <div className="bg-blue-50 rounded p-2 text-xs"><b>배정 대기는 지울 수 있는 표가 아닙니다.</b> 영수증에서 매번 다시 계산하는 값이라 '초기화'할 행이 없습니다. 정상적으로 줄이는 방법은 정산을 돌려 주문에 붙이거나, 위 👤 사용자에게 배정으로 넘기는 것입니다. 아래 둘은 <b>과거분을 계산에서 걷어낼 때</b> 씁니다.</div>
          <div className="space-y-1">
            <b>① 기준일 옮기기 — 권장 (데이터는 그대로)</b>
            <div className="text-xs text-gray-500">고른 날짜 이전에 산 영수증은 재고 계산에서 빠집니다. 영수증·공유DB 매장가는 그대로 남으므로 언제든 되돌릴 수 있습니다.{start && <> 현재 기준일 <b>{start}</b>.</>}</div>
            <div className="flex gap-2"><input type="date" className={inp} value={nd} onChange={e => setNd(e.target.value)} /><button className={btn} disabled={busy} onClick={setStart}>📅 기준일을 {nd}로 변경</button></div>
          </div>
          <div className="space-y-1 border-t pt-2">
            <b>② 영수증 삭제 — 되돌릴 수 없음</b>
            <div className="bg-yellow-50 text-yellow-900 rounded p-2 text-xs">영수증을 <b>진짜로 지웁니다</b>. 잘못 올렸거나 중복 업로드한 날에만 쓰세요. 영수증은 정산의 근거이자 공유DB 매장가의 출처입니다 — 지우면 그날 정산을 다시 돌릴 수 없습니다. <b>단순히 목록을 비우고 싶다면 ①을 쓰세요.</b></div>
            {!rc && <div className="text-gray-500 text-xs">불러오는 중…</div>}
            {rc && !rc.rows.length && <div className="text-xs text-gray-500">저장된 영수증이 없습니다.</div>}
            {rc && rc.rows.length > 0 && (
              <>
                <div className="flex flex-wrap gap-1 max-h-40 overflow-y-auto">
                  {rc.rows.map(x => (
                    <label key={x.date} className={clsx('border rounded px-2 py-0.5 text-xs cursor-pointer', pick.has(x.date) && 'bg-red-100 border-red-400')}>
                      <input type="checkbox" className="mr-1" checked={pick.has(x.date)} onChange={() => setPick(p => { const n = new Set(p); n.has(x.date) ? n.delete(x.date) : n.add(x.date); return n; })} />
                      {x.date} · {x.n}종
                    </label>
                  ))}
                </div>
                <input className={inp + ' w-full'} placeholder={`확인 — ${rc.word} 라고 직접 입력하세요`} value={typed} onChange={e => setTyped(e.target.value)} />
                <button className={btn + ' text-red-700 border-red-300'} disabled={busy || !pick.size || typed.trim() !== rc.word} onClick={del}>🗑 영수증 {pick.size}일치 삭제</button>
              </>
            )}
          </div>
        </div>
      )}
    </section>
  );
}
