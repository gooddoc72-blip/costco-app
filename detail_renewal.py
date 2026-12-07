"""🔁 기존 상세페이지 진단·리뉴얼 (기획안 G단계) — 이미 네이버에 올린 상품의 상세페이지를 새 디자인으로.

흐름: 상품번호 → 불러오기(이름·사진·기존 상세 글) → 코드 진단 → 기획안(A, 사실표 = 상품 정보 + 기존 상세 글)
     → 디자인(B·C, 화면) → 교체(apply).
원칙
- 새 사실을 더하지 않는다: 기획안의 사실표는 네이버에 이미 있는 정보(상품명·브랜드·기존 상세 글)뿐이다.
- 바꾸기 전에 기존 상세 HTML을 통째로 백업한다(detail_renewal_backup). 언제든 되돌릴 수 있다.
- 기본으로 기존 상세 내용을 새 디자인 아래에 남긴다(표시사항 표·안내 같은 정보가 사라지지 않게).
"""
import html as _hm
import json
import re
from datetime import datetime

from db_core import get_auth_db

_PSTATIC = re.compile(r'^https://[\w.-]+\.pstatic\.net/[^\s"<>\']+$')
_IMG = re.compile(r'<img\b[^>]*?\bsrc\s*=\s*["\']([^"\']+)["\']', re.I)


def _creds(username):
    from db_products import get_all_settings
    s = get_all_settings(username) or {}
    return s, s.get('api_client_id', ''), s.get('api_client_secret', '')


def html_text(h):
    """상세 HTML → 읽을 수 있는 글(태그·스크립트 제거, 줄 정리)."""
    t = re.sub(r'<(script|style)\b.*?</\1>', ' ', str(h or ''), flags=re.I | re.S)
    t = re.sub(r'<br\s*/?>|</(p|div|li|tr|h\d)>', '\n', t, flags=re.I)
    t = re.sub(r'<[^>]+>', ' ', t)
    t = _hm.unescape(t)
    lines = [re.sub(r'[ \t ]+', ' ', x).strip() for x in t.split('\n')]
    return '\n'.join(x for x in lines if x)


def diagnose(detail_html, banned):
    """기존 상세페이지 코드 진단 → [{level: bad|warn|info|good, msg}]."""
    h = str(detail_html or '')
    txt = html_text(h)
    imgs = _IMG.findall(h)
    out = []
    if not h.strip():
        return [{'level': 'bad', 'msg': '상세페이지가 비어 있습니다'}]
    out.append({'level': 'info', 'msg': f'이미지 {len(imgs)}장 · 글자 {len(txt):,}자'})
    if len(txt) < 80:
        out.append({'level': 'warn', 'msg': '글자가 거의 없습니다 — 검색·화면낭독기가 읽을 내용이 없음(이미지만 있는 상세)'})
    if not imgs:
        out.append({'level': 'warn', 'msg': '이미지가 없습니다 — 첫 화면에 보여 줄 사진이 없음'})
    if len(imgs) > 20:
        out.append({'level': 'warn', 'msg': f'이미지가 {len(imgs)}장 — 휴대폰에서 너무 길고 느릴 수 있음'})
    found = sorted({b for b in banned if b and b in txt})
    if found:
        out.append({'level': 'bad', 'msg': '위반 소지 표현: ' + ', '.join(found[:12])})
    if '<table' not in h.lower():
        out.append({'level': 'warn', 'msg': '제품 상세정보 표(원재료·보관 등)가 없습니다'})
    if not re.search(r'(배송|교환|반품)', txt):
        out.append({'level': 'info', 'msg': '배송·교환 안내 글이 없습니다(네이버 기본 안내만 보임)'})
    if not any(x['level'] in ('bad', 'warn') for x in out):
        out.append({'level': 'good', 'msg': '큰 문제는 없습니다 — 디자인·첫 화면 메시지를 개선할 수 있습니다'})
    return out


def text_facts(txt, n=8, size=280):
    """기존 상세 글 → 사실표 추가 행(기존 상세 1..n). 사실표가 이 글 밖의 사실을 만들지 않게 하는 근거."""
    out, cur = [], ''
    for line in str(txt or '').split('\n'):
        if len(cur) + len(line) + 1 > size and cur:
            out.append(cur)
            cur = ''
        cur = (cur + ' ' + line).strip()[:size]
        if len(out) >= n:
            break
    if cur and len(out) < n:
        out.append(cur)
    return [{'k': f'기존 상세 {i + 1}', 'v': v, 'src': '기존 상세페이지'} for i, v in enumerate(out)]


def load(username, product_no):
    """네이버 상품 → 화면용 정보 + 진단. 실패면 ValueError."""
    import naver_api
    import detail_design as dd
    s, cid, sec = _creds(username)
    if not (cid and sec):
        raise ValueError('네이버 커머스 API 키가 없습니다 (설정에서 먼저 넣어 주세요)')
    data, origin, err = naver_api.get_origin_product_full(cid, sec, str(product_no).strip())
    if not data:
        raise ValueError(err or '상품을 불러오지 못했습니다')
    op = data.get('originProduct') or {}
    da = op.get('detailAttribute') or {}
    si = da.get('naverShoppingSearchInfo') or {}
    imgs = op.get('images') or {}
    photos = [x for x in [(imgs.get('representativeImage') or {}).get('url')]
              + [i.get('url') for i in imgs.get('optionalImages') or []] if x]
    cat_full = ''
    try:
        from naver_api.products import leaf_category_map
        cat_full = leaf_category_map(cid, sec).get(str(op.get('leafCategoryId') or ''), '')
    except Exception:
        pass
    h = op.get('detailContent') or ''
    txt = html_text(h)
    cfg = dd.get_cfg()
    return {
        'origin_no': str(origin), 'name': op.get('name') or '', 'sale': int(op.get('salePrice') or 0),
        'cat_full': cat_full, 'brand': si.get('brandName') or '', 'manufacturer': si.get('manufacturerName') or '',
        'seller_code': ((da.get('sellerCodeInfo') or {}).get('sellerManagementCode') or ''),
        'photos': photos[:10], 'detail_html': h, 'detail_text': txt[:4000],
        'detail_imgs': [u for u in _IMG.findall(h)][:40],
        'diagnosis': diagnose(h, cfg['banned']), 'extra_facts': text_facts(txt),
    }


def fetch_image(url):
    """네이버 이미지(pstatic) → (bytes, mime). 화면 캔버스는 다른 사이트 사진을 못 쓰므로 서버가 대신 받아 넘긴다."""
    import requests
    u = str(url or '').strip()
    if not _PSTATIC.match(u):
        raise ValueError('네이버 이미지 주소만 받을 수 있습니다')
    r = requests.get(u, timeout=20, headers={'User-Agent': 'Mozilla/5.0'})
    if r.status_code != 200:
        raise ValueError(f'이미지를 받지 못했습니다({r.status_code})')
    if len(r.content) > 8_000_000:
        raise ValueError('이미지가 너무 큽니다')
    mt = (r.headers.get('Content-Type') or 'image/jpeg').split(';')[0]
    return r.content, mt if mt.startswith('image/') else 'image/jpeg'


# ── 백업·교체·되돌리기 ───────────────────────────────────────────
def _ensure(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS detail_renewal_backup (
        id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT, username TEXT, origin_no TEXT,
        product_name TEXT, old_html TEXT, new_html TEXT, design_imgs INTEGER, log_id INTEGER,
        status TEXT, restored_at TEXT)""")


def build_html(s, urls, text, old_html, keep_old=True):
    """새 상세 = 디자인(상단·하단 공통 포함) + (선택) 기존 상세 내용."""
    from photo_register_service import build_detail_design
    old = ''
    if keep_old and str(old_html or '').strip():
        old = ('<div style="padding:28px 0 8px;font-size:15px;color:#888;text-align:center">— 상세 정보 —</div>'
               + str(old_html))
        # 기존 상세에 상단·하단 공통 이미지가 이미 들어 있다 — 두 번 붙지 않게 뺀다
        s = {**s, 'naver_detail_top_img': '', 'naver_detail_bottom_img': ''}
    return build_detail_design(s, urls, text, old)


def apply(username, origin_no, urls, text='', keep_old=True, log_id=None, tone=''):
    """기존 상세를 백업하고 새 상세로 교체. 반환 {ok, backup_id}. 실패면 ValueError."""
    import naver_api
    from photo_register_service import design_urls
    s, cid, sec = _creds(username)
    urls = design_urls(urls)
    if not urls:
        raise ValueError('디자인 이미지가 없습니다')
    data, origin, err = naver_api.get_origin_product_full(cid, sec, str(origin_no))
    if not data:
        raise ValueError(err or '상품을 불러오지 못했습니다')
    op = data.get('originProduct') or {}
    old = op.get('detailContent') or ''
    new = build_html(s, urls, text, old, keep_old)
    conn = get_auth_db()
    try:
        _ensure(conn)
        cur = conn.execute(
            "INSERT INTO detail_renewal_backup (created_at, username, origin_no, product_name, old_html, new_html,"
            " design_imgs, log_id, status) VALUES (?,?,?,?,?,?,?,?, 'pending')",
            (datetime.now().strftime('%Y-%m-%d %H:%M:%S'), username, str(origin), op.get('name') or '',
             old, new, len(urls), int(log_id) if log_id else None))
        bid = cur.lastrowid
        conn.commit()
    finally:
        conn.close()
    ok, err2, _ = naver_api.update_product_full(cid, sec, str(origin), {'detail_html': new})
    conn = get_auth_db()
    try:
        conn.execute("UPDATE detail_renewal_backup SET status=? WHERE id=?", ('applied' if ok else 'failed', bid))
        conn.commit()
    finally:
        conn.close()
    if not ok:
        raise ValueError(f'상세페이지 교체 실패: {err2}')
    if log_id:
        try:
            import detail_design
            detail_design.mark_registered(log_id, username, str(origin), len(urls), tone)
        except Exception:
            pass
    return {'ok': True, 'backup_id': bid, 'origin_no': str(origin)}


def history(username, limit=30):
    conn = get_auth_db()
    try:
        _ensure(conn)
        rows = conn.execute(
            "SELECT id, created_at, origin_no, product_name, design_imgs, status, restored_at"
            " FROM detail_renewal_backup WHERE username=? ORDER BY id DESC LIMIT ?", (username, int(limit))).fetchall()
        return [dict(zip(['id', 'created_at', 'origin_no', 'name', 'design_imgs', 'status', 'restored_at'], r))
                for r in rows]
    finally:
        conn.close()


def restore(username, backup_id):
    """백업해 둔 예전 상세 HTML로 되돌린다."""
    import naver_api
    conn = get_auth_db()
    try:
        _ensure(conn)
        r = conn.execute("SELECT origin_no, old_html FROM detail_renewal_backup WHERE id=? AND username=?",
                         (int(backup_id), username)).fetchone()
    finally:
        conn.close()
    if not r:
        raise ValueError('백업을 찾지 못했습니다')
    if not str(r[1] or '').strip():
        raise ValueError('예전 상세페이지가 비어 있어 되돌릴 수 없습니다')
    _s, cid, sec = _creds(username)
    ok, err, _ = naver_api.update_product_full(cid, sec, r[0], {'detail_html': r[1]})
    if not ok:
        raise ValueError(f'되돌리기 실패: {err}')
    conn = get_auth_db()
    try:
        conn.execute("UPDATE detail_renewal_backup SET status='restored', restored_at=? WHERE id=?",
                     (datetime.now().strftime('%Y-%m-%d %H:%M:%S'), int(backup_id)))
        conn.commit()
    finally:
        conn.close()
    return {'ok': True, 'origin_no': r[0]}
