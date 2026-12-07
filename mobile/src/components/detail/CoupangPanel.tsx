'use client';
/**
 * 🟠 쿠팡에도 등록 — 사진 등록 화면에서 네이버와 함께 쿠팡에 올린다.
 * 서버(coupang_register_service)가 카테고리 추천 → 고시정보·필수 속성 → 상품 생성.
 * 기본은 임시저장(Wing에서 확인 후 승인요청). 설정(Wing ID·출고지·반품지)은 한 번 저장하면 계속 쓴다.
 */
import { useEffect, useState } from 'react';
import clsx from 'clsx';
import { nreg, CoupangSetup, CoupangPreset } from '@/lib/client/nreg';
import { num } from '@/lib/fmt';

export interface CoupangChoice { enabled: boolean; sale_price: number }

const inp = 'w-full border border-gray-200 rounded px-2 py-1 text-xs';

export default function CoupangPanel({ sale, value, onChange, disabled }: {
  sale: number; value: CoupangChoice; onChange: (v: CoupangChoice) => void; disabled: boolean;
}) {
  const [st, setSt] = useState<CoupangSetup | null>(null);
  const [p, setP] = useState<CoupangPreset | null>(null);
  const [err, setErr] = useState('');
  const [msg, setMsg] = useState('');
  const [open, setOpen] = useState(false);

  useEffect(() => {
    if (!value.enabled || st) return;
    nreg.coupangSetup().then(r => { setSt(r); setP(r.preset); if (!r.preset.vendor_user_id || !r.preset.outbound_code || !r.preset.return_code) setOpen(true); })
      .catch(e => setErr((e as Error).message));
  }, [value.enabled, st]);

  const ready = !!(st?.connected && st.preset.vendor_user_id && st.preset.outbound_code && st.preset.return_code);

  async function save() {
    if (!p) return;
    setErr(''); setMsg('');
    try {
      const r = await nreg.coupangPreset(p);
      setSt(s => s && { ...s, preset: r.preset }); setP(r.preset);
      setMsg('✅ 저장했습니다'); setOpen(false);
    } catch (e) { setErr((e as Error).message); }
  }

  return (
    <div className={clsx('border rounded-lg p-2 space-y-2 text-sm', value.enabled ? 'border-orange-300 bg-orange-50/40' : '')}>
      <label className="flex items-center gap-2 font-semibold text-xs">
        <input type="checkbox" checked={value.enabled} disabled={disabled}
          onChange={e => onChange({ ...value, enabled: e.target.checked, sale_price: value.sale_price || sale })} />
        🟠 쿠팡에도 등록 <span className="font-normal text-gray-500">(네이버 등록 뒤 같은 사진·상세페이지로)</span>
      </label>
      {value.enabled && (
        <div className="space-y-2">
          {err && <div className="text-xs text-red-700 bg-red-50 rounded p-2">❌ {err}</div>}
          {!st && !err && <div className="text-xs text-gray-500">쿠팡 연결 확인 중…</div>}
          {st && !st.connected && <div className="text-xs text-red-700">쿠팡 API 키(액세스·시크릿·업체코드)가 없습니다 — 설정에서 먼저 넣어 주세요.</div>}
          {st?.errors.map(x => <div key={x} className="text-xs text-amber-800 bg-amber-50 rounded p-1.5">⚠️ {x}</div>)}
          {st?.connected && (
            <>
              <label className="block text-xs text-gray-500">쿠팡 판매가 (네이버 {num(sale)}원 · 쿠팡 수수료가 달라 따로 정할 수 있음)
                <input inputMode="numeric" value={value.sale_price ? num(value.sale_price) : ''}
                  onChange={e => onChange({ ...value, sale_price: parseInt(e.target.value.replace(/\D/g, ''), 10) || 0 })} className={inp} />
              </label>
              <div className="text-[11px] text-gray-600">
                {ready ? <>설정: Wing ID {st.preset.vendor_user_id} · 출고지 {st.outbound.find(o => o.code === st.preset.outbound_code)?.name || st.preset.outbound_code}
                  {' · '}반품지 {st.returns.find(o => o.code === st.preset.return_code)?.name || st.preset.return_code}
                  {' · '}{st.preset.request_approval ? '바로 승인요청' : '임시저장(Wing에서 승인요청)'}</>
                  : <span className="text-red-700">쿠팡 등록 설정을 먼저 저장하세요</span>}
                {' '}<button onClick={() => setOpen(o => !o)} className="underline">{open ? '닫기' : '설정'}</button>
              </div>
              {open && p && (
                <div className="border rounded p-2 space-y-1.5 bg-white">
                  <label className="block text-xs text-gray-500">Wing 로그인 ID
                    <input value={p.vendor_user_id} onChange={e => setP({ ...p, vendor_user_id: e.target.value.trim() })} className={inp} />
                  </label>
                  <label className="block text-xs text-gray-500">출고지
                    <select value={p.outbound_code} onChange={e => setP({ ...p, outbound_code: e.target.value })} className={inp}>
                      <option value="">고르세요</option>
                      {st.outbound.map(o => <option key={o.code} value={o.code}>{o.name} {o.address}</option>)}
                    </select>
                  </label>
                  <label className="block text-xs text-gray-500">반품지
                    <select value={p.return_code} onChange={e => setP({ ...p, return_code: e.target.value })} className={inp}>
                      <option value="">고르세요</option>
                      {st.returns.map(o => <option key={o.code} value={o.code}>{o.name} {o.address}</option>)}
                    </select>
                  </label>
                  <div className="grid grid-cols-2 gap-2">
                    <label className="text-xs text-gray-500">기준출고일(일)
                      <input inputMode="numeric" value={p.ship_days} onChange={e => setP({ ...p, ship_days: parseInt(e.target.value, 10) || 1 })} className={inp} />
                    </label>
                    <label className="text-xs text-gray-500">반품배송비(편도, 0=네이버 설정)
                      <input inputMode="numeric" value={p.return_charge} onChange={e => setP({ ...p, return_charge: parseInt(e.target.value.replace(/\D/g, ''), 10) || 0 })} className={inp} />
                    </label>
                  </div>
                  <label className="flex items-center gap-1 text-xs">
                    <input type="checkbox" checked={p.request_approval} onChange={e => setP({ ...p, request_approval: e.target.checked })} />
                    등록하면 바로 승인요청 (끄면 임시저장 — Wing에서 확인 후 승인요청)
                  </label>
                  <button onClick={save} className="w-full bg-orange-500 text-white rounded py-1.5 text-xs">💾 쿠팡 설정 저장</button>
                </div>
              )}
              {msg && <div className="text-xs text-green-700">{msg}</div>}
              <div className="text-[11px] text-gray-500">카테고리는 쿠팡 자동 추천, 고시정보는 표시사항 값(없으면 &apos;상세페이지 참조&apos;)으로 채웁니다. 쿠팡이 실패해도 네이버 등록은 그대로입니다.</div>
            </>
          )}
        </div>
      )}
    </div>
  );
}
