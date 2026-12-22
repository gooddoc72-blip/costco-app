'use client';
/**
 * ④ 확정 — 미리보기(사용자별 물건값·발송건수·그중 온라인몰·미처리) · 정산 방식(이어서 / ♻️ 통째 교체)
 * · 교체하면 빠지는 품목 · 매칭만 하고 확정 안 한 다른 날.
 * 청구액은 물건값만 — 택배비·포장비는 별도 청구(발송건수는 참고).
 */
import { useEffect, useState } from 'react';
import clsx from 'clsx';
import { rfz, FzPreview, RsView } from '@/lib/client/rsettle';
import { num } from '@/lib/fmt';

export default function FinalizePanel({ v, day, busy, nPend, onFinalize, onErr }: {
  v: RsView; day: string; busy: boolean; nPend: number;
  onFinalize: (replace: boolean, p: FzPreview | null) => void; onErr: (m: string) => void;
}) {
  const [p, setP] = useState<FzPreview | null>(null);
  const [replace, setReplace] = useState(false);
  useEffect(() => { setReplace(false); }, [day]);
  useEffect(() => {
    if (!v.matched) return;
    rfz.preview(day).then(setP).catch(e => onErr(e.message || String(e)));
  }, [day, v, onErr]);

  const nUser = (v.users || []).filter(u => u.count).length;
  return (
    <section className="bg-white rounded-xl shadow-sm p-3 space-y-3 border">
      <div className="font-bold text-sm">④ 확정 — 정산 미리보기</div>
      {p && (
        <>
          <div className="overflow-x-auto">
            <table className="w-full text-xs">
              <thead className="bg-gray-50 text-gray-500"><tr>
                <th className="text-left p-1">판매자</th><th className="text-right p-1">발송건수</th>
                <th className="text-right p-1">청구액(물건값)</th><th className="text-right p-1">그중 온라인몰</th><th className="text-right p-1">미처리 발송</th>
              </tr></thead>
              <tbody>{p.users.map(u => (
                <tr key={u.username} className="border-t">
                  <td className="p-1">{u.name}</td><td className="p-1 text-right">{u.ship_count}</td>
                  <td className="p-1 text-right font-semibold">{num(u.goods)}</td>
                  <td className="p-1 text-right text-blue-700">{u.online ? num(u.online) : ''}</td>
                  <td className={clsx('p-1 text-right', u.unhandled && 'text-orange-600 font-semibold')}>{u.unhandled || ''}</td>
                </tr>))}
                <tr className="border-t font-bold"><td className="p-1">합계</td><td />
                  <td className="p-1 text-right">{num(p.total)}</td><td /><td /></tr>
              </tbody>
            </table>
          </div>
          <div className="text-[11px] text-gray-500">청구액 = 물건값만입니다. 택배비·포장비는 별도로 청구하므로 여기 넣지 않습니다(발송건수는 참고).
            확정하면 각 주문의 구입가가 영수증 실단가로 덮어써지고 사용자에게 청구금액으로 보입니다 — 청구는 정산·청구 화면에서.</div>

          <div className="space-y-1 text-sm">
            <div className="text-xs font-semibold text-gray-600">정산 방식
              {p.already.count ? <span className="font-normal text-gray-500"> — 이 날짜에 이미 정산된 품목 {p.already.count}건 · {num(p.already.amount)}원</span> : null}</div>
            <label className="flex items-start gap-2"><input type="radio" checked={!replace} onChange={() => setReplace(false)} />
              <span>➕ <b>이어서 정산</b> — 앞서 정산한 건은 그대로 두고 이번 것만 반영 <span className="text-xs text-gray-500">(영수증을 나눠 올리는 날)</span></span></label>
            <label className="flex items-start gap-2"><input type="radio" checked={replace} onChange={() => setReplace(true)} />
              <span>♻️ <b>이 날짜 다시 정산 — 통째 교체</b> <span className="text-xs text-gray-500">(이번 배치에 없는 건은 청구에서 빠짐 · 같은 날짜를 다시 정산할 때)</span></span></label>
            {replace && (p.gone.length
              ? <div className="bg-orange-50 text-orange-800 rounded-lg p-2 text-xs">
                  ♻️ 교체하면 이번 배치에 없는 <b>{p.gone.length}개 품목 · {num(p.gone_amount)}원</b>이 청구에서 빠집니다 —{' '}
                  {p.gone.slice(0, 8).map(g => `${g.name} ${g.product_name.slice(0, 12)} ${num(g.amount)}원`).join(' · ')}{p.gone.length > 8 ? ' …' : ''}
                  <div className="mt-1">이번 배치에 등장하지 않은 사용자는 건드리지 않습니다.</div></div>
              : <div className="text-xs text-gray-500">교체해도 없어지는 품목이 없습니다.</div>)}
          </div>

          {!!p.open_days.length && (
            <div className="text-xs bg-gray-50 rounded-lg p-2">📌 <b>매칭만 하고 확정 안 한 날</b> —{' '}
              {p.open_days.slice(0, 8).map(o => (
                <a key={o.date} href={`?date=${o.date}`} className="underline mr-2">{o.date} {o.rows}건·{num(o.amount)}원{o.unmatched ? `(미처리 ${o.unmatched})` : ''}</a>))}
            </div>)}
        </>)}

      <button onClick={() => onFinalize(replace, p)} disabled={busy || !!v.undecided || !(v.rows || []).length || nPend > 0}
        className={clsx('w-full py-3 rounded-lg text-white font-bold disabled:opacity-40', replace ? 'bg-orange-600' : 'bg-primary')}>
        ✅ ④ 확정 ({nUser}명 · {num(v.total || 0)}원){replace ? ' · ♻️ 통째 교체' : ''}
      </button>
      {(!!v.undecided || nPend > 0) && <div className="text-xs text-gray-500">
        {nPend > 0 ? '저장하지 않은 변경이 있습니다 — 먼저 💾 저장하세요. ' : ''}
        {v.undecided ? `영수증보다 많이 나간 주문 ${v.undecided}건을 정해야 켜집니다.` : ''}</div>}
    </section>
  );
}
