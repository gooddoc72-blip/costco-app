// 검색결과 페이지에서 상품 목록을 읽는다.
//
// 네이버쇼핑은 첫 화면 결과를 <script id="__NEXT_DATA__"> 에 통째로 담아 보낸다.
// 화면(HTML 카드)을 긁는 것보다 이쪽이 정확하다 — 순위를 우리가 세지 않고
// 네이버가 준 rank 를 그대로 쓰고, 상품번호·판매처명도 가공 없이 들어 있다.
//
// 이 함수는 chrome.scripting.executeScript({func}) 로 페이지에 주입되어 실행된다.
// 바깥 변수를 쓰면 안 된다(함수 본문만 페이지로 복사된다).
export function readNaverSearchPage() {
  const out = { ok: false, page: null, query: null, products: [], reason: "" };
  // 이 문서가 어느 검색어·몇 페이지인지 — 탭 주소를 바꾼 직후엔 이전 검색어 문서가
  // 아직 남아 있어서, 페이지 번호만 보면 앞 검색어 1페이지를 새 검색어 1페이지로 읽는다.
  try {
    const q = new URLSearchParams(location.search).get("query");
    if (q != null) out.query = q;
  } catch (e) {}
  const body = document.body ? (document.body.innerText || "") : "";
  for (const phrase of ["보안 확인을 완료", "일시적으로 제한", "자동 입력 방지", "비정상적인 검색"]) {
    if (body.indexOf(phrase) >= 0) { out.reason = phrase; return out; }
  }
  const el = document.getElementById("__NEXT_DATA__");
  if (!el) { out.reason = "__NEXT_DATA__ 없음"; return out; }
  let data;
  try { data = JSON.parse(el.textContent); }
  catch (e) { out.reason = "JSON 파싱 실패"; return out; }

  const pp = (data.props && data.props.pageProps) || {};
  const sp = pp.searchParam || {};
  out.page = Number(sp.pagingIndex || (data.query && data.query.pagingIndex) || 0) || null;

  let list = null;
  if (pp.compositeList && Array.isArray(pp.compositeList.list)) list = pp.compositeList.list;
  else if (pp.shoppingResult && Array.isArray(pp.shoppingResult.products)) list = pp.shoppingResult.products;
  if (!list) { out.reason = "상품 목록 경로 없음"; return out; }

  for (const entry of list) {
    const it = (entry && entry.item) ? entry.item : entry;
    if (!it || typeof it !== "object") continue;
    out.products.push({
      rank: it.rank != null ? Number(it.rank) : null,
      isAd: !!(it.adId || it.adcrUrl),
      mallProductId: it.mallProductId ? String(it.mallProductId) : "",
      nvMid: it.nvMid ? String(it.nvMid) : (it.id ? String(it.id) : ""),
      mallName: it.mallName || "",
      title: it.productTitle || it.productName || "",
      mallCount: it.mallCount != null ? Number(it.mallCount) : null,
      lowPrice: it.lowPrice != null ? Number(it.lowPrice) : null
    });
  }
  out.ok = out.products.length > 0;
  if (!out.ok) out.reason = "상품 0개";
  return out;
}

// 예전엔 files:["reader.js"] 로 페이지마다 이 파일을 디스크에서 다시 읽어 주입했다.
// 측정 도중 'Could not load file: reader.js' 로 몇 페이지씩 통째로 실패했다
// (11/30 mistic19 — 백신 검사·동기화 폴더 등으로 파일을 순간 못 읽음).
// 지금은 배경 작업이 시작할 때 한 번 import 해 두고 함수 자체를 주입한다.
