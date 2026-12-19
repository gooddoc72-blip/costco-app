'use client';
/**
 * 화면 상태를 주소(?key=value)에 적어 두는 useState.
 *
 * Streamlit은 새로고침하면 보던 탭·사람·날짜가 전부 처음으로 돌아갔다. 여기서는
 * 고른 값을 주소에 남겨, 새로고침·뒤로가기·링크 공유에도 같은 자리가 열린다.
 * replaceState라 뒤로가기 기록은 쌓지 않는다. 기본값과 같으면 주소에서 뺀다.
 *
 * useSearchParams를 쓰지 않는다 — 그러면 페이지 전체를 Suspense로 감싸야 하고
 * 값이 바뀔 때마다 라우터가 다시 돈다. 처음 값은 주소에서 바로 읽는다.
 * ⚠️ 서버 렌더에서는 기본값이 나온다 — 이 값으로 그리는 부분은 useMounted()가
 *    true일 때만 그려야 첫 화면이 어긋나지 않는다(기본 탭을 먼저 불러오지도 않는다).
 */
import { useCallback, useEffect, useState } from 'react';

function readParam(key: string): string | null {
  if (typeof window === 'undefined') return null;
  return new URLSearchParams(window.location.search).get(key);
}

function writeParam(key: string, value: string, dflt: string) {
  if (typeof window === 'undefined') return;
  const u = new URL(window.location.href);
  if (!value || value === dflt) u.searchParams.delete(key);
  else u.searchParams.set(key, value);
  // 로그인 토큰(sid)은 한 번 읽은 뒤 sessionStorage에 있으니 주소에 남길 필요가 없다
  u.searchParams.delete('sid');
  window.history.replaceState(window.history.state, '', u.toString());
}

/** 브라우저에서 처음 그린 뒤 true — 주소 값으로 그리는 부분을 감쌀 때 쓴다. */
export function useMounted(): boolean {
  const [m, setM] = useState(false);
  useEffect(() => { setM(true); }, []);
  return m;
}

export function useUrlState(key: string, dflt = ''): [string, (v: string) => void] {
  const [v, setV] = useState<string>(() => readParam(key) ?? dflt);
  const set = useCallback((nv: string) => {
    setV(nv);
    writeParam(key, nv, dflt);
  }, [key, dflt]);
  return [v, set];
}
