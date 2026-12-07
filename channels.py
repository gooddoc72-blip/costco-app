"""🛍 상품등록 채널 목록 — PC '상품등록' 탭과 모바일 /m/register가 같이 쓴다.

채널을 하나 추가할 때 여기 한 줄을 더한다. 각 채널은
  - keys: 연결 여부를 판단할 설정 키(사용자 설정 app 값; 값 자체는 화면에 내보내지 않는다)
  - register: 'ready'(이 프로그램에서 등록 가능) / 'planned'(준비 중)
  - needs: 준비 중 채널이 실제 등록까지 필요한 것(사용자 안내용)
"""

CHANNELS = [
    {
        'key': 'naver', 'name': '네이버 스마트스토어', 'short': '네이버', 'icon': '🟢',
        'keys': ['api_client_id', 'api_client_secret'],
        'register': 'ready',
        'needs': [],
        'note': '사진 등록·대행 등록·상세페이지 디자인',
    },
    {
        'key': 'coupang', 'name': '쿠팡 (Wing)', 'short': '쿠팡', 'icon': '🟠',
        'keys': ['coupang_access_key', 'coupang_secret_key', 'coupang_vendor_id'],
        'register': 'planned',
        'needs': ['쿠팡 Wing OPEN API 키(주문 수집에 쓰는 키와 같다)',
                  '출고지·반품지 코드(Wing에 등록된 주소)',
                  '카테고리별 상품고시정보·필수 옵션 정리'],
        'note': '지금은 주문 수집·발송처리·가격 조회만 연결됨',
    },
    {
        'key': 'st11', 'name': '11번가', 'short': '11번가', 'icon': '🔴',
        'keys': ['st11_api_key'],
        'register': 'planned',
        'needs': ['11번가 판매자 계정', '셀러오피스에서 발급한 오픈 API 키', '출고지·반품지 주소 코드'],
        'note': '',
    },
    {
        'key': 'gmarket', 'name': 'G마켓·옥션 (ESM)', 'short': 'G마켓·옥션', 'icon': '🟩',
        'keys': ['esm_master_id', 'esm_api_key'],
        'register': 'planned',
        'needs': ['ESM PLUS 판매자 계정(G마켓·옥션 공통)', 'ESM 상품 API 사용 승인 여부 확인'],
        'note': '',
    },
    {
        'key': 'ohou', 'name': '오늘의집', 'short': '오늘의집', 'icon': '🏠',
        'keys': ['ohou_api_key'],
        'register': 'planned',
        'needs': ['오늘의집 입점(판매자) 승인', '상품 등록 API 제공 여부·방식 확인'],
        'note': '',
    },
]

BY_KEY = {c['key']: c for c in CHANNELS}


def status(settings):
    """사용자 설정 → 채널별 {연결됨, 등록 가능} (키 값은 내보내지 않는다)."""
    s = settings or {}
    out = []
    for c in CHANNELS:
        connected = all(str(s.get(k) or '').strip() for k in c['keys'])
        out.append({k: c[k] for k in ('key', 'name', 'short', 'icon', 'register', 'needs', 'note')}
                   | {'connected': connected})
    return out
