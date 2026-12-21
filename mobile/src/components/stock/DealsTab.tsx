'use client';
/**
 * 📢 공지 · 🏷 할인제품(대량구매) · ✅ 요청 승인·입고 — Streamlit 재고 관리 앞 세 탭을 옮겼다.
 * 관리자: 공지 등록·숨김·삭제 / 할인제품 등록·마감·삭제 / 요청 승인·거절 / 입고.
 * 판매자: 진행 중 할인제품에 요청 + 내 요청 내역.
 * 규칙은 파이썬 stock_ops(notice_* / deal_* / request_*)에 있다.
 */
import { useCallback, useEffect, useState } from 'react';
import clsx from 'clsx';
import { RefreshCw } from 'lucide-react';
import { stock, StNotice, StDeal, StDealReq, StDealProduct } from '@/lib/client/stock';
import { num } from '@/lib/fmt';

const today = () => {
  const d = new Date(Date.now() + 9 * 3600 * 1000);
  return d.toISOString().slice(0, 10);
};
const REQ_LABEL: Record<string, string> = { PENDING: '⏳ 승인 대기', APPROVED: '✅ 승인', REJECTED: '❌ 거절' };
const DEAL_ICON: Record<string, string> = { OPEN: '🟢', CLOSED: '⚪', PURCHASED: '📦' };
const inp = 'border rounded px-2 py-1.5 w-full';
const btn = 'px-3 py-1.5 rounded border text-sm disabled:opacity-50';
const pri = 'px-3 py-1.5 rounded bg-blue-600 text-white text-sm font-bold disabled:opacity-50';

function Box({ title, children, right }: { title: string; children: React.ReactNode; right?: React.ReactNode }) {
  return (
    <section className="bg-white rounded-xl border p-3 space-y-2">
      <div className="flex items-center gap-2"><b>{title}</b><div className="ml-auto">{right}</div></div>
      {children}
    </section>
  );
}

export default function DealsTab({ admin }: { admin: boolean }) {
  const [err, setErr] = useState('');
  const [msg, setMsg] = useState('');
  const [sub, setSub] = useState<'notice' | 'deal' | 'req'>('deal');
  // 아래 목록들이 useCallback 의존성으로 쓰므로 매번 새로 만들면 무한 재조회된다
  const say = useCallback((m: string) => { setMsg(m); setErr(''); }, []);
  const fail = useCallback((e: any) => { setErr(e?.message || String(e)); setMsg(''); }, []);

  return (
    <div className="space-y-3 text-sm">
      {admin && (
        <div className="flex gap-1 bg-gray-100 rounded-lg p-1 w-fit">
          {([['notice', '📢 공지사항'], ['deal', '🏷 할인제품 등록'], ['req', '✅ 요청 승인·입고']] as const).map(([k, l]) => (
            <button key={k} onClick={() => { setSub(k); setMsg(''); setErr(''); }}
              className={clsx('px-3 py-1.5 rounded-md', sub === k ? 'bg-white shadow font-bold' : 'text-gray-600')}>{l}</button>
          ))}
        </div>
      )}
      {err && <div className="bg-red-50 text-red-700 p-2 rounded">❌ {err}</div>}
      {msg && <div className="bg-green-50 text-green-800 p-2 rounded">{msg}</div>}
      {admin && sub === 'notice' && <Notices say={say} fail={fail} />}
      {admin && sub === 'deal' && <AdminDeals say={say} fail={fail} />}
      {admin && sub === 'req' && <AdminRequests say={say} fail={fail} />}
      {!admin && <UserDeals say={say} fail={fail} />}
    </div>
  );
}

type Cb = { say: (m: string) => void; fail: (e: any) => void };

// ── 📢 공지사항 (관리자) ────────────────────────────────────
function Notices({ say, fail }: Cb) {
  const [rows, setRows] = useState<StNotice[] | null>(null);
  const [levels, setLevels] = useState<Record<string, [string, string]>>({});
  const [f, setF] = useState({ title: '', body: '', level: 'info', pinned: false, ends_at: '', noEnd: true });
  const [busy, setBusy] = useState(false);
  const load = useCallback(() => {
    stock.notices().then(r => { setRows(r.rows); setLevels(r.levels); }).catch(fail);
  }, [fail]);
  useEffect(() => { load(); }, [load]);

  const add = async () => {
    if (!f.title.trim()) return fail('제목을 입력하세요');
    if (!f.noEnd && !f.ends_at) return fail('표시 종료일을 고르거나 「종료일 없음」을 체크하세요');
    setBusy(true);
    try {
      await stock.noticeAdd({ title: f.title, body: f.body, level: f.level, pinned: f.pinned, ends_at: f.noEnd ? '' : f.ends_at });
      say('등록 완료 — 사용자 홈에 노출됩니다.' + (f.noEnd ? '' : ` (${f.ends_at}까지)`));
      setF({ title: '', body: '', level: 'info', pinned: false, ends_at: '', noEnd: true });
      load();
    } catch (e) { fail(e); } finally { setBusy(false); }
  };
  const act = async (fn: () => Promise<unknown>) => { try { await fn(); load(); } catch (e) { fail(e); } };

  return (
    <>
      <Box title="📢 공지 등록">
        <div className="text-xs text-gray-500">등록하면 모든 사용자 홈 상단에 바로 뜹니다. 할인제품과는 별개인 일반 알림입니다.</div>
        <input className={inp} placeholder="제목 * (예: 7월 정산 일정 안내)" value={f.title} onChange={e => setF({ ...f, title: e.target.value })} />
        <textarea className={inp} rows={3} placeholder="내용 — 줄바꿈 그대로 표시됩니다" value={f.body} onChange={e => setF({ ...f, body: e.target.value })} />
        <div className="flex flex-wrap gap-3 items-center">
          <select className="border rounded px-2 py-1.5" value={f.level} onChange={e => setF({ ...f, level: e.target.value })}>
            {Object.entries(levels).map(([k, [ic, nm]]) => <option key={k} value={k}>{ic} {nm}</option>)}
          </select>
          <label className="flex items-center gap-1"><input type="checkbox" checked={f.pinned} onChange={e => setF({ ...f, pinned: e.target.checked })} /> 상단 고정</label>
          <label className="flex items-center gap-1"><input type="checkbox" checked={f.noEnd} onChange={e => setF({ ...f, noEnd: e.target.checked })} /> 종료일 없음(계속 표시)</label>
          {!f.noEnd && <input type="date" className="border rounded px-2 py-1" value={f.ends_at} onChange={e => setF({ ...f, ends_at: e.target.value })} />}
        </div>
        <button className={pri + ' w-full'} disabled={busy} onClick={add}>📢 공지 등록</button>
      </Box>
      <Box title="등록된 공지" right={<button onClick={load} className="p-1 border rounded"><RefreshCw size={14} /></button>}>
        {!rows && <div className="text-gray-500">불러오는 중…</div>}
        {rows && !rows.length && <div className="text-gray-500">등록된 공지가 없습니다.</div>}
        {(rows || []).map(n => {
          const [ic] = levels[n.level] || ['ℹ️'];
          const tag = n.state === 'live' ? '🟢 노출중' : n.state === 'expired' ? '⏰ 기간종료' : '⚪ 숨김';
          return (
            <div key={n.id} className="border rounded-lg p-2 flex gap-2 items-start">
              <div className="flex-1 min-w-0">
                <div className="font-bold">{ic} {n.title}{n.pinned ? ' 📌' : ''}</div>
                {n.body && <div className="text-xs text-gray-600 whitespace-pre-line line-clamp-3">{n.body}</div>}
                <div className="text-xs text-gray-400">{tag} · {n.created_at.slice(0, 16)}{n.ends_at ? ` · 종료 ${n.ends_at}` : ''}</div>
              </div>
              <button className={btn} onClick={() => act(() => stock.noticeActive(n.id, !n.active))}>{n.active ? '숨김' : '노출'}</button>
              <button className={btn} onClick={() => confirm(`「${n.title}」 공지를 삭제할까요?`) && act(() => stock.noticeDelete(n.id))}>🗑</button>
            </div>
          );
        })}
      </Box>
    </>
  );
}

// ── 🏷 할인제품 등록 (관리자) ────────────────────────────────
function AdminDeals({ say, fail }: Cb) {
  const [q, setQ] = useState('');
  const [hits, setHits] = useState<StDealProduct[] | null>(null);
  const [sel, setSel] = useState<StDealProduct | null>(null);
  const [f, setF] = useState({ normal: 0, sale: 0, limit: 0, deadline: '', memo: '' });
  const [rows, setRows] = useState<StDeal[] | null>(null);
  const [busy, setBusy] = useState(false);
  const load = useCallback(() => { stock.deals().then(r => setRows(r.rows)).catch(fail); }, [fail]);
  useEffect(() => { load(); }, [load]);

  const search = async () => {
    if (!q.trim()) return;
    try { const r = await stock.dealProducts(q); setHits(r.rows); setSel(null); } catch (e) { fail(e); }
  };
  const pick = (h: StDealProduct) => { setSel(h); setF({ normal: h.unit_price, sale: 0, limit: 0, deadline: '', memo: '' }); };
  const add = async () => {
    if (!sel) return;
    if (f.sale <= 0) return fail('할인금액을 입력하세요');
    if (f.normal && f.sale >= f.normal) return fail(`할인금액(${num(f.sale)}원)이 기존 판매금액(${num(f.normal)}원)보다 싸야 합니다`);
    setBusy(true);
    try {
      const r = await stock.dealAdd({ name: sel.name, pno: sel.product_no, sale: f.sale, normal: f.normal, split: sel.split_qty, limit: f.limit, deadline: f.deadline, memo: f.memo });
      const rate = f.normal ? Math.round((1 - f.sale / f.normal) * 100) : 0;
      say(`등록 완료 — ${rate}% 할인으로 사용자 홈에 노출됩니다. (#${r.id})`);
      setSel(null); setHits(null); setQ('');
      load();
    } catch (e) { fail(e); } finally { setBusy(false); }
  };
  const act = async (fn: () => Promise<unknown>) => { try { await fn(); load(); } catch (e) { fail(e); } };

  return (
    <>
      <Box title="🏷 할인제품 대량구매 등록">
        <div className="text-xs text-gray-500">제품 DB에서 상품을 찾아 등록합니다. 등록하면 모든 사용자 홈에 노출되고 그 자리에서 구매 요청을 받습니다.</div>
        <div className="flex gap-2">
          <input className={inp} placeholder="상품명 또는 코스트코 번호" value={q} onChange={e => setQ(e.target.value)} onKeyDown={e => e.key === 'Enter' && search()} />
          <button className={btn} onClick={search}>검색</button>
        </div>
        {hits && !hits.length && <div className="text-orange-700 text-xs">검색 결과가 없습니다. 제품 DB에 없는 상품이면 먼저 등록하거나 영수증을 올려주세요.</div>}
        {hits && hits.length > 0 && !sel && (
          <div className="max-h-64 overflow-y-auto border rounded divide-y">
            {hits.map(h => (
              <button key={h.product_no} onClick={() => pick(h)} className="block w-full text-left px-2 py-1.5 hover:bg-blue-50">
                [{h.product_no}] {h.name.slice(0, 44)} <span className="text-gray-500">— 매입가 {num(h.unit_price)}원</span>
              </button>
            ))}
          </div>
        )}
        {sel && (
          <div className="border rounded-lg p-2 space-y-2 bg-blue-50/40">
            <div className="flex items-center gap-2">
              <b>[{sel.product_no}] {sel.name}</b>
              <button className="ml-auto text-xs underline" onClick={() => setSel(null)}>다시 고르기</button>
            </div>
            <div className="grid grid-cols-3 gap-2 text-center text-xs">
              <div className="bg-white rounded p-1">제품 DB 매입가<br /><b className="text-base">{num(sel.unit_price)}원</b></div>
              <div className="bg-white rounded p-1">내 네이버 판매가<br /><b className="text-base">{sel.sale_price ? `${num(sel.sale_price)}원` : '—'}</b></div>
              <div className="bg-white rounded p-1">소분수<br /><b className="text-base">{sel.split_qty > 1 ? `÷${sel.split_qty}` : '1 (안 나눔)'}</b></div>
            </div>
            <div className="grid grid-cols-2 gap-2">
              <label>기존 판매금액 (할인 전) *<input type="number" className={inp} value={f.normal} onChange={e => setF({ ...f, normal: +e.target.value || 0 })} /></label>
              <label>할인금액 (행사가) *<input type="number" className={inp} value={f.sale || ''} onChange={e => setF({ ...f, sale: +e.target.value || 0 })} /></label>
              <label>총 한도(팩, 0=무제한)<input type="number" className={inp} value={f.limit} onChange={e => setF({ ...f, limit: +e.target.value || 0 })} /></label>
              <label>요청 마감일<input type="date" className={inp} value={f.deadline} onChange={e => setF({ ...f, deadline: e.target.value })} /></label>
            </div>
            <input className={inp} placeholder="메모 (예: 7/25까지 행사가)" value={f.memo} onChange={e => setF({ ...f, memo: e.target.value })} />
            <div className="text-xs text-gray-500">할인금액이 재고 단가가 됩니다.</div>
            <button className={pri + ' w-full'} disabled={busy} onClick={add}>🏷 할인제품 등록</button>
          </div>
        )}
      </Box>
      <Box title="등록된 할인제품" right={<button onClick={load} className="p-1 border rounded"><RefreshCw size={14} /></button>}>
        {!rows && <div className="text-gray-500">불러오는 중…</div>}
        {rows && !rows.length && <div className="text-gray-500">등록된 추천건이 없습니다.</div>}
        {(rows || []).map(d => (
          <div key={d.id} className="border rounded-lg p-2 space-y-1">
            <div className="font-bold">{DEAL_ICON[d.status] || '•'} [{d.status}] {d.product_name} · {num(d.sale_price)}원</div>
            <div className="text-xs text-gray-600">
              요청 {d.req_total}팩 / 승인 {d.approved_total}팩 · 상품번호 {d.product_no || '—'} · 소분 {d.split_qty} · 한도 {d.total_limit || '무제한'} · 마감 {d.deadline || '—'}
              {d.memo && <> · 메모: {d.memo}</>}
            </div>
            <div className="flex gap-2">
              {d.status === 'OPEN' && <button className={btn} onClick={() => act(() => stock.dealStatus(d.id, 'CLOSED'))}>요청 마감</button>}
              {d.status === 'CLOSED' && <button className={btn} onClick={() => act(() => stock.dealStatus(d.id, 'OPEN'))}>↩ 다시 열기</button>}
              <button className={btn} onClick={() => confirm(`「${d.product_name}」 추천건과 요청을 삭제할까요?`) && act(() => stock.dealDelete(d.id))}>🗑 삭제</button>
            </div>
          </div>
        ))}
      </Box>
    </>
  );
}

// ── ✅ 요청 승인·입고 (관리자) ───────────────────────────────
function AdminRequests({ say, fail }: Cb) {
  const [pend, setPend] = useState<StDealReq[] | null>(null);
  const [ready, setReady] = useState<StDeal[]>([]);
  const [names, setNames] = useState<Record<string, string>>({});
  const [qty, setQty] = useState<Record<number, number>>({});
  const [rdate, setRdate] = useState<Record<number, string>>({});
  const [busy, setBusy] = useState(0);
  const load = useCallback(() => {
    stock.deals().then(r => {
      setPend(r.pending || []); setReady(r.ready || []); setNames(r.names || {});
      setQty(Object.fromEntries((r.pending || []).map(p => [p.id, p.req_qty])));
    }).catch(fail);
  }, [fail]);
  useEffect(() => { load(); }, [load]);
  const who = (u: string) => { const n = names[u]; return n && n !== u ? `${n} (${u})` : u; };

  const decide = async (r: StDealReq, approve: boolean) => {
    setBusy(r.id);
    try {
      await stock.requestDecide(r.id, approve, approve ? (qty[r.id] ?? r.req_qty) : 0);
      say(`${who(r.username)} · ${r.product_name || ''} — ${approve ? `${qty[r.id] ?? r.req_qty}팩 승인` : '거절'}`);
      load();
    } catch (e) { fail(e); } finally { setBusy(0); }
  };
  const receive = async (d: StDeal) => {
    const dt = rdate[d.id] || today();
    if (!confirm(`「${d.product_name}」 승인 ${d.approved_total}팩을 ${dt} 입고로 요청자별 재고에 넣을까요?`)) return;
    setBusy(-d.id);
    try {
      const r = await stock.dealReceive(d.id, dt);
      say(`${r.owners}명에게 재고 배정 완료`);
      load();
    } catch (e) { fail(e); } finally { setBusy(0); }
  };

  return (
    <>
      <Box title="✅ 대량구매 요청 승인" right={<button onClick={load} className="p-1 border rounded"><RefreshCw size={14} /></button>}>
        {!pend && <div className="text-gray-500">불러오는 중…</div>}
        {pend && !pend.length && <div className="text-gray-500">대기 중인 요청이 없습니다.</div>}
        {(pend || []).map(r => (
          <div key={r.id} className="border rounded-lg p-2 flex flex-wrap gap-2 items-center">
            <div className="flex-1 min-w-[12rem]">
              <div className="font-bold">{r.product_name || '(삭제된 추천건)'}</div>
              <div className="text-xs text-gray-500">👤 {who(r.username)} · 요청 {r.req_qty}팩 · {r.requested_at.slice(0, 16)}{r.memo ? ` · ${r.memo}` : ''}</div>
            </div>
            <label className="text-xs">승인 수량(팩)
              <input type="number" min={0} className="border rounded px-2 py-1 w-20 ml-1" value={qty[r.id] ?? r.req_qty}
                onChange={e => setQty({ ...qty, [r.id]: Math.max(0, +e.target.value || 0) })} />
            </label>
            <button className={pri} disabled={busy === r.id} onClick={() => decide(r, true)}>승인</button>
            <button className={btn} disabled={busy === r.id} onClick={() => decide(r, false)}>거절</button>
          </div>
        ))}
      </Box>
      <Box title="📦 입고 처리">
        <div className="text-xs text-gray-500">코스트코에서 실제로 사 온 뒤 누르세요. 승인된 요청이 요청자별 재고로 들어갑니다. 이 시점부터 30일 반품 기한이 계산됩니다.</div>
        {!ready.length && <div className="text-gray-500">입고할 추천건이 없습니다. (승인된 요청이 있어야 합니다)</div>}
        {ready.map(d => (
          <div key={d.id} className="border rounded-lg p-2 flex flex-wrap gap-2 items-center">
            <div className="flex-1 min-w-[12rem]"><b>{d.product_name}</b> · 승인 {d.approved_total}팩</div>
            <input type="date" className="border rounded px-2 py-1" value={rdate[d.id] || today()} onChange={e => setRdate({ ...rdate, [d.id]: e.target.value })} />
            <button className={pri} disabled={busy === -d.id} onClick={() => receive(d)}>📦 입고</button>
          </div>
        ))}
      </Box>
    </>
  );
}

// ── 📢 대량구매 추천 + 📥 내 요청 (판매자) ──────────────────────
function UserDeals({ say, fail }: Cb) {
  const [rows, setRows] = useState<StDeal[] | null>(null);
  const [mine, setMine] = useState<StDealReq[]>([]);
  const [qty, setQty] = useState<Record<number, number>>({});
  const [busy, setBusy] = useState(0);
  const load = useCallback(() => {
    stock.deals().then(r => {
      setRows(r.rows); setMine(r.mine || []);
      setQty(Object.fromEntries(r.rows.map(d => [d.id, d.mine?.req_qty || 0])));
    }).catch(fail);
  }, [fail]);
  useEffect(() => { load(); }, [load]);

  const request = async (d: StDeal) => {
    const q = qty[d.id] || 0;
    if (q <= 0) return fail('수량을 입력하세요');
    setBusy(d.id);
    try { await stock.dealRequest(d.id, q); say('요청 접수 — 관리자 승인 후 확정됩니다.'); load(); }
    catch (e) { fail(e); } finally { setBusy(0); }
  };

  return (
    <>
      <Box title="📢 대량구매 추천" right={<button onClick={load} className="p-1 border rounded"><RefreshCw size={14} /></button>}>
        {!rows && <div className="text-gray-500">불러오는 중…</div>}
        {rows && !rows.length && <div className="text-gray-500">현재 진행 중인 대량구매 추천이 없습니다.</div>}
        {(rows || []).map(d => {
          const g = d.mine;
          return (
            <div key={d.id} className="border rounded-lg p-3 space-y-1">
              <div className="text-base font-bold">{d.product_name}</div>
              <div>
                <b className="text-lg">{num(d.sale_price)}원</b> / 1팩
                {d.rate > 0 && <> <s className="text-gray-400">{num(d.normal_price)}원</s> <b className="text-red-600">{d.rate}% ↓</b></>}
              </div>
              <div className="text-xs text-gray-500">
                상품번호 {d.product_no || '—'}{d.split_qty > 1 ? ` · 소분 ÷${d.split_qty}` : ''}{d.deadline ? ` · 마감 ${d.deadline}` : ''}{d.left != null ? ` · 잔여 ${d.left}팩` : ''}
              </div>
              {d.memo && <div className="bg-blue-50 rounded p-2 text-xs">{d.memo}</div>}
              {g?.status === 'APPROVED' && <div className="bg-green-50 text-green-800 rounded p-2">✅ 승인 {g.approved_qty}팩</div>}
              {g?.status === 'PENDING' && <div className="bg-yellow-50 text-yellow-800 rounded p-2">⏳ 요청 {g.req_qty}팩 — 승인 대기</div>}
              {g?.status === 'REJECTED' && <div className="bg-red-50 text-red-700 rounded p-2">거절됨</div>}
              {g?.status !== 'APPROVED' && (
                <div className="flex gap-2 items-center">
                  <label className="text-xs">요청 수량(팩)
                    <input type="number" min={0} className="border rounded px-2 py-1 w-20 ml-1" value={qty[d.id] || ''}
                      onChange={e => setQty({ ...qty, [d.id]: Math.max(0, +e.target.value || 0) })} />
                  </label>
                  <button className={pri} disabled={busy === d.id} onClick={() => request(d)}>대량구매 요청</button>
                </div>
              )}
            </div>
          );
        })}
      </Box>
      <Box title="📥 내 요청 내역">
        {!mine.length && <div className="text-gray-500">요청 내역이 없습니다.</div>}
        {mine.length > 0 && (
          <div className="overflow-x-auto">
            <table className="w-full text-xs">
              <thead><tr className="text-gray-500 border-b"><th className="text-left p-1">상품명</th><th className="p-1">요청(팩)</th><th className="p-1">승인(팩)</th><th className="p-1">상태</th><th className="p-1">요청일</th></tr></thead>
              <tbody>
                {mine.map(r => (
                  <tr key={r.id} className="border-b">
                    <td className="p-1">{r.product_name || '(삭제됨)'}</td>
                    <td className="p-1 text-center">{r.req_qty}</td>
                    <td className="p-1 text-center">{r.approved_qty}</td>
                    <td className="p-1 text-center">{REQ_LABEL[r.status] || r.status}</td>
                    <td className="p-1 text-center">{(r.requested_at || '').slice(0, 16)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Box>
    </>
  );
}
