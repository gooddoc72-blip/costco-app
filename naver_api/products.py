"""네이버 API — 상품 조회/등록·카테고리·이미지·가격 수정"""
import time, json, requests, bcrypt, pybase64, math
import re as _re_mod
from datetime import datetime, timedelta, timezone
from .core import get_token

def _get_category_cache_path():
    import os
    # 패키지化로 한 단계 깊어짐 → 앱 루트(naver_api/의 부모) 기준 유지 (기존 캐시 호환)
    base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, "data", "naver_categories.json")



def load_naver_category_cache(client_id, client_secret, force_refresh=False):
    """전체 카테고리를 API에서 받아 로컬 JSON 캐시로 저장.
    캐시가 있으면 바로 반환 (force_refresh=True면 강제 갱신).
    반환: ([{"id": str, "full_name": str}], error_msg)
    """
    import os, json as _json
    import time as _time
    cache_path = _get_category_cache_path()
    _old = None
    if not force_refresh and os.path.exists(cache_path):
        try:
            with open(cache_path, encoding="utf-8") as f:
                _old = _json.load(f)
        except Exception:
            _old = None
        # 네이버는 카테고리를 개편한다 — 30일 넘은 목록은 없어진 번호가 섞여 등록이
        #   'leafCategoryId 유효하지 않음'(400)으로 실패한다. 새로 받되 실패하면 옛 목록을 쓴다.
        if _old and (_time.time() - os.path.getmtime(cache_path)) < 30 * 86400:
            return _old, None

    token, err = get_token(client_id, client_secret)
    if not token:
        return (_old, None) if _old else ([], err)
    headers = {"Authorization": f"Bearer {token}"}
    try:
        resp = requests.get(
            "https://api.commerce.naver.com/external/v1/categories",
            headers=headers,
            params={"page": 1, "pageSize": 100},
            timeout=20,
        )
        if resp.status_code != 200:
            if _old:
                return _old, None
            return [], f"카테고리 조회 실패({resp.status_code})"
        all_cats = resp.json() if isinstance(resp.json(), list) else []
        leaf_cats = [
            {"id": str(c["id"]), "full_name": c.get("wholeCategoryName", c.get("name", ""))}
            for c in all_cats if c.get("last") and c.get("id")
        ]
        if not leaf_cats:
            if _old:
                return _old, None
            return [], "카테고리 목록이 비어 있습니다"
        os.makedirs(os.path.dirname(cache_path), exist_ok=True)
        with open(cache_path, "w", encoding="utf-8") as f:
            _json.dump(leaf_cats, f, ensure_ascii=False)
        return leaf_cats, None
    except Exception as e:
        if _old:
            return _old, None
        return [], str(e)


def leaf_category_map(client_id, client_secret, force_refresh=False):
    """{카테고리ID: 전체 경로} — 지금 등록할 수 있는(맨 아래 단계) 카테고리만. 못 받으면 {}."""
    cats, _ = load_naver_category_cache(client_id, client_secret, force_refresh=force_refresh)
    return {str(c.get("id")): c.get("full_name") or "" for c in (cats or []) if c.get("id")}


def check_leaf_category(client_id, client_secret, cat_id):
    """등록 전 점검 — cat_id가 맨 아래 단계 카테고리인가. 반환: (ok, 전체 경로 또는 사유).

    목록에 없으면 한 번 새로 받아 다시 본다(네이버가 새로 만든 카테고리일 수 있다).
    목록 자체를 못 받으면 막지 않는다(점검 못 함 ≠ 틀림)."""
    cid = str(cat_id or "").strip()
    m = leaf_category_map(client_id, client_secret)
    if not m:
        return True, ""
    if cid in m:
        return True, m[cid]
    m = leaf_category_map(client_id, client_secret, force_refresh=True)
    if not m or cid in m:
        return True, m.get(cid, "") if m else ""
    return False, (f"카테고리 {cid}는 네이버에 등록할 수 있는 맨 아래 단계 카테고리가 아닙니다 "
                   "(중간 단계이거나 네이버가 없앤 번호) — 카테고리를 다시 검색해 고르세요.")



_MODEL_CAT_CACHE = {}


def _model_queries(name):
    """모델 검색어 — 긴 코스트코 상품명은 그대로는 안 걸리므로 점점 줄여 본다."""
    _n = _re_mod.sub(r"\s+", " ", str(name or "")).strip()
    _core = _re_mod.sub(r"[0-9]+(\.[0-9]+)?\s*(g|kg|ml|l|매|개|입|팩|롤|ea|x|×)\b", " ", _n, flags=_re_mod.I)
    _core = _re_mod.sub(r"[\[\]()/,+*×xX]", " ", _core)
    _core = _re_mod.sub(r"\s+", " ", _core).strip()
    _toks = [t for t in _core.split() if len(t) >= 2]
    out = []
    for q in (_n, _core, " ".join(_toks[:4]), " ".join(_toks[:3]), " ".join(_toks[:2])):
        q = q.strip()
        if len(q) >= 2 and q not in out:
            out.append(q)
    return out


def search_product_models(client_id, client_secret, name, size=20):
    """네이버 가격비교 모델 검색 — GET /v1/product-models?name= (commerce-api #720).

    모델에는 **네이버가 직접 정한 카테고리**가 붙어 있다. 반환: ([{id, name, category_id,
    category_name}], error). 응답 모양이 문서마다 달라 키 이름을 넓게 받는다.
    """
    token, err = get_token(client_id, client_secret)
    if not token:
        return [], err
    try:
        r = requests.get("https://api.commerce.naver.com/external/v1/product-models",
                         headers={"Authorization": f"Bearer {token}"},
                         params={"name": str(name)[:100], "page": 1, "size": int(size)}, timeout=15)
    except Exception as e:
        return [], str(e)
    if r.status_code != 200:
        return [], f"모델 검색 실패({r.status_code}) {r.text[:120]}"
    try:
        j = r.json()
    except Exception:
        return [], "모델 검색 응답 해석 실패"
    rows = j if isinstance(j, list) else (j.get("contents") or j.get("content") or j.get("data")
                                          or j.get("productModels") or j.get("models") or [])
    out = []
    for m in rows if isinstance(rows, list) else []:
        if not isinstance(m, dict):
            continue
        _cat = m.get("category") if isinstance(m.get("category"), dict) else {}
        cid = str(m.get("categoryId") or m.get("leafCategoryId") or _cat.get("id") or "").strip()
        if not cid:
            continue
        out.append({"id": str(m.get("id") or ""), "name": str(m.get("name") or m.get("modelName") or ""),
                    "category_id": cid,
                    "category_name": str(m.get("wholeCategoryName") or _cat.get("wholeCategoryName")
                                         or m.get("categoryName") or "")})
    return out, None


def category_from_models(name, client_id, client_secret):
    """상품명 → 네이버 모델 검색 → 상위 결과가 가장 많이 쓰는 카테고리.

    반환: (category_id, full_name, model_name) — 못 찾으면 (None, '', '').
    근거가 약하면(결과 1개인데 이름이 거의 안 겹침) 쓰지 않는다 — 틀린 확신보다 다음 단계가 낫다.
    """
    _key = str(name or "").strip()
    if not _key:
        return None, "", ""
    if _key in _MODEL_CAT_CACHE:
        return _MODEL_CAT_CACHE[_key]
    _want = set(_category_terms(_key)) | {t.lower() for t in _re_mod.findall(r"[A-Za-z]{3,}", _key)}
    # 모델에 붙은 카테고리가 '생활/건강' 같은 상위 단계거나 없어진 번호면 등록이
    #   'leafCategoryId 유효하지 않음'으로 실패한다(땅콩버터 → 생활/건강, 12/6).
    #   지금 등록할 수 있는 카테고리 목록에 있는 것만 센다.
    _leaf = leaf_category_map(client_id, client_secret)
    res = (None, "", "")
    for q in _model_queries(_key):
        models, err = search_product_models(client_id, client_secret, q)
        if err:
            break                                   # 권한·API 오류 — 다음 단계로
        if not models:
            continue
        votes = {}
        for m in models[:10]:
            if _leaf and str(m["category_id"]) not in _leaf:
                continue
            mn = str(m["name"])
            ov = sum(1 for t in _want if t and t.lower() in mn.lower())
            v = votes.setdefault(m["category_id"], {"n": 0, "ov": 0, "full": m["category_name"], "model": mn})
            v["n"] += 1
            v["ov"] = max(v["ov"], ov)
        if not votes:
            continue
        best_id, b = max(votes.items(), key=lambda kv: (kv[1]["ov"] > 0, kv[1]["n"], kv[1]["ov"]))
        if b["ov"] >= 1 and (b["n"] >= 2 or b["ov"] >= 2):
            full = _leaf.get(str(best_id)) or b["full"]
            if not full:
                for c in (load_naver_category_cache(client_id, client_secret)[0] or []):
                    if c["id"] == best_id:
                        full = c["full_name"]
                        break
            res = (best_id, full, b["model"])
            break
    _MODEL_CAT_CACHE[_key] = res
    return res


def search_naver_categories(client_id, client_secret, keyword):
    """캐시에서 키워드로 카테고리 검색 (부분 일치, 대소문자 무시).
    반환: ([{"id": str, "full_name": str}], error_msg)
    """
    cats, err = load_naver_category_cache(client_id, client_secret)
    if err and not cats:
        return [], err
    kw = keyword.strip().lower()
    matched = [c for c in cats if kw in c["full_name"].lower()]
    matched.sort(key=lambda c: (c["full_name"].lower().index(kw), c["full_name"]))
    return matched[:50], None



_CAT_STOP = {"개입", "개", "입", "팩", "박스", "세트", "증량", "특가", "행사", "무료배송",
             "국내산", "수입산", "대용량", "리필", "묶음", "낱개", "정품", "신상품"}


def _category_terms(name):
    """상품명에서 카테고리 검색어 후보 추출 (한글 2자 이상, 숫자·단위·브랜드성 토큰 제외).
    뒤쪽 토큰일수록 품목명일 확률이 높아 뒤에서부터 우선순위를 준다."""
    import re as _re
    toks = []
    for t in _re.split(r"[\s/·,()\[\]]+", str(name or "")):
        t = t.strip()
        if not t or t in _CAT_STOP:
            continue
        if not _re.search(r"[가-힣]{2,}", t):        # 숫자·영문·단위 토큰 제외
            continue
        t = _re.sub(r"[0-9]+.*$", "", t).strip()     # '950mL', '17%' 등 꼬리 제거
        if len(t) >= 2 and t not in toks:
            toks.append(t)
    return list(reversed(toks))[:4]                  # 뒤쪽(품목명) 우선


def suggest_category_for_name(name, client_id, client_secret,
                              ai_key=None, gemini_key=None, extra_terms=None, info=None):
    """① 네이버 모델(가격비교) 검색 → ② AI 추정. info(dict)를 주면 근거를 적는다:
    info['source'] ∈ {'model','ai','score'}, info['model'] = 찾은 모델명."""
    info = info if isinstance(info, dict) else {}
    try:
        _mid, _mfull, _mname = category_from_models(name, client_id, client_secret)
    except Exception:
        _mid = None
    if _mid:
        info['source'], info['model'] = 'model', _mname
        return _mid, _mfull, None
    info['source'] = 'ai' if (ai_key or gemini_key) else 'score'
    return _suggest_category_ai(name, client_id, client_secret, ai_key=ai_key,
                                gemini_key=gemini_key, extra_terms=extra_terms)


def _suggest_category_ai(name, client_id, client_secret,
                         ai_key=None, gemini_key=None, extra_terms=None):
    """상품명으로 네이버 카테고리를 추정한다. 반환: (category_id, full_name, error)

    기존에는 쇼핑검색 API(shop.json)로 유사 상품의 category1~4를 모아 후보로 썼으나,
    네이버가 해당 API를 폐지(404 SE05)해 동작하지 않는다. 대신
      ① AI로 카테고리 검색어 추정 → ② 로컬 카테고리 캐시 검색 → ③ AI로 최종 경로 선택
    순서로 후보를 만든다. AI 키가 없으면 토큰 겹침 점수로 고른다.
    """
    _name = str(name or "").strip()
    if not _name:
        return None, "", "상품명 없음"

    terms = [t for t in (extra_terms or []) if t]
    try:
        import ai_service
        _ai_terms, _ = ai_service.suggest_category_terms(
            _name, api_key=ai_key, gemini_key=gemini_key)
        terms += [t for t in (_ai_terms or []) if t]
    except Exception:
        pass
    terms += _category_terms(_name)

    # AI가 '랩/호일/비닐팩' 처럼 묶어서 답하면 통째로는 캐시에 안 걸리므로 조각도 함께 시도
    import re as _re2
    expanded, _s = [], set()
    for t in terms:
        for part in [t] + _re2.split(r"[/>,·]", str(t)):
            part = part.strip()
            if len(part) >= 2 and part not in _s:
                _s.add(part)
                expanded.append(part)
    terms = expanded

    # 후보 카테고리 수집 (로컬 캐시 검색 — 쇼핑검색 API 불필요)
    cands, seen = [], set()
    for t in terms:
        rows, _ = search_naver_categories(client_id, client_secret, t)
        for c in (rows or [])[:8]:
            fn = c.get("full_name") or ""
            if fn and fn not in seen:
                seen.add(fn)
                cands.append(c)
        if len(cands) >= 40:
            break
    if not cands:
        return None, "", "카테고리 후보 없음"

    # 최종 선택 — AI 우선, 실패 시 토큰 겹침 점수
    paths = [c["full_name"] for c in cands]
    chosen = None
    if ai_key or gemini_key:
        try:
            import ai_service
            chosen, _ = ai_service.suggest_naver_category(
                ai_key, _name, paths, gemini_key=gemini_key)
        except Exception:
            chosen = None
    if chosen:
        for c in cands:
            if c["full_name"] == chosen:
                return c.get("id"), c["full_name"], None
    _nt = set(_category_terms(_name))
    best, bs = cands[0], -1
    for c in cands:
        sc = len(_nt & set(str(c["full_name"]).replace(">", " ").split()))
        if sc > bs:
            bs, best = sc, c
    return best.get("id"), best.get("full_name"), None


def _exif_orientation(im):
    """EXIF Orientation 값 (1=정상, 3=180°, 6=시계90°, 8=반시계90°). 없으면 1."""
    try:
        _ex = im.getexif()
        return int(_ex.get(274) or 1) if _ex else 1
    except Exception:
        return 1


def _exif_upright(im):
    """EXIF 회전 정보를 '실제 픽셀'로 굽는다.

    휴대폰 사진은 센서 방향 그대로 저장하고 '어느 쪽이 위인지'는 EXIF에만 적어둔다.
    그런데 convert("RGB")·resize·JPEG 재저장을 거치면 그 EXIF가 사라져서, 화면에선
    똑바로 보이던 사진이 업로드 후 90도 누워 버린다. PC 스크린샷·다운로드 이미지는
    애초에 이 태그가 없어 관리자만 멀쩡했다.
    """
    try:
        from PIL import ImageOps
        return ImageOps.exif_transpose(im) or im
    except Exception:
        return im


def _flatten_alpha(im, bg=(255, 255, 255)):
    """투명 배경을 흰 바탕에 합성한 뒤 RGB로 내린다.

    PIL의 RGBA→RGB 변환은 알파만 버리고 밑에 깔린 RGB를 그대로 남긴다. 그런데
    대부분의 투명 PNG는 투명 영역을 (0,0,0,0) — 검정+알파0 으로 저장하므로,
    그냥 convert("RGB")하면 투명이었던 자리가 (0,0,0)=검정이 된다. JPEG는
    투명을 지원하지 않아 한 번 저장되면 되돌릴 수 없다.
    실측: 스마트스토어 목록 썸네일(대표이미지) 배경이 검게 나왔다.
    """
    from PIL import Image
    _has_alpha = im.mode in ("RGBA", "LA", "PA") or (
        im.mode == "P" and "transparency" in im.info)
    if not _has_alpha:
        return im.convert("RGB")
    im = im.convert("RGBA")
    _canvas = Image.new("RGB", im.size, bg)
    _canvas.paste(im, mask=im.split()[-1])   # 알파를 마스크로 — 투명 자리에 흰색이 남는다
    return _canvas


def _square_canvas(im, size=1000, bg=(255, 255, 255)):
    """PIL 이미지를 '가운데 기준 정사각 크롭'으로 size×size 로 변환 (흰 여백 없음).
    짧은 변을 한 변으로 하는 정사각을 이미지 중앙에서 잘라냄:
      · 세로로 긴 사진 → 가로에 맞추고 위·아래를 균등하게 잘라냄
      · 가로로 긴 사진 → 세로에 맞추고 좌·우를 균등하게 잘라냄
    _resize_square(업로드)와 resize_square_bytes(미리보기)의 공용 로직 = 결과 동일."""
    from PIL import Image
    im = _exif_upright(im)                  # 폰 사진 90도 눕는 것 방지
    im = _flatten_alpha(im, bg)             # 투명 배경 → 흰 바탕(검게 나오는 것 방지)
    _w, _h = im.size
    _s = min(_w, _h)                       # 정사각 한 변 = 짧은 변
    _left = (_w - _s) // 2                  # 가운데 정렬
    _top = (_h - _s) // 2
    im = im.crop((_left, _top, _left + _s, _top + _s))
    return im.resize((size, size), Image.LANCZOS)


def _resize_fit(src_path, max_w=1000, max_h=12000):
    """비율을 유지한 채 최대 크기 안으로 '축소만' 한다 (크롭 없음).
    세로로 긴 상세페이지 이미지가 정사각 크롭으로 위·아래가 잘리는 것을 막기 위한 용도.
    축소가 필요 없으면 None 반환 → 원본 파일 그대로 업로드."""
    try:
        from PIL import Image
        import tempfile, os as _os
        with Image.open(src_path) as _im0:
            _rot = _exif_orientation(_im0) != 1   # 폰 사진이면 세워서 다시 저장해야 한다
            _im1 = _exif_upright(_im0)
            _w, _h = _im1.size
            if _w <= 0 or _h <= 0:
                return None
            _r = min(max_w / _w, max_h / _h, 1.0)
            if _r >= 1.0 and not _rot:
                return None                      # 이미 작고 회전도 없음 → 원본 그대로
            _im = _flatten_alpha(_im1)   # 투명 배경 → 흰 바탕(검게 나오는 것 방지)
            if _r < 1.0:
                _im = _im.resize(
                    (max(1, int(_w * _r)), max(1, int(_h * _r))), Image.LANCZOS)
        _fd, _out = tempfile.mkstemp(suffix=".jpg")
        _os.close(_fd)
        _im.save(_out, "JPEG", quality=90)
        return _out
    except Exception:
        return None


def _resize_square(src_path, size=1000, bg=(255, 255, 255)):
    """이미지 파일을 1000×1000 정사각 JPEG로 변환 (네이버 업로드용).
    반환: 변환된 임시파일 경로 (실패 시 None → 원본 그대로 업로드)."""
    try:
        from PIL import Image
        import tempfile, os as _os
        with Image.open(src_path) as _im0:
            if _im0.size[0] <= 0 or _im0.size[1] <= 0:
                return None
            canvas = _square_canvas(_im0, size, bg)   # 내부에서 EXIF 세움
        _fd, _out = tempfile.mkstemp(suffix=".jpg")
        _os.close(_fd)
        canvas.save(_out, "JPEG", quality=90)
        return _out
    except Exception:
        return None


def resize_square_bytes(img_bytes, size=1000, bg=(255, 255, 255)):
    """미리보기용 — 이미지 바이트를 1000×1000 정사각 JPEG 바이트로 변환.
    실제 업로드(_resize_square)와 동일 결과. 실패 시 None."""
    try:
        from PIL import Image
        import io
        with Image.open(io.BytesIO(img_bytes)) as _im0:
            canvas = _square_canvas(_im0, size, bg)
        buf = io.BytesIO()
        canvas.save(buf, "JPEG", quality=90)
        return buf.getvalue()
    except Exception:
        return None


def _post_image(headers, path):
    """이미지 파일 1개를 네이버 CDN에 업로드. 반환: (url, err)."""
    import os as _os
    _mt = {".png": "image/png", ".webp": "image/webp",
           ".gif": "image/gif"}.get(_os.path.splitext(path)[-1].lower(), "image/jpeg")
    try:
        with open(path, "rb") as f:
            resp = requests.post(
                "https://api.commerce.naver.com/external/v1/product-images/upload",
                headers=headers,
                files={"imageFiles": (_os.path.basename(path), f, _mt)},
                timeout=60,
            )
    except Exception as e:
        return None, str(e)
    if resp.status_code == 200:
        imgs = resp.json().get("images", [])
        if imgs:
            return imgs[0].get("url"), None
    return None, f"이미지 업로드 실패({resp.status_code}): {resp.text[:300]}"


def upload_product_image(client_id, client_secret, image_source, square=True):
    """
    이미지(로컬 파일 경로 또는 URL)를 네이버 CDN에 업로드.
    square=True  : 1000×1000 정사각형(가운데 크롭) — 대표/추가 이미지용(네이버 권장 규격).
    square=False : 원본 그대로 업로드(리사이즈·재인코딩 없음) — 상세페이지·배너용.
                   네이버가 원본을 거부할 때만 비율 유지 축소로 1회 재시도한다.
    반환: (naver_cdn_url, error_msg)
    """
    token, err = get_token(client_id, client_secret)
    if not token:
        return None, err

    headers = {"Authorization": f"Bearer {token}"}
    tmp_path = None
    resized_path = None

    try:
        if image_source.startswith("http"):
            import tempfile, os
            ext = os.path.splitext(image_source.split("?")[0])[-1].lower()
            if ext not in (".jpg", ".jpeg", ".png", ".webp", ".gif"):
                ext = ".jpg"
            tmp_fd, tmp_path = tempfile.mkstemp(suffix=ext)
            os.close(tmp_fd)
            dl_resp = requests.get(
                image_source,
                headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                    "Referer": "https://www.costco.co.kr/",
                    "Accept": "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8",
                },
                timeout=20,
                stream=True,
            )
            dl_resp.raise_for_status()
            # Content-Type으로 확장자 보정
            ct = dl_resp.headers.get("Content-Type", "")
            if "png" in ct:   ext = ".png"
            elif "webp" in ct: ext = ".webp"
            elif "gif" in ct:  ext = ".gif"
            else:              ext = ".jpg"
            with open(tmp_path, "wb") as f:
                for chunk in dl_resp.iter_content(8192):
                    f.write(chunk)
            src_path = tmp_path
        else:
            src_path = image_source

        if square:
            # 대표/추가 이미지 — 네이버 권장 1000×1000 정사각(가운데 크롭)
            resized_path = _resize_square(src_path)
            _u, _e = _post_image(headers, resized_path or src_path)
            return _u, _e

        # 상세이미지 — 원본 그대로 올린다. 리사이즈·재인코딩하면 텍스트가
        # 뭉개지고 색이 바뀌어 판매자가 만든 상세페이지가 훼손된다.
        _u, _e = _post_image(headers, src_path)
        if _u:
            return _u, None
        # 원본이 네이버 한도(용량/해상도)를 넘어 거부된 경우에만 축소해 재시도.
        # 여기서도 실패하면 그 이미지는 상세페이지에서 통째로 빠지므로,
        # 훼손을 감수하더라도 올리는 쪽이 낫다.
        resized_path = _resize_fit(src_path)
        if not resized_path:
            return None, _e
        _u2, _e2 = _post_image(headers, resized_path)
        if _u2:
            return _u2, None
        return None, _e2 or _e

    except Exception as e:
        return None, str(e)
    finally:
        for _p in (tmp_path, resized_path):
            if _p:
                try:
                    import os
                    os.remove(_p)
                except Exception:
                    pass



def upload_images_batch(client_id, client_secret, image_sources, max_images=9):
    """
    여러 이미지 URL/경로를 네이버 CDN에 순서대로 업로드.
    max_images: 최대 업로드 수 (네이버 추가이미지 최대 9장).
    반환: (naver_cdn_urls: list, errors: list)
    """
    cdn_urls = []
    errors = []
    for src in image_sources[:max_images]:
        url, err = upload_product_image(client_id, client_secret, src)
        if url:
            cdn_urls.append(url)
        else:
            errors.append(f"{src[:80]}: {err}")
    return cdn_urls, errors



def _sanitize_detail_html(html):
    """상세HTML 정제 — 네이버 detailContent가 지원 안 하는 요소 제거.
    카페24 에디봇 등의 <style>/<script>/<head> CSS가 네이버에서 '코드 그대로' 노출되는 문제 해결.
    이미지·본문은 유지."""
    import re as _re
    h = str(html or "")
    # 문서 래퍼/헤드 제거 (style·meta 포함)
    h = _re.sub(r"<!DOCTYPE[^>]*>", "", h, flags=_re.IGNORECASE)
    h = _re.sub(r"<head\b[^>]*>.*?</head>", "", h, flags=_re.IGNORECASE | _re.DOTALL)
    # 어디에 있든 style/script 블록 제거
    h = _re.sub(r"<style\b[^>]*>.*?</style>", "", h, flags=_re.IGNORECASE | _re.DOTALL)
    h = _re.sub(r"<script\b[^>]*>.*?</script>", "", h, flags=_re.IGNORECASE | _re.DOTALL)
    h = _re.sub(r"<link\b[^>]*>", "", h, flags=_re.IGNORECASE)
    # html/body 래퍼 태그만 제거(내용 유지)
    h = _re.sub(r"</?(?:html|body)\b[^>]*>", "", h, flags=_re.IGNORECASE)
    return h.strip()


def _as_date(v):
    """날짜로 읽히면 'yyyy-MM-dd', 아니면 None.

    네이버 식품고시의 제조연월일·유통기한은 **날짜 타입**이다. 여기에 글자를
    넣으면 등록이 통째로 거부된다(실측 400: "날짜 필드[상품 상세페이지 참조]를
    파싱 실패하였습니다 — Text ... could not be parsed at index 0").
    라벨에서 읽은 값은 '2026.12.31' · '제조일로부터 12개월'처럼 제각각이라,
    날짜로 읽히는 것만 통과시키고 나머지는 **필드를 아예 빼는** 쪽을 택한다.
    """
    _s = str(v or "").strip()
    if not _s:
        return None
    # '2026년 12월 31일'처럼 구분자가 여러 글자인 경우도 읽는다
    _m = _re_mod.search(r'(20\d{2})\D{0,3}(\d{1,2})\D{0,3}(\d{1,2})', _s)
    if not _m:
        return None
    _y, _mo, _d = int(_m.group(1)), int(_m.group(2)), int(_m.group(3))
    if not (1 <= _mo <= 12 and 1 <= _d <= 31):
        return None
    return "%04d-%02d-%02d" % (_y, _mo, _d)


def _build_food_notice(fn, name):
    """식품 라벨 dict(fn) → 네이버 FOOD 상품정보제공고시 객체. fn 없으면 None.
    fn 키: food_type, volume, ingredients, storage, manufacturer, importer, expiration, nutrition.
    미상 필드는 '상품 상세페이지 참조'로 채움(고시 누락 방지)."""
    if not fn or not any((fn or {}).values()):
        return None
    _ref = "상품 상세페이지 참조"
    _prod = (fn.get("manufacturer") or "").strip()
    _imp = (fn.get("importer") or "").strip()
    _producer = " / ".join([x for x in (_prod, _imp) if x]) or _ref
    _vol = (fn.get("volume") or "").strip() or _ref
    food = {
        "foodItem":           (fn.get("food_type") or "").strip() or str(name)[:50],
        "producer":           _producer,
        "weight":             _vol,
        "amount":             _vol,
        "productComposition": (fn.get("ingredients") or "").strip() or _ref,
    }
    # 날짜 칸은 날짜로 읽힐 때만 넣는다 (글자를 넣으면 등록 전체가 거부된다)
    _pack = _as_date(fn.get("pack_date") or fn.get("packDate"))
    if _pack:
        food["packDate"] = _pack
    _exp = _as_date(fn.get("expiration"))
    if _exp:
        food["expirationDate"] = _exp
    _keep = (fn.get("storage") or "").strip()
    if _keep:
        food["keep"] = _keep
    _cau = (fn.get("nutrition") or "").strip()
    if _cau:
        food["adCaution"] = _cau[:500]
    return {"productInfoProvidedNoticeType": "FOOD", "food": food}


def _clean_product_attributes(attrs):
    """productAttributes 정제 — 네이버가 받는 형태만 남긴다.

    입력: [{attributeSeq, attributeValueSeq?, attributeRealValue?, attributeRealValueUnitCode?}]
    attributeSeq 없거나 값이 하나도 없는 항목은 버린다(있으면 등록이 400으로 떨어진다).
    """
    out = []
    for a in (attrs or []):
        if not isinstance(a, dict):
            continue
        try:
            _seq = int(a.get("attributeSeq") or 0)
        except (TypeError, ValueError):
            continue
        if _seq <= 0:
            continue
        item = {"attributeSeq": _seq}
        try:
            _vseq = int(a.get("attributeValueSeq") or 0)
        except (TypeError, ValueError):
            _vseq = 0
        if _vseq > 0:
            item["attributeValueSeq"] = _vseq
        _real = str(a.get("attributeRealValue") or "").strip()
        if _real:
            item["attributeRealValue"] = _real[:100]
            _unit = str(a.get("attributeRealValueUnitCode") or "").strip()
            if _unit:
                item["attributeRealValueUnitCode"] = _unit[:20]
        if len(item) > 1:          # seq 말고 값이 하나라도 있어야 유효
            out.append(item)
    return out[:50]


# ── 사용자별 등록 기록·한도 훅 ─────────────────────────────────────
#   naver_api는 DB를 모르는 얇은 래퍼다. 그래서 지연 import + 전면 guard로
#   db_naver_reg가 없거나 깨져도 등록 자체는 절대 막지 않는다(기록만 빠진다).
#   한도 초과만은 의도적으로 등록을 막는다 — 그게 한도의 존재 이유다.

def _reg_log_hook(client_id, pno, product_info):
    try:
        import db_naver_reg
        db_naver_reg.log_by_client_id(client_id, pno, product_info)
    except Exception:
        pass


def _reg_limit_gate(client_id, source='', reg_user=''):
    """한도 초과 시 사유 문자열, 통과면 None.

    source를 함께 넘긴다 — 카페24 대행등록은 관리자가 대신 올려 주는 건이라
    사용자 한도로 막지 않는다(db_naver_reg.LIMIT_EXEMPT_SOURCES).
    reg_user: 누구 스토어에 올리는지 호출부가 알면 넘긴다(키 추정보다 정확).
    """
    try:
        import db_naver_reg
        return db_naver_reg.block_reason_by_client_id(client_id, source=source,
                                                      reg_user=reg_user)
    except Exception:
        return None


#: '인증대상 아님' 표시 — 스마트스토어센터 상품등록의 인증정보 '대상 아님' 체크와 같다.
#  KC만 문자열("TRUE"/"FALSE"/"KC_EXEMPTION_OBJECT")이고 나머지는 boolean이다.
CERT_EXCLUDE_ALL = {
    "kcCertifiedProductExclusionYn": "TRUE",
    "childCertifiedProductExclusionYn": True,
    "greenCertifiedProductExclusionYn": True,
    "chemicalCertifiedProductExclusionYn": True,
}


_CHEM_CERT_IDS = {}   # {카테고리ID: [certificationInfoId…]} — 프로세스 안 캐시


def get_chemical_cert_ids(client_id, client_secret, category_id):
    """카테고리의 생활화학(안전확인·안전기준적합확인) 인증유형 ID — productCertificationInfos용.

    GET /v1/categories/{id} 의 certificationInfos에서 생활화학 항목만 고른다
    (commerce-api discussions #704). 반환: [id, …] (없으면 [])
    """
    _cid = str(category_id or '').strip()
    if not _cid:
        return []
    if _cid in _CHEM_CERT_IDS:
        return _CHEM_CERT_IDS[_cid]
    token, _ = get_token(client_id, client_secret)
    if not token:
        return []
    try:
        r = requests.get(f"https://api.commerce.naver.com/external/v1/categories/{_cid}",
                         headers={"Authorization": f"Bearer {token}"}, timeout=15)
        data = r.json() if r.status_code == 200 else {}
    except Exception:
        data = {}
    ids = []
    for c in (data.get("certificationInfos") or []):
        _txt = " ".join(str(x) for x in (c.get("kindTypes") or c.get("certificationKindTypes")
                                          or [c.get("certificationKindType") or ""]))
        _nm = str(c.get("name") or "")
        if ("CHEMICAL" in _txt.upper()
                or any(k in _nm for k in ("생활화학", "안전확인", "안전기준", "살생물"))):
            try:
                ids.append(int(c.get("id")))
            except (TypeError, ValueError):
                pass
    _CHEM_CERT_IDS[_cid] = ids
    return ids


def _chemical_cert_numbers(product_info):
    """생활화학 신고번호 — 호출측이 주거나, 코스트코 번호(판매자코드)로 표시사항에서 읽는다."""
    _given = [str(x).strip() for x in (product_info.get("chemical_cert_numbers") or [])
              if str(x).strip()]
    if _given:
        return _given
    _cno = str(product_info.get("costco_no") or product_info.get("seller_code") or "").strip()
    if not (_cno.isdigit() and 4 <= len(_cno) <= 7):
        return []
    try:
        import costco_crawler as _cc
        return _cc.parse_chemical_cert_numbers(_cc.fetch_costco_spec(_cno) or {})
    except Exception:
        return []


def _is_cert_error(err):
    """네이버 거부 사유가 '인증정보 필요'인가.

    어린이인증은 인증칸이 아니라 모델명 칸(naverShoppingSearchInfo.modelName)을
    지목하며 '어린이인증 대상'이라고 말한다 — 필드 경로만 보면 놓친다.
    """
    _l = str(err or "").lower()
    return any(k in _l for k in ("productcertificationinfos", "certificationtargetexclude",
                                 "인증대상", "인증 대상", "어린이인증", "생활화학", "인증정보"))


def _barcode_for(seller_code, barcode=None):
    """네이버 판매자 바코드 — 상품 포장 바코드(제조사 880… 등)만 보낸다.

    코스트코 매장 가격표 바코드는 코스트코 안에서만 통해 보내지 않는다(barcode_core 규칙).
    넘겨받은 값이 포장 바코드면 그 값, 아니면 상품번호에 연결된 포장 바코드(낱개 우선).
    못 찾으면 ''."""
    try:
        from barcode_core import naver_barcode
        return naver_barcode(str(seller_code or "").strip(), barcode)
    except Exception:
        return ""


def register_product(client_id, client_secret, product_info):
    """
    네이버 스마트스토어 상품 등록.
    product_info 필수 키:
      name, sale_price, image_url(네이버CDN), category_id
    선택 키:
      stock(default 100), shipping_fee(default 0), detail_content,
      after_service_tel, origin_code('03'=국내, '04'=해외),
      reg_source('manual'|'auto'|'cafe24') / reg_actor — 등록 집계용 경로 표시.
        payload에는 안 들어가고 db_naver_reg 기록에만 쓰인다. 안 넘기면 manual.
    반환: ({"origin_product_no": str}, error_msg)
    """
    _blocked = _reg_limit_gate(
        client_id, source=str((product_info or {}).get('reg_source') or ''),
        reg_user=str((product_info or {}).get('reg_user') or ''))
    if _blocked:
        return None, _blocked

    token, err = get_token(client_id, client_secret)
    if not token:
        return None, err

    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    # 배송비 — deliveryInfo는 _build_delivery_info가 프리셋을 보고 만든다.
    # 여기 두 값은 프리셋이 없을 때의 폴백 경로에서만 쓰인다.
    shipping_fee = int(product_info.get("shipping_fee", 0) or 0)
    fee_type = "FREE" if shipping_fee <= 0 else "PAID"
    # 상품명 하드가드: 같은 키워드 2회 이상 반복 제거 (모든 등록 경로가 지나는 최종 지점)
    from .keywords import dedup_product_name
    # keep_name: 카페24 대행등록 — 원본 상품명을 손대지 않는다(네이버 한도 100자만)
    if product_info.get("keep_name"):
        name = str(product_info.get("name") or "").strip()[:100]
    else:
        name = dedup_product_name(product_info.get("name") or "")[:100]
    # detail_html (코스트코 상세) 우선, 없으면 detail_content, 없으면 기본값
    detail = _sanitize_detail_html(
        product_info.get("detail_html")
        or product_info.get("detail_content")
        or ""
    ) or f"<p>{name}</p>"
    as_tel = product_info.get("after_service_tel") or "1588-1234"
    origin = product_info.get("origin_code") or "03"

    # 혜택(리뷰/구매 포인트) — benefits 없으면 review_points(구형 키)도 받아준다
    if not product_info.get("benefits") and product_info.get("review_points"):
        _rp = product_info.get("review_points") or {}
        product_info = dict(product_info)
        product_info["benefits"] = {
            "text_review": _rp.get("text", 50),
            "photo_review": _rp.get("photo", 100),
            "after_text_review": _rp.get("after_text", 100),
            "after_photo_review": _rp.get("after_photo", 100),
        }

    # 추가이미지: 이미 네이버 CDN URL 목록이어야 함
    extra_image_urls = product_info.get("extra_image_urls") or []
    optional_images = [{"url": u} for u in extra_image_urls if u]

    # ── 필수값 점검 — 예전엔 여기서 KeyError가 나 화면엔 빨간 트레이스백이,
    #    자동등록 루프에서는 **배치 전체가 죽는** 일이 있었다(payload 조립이 try 밖).
    _cat = str(product_info.get("category_id") or "").strip()
    _img = str(product_info.get("image_url") or "").strip()
    try:
        _price = int(float(str(product_info.get("sale_price", 0)).replace(",", "") or 0))
    except (TypeError, ValueError):
        _price = 0
    _missing = ([] if _cat else ["카테고리"]) + ([] if _img else ["대표이미지"])         + ([] if _price > 0 else ["판매가"])
    if _missing:
        return None, "등록 전 확인 필요: " + "·".join(_missing) + "가 비어 있습니다."
    try:
        _ok_cat, _why_cat = check_leaf_category(client_id, client_secret, _cat)
    except Exception:
        _ok_cat, _why_cat = True, ""
    if not _ok_cat:
        return None, _why_cat
    # 네이버는 판매가를 10원 단위로만 받는다. 올림해서 맞춘다(내리면 마진이 준다).
    if _price % 10:
        _price = ((_price // 10) + 1) * 10

    payload = {
        "originProduct": {
            "statusType": "SALE",
            "saleType": "NEW",
            "leafCategoryId": _cat,
            "name": name,
            "detailContent": detail,
            "images": {
                "representativeImage": {"url": _img},
                "optionalImages": optional_images,
            },
            "salePrice": _price,
            "stockQuantity": int(product_info.get("stock", 100)),
            "deliveryInfo": _build_delivery_info(product_info, fee_type, shipping_fee),
            # ⚠️ 키 이름은 'customerBenefit'이다. 예전엔 'benefitInfo'로 보내고 있었는데
            #    네이버가 모르는 필드를 조용히 버려서, 리뷰포인트가 한 건도 적용되지
            #    않았다(등록은 성공하니 아무도 몰랐다). GET origin-products 응답도
            #    customerBenefit으로 돌아온다.
            "customerBenefit": build_customer_benefit(product_info.get("benefits")),
            "detailAttribute": {
                "minorPurchasable": True,   # 미성년자 구매가능
                "unitCapacity": {"unitPriceYn": False},  # 가격표시제 대상(화장지 등) 필수
                "afterServiceInfo": {
                    "afterServiceTelephoneNumber": as_tel,
                    "afterServiceGuideContent": "판매자에게 문의해 주세요.",
                },
                "originAreaInfo": {
                    "originAreaCode": origin,
                    "content": str(product_info.get("origin_content") or "")[:50],
                },
                "productInfoProvidedNotice": {
                    "productInfoProvidedNoticeType": "ETC",
                    "etc": {
                        "itemName":                  name,
                        "modelName":                 (product_info.get("model_name") or name),
                        "manufacturer":              product_info.get("manufacturer") or "상품 상세페이지 참조",
                        "afterServiceDirector":      as_tel,
                        "returnCostReason":          "상품 상세페이지 참조",
                        "noRefundReason":            "상품 상세페이지 참조",
                        "qualityAssuranceStandard":  "상품 상세페이지 참조",
                        "compensationProcedure":     "상품 상세페이지 참조",
                        "troubleShootingContents":   "상품 상세페이지 참조",
                    },
                },
            },
        },
        # 스마트스토어 채널 노출 설정 (필수 — 없으면 등록 400)
        "smartstoreChannelProduct": {
            "naverShoppingRegistration": True,
            "channelProductDisplayStatusType": "ON",
        },
    }
    # 판매자 상품코드(코스트코 번호) + 판매자 바코드 — sellerCodeInfo
    #   바코드를 안 넘긴 경로(자동등록·카페24→네이버 등)도 제품가격 DB에 저장된
    #   바코드를 찾아 함께 올린다. 나중에 바코드로 재고·주문을 찾을 때 쓴다.
    _seller_code = str(product_info.get("seller_code") or "").strip()
    _barcode = _barcode_for(_seller_code, product_info.get("barcode"))
    if _seller_code or _barcode:
        _sci = {}
        if _seller_code:
            _sci["sellerManagementCode"] = _seller_code[:50]
        if _barcode:
            _sci["sellerBarcode"] = _barcode[:50]
        payload["originProduct"]["detailAttribute"]["sellerCodeInfo"] = _sci

    # ── 네이버쇼핑 검색정보(속성) — 브랜드·제조사·모델명 ────────────────
    #   상품 '속성' 영역에 노출되고 쇼핑 검색·카탈로그 매칭에 쓰인다.
    #   예전엔 제조사를 상품정보제공고시(etc)에만 넣어서 속성 칸이 통째로 비어 있었다.
    _nsi = {}
    for _nk, _nv in (("brandName", product_info.get("brand")),
                     ("manufacturerName", product_info.get("manufacturer")),
                     ("modelName", product_info.get("model_name"))):
        _nt = str(_nv or "").strip()
        # 고시 기본문구가 그대로 넘어오면 속성으로는 쓰지 않는다
        if _nt and _nt != "상품 상세페이지 참조":
            _nsi[_nk] = _nt[:50]
    # 브랜드 '카탈로그' 연결은 brandId + brandName(카탈로그와 정확히 일치)이 둘 다 있어야 한다.
    # brandName만 보내면 텍스트 브랜드로만 들어간다(등록은 정상).
    try:
        _bid = int(product_info.get("brand_id") or 0)
    except (TypeError, ValueError):
        _bid = 0
    if _bid > 0 and _nsi.get("brandName"):
        _nsi["brandId"] = _bid
    _has_nsi = bool(_nsi)
    if _has_nsi:
        payload["originProduct"]["detailAttribute"]["naverShoppingSearchInfo"] = _nsi

    # ── 카테고리 속성(productAttributes) — [{attributeSeq, attributeValueSeq|attributeRealValue}] ──
    #   네이버 커머스API에는 '카테고리별 속성 메타 조회' 공개 엔드포인트가 없어
    #   attributeSeq를 알고 있을 때만 넣을 수 있다. 호출측이 주면 그대로 실어보낸다.
    _prod_attrs = _clean_product_attributes(product_info.get("product_attributes"))
    _has_attrs = bool(_prod_attrs)
    if _has_attrs:
        payload["originProduct"]["detailAttribute"]["productAttributes"] = _prod_attrs

    # 연관태그(SEO sellerTags) — [{code, text}] 목록. 있으면 seoInfo에 주입 (최대 10개)
    _seller_tags = product_info.get("seller_tags") or []
    _has_tags = bool(_seller_tags)
    if _has_tags:
        _st_clean = []
        for _t in _seller_tags[:10]:
            _txt = str((_t or {}).get("text") or "").strip()
            if not _txt:
                continue
            _entry = {"text": _txt}
            _code = (_t or {}).get("code")
            if _code not in (None, "", 0):
                _entry["code"] = int(_code)   # 사전 등록 태그만 code 부여
            _st_clean.append(_entry)
        if _st_clean:
            payload["originProduct"]["detailAttribute"]["seoInfo"] = {"sellerTags": _st_clean}
        else:
            _has_tags = False

    # 상품정보제공고시 — **기본은 기타(ETC)**. 모든 칸이 글자라 '상품 상세페이지
    # 참조'로 표기된다(운영 방침). 식품고시(FOOD)를 쓰면 제조연월일·유통기한이
    # **날짜 타입**이라 '상세페이지 참조'를 못 넣는다(넣으면 400: "날짜 필드를
    # 파싱 실패하였습니다"). 라벨에서 읽은 원재료·내용량·보관방법은 상세페이지
    # 표로 이미 들어가므로 정보가 사라지지도 않는다.
    #   FOOD로 내보내려면 product_info['use_food_notice']=True + 날짜를 넣어야 한다.
    _etc_notice = payload["originProduct"]["detailAttribute"]["productInfoProvidedNotice"]
    _food_notice_obj = (_build_food_notice(product_info.get("food_notice"), name)
                        if product_info.get("use_food_notice") else None)
    _has_food = bool(_food_notice_obj)
    if _has_food:
        payload["originProduct"]["detailAttribute"]["productInfoProvidedNotice"] = _food_notice_obj

    def _do_post(_pl):
        resp = requests.post(
            "https://api.commerce.naver.com/external/v2/products",
            headers=headers,
            json=_pl,
            timeout=30,
        )
        if resp.status_code in (200, 201):
            data = resp.json()
            pno = str(data.get("originProductNo") or data.get("productNo") or "")
            if pno:
                _reg_log_hook(client_id, pno, product_info)
                return {"origin_product_no": pno}, None
            # 200인데 번호가 없다 — **등록은 된 것**이다. 실패로 돌려주면 호출측이
            # 다시 올려 같은 상품이 두 번 등록된다(화면엔 '등록 실패: None'만 떴다).
            return {"origin_product_no": "",
                    "warning": "네이버가 상품번호를 주지 않았습니다 — 등록은 된 것으로 "
                               "보이니 스마트스토어에서 확인하세요. 다시 등록하면 중복됩니다."}, None
        return None, f"상품 등록 실패({resp.status_code}): {_format_naver_err(resp)}"

    try:
        _res, _err = _do_post(payload)
        # 제주·도서산간 추가 배송비 형식을 네이버가 거부하면 그것만 빼고 1회 재시도 —
        #   추가 배송비 때문에 등록 자체가 막히면 안 된다.
        _dfee = (payload.get("originProduct", {}).get("deliveryInfo") or {}).get("deliveryFee") or {}
        if _err and _dfee.get("deliveryFeeByArea") and _is_area_error(_err):
            _area_err = _err
            _dfee.pop("deliveryFeeByArea", None)
            _res, _err = _do_post(payload)
            if not _err:
                _res = dict(_res or {})
                _res["warning"] = ("제주·도서산간 추가 배송비는 네이버가 받지 않아 빼고 등록했습니다("
                                   + str(_area_err)[:120] + ")"
                                   + (" · " + _res["warning"] if _res.get("warning") else ""))
                return _res, None
        _chem_nos = []
        # ── 생활화학제품(세제 등) — 표시사항의 신고번호로 인증정보를 넣어 재시도 ──
        #   세제는 실제 인증 대상이라 '인증대상 아님'으로 우회하면 안 된다(거짓 신고).
        #   코스트코 한글표시사항에 신고번호가 있으니 그 번호를 그대로 쓴다.
        if _err and _is_cert_error(_err):
            _chem_nos = _chemical_cert_numbers(product_info)
            _chem_ids = (get_chemical_cert_ids(client_id, client_secret, _cat)
                         if _chem_nos else [])
            _da = payload["originProduct"]["detailAttribute"]
            for _ci in _chem_ids[:3]:
                _da["productCertificationInfos"] = [{
                    "certificationInfoId": _ci,
                    "certificationKindType": "CHEMICAL_CERTIFICATION",
                    "name": "생활화학제품 신고",
                    "certificationNumber": _n,
                    "certificationMark": False,
                } for _n in _chem_nos[:5]]
                _da["certificationTargetExcludeContent"] = {
                    "chemicalCertifiedProductExclusionYn": False}
                _r2, _e2 = _do_post(payload)
                if not _e2:
                    _r2 = dict(_r2 or {})
                    _r2["warning"] = ("생활화학 신고번호 " + ", ".join(_chem_nos[:5])
                                      + "(코스트코 표시사항)로 인증정보를 넣어 등록했습니다"
                                      + (" · " + _r2["warning"] if _r2.get("warning") else ""))
                    return _r2, None
                _err = _e2
            # 신고번호로도 안 되면 원래 상태로 되돌려 아래 경로를 탄다
            _da.pop("productCertificationInfos", None)
            _da.pop("certificationTargetExcludeContent", None)
            if _chem_nos and not _chem_ids:
                _err = (str(_err) + " · 표시사항 신고번호(" + ", ".join(_chem_nos[:3])
                        + ")는 찾았지만 이 카테고리의 생활화학 인증유형을 조회하지 못했습니다")
            elif not _chem_nos and "생활화학" in str(_err):
                _err = (str(_err) + " · 코스트코 표시사항에서 생활화학 신고번호를 찾지 못했습니다"
                        " — 스마트스토어센터에서 신고번호를 직접 입력해 등록하세요")
        # ── 인증대상 아님 표시 — 인증 때문에 거부됐을 때만 붙여 1회 재시도 ──
        #   KC·어린이·친환경·생활화학 인증 대상 카테고리는 인증정보를 넣거나
        #   '인증대상 아님'을 표시해야 등록된다(스마트스토어센터의 그 체크박스).
        #   처음부터 붙이지 않는 이유: 인증과 무관한 카테고리에까지 '아님'을
        #   선언할 필요가 없고, 판매자가 책임지는 표시라 필요한 곳에만 남긴다.
        #   형식: detailAttribute.certificationTargetExcludeContent
        #     kc = 문자열 "TRUE"(대상 아님) / 나머지는 boolean true
        #   (commerce-api-naver discussions #704)
        # 신고번호가 있는 상품(=실제 생활화학 인증 대상)은 '대상 아님'으로 우회하지 않는다
        # 호출부가 정하지 않았으면 전역 설정(대행등록 화면의 '🏷 인증대상 아님' 체크, 기본 켜짐)을 따른다.
        #   예전엔 카페24 대행등록만 넘겨서 네이버 등록 메뉴(상품DB·사진 등록 등)는 인증 대상
        #   카테고리에서 그냥 실패했다(11/11).
        _cx = product_info.get("cert_exclude")
        if _cx is None and _err and _is_cert_error(_err):
            try:
                from db import get_global_setting as _ggs
                _cx = (_ggs('naver_cert_exclude') or '1') == '1'
            except Exception:
                _cx = False
        if (_err and _cx and _is_cert_error(_err)
                and not _chem_nos):
            payload["originProduct"]["detailAttribute"][
                "certificationTargetExcludeContent"] = dict(CERT_EXCLUDE_ALL)
            _res, _err = _do_post(payload)
            if not _err:
                _res = dict(_res or {})
                _res["warning"] = ("인증 대상 카테고리라 '인증대상 아님'으로 표시해 등록했습니다"
                                   + (" · " + _res["warning"] if _res.get("warning") else ""))
                return _res, None
        if not _err:
            return _res, None
        if not (_has_tags or _has_food or _has_nsi or _has_attrs):
            return _res, _err

        # 재시도 — 예전엔 실패하면 무조건 태그를 통째로 버렸다. 그래서 태그와
        # 무관한 오류(가격·카테고리 등)에도 태그가 사라졌다.
        # 이제는 네이버가 지목한 필드를 보고 원인만 뺀다.
        # _format_naver_err가 '[originProduct.detailAttribute.xxx] 메시지' 형태로
        # 필드 경로를 실어준다. **경로에서만** 범인을 찾는다.
        #   ⚠️ 예전엔 오류 문자열 전체에서 'attribute'를 찾았다. 그런데 네이버 경로는
        #      무조건 'originProduct.detailAttribute.…'라서 **거의 모든 오류가
        #      '속성 탓'으로 오인**됐다 → 죄 없는 브랜드·제조사를 뺀 채 2차 요청을
        #      매번 날렸다(실패 1건당 호출 2배 · 429 가속).
        _named = [f.lower() for f in _re_mod.findall(r'\[([^\]]+)\]', str(_err))]
        _le = str(_err).lower()

        def _hit(keys):
            # 지목된 필드 경로에 키가 들어 있으면 그 항목이 범인이다.
            if _named:
                return any(k in f for f in _named for k in keys)
            return False

        _tag_blamed = _hit(('seoinfo', 'sellertags')) or (
            not _named and any(k in _le for k in ('태그', 'sellertag')))
        _food_blamed = _hit(('productinfoprovidednotice',)) or (
            not _named and any(k in _le for k in ('고시', '상품정보제공')))
        _attr_blamed = _hit(('navershoppingsearchinfo', 'productattributes')) or (
            not _named and any(k in _le for k in ('브랜드', '제조사', 'brand', 'manufacturer')))
        _blames_other = bool(_named) and not (_tag_blamed or _food_blamed or _attr_blamed)
        if _blames_other:
            return _res, _err

        _da = payload["originProduct"]["detailAttribute"]
        _dropped = []
        # 지목된 게 없으면(오류 메시지가 불투명) 최후수단으로 전부 빼고 1회 시도.
        _opaque = not (_tag_blamed or _food_blamed or _attr_blamed)
        if _has_tags and (_tag_blamed or _opaque):
            if _da.pop("seoInfo", None) is not None:
                _dropped.append("태그")
        if _has_food and (_food_blamed or _opaque):
            _da["productInfoProvidedNotice"] = _etc_notice
            _dropped.append("식품고시")
        if _has_nsi and (_attr_blamed or _opaque):
            if _da.pop("naverShoppingSearchInfo", None) is not None:
                _dropped.append("속성(브랜드·제조사)")
        if _has_attrs and (_attr_blamed or _opaque):
            if _da.pop("productAttributes", None) is not None:
                _dropped.append("카테고리속성")
        if not _dropped:
            return _res, _err

        _res2, _err2 = _do_post(payload)
        if _err2:
            # 예전엔 1차 오류만 돌려줘, '무엇을 빼고 다시 해도 왜 안 되는지'가 사라졌다.
            return _res, "%s / %s 빼고 재시도 → %s" % (_err, '·'.join(_dropped), _err2)
        if not _err2:
            # 등록은 성공했다 — err로 돌려주면 호출측이 실패로 처리해 큐가
            # 'failed'가 되고, 이미 올라간 상품을 다시 올리려 든다.
            # 경고는 결과에 담아 보낸다.
            _res2 = dict(_res2 or {})
            _res2['warning'] = ("%s 거부되어 제외하고 등록했습니다. (원인: %s)"
                                % ('·'.join(_dropped), str(_err)[:200]))
            return _res2, None
        return _res, _err
    except Exception as e:
        return None, str(e)


# ── 연관태그(SEO sellerTags) 자동 생성 ─────────────────────────────
# 네이버 쇼핑 태그는 '태그사전'에 등록된 태그(code 有)만 검색에 반영됨.
#   · 추천(사전등록) 태그 검색: GET /external/v2/tags/recommend-tags?keyword=  → [{code, text}]
#   · 제한 태그 여부(배치) 조회: GET /external/v2/tags/restricted-tags?tags=... → [{tag, restricted}]
_TAG_RECOMMEND_URL  = "https://api.commerce.naver.com/external/v2/tags/recommend-tags"
_TAG_RESTRICTED_URL = "https://api.commerce.naver.com/external/v2/tags/restricted-tags"


def _recommend_tags_with_token(token, keyword):
    """토큰 재사용용 내부 helper. 반환: [{code:int, text:str}] (code 있는 사전태그만)."""
    kw = (keyword or "").strip()
    if not kw:
        return []
    try:
        resp = requests.get(
            _TAG_RECOMMEND_URL,
            headers={"Authorization": f"Bearer {token}"},
            params={"keyword": kw},
            timeout=15,
        )
        if resp.status_code != 200:
            return []
        data = resp.json()
        out = []
        for it in (data if isinstance(data, list) else []):
            _code = it.get("code")
            _text = (it.get("text") or "").strip()
            if _text and _code is not None:
                out.append({"code": int(_code), "text": _text})
        return out
    except Exception:
        return []


def search_recommend_tags(client_id, client_secret, keyword):
    """추천(사전 등록) 태그 검색. 반환: ([{code, text}], err).
    code가 붙은 태그만 = 검색에 실제 반영되는 '효과 있는' 태그."""
    token, err = get_token(client_id, client_secret)
    if not token:
        return [], err
    return _recommend_tags_with_token(token, keyword), None


def _restricted_set_with_token(token, tag_texts):
    """제한 태그(등록 불가) 텍스트 집합을 반환. 조회 실패 시 빈 집합(전부 통과)."""
    _texts = [t for t in {(x or "").strip() for x in tag_texts} if t]
    if not _texts:
        return set()
    try:
        resp = requests.get(
            _TAG_RESTRICTED_URL,
            headers={"Authorization": f"Bearer {token}"},
            params={"tags": _texts},   # string[] — requests가 tags=a&tags=b 로 직렬화
            timeout=15,
        )
        if resp.status_code != 200:
            return set()
        data = resp.json()
        return {
            (it.get("tag") or "").strip()
            for it in (data if isinstance(data, list) else [])
            if it.get("restricted") and (it.get("tag") or "").strip()
        }
    except Exception:
        return set()


def filter_restricted_tags(client_id, client_secret, tag_texts):
    """제한 태그를 제거하고 남은 태그명 리스트 반환. 반환: (남은 리스트, err)."""
    token, err = get_token(client_id, client_secret)
    if not token:
        return list(tag_texts), err
    _bad = _restricted_set_with_token(token, tag_texts)
    return [t for t in tag_texts if (t or "").strip() not in _bad], None


_TAG_CAND_SYSTEM = (
    "너는 네이버 스마트스토어 SEO 태그 전문가다. 주어진 상품을 사려는 사람이 실제로 "
    "검색할 한국어 키워드를 관련도 높은 순으로 제안한다.\n"
    "규칙:\n"
    "- 반드시 '이 상품 자체'를 가리키는 키워드만. 제품 종류·용도·핵심 특징 위주.\n"
    "- 다른 상품으로 오해될 애매한 부분단어 금지. (예: 넥쿨러인데 '넥밴드'는 블루투스 이어폰으로 "
    "오인되니 금지 → '넥쿨러/목쿨러/쿨링스카프/아이스넥밴드'처럼 명확하게. "
    "고구마칩인데 '간식'만 쓰면 그릇/쟁반으로 오인되니 → '고구마칩/고구마스낵/수입과자'처럼.)\n"
    "- 브랜드명·카테고리명 단독 제외. 2~12자 명사형. 특수문자·이모지 제외. 중복 제거.\n"
    "출력은 오직 JSON 배열 하나. 예: [\"키워드1\",\"키워드2\"] — 설명·코드블록 금지."
)


def _ai_tag_candidates(ai_key, name, category_path, detail, n=24, gemini_key=None):
    """AI로 검색 키워드 후보 생성 (관련도순). 실패 시 상품명 토큰 폴백.
    Gemini 우선 → Claude 폴백 (gemini_key=None → 설정에서 자동 해석)."""
    _cands = []
    try:
        import ai_service, json as _json2, re as _re2
        _msg = (
            f"상품명: {name}\n"
            f"카테고리: {category_path or '미상'}\n"
            f"상세(발췌): {(detail or '')[:300]}\n\n"
            f"위 상품의 검색 키워드 후보를 관련도순으로 {n}개 JSON 배열로."
        )
        _txt, _err, _ = ai_service.ai_complete(
            _TAG_CAND_SYSTEM, _msg,
            gemini_key=ai_service.resolve_gemini_key(gemini_key),
            anthropic_key=ai_key or '', max_tokens=700)
        if _txt:
            _m = _re2.search(r"\[.*\]", _txt, _re2.S)
            if _m:
                _arr = _json2.loads(_m.group(0))
                _cands = [str(x).strip() for x in _arr if str(x).strip()]
    except Exception:
        _cands = []
    if not _cands:  # AI 실패 → 상품명 토큰 폴백
        _cands = [w for w in str(name).replace("/", " ").split() if len(w) >= 2][:n]
    # 정규화 중복 제거 (순서 유지 = 관련도 유지)
    _seen, _out = set(), []
    for _c in _cands:
        _k = _c.lower().replace(" ", "")
        if _k and _k not in _seen:
            _seen.add(_k); _out.append(_c)
    return _out[:n]


def build_seller_tags(client_id, client_secret, ai_key, name, category_path="",
                      detail="", ad_creds=None, limit=10, gemini_key=None):
    """상품등록용 sellerTags 상위 N개 생성.
    1) AI로 검색 키워드 후보 → 2) 추천태그 API 검증(code 有) → 3) 제한태그 제거
    → 4) (ad_creds 있으면) 검색량 우선, 없으면 관련도순 → 상위 limit개.
    반환: ([{code:int, text:str}], info_dict).  info_dict: 진단용(후보수/검증수/제한제거수).
    """
    info = {"candidates": 0, "validated": 0, "after_restricted": 0, "err": None}
    token, err = get_token(client_id, client_secret)
    if not token:
        info["err"] = err
        return [], info

    cands = _ai_tag_candidates(ai_key, name, category_path, detail, gemini_key=gemini_key)
    info["candidates"] = len(cands)

    # 2) 후보별 추천태그 검증 — code 있는 사전태그만 수집 (관련도 순위 = rank 보존)
    validated = {}   # text → {"code", "rank"}
    for _rank, _kw in enumerate(cands):
        for _t in _recommend_tags_with_token(token, _kw):
            _tx = _t["text"]
            if _tx not in validated:
                validated[_tx] = {"code": _t["code"], "rank": _rank}
        time.sleep(0.08)   # rate limit 대비 소량 스로틀
        if len(validated) >= 40:   # 충분히 모이면 조기 종료(호출 절약)
            break
    info["validated"] = len(validated)
    if not validated:
        return [], info

    # 3) 제한 태그 배치 1회 제거
    _bad = _restricted_set_with_token(token, list(validated.keys()))
    for _b in _bad:
        validated.pop(_b, None)
    info["after_restricted"] = len(validated)
    if not validated:
        return [], info

    # 4) 정렬: 검색량 우선(ad_creds) → 없으면 관련도(rank)
    _vols = {}
    if ad_creds and all(ad_creds):
        try:
            from .keywords import keyword_volumes, _norm_kw
            _vmap = keyword_volumes(ad_creds[0], ad_creds[1], ad_creds[2], list(validated.keys()))
            for _tx in validated:
                _pc, _mo, _ = _vmap.get(_norm_kw(_tx), (0, 0, 0))
                _vols[_tx] = int(_pc) + int(_mo)
        except Exception:
            _vols = {}

    def _sort_key(item):
        _tx, _v = item
        return (-_vols.get(_tx, 0), _v["rank"])   # 검색량 desc, 관련도 asc

    _ordered = sorted(validated.items(), key=_sort_key)
    tags = [{"code": v["code"], "text": tx} for tx, v in _ordered[:limit]]
    info["volumes"] = {tx: _vols.get(tx, 0) for tx, _ in _ordered[:limit]}
    return tags, info


# 매칭 정보 디버그 출력용 (마지막 매칭 결과 저장)

def calc_min_price(unit_cost, shipping_cost, box_cost, target_margin_rate):
    """적자 안 나는 최소 판매가 계산 (네이버 수수료 5.5% 기준)"""
    total_cost = unit_cost + shipping_cost + box_cost
    return int(total_cost * (1 + target_margin_rate) / 0.945 / 100) * 100


def get_product_list(client_id, client_secret, channel_seller_id=""):
    """스마트스토어 상품 전체 목록 조회 (판매중 + 판매중지).
    공식: POST /external/v1/products/search (v1, POST + JSON body)
    """
    token, err = get_token(client_id, client_secret)
    if not token:
        return None, err
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    url = "https://api.commerce.naver.com/external/v1/products/search"

    def _extract_delivery_fee(item, cp):
        """배송비 추출 - 네이버 커머스 API 응답 구조에서 다양한 경로 시도"""
        for src in (cp, item):
            if not isinstance(src, dict):
                continue
            # 경로 1: deliveryInfo.deliveryFee.baseFee
            di = src.get("deliveryInfo")
            if isinstance(di, dict):
                df = di.get("deliveryFee")
                if isinstance(df, dict):
                    base = df.get("baseFee") or df.get("baseDeliveryFee")
                    if base is not None:
                        try: return int(base)
                        except: pass
            # 경로 2: deliveryFee.baseFee (cp/item 직속)
            df = src.get("deliveryFee")
            if isinstance(df, dict):
                base = df.get("baseFee") or df.get("baseDeliveryFee") or df.get("deliveryFee")
                if base is not None:
                    try: return int(base)
                    except: pass
            if isinstance(df, (int, float)):
                return int(df)
            # 경로 3: 직접 baseFee
            for k in ("baseFee", "baseDeliveryFee", "deliveryBaseFee"):
                v = src.get(k)
                if v is not None:
                    try: return int(v)
                    except: pass
        return 0

    result = []
    # SALE + OUTOFSTOCK + SUSPENSION 모두 조회
    for status_filter in ["SALE", "OUTOFSTOCK", "SUSPENSION"]:
        page = 1
        while page <= 20:
            body = {
                "searchKeywordType": "",
                "productStatusTypes": [status_filter],
                "page": page,
                "size": 100,
                "orderType": "NO",
                "periodType": "PROD_REG_DAY",
            }
            try:
                resp = requests.post(url, headers=headers, json=body, timeout=20)
            except Exception as e:
                return None, f"네트워크 오류: {e}"
            if resp.status_code != 200:
                # 첫 페이지부터 실패하면 에러, 그 외는 종료
                if page == 1 and status_filter == "SALE":
                    return None, f"[{resp.status_code}] {resp.text[:300]}"
                break
            data = resp.json()
            contents = data.get("contents") or data.get("content") or data.get("products") or []
            for item in contents:
                cps = item.get("channelProducts") or []
                cp = cps[0] if cps else item
                # 상태 추출 (응답에 포함된 실제 상태)
                actual_status = (
                    cp.get("statusType") or item.get("statusType") or
                    cp.get("productStatusType") or item.get("productStatusType") or
                    status_filter
                )
                # 카테고리 경로 추출 (wholeCategoryName 또는 leafCategoryId)
                _whole_cat = (
                    item.get("wholeCategoryName") or cp.get("wholeCategoryName") or
                    item.get("categoryPath") or cp.get("categoryPath") or ""
                )
                result.append({
                    "originProductNo": str(item.get("originProductNo") or cp.get("originProductNo") or ""),
                    "channelProductNo": str(cp.get("channelProductNo") or item.get("channelProductNo") or ""),
                    "productName": cp.get("name") or item.get("name") or "",
                    "salePrice": cp.get("salePrice") or item.get("salePrice") or 0,
                    "deliveryFee": _extract_delivery_fee(item, cp),
                    "status": actual_status,
                    "wholeCategoryName": _whole_cat,
                    # 판매자상품코드(자체상품코드) — 중복 등록 방지 대조용
                    "sellerManagementCode": str(
                        cp.get("sellerManagementCode") or item.get("sellerManagementCode") or ""),
                })
            total = data.get("totalElements") or data.get("total")
            if total is not None and sum(1 for r in result if r["status"] == status_filter or actual_status == status_filter) >= total:
                break
            if len(contents) < 100:
                break
            page += 1
    return result, None


def debug_first_product_response(client_id, client_secret):
    """첫 상품 1개 응답을 raw로 반환 (배송비 필드 위치 디버그용)"""
    token, err = get_token(client_id, client_secret)
    if not token:
        return None, err
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    url = "https://api.commerce.naver.com/external/v1/products/search"
    body = {
        "searchKeywordType": "", "productStatusTypes": ["SALE"],
        "page": 1, "size": 1, "orderType": "NO", "periodType": "PROD_REG_DAY",
    }
    try:
        resp = requests.post(url, headers=headers, json=body, timeout=20)
        if resp.status_code != 200:
            return None, f"[{resp.status_code}] {resp.text[:300]}"
        return resp.json(), None
    except Exception as e:
        return None, str(e)



def get_products_by_nos(client_id, client_secret, product_nos: list):
    """originProductNo 목록으로 개별 상품 정보 조회"""
    token, err = get_token(client_id, client_secret)
    if not token:
        return None, err
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    results = []
    errors = []
    for pno in product_nos:
        pno = str(pno).strip()
        if not pno:
            continue
        try:
            resp = requests.get(
                f"https://api.commerce.naver.com/external/v2/products/origin-products/{pno}",
                headers=headers, timeout=10
            )
            if resp.status_code == 200:
                data = resp.json()
                op = data.get("originProduct", data)
                results.append({
                    "originProductNo": pno,
                    "productName": op.get("name") or data.get("name") or "",
                    "salePrice": op.get("salePrice") or data.get("salePrice") or 0,
                })
            else:
                errors.append(f"{pno}: {resp.status_code}")
        except Exception as e:
            errors.append(f"{pno}: {e}")
    err_msg = ", ".join(errors) if errors else None
    return results, err_msg



def _format_naver_err(resp) -> str:
    """Naver API 에러 응답에서 message + errors 배열까지 추출."""
    try:
        j = resp.json()
        msg = j.get('message', '')
        errs = j.get('errors') or j.get('invalidInputs') or []
        if errs:
            parts = []
            for e in errs[:5]:
                if isinstance(e, dict):
                    f = e.get('field') or e.get('name') or ''
                    m = e.get('message') or e.get('reason') or ''
                    parts.append(f"[{f}] {m}" if f else m)
                else:
                    parts.append(str(e))
            return f"{msg} | invalid: {' / '.join(parts)}"
        return msg or resp.text[:300]
    except Exception:
        return resp.text[:300]


# 네이버 origin product PUT 시 보내면 안 되는 read-only / 시스템 필드

_READONLY_KEYS = {
    'originProductNo', 'productNo', 'channelProductNo',
    'regDate', 'modifiedDate', 'createdDate', 'updatedDate',
    'channelProducts', 'channelServiceType',
    'managerPurchasePoint',  # 적립 관리자 포인트 (계산값일 가능성)
    'representativeImage',   # GET에선 url만 있는 dict이지만 PUT은 images 안에 들어가야 함
    'discountedPrice', 'mobileDiscountedPrice',  # 계산 결과값
    'sellerTags',            # 금칙어 포함된 옛 태그 PUT 시 거부됨 → 가격수정 목적상 항상 제거
    'wholeCategoryName', 'wholeCategoryId',  # leafCategoryId만 있으면 됨
}


# 어디에 있든 발견 시 제거할 태그/검색태그 관련 필드명

_TAG_FIELDS_TO_STRIP = {'sellerTags', 'searchTags', 'searchTagList', 'tagList', 'productTagList'}



def _strip_tag_fields_deep(obj):
    """dict/list 구조를 재귀적으로 탐색하여 _TAG_FIELDS_TO_STRIP 필드 모두 제거 (in-place)."""
    if isinstance(obj, dict):
        for k in list(obj.keys()):
            if k in _TAG_FIELDS_TO_STRIP:
                obj.pop(k, None)
            else:
                _strip_tag_fields_deep(obj[k])
    elif isinstance(obj, list):
        for item in obj:
            _strip_tag_fields_deep(item)



def _sanitize_for_put(d: dict) -> dict:
    """PUT 본문에 부적합한 read-only / 검증 실패 유발 필드 정리."""
    if not isinstance(d, dict):
        return d
    out = {k: v for k, v in d.items() if k not in _READONLY_KEYS}

    # 어디에 있든 태그류 필드는 전부 제거 (금칙어 거부 회피)
    _strip_tag_fields_deep(out)

    # 가격표시제 대상 카테고리: detailAttribute.unitCapacity.unitPriceYn 필수 (boolean)
    # 없거나 문자열이면 false(단위가격 미사용) 채움
    da = out.setdefault('detailAttribute', {})
    if isinstance(da, dict):
        uc = da.setdefault('unitCapacity', {})
        if isinstance(uc, dict):
            cur = uc.get('unitPriceYn')
            if not isinstance(cur, bool):
                uc['unitPriceYn'] = False

    return out



class _PutResp:
    """_put_origin가 돌려주는 응답 — requests 응답처럼 쓰되 안내 문구를 덧붙일 수 있다."""
    def __init__(self, resp, note=''):
        self._r, self.status_code, self._note = resp, resp.status_code, note

    def json(self):
        j = self._r.json()
        if self._note and isinstance(j, dict):
            j = dict(j)
            j['message'] = (str(j.get('message') or '') + ' · ' + self._note).strip(' ·')
        return j

    @property
    def text(self):
        return self._r.text + ((' · ' + self._note) if self._note else '')


def _put_origin(client_id, client_secret, headers, pno, put_body):
    """기존 상품 PUT. 인증정보가 없어 거부되면(세제 등 생활화학 인증 대상 카테고리)
    코스트코 표시사항의 신고번호로 인증정보를 채워 다시 보낸다(12/15).

    왜: 상품명·가격·태그만 고쳐도 네이버는 상품 전체를 다시 검증한다. 인증정보 없이
    등록돼 있던 세제류는 무엇을 고치든 '생활화학/살생물제 인증 종류를 선택' 400이 났다.
    생활화학은 실제 인증 대상이라 '대상 아님'으로 우회하지 않는다(등록 경로와 같은 원칙).
    """
    url = f"https://api.commerce.naver.com/external/v2/products/origin-products/{pno}"
    r = requests.put(url, headers=headers, json=put_body, timeout=20)
    if r.status_code == 200:
        return r
    _err = _format_naver_err(r)
    if not _is_cert_error(_err):
        return r
    op = put_body.get('originProduct') or {}
    da = op.setdefault('detailAttribute', {})
    _sc = str(((da.get('sellerCodeInfo') or {}).get('sellerManagementCode')) or '').strip()
    if not _sc:
        # 센터에서 직접 올린 상품은 판매자코드가 비어 있다 — 네이버↔코스트코 매칭표로 찾는다
        try:
            from db_products import get_shared_naver_costco_map
            _sc = str(get_shared_naver_costco_map().get(str(pno)) or '').strip()
        except Exception:
            _sc = ''
    _nums = _chemical_cert_numbers({'costco_no': _sc}) if _sc else []
    if not _nums:
        return _PutResp(r, "판매자코드(코스트코 번호 %s)의 표시사항에서 생활화학 신고번호를 찾지 못했습니다 "
                           "— 스마트스토어센터에서 이 상품의 인증정보를 한 번 입력하면 이후 수정이 됩니다"
                        % (_sc or '없음'))
    _ids = get_chemical_cert_ids(client_id, client_secret, op.get('leafCategoryId'))
    for _ci in _ids[:3]:
        da['productCertificationInfos'] = [{
            "certificationInfoId": _ci,
            "certificationKindType": "CHEMICAL_CERTIFICATION",
            "name": "생활화학제품 신고",
            "certificationNumber": _n,
            "certificationMark": False,
        } for _n in _nums[:5]]
        da['certificationTargetExcludeContent'] = dict(
            (da.get('certificationTargetExcludeContent') or {}),
            chemicalCertifiedProductExclusionYn=False)
        r2 = requests.put(url, headers=headers, json=put_body, timeout=20)
        if r2.status_code == 200:
            return r2
        r = r2
    return _PutResp(r, "표시사항 신고번호(%s)로 인증정보를 넣어 봤지만 거부됐습니다"
                    % ", ".join(_nums[:3]) if _ids else
                    "신고번호(%s)는 찾았지만 이 카테고리의 생활화학 인증유형을 조회하지 못했습니다"
                    % ", ".join(_nums[:3]))


def resolve_origin_product_no(client_id, client_secret, channel_product_no):
    """channelProductNo(스토어 노출 상품번호)로 originProductNo(원상품번호)를 찾는다.
    가격수정 API는 originProductNo만 받으므로, 저장된 번호가 채널번호일 때 변환용.
    반환: (origin_no, err)"""
    token, err = get_token(client_id, client_secret)
    if not token:
        return None, err
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    url = "https://api.commerce.naver.com/external/v1/products/search"
    target = str(channel_product_no).strip()
    for status in ("SALE", "OUTOFSTOCK", "SUSPENSION", "WAIT", "PROHIBITION"):
        for page in range(1, 21):
            body = {"searchKeywordType": "", "productStatusTypes": [status],
                    "page": page, "size": 100, "orderType": "NO", "periodType": "PROD_REG_DAY"}
            try:
                resp = requests.post(url, headers=headers, json=body, timeout=20)
            except Exception as e:
                return None, f"상품검색 네트워크 오류: {e}"
            if resp.status_code != 200:
                break
            data = resp.json()
            contents = data.get("contents") or data.get("content") or data.get("products") or []
            for it in contents:
                origin = str(it.get("originProductNo") or "")
                for cp in (it.get("channelProducts") or []):
                    if str(cp.get("channelProductNo") or "") == target and origin:
                        return origin, None
            if len(contents) < 100:
                break
    return None, "채널 상품번호에 해당하는 원상품번호를 찾지 못했습니다."



def update_product_price(client_id, client_secret, origin_product_no, new_price,
                         new_shipping_fee=None):
    """스마트스토어 상품 판매가(+배송비) 수정.
    GET origin-products/{번호} → read-only 필드 제거 → salePrice/배송비 교체 → PUT.
    번호가 channelProductNo면 GET이 404 → originProductNo로 변환 후 재조회.
    new_shipping_fee가 None이 아니면 deliveryInfo.deliveryFee.baseFee도 갱신
    (0 이하면 무료배송 전환). (PATCH는 게이트웨이 미지원(GW.NOT_FOUND)이라 사용 안 함)
    반환: (ok, err, used_origin_no)  # used_origin_no: 실제 적용에 쓴 원번호(변환됐으면 새 번호)
    """
    token, err = get_token(client_id, client_secret)
    if not token:
        return False, err, None
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    pno = str(origin_product_no).strip()
    if not pno:
        return False, "상품번호가 비어 있습니다.", None

    def _get(p):
        return requests.get(
            f"https://api.commerce.naver.com/external/v2/products/origin-products/{p}",
            headers=headers, timeout=15)

    try:
        g = _get(pno)
        # 404/403 → channelProductNo로 간주, originProductNo 변환 후 재조회
        # (채널번호를 origin-products로 조회하면 404 또는 403(FORBIDDEN)이 올 수 있음)
        if g.status_code in (403, 404):
            new_origin, rerr = resolve_origin_product_no(client_id, client_secret, pno)
            if new_origin and new_origin != pno:
                pno = new_origin
                g = _get(pno)
            else:
                return False, f"원상품번호를 찾지 못했습니다({g.status_code}). {rerr or ''}".strip(), None
        if g.status_code != 200:
            return False, f"상품 조회 실패({g.status_code}: {_format_naver_err(g)})", None

        data = g.json()
        origin_product = data.get('originProduct') or {}
        if not origin_product:
            return False, f"GET 응답에 originProduct 없음: {str(data)[:200]}", None

        # read-only 제거 + unitCapacity / sellerTags 같은 검증 유발 필드 정리
        origin_product = _sanitize_for_put(dict(origin_product))

        # new_price = 고객이 실제로 결제할 '최종 판매가' 목표.
        # 즉시할인이 걸려 있으면 할인 구조는 그대로 두고, 정가(salePrice)를 보정해
        # (정가 − 할인) = new_price 가 되도록 한다. 할인이 없으면 정가 = new_price.
        _target = int(new_price)
        origin_product['salePrice'] = _target
        _cb = origin_product.get('customerBenefit')
        _disc = ((_cb or {}).get('immediateDiscountPolicy') or {}).get('discountMethod') \
            if isinstance(_cb, dict) else None
        if isinstance(_disc, dict) and _disc.get('value'):
            _dv = int(_disc.get('value') or 0)
            _du = (_disc.get('unitType') or '').upper()
            if _du == 'WON' and _dv > 0:
                origin_product['salePrice'] = _target + _dv          # 정가 = 목표 + 할인액
            elif _du == 'PERCENT' and 0 < _dv < 100:
                origin_product['salePrice'] = int(round(_target / (1 - _dv / 100.0)))  # 정가 = 목표 ÷ (1−할인율)

        # 배송비(택배비) 반영 — 제공된 경우에만
        if new_shipping_fee is not None:
            _di = origin_product.get('deliveryInfo')
            if isinstance(_di, dict):
                _dfee = _di.get('deliveryFee')
                if isinstance(_dfee, dict):
                    _nf = int(new_shipping_fee)
                    if _nf <= 0:
                        _dfee['deliveryFeeType'] = 'FREE'
                        _dfee['baseFee'] = 0
                    else:
                        if _dfee.get('deliveryFeeType') in (None, '', 'FREE'):
                            _dfee['deliveryFeeType'] = 'PAID'
                        _dfee['baseFee'] = _nf

        put_body = {"originProduct": origin_product}
        smartstore = data.get('smartstoreChannelProduct')
        if smartstore:
            put_body["smartstoreChannelProduct"] = _sanitize_for_put(dict(smartstore))

        put_resp = _put_origin(client_id, client_secret, headers, pno, put_body)
        if put_resp.status_code == 200:
            return True, None, pno
        return False, f"판매가 수정 실패({put_resp.status_code}: {_format_naver_err(put_resp)})", None
    except Exception as e:
        return False, f"판매가 수정 예외: {e}", None


def update_product_status(client_id, client_secret, product_no, status_type="SUSPENSION"):
    """스마트스토어 상품 판매상태 변경. status_type: SALE | SUSPENSION | OUTOFSTOCK.
    product_no는 originProductNo 우선, channelProductNo면 origin으로 변환 후 재시도.
    반환: (ok, err)."""
    token, err = get_token(client_id, client_secret)
    if not token:
        return False, err
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    pno = str(product_no).strip()
    if not pno:
        return False, "상품번호가 비어 있습니다."
    st = str(status_type or "").upper()
    if st not in ("SALE", "SUSPENSION", "OUTOFSTOCK"):
        return False, f"허용되지 않은 상태값: {status_type}"

    def _put(p):
        return requests.put(
            f"https://api.commerce.naver.com/external/v1/products/origin-products/{p}/change-status",
            headers=headers, json={"statusType": st}, timeout=20)

    try:
        r = _put(pno)
        if r.status_code in (403, 404):
            new_origin, rerr = resolve_origin_product_no(client_id, client_secret, pno)
            if new_origin and new_origin != pno:
                r = _put(new_origin)
        if r.status_code == 200:
            return True, None
        return False, f"상태변경 실패({r.status_code}: {_format_naver_err(r)})"
    except Exception as e:
        return False, f"상태변경 예외: {e}"


def update_product_name(client_id, client_secret, product_no, new_name):
    """스마트스토어 상품명 수정 (originProduct.name 교체).
    update_product_price와 동일한 GET origin-products → sanitize → PUT 구조 재사용.
    번호가 channelProductNo면 GET 404 → originProductNo로 변환 후 재조회.
    반환: (ok, err, used_origin_no)
    """
    _nm = str(new_name or '').strip()
    if not _nm:
        return False, "변경할 상품명이 비어 있습니다.", None
    token, err = get_token(client_id, client_secret)
    if not token:
        return False, err, None
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    pno = str(product_no).strip()
    if not pno:
        return False, "상품번호가 비어 있습니다.", None

    def _get(p):
        return requests.get(
            f"https://api.commerce.naver.com/external/v2/products/origin-products/{p}",
            headers=headers, timeout=15)

    try:
        g = _get(pno)
        if g.status_code == 404:
            # 저장된 번호가 채널상품번호일 수 있음 → 원상품번호로 변환 후 재조회
            new_origin, rerr = resolve_origin_product_no(client_id, client_secret, pno)
            if new_origin and new_origin != pno:
                pno = new_origin
                g = _get(pno)
            else:
                return False, f"원상품번호를 찾지 못했습니다(404). {rerr or ''}".strip(), None
        if g.status_code == 403:
            return False, ("접근 권한 없음(403) — 이 상품은 현재 커머스 API 키의 스토어 소속이 아닙니다. "
                           "상품이 등록된 스토어의 API 키로 로그인해 수정하세요."), None
        if g.status_code != 200:
            return False, f"상품 조회 실패({g.status_code}: {_format_naver_err(g)})", None

        data = g.json()
        origin_product = data.get('originProduct') or {}
        if not origin_product:
            return False, f"GET 응답에 originProduct 없음: {str(data)[:200]}", None

        origin_product = _sanitize_for_put(dict(origin_product))
        origin_product['name'] = _nm  # ⭐ 상품명만 교체 (가격·옵션 등 나머지는 원본 유지)

        put_body = {"originProduct": origin_product}
        smartstore = data.get('smartstoreChannelProduct')
        if smartstore:
            put_body["smartstoreChannelProduct"] = _sanitize_for_put(dict(smartstore))

        put_resp = _put_origin(client_id, client_secret, headers, pno, put_body)
        if put_resp.status_code == 200:
            return True, None, pno
        return False, f"상품명 수정 실패({put_resp.status_code}: {_format_naver_err(put_resp)})", None
    except Exception as e:
        return False, f"상품명 수정 예외: {e}", None


# ── 구매/리뷰 혜택 (customerBenefit) ───────────────────────────
# 스마트스토어 '혜택 등록' 화면의 포인트 지급 설정에 해당한다.
#   텍스트 리뷰 / 포토·동영상 리뷰 / 한달사용 텍스트 / 한달사용 포토·동영상
#   + 스토어찜 고객 리뷰 추가 / 구매 시 지급 포인트
BENEFIT_KEYS = ('text_review', 'photo_review', 'after_text_review',
                'after_photo_review', 'store_member_review', 'purchase_point')

BENEFIT_LABELS = {
    'text_review':         '텍스트 리뷰',
    'photo_review':        '포토/동영상 리뷰',
    'after_text_review':   '한달사용 텍스트 리뷰',
    'after_photo_review':  '한달사용 포토/동영상 리뷰',
    'store_member_review': '스토어찜 고객 리뷰 추가',
    'purchase_point':      '구매 시 지급 포인트',
}


# ── 배송 설정 (deliveryInfo) ───────────────────────────────────
# 등록 시 상품마다 손대지 않고 한 번에 적용하기 위한 프리셋.
#   ship_cost  : 무료배송으로 등록할 때 판매가에 녹일 택배비(등록 payload엔 안 들어감)
#   fee_type   : FREE(무료) | CHARGE(유료)
#   base_fee   : 유료일 때 구매자에게 부과할 배송비
#   return_fee : 반품 배송비 / exchange_fee : 교환 배송비
#   company    : 택배사 코드 (CJGLS, HANJIN, LOTTE, POST, LOGEN ...)
# deliveryFeeType 허용값은 실측으로 확인했다(잘못된 값을 PUT해 검증 응답을 읽음).
#   FREE / PAID / UNIT_QUANTITY_PAID / CONDITIONAL_FREE / RANGE_QUANTITY_PAID
#   ※ 'CHARGE'는 허용값이 아니다 — 예전 코드가 이걸 보내고 있어서, 유료배송으로
#      등록하는 순간 전부 거부됐을 것이다(그동안 전 상품이 무료라 안 드러났다).
# 유형별 필수 필드(역시 실측):
#   PAID               : baseFee(10원 이상), deliveryFeePayType
#   UNIT_QUANTITY_PAID : baseFee, repeatQuantity, deliveryFeePayType
#   CONDITIONAL_FREE   : baseFee, freeConditionalAmount, deliveryFeePayType
FEE_TYPES = ('FREE', 'PAID', 'UNIT_QUANTITY_PAID', 'CONDITIONAL_FREE')

FEE_TYPE_LABELS = {
    'FREE':               '무료배송',
    'PAID':               '유료배송',
    'UNIT_QUANTITY_PAID': '수량별 배송비',
    'CONDITIONAL_FREE':   '조건부 무료배송',
}

DELIVERY_DEFAULTS = {
    'ship_cost': 3000,
    'fee_type': 'FREE',
    'base_fee': 0,
    'repeat_quantity': 1,             # 수량별: 이 수량마다 배송비를 반복 부과
    'free_conditional_amount': 0,     # 조건부무료: 이 금액 이상이면 무료
    'return_fee': 5000,
    'exchange_fee': 5000,
    'company': 'CJGLS',
    # 지역별 추가 배송비(12/15) — 제주 / 제주 외 도서산간. 0이면 안 받는다.
    #   네이버 deliveryFee.deliveryFeeByArea 로 나간다(build_area_fee).
    'jeju_fee': 3000,
    'island_fee': 5000,
}

DELIVERY_LABELS = {
    'ship_cost':               '택배비(판매가에 포함)',
    'fee_type':                '배송비 유형',
    'base_fee':                '구매자 부담 배송비',
    'repeat_quantity':         '반복부과 수량',
    'free_conditional_amount': '무료 조건금액',
    'return_fee':              '반품 배송비',
    'exchange_fee':            '교환 배송비',
    'company':                 '택배사',
    'jeju_fee':                '제주 추가 배송비',
    'island_fee':              '제주 외 도서산간 추가 배송비',
}

# 네이버 커머스 API 택배사 코드 (자주 쓰는 것만)
DELIVERY_COMPANIES = {
    'CJGLS': 'CJ대한통운', 'HANJIN': '한진택배', 'LOTTE': '롯데택배',
    'POST': '우체국택배', 'LOGEN': '로젠택배', 'KDEXP': '경동택배',
    'CVSNET': 'GS Postbox', 'CUPARCEL': 'CU편의점택배',
}


def merge_delivery(preset):
    """프리셋 dict → 기본값이 채워진 배송 설정."""
    out = dict(DELIVERY_DEFAULTS)
    for _k, _v in (preset or {}).items():
        if _k in out and _v not in (None, ''):
            out[_k] = _v
    for _k in ('ship_cost', 'base_fee', 'repeat_quantity',
               'free_conditional_amount', 'return_fee', 'exchange_fee',
               'jeju_fee', 'island_fee'):
        try:
            out[_k] = max(0, int(out[_k] or 0))
        except (TypeError, ValueError):
            out[_k] = DELIVERY_DEFAULTS[_k]
    _ft = str(out.get('fee_type') or '').upper()
    if _ft == 'CHARGE':          # 옛 저장값 호환 — 네이버 허용값이 아니다
        _ft = 'PAID'
    out['fee_type'] = _ft if _ft in FEE_TYPES else 'FREE'
    if out['fee_type'] != 'FREE':
        out['base_fee'] = max(10, out['base_fee'])       # 네이버 최소 10원
    if out['fee_type'] == 'UNIT_QUANTITY_PAID':
        out['repeat_quantity'] = max(1, out['repeat_quantity'])
    return out


def build_delivery_fee(d):
    """배송 프리셋 → deliveryFee 객체. 유형별 필수 필드를 채운다."""
    _t = d['fee_type']
    if _t == 'FREE':
        return {"deliveryFeeType": "FREE", "baseFee": 0}
    _fee = {
        "deliveryFeeType": _t,
        "baseFee": d['base_fee'],
        "deliveryFeePayType": "PREPAID",   # 선불(주문 시 결제)
    }
    if _t == 'UNIT_QUANTITY_PAID':
        # N개마다 배송비를 다시 부과 (예: 2 → 2개당 3000원)
        _fee["repeatQuantity"] = d['repeat_quantity']
    elif _t == 'CONDITIONAL_FREE':
        _fee["freeConditionalAmount"] = d['free_conditional_amount']
    return _fee


def build_area_fee(d):
    """제주·도서산간 추가 배송비 → deliveryFeeByArea. 둘 다 0이면 None.
    금액이 같으면 2권역(내륙 / 제주 및 도서산간), 다르면 3권역
    (내륙 / 제주 / 제주 외 도서산간)으로 보낸다."""
    _j, _i = int(d.get('jeju_fee') or 0), int(d.get('island_fee') or 0)
    if _j <= 0 and _i <= 0:
        return None
    if _j == _i:
        return {"deliveryAreaType": "AREA_2", "area2extraFee": _j}
    return {"deliveryAreaType": "AREA_3", "area2extraFee": _j, "area3extraFee": _i}


def _is_area_error(err):
    _e = str(err or '')
    return any(_k in _e for _k in ('deliveryFeeByArea', 'area2extraFee', 'area3extraFee',
                                   'deliveryAreaType', '권역', '도서산간', '지역별'))


def _build_delivery_info(product_info, fee_type, shipping_fee):
    """등록 payload의 deliveryInfo. delivery 프리셋이 있으면 반영한다.
    프리셋이 없으면 예전처럼 shipping_fee로 무료/유료만 판단한다(무회귀)."""
    _d = merge_delivery(product_info.get("delivery"))
    _company = (product_info.get("delivery_company") or _d['company'] or 'CJGLS')
    if product_info.get("delivery"):
        _fee = build_delivery_fee(_d)
    elif shipping_fee > 0:
        _fee = {"deliveryFeeType": "PAID", "baseFee": max(10, shipping_fee),
                "deliveryFeePayType": "PREPAID"}
    else:
        _fee = {"deliveryFeeType": "FREE", "baseFee": 0}
    _area = build_area_fee(_d)
    if _area:
        _fee["deliveryFeeByArea"] = _area
    return {
        "deliveryType": "DELIVERY",
        "deliveryAttributeType": "NORMAL",
        "deliveryCompany": _company,
        "deliveryFee": _fee,
        "claimDeliveryInfo": {
            "returnDeliveryFee": _d['return_fee'],
            "exchangeDeliveryFee": _d['exchange_fee'],
        },
    }


def build_customer_benefit(benefits):
    """혜택 dict → 네이버 customerBenefit 구조. 값이 0/없으면 그 항목은 넣지 않는다.

    네이버는 0을 '지급 안 함'으로 받지만, 정책 객체 자체를 빈 값으로 보내면
    거부하는 경우가 있어 유효한 항목만 추린다."""
    b = benefits or {}

    def _i(k):
        try:
            return max(0, int(b.get(k) or 0))
        except (TypeError, ValueError):
            return 0

    out = {}
    _rp = {}
    for _k, _naver in (('text_review', 'textReviewPoint'),
                       ('photo_review', 'photoVideoReviewPoint'),
                       ('after_text_review', 'afterUseTextReviewPoint'),
                       ('after_photo_review', 'afterUsePhotoVideoReviewPoint'),
                       ('store_member_review', 'storeMemberReviewPoint')):
        _v = _i(_k)
        if _v > 0:
            _rp[_naver] = _v
    if _rp:
        out['reviewPointPolicy'] = _rp

    _pp = _i('purchase_point')
    if _pp > 0:
        out['purchasePointPolicy'] = {'value': _pp}
    return out


def update_product_benefits(client_id, client_secret, product_no, benefits):
    """기존 상품의 구매/리뷰 혜택(customerBenefit) 설정.
    update_product_tags와 동일한 GET→sanitize→PUT 구조.
    benefits: {text_review, photo_review, after_text_review, after_photo_review,
               store_member_review, purchase_point} — 0/생략은 미지급.
    반환: (ok, err, used_origin_no)."""
    _cb = build_customer_benefit(benefits)

    token, err = get_token(client_id, client_secret)
    if not token:
        return False, err, None
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    pno = str(product_no).strip()
    if not pno:
        return False, "상품번호가 비어 있습니다.", None

    def _get(p):
        return requests.get(
            f"https://api.commerce.naver.com/external/v2/products/origin-products/{p}",
            headers=headers, timeout=15)

    try:
        g = _get(pno)
        if g.status_code in (403, 404):
            new_origin, rerr = resolve_origin_product_no(client_id, client_secret, pno)
            if new_origin and new_origin != pno:
                pno = new_origin
                g = _get(pno)
            elif g.status_code == 403:
                return False, ("접근 권한 없음(403) — 이 상품은 현재 커머스 API 키의 "
                               "스토어 소속이 아닙니다."), None
            else:
                return False, f"원상품번호를 찾지 못했습니다(404). {rerr or ''}".strip(), None
        if g.status_code != 200:
            return False, f"상품 조회 실패({g.status_code}: {_format_naver_err(g)})", None

        data = g.json()
        origin_product = data.get('originProduct') or {}
        if not origin_product:
            return False, f"GET 응답에 originProduct 없음: {str(data)[:200]}", None

        origin_product = _sanitize_for_put(dict(origin_product))
        # 기존 혜택 중 우리가 안 건드리는 항목(즉시할인·복수구매할인 등)은 보존한다.
        _cur = origin_product.get('customerBenefit')
        _cur = dict(_cur) if isinstance(_cur, dict) else {}
        _cur.pop('reviewPointPolicy', None)
        _cur.pop('purchasePointPolicy', None)
        _cur.update(_cb)
        if _cur:
            origin_product['customerBenefit'] = _cur
        else:
            origin_product.pop('customerBenefit', None)

        put_body = {"originProduct": origin_product}
        smartstore = data.get('smartstoreChannelProduct')
        if smartstore:
            put_body["smartstoreChannelProduct"] = _sanitize_for_put(dict(smartstore))

        put_resp = _put_origin(client_id, client_secret, headers, pno, put_body)
        if put_resp.status_code == 200:
            return True, None, pno
        return False, f"혜택 수정 실패({put_resp.status_code}: {_format_naver_err(put_resp)})", None
    except Exception as e:
        return False, f"혜택 수정 예외: {e}", None


def get_product_benefits(client_id, client_secret, product_no):
    """현재 설정된 혜택 조회 (적용 확인용). 반환: (customerBenefit dict, err)."""
    token, err = get_token(client_id, client_secret)
    if not token:
        return None, err
    r = requests.get(
        f"https://api.commerce.naver.com/external/v2/products/origin-products/"
        f"{str(product_no).strip()}",
        headers={"Authorization": f"Bearer {token}"}, timeout=15)
    if r.status_code != 200:
        return None, f"조회 실패({r.status_code}: {_format_naver_err(r)})"
    return (r.json().get('originProduct') or {}).get('customerBenefit') or {}, None


def update_product_tags(client_id, client_secret, product_no, tags):
    """기존 상품의 연관태그(seoInfo.sellerTags) 교체. tags=[{code,text}] (검증된 태그).
    update_product_name과 동일한 GET→sanitize→PUT 구조. 반환: (ok, err, used_origin_no)."""
    _clean = []
    for _t in (tags or [])[:10]:
        _txt = str((_t or {}).get('text') or '').strip()
        if not _txt:
            continue
        _e = {'text': _txt}
        _code = (_t or {}).get('code')
        if _code not in (None, '', 0):
            _e['code'] = int(_code)
        _clean.append(_e)

    token, err = get_token(client_id, client_secret)
    if not token:
        return False, err, None
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    pno = str(product_no).strip()
    if not pno:
        return False, "상품번호가 비어 있습니다.", None

    def _get(p):
        return requests.get(
            f"https://api.commerce.naver.com/external/v2/products/origin-products/{p}",
            headers=headers, timeout=15)

    try:
        g = _get(pno)
        if g.status_code == 404:
            # 저장된 번호가 채널상품번호일 수 있음 → 원상품번호로 변환 후 재조회
            new_origin, rerr = resolve_origin_product_no(client_id, client_secret, pno)
            if new_origin and new_origin != pno:
                pno = new_origin
                g = _get(pno)
            else:
                return False, f"원상품번호를 찾지 못했습니다(404). {rerr or ''}".strip(), None
        if g.status_code == 403:
            return False, ("접근 권한 없음(403) — 이 상품은 현재 커머스 API 키의 스토어 소속이 아닙니다. "
                           "상품이 등록된 스토어의 API 키로 로그인해 수정하세요."), None
        if g.status_code != 200:
            return False, f"상품 조회 실패({g.status_code}: {_format_naver_err(g)})", None

        data = g.json()
        origin_product = data.get('originProduct') or {}
        if not origin_product:
            return False, f"GET 응답에 originProduct 없음: {str(data)[:200]}", None

        origin_product = _sanitize_for_put(dict(origin_product))   # 옛 태그(금칙어 포함 가능) 제거
        _da = origin_product.setdefault('detailAttribute', {})
        if isinstance(_da, dict):
            _seo = _da.get('seoInfo') if isinstance(_da.get('seoInfo'), dict) else {}
            if _clean:
                _seo['sellerTags'] = _clean          # 검증된 새 태그 주입
                _da['seoInfo'] = _seo
            else:
                _seo.pop('sellerTags', None)          # 빈 목록이면 태그 제거
                if _seo:
                    _da['seoInfo'] = _seo

        put_body = {"originProduct": origin_product}
        smartstore = data.get('smartstoreChannelProduct')
        if smartstore:
            put_body["smartstoreChannelProduct"] = _sanitize_for_put(dict(smartstore))

        put_resp = _put_origin(client_id, client_secret, headers, pno, put_body)
        if put_resp.status_code == 200:
            return True, None, pno
        return False, f"태그 수정 실패({put_resp.status_code}: {_format_naver_err(put_resp)})", None
    except Exception as e:
        return False, f"태그 수정 예외: {e}", None


def get_origin_product_full(client_id, client_secret, product_no):
    """기존 상품의 원본 전체(originProduct + smartstoreChannelProduct)를 조회.
    번호가 channelProductNo면 originProductNo로 변환 후 재조회.
    편집 화면에서 현재 값(상품명·판매가·카테고리·이미지·태그·자체코드·상세)을 불러오는 용도.
    반환: (data_dict, used_origin_no, err)  # data_dict = GET 응답 원본(JSON)
    """
    token, err = get_token(client_id, client_secret)
    if not token:
        return None, None, err
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    pno = str(product_no).strip()
    if not pno:
        return None, None, "상품번호가 비어 있습니다."

    def _get(p):
        return requests.get(
            f"https://api.commerce.naver.com/external/v2/products/origin-products/{p}",
            headers=headers, timeout=15)

    try:
        g = _get(pno)
        if g.status_code in (403, 404):
            new_origin, rerr = resolve_origin_product_no(client_id, client_secret, pno)
            if new_origin and new_origin != pno:
                pno = new_origin
                g = _get(pno)
            elif g.status_code == 403:
                return None, None, ("접근 권한 없음(403) — 이 상품은 현재 커머스 API 키의 스토어 소속이 "
                                    "아닙니다. 상품이 등록된 스토어의 API 키로 로그인하세요.")
            else:
                return None, None, f"원상품번호를 찾지 못했습니다({g.status_code}). {rerr or ''}".strip()
        if g.status_code != 200:
            return None, None, f"상품 조회 실패({g.status_code}: {_format_naver_err(g)})"
        return g.json(), pno, None
    except Exception as e:
        return None, None, f"상품 조회 예외: {e}"


def update_product_full(client_id, client_secret, product_no, updates):
    """기존 상품 종합 수정 — GET origin-products → 필드 교체 → PUT (나머지 원본 보존).
    updates 지원 키(있는 것만 반영):
      name, sale_price, category_id, image_url(대표), extra_image_urls(추가 목록),
      detail_html(상세HTML), seller_tags([{code,text}]), seller_code(자체코드),
      shipping_fee(고객 배송비, 0=무료배송).
    update_product_name/price/tags 와 동일한 GET→sanitize→PUT 구조.
    반환: (ok, err, used_origin_no)
    """
    token, err = get_token(client_id, client_secret)
    if not token:
        return False, err, None
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    pno = str(product_no).strip()
    if not pno:
        return False, "상품번호가 비어 있습니다.", None
    updates = updates or {}

    def _get(p):
        return requests.get(
            f"https://api.commerce.naver.com/external/v2/products/origin-products/{p}",
            headers=headers, timeout=15)

    try:
        g = _get(pno)
        if g.status_code in (403, 404):
            new_origin, rerr = resolve_origin_product_no(client_id, client_secret, pno)
            if new_origin and new_origin != pno:
                pno = new_origin
                g = _get(pno)
            elif g.status_code == 403:
                return False, ("접근 권한 없음(403) — 이 상품은 현재 커머스 API 키의 스토어 소속이 아닙니다. "
                               "상품이 등록된 스토어의 API 키로 로그인해 수정하세요."), None
            else:
                return False, f"원상품번호를 찾지 못했습니다({g.status_code}). {rerr or ''}".strip(), None
        if g.status_code != 200:
            return False, f"상품 조회 실패({g.status_code}: {_format_naver_err(g)})", None

        data = g.json()
        origin_product = data.get('originProduct') or {}
        if not origin_product:
            return False, f"GET 응답에 originProduct 없음: {str(data)[:200]}", None

        # read-only/태그류 제거 (태그는 아래에서 검증본으로 다시 주입)
        origin_product = _sanitize_for_put(dict(origin_product))

        # ── 필드 교체 (updates에 있는 것만) ──
        if updates.get('name'):
            origin_product['name'] = str(updates['name']).strip()[:100]
        if 'sale_price' in updates and updates['sale_price'] is not None:
            origin_product['salePrice'] = int(updates['sale_price'])
        if updates.get('category_id'):
            origin_product['leafCategoryId'] = str(updates['category_id']).strip()
        if updates.get('detail_html'):
            origin_product['detailContent'] = _sanitize_detail_html(updates['detail_html'])

        # 이미지 교체 — 대표/추가 (제공된 경우에만)
        if updates.get('image_url') or ('extra_image_urls' in updates):
            _imgs = origin_product.get('images')
            if not isinstance(_imgs, dict):
                _imgs = {}
            if updates.get('image_url'):
                _imgs['representativeImage'] = {"url": updates['image_url']}
            if 'extra_image_urls' in updates:
                _imgs['optionalImages'] = [{"url": u} for u in (updates.get('extra_image_urls') or []) if u]
            origin_product['images'] = _imgs

        # 고객 배송비 — 호출자가 '바꾼 경우에만' 넣는다. 0이면 무료배송.
        # 이미 유료 계열(조건부무료·수량별 등)이면 유형은 두고 기본 배송비만 바꾼다.
        if updates.get('shipping_fee') is not None:
            _di = origin_product.get('deliveryInfo')
            if isinstance(_di, dict):
                _fee = max(0, int(updates['shipping_fee'] or 0))
                _df = dict(_di.get('deliveryFee') or {})
                if _fee <= 0:
                    _df = {"deliveryFeeType": "FREE", "baseFee": 0}
                elif _df.get('deliveryFeeType', 'FREE') == 'FREE':
                    _df = {"deliveryFeeType": "PAID", "baseFee": max(10, _fee),
                           "deliveryFeePayType": "PREPAID"}
                else:
                    _df['baseFee'] = max(10, _fee)
                _di['deliveryFee'] = _df

        _da = origin_product.setdefault('detailAttribute', {})
        if not isinstance(_da, dict):
            _da = {}
            origin_product['detailAttribute'] = _da

        # 판매자 자체코드(코스트코 번호)
        if 'seller_code' in updates:
            _sc = str(updates.get('seller_code') or '').strip()
            if _sc:
                _sci = _da.get('sellerCodeInfo') if isinstance(_da.get('sellerCodeInfo'), dict) else {}
                _sci['sellerManagementCode'] = _sc[:50]
                if not str(_sci.get('sellerBarcode') or '').strip():
                    _bc = _barcode_for(_sc, updates.get('barcode'))
                    if _bc:
                        _sci['sellerBarcode'] = _bc[:50]
                _da['sellerCodeInfo'] = _sci

        # 연관태그(SEO sellerTags) — 검증된 [{code,text}] (sanitize가 지운 뒤 새로 주입)
        if 'seller_tags' in updates:
            _clean = []
            for _t in (updates.get('seller_tags') or [])[:10]:
                _txt = str((_t or {}).get('text') or '').strip()
                if not _txt:
                    continue
                _e = {'text': _txt}
                _code = (_t or {}).get('code')
                if _code not in (None, '', 0):
                    _e['code'] = int(_code)
                _clean.append(_e)
            _seo = _da.get('seoInfo') if isinstance(_da.get('seoInfo'), dict) else {}
            if _clean:
                _seo['sellerTags'] = _clean
                _da['seoInfo'] = _seo
            else:
                _seo.pop('sellerTags', None)
                if _seo:
                    _da['seoInfo'] = _seo

        put_body = {"originProduct": origin_product}
        smartstore = data.get('smartstoreChannelProduct')
        if smartstore:
            put_body["smartstoreChannelProduct"] = _sanitize_for_put(dict(smartstore))

        put_resp = _put_origin(client_id, client_secret, headers, pno, put_body)
        if put_resp.status_code == 200:
            return True, None, pno
        return False, f"상품 수정 실패({put_resp.status_code}: {_format_naver_err(put_resp)})", None
    except Exception as e:
        return False, f"상품 수정 예외: {e}", None


# ── 정산 내역 조회 ─────────────────────────────────────────
