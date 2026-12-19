'use client';
/**
 * 품목 고치기 — 체크한 품목을 재고 보유자 변경 / 영수증 품목으로 / 금액 직접 / 청구에서 빼기.
 *
 * 금액 계산은 전부 파이썬(settle_edit)이 한다. 화면은 미리보기 결과를 보여 주고,
 * 미리보기 때 받은 sig를 그대로 돌려보내 그 사이 재고·정산이 바뀌었으면 저장하지 않는다.
 */
import { useEffect, useMemo, useState } from 'react';
import clsx from 'clsx';
import { billing, EditOptions, EditResult, EditSpec, Item, ReceiptOriginal } from '@/lib/client/billing';
import { num } from '@/lib/fmt';

type Mode = 'stock' | 'receipt' | 'manual' | 'delete';
const MODES: { k: Mode; label: string }[] = [
  { k: 'stock', label: '📦 재고 보유자 변경' },
  { k: 'receipt', label: '🧾 영수증 품목으로' },
  { k: 'manual', label: '✍️ 금액 직접 지정' },
  { k: 'delete', label: '🗑 청구에서 빼기' },
];
/** settle_edit net: stock = 재고 수량(개), dep = 예치금(원) */
const netText = (k: string, who: string, v: number) =>
  k === 'stock' ? `📦 ${who} 재고 ${v > 0 ? '+' : ''}${v}개` : k === 'dep' ? `💳 ${who} 예치금 ${v > 0 ? '+' : ''}${num(v)}원` : `${k} ${who} ${v}`;

export default function ItemEditor({ day, username, items, status, onDone }: {
  day: string; username: string; items: Item[]; status: string; onDone: (msg: string) => void;
}) {
  const [sel, setSel] = useState<Set<number>>(new Set());
  const [mode, setMode] = useState<Mode>('stock');
  const [opt, setOpt] = useState<EditOptions | null>(null);
  // 재고
  const [owner, setOwner] = useState('');
  const [manualOwner, setManualOwner] = useState(false);
  const [amount, setAmount] = useState<string>('');
  const [stockNo, setStockNo] = useState('');
  const [partial, setPartial] = useState(false);
  const [stockQty, setStockQty] = useState(1);
  // 영수증
  const [costcoNo, setCostcoNo] = useState('');
  // 금액 직접
  const [manualAmt, setManualAmt] = useState<string>('');
  const [memo, setMemo] = useState('');
  // 결과
  const [prev, setPrev] = useState<EditResult[] | null>(null);
  const [okBilled, setOkBilled] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState('');

  const picked = items.filter(x => sel.has(x.id));
  const single = picked.length === 1 ? picked[0] : null;
  const nosKey = useMemo(() => Array.from(new Set(picked.map(x => x.product_no).filter(Boolean))).sort().join(','), [picked]);

  useEffect(() => { setPrev(null); setErr(''); }, [sel, mode, owner, manualOwner, amount, stockNo, partial, stockQty, costcoNo, manualAmt, memo]);
  useEffect(() => {
    if (!picked.length || mode === 'delete') return;
    let off = false;
    billing.editOptions(day, username, nosKey ? nosKey.split(',') : [])
      .then(r => { if (!off) setOpt(r); }).catch(e => !off && setErr(e.message || String(e)));
    return () => { off = true; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [day, username, nosKey, mode, picked.length > 0]);

  const rc = opt?.receipt.find(r => r.costco_no === costcoNo);
  const toggle = (id: number) => setSel(s => { const n = new Set(s); n.has(id) ? n.delete(id) : n.add(id); return n; });

  const specs = (): EditSpec[] | string => {
    if (!picked.length) return '품목을 체크하세요';
    if (mode === 'stock') {
      if (!owner) return '재고 보유자를 고르세요';
      if (partial) {
        if (!single) return '일부만 재고에서 나감은 품목 하나씩 고칩니다';
        if (!rc) return '나머지를 청구할 그날 영수증 품목을 고르세요';
        if (stockQty < 0 || stockQty >= single.qty) return `재고에서 나간 수량은 0~${single.qty - 1}개입니다`;
      }
      return picked.map(x => ({
        id: x.id, mode: 'stock', owner, manual: manualOwner,
        amount: single && amount !== '' ? Math.max(0, Number(amount) || 0) : null,
        stock_no: single ? stockNo.trim() : '',
        ...(partial && single && rc ? {
          stock_qty: stockQty, costco_no: rc.costco_no, unit_price: rc.price, receipt_qty: rc.qty,
        } : {}),
      }));
    }
    if (mode === 'receipt') {
      if (!rc) return '그날 영수증 품목을 고르세요';
      return picked.map(x => ({ id: x.id, mode: 'receipt', costco_no: rc.costco_no, unit_price: rc.price, receipt_qty: rc.qty }));
    }
    if (mode === 'manual') {
      if (manualAmt === '') return '금액을 넣으세요';
      if (!memo.trim()) return '사유를 적으세요';
      return picked.map(x => ({ id: x.id, mode: 'manual', amount: Math.max(0, Number(manualAmt) || 0), memo: memo.trim() }));
    }
    return [];
  };

  const run = async (fn: () => Promise<void>) => {
    setBusy(true); setErr('');
    try { await fn(); } catch (e: any) { setErr(e.message || String(e)); } finally { setBusy(false); }
  };
  const doPreview = () => run(async () => {
    const sp = specs(); if (typeof sp === 'string') { setErr(sp); return; }
    setPrev((await billing.editPreview(day, username, sp)).rows);
  });
  const needBilledOk = status === 'billed' || status === 'paid';
  const doApply = () => run(async () => {
    const sp = specs(); if (typeof sp === 'string' || !prev) return;
    const r = await billing.editApply(day, username, sp, prev.map(x => x.sig || ''));
    setSel(new Set()); setPrev(null);
    onDone(`품목 ${r.rows.length}개 고침 · 청구액 ${r.change >= 0 ? '+' : ''}${num(r.change)}원`);
  });
  const doDelete = () => run(async () => {
    if (!window.confirm(`체크한 ${picked.length}개 품목을 청구에서 뺍니다. 그 주문은 영수증 정산에서 다시 매칭 대상이 됩니다.`)) return;
    const r = await billing.itemsDelete(day, username, picked.map(x => x.id));
    setSel(new Set());
    onDone(`품목 ${r.deleted}개를 청구에서 뺐습니다`);
  });
  const prevErr = prev?.some(x => x.err);

  return (
    <div className="space-y-2">
      <div className="overflow-x-auto">
        <table className="w-full text-xs bg-white rounded border">
          <thead className="bg-gray-100 text-gray-600">
            <tr>
              <th className="p-1.5 w-6"><input type="checkbox" checked={items.length > 0 && sel.size === items.length}
                onChange={() => setSel(s => s.size === items.length ? new Set() : new Set(items.map(x => x.id)))} /></th>
              <th className="p-1.5 text-left">근거</th><th className="p-1.5 text-left">상품명</th>
              <th className="p-1.5 text-left">코스트코번호</th><th className="p-1.5 text-right">수량</th>
              <th className="p-1.5 text-right">정가</th><th className="p-1.5 text-right">할인(팩당)</th>
              <th className="p-1.5 text-right">팩단가</th><th className="p-1.5 text-right">금액</th>
              <th className="p-1.5 text-left hidden md:table-cell">주문번호</th>
            </tr>
          </thead>
          <tbody>
            {items.map(x => (
              <tr key={x.id} className={clsx('border-t', sel.has(x.id) && 'bg-blue-50')}>
                <td className="p-1.5 text-center"><input type="checkbox" checked={sel.has(x.id)} onChange={() => toggle(x.id)} /></td>
                <td className="p-1.5 whitespace-nowrap">{x.source}</td>
                <td className="p-1.5 min-w-[180px]">{x.product_name}{x.memo && <span className="text-gray-400"> · {x.memo}</span>}</td>
                <td className="p-1.5">{x.product_no}</td>
                <td className="p-1.5 text-right">{x.qty}</td>
                <td className="p-1.5 text-right">{x.list_price ? num(x.list_price) : '—'}</td>
                <td className="p-1.5 text-right">{x.discount_per_pack ? num(x.discount_per_pack) : ''}</td>
                <td className="p-1.5 text-right">{num(x.unit_price)}</td>
                <td className="p-1.5 text-right font-medium">{num(x.amount)}</td>
                <td className="p-1.5 text-gray-500 hidden md:table-cell">{x.order_no}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {picked.length > 0 && (
        <div className="bg-white border rounded-lg p-3 space-y-2 text-xs">
          <div className="font-medium">✏️ 체크한 {picked.length}개 품목 고치기</div>
          <div className="flex flex-wrap gap-1">
            {MODES.map(m => (
              <button key={m.k} onClick={() => setMode(m.k)}
                className={clsx('px-2 py-1 rounded border', mode === m.k ? 'bg-primary text-white border-primary' : 'bg-white')}>
                {m.label}
              </button>
            ))}
          </div>

          {mode === 'stock' && (
            <div className="space-y-2">
              <div className="flex flex-wrap items-center gap-2">
                <span>재고 보유자</span>
                <select value={owner} onChange={e => setOwner(e.target.value)} className="border rounded px-2 py-1">
                  <option value="">— 고르세요 —</option>
                  {(manualOwner ? (opt?.users || []).map(u => ({ owner: u.username, name: u.name, qty_left: -1, unit_cost: 0 }))
                    : (opt?.holders || [])).map(h => (
                    <option key={h.owner} value={h.owner}>
                      {h.name}{h.qty_left >= 0 ? ` · 남은 ${h.qty_left}개${h.unit_cost ? ` · ${num(h.unit_cost)}원` : ''}` : ''}
                    </option>
                  ))}
                </select>
                <label className="flex items-center gap-1">
                  <input type="checkbox" checked={manualOwner} onChange={e => { setManualOwner(e.target.checked); setOwner(''); }} />
                  장부에 없는 사람도 고르기(빌려 출고)
                </label>
              </div>
              {!manualOwner && opt && !opt.holders.length && (
                <div className="text-amber-700">이 상품번호 재고를 가진 사람이 장부에 없습니다. 실제로 재고에서 나갔으면 위 칸을 켜서 보유자를 고르세요.</div>
              )}
              {single && (
                <div className="flex flex-wrap items-center gap-2">
                  <span>청구액 직접 적기</span>
                  <input type="number" min={0} value={amount} placeholder="비우면 자동" onChange={e => setAmount(e.target.value)}
                    className="w-28 border rounded px-1 py-0.5 text-right" />
                  <span>재고 상품번호</span>
                  <input value={stockNo} placeholder={single.product_no || '그대로'} onChange={e => setStockNo(e.target.value)}
                    className="w-28 border rounded px-1 py-0.5" />
                </div>
              )}
              {single && single.qty > 1 && (
                <div className="space-y-1">
                  <label className="flex items-center gap-1">
                    <input type="checkbox" checked={partial} onChange={e => setPartial(e.target.checked)} />
                    일부만 재고에서 나감 (나머지는 그날 영수증에서 산 것)
                  </label>
                  {partial && (
                    <div className="flex flex-wrap items-center gap-2 pl-5">
                      <span>재고에서 나간 수량</span>
                      <input type="number" min={0} max={single.qty - 1} value={stockQty}
                        onChange={e => setStockQty(Math.max(0, Number(e.target.value) || 0))} className="w-16 border rounded px-1 py-0.5 text-right" />
                      <span>/ {single.qty}개 · 나머지 {Math.max(0, single.qty - stockQty)}개는</span>
                      <ReceiptPick opt={opt} value={costcoNo} onChange={setCostcoNo} />
                    </div>
                  )}
                </div>
              )}
            </div>
          )}

          {mode === 'receipt' && (
            <div className="flex flex-wrap items-center gap-2">
              <span>그날 영수증 품목</span>
              <ReceiptPick opt={opt} value={costcoNo} onChange={setCostcoNo} />
            </div>
          )}

          {mode === 'manual' && (
            <div className="flex flex-wrap items-center gap-2">
              <span>품목당 청구액</span>
              <input type="number" min={0} value={manualAmt} onChange={e => setManualAmt(e.target.value)}
                className="w-28 border rounded px-1 py-0.5 text-right" />
              <span>사유</span>
              <input value={memo} onChange={e => setMemo(e.target.value)} placeholder="예: 판매자와 합의한 금액"
                className="flex-1 min-w-[160px] border rounded px-1 py-0.5" />
            </div>
          )}

          {mode === 'delete' ? (
            <div className="space-y-1">
              <div className="text-gray-600">청구서에서 이 품목을 지웁니다. 재고 차감·보유자 적립은 따라서 되돌아가지 않으니, 재고에서 나간 품목은 먼저 다른 처리로 고치세요.</div>
              <button disabled={busy} onClick={doDelete} className="px-3 py-1.5 rounded border border-red-300 text-red-700 bg-white disabled:opacity-40">
                🗑 {picked.length}개 청구에서 빼기
              </button>
            </div>
          ) : (
            <div className="flex flex-wrap items-center gap-2">
              <button disabled={busy} onClick={doPreview} className="px-3 py-1.5 rounded border bg-white disabled:opacity-40">🔍 미리보기</button>
              {prev && !prevErr && (
                <>
                  {needBilledOk && (
                    <label className="flex items-center gap-1 text-amber-700">
                      <input type="checkbox" checked={okBilled} onChange={e => setOkBilled(e.target.checked)} />
                      이미 {status === 'paid' ? '입금완료' : '청구'}된 날입니다 — 금액이 바뀌는 것을 확인했습니다
                    </label>
                  )}
                  <button disabled={busy || (needBilledOk && !okBilled)} onClick={doApply}
                    className="px-3 py-1.5 rounded border border-primary bg-primary text-white disabled:opacity-40">✔ 저장</button>
                </>
              )}
            </div>
          )}

          {err && <div className="text-red-600 whitespace-pre-wrap">❌ {err}</div>}
          {prev && (
            <table className="w-full border bg-gray-50">
              <thead className="text-gray-600"><tr>
                <th className="p-1 text-left">품목</th><th className="p-1 text-left">처리</th>
                <th className="p-1 text-right">전</th><th className="p-1 text-right">후</th><th className="p-1 text-left">함께 바뀌는 것</th>
              </tr></thead>
              <tbody>
                {prev.map(r => (
                  <tr key={r.id} className="border-t align-top">
                    {r.err ? <td colSpan={5} className="p-1 text-red-600">❌ #{r.id} {r.err}</td> : (
                      <>
                        <td className="p-1">{r.name}</td>
                        <td className="p-1">{r.what}{r.warn?.map((w, i) => <div key={i} className="text-amber-700">⚠️ {w}</div>)}</td>
                        <td className="p-1 text-right">{num(r.before || 0)}</td>
                        <td className="p-1 text-right font-medium">{num(r.after || 0)}</td>
                        <td className="p-1">{(r.net || []).filter(n => n.v).map((n, i) => (
                          <div key={i}>{netText(n.kind, n.who, n.v)}</div>
                        ))}</td>
                      </>
                    )}
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      )}
    </div>
  );
}

function ReceiptPick({ opt, value, onChange }: { opt: EditOptions | null; value: string; onChange: (v: string) => void }) {
  if (opt && !opt.receipt.length) return <span className="text-amber-700">그날 영수증 품목이 없습니다</span>;
  return (
    <select value={value} onChange={e => onChange(e.target.value)} className="border rounded px-2 py-1 max-w-[320px]">
      <option value="">— 영수증 품목 —</option>
      {(opt?.receipt || []).map(r => (
        <option key={r.costco_no} value={r.costco_no}>{r.costco_no} · {r.name} · {r.qty}개 · {num(r.price)}원</option>
      ))}
    </select>
  );
}

/** 🧾 그날 영수증 원본 — 이 판매자 청구에 붙은 줄(mine)이 위로 온다. */
export function ReceiptOriginalView({ day, username }: { day: string; username: string }) {
  const [d, setD] = useState<ReceiptOriginal | null>(null);
  const [err, setErr] = useState('');
  useEffect(() => {
    billing.receiptOriginal(day, username).then(setD).catch(e => setErr(e.message || String(e)));
  }, [day, username]);
  if (err) return <div className="text-xs text-red-600">❌ {err}</div>;
  if (!d) return <div className="text-xs text-gray-500">불러오는 중…</div>;
  if (!d.receipts.some(r => r.rows.length)) return <div className="text-xs text-gray-500">영수증 원본이 없습니다.</div>;
  return (
    <div className="space-y-2">
      {d.receipts.map(r => (
        <div key={r.receipt_date} className="overflow-x-auto">
          <div className="text-xs font-medium mb-1">🧾 {r.receipt_date} 영수증 · {r.rows.length}줄 · 합계 {num(r.rows.reduce((a, x) => a + x.amount, 0))}원</div>
          <table className="w-full text-xs bg-white border">
            <thead className="bg-gray-100 text-gray-600"><tr>
              <th className="p-1 text-left">번호</th><th className="p-1 text-left">품목</th><th className="p-1 text-right">수량</th>
              <th className="p-1 text-right">이 판매자</th><th className="p-1 text-right">정가</th><th className="p-1 text-right">할인</th>
              <th className="p-1 text-right">단가</th><th className="p-1 text-right">금액</th>
            </tr></thead>
            <tbody>
              {r.rows.map((x, i) => (
                <tr key={i} className={clsx('border-t', x.mine > 0 && 'bg-blue-50')}>
                  <td className="p-1">{x.product_no}</td><td className="p-1">{x.name}</td>
                  <td className="p-1 text-right">{x.qty}</td><td className="p-1 text-right font-medium">{x.mine || ''}</td>
                  <td className="p-1 text-right">{x.list_price ? num(x.list_price) : ''}</td>
                  <td className="p-1 text-right">{x.discount ? num(x.discount) : ''}</td>
                  <td className="p-1 text-right">{num(x.unit_price)}</td><td className="p-1 text-right">{num(x.amount)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ))}
    </div>
  );
}
