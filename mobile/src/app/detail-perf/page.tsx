'use client';
/**
 * 📈 상세페이지 성과 (기획안 F단계) — 디자인으로 등록·리뉴얼한 상품의 전후 주문 비교.
 * 같은 길이 창(기본 14일)의 하루 평균 판매 수량을 비교한다. 후 창이 덜 찼으면 지난 날수로 평균.
 * 가격·계절·광고·재고가 함께 바뀌므로 참고 지표다.
 */
import { useEffect, useState } from 'react';
import clsx from 'clsx';
import Header from '@/components/Header';
import BottomNav from '@/components/BottomNav';
import AiGate from '@/components/detail/AiGate';
import { ddesign, PerfItem } from '@/lib/client/ddesign';
import { num } from '@/lib/fmt';

function DetailPerfPageInner() {
  const [days, setDays] = useState(14);
  const [items, setItems] = useState<PerfItem[] | null>(null);
  const [err, setErr] = useState('');

  useEffect(() => {
    setItems(null); setErr('');
    ddesign.performance(days).then(r => setItems(r.items)).catch(e => setErr((e as Error).message));
  }, [days]);

  return (
    <>
      <Header title="📈 상세페이지 성과" subtitle="디자인 등록·리뉴얼 전후 하루 평균 판매 수량" />
      <main className="px-4 pt-3 pb-24 space-y-3">
        <div className="flex gap-1">
          {[7, 14, 30].map(d => (
            <button key={d} onClick={() => setDays(d)}
              className={clsx('text-xs rounded-full px-3 py-1 border', d === days ? 'bg-gray-900 text-white' : 'bg-white')}>{d}일 창</button>
          ))}
        </div>
        <div className="text-[11px] text-gray-500">
          주문 수집(주문 이력)에 들어온 주문만 셉니다 · 취소·반품 제외 · 가격·계절·광고도 함께 바뀌므로 참고용입니다.
          신규 등록은 &apos;전&apos;이 없으니 &apos;후&apos;만 보세요.
        </div>
        {err && <div className="bg-red-50 text-red-700 p-3 rounded-lg text-sm">❌ {err}</div>}
        {!items && !err && <div className="text-sm text-gray-500">⏳ 불러오는 중…</div>}
        {items && !items.length && <div className="text-sm text-gray-400">아직 디자인으로 등록·교체한 상품이 없습니다.</div>}
        {items?.map((x, i) => (
          <div key={i} className="bg-white rounded-xl border p-3 text-sm space-y-1">
            <div className="flex justify-between gap-2">
              <span className="font-medium min-w-0 truncate">{x.name || `#${x.origin_no}`}</span>
              <span className="shrink-0 text-[11px] text-gray-500">{x.kind === 'renewal' ? '🔁 리뉴얼' : '🆕 신규'} · {x.date}</span>
            </div>
            <div className="grid grid-cols-3 gap-2 text-xs">
              <div className="bg-gray-50 rounded p-2">
                <div className="text-gray-500">전 {days}일</div>
                <div><b>{x.before.qty}</b>개 · {x.before.orders}건</div>
                <div className="text-gray-400">{num(x.before.amount)}원</div>
              </div>
              <div className="bg-gray-50 rounded p-2">
                <div className="text-gray-500">후 {x.after_days}일{!x.complete && ' (진행 중)'}</div>
                <div><b>{x.after.qty}</b>개 · {x.after.orders}건</div>
                <div className="text-gray-400">{num(x.after.amount)}원</div>
              </div>
              <div className={clsx('rounded p-2', x.change_pct == null ? 'bg-gray-50' : x.change_pct >= 0 ? 'bg-green-50 text-green-800' : 'bg-red-50 text-red-700')}>
                <div className="text-gray-500">하루 평균</div>
                <div>{x.per_day_before} → {x.per_day_after ?? '–'}</div>
                <div className="font-semibold">{x.change_pct == null ? '비교 불가' : `${x.change_pct > 0 ? '+' : ''}${x.change_pct}%`}</div>
              </div>
            </div>
            <div className="text-[11px] text-gray-400">#{x.origin_no} · 디자인 {x.imgs}장</div>
          </div>
        ))}
      </main>
      <BottomNav />
    </>
  );
}

// 🎨 관리자 + 관리자가 오픈한 사용자만 (12/7)
export default function DetailPerfPage() {
  return <AiGate title="📈 상세페이지 성과" kind="design"><DetailPerfPageInner /></AiGate>;
}
