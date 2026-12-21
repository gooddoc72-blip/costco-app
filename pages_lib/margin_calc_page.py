"""🧮 마진계산기 (단독 메뉴) — 판매금액·고객배송비를 넣으면 마진금액·마진율이 나온다.

계산 방향은 한쪽뿐이다: 입력(원가·판매가) → 결과(마진).
네이버 등록 화면의 계산기는 마진율을 입력으로 받아 판매가를 역산해 칸에 다시
채우는데, 그래서 택배비만 고쳐도 판매가가 바뀌었다. 여기서는 판매금액을 사람이
정하고, 그 값을 절대 덮어쓰지 않는다. 판매금액·고객배송비를 움직이며 마진을 맞춘다.

공식은 pricing.margin_full — 네이버 수수료율은 등록 화면·수익계산과 같다.
쿠팡 채널·부가세(기본 끄기)·포장비/구매대행비 부가세 별도는 여기서만 쓴다.
"""
import streamlit as st

import pricing
from utils import fmt


def _i(v):
    try:
        return max(0, int(float(v or 0)))
    except (TypeError, ValueError):
        return 0


def render(USERNAME, IS_ADMIN, settings):
    st.header("🧮 마진계산기")
    st.caption("원가(매입금액·택배비)를 넣고, **판매금액·고객배송비**를 바꿔 가며 "
               "마진금액과 마진율을 맞추세요. 어떤 칸을 고쳐도 판매금액은 바뀌지 않습니다.")

    ch_label = st.radio("판매 채널", ["네이버", "쿠팡"], horizontal=True, key="mcp_channel")
    coupang = ch_label == "쿠팡"

    with st.container(border=True):
        st.markdown("**① 원가 — 나가는 돈**")
        c1, c2 = st.columns(2)
        cost = c1.number_input("매입금액 (부가세 포함)", min_value=0, step=100, value=0,
                               key="mcp_cost",
                               help="1개를 파는 데 드는 매입가입니다(소분이면 나눈 값).")
        ship = c2.number_input("택배비 (부가세 포함)", min_value=0, step=100,
                               value=_i(settings.get('shipping_cost')), key="mcp_ship",
                               help="택배사에 내는 원가입니다. 기본값은 관리자가 정한 내 택배비입니다.")
        box = agency = 0
        pack = st.number_input("포장부자재 비용 (부가세 포함)", min_value=0, step=50,
                               value=_i(settings.get('box_cost')), key="mcp_pack",
                               help="1개 보내는 데 드는 박스·테이프·아이스팩·완충재 등 포장 부자재 비용입니다. "
                                    "기본값은 내 설정의 박스비입니다 — 실제와 다르면 고치세요.")
        if IS_ADMIN:
            c3, c4 = st.columns(2)
            box = c3.number_input("포장비 (부가세 별도)", min_value=0, step=50,
                                value=_i(settings.get('box_cost')), key="mcp_box",
                                help="부가세 별도 금액입니다 — 실제로는 10%를 더 냅니다. "
                                     "기본값은 관리자가 정한 내 박스비입니다.")
            agency = c4.number_input("구매대행비 (부가세 별도)", min_value=0, step=100, value=0,
                                   key="mcp_agency",
                                   help="1개당 구매대행비입니다. 부가세 별도 — 실제로는 10%를 더 냅니다.")

        st.markdown("**② 판매 — 들어오는 돈**")
        d1, d2 = st.columns(2)
        sale = d1.number_input("판매금액", min_value=0, step=100, value=0, key="mcp_sale",
                               help=f"{ch_label} 판매가입니다. 직접 정하세요 — 자동으로 바뀌지 않습니다.")
        cship = d2.number_input("고객배송비", min_value=0, step=500, value=0, key="mcp_cship",
                                help="구매자가 내는 배송비입니다. 무료배송이면 0. "
                                     f"{ch_label}는 이 금액에도 수수료를 뗍니다.")

        if coupang:
            st.markdown("**쿠팡 수수료**")
            _names = list(pricing.COUPANG_FEE_PRESETS) + ["직접 입력"]
            k1, k2, k3 = st.columns(3)
            cat = k1.selectbox("카테고리", _names, key="mcp_cp_cat")
            _def = pricing.COUPANG_FEE_PRESETS.get(cat, pricing.COUPANG_FEE_PRESETS['기타(일반)'])
            fee_pct = k2.number_input("판매수수료율 % (부가세 별도)", min_value=0.0, max_value=50.0,
                                      step=0.1, value=round(_def * 100, 2), format="%.2f",
                                      key=f"mcp_cp_fee_{cat}",
                                      help="쿠팡 표시 요율입니다. 실제 차감은 여기에 부가세 10%가 붙습니다. "
                                           "정확한 값은 쿠팡 윙에서 상품별로 확인하세요.")
            sfee_pct = k3.number_input("배송비 수수료율 % (부가세 포함)", min_value=0.0,
                                       max_value=20.0, step=0.1,
                                       value=round(pricing.COUPANG_SHIP_FEE_RATE * 100, 2),
                                       format="%.2f", key="mcp_cp_sfee")
            fee_rate, sfee_rate = fee_pct / 100.0, sfee_pct / 100.0
        else:
            fee_rate, sfee_rate = pricing.NAVER_FEE_RATE, pricing.NAVER_SHIP_FEE_RATE

        st.markdown("**부가세**")
        v1, v2 = st.columns(2)
        vat = v1.toggle("부가세 계산 (일반과세자)", value=False, key="mcp_vat",
                        help="켜면 낼 부가세를 빼고 마진을 보여 줍니다. "
                             "간이과세자는 계산 방식이 달라 끄고 쓰세요.")
        tax_free = v2.checkbox("면세 상품 (가공 안 한 농축수산물 등)", value=False,
                               key="mcp_taxfree", disabled=not vat,
                               help="면세 상품은 매출 부가세가 없고, 관련 매입 부가세도 공제받지 못합니다.")

    b = pricing.margin_full(sale, cost, ship, box, customer_ship=cship, agency_fee=agency,
                            channel=('coupang' if coupang else 'naver'),
                            fee_rate=fee_rate, ship_fee_rate=sfee_rate,
                            vat=vat, tax_free=tax_free, pack_cost=pack)
    _pct, _spct = fee_rate * 100, sfee_rate * 100

    # ── ③ 결과 ──
    with st.container(border=True):
        st.markdown(f"**③ 결과 — {ch_label}**")
        if not sale:
            st.info("판매금액을 넣으면 마진이 계산됩니다.")
            return

        def _big(col, label, val, rate):
            _c = "#d32f2f" if val < 0 else "#2e7d32"
            col.markdown(
                f"{label}<br><span style='color:{_c};font-size:1.8em;font-weight:800'>"
                f"{fmt(val)}원</span> <span style='color:{_c};font-weight:700'>"
                f"({rate:.1f}%)</span>", unsafe_allow_html=True)

        if vat:
            r1, r2 = st.columns(2)
            _big(r1, "마진 (부가세 전)", b['margin'], b['margin_rate'])
            _big(r2, "마진 (부가세 뺀 뒤)", b['net'], b['net_rate'])
        else:
            _big(st, "마진금액 (마진율 = 판매금액 대비)", b['margin'], b['margin_rate'])
        _final = b['net'] if vat else b['margin']
        if cost:
            st.caption(f"매입금액 대비 수익률 {_final / cost * 100:.1f}%")

        s1, s2 = st.columns(2)
        _fee_lbl = (f"판매수수료 {_pct:g}% + 부가세" if coupang else f"판매수수료 {_pct:g}%")
        s1.metric(f"판매 정산금액 ({_fee_lbl} 제외)", f"{fmt(sale - b['fee'])}원",
                  delta=f"-{fmt(b['fee'])}원", delta_color="inverse")
        s2.metric(f"고객배송비 정산금액 (수수료 {_spct:g}% 제외)",
                  f"{fmt(cship - b['ship_fee'])}원",
                  delta=(f"-{fmt(b['ship_fee'])}원" if cship else "무료배송"),
                  delta_color="inverse")

        _parts = [f"판매금액 {fmt(sale)}"]
        if cship:
            _parts.append(f"+ 고객배송비 {fmt(cship)}")
        if coupang:
            _parts.append(f"− 판매수수료 {fmt(b['fee_base'])}+부가세 {fmt(b['fee_vat'])}")
        else:
            _parts.append(f"− 판매수수료 {fmt(b['fee'])}")
        if cship:
            _parts.append(f"− 배송비수수료 {fmt(b['ship_fee'])}")
        _parts.append(f"− 택배비 {fmt(ship)}")
        if box:
            _parts.append(f"− 포장비 {fmt(box)}+부가세 {fmt(b['box_vat'])}")
        if agency:
            _parts.append(f"− 구매대행비 {fmt(agency)}+부가세 {fmt(b['agency_vat'])}")
        if pack:
            _parts.append(f"− 포장부자재 {fmt(pack)}")
        _parts.append(f"− 매입금액 {fmt(cost)}")
        st.caption(" ".join(_parts) + f" = **{fmt(b['margin'])}원**")

        if vat:
            st.markdown("**🧾 부가세**")
            if tax_free:
                st.info("면세 상품 — 낼 부가세 0원 (매출 부가세 없음, 매입 부가세도 공제 안 됨).")
            else:
                _w = "낼 부가세" if b['vat_pay'] >= 0 else "돌려받을 부가세"
                t1, t2, t3 = st.columns(3)
                t1.metric("매출부가세", f"{fmt(b['out_vat'])}원",
                          help="판매가 + 고객택배비의 부가세")
                t2.metric("매입부가세", f"{fmt(b['in_vat'])}원",
                          help=f"매입가 + {ch_label} 수수료 + 택배비 + 포장부자재의 부가세")
                t3.metric(_w, f"{fmt(abs(b['vat_pay']))}원",
                          help="매출부가세 − 매입부가세")

                _out = [("판매가", sale, b['out_parts']['판매가'])]
                if cship:
                    _out.append(("고객택배비", cship, b['out_parts']['고객배송비']))
                _in = [("매입가", cost, b['in_parts']['매입금액']),
                       (f"{ch_label} 수수료", b['fee'] + b['ship_fee'], b['in_parts']['수수료']),
                       ("택배비", ship, b['in_parts']['택배비'])]
                if pack:
                    _in.append(("포장부자재", pack, b['in_parts']['포장부자재']))
                if box:
                    _in.append(("포장비 (부가세 별도)", box, b['in_parts']['포장비']))
                if agency:
                    _in.append(("구매대행비 (부가세 별도)", agency, b['in_parts']['구매대행비']))

                _td = "padding:3px 16px"
                _r = "text-align:right;" + _td
                def _tr(lbl, amt, v, style=""):
                    return (f"<tr style='{style}'><td style='{_td};padding-left:0'>{lbl}</td>"
                            f"<td style='{_r}'>{fmt(amt) + '원' if amt is not None else ''}</td>"
                            f"<td style='{_r}'>{fmt(v)}원</td></tr>")
                _sub = "font-weight:700;border-top:1px solid #ddd;background:#f6f6f6"
                _h = ["<table style='border-collapse:collapse;font-size:0.95em;min-width:420px'>",
                      f"<tr style='border-bottom:1px solid #ccc'><th style='text-align:left;{_td};"
                      f"padding-left:0'>구분</th><th style='{_r}'>금액</th>"
                      f"<th style='{_r}'>부가세</th></tr>",
                      "<tr><td colspan=3 style='padding:6px 0 2px;color:#1565c0;font-weight:700'>"
                      "매출부가세</td></tr>"]
                _h += [_tr("&nbsp;&nbsp;" + l, a, v) for l, a, v in _out]
                _h.append(_tr("매출부가세 합계", None, b['out_vat'], _sub))
                _h.append("<tr><td colspan=3 style='padding:10px 0 2px;color:#c62828;"
                          "font-weight:700'>매입부가세</td></tr>")
                _h += [_tr("&nbsp;&nbsp;" + l, a, v) for l, a, v in _in]
                _h.append(_tr("매입부가세 합계", None, b['in_vat'], _sub))
                _h.append(_tr(f"{_w} (매출 − 매입)", None, abs(b['vat_pay']),
                              "font-weight:800;border-top:2px solid #999"))
                _h.append("</table>")
                st.markdown("".join(_h), unsafe_allow_html=True)
                st.caption("부가세 포함 금액은 ÷ 11, 부가세 별도 금액(포장비·구매대행비)은 × 10%.")

        if not cost:
            st.caption("⚠️ 매입금액이 0입니다 — 넣어야 실제 마진이 나옵니다.")
        elif _final < 0:
            st.error("🔻 역마진입니다 — 이 가격이면 판매 건마다 손해입니다. "
                     "판매금액이나 고객배송비를 올려 보세요.")
        if coupang:
            st.caption("ℹ️ 쿠팡은 배송비 제외 월 매출 100만 원 이상이면 서비스 이용료 월 55,000원"
                       "(부가세 포함)이 따로 붙습니다 — 위 계산에는 들어 있지 않습니다.")
