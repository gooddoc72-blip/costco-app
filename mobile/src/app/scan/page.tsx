'use client';
/**
 * 📷 바코드 스캔 — 매장 가격 확인 (이후 입고·출고·실사가 같은 화면에 붙는다).
 *
 * 바코드를 찍으면 파이썬 /api/scan이 상품을 찾는다. 한 상품에 바코드가 여러 개라
 * (가격표 바코드 ≠ 박스 바코드) 처음 보는 바코드는 한 번만 상품을 골라 연결한다.
 * - 아는 상품: 지난 매입가·재고를 보여 주고, 같으면 [✅ 가격 같음] 한 번, 바뀌었으면 정가만 입력.
 * - 처음 보는 바코드: 상품번호를 넣거나 가격표 사진 1장으로 판독(/m/pricetag와 같은 판독기).
 * 매장 가격 저장은 관리자만 — /m/pricetag의 '최근 저장'에서 되돌릴 수 있다.
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import clsx from 'clsx';
import Header from '@/components/Header';
import BottomNav from '@/components/BottomNav';
import BarcodeScanner from '@/components/scan/BarcodeScanner';
import { num } from '@/lib/fmt';
import { call } from '@/lib/client/billing';
import { scan, ScanItem, ScanFound, TagRead } from '@/lib/client/scan';
import { ptag, PtRow, shrinkJpegB64 } from '@/lib/client/ptag';

type Mode = 'price' | 'in' | 'out' | 'count';
const MODES: { key: Mode; label: string; ready: boolean }[] = [
  { key: 'price', label: '🏷 가격 확인', ready: true },
  { key: 'out', label: '🚚 출고', ready: false },
  { key: 'in', label: '📦 입고', ready: false },
  { key: 'count', label: '📋 실사', ready: false },
];

type Cur =
  | { state: 'loading'; code: string }
  | { state: 'error'; code: string; error: string }
  | { state: 'done'; item: ScanItem };

interface Log { code: string; name: string; note: string; at: string }

export default function ScanPage() {
  const [me, setMe] = useState<{ username: string; is_admin: boolean } | null>(null);
  const [mode, setMode] = useState<Mode>('price');
  const [cur, setCur] = useState<Cur | null>(null);
  const [log, setLog] = useState<Log[]>([]);
  // 📸 사진 여러 장 — 읽은 순서대로 하나씩 보여 준다
  const [queue, setQueue] = useState<{ name: string; code: string }[]>([]);
  const [qi, setQi] = useState(0);
  const aiRead = useRef(new Map<string, TagRead>());     // 코드 → 가격표에서 AI가 읽은 바코드·가격
  // 💾 모두 등록 — 사진 번호 → 결과('✅'·'⏭ 사유'·'❌ 오류')
  const [bulk, setBulk] = useState<Record<number, string>>({});
  const [bulkBusy, setBulkBusy] = useState('');

  useEffect(() => {
    call<{ username: string; is_admin: boolean }>('GET', '/api/stock/me').then(setMe).catch(() => {});
  }, []);

  const addLog = (code: string, name: string, note: string) =>
    setLog(xs => [{ code, name, note, at: new Date().toTimeString().slice(0, 5) }, ...xs].slice(0, 20));

  // 카드에서 사진을 찍는 동안엔 새 스캔으로 카드를 바꾸지 않는다. 예전엔 사진을 찍고 돌아오면
  // 켜져 있던 카메라가 같은 바코드를 다시 읽어 판독 중인 카드가 새 카드로 바뀌었다(11/12).
  const hold = useRef(false);
  const shown = useRef('');
  const [stopSig, setStopSig] = useState(0);
  const photoStart = () => { hold.current = true; setStopSig(n => n + 1); };
  const photoEnd = () => { hold.current = false; };

  const onCode = useCallback(async (code: string) => {
    if (hold.current || code === shown.current) return;
    shown.current = code;
    try { sessionStorage.setItem('scan_last', code); } catch { /* 저장 못 해도 계속 */ }
    setCur({ state: 'loading', code });
    try {
      const item = await scan.lookup(code);
      setCur({ state: 'done', item });
    } catch (e: any) {
      setCur({ state: 'error', code, error: e.message || String(e) });
    }
  }, []);

  // 아이폰이 사진 촬영 뒤 페이지를 새로 띄우면 보던 상품을 다시 불러온다
  useEffect(() => {
    let c = '';
    try { c = sessionStorage.getItem('scan_last') || ''; } catch { /* 없음 */ }
    if (c) onCode(c);
  }, [onCode]);

  const showQ = (i: number, q = queue) => {
    setQi(i);
    const c = q[i]?.code;
    if (!c) { setCur(null); return; }
    hold.current = false; shown.current = '';
    onCode(c);
  };
  const onCodes = (r: { name: string; code: string }[]) => {
    setQueue(r); setBulk({});
    const first = r.findIndex(x => x.code);
    showQ(first < 0 ? 0 : first, r);
  };

  /**
   * 📚 읽은 사진 전부 가격 DB에 등록. 카드의 파란 상자와 같은 저장을 한꺼번에 한다.
   * 안전하게 건너뛰는 것: 못 읽음·정가 없음·DB에 없는 상품·상품번호 불일치·지난 매입가와 30% 넘게 차이
   * (그런 건 카드에서 하나씩 확인해서 저장).
   */
  const saveAll = async () => {
    const todo = queue.map((x, i) => ({ ...x, i })).filter(x => x.code && !bulk[x.i]?.startsWith('✅'));
    if (!todo.length) return;
    if (!confirm(`읽은 사진 ${todo.length}장을 가격 DB에 한꺼번에 등록할까요?
상품번호가 다르거나 가격이 30% 넘게 바뀐 것은 건너뜁니다.`)) return;
    let ok = 0, skip = 0, bad = 0;
    for (let n = 0; n < todo.length; n++) {
      const x = todo[n];
      setBulkBusy(`${n + 1}/${todo.length}`);
      let res = '';
      try {
        const tag = aiRead.current.get(x.code);
        const it = await scan.lookup(x.code);
        if (!it.found) res = '⏭ DB에 없음';
        else if (tag && tag.scanned && (!tag.product_no || tag.product_no === it.product_no)
                 && (!tag.new_price || (it.cur_price && Math.abs(tag.new_price - it.cur_price) / it.cur_price > 0.3))) {
          await scan.link(tag.scanned, it.product_no).catch(() => null);
          res = !tag.new_price ? '⏭ 정가 못 읽음(바코드만 연결)' : '⏭ 30% 넘게 차이(바코드만 연결)';
        }
        else if (!tag || !tag.new_price) res = '⏭ 정가 못 읽음';
        else if (tag.product_no && tag.product_no !== it.product_no) res = '⏭ 상품번호 다름';
        else if (it.cur_price && Math.abs(tag.new_price - it.cur_price) / it.cur_price > 0.3) res = '⏭ 30% 넘게 차이';
        else {
          const bc = tag.barcode && tag.barcode !== it.label_barcode ? tag.barcode : '';
          const r = await scan.price({
            code: tag.scanned || it.code, product_no: it.product_no, name: it.name, label_barcode: it.label_barcode || bc,
            new_price: tag.new_price, final_price: tag.discount ? Math.max(0, tag.new_price - tag.discount) : tag.new_price,
            discount: tag.discount || 0, sale_end: tag.sale_end || '',
          });
          const note = r.same || tag.new_price === it.cur_price ? '✅ 가격 같음' : `💰 ${num(it.cur_price)} → ${num(tag.new_price)}`;
          addLog(it.code, it.name, note);
          res = '✅';
        }
      } catch (e: any) { res = '❌ ' + (e.message || String(e)).slice(0, 40); }
      if (res === '✅') ok++; else if (res.startsWith('⏭')) skip++; else bad++;
      setBulk(b => ({ ...b, [x.i]: res }));
    }
    setBulkBusy('');
    alert(`등록 ${ok}건 · 건너뜀 ${skip}건${bad ? ` · 오류 ${bad}건` : ''}
건너뛴 사진(노란색)은 눌러서 카드에서 확인 후 저장하세요.`);
    if (cur?.state === 'done') { shown.current = ''; onCode(cur.item.code); }   // 보고 있던 카드 새로 고침
  };

  const next = () => {
    shown.current = '';
    try { sessionStorage.removeItem('scan_last'); } catch { /* 없음 */ }
    setCur(null);
  };

  return (
    <>
      <Header title="📷 바코드 스캔" subtitle="바코드를 찍으면 상품·매입가·재고를 바로 보여 줍니다" />
      <main className="px-3 md:px-6 pt-3 pb-24 space-y-3 max-w-xl mx-auto">
        <div className="grid grid-cols-4 gap-1 text-xs">
          {MODES.map(m => (
            <button key={m.key} disabled={!m.ready} onClick={() => setMode(m.key)}
              className={clsx('rounded-lg py-2 border',
                mode === m.key ? 'bg-gray-900 text-white border-gray-900' : 'bg-white border-gray-200',
                !m.ready && 'opacity-40')}>
              {m.label}{!m.ready && <div className="text-[10px]">준비 중</div>}
            </button>
          ))}
        </div>

        <div className="bg-white rounded-xl border border-gray-100 p-3">
          <BarcodeScanner onCode={onCode} paused={cur?.state === 'loading'} stopSignal={stopSig}
            onStart={() => { hold.current = false; }}
            onPhotoAi={async (f, scanned) => {
              let r: TagRead;
              try { r = await scan.photoCode(f.name, await shrinkJpegB64(f)); }
              catch (e) { if (scanned) return scanned; throw e; }   // AI가 못 읽어도 무늬 바코드는 쓴다
              // 상품번호로 찾고(가장 확실), 무늬 바코드는 저장 때 그 상품에 연결한다
              const code = r.product_no || scanned || r.code;
              if (code) aiRead.current.set(code, { ...r, scanned: scanned && scanned !== r.product_no ? scanned : '' });
              shown.current = '';   // 같은 상품을 다시 찍은 경우에도 새로 보여 준다
              return code;
            }}
            onCodes={onCodes} />
        </div>

        {queue.length > 1 && (
          <div className="bg-white rounded-xl border border-blue-100 p-2 space-y-1.5">
            <div className="flex items-center justify-between text-xs">
              <span className="font-medium">📚 사진 {queue.length}장 · {qi + 1}번째</span>
              <span className="flex gap-1">
                <button onClick={() => showQ(Math.max(0, qi - 1))} disabled={qi === 0 || cur?.state === 'loading'}
                  className="border rounded px-2 py-1 disabled:opacity-30">◀ 이전</button>
                <button onClick={() => showQ(Math.min(queue.length - 1, qi + 1))} disabled={qi >= queue.length - 1 || cur?.state === 'loading'}
                  className="bg-blue-600 text-white rounded px-3 py-1 disabled:opacity-30">다음 ▶</button>
                <button onClick={() => { setQueue([]); setQi(0); setBulk({}); }} className="border rounded px-2 py-1 text-gray-500">닫기</button>
              </span>
            </div>
            <div className="flex flex-wrap gap-1">
              {queue.map((x, i) => (
                <button key={i} onClick={() => showQ(i)}
                  className={clsx('text-[11px] rounded-full px-2 py-0.5 border',
                    i === qi ? 'bg-gray-900 text-white border-gray-900'
                      : !x.code ? 'bg-red-50 text-red-700 border-red-200'
                      : bulk[i] === '✅' ? 'bg-green-50 text-green-800 border-green-300'
                      : bulk[i]?.startsWith('⏭') ? 'bg-yellow-50 text-yellow-800 border-yellow-300'
                      : bulk[i] ? 'bg-red-50 text-red-700 border-red-200' : 'bg-white')}
                  title={bulk[i] || ''}>
                  {i + 1}. {x.code || '못 읽음'}{bulk[i] ? ` ${bulk[i] === '✅' ? '✅' : bulk[i].split(' ')[0]}` : ''}
                </button>
              ))}
            </div>
            {!!me?.is_admin && (
              <button onClick={saveAll} disabled={!!bulkBusy || cur?.state === 'loading'}
                className="w-full bg-blue-700 text-white rounded-lg py-2 text-sm disabled:opacity-50">
                {bulkBusy ? `⏳ 등록 중… ${bulkBusy}` : `💾 전체 가격 DB에 등록 (${queue.filter((x, i) => x.code && bulk[i] !== '✅').length}장)`}
              </button>
            )}
            {bulk[qi] && bulk[qi] !== '✅' && <div className="text-[11px] text-yellow-800">{qi + 1}번: {bulk[qi]} — 아래 카드에서 확인 후 저장하세요.</div>}
            {!queue[qi]?.code && <div className="text-[11px] text-red-700">{qi + 1}번 사진({queue[qi]?.name})은 바코드를 못 읽었습니다 — 번호를 위 칸에 직접 넣거나 다시 찍어 주세요.</div>}
          </div>
        )}

        {cur?.state === 'loading' && <div className="text-sm text-gray-400 px-1">⏳ {cur.code} 찾는 중…</div>}
        {cur?.state === 'error' && <div className="bg-red-50 text-red-700 p-3 rounded-lg text-sm">❌ {cur.code} — {cur.error}</div>}
        {cur?.state === 'done' && cur.item.found && (
          <FoundCard key={cur.item.code + cur.item.product_no} it={cur.item} admin={!!me?.is_admin}
            tag={aiRead.current.get(cur.item.code)}
            onPhotoStart={photoStart} onPhotoEnd={photoEnd} onNext={next}
            onSaved={(it, note) => { setCur({ state: 'done', item: it }); addLog(it.code, it.name, note); }} />
        )}
        {cur?.state === 'done' && !cur.item.found && (
          <UnknownCard key={cur.item.code} code={cur.item.code} admin={!!me?.is_admin}
            onPhotoStart={photoStart} onPhotoEnd={photoEnd} onNext={next}
            onResolved={(it, note) => { setCur({ state: 'done', item: it }); addLog(it.code, it.found ? it.name : '', note); }} />
        )}

        {!!log.length && (
          <div className="bg-white rounded-xl border border-gray-100 p-3 text-xs">
            <div className="font-medium text-gray-700 mb-1">오늘 처리한 상품</div>
            {log.map((l, i) => (
              <div key={i} className="flex justify-between gap-2 py-1 border-t border-gray-50 first:border-0">
                <span className="truncate">{l.at} · {l.name || l.code}</span>
                <span className="text-gray-500 shrink-0">{l.note}</span>
              </div>
            ))}
          </div>
        )}
      </main>
      <BottomNav />
    </>
  );
}

function StockLine({ it }: { it: ScanFound }) {
  const s = it.stock;
  return (
    <div className="text-xs text-gray-600">
      📦 재고: 내 것 <b>{s.mine}</b>개 · 전체 <b>{s.total}</b>개
      {!!s.owners?.length && (
        <span className="text-gray-400"> ({s.owners.map(o => `${o.owner} ${o.qty}`).join(', ')})</span>
      )}
    </div>
  );
}

interface PhotoHooks { onPhotoStart: () => void; onPhotoEnd: () => void; onNext: () => void }

function FoundCard({ it, admin, onSaved, onPhotoStart, onPhotoEnd, onNext, tag }: PhotoHooks & {
  it: ScanFound; admin: boolean; onSaved: (it: ScanItem & { found: true }, note: string) => void;
  tag?: TagRead;      // 📸 사진으로 읽었을 때 AI가 가격표에서 읽은 바코드·정가
}) {
  const tagOk = !!tag && (!tag.product_no || tag.product_no === it.product_no);
  const newBc = tagOk && tag!.barcode && tag!.barcode !== it.label_barcode ? tag!.barcode : '';
  const [price, setPrice] = useState(tagOk && tag!.new_price && tag!.new_price !== it.cur_price ? String(tag!.new_price) : '');
  const [disc, setDisc] = useState(tagOk && tag!.discount ? String(tag!.discount) : '');
  const [end, setEnd] = useState(tagOk ? tag!.sale_end || '' : '');
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState('');
  const [err, setErr] = useState('');

  const p = parseInt(price.replace(/\D/g, '') || '0', 10);
  const d = parseInt(disc.replace(/\D/g, '') || '0', 10);
  const pct = it.cur_price && p ? Math.round((p - it.cur_price) / it.cur_price * 1000) / 10 : null;

  const save = async (newPrice: number, same: boolean, discount = d, saleEnd = end) => {
    if (newPrice <= 0) return;
    const pc = it.cur_price ? Math.round((newPrice - it.cur_price) / it.cur_price * 1000) / 10 : null;
    if (!same && pc !== null && Math.abs(pc) > 30
        && !confirm(`지난 매입가 ${num(it.cur_price)}원보다 ${pc}% 바뀝니다. 맞나요?`)) return;
    setBusy(true); setErr(''); setMsg('');
    try {
      const r = await scan.price({
        code: (tagOk && tag!.scanned) || it.code, product_no: it.product_no, name: it.name, label_barcode: it.label_barcode || newBc,
        new_price: newPrice, final_price: discount ? Math.max(0, newPrice - discount) : newPrice,
        discount, sale_end: saleEnd,
      });
      const note = same || r.same ? '✅ 가격 같음' : `💰 ${num(it.cur_price)} → ${num(newPrice)}`;
      setMsg(note + (discount ? ` · 할인 ${num(discount)}원${saleEnd ? ` (~${saleEnd})` : ''} 기록` : ''));
      if (r.item.found) onSaved(r.item, note);
    } catch (e: any) { setErr(e.message || String(e)); }
    finally { setBusy(false); }
  };

  /**
   * 가격표 사진 → 가격 자동 수정. 바코드엔 가격이 없어서 가격은 사진(AI 판독)으로 읽는다.
   * 같은 상품번호이고 변동이 30% 이내면 바로 저장, 아니면 칸에 채워 두고 확인을 받는다.
   */
  const readTag = async (f: File | undefined) => {
    if (!f) return;
    setBusy(true); setErr(''); setMsg('⏳ 가격표 판독 중…');
    let r: Awaited<ReturnType<typeof ptag.read>>;
    try {
      r = await ptag.read(f.name, await shrinkJpegB64(f));
    } catch (e: any) { setErr(e.message || String(e)); setMsg(''); setBusy(false); return; }
    setBusy(false); setMsg('');
    if (!r.ok) { setErr(r.error); return; }
    if (!r.new_price) { setErr('가격표에서 가격을 못 읽었습니다 — 다시 찍거나 직접 넣어 주세요'); return; }
    setPrice(String(r.new_price)); setDisc(r.discount ? String(r.discount) : ''); setEnd(r.sale_end || '');
    const other = r.product_no && r.product_no !== it.product_no;
    const pc = it.cur_price ? Math.abs((r.new_price - it.cur_price) / it.cur_price) : 0;
    if (other) {
      setErr(`사진의 상품번호(${r.product_no})가 찍은 상품(${it.product_no})과 다릅니다 — 가격만 칸에 넣었습니다. 맞으면 저장하세요.`);
      return;
    }
    if (pc > 0.3) {
      setErr(`읽은 정가 ${num(r.new_price)}원이 지난 매입가와 30% 넘게 다릅니다 — 칸을 확인하고 저장하세요.`);
      return;
    }
    await save(r.new_price, r.new_price === it.cur_price, r.discount || 0, r.sale_end || '');
  };

  return (
    <div className="bg-white rounded-xl border border-gray-100 p-3 space-y-2 text-sm">
      <div className="flex gap-3">
        {it.image && <img src={it.image} alt="" className="w-16 h-16 object-cover rounded border" />}
        <div className="min-w-0">
          <div className="font-medium leading-snug">{it.name}</div>
          <div className="text-xs text-gray-500">
            상품번호 {it.product_no}{it.split_qty > 1 ? ` · 소분 ${it.split_qty}` : ''}
            {it.code !== it.product_no ? ` · 찍은 바코드 ${it.code}` : ''}
          </div>
        </div>
      </div>
      {it.auto_linked && (
        <div className="bg-blue-50 text-blue-700 p-2 rounded text-xs">
          🔗 바코드 {it.code}를 상품번호 {it.product_no}에 자동 등록했습니다 — 다음부터 바로 찾습니다.
        </div>
      )}
      <div className="flex items-baseline justify-between">
        <span className="text-xs text-gray-500">지난 매입가{it.price_at ? ` (${it.price_at} 확인)` : ''}</span>
        <span className="text-lg font-bold">{it.cur_price ? `${num(it.cur_price)}원` : '없음'}</span>
      </div>
      {!!it.online_price && <div className="text-xs text-gray-400 text-right">온라인 {num(it.online_price)}원</div>}
      <StockLine it={it} />

      {msg && <div className="bg-green-50 text-green-700 p-2 rounded text-xs">{msg}</div>}
      {err && <div className="bg-red-50 text-red-700 p-2 rounded text-xs">❌ {err}</div>}

      {admin ? (
        <div className="space-y-2 pt-1 border-t border-gray-100">
          {tagOk && (tag!.new_price > 0 || newBc) && (
            <div className="bg-blue-50 rounded-lg p-2 space-y-1.5">
              <div className="text-xs text-blue-900">
                🏷 가격표 사진에서 읽음 — 상품번호 <b>{it.product_no}</b>
                {tag!.barcode && <> · 매장 바코드 <b>{tag!.barcode}</b>{newBc ? ' (새로 연결)' : ' (이미 연결됨)'}</>}
                {tag!.scanned && !it.barcodes.includes(tag!.scanned) && tag!.scanned !== it.label_barcode && <> · 바코드 <b>{tag!.scanned}</b> (새로 연결)</>}
                {tag!.new_price > 0 && <> · 정가 <b>{num(tag!.new_price)}원</b></>}
                {!!tag!.discount && <> · 할인 {num(tag!.discount)}원{tag!.sale_end ? ` (~${tag!.sale_end})` : ''}</>}
              </div>
              <button disabled={busy || !(tag!.new_price || it.cur_price)}
                onClick={() => save(tag!.new_price || it.cur_price, (tag!.new_price || it.cur_price) === it.cur_price,
                  tag!.discount || 0, tag!.sale_end || '')}
                className="w-full bg-blue-700 text-white rounded-lg py-3 font-medium disabled:opacity-50">
                💾 가격 DB에 등록 (상품번호{newBc || (tag!.scanned && !it.barcodes.includes(tag!.scanned)) ? '·바코드' : ''}·정가 {num(tag!.new_price || it.cur_price)}원)
              </button>
            </div>
          )}
          {tag && !tagOk && (
            <div className="text-xs text-amber-800 bg-amber-50 rounded p-2">
              ⚠️ 사진에서 읽은 상품번호({tag.product_no})가 이 상품({it.product_no})과 다릅니다 — 바코드는 연결하지 않습니다.
            </div>
          )}
          {!!it.cur_price && (
            <button disabled={busy} onClick={() => save(it.cur_price, true)}
              className="w-full bg-green-600 text-white rounded-lg py-3 font-medium disabled:opacity-50">
              ✅ 가격 같음 ({num(it.cur_price)}원)
            </button>
          )}
          <label className={clsx('block text-center border border-blue-300 text-blue-700 rounded-lg py-2.5 cursor-pointer',
            busy && 'opacity-50 pointer-events-none')}>
            📸 가격표 찍어 가격 자동 수정
            <input type="file" accept="image/*" capture="environment" className="hidden"
              onClick={onPhotoStart}
              onChange={async e => { const f = e.target.files?.[0]; e.target.value = ''; await readTag(f); onPhotoEnd(); }} />
          </label>
          <div className="grid grid-cols-2 gap-2">
            <input value={price} onChange={e => setPrice(e.target.value)} inputMode="numeric"
              placeholder="바뀐 정가" className="border rounded-lg px-3 py-2" />
            <input value={disc} onChange={e => setDisc(e.target.value)} inputMode="numeric"
              placeholder="할인 금액 (선택)" className="border rounded-lg px-3 py-2" />
          </div>
          {!!d && (
            <input type="date" value={end} onChange={e => setEnd(e.target.value)}
              className="w-full border rounded-lg px-3 py-2 text-xs" aria-label="할인 종료일" />
          )}
          {!!p && (
            <div className={clsx('text-xs', pct !== null && Math.abs(pct) > 30 ? 'text-amber-700' : 'text-gray-500')}>
              {num(it.cur_price)} → <b>{num(p)}</b>원{pct !== null ? ` (${pct > 0 ? '+' : ''}${pct}%)` : ''}
              {d ? ` · 할인가 ${num(Math.max(0, p - d))}원은 기록만` : ''}
            </div>
          )}
          <button disabled={busy || !p} onClick={() => save(p, false)}
            className="w-full bg-blue-600 text-white rounded-lg py-2.5 font-medium disabled:opacity-40">
            💾 정가 저장
          </button>
          <p className="text-[11px] text-gray-400">정가가 매입가가 됩니다. 할인가는 기간 한정이라 기록만 남깁니다.</p>
        </div>
      ) : (
        <p className="text-xs text-gray-400 border-t pt-2">매장 가격 저장은 관리자만 할 수 있습니다.</p>
      )}
    </div>
  );
}

function UnknownCard({ code, admin, onResolved, onPhotoStart, onPhotoEnd, onNext }: PhotoHooks & {
  code: string; admin: boolean; onResolved: (it: ScanItem, note: string) => void;
}) {
  const [pno, setPno] = useState('');
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState('');
  const [row, setRow] = useState<PtRow | null>(null);

  const link = async () => {
    const p = pno.replace(/\D/g, '');
    if (!p) return;
    setBusy(true); setErr('');
    try {
      const it = await scan.link(code, p);
      onResolved(it, '🔗 바코드 연결');
    } catch (e: any) { setErr(e.message || String(e)); }
    finally { setBusy(false); }
  };

  const photo = async (f: File | undefined) => {
    if (!f) return;
    setBusy(true); setErr(''); setRow(null);
    try {
      const r = await ptag.read(f.name, await shrinkJpegB64(f));
      if (!r.ok) throw new Error(r.error);
      if (!r.product_no) throw new Error('가격표에서 상품번호를 못 읽었습니다 — 다시 찍거나 번호를 넣어 주세요');
      setRow(r);
      setPno(r.product_no);
    } catch (e: any) { setErr(e.message || String(e)); }
    finally { setBusy(false); }
  };

  const saveRow = async () => {
    if (!row || !row.product_no || row.new_price <= 0) return;
    setBusy(true); setErr('');
    try {
      const r = await scan.price({
        code, product_no: row.product_no, name: row.name || row.tag_name, label_barcode: row.barcode,
        new_price: row.new_price, final_price: row.final_price, discount: row.discount, sale_end: row.sale_end,
      });
      onResolved(r.item, row.status === 'new' ? '🆕 신규 등록' : '🔗 연결 + 가격 저장');
    } catch (e: any) { setErr(e.message || String(e)); }
    finally { setBusy(false); }
  };

  return (
    <div className="bg-white rounded-xl border border-amber-200 p-3 space-y-2 text-sm">
      <div className="font-medium">❓ 처음 보는 바코드 <span className="font-mono">{code}</span></div>
      <p className="text-xs text-gray-500">어떤 상품인지 한 번만 알려 주면, 다음부터는 찍기만 해도 바로 나옵니다.</p>
      {err && <div className="bg-red-50 text-red-700 p-2 rounded text-xs">❌ {err}</div>}

      <div className="flex gap-2">
        <input value={pno} onChange={e => setPno(e.target.value)} inputMode="numeric"
          placeholder="코스트코 상품번호" className="flex-1 border rounded-lg px-3 py-2" />
        <button disabled={busy || !pno} onClick={link}
          className="border border-gray-300 rounded-lg px-3 disabled:opacity-40">🔗 연결</button>
      </div>

      {admin && (
        <label className={clsx('block text-center border border-dashed border-gray-300 rounded-lg py-2.5 cursor-pointer',
          busy && 'opacity-50 pointer-events-none')}>
          {busy && !row ? '⏳ 가격표 판독 중…' : '📷 가격표 사진으로 찾기 (상품번호·가격 자동)'}
          <input type="file" accept="image/*" capture="environment" className="hidden"
            onClick={onPhotoStart}
            onChange={async e => { const f = e.target.files?.[0]; e.target.value = ''; await photo(f); onPhotoEnd(); }} />
        </label>
      )}

      {row && (
        <div className="bg-gray-50 rounded-lg p-2 space-y-1.5">
          <div className="font-medium">{row.name || row.tag_name}</div>
          <div className="text-xs text-gray-500">
            상품번호 {row.product_no}
            {row.status === 'new' ? ' · 🆕 제품 DB에 없는 상품 (새로 만듭니다)' : ` · 지난 매입가 ${num(row.cur_price)}원`}
          </div>
          <div className="flex items-center gap-2">
            <span className="text-xs text-gray-500 shrink-0">정가</span>
            <input value={row.new_price || ''} inputMode="numeric"
              onChange={e => setRow({ ...row, new_price: parseInt(e.target.value.replace(/\D/g, '') || '0', 10) })}
              className="flex-1 border rounded px-2 py-1.5" />
            <span className="text-xs">원</span>
          </div>
          {!!row.discount && <div className="text-xs text-gray-500">할인 {num(row.discount)}원{row.sale_end ? ` (~${row.sale_end})` : ''} — 기록만</div>}
          <button disabled={busy || row.new_price <= 0} onClick={saveRow}
            className="w-full bg-blue-600 text-white rounded-lg py-2.5 font-medium disabled:opacity-40">
            💾 저장 + 이 바코드 연결
          </button>
        </div>
      )}
    </div>
  );
}
