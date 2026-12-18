"""고객 안내 문자 문구 — 코코비즈에서 저장하고 PC 문자 발송 프로그램이 가져다 쓴다."""
import json
import re

import db

KEY = "customer_notice_texts"
KINDS = {  # 종류: (이름, 받는 고객, 쓸 수 있는 항목)
    "shipped": ("발송 안내", "송장이 등록된 주문", ("고객명", "상품명", "송장번호", "택배사", "주문번호")),
    "today": ("발송지연", "당일발송 주문이 그날 못 나갔을 때", ("고객명", "상품명", "주문번호")),
    "unshipped": ("미출고", "일반배송 주문이 발송기한까지 못 나갔을 때", ("고객명", "상품명", "주문번호")),
    "delayed": ("입고 지연", "'입고 지연'으로 표시한 주문", ("고객명", "상품명", "입고 예정일", "주문번호")),
    "soldout": ("품절", "취소 안내 (직접 고른 고객만)", ("고객명", "상품명", "주문번호")),
}
SAMPLE = {"고객명": "홍길동", "상품명": "사과 5kg", "송장번호": "1234-5678-9012", "택배사": "CJ대한통운",
          "입고 예정일": "12월 22일", "주문번호": "2026121812345678"}
_VAR = re.compile(r"\{([^{}]+)\}")


def get_texts(username):
    """저장한 적 없으면 모두 빈 문구. 빈 종류는 발송되지 않는다."""
    try:
        saved = json.loads(db.get_setting(username, KEY) or "{}")
    except ValueError:
        saved = {}
    return {k: str(saved.get(k) or "") for k in KINDS}


def bad_fields(kind, text):
    return sorted({v.strip() for v in _VAR.findall(text)} - set(KINDS[kind][2]))


def save_texts(username, texts):
    db.set_setting(username, KEY, json.dumps({k: str(texts.get(k) or "").strip() for k in KINDS}, ensure_ascii=False))


def preview(text):
    return _VAR.sub(lambda m: SAMPLE.get(m.group(1).strip(), m.group(0)), text).strip()


def text_bytes(text):
    """국내 통신사 기준 길이(한글 2바이트)."""
    return sum(1 if ord(c) < 128 else 2 for c in text)
