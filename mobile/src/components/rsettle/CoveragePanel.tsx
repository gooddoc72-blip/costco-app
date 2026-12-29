'use client';
/**
 * 🚚 그날 발송 현황 — 영수증은 발송 기록이 있어야 주문에 붙는다.
 *
 * 사용자별 주문·발송 수 → 미발송 주문에서 🔄 네이버 발송정보 가져오기 / ✅ 발송됨으로 처리 /
 * 🛒 온라인몰 직배송으로 청구. 🚚 발송된 건 보기, 📅 발송 기록 날짜 옮기기,
 * 🏪 직접구매 계정 발송건 모으기, 지정된 온라인몰 건 확인·취소.
 * 쓰기는 전부 파이썬(rsettle_dispatch_ops)이 한다. 발송 기록이 바뀌면 부모가 다시 매칭한다.
 */
import { useCallback, useEffect, useState } from 'react';
import clsx from 'clsx';
import { dcov, DcView, DcPending, DcSent, downloadCsv } from '@/lib/client/rsettle';
import { num } from '@/lib/fmt';

interface PRow { chk: boolean; trk: string; price: number; qty: number; memo: string }

export default function CoveragePanel({ day, onChanged, onErr }: {
  day: string; onChanged: (msg: string) => Promise<void> | void; onErr: (m: string) => void;
}) {
  const [v, setV] = useState<DcView | null>(null);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState('');
  const [sel, setSel] = useState<{ u: string; mode: 'pending' | 'sent' } | null>(null);

  const load = useCallback(async () => {
    try { setV(await dcov.view(day)); } catch (e: any) { onErr(e.message || String(e)); }
  }, [day, onErr]);
  useEffect(() => { setSel(null); setNote(''); load(); }, [load]);

  const run = async (f: () => Promise<string>, rematch = true) => {
    setBusy(true); onErr('');
    try {
      const t = await f();
      setNote(t);
      await load();
      if (rematch) await onChanged(t);
    } catch (e: any) { onErr(e.message || String(e)); }
    finally { setBusy(false); }
  };

  if (!v) return null;
  const tO = v.rows.reduce((s, r) => s + r.orders, 0);
  const tD = v.rows.reduce((s, r) => s + r.dispatched, 0);
  const tP = v.rows.reduce((s, r) => s + r.pending, 0);
  const none = v.rows.filter(r => r.orders && !r.dispatched);
  const nm = (u: string) => v.rows.find(r => r.username === u)?.name || u;

  return (
    <details open={!!none.length || !!tP} className="bg-white rounded-xl shadow-sm">
      <summary className="px-3 py-2 cursor-pointer text-sm font-bold">
        🚚 {day} 발송 현황 — 주문 {tO}건 · 발송 {tD}건{tP ? <span className="text-orange-600"> · 미발송 {tP}건</span> : null}
        {v.online.length ? <span className="text-blue-700"> · 온라인몰 {v.online.length}건</span> : null}
      </summary>
      <div className="p-3 space-y-3 text-sm">
        {!!v.self_users.length && (
          <label className="flex items-start gap-2 text-xs bg-gray-50 rounded-lg p-2">
            <input type="checkbox" checked={v.include_self} disabled={busy}
              onChange={e => run(async () => {
                const on = e.target.checked;
                await dcov.includeSelf(day, on);
                return on ? `🏪 ${day} 직접구매 계정 발송건도 모읍니다` : `🏪 ${day} 직접구매 계정 발송건은 모으지 않습니다`;
              })} />
            <span>🏪 <b>직접구매 계정 발송건도 모으기</b> — {v.self_users.map(u => u.name).join(' · ')}
              <span className="text-gray-500"> (관리자가 대신 사 준 날만 켜세요. 이 정산일에만 적용)</span></span>
          </label>)}

        {!!none.length && (
          <div className="bg-orange-50 text-orange-800 rounded-lg p-2 text-xs">
            ⚠️ <b>발송 기록이 없어 영수증과 매칭할 수 없는 사용자</b> — {none.map(r => `${r.name}(주문 ${r.orders}건)`).join(' · ')}
            {v.early
              ? ' · 🕕 사용자들은 보통 오후 6~7시에 송장을 등록합니다. 지금은 비어 있는 게 정상입니다.'
              : ' · 아래 발송 파일 올리기나 미발송 보기 → 네이버 가져오기·발송됨 처리로 채우세요.'}
          </div>)}
        {note && <div className="bg-blue-50 text-blue-900 rounded-lg p-2 text-xs whitespace-pre-wrap">{note}</div>}

        <div className="flex flex-wrap items-center gap-2">
          <button disabled={busy || !tP} onClick={() => run(async () => {
            const r = await dcov.pull(day, []);
            return `🔄 네이버 발송정보 반영 — ${r.parts.length ? r.parts.join(' · ') : '발송된 건 없음'} · 네이버에서도 미발송 ${r.not_shipped}건`
              + (r.saved ? '\n발송일이 이 정산일과 다르면 그 날짜 정산에 잡힙니다(아래 📅 날짜 옮기기).' : '');
          })} className="px-3 py-1.5 rounded-lg border bg-white text-xs disabled:opacity-40">
            🔄 네이버에서 발송정보 가져오기 (미발송 {tP}건 전체)
          </button>
          <span className="text-xs text-gray-500">스마트스토어센터에서 직접 발송한 건을 발송 기록에 넣습니다.</span>
        </div>

        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead className="bg-gray-50 text-xs text-gray-500"><tr>
              <th className="text-left p-2">사용자</th><th className="text-right p-2">주문</th>
              <th className="text-right p-2">발송</th><th className="text-right p-2">미발송</th><th />
            </tr></thead>
            <tbody>{v.rows.map(r => (
              <tr key={r.username} className={clsx('border-t', sel?.u === r.username && 'bg-blue-50')}>
                <td className="p-2">{r.name}{r.orders && !r.dispatched ? <span className="text-orange-600 text-xs"> ⚠️ 발송 기록 없음</span> : null}</td>
                <td className="p-2 text-right">{r.orders}</td>
                <td className="p-2 text-right">{r.dispatched}</td>
                <td className={clsx('p-2 text-right', r.pending && 'text-orange-600 font-semibold')}>
                  {r.pending || ''}{r.online_dropped ? <span className="text-xs text-blue-700"> (+온라인 {r.online_dropped})</span> : null}
                </td>
                <td className="p-2 text-right whitespace-nowrap space-x-2">
                  {!!r.pending && <button onClick={() => setSel(sel?.u === r.username && sel.mode === 'pending' ? null : { u: r.username, mode: 'pending' })}
                    className="text-xs underline text-orange-700">미발송 보기</button>}
                  {!!r.dispatched && <button onClick={() => setSel(sel?.u === r.username && sel.mode === 'sent' ? null : { u: r.username, mode: 'sent' })}
                    className="text-xs underline text-gray-500">발송된 건</button>}
                </td>
              </tr>))}
              {!v.rows.length && <tr><td colSpan={5} className="p-3 text-center text-gray-500">이 날짜 주문·발송 기록이 없습니다.</td></tr>}
            </tbody>
          </table>
        </div>

        {sel?.mode === 'pending' && <PendingBox key={sel.u + day} day={day} u={sel.u} name={nm(sel.u)} busy={busy} run={run} onErr={onErr} />}
        {sel?.mode === 'sent' && <SentBox key={sel.u + day} day={day} u={sel.u} name={nm(sel.u)} onErr={onErr} onChanged={onChanged} />}

        {!!v.online.length && <OnlineBox v={v} day={day} busy={busy} run={run} />}
        <MoveBox day={day} users={v.rows.map(r => ({ username: r.username, name: r.name }))} busy={busy} run={run} onErr={onErr} />
      </div>
    </details>
  );
}

type Run = (f: () => Promise<string>, rematch?: boolean) => Promise<void>;

function PendingBox({ day, u, name, busy, run, onErr }: {
  day: string; u: string; name: string; busy: boolean; run: Run; onErr: (m: string) => void;
}) {
  const [rows, setRows] = useState<DcPending[] | null>(null);
  const [dropped, setDropped] = useState(0);
  const [p, setP] = useState<Record<string, PRow>>({});
  const [dd, setDd] = useState(day);

  const load = useCallback(async () => {
    try {
      const r = await dcov.pending(day, u);
      setRows(r.rows); setDropped(r.online_dropped);
      setP(Object.fromEntries(r.rows.map(x => [x.order_no, { chk: false, trk: '', price: x.online_price, qty: x.qty, memo: '' }])));
    } catch (e: any) { onErr(e.message || String(e)); }
  }, [day, u, onErr]);
  useEffect(() => { load(); }, [load]);

  if (!rows) return <div className="text-xs text-gray-500">불러오는 중…</div>;
  const picked = rows.filter(r => p[r.order_no]?.chk);
  const set = (o: string, x: Partial<PRow>) => setP(m => ({ ...m, [o]: { ...m[o], ...x } }));
  const zero = picked.filter(r => (p[r.order_no]?.price || 0) <= 0);
  const onlAmt = picked.reduce((s, r) => s + (p[r.order_no]?.price || 0) * (p[r.order_no]?.qty || 1), 0);
  const after = async (t: string) => { await load(); return t; };

  return (
    <div className="border rounded-xl p-3 space-y-2 bg-orange-50/40">
      <div className="flex flex-wrap items-center gap-2">
        <b>{name}</b> · {day} 미발송 {rows.length}건{dropped ? <span className="text-xs text-blue-700"> · 이미 온라인몰로 지정된 {dropped}건 뺌</span> : null}
        <span className="flex-1" />
        <button disabled={busy || !rows.length} onClick={() => run(async () => {
          const r = await dcov.pull(day, [u]);
          return after(`🔄 ${name} — ${r.parts.length ? r.parts.join(' · ') : '네이버에도 발송된 건 없음'} · 미발송 ${r.not_shipped}건`
            + (r.not_shipped ? ' — 네이버에도 없으면 아래에서 발송됨으로 처리하세요.' : ''));
        })} className="px-2 py-1 rounded border bg-white text-xs disabled:opacity-40">🔄 네이버에서 가져오기</button>
        <button onClick={() => downloadCsv(`미등록_${u}_${day}.csv`, rows.map(r => ({
          주문번호: r.order_no, 수취인: r.recipient, 상품명: r.product_name, 수량: r.qty, 코스트코번호: r.costco_no })))}
          disabled={!rows.length} className="px-2 py-1 rounded border bg-white text-xs disabled:opacity-40">📥 CSV</button>
      </div>
      <div className="text-xs text-gray-600">
        송장등록은 각 사용자가 자기 스토어에서 하는 일입니다 — 안 된 건은 그 사람에게 알려 주세요.
        실제로 나갔는데 네이버에도 기록이 없는 건만 <b>발송됨으로 처리</b>, 코스트코 온라인몰이 고객에게 직접 보낸 건은 <b>온라인몰로 청구</b>합니다.
      </div>
      {!rows.length ? <div className="text-xs text-gray-500">미발송 주문이 없습니다.</div> : (
        <div className="overflow-x-auto">
          <table className="w-full text-xs">
            <thead className="bg-gray-50 text-gray-500"><tr>
              <th className="p-1"><input type="checkbox" checked={picked.length === rows.length}
                onChange={e => setP(m => Object.fromEntries(Object.entries(m).map(([k2, x]) => [k2, { ...x, chk: e.target.checked }])))} /></th>
              <th className="text-left p-1">주문번호</th><th className="text-left p-1">수취인</th><th className="text-left p-1">상품명</th>
              <th className="p-1">수량</th><th className="text-left p-1">송장번호(발송됨)</th>
              <th className="p-1">온라인 단가</th><th className="text-right p-1">참고·매장가</th><th className="text-left p-1">메모</th>
            </tr></thead>
            <tbody>{rows.map(r => {
              const x = p[r.order_no] || { chk: false, trk: '', price: 0, qty: r.qty, memo: '' };
              return (
                <tr key={r.order_no} className={clsx('border-t', x.chk && 'bg-blue-50')}>
                  <td className="p-1 text-center"><input type="checkbox" checked={x.chk} onChange={e => set(r.order_no, { chk: e.target.checked })} /></td>
                  <td className="p-1 font-mono">{r.order_no}</td><td className="p-1">{r.recipient}</td>
                  <td className="p-1 max-w-[16rem] truncate" title={r.product_name}>{r.product_name}{r.costco_no ? <span className="text-gray-400"> ({r.costco_no})</span> : null}</td>
                  <td className="p-1"><input type="number" min={1} value={x.qty} onChange={e => set(r.order_no, { qty: Math.max(1, +e.target.value || 1) })}
                    className="w-14 border rounded px-1 py-0.5 text-right" /></td>
                  <td className="p-1"><input value={x.trk} onChange={e => set(r.order_no, { trk: e.target.value })} placeholder="모르면 비움"
                    className="w-32 border rounded px-1 py-0.5" /></td>
                  <td className="p-1"><input type="number" min={0} step={10} value={x.price} onChange={e => set(r.order_no, { price: Math.max(0, +e.target.value || 0) })}
                    className={clsx('w-24 border rounded px-1 py-0.5 text-right', !x.price && 'border-orange-400')} /></td>
                  <td className="p-1 text-right text-gray-500">{r.store_price ? num(r.store_price) : ''}</td>
                  <td className="p-1"><input value={x.memo} onChange={e => set(r.order_no, { memo: e.target.value })} className="w-24 border rounded px-1 py-0.5" /></td>
                </tr>);
            })}</tbody>
          </table>
        </div>)}
      {!!rows.length && (
        <div className="flex flex-wrap items-center gap-2 pt-1">
          <span className="text-xs">선택 {picked.length}건 ·</span>
          <label className="text-xs">발송일 <input type="date" value={dd} onChange={e => e.target.value && setDd(e.target.value)}
            className="border rounded px-1 py-0.5" /></label>
          <button disabled={busy || !picked.length} onClick={() => {
            if (!window.confirm(`${name} ${picked.length}건을 ${dd} 발송으로 기록합니다.\n실제로 보낸 건만 처리하세요.`)) return;
            run(async () => {
              const r = await dcov.mark(dd, u, picked.map(x => ({ order_no: x.order_no, recipient: x.recipient,
                product_name: x.product_name, tracking_no: p[x.order_no]?.trk || '' })));
              return after(`✅ ${name} ${r.saved}건을 ${dd} 발송으로 기록했습니다.`);
            });
          }} className="px-3 py-1.5 rounded-lg bg-gray-800 text-white text-xs disabled:opacity-40">✅ 발송됨으로 처리</button>
          <button disabled={busy || !picked.length || !!zero.length} onClick={() => {
            if (!window.confirm(`${name} ${picked.length}건 · ${num(onlAmt)}원을 코스트코 온라인몰 직배송으로 청구에 싣습니다.\n택배비·포장비는 붙지 않습니다.`)) return;
            run(async () => {
              const r = await dcov.onlineMark(day, u, picked.map(x => ({ order_no: x.order_no, qty: p[x.order_no]?.qty || 1,
                unit_price: p[x.order_no]?.price || 0, memo: p[x.order_no]?.memo || '' })));
              return after(`🛒 ${name} ${r.saved}건 · ${num(r.amount)}원을 온라인몰 직배송으로 지정했습니다 — 물건값 청구, 택배비·포장비 제외.`);
            });
          }} className="px-3 py-1.5 rounded-lg bg-blue-600 text-white text-xs disabled:opacity-40">
            🛒 온라인몰 직배송으로 청구 추가{picked.length ? ` (${num(onlAmt)}원)` : ''}
          </button>
          {!!zero.length && <span className="text-xs text-orange-700">⚠️ 단가 0원 {zero.length}건 — 온라인 결제 단가를 넣어야 청구할 수 있습니다(공유DB에 온라인가 없음).</span>}
        </div>)}
      <div className="text-[11px] text-gray-500">온라인 단가 기본값은 공유DB 온라인가입니다. 매장가로 청구하면 차액(7~17%)이 손실이 됩니다 — 쿠폰이 있었다면 실제 결제액으로 고치세요.</div>
    </div>
  );
}

function SentBox({ day, u, name, onErr, onChanged }: {
  day: string; u: string; name: string; onErr: (m: string) => void; onChanged: (msg: string) => Promise<void> | void;
}) {
  const [rows, setRows] = useState<DcSent[] | null>(null);
  const [rm, setRm] = useState<Record<string, boolean>>({});
  const [busy, setBusy] = useState(false);
  const load = useCallback(() => { dcov.sent(day, u).then(r => setRows(r.rows)).catch(e => onErr(e.message || String(e))); }, [day, u, onErr]);
  useEffect(() => { load(); }, [load]);
  const picks = Object.keys(rm).filter(k => rm[k]);
  // 실제로 안 나간 주문이 들어갔을 때(합배송 자동 덧붙이기 등) 발송 기록에서 뺀다 — 그 발송이 뺀 재고도 되돌린다
  const unmark = async () => {
    if (!window.confirm(`${name} ${day} 발송 기록에서 ${picks.length}건을 뺍니다.\n실제로 안 나간 주문만 고르세요.`)) return;
    setBusy(true);
    try {
      const r = await dcov.unmark(day, u, picks);
      setRm({}); load();
      await onChanged(`🗑 ${name} 발송 기록 ${r.removed}건 뺌` + (r.stock_restored ? ` · 재고 ${r.stock_restored}건 되돌림` : '') + ' — 다시 매칭하세요.');
    } catch (e: any) { onErr('빼기 실패: ' + (e.message || e)); }
    finally { setBusy(false); }
  };
  if (!rows) return <div className="text-xs text-gray-500">불러오는 중…</div>;
  return (
    <div className="border rounded-xl p-3 space-y-2">
      <div className="flex items-center gap-2">
        <b>{name}</b> · {day} 발송 {rows.length}건 <span className="text-xs text-gray-500">경로 '업로드'는 발송 파일로 넣은 건</span>
        <span className="flex-1" />
        <button onClick={() => downloadCsv(`발송_${u}_${day}.csv`, rows.map(r => ({
          주문번호: r.order_no, 수취인: r.recipient, 상품명: r.product_name, 수량: r.qty, 송장번호: r.tracking_no, 택배사: r.courier, 경로: r.platform })))}
          disabled={!rows.length} className="px-2 py-1 rounded border bg-white text-xs disabled:opacity-40">📥 CSV</button>
        <button onClick={unmark} disabled={!picks.length || busy}
          className="px-2 py-1 rounded border border-red-300 bg-white text-red-700 text-xs disabled:opacity-40">🗑 {picks.length}건 발송 기록에서 빼기</button>
      </div>
      <div className="overflow-x-auto max-h-80">
        <table className="w-full text-xs">
          <thead className="bg-gray-50 text-gray-500"><tr>
            <th className="p-1" title="실제로 안 나간 주문">빼기</th><th className="text-left p-1">주문번호</th><th className="text-left p-1">수취인</th><th className="text-left p-1">상품명</th>
            <th className="text-right p-1">수량</th><th className="text-left p-1">송장번호</th><th className="text-left p-1">택배사</th><th className="text-left p-1">경로</th>
          </tr></thead>
          <tbody>{rows.map((r, i) => (
            <tr key={r.order_no + i} className="border-t">
              <td className="p-1 text-center"><input type="checkbox" checked={!!rm[r.order_no]} onChange={e => setRm({ ...rm, [r.order_no]: e.target.checked })} /></td>
              <td className="p-1 font-mono">{r.order_no}</td><td className="p-1">{r.recipient}</td>
              <td className="p-1 max-w-[18rem] truncate" title={r.product_name}>{r.product_name}</td>
              <td className="p-1 text-right">{r.qty}</td><td className="p-1 font-mono">{r.tracking_no}</td>
              <td className="p-1">{r.courier}</td><td className="p-1">{r.platform}</td>
            </tr>))}</tbody>
        </table>
      </div>
    </div>
  );
}

function OnlineBox({ v, day, busy, run }: { v: DcView; day: string; busy: boolean; run: Run }) {
  const [chk, setChk] = useState<Record<string, boolean>>({});
  const k = (x: { username: string; order_no: string }) => `${x.username}\t${x.order_no}`;
  const miss = v.online.filter(x => !x.in_work);
  const pick = v.online.filter(x => chk[k(x)]);
  return (
    <details open={!!miss.length} className="border rounded-xl">
      <summary className="px-3 py-2 cursor-pointer text-sm font-semibold">
        🛒 온라인몰 직배송으로 지정된 건 {v.online.length}건 · {num(v.online.reduce((s, x) => s + x.amount, 0))}원
        {miss.length ? <span className="text-orange-600"> · ⚠️ 매칭에 안 실림 {miss.length}건</span> : null}
      </summary>
      <div className="p-2 space-y-2">
        {!!miss.length && <div className="text-xs bg-orange-50 text-orange-800 rounded p-2">⚠️ 아직 매칭을 안 한 날이라 청구에 안 실린 건이 있습니다 — <b>매칭</b>을 누르면 실립니다.</div>}
        <table className="w-full text-xs">
          <thead className="bg-gray-50 text-gray-500"><tr>
            <th className="p-1" /><th className="text-left p-1">판매자</th><th className="text-left p-1">주문번호</th><th className="text-left p-1">상품명</th>
            <th className="text-right p-1">수량</th><th className="text-right p-1">단가</th><th className="text-right p-1">청구액</th><th className="p-1">청구 반영</th>
          </tr></thead>
          <tbody>{v.online.map(x => (
            <tr key={k(x)} className="border-t">
              <td className="p-1"><input type="checkbox" checked={!!chk[k(x)]} onChange={e => setChk(m => ({ ...m, [k(x)]: e.target.checked }))} /></td>
              <td className="p-1">{x.name}</td><td className="p-1 font-mono">{x.order_no}</td>
              <td className="p-1 max-w-[16rem] truncate" title={x.product_name}>{x.product_name}</td>
              <td className="p-1 text-right">{x.qty}</td><td className="p-1 text-right">{num(x.unit_price)}</td>
              <td className="p-1 text-right font-semibold">{num(x.amount)}</td>
              <td className="p-1 text-center">{x.in_work ? '✅' : '⚠️'}</td>
            </tr>))}</tbody>
        </table>
        <button disabled={busy || !pick.length} onClick={() => {
          if (!window.confirm(`${pick.length}건 온라인몰 지정을 취소합니다.\n그 주문은 다시 매장 영수증 매칭 대상이 되고 택배비도 다시 붙습니다.`)) return;
          run(async () => {
            const r = await dcov.onlineUnmark(day, pick.map(x => ({ username: x.username, order_no: x.order_no })));
            setChk({});
            return `↩️ 온라인몰 지정 ${r.removed}건 취소`;
          });
        }} className="px-3 py-1.5 rounded-lg border bg-white text-xs disabled:opacity-40">↩️ 선택 {pick.length}건 지정 취소 (매장 구매였다면)</button>
      </div>
    </details>
  );
}

function MoveBox({ day, users, busy, run, onErr }: {
  day: string; users: { username: string; name: string }[]; busy: boolean; run: Run; onErr: (m: string) => void;
}) {
  const [u, setU] = useState('');
  const [dates, setDates] = useState<string[]>([]);
  const [src, setSrc] = useState('');
  const [rows, setRows] = useState<DcSent[]>([]);
  const [chk, setChk] = useState<Record<string, boolean>>({});
  const [to, setTo] = useState(day);
  useEffect(() => { setTo(day); }, [day]);
  useEffect(() => {
    setDates([]); setSrc(''); setRows([]);
    if (u) dcov.dates(u).then(r => { setDates(r.dates); setSrc(r.dates[0] || ''); }).catch(e => onErr(e.message || String(e)));
  }, [u, onErr]);
  const loadRows = useCallback(() => {
    setRows([]); setChk({});
    if (u && src) dcov.sent(src, u).then(r => { setRows(r.rows); setChk(Object.fromEntries(r.rows.map(x => [x.order_no, true]))); })
      .catch(e => onErr(e.message || String(e)));
  }, [u, src, onErr]);
  useEffect(() => { loadRows(); }, [loadRows]);
  const pick = rows.filter(r => chk[r.order_no]).map(r => r.order_no);

  return (
    <details className="border rounded-xl">
      <summary className="px-3 py-2 cursor-pointer text-sm font-semibold">📅 발송 기록 날짜 옮기기 — 잘못된 날로 들어간 건 바로잡기</summary>
      <div className="p-2 space-y-2 text-xs">
        <div className="text-gray-600">일괄발송은 <b>버튼 누른 날</b>을 발송일로 씁니다. 자정을 넘겨 처리하면 다음 날로 들어가 그날 발송건이 0으로 보입니다.
          여기서 날짜만 옮기면 됩니다 — 새로 만들지 않으므로 택배비가 두 번 청구되지 않고, 재고는 건드리지 않습니다.</div>
        <div className="flex flex-wrap items-center gap-2">
          <select value={u} onChange={e => setU(e.target.value)} className="border rounded px-2 py-1">
            <option value="">판매자 선택</option>
            {users.map(x => <option key={x.username} value={x.username}>{x.name}</option>)}
          </select>
          {u && <select value={src} onChange={e => setSrc(e.target.value)} className="border rounded px-2 py-1">
            {!dates.length && <option value="">발송 기록 없음</option>}
            {dates.map(d => <option key={d} value={d}>{d}</option>)}
          </select>}
        </div>
        {!!rows.length && (
          <>
            <table className="w-full">
              <thead className="bg-gray-50 text-gray-500"><tr>
                <th className="p-1" /><th className="text-left p-1">주문번호</th><th className="text-left p-1">수취인</th>
                <th className="text-left p-1">상품명</th><th className="text-left p-1">송장번호</th>
              </tr></thead>
              <tbody>{rows.map(r => (
                <tr key={r.order_no} className="border-t">
                  <td className="p-1"><input type="checkbox" checked={!!chk[r.order_no]} onChange={e => setChk(m => ({ ...m, [r.order_no]: e.target.checked }))} /></td>
                  <td className="p-1 font-mono">{r.order_no}</td><td className="p-1">{r.recipient}</td>
                  <td className="p-1 max-w-[16rem] truncate">{r.product_name}</td><td className="p-1 font-mono">{r.tracking_no}</td>
                </tr>))}</tbody>
            </table>
            <div className="flex flex-wrap items-center gap-2">
              <label>옮길 날짜 <input type="date" value={to} onChange={e => e.target.value && setTo(e.target.value)} className="border rounded px-1 py-0.5" /></label>
              <button disabled={busy || !pick.length || to === src} onClick={() => run(async () => {
                const r = await dcov.move(u, pick, src, to);
                loadRows();
                return `📅 ${r.moved}건을 ${src} → ${to} 로 옮겼습니다.`
                  + (r.merged ? ` (옮길 날짜에 이미 있던 ${r.merged}건은 한 줄로 합쳤습니다 — 택배비 이중청구 방지)` : '');
              })} className="px-3 py-1.5 rounded-lg bg-gray-800 text-white disabled:opacity-40">
                📅 선택 {pick.length}건을 {to}로 옮기기
              </button>
              {to === src && <span className="text-orange-700">같은 날짜로는 옮길 수 없습니다.</span>}
            </div>
          </>)}
      </div>
    </details>
  );
}
