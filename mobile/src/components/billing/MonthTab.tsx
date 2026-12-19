'use client';
/**
 * 📆 월별 정리 — 판매자별 그달 청구·입금·발송건, 온라인몰 직배송 차액, 한 사람의 일별·예치금·품목.
 * 계산서는 월 단위로 끊기므로 그 근거를 한 화면에서 본다.
 */
import { useEffect, useState } from 'react';
import clsx from 'clsx';
import { ChevronDown, ChevronRight } from 'lucide-react';
import { billing, MonthResp, MonthUser } from '@/lib/client/billing';
import { useUrlState } from '@/hooks/useUrlState';
import { num } from '@/lib/fmt';

function thisMonth() {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`;
}
const PAY: Record<string, string> = { deposit: '💳 예치금', account: '🏦 계좌입금', unpaid: '🔴 미입금', draft: '⚪ 청구 전' };
const ST: Record<string, string> = { draft: '정산완료', billed: '청구됨', paid: '입금완료' };

export default function MonthTab({ onGoDay }: { onGoDay?: (d: string) => void }) {
  const [ym, setYm] = useUrlState('ym', thisMonth());
  const [pick, setPick] = useUrlState('mu', '');
  const [data, setData] = useState<MonthResp | null>(null);
  const [err, setErr] = useState('');
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    setLoading(true); setErr(''); setData(null);
    billing.month(ym).then(setData).catch(e => setErr(e.message || String(e))).finally(() => setLoading(false));
  }, [ym]);

  const rows = data?.rows || [];
  const tot = (k: 'total' | 'paid' | 'unpaid' | 'ship') => rows.reduce((a, r) => a + r[k], 0);
  return (
    <div className="space-y-4">
      <div className="flex items-center gap-2">
        <input type="month" value={ym} onChange={e => e.target.value && setYm(e.target.value)}
          className="border rounded-lg px-3 py-2 text-sm bg-white" />
        {loading && <span className="text-xs text-gray-500">발송건수까지 세는 중…</span>}
      </div>
      {err && <div className="bg-red-50 text-red-700 p-3 rounded-lg text-sm">❌ {err}</div>}
      {data && !rows.length && <div className="bg-white rounded-xl p-6 text-center text-sm text-gray-500 border">{ym} 정산 내역이 없습니다.</div>}

      {rows.length > 0 && (
        <div className="bg-white rounded-xl border overflow-x-auto">
          <table className="w-full text-sm">
            <thead className="bg-gray-50 text-gray-600 text-xs"><tr>
              <th className="p-2 text-left">판매자</th><th className="p-2 text-right">청구액(물건값)</th>
              <th className="p-2 text-right">입금완료</th><th className="p-2 text-right">미입금</th>
              <th className="p-2 text-right">택배 발송건</th><th className="p-2 text-right">정산일수</th>
            </tr></thead>
            <tbody>
              {rows.map(r => (
                <tr key={r.username} onClick={() => setPick(pick === r.username ? '' : r.username)}
                  className={clsx('border-t cursor-pointer hover:bg-gray-50', pick === r.username && 'bg-blue-50')}>
                  <td className="p-2 font-medium">{r.name}</td><td className="p-2 text-right">{num(r.total)}</td>
                  <td className="p-2 text-right">{num(r.paid)}</td>
                  <td className={clsx('p-2 text-right', r.unpaid > 0 && 'text-red-600')}>{num(r.unpaid)}</td>
                  <td className="p-2 text-right">{num(r.ship)}</td><td className="p-2 text-right">{r.days}</td>
                </tr>
              ))}
              <tr className="border-t bg-gray-50 font-semibold">
                <td className="p-2">— 합계 —</td><td className="p-2 text-right">{num(tot('total'))}</td>
                <td className="p-2 text-right">{num(tot('paid'))}</td><td className="p-2 text-right">{num(tot('unpaid'))}</td>
                <td className="p-2 text-right">{num(tot('ship'))}</td><td></td>
              </tr>
            </tbody>
          </table>
          <div className="text-xs text-gray-500 p-2">
            👆 판매자 행을 누르면 아래에 일별 내역·예치금·품목이 나옵니다. 택배비·포장비는 이 청구에 없습니다(별도 청구).
            택배 발송건은 주문번호 기준이며 온라인몰 직배송은 빠집니다.
          </div>
        </div>
      )}

      {data && <Online ym={ym} data={data} />}
      {pick && rows.some(r => r.username === pick) && <UserMonth ym={ym} username={pick} onGoDay={onGoDay} />}
    </div>
  );
}

function Online({ ym, data }: { ym: string; data: MonthResp }) {
  const [actual, setActual] = useState<string>(String(data.online_actual || ''));
  const [saved, setSaved] = useState(data.online_actual);
  const [err, setErr] = useState('');
  useEffect(() => { setActual(String(data.online_actual || '')); setSaved(data.online_actual); }, [data]);
  const tot = data.online.reduce((a, r) => a + r.amount, 0);
  const diff = saved - tot;
  const save = async () => {
    setErr('');
    try { const v = Math.max(0, Number(actual) || 0); await billing.monthOnlineActual(ym, v); setSaved(v); }
    catch (e: any) { setErr(e.message || String(e)); }
  };
  const byDay: Record<string, number> = {};
  data.online.forEach(r => { byDay[r.settle_date] = (byDay[r.settle_date] || 0) + r.amount; });
  return (
    <div className="bg-white rounded-xl border p-3 space-y-2 text-sm">
      <div className="font-medium">🛒 온라인몰 직배송 — {ym}</div>
      <div className="flex flex-wrap items-end gap-4">
        <div><div className="text-xs text-gray-500">정산에 잡힌 금액</div><div className="font-bold">{num(tot)}원 <span className="text-xs font-normal">{data.online.length}건</span></div></div>
        <div>
          <div className="text-xs text-gray-500">실제 온라인몰 결제액(카드 명세서 합계)</div>
          <input type="number" min={0} step={1000} value={actual} onChange={e => setActual(e.target.value)} onBlur={save}
            className="w-36 border rounded px-2 py-1 text-right" />
          <button onClick={save} className="ml-1 text-xs px-2 py-1 border rounded">저장</button>
        </div>
        {saved > 0 && <div><div className="text-xs text-gray-500">차액 (실제 − 정산)</div><div className="font-bold">{num(diff)}원</div></div>}
      </div>
      {err && <div className="text-xs text-red-600">❌ {err}</div>}
      {saved > 0 && diff > 0 && (
        <div className="bg-red-50 text-red-700 p-2 rounded text-xs">⚠️ {num(diff)}원이 정산에 안 잡혀 있습니다. 온라인몰로 지정하지 않은 주문이 있거나 단가를 낮게 넣은 건이 있습니다.
          영수증 정산에서 그 날짜를 열어 송장등록 안 된 주문 또는 영수증에 없는 발송건에서 온라인몰로 지정하세요.</div>
      )}
      {saved > 0 && diff < 0 && <div className="bg-amber-50 text-amber-800 p-2 rounded text-xs">⚠️ 정산이 실제 결제액보다 {num(-diff)}원 많습니다. 단가를 높게 넣었거나 온라인몰이 아닌 건을 지정했을 수 있습니다.</div>}
      {saved > 0 && diff === 0 && <div className="bg-green-50 text-green-800 p-2 rounded text-xs">✅ 실제 결제액과 정산 금액이 일치합니다.</div>}
      {data.online.length > 0 ? (
        <div className="overflow-x-auto">
          <table className="w-full text-xs">
            <thead className="bg-gray-50 text-gray-600"><tr>
              <th className="p-1 text-left">정산일</th><th className="p-1 text-left">판매자</th><th className="p-1 text-left">주문번호</th>
              <th className="p-1 text-left">수취인</th><th className="p-1 text-left">상품명</th><th className="p-1 text-right">수량</th>
              <th className="p-1 text-right">단가</th><th className="p-1 text-right">청구액</th><th className="p-1 text-left">메모</th>
            </tr></thead>
            <tbody>
              {data.online.map((r, i) => (
                <tr key={i} className="border-t">
                  <td className="p-1">{r.settle_date}</td><td className="p-1">{r.name}</td><td className="p-1">{r.order_no}</td>
                  <td className="p-1">{r.recipient}</td><td className="p-1">{r.product_name}</td><td className="p-1 text-right">{r.qty}</td>
                  <td className="p-1 text-right">{num(r.unit_price)}</td><td className="p-1 text-right">{num(r.amount)}</td><td className="p-1">{r.memo}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <div className="text-xs text-gray-500 mt-1">날짜별 — {Object.entries(byDay).sort().map(([d, v]) => `${d} ${num(v)}원`).join(' · ')} · 이 건들은 택배비·포장비에서 제외됩니다.</div>
        </div>
      ) : <div className="text-xs text-gray-500">이 달에 온라인몰로 지정된 건이 없습니다.</div>}
    </div>
  );
}

function UserMonth({ ym, username, onGoDay }: { ym: string; username: string; onGoDay?: (d: string) => void }) {
  const [d, setD] = useState<MonthUser | null>(null);
  const [err, setErr] = useState('');
  const [showItems, setShowItems] = useState(false);
  const [group, setGroup] = useState(false);
  useEffect(() => {
    setD(null); setErr('');
    billing.monthUser(ym, username).then(setD).catch(e => setErr(e.message || String(e)));
  }, [ym, username]);
  if (err) return <div className="bg-red-50 text-red-700 p-3 rounded-lg text-sm">❌ {err}</div>;
  if (!d) return <div className="text-sm text-gray-500">불러오는 중…</div>;
  const unpaid = d.days.filter(x => x.status === 'billed').reduce((a, x) => a + x.total, 0);
  const draft = d.days.filter(x => x.status === 'draft').reduce((a, x) => a + x.total, 0);
  const sum = (k: 'item_count' | 'total' | 'paid_amount' | 'ship') => d.days.reduce((a, x) => a + x[k], 0);
  const byP: Record<string, { qty: number; amount: number }> = {};
  d.items.forEach(x => { const e = byP[x.product_name] ||= { qty: 0, amount: 0 }; e.qty += x.qty; e.amount += x.amount; });
  const csv = () => {
    const head = ['정산일', '근거', '상품명', '코스트코번호', '수량', '팩단가', '금액', '주문번호'];
    const esc = (v: string | number) => `"${String(v).replace(/"/g, '""')}"`;
    const body = d.items.map(x => [x.settle_date, x.source, x.product_name, x.product_no, x.qty, x.unit_price, x.amount, x.order_no].map(esc).join(','));
    const blob = new Blob(['﻿' + [head.join(','), ...body].join('\n')], { type: 'text/csv' });
    const a = document.createElement('a'); a.href = URL.createObjectURL(blob); a.download = `정산내역_${username}_${ym}.csv`; a.click();
    URL.revokeObjectURL(a.href);
  };
  return (
    <div className="bg-white rounded-xl border p-3 space-y-3 text-sm">
      <div className="font-medium">🔎 {d.name} · {ym} · 정산 {d.days.length}일
        {unpaid > 0 && <span className="text-red-600"> · 🔴 미입금 {num(unpaid)}원</span>}
        {draft > 0 && <span className="text-gray-600"> · ⚪ 아직 청구 안 함 {num(draft)}원</span>}
      </div>
      {d.days.length > 0 ? (
        <div className="overflow-x-auto">
          <table className="w-full text-xs">
            <thead className="bg-gray-50 text-gray-600"><tr>
              <th className="p-1 text-left">정산일</th><th className="p-1 text-left">상태</th><th className="p-1 text-left">결제</th>
              <th className="p-1 text-right">품목</th><th className="p-1 text-right">청구액</th><th className="p-1 text-right">입금액</th>
              <th className="p-1 text-right">발송건</th><th className="p-1 text-left">청구일시</th><th className="p-1 text-left">입금일시</th>
            </tr></thead>
            <tbody>
              {d.days.map(x => (
                <tr key={x.settle_date} className="border-t">
                  <td className="p-1">{onGoDay ? <button className="text-blue-600 underline" onClick={() => onGoDay(x.settle_date)}>{x.settle_date}</button> : x.settle_date}</td>
                  <td className="p-1">{ST[x.status] || x.status}</td><td className="p-1">{PAY[x.pay]}</td>
                  <td className="p-1 text-right">{x.item_count}</td><td className="p-1 text-right">{num(x.total)}</td>
                  <td className="p-1 text-right">{x.paid_amount ? num(x.paid_amount) : ''}</td><td className="p-1 text-right">{x.ship || ''}</td>
                  <td className="p-1 text-gray-500">{x.billed_at}</td><td className="p-1 text-gray-500">{x.paid_at}</td>
                </tr>
              ))}
              <tr className="border-t bg-gray-50 font-semibold">
                <td className="p-1">— 합계 —</td><td></td><td></td>
                <td className="p-1 text-right">{sum('item_count')}</td><td className="p-1 text-right">{num(sum('total'))}</td>
                <td className="p-1 text-right">{num(sum('paid_amount'))}</td><td className="p-1 text-right">{sum('ship')}</td><td></td><td></td>
              </tr>
            </tbody>
          </table>
        </div>
      ) : <div className="text-xs text-gray-500">이 달에 정산 내역이 없습니다.</div>}

      <div>
        <div className="font-medium text-xs mb-1">💳 예치금 · 입금</div>
        <div className="grid grid-cols-2 md:grid-cols-4 gap-2 text-xs">
          <Mini label="이달 예치 입금" v={d.deposit.charged} /><Mini label="이달 예치금 차감" v={d.deposit.spent} />
          <Mini label="이달 계좌입금" v={d.deposit.account} /><Mini label="현재 잔액(오늘 기준)" v={d.deposit.balance} sub={`이달 증감 ${num(d.deposit.net)}원`} />
        </div>
        {d.ledger.length > 0 ? (
          <table className="w-full text-xs mt-2">
            <thead className="bg-gray-50 text-gray-600"><tr>
              <th className="p-1 text-left">날짜</th><th className="p-1 text-left">구분</th><th className="p-1 text-right">금액</th>
              <th className="p-1 text-left">정산일</th><th className="p-1 text-left">메모</th><th className="p-1 text-left">처리자</th>
            </tr></thead>
            <tbody>{d.ledger.map((r, i) => (
              <tr key={i} className="border-t">
                <td className="p-1">{r.tx_date}</td><td className="p-1">{r.kind}</td>
                <td className={clsx('p-1 text-right', r.amount < 0 && 'text-red-600')}>{num(r.amount)}</td>
                <td className="p-1">{r.settle_date}</td><td className="p-1">{r.memo}</td><td className="p-1 text-gray-500">{r.by}</td>
              </tr>
            ))}</tbody>
          </table>
        ) : <div className="text-xs text-gray-500 mt-1">{ym}에 예치금 움직임이 없습니다.</div>}
      </div>

      <div>
        <button onClick={() => setShowItems(!showItems)} className="text-xs text-blue-600 inline-flex items-center">
          {showItems ? <ChevronDown size={14} /> : <ChevronRight size={14} />} 📦 품목 내역 ({d.items.length}줄 · {num(d.items.reduce((a, x) => a + x.amount, 0))}원 · 상품 {Object.keys(byP).length}종)
        </button>
        {showItems && (
          <div className="mt-2 space-y-2">
            <div className="flex gap-3 text-xs">
              <label className="flex items-center gap-1"><input type="checkbox" checked={group} onChange={e => setGroup(e.target.checked)} />상품별로 묶어 보기</label>
              <button onClick={csv} className="px-2 py-0.5 border rounded">📥 품목 내역 CSV</button>
            </div>
            <div className="overflow-x-auto">
              {group ? (
                <table className="w-full text-xs">
                  <thead className="bg-gray-50 text-gray-600"><tr><th className="p-1 text-left">상품명</th><th className="p-1 text-right">수량</th><th className="p-1 text-right">금액</th></tr></thead>
                  <tbody>{Object.entries(byP).sort((a, b) => b[1].amount - a[1].amount).map(([k, v]) => (
                    <tr key={k} className="border-t"><td className="p-1">{k}</td><td className="p-1 text-right">{v.qty}</td><td className="p-1 text-right">{num(v.amount)}</td></tr>
                  ))}</tbody>
                </table>
              ) : (
                <table className="w-full text-xs">
                  <thead className="bg-gray-50 text-gray-600"><tr>
                    <th className="p-1 text-left">정산일</th><th className="p-1 text-left">근거</th><th className="p-1 text-left">상품명</th>
                    <th className="p-1 text-left">번호</th><th className="p-1 text-right">수량</th><th className="p-1 text-right">팩단가</th>
                    <th className="p-1 text-right">금액</th><th className="p-1 text-left">주문번호</th>
                  </tr></thead>
                  <tbody>{d.items.map((x, i) => (
                    <tr key={i} className="border-t">
                      <td className="p-1">{x.settle_date}</td><td className="p-1">{x.source}</td><td className="p-1">{x.product_name}</td>
                      <td className="p-1">{x.product_no}</td><td className="p-1 text-right">{x.qty}</td><td className="p-1 text-right">{num(x.unit_price)}</td>
                      <td className="p-1 text-right">{num(x.amount)}</td><td className="p-1 text-gray-500">{x.order_no}</td>
                    </tr>
                  ))}</tbody>
                </table>
              )}
            </div>
          </div>
        )}
      </div>
    </div>
  );
}

function Mini({ label, v, sub }: { label: string; v: number; sub?: string }) {
  return (
    <div className="border rounded p-2">
      <div className="text-gray-500">{label}</div>
      <div className={clsx('font-bold', v < 0 && 'text-red-600')}>{num(v)}원</div>
      {sub && <div className="text-gray-500">{sub}</div>}
    </div>
  );
}
