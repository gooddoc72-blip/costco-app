"""💳 정산·청구 (관리자) — 정산리스트 · 청구 · 예치금 차감 · 입금완료 · 미입금자.

청구액은 여기서 만들지 않는다. 영수증 정산이 남긴 원장(settle_item)을 읽어
보여줄 뿐이다. 금액을 만드는 곳과 보여 주는 곳을 갈라야 화면마다 값이
달라지는 일이 다시 생기지 않는다.

예치금도 마찬가지다. 잔액은 예치금 원장(db_deposit) 합계에서만 나온다.
예치금 차감은 **입금의 한 방법**이라 별도 상태를 만들지 않고 그날 청구서를
'입금완료'로 만든다 — 그래야 미입금자·월별 정리가 그대로 맞는다.

흐름: ⑤ 정산리스트 → ⑦ 청구 → 💳 예치금 차감 or 입금완료 체크 → ⑧ 미입금자
"""
from datetime import date, timedelta

import streamlit as st
import pandas as pd

import db_settle as _ds
import db_deposit as _dep
from db import get_all_users, get_receipt_items_by_date
from utils import fmt

_ST_ICON = {'draft': '⚪ 정산완료', 'billed': '🟡 청구됨', 'paid': '🟢 입금완료'}

#: 예치금으로 결제된 청구서에 남기는 표시 — 계좌 입금과 구분하는 유일한 근거는
#  예치금 원장이지만, 청구서만 봐도 알 수 있게 메모에도 같은 말을 남긴다.
_DEP_MEMO = '예치금 차감'


def _pay_by_deposit(ds, username, amount, by=''):
    """그날 청구를 예치금에서 뺀다 — 청구(draft면) → 차감 → 입금완료(예치금 차감).
    날짜별 💳 예치금 차감과 같은 순서. 반환: 차감 뒤 잔액."""
    _ds.mark_billed(ds, usernames=[username], by=by)
    _r = _dep.deduct(ds, username, int(amount), by=by)
    _ds.mark_paid(ds, username, paid_amount=int(amount), memo=_DEP_MEMO)
    return int((_r or {}).get('balance') or _dep.balance(username))


def _shortfall_pay(username, name, bal, key, by=''):
    """예치금 부족분(마이너스 잔액) 🏦 계좌입금 확인 — 받은 돈을 예치 입금으로 올려 잔액을 채운다.

    예치금으로 차감하다 잔액이 마이너스가 된 날은 청구서가 이미 '입금완료'라
    미입금 목록에 안 잡힌다. 그 모자란 돈을 계좌로 받으면 여기서 확인한다(11/30).
    """
    if bal >= 0:
        return
    _need = -int(bal)
    st.markdown(f"**🏦 부족분 계좌입금 확인** — 예치금이 **{fmt(_need)}원** 모자랍니다 "
                "(아직 받지 못한 돈)")
    _c1, _c2, _c3, _c4 = st.columns([1.2, 1.1, 1.8, 1.2])
    _amt = _c1.number_input("입금액", min_value=0, step=1000, value=_need,
                            key=f"sf_amt_{key}", help="더 받았으면 남는 돈은 예치금으로 쌓입니다.")
    _d = _c2.date_input("입금일", value=date.today(), key=f"sf_d_{key}")
    _memo = _c3.text_input("메모", key=f"sf_memo_{key}", placeholder="예: 신한 김미진")
    with _c4:
        st.write("")
        if st.button("🏦 계좌입금 확인", type="primary", use_container_width=True,
                     key=f"sf_go_{key}", disabled=int(_amt) <= 0):
            _r = _dep.charge(username, int(_amt), tx_date=str(_d),
                             memo=(str(_memo or '').strip() or '부족분 계좌입금'), by=by)
            if _r.get('ok'):
                st.toast(f"✅ {name} {fmt(int(_amt))}원 계좌입금 — 예치금 잔액 "
                         f"{fmt(int(_r.get('balance') or 0))}원", icon="🏦")
                st.rerun()
            else:
                st.error(_r.get('msg') or '실패')


def _is_dep_user(username):
    """예치금 원장에 한 줄이라도 있으면 예치금 사용자 — 청구는 예치금에서 빼는 게 기본."""
    try:
        return str(username) in _dep.balances()
    except Exception:
        return False


def _ask(context, *, key, settings=None, username='', hint=''):
    """AI 질문 패널 — 화면마다 자기 데이터를 넘겨 부른다.

    한 화면에만 두면 정작 물어보고 싶은 자리(정산·예치금·재고)에서는 못 쓴다.
    """
    try:
        from pages_lib import _ask_ai
        _ask_ai.render(context, key=key, settings=settings, username=username,
                       hint=hint)
    except Exception as _e:
        st.caption(f"AI 질문 패널을 열지 못했습니다: {_e}")


def _disp_map():
    return {u['username']: (u.get('display_name') or u['username']) for u in get_all_users()}


def render(USERNAME: str, IS_ADMIN: bool, settings: dict):
    if not IS_ADMIN:
        st.error("관리자 전용 페이지입니다.")
        return

    st.header("💳 정산 · 청구")
    st.caption("영수증 정산이 남긴 원장을 그대로 읽습니다 — 이 화면이 청구액의 정본입니다. "
               "구매일 다음날 청구하고, 입금되면 체크하세요. "
               "**예치금이 있는 판매자는 입금을 기다리지 않고 그 자리에서 차감합니다.**")

    # 새 화면(빠른 정산·청구) — 체크 하나에 화면 전체를 다시 그리지 않는다.
    # 같은 로그인으로 넘어가도록 세션 토큰을 붙인다(새 화면은 Bearer로 쓴다).
    _sid_now = str(st.session_state.get('_sid') or '')
    st.link_button("🆕 새 화면에서 열기 (빠름 · 일별 청구·입금·예치금·미입금자)",
                   "/m/billing" + (f"?sid={_sid_now}" if _sid_now else ""))

    dmap = _disp_map()
    # st.tabs는 안 보이는 탭까지 매번 전부 그린다. 체크 하나에도 5개 탭이 다시 돌아
    # 한 번에 4.6초 — 그중 월별 정리(31일 × 사용자 수만큼 택배·포장비 계산)가
    # 3.3초였다(10/19 실측). 그 사이 '입금완료 저장 (0일)' 버튼이 아직 안 바뀌어
    # 눌러도 저장되지 않았다. 고른 탭 하나만 그린다.
    _TABS = ["📋 일별 정산·청구", "💳 예치금", "🔴 미입금자", "📆 월별 정리", "📚 정산 이력"]
    _tab = st.segmented_control("화면", _TABS, default=_TABS[0], key="sb_tab",
                                label_visibility="collapsed") or _TABS[0]
    if _tab == _TABS[4]:
        # 영수증 정산 화면 하단에 있던 정산 이력·정산 취소·전체 초기화를 옮겨 왔다
        # (영수증 정산은 그날 매칭·정산만, 돈의 이력·취소는 여기서).
        try:
            from pages_lib import receipt_settle_page as _rsp
            _rsp._render_history(dmap, USERNAME)
        except Exception as _e:
            st.error(f"정산 이력을 열지 못했습니다: {_e}")
    elif _tab == _TABS[1]:
        _tab_deposit(USERNAME, dmap)
    elif _tab == _TABS[2]:
        _tab_unpaid(USERNAME, dmap)
    elif _tab == _TABS[3]:
        _tab_month(dmap)
    else:
        _tab_day(USERNAME, dmap)


# ── ⑤⑦ 일별 정산리스트 → 청구 → 입금완료 ─────────────────────
def _tab_day(USERNAME, dmap):
    # 날짜 한 칸으로 보던 화면에 '사람 기준'을 더한다. 입금은 사람 단위로 여러
    # 날치를 한 번에 보내는 일이 많은데, 날짜별로만 보면 그 사람의 미입금 날짜를
    # 하루씩 찾아다니며 체크해야 했다.
    _mode = st.radio("검색 기준", ["📅 날짜별", "👤 사용자별"], horizontal=True,
                     key="sb_mode", label_visibility="collapsed")
    if _mode == "👤 사용자별":
        _tab_user(USERNAME, dmap)
        return

    # 기본값은 어제 — 구매일 다음날 청구하므로 오늘 볼 것은 어제 정산분이다.
    _def = date.today() - timedelta(days=1)
    c1, c2 = st.columns([1, 3])
    d = c1.date_input("정산 날짜 (발송일 기준)", value=_def, key="sb_day")
    ds = str(d)

    _recent = _ds.settled_dates(limit=14)
    if _recent:
        c2.caption("최근 정산 — " + " · ".join(
            f"**{r['settle_date']}** {r['users']}명 {fmt(r['total'])}원"
            + ("" if not r['paid'] else f" (입금 {r['paid']})")
            for r in _recent[:6]))

    invs = _ds.list_invoices(ds)
    if not invs:
        st.info(f"{ds} 정산 내역이 없습니다. "
                "관리자 › 영수증 정산에서 그날 영수증을 매칭해 정산하세요.")
        return

    _tot = sum(int(i['total_amount'] or 0) for i in invs)
    _draft = [i for i in invs if i['status'] == 'draft']
    _billed = [i for i in invs if i['status'] == 'billed']
    _paid = [i for i in invs if i['status'] == 'paid']

    # 예치금 — 잔액은 원장 합계, 차감 여부는 그날 차감 행이 있는지로 본다
    _bal = _dep.balances()
    _ded = _dep.deducted_map(ds)

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("총 청구액", f"{fmt(_tot)}원", f"{len(invs)}명")
    m2.metric("청구 전", f"{fmt(sum(int(i['total_amount'] or 0) for i in _draft))}원",
              f"{len(_draft)}명")
    m3.metric("청구·미입금", f"{fmt(sum(int(i['total_amount'] or 0) for i in _billed))}원",
              f"{len(_billed)}명")
    m4.metric("입금완료", f"{fmt(sum(int(i['paid_amount'] or 0) for i in _paid))}원",
              f"{len(_paid)}명 · 예치금 {len(_ded)}명")

    st.divider()
    st.subheader("📋 정산리스트")
    _day_ev = st.dataframe(pd.DataFrame([{
        '상태': _ST_ICON.get(i['status'], i['status']),
        '판매자': dmap.get(i['username'], i['username']),
        '품목': int(i['item_count'] or 0),
        '청구액(물건값)': int(i['total_amount'] or 0),
        '결제': '💳 예치금' if i['username'] in _ded else (
            '🏦 계좌입금' if i['status'] == 'paid' else ''),
        '입금액': int(i['paid_amount'] or 0),
        '예치금잔액': int(_bal.get(i['username'], 0)),
        '청구일시': str(i['billed_at'] or '')[:16],
        '입금일시': str(i['paid_at'] or '')[:16],
    } for i in invs]), use_container_width=True, hide_index=True,
        on_select="rerun", selection_mode="single-row", key=f"sb_day_tbl_{ds}",
        column_config={k: st.column_config.NumberColumn(k, format='%d')
                       for k in ('청구액(물건값)', '입금액', '예치금잔액')})
    st.caption("청구액은 **물건값만**입니다 — 택배비·포장비는 별도로 청구합니다. "
               "👆 판매자 행을 누르면 그 사람의 **예치금 내역**이 바로 아래에 펼쳐집니다.")
    # 예치금잔액 숫자만으론 '언제 넣고 어디에 빠졌나'를 못 본다 — 누른 사람 내역을 편다
    try:
        _day_sel = list(_day_ev.selection.rows)
    except Exception:
        _day_sel = []
    if _day_sel and _day_sel[0] < len(invs):
        _su = invs[_day_sel[0]]['username']
        _sn = dmap.get(_su, _su)
        with st.expander(f"💳 {_sn} 예치금 내역 · 현재 잔액 {fmt(int(_bal.get(_su, 0)))}원",
                         expanded=True):
            _user_deposit_section(_su, _sn, date(2000, 1, 1), date.today())

    _day_stock_credits(ds, dmap)

    _render_items_detail(ds, invs, dmap, ded=_ded, by=USERNAME)

    # ── 청구 전 초기화 ──────────────────────────────────────
    _render_reset_draft(ds, _draft, dmap, USERNAME)

    _ask(  # 이 날짜 정산·청구 상태를 그대로 넘겨 물어본다
        {'화면': '정산·청구 — 일별', '정산일': ds,
         '청구서': [{'판매자': dmap.get(i['username'], i['username']),
                  '상태': _ST_ICON.get(i['status'], i['status']),
                  '청구액': int(i['total_amount'] or 0),
                  '입금액': int(i['paid_amount'] or 0),
                  '품목수': int(i['item_count'] or 0),
                  '예치금결제': i['username'] in _ded,
                  '예치금잔액': int(_bal.get(i['username'], 0))} for i in invs]},
        key=f"sb_day_{ds}", settings=None, username=USERNAME,
        hint="예: 김혜림 청구액이 왜 이 금액인가요?")

    # ── ⑦ 청구 ──
    st.divider()
    st.subheader("📨 청구")
    if not _draft:
        st.success("이 날짜는 모두 청구했습니다.")
    else:
        st.caption("청구하면 사용자 화면에 '청구됨'으로 뜨고, 입금 전까지 미입금자 "
                   "목록에 남습니다. 금액이 0원인 사용자는 청구되지 않습니다.")
        _opts = [i['username'] for i in _draft if int(i['total_amount'] or 0) > 0]
        _sel = st.multiselect(
            "청구할 판매자 (비우면 전원)", _opts,
            format_func=lambda u: f"{dmap.get(u, u)} · {fmt(_amt_of(_draft, u))}원",
            key=f"sb_bill_sel_{ds}")
        _targets = _sel or _opts
        _sum = sum(_amt_of(_draft, u) for u in _targets)
        if st.button(f"📨 {len(_targets)}명 청구 ({fmt(_sum)}원)", type="primary",
                     key=f"sb_bill_{ds}", disabled=not _targets):
            n = _ds.mark_billed(ds, usernames=_targets, by=USERNAME)
            st.success(f"✅ {n}명 청구 완료 — 각 사용자 '내 구매내역 정산'에 청구액이 뜹니다.")
            st.rerun()

    # ── 💳 예치금 차감 (입금을 기다리지 않는 길) ──
    _deduct_section(ds, invs, dmap, _bal, _ded, USERNAME)

    # ── 입금완료 체크 ──
    st.divider()
    st.subheader("💰 입금 확인")
    if not _billed:
        st.caption("입금 대기 중인 청구가 없습니다.")
    else:
        st.caption("입금된 판매자를 체크하고 저장하세요. 금액이 다르면 실입금액을 "
                   "고칠 수 있습니다 (부분 입금).")
        _ed = st.data_editor(
            pd.DataFrame([{
                '입금완료': False,
                '판매자': dmap.get(i['username'], i['username']),
                '청구액': int(i['total_amount'] or 0),
                '실입금액': int(i['total_amount'] or 0),
                '메모': '',
                '_u': i['username'],
            } for i in _billed]),
            use_container_width=True, hide_index=True,
            key=f"sb_pay_ed_{ds}",
            disabled=['판매자', '청구액', '_u'],
            column_config={
                '입금완료': st.column_config.CheckboxColumn('입금완료'),
                '청구액': st.column_config.NumberColumn('청구액', format='%d'),
                '실입금액': st.column_config.NumberColumn('실입금액', format='%d', min_value=0),
                '_u': None,
            })
        _picked = [r for r in _ed.to_dict('records') if r.get('입금완료')]
        if _picked:
            st.markdown(f"선택 **{len(_picked)}명** · 입금액 합계 "
                        f"**{fmt(sum(int(r.get('실입금액') or 0) for r in _picked))}원**")
        if st.button(f"💰 입금완료 저장 ({len(_picked)}명)", type="primary",
                     key=f"sb_pay_{ds}", disabled=not _picked):
            for r in _picked:
                _ds.mark_paid(ds, str(r['_u']), paid_amount=int(r.get('실입금액') or 0),
                              memo=str(r.get('메모') or ''))
            st.success(f"✅ {len(_picked)}명 입금완료 처리")
            st.rerun()

    if _paid:
        with st.expander(f"↩️ 입금완료 취소 ({len(_paid)}명)", expanded=False):
            st.caption("잘못 체크했을 때만 쓰세요. 취소하면 '청구됨'으로 돌아가고 "
                       "청구액이 원장에서 다시 계산됩니다. 예치금으로 결제한 건은 "
                       "**차감했던 금액도 예치금으로 되돌아갑니다.**")
            for i in _paid:
                _u = i['username']
                _isdep = _u in _ded
                c0, c1 = st.columns([3, 1])
                c0.markdown(f"**{dmap.get(_u, _u)}** · "
                            f"{fmt(int(i['paid_amount'] or 0))}원 · "
                            f"{'💳 예치금' if _isdep else '🏦 계좌입금'} · "
                            f"{str(i['paid_at'] or '')[:16]}")
                if c1.button("취소", key=f"sb_unpay_{ds}_{_u}"):
                    _unpay(ds, _u, _isdep, USERNAME, _ded.get(_u, 0))
                    st.rerun()


def _day_stock_credits(ds, dmap):
    """그날 남의 재고·빌려 출고한 주문 → 재고 보유자 예치금 적립을 보여 준다."""
    try:
        rows = _dep.stock_credits_for_day(ds)
    except Exception as e:
        st.caption(f"재고 보유자 적립을 못 읽었습니다: {e}")
        return
    if not rows:
        return
    _bad = [r for r in rows if r['net'] != r['billed']]
    _by = {}
    for r in rows:
        _by[r['owner']] = _by.get(r['owner'], 0) + r['net']
    _head = " · ".join(f"{dmap.get(o, o)} {fmt(v)}원" for o, v in _by.items())
    with st.expander(f"📦 재고 보유자 적립 ({len(rows)}건) — {_head}"
                     + (f" · ⚠️ 확인 {len(_bad)}건" if _bad else ""), expanded=bool(_bad)):
        st.caption("이 날 정산에서 **다른 사람 재고를 쓰거나 빌려 출고한 주문**입니다. "
                   "판매자에게 청구한 금액이 그 재고 보유자 예치금에 적립됩니다.")
        st.dataframe(pd.DataFrame([{
            '확인': '✅' if r['net'] == r['billed'] else ('⚠️ 적립 없음' if r['net'] <= 0
                                                       else '⚠️ 금액 다름'),
            '재고 보유자': dmap.get(r['owner'], r['owner']),
            '판매자': dmap.get(r['seller'], r['seller']),
            '품목': r['product'],
            '수량': r['qty'],
            '청구액': r['billed'],
            '적립액': r['net'],
            '주문번호': r['order_no'],
        } for r in rows]), use_container_width=True, hide_index=True,
            column_config={k: st.column_config.NumberColumn(k, format='%d')
                           for k in ('청구액', '적립액')})
        if _bad:
            st.caption("⚠️ 줄은 **사용자별 › 보유자 › 📜 예치 내역 › 🛠 재고 판매 적립 바로잡기**에서 "
                       "맞출 수 있습니다. 영수증과 재고로 나눈 주문은 청구액에 영수증 몫이 섞여 "
                       "금액 다름이 정상일 수 있습니다.")


_PERIODS = ["최근 7일", "최근 30일", "이번 달", "지난달", "최근 90일", "직접 지정"]
_STATUS_OPTS = {"전체": None, "⚪ 청구 전": 'draft', "🟡 청구됨 (미입금)": 'billed',
                "🟢 입금완료": 'paid'}


def _cross_sheets(xw, users, f, t, dmap):
    """엑셀에 '빌려 쓴 것'·'빌려준 것' 시트를 붙인다. users=None이면 전체. 반환 (빌려쓴 건수, 빌려준 건수)."""
    import pandas as _pd
    rows = _dep.stock_credits_range(str(f), str(t))
    _nm = lambda x: dmap.get(x, x) if x else ''
    def _row(r):
        return {'정산일': r['date'], '판매자(빌려 쓴 사람)': _nm(r['seller']),
                '재고 보유자(빌려준 사람)': _nm(r['owner']), '품목': r['product'],
                '수량': r['qty'], '판매자 청구액': r['billed'], '보유자 적립액': r['net'],
                '차이': r['billed'] - r['net'], '주문번호': r['order_no']}
    if users is None:
        bor = [r for r in rows if r['seller'] != r['owner']]
        lent = []
    else:
        us = set(users)
        bor = [r for r in rows if r['seller'] in us and r['owner'] != r['seller']]
        lent = [r for r in rows if r['owner'] in us and r['seller'] != r['owner']]
    _cols = ['정산일', '판매자(빌려 쓴 사람)', '재고 보유자(빌려준 사람)', '품목', '수량',
             '판매자 청구액', '보유자 적립액', '차이', '주문번호']
    _pd.DataFrame([_row(r) for r in bor], columns=_cols).to_excel(
        xw, index=False, sheet_name='빌려 쓴 것' if users is not None else '빌려 쓰고 빌려준 것')
    if users is not None:
        _pd.DataFrame([_row(r) for r in lent], columns=_cols).to_excel(
            xw, index=False, sheet_name='빌려준 것')
    return len(bor), len(lent)


def _period_range(label):
    """기간 이름 → (시작, 끝) date. '직접 지정'은 None."""
    t = date.today()
    if label == "최근 7일":
        return t - timedelta(days=6), t
    if label == "최근 30일":
        return t - timedelta(days=29), t
    if label == "최근 90일":
        return t - timedelta(days=89), t
    if label == "이번 달":
        return t.replace(day=1), t
    if label == "지난달":
        _last = t.replace(day=1) - timedelta(days=1)
        return _last.replace(day=1), _last
    return None


# ── 👤 사용자별 정산·청구 ─────────────────────────────────────
def _tab_user(USERNAME, dmap, fixed_user=None):
    """한 판매자의 청구서를 기간으로 모아 본다 + 미입금 날짜를 한꺼번에 입금완료.

    청구하기는 날짜별 화면에서만 한다 — 그날 전원을 두고 판단하는 일이다. 입금은
    사람이 보내는 돈이라 사람 단위로 체크하는 게 맞다. 11/27부터 예치금 차감도
    여기서 한다 — 나중에 예치한 돈으로 밀린 청구를 빼는 것은 그 사람 단위 일이고,
    계좌입금으로 체크하면 예치금이 줄지 않아 잔액이 부풀어 보였다.

    fixed_user: 사용자 본인 화면(내 구매내역 정산)에서 부를 때. 관리자와 **같은
    화면**을 보여 주되 판매자 고르기와 고치는 버튼(품목 삭제·입금완료 취소·입금
    확인)은 뺀다 — 화면을 따로 만들면 둘이 다시 어긋난다.
    """
    _ro = bool(fixed_user)
    if _ro:
        c2, c3 = st.columns(2)
        _u = str(fixed_user)
    else:
        _users = sorted((u['username'] for u in get_all_users() if not u.get('is_admin')),
                        key=lambda u: dmap.get(u, u))
        if not _users:
            st.info("판매자가 없습니다.")
            return
        c1, c2, c3 = st.columns([2, 1.3, 1.3])
        _u = c1.selectbox("판매자 (이름을 입력해 찾기)", _users,
                          format_func=lambda u: f"{dmap.get(u, u)} ({u})"
                          if dmap.get(u, u) != u else u, key="sbu_user")
    _pl = c2.selectbox("기간", _PERIODS, index=1, key="sbu_period")
    _stl = c3.selectbox("상태", list(_STATUS_OPTS), key="sbu_status")
    _rng = _period_range(_pl)
    if _rng is None:
        d1, d2 = st.columns(2)
        _f = d1.date_input("시작", value=date.today() - timedelta(days=29), key="sbu_from")
        _t = d2.date_input("끝", value=date.today(), key="sbu_to")
    else:
        _f, _t = _rng
        st.caption(f"기간: **{_f} ~ {_t}**")
    if _f > _t:
        st.error("시작일이 끝보다 늦습니다.")
        return

    invs = _ds.list_invoices(str(_f), str(_t), username=_u, status=_STATUS_OPTS[_stl])
    _bal = int(_dep.balances().get(_u, 0))
    _name = dmap.get(_u, _u)
    if not invs:
        st.info(f"{_name} — {_f} ~ {_t} 기간에 "
                + ("" if _stl == "전체" else f"'{_stl}' 상태인 ")
                + f"청구서가 없습니다. (예치금 잔액 {fmt(_bal)}원)")
        _user_deposit_section(_u, _name, _f, _t)   # 청구가 없어도 예치금 움직임은 본다
        return

    # 결제수단 — 그날 예치금 차감 기록이 있으면 예치금 결제다
    _ded = {i['settle_date']: _dep.deducted_map(i['settle_date']).get(_u)
            for i in invs if i['status'] == 'paid'}
    # 예치금 원장 — 날짜별 입금(예치)과 그날 차감 직후 잔액을 펼침 줄에 붙인다
    try:
        _lg = sorted(_dep.ledger(username=_u, limit=5000) or [],
                     key=lambda x: (str(x['tx_date']), int(x['id'])))
    except Exception:
        _lg = []
    _run, _bal_after, _chg_day = 0, {}, {}
    for _r in _lg:
        _run += int(_r['amount'] or 0)
        if _r['kind'] == 'spend' and _r.get('settle_date'):
            _bal_after[str(_r['settle_date'])] = _run       # 그날 구매분 차감 직후 잔액
        if _r['kind'] == 'charge':
            _k = str(_r['tx_date'])[:10]
            _chg_day[_k] = _chg_day.get(_k, 0) + int(_r['amount'] or 0)
    _billed = [i for i in invs if i['status'] == 'billed']
    _tot = sum(int(i['total_amount'] or 0) for i in invs)
    _paid_amt = sum(int(i['paid_amount'] or 0) for i in invs if i['status'] == 'paid')
    _unpaid = sum(int(i['total_amount'] or 0) for i in _billed)
    _draft_amt = sum(int(i['total_amount'] or 0) for i in invs if i['status'] == 'draft')

    # ── 결론 한 줄 — '그래서 얼마를 받아야/돌려줘야 하나' (11/13) ──
    #   미입금(예치금에서 아직 안 뺀 청구)과 예치금 잔액(이미 뺀 날들 반영)은 서로 겹치지
    #   않는다. 둘을 따로만 보여 줘서 '미입금 174,010 · 잔액 −17,480'이 무슨 뜻인지
    #   몰랐다 → 기간과 상관없이 **전체** 미입금으로 받을 돈을 한 줄로 낸다.
    try:
        _unpaid_all = sum(int(i['total_amount'] or 0) for i in
                          _ds.list_invoices('2000-01-01', str(date.today()), username=_u, status='billed'))
    except Exception:
        _unpaid_all = _unpaid
    _owe = _unpaid_all - _bal          # + 받을 돈 / − 남는 예치금
    _bal_txt = (f"예치금 부족분 {fmt(-_bal)}원" if _bal < 0 else f"예치금 남은 돈 {fmt(_bal)}원")
    if _owe > 0:
        st.error(f"💰 **{_name} 님 — 보내야 할 돈 {fmt(_owe)}원**  \n"
                 f"= 미입금 청구 {fmt(_unpaid_all)}원 "
                 + (f"+ {_bal_txt}" if _bal < 0 else (f"− {_bal_txt}" if _bal else "")))
    elif _owe < 0:
        st.success(f"✅ **{_name} 님 — 예치금 {fmt(-_owe)}원이 남습니다**  \n"
                   + (f"= {_bal_txt} − 미입금 청구 {fmt(_unpaid_all)}원" if _unpaid_all
                      else "미입금 청구 없음"))
    else:
        st.success(f"✅ **{_name} 님 — 주고받을 돈 없음** (미입금 0원 · 예치금 0원)")
    if _unpaid_all != _unpaid:
        st.caption(f"※ 미입금은 기간과 상관없이 전체로 셌습니다(이 기간 안 {fmt(_unpaid)}원 · "
                   f"기간 밖 {fmt(_unpaid_all - _unpaid)}원).")

    try:
        _dsum = _dep.summary(_u)
    except Exception:
        _dsum = {'charged': 0}
    _chg_period = sum(v for k, v in _chg_day.items() if str(_f) <= k <= str(_t))
    m1, m2, m3, m4, m5 = st.columns(5)
    m1.metric("청구액 합계", f"{fmt(_tot)}원", f"{len(invs)}일")
    m2.metric("입금완료", f"{fmt(_paid_amt)}원",
              help="계좌입금 + 예치금 차감으로 처리된 날의 청구액")
    m3.metric("미입금 (청구됨)", f"{fmt(_unpaid)}원", f"{len(_billed)}일",
              delta_color="inverse" if _unpaid else "off",
              help="예치금에서 아직 빼지 않았고 입금도 안 된 날의 청구액")
    m4.metric("예치금 입금 합계", f"{fmt(_chg_period)}원",
              f"전체 누적 {fmt(int(_dsum.get('charged') or 0))}원", delta_color="off",
              help="이 기간에 넣은 예치금 합계 (아래 작은 글씨는 처음부터 넣은 전체 합계)")
    m5.metric("예치금 잔액", f"{fmt(_bal)}원",
              help="지금까지 넣은 예치금 − 예치금으로 뺀 구매액 (± 적립·조정). "
                   "마이너스면 그만큼 더 넣어야 합니다.")
    # 잔액 숫자만으론 '언제 넣고 어디에 빠졌나'를 못 본다 — 카드 바로 아래에서 편다.
    #   (내역은 맨 아래에도 있지만 기간으로 잘려 잔액과 안 맞아 보이고, 청구 내역을
    #    한참 내려가야 했다) 여기는 잔액과 맞도록 전체 기간.
    if not _ro and _bal < 0:
        _shortfall_pay(_u, _name, _bal, key=f"top_{_u}", by=USERNAME)
    if m5.toggle("📜 예치 내역 펼치기", key=f"sbu_balx_{_u}"):
        with st.expander(f"💳 {_name} 예치 내역 (전체 기간) · 현재 잔액 {fmt(_bal)}원",
                         expanded=True):
            _user_deposit_section(_u, _name, date(2000, 1, 1), date.today())
            if not _ro:
                _stock_credit_fix(_u, _name, USERNAME)
    if _draft_amt:
        st.caption(f"⚪ 아직 청구 전 {fmt(_draft_amt)}원 — "
                   + ("관리자가 청구하면 '청구됨'으로 바뀝니다." if _ro
                      else "청구는 **📅 날짜별**에서 합니다."))

    st.markdown(f"##### 📋 {_name} 청구 내역")
    _rows = [{
        '날짜': i['settle_date'],
        '상태': _ST_ICON.get(i['status'], i['status']),
        '품목': int(i['item_count'] or 0),
        '청구액(물건값)': int(i['total_amount'] or 0),
        '입금액': int(i['paid_amount'] or 0),
        '결제': ('💳 예치금' if _ded.get(i['settle_date']) else
                 '🏦 계좌입금' if i['status'] == 'paid' else ''),
        '청구일시': str(i['billed_at'] or '')[:16],
        '입금일시': str(i['paid_at'] or '')[:16],
        '메모': str(i['memo'] or ''),
    } for i in invs]
    # 날짜마다 펼침 한 줄 — 누르면 그날 품목 내역이 바로 아래로 열린다.
    # (전엔 표 행 선택 → 접힌 박스를 또 펼쳐야 해서 내역이 없는 줄 알았다)
    st.caption("👇 날짜를 누르면 그날 품목 내역이 펼쳐집니다. · 예치금 잔액 = 그날 차감까지 "
               "통장처럼 쌓은 잔액(그 뒤 입금은 안 들어감)")
    # 날짜별 '그날 차감 후 잔액' — 예치 내역(통장)과 같은 순서(날짜, 등록순)로 누적한다.
    #   12/10엔 이게 마이너스로 보여 '현재 잔액'으로 바꿨는데, 그러면 모든 날이 같은
    #   숫자(12/19 김미진 149,440)라 뜻이 없었다 → 다시 그날 기준으로, 마이너스면 설명을 붙인다.
    _bal_on = {}
    try:
        _run = 0
        for _lr in sorted(_dep.ledger(username=_u, limit=10000) or [],
                          key=lambda x: (str(x['tx_date'])[:10], int(x['id']))):
            _run += int(_lr['amount'] or 0)
            if _lr['kind'] == 'spend' and _lr.get('settle_date'):
                _bal_on[str(_lr['settle_date'])] = _run
    except Exception:
        _bal_on = {}
    for i, r in zip(invs, _rows):
        _sd = i['settle_date']
        _lbl = (f"📅 **{_sd}** · {r['상태']} · 품목 {r['품목']}개 · "
                f"**{fmt(r['청구액(물건값)'])}원**"
                + (f" · 입금 {fmt(r['입금액'])}원" if r['입금액'] else "")
                + (f" · {r['결제']}" if r['결제'] else "")
                + (f" · 💳 예치금 입금 **{fmt(_chg_day[_sd])}원**"
                   if _chg_day.get(_sd) else "")
                # 날짜별 '차감 직후 잔액'은 나중에 넣은 예치금이 빠져 마이너스로 보였다(12/10)
                #   → 지금 예치금 잔액(전체 입금 − 전체 차감)을 보여 준다
                + ((f" → 차감 후 잔액 **{fmt(_bal_on[_sd])}원**"
                    + (" (부족 — 뒤에 넣은 예치금으로 메움)" if _bal_on[_sd] < 0 else ""))
                   if _ded.get(_sd) and _sd in _bal_on else
                   (f" → 예치금 잔액 **{fmt(_bal)}원**(현재)" if _ded.get(_sd) else "")))
        _box = st.expander(_lbl, expanded=False)
        _meta = " · ".join(x for x in (
            f"청구 {r['청구일시']}" if r['청구일시'] else "",
            f"입금 {r['입금일시']}" if r['입금일시'] else "",
            f"메모: {r['메모']}" if r['메모'] else "") if x)
        if _meta:
            _box.caption(_meta)
        _render_items_detail(_sd, [i], dmap,
                             ded={_u: _ded[_sd]} if _ded.get(_sd) else {},
                             by=USERNAME, box=_box, readonly=_ro)
        with _box:
            # 청구금액 − 예치금 차감 = 남은 청구 · 예치금 잔액
            _amt = int(i['total_amount'] or 0)
            _dd = int(_ded.get(_sd) or 0)
            _acct = int(i['paid_amount'] or 0) if (i['status'] == 'paid' and not _dd) else 0
            _left_amt = max(0, _amt - _dd - _acct)
            _parts = [f"청구금액 **{fmt(_amt)}원**"]
            if _dd:
                _parts.append(f"− 💳 예치금 차감 **{fmt(_dd)}원**")
            if _acct:
                _parts.append(f"− 🏦 계좌입금 **{fmt(_acct)}원**")
            _line = " ".join(_parts) + f" = 남은 청구 **{fmt(_left_amt)}원**"
            if _dd:
                _line += f"  ·  예치금 잔액 **{fmt(_bal)}원**(현재)"
            elif _chg_day.get(_sd):
                _line += f"  ·  이날 예치금 입금 {fmt(_chg_day[_sd])}원"
            (st.success if not _left_amt else st.warning)(_line)
            # 마이너스로 끝난 날이 여럿이면 가장 최근 날에만 (부족분은 지금 잔액 하나다)
            if (not _ro and _dd and _bal < 0
                    and _sd == max((k for k, v in _ded.items() if v), default='')):
                _shortfall_pay(_u, _name, _bal, key=f"day_{_u}_{_sd}", by=USERNAME)
            _receipt_original(_sd, _u, _name)

    # 💳 예치금 입금·차감·적립 — 같은 기간, 같은 사람
    _dep_rows = _user_deposit_section(_u, _name, _f, _t, billed=_billed)

    # 엑셀 — 청구서 + 구매내역(품목) + 예치금
    #   구매내역은 화면의 날짜 펼침과 같은 내용(정가·할인 포함)을 기간 전체로 편 것.
    #   전엔 '품목'이라는 이름으로 맨 뒤 시트에 있어 내려받고도 없는 줄 알았다 —
    #   청구내역 바로 다음 시트로 올리고 이름을 화면 말(구매내역)에 맞춘다.
    try:
        import io
        _items = _ds.get_items_range(str(_f), str(_t), username=_u)
        _rmap = _receipt_price_map(_items)
        _buy = []
        for it in _items:
            _ri = _rmap.get((str(it.get('receipt_date') or ''),
                             str(it.get('product_no') or ''))) or {}
            _list = int(_ri.get('정가단가') or 0)
            _paid_unit = int(_ri.get('단가') or 0)
            _buy.append({
                '날짜': it['settle_date'],
                '근거': _ds.SOURCE_LABEL.get(it['source'], it['source']),
                '상품명': it['product_name'],
                '코스트코번호': it['product_no'], '수량': int(it['qty'] or 1),
                '정가': _list,
                '할인(팩당)': max(0, _list - _paid_unit) if (_list and _paid_unit) else 0,
                '팩단가': int(it['unit_price'] or 0), '금액': int(it['amount'] or 0),
                '주문번호': it['order_no'],
                '영수증날짜': str(it.get('receipt_date') or '')})
        _buf = io.BytesIO()
        with pd.ExcelWriter(_buf, engine='openpyxl') as _xw:
            pd.DataFrame(_rows).to_excel(_xw, index=False, sheet_name='청구내역')
            pd.DataFrame(_buy).to_excel(_xw, index=False, sheet_name='구매내역')
            if _dep_rows:
                pd.DataFrame(_dep_rows).to_excel(_xw, index=False, sheet_name='예치금')
            _nb, _nl = _cross_sheets(_xw, [_u], _f, _t, dmap)
        st.caption(f"엑셀 시트: **청구내역** {len(_rows)}일 · **구매내역** {len(_buy)}건"
                   + (f" · **예치금** {len(_dep_rows)}건" if _dep_rows else "")
                   + f" · **빌려 쓴 것** {_nb}건 · **빌려준 것** {_nl}건")
        st.download_button(f"📥 {_name} {_f}~{_t} 엑셀", data=_buf.getvalue(),
                           file_name=f"청구_{_u}_{_f}_{_t}.xlsx",
                           mime=("application/vnd.openxmlformats-officedocument"
                                 ".spreadsheetml.sheet"), key=f"sbu_xls_{_u}")
    except Exception as _e:
        st.caption(f"엑셀 생성 실패: {_e}")

    # ── 💰 입금 확인 — 이 사람의 미입금 날짜를 한꺼번에 ──
    if _ro:
        return
    st.divider()
    st.subheader("💰 입금 확인")
    if not _billed:
        st.caption("이 기간에 입금 대기 중인 청구가 없습니다.")
        return
    st.caption("입금된 날짜를 체크하고 저장하세요. 여러 날치를 한 번에 보냈으면 모두 "
               "체크합니다. 금액이 다르면 실입금액을 고칠 수 있습니다(부분 입금).")
    _ed = st.data_editor(
        pd.DataFrame([{'입금완료': False, '날짜': i['settle_date'],
                       '청구액': int(i['total_amount'] or 0),
                       '실입금액': int(i['total_amount'] or 0), '메모': ''}
                      for i in _billed]),
        use_container_width=True, hide_index=True, key=f"sbu_pay_ed_{_u}_{_f}_{_t}",
        disabled=['날짜', '청구액'],
        column_config={
            '입금완료': st.column_config.CheckboxColumn('입금완료'),
            '청구액': st.column_config.NumberColumn('청구액', format='%d'),
            '실입금액': st.column_config.NumberColumn('실입금액', format='%d', min_value=0),
        })
    _picked = [r for r in _ed.to_dict('records') if r.get('입금완료')]
    if _picked:
        st.markdown(f"선택 **{len(_picked)}일** · 입금액 합계 "
                    f"**{fmt(sum(int(r.get('실입금액') or 0) for r in _picked))}원**")
    if _is_dep_user(_u):
        _psum = sum(int(r.get('청구액') or 0) for r in _picked)
        _bnow = int(_dep.balance(_u))
        st.info(f"💳 {_name} 님은 **예치금 사용자**입니다 — 나중에 예치한 돈으로 밀린 청구를 "
                "빼려면 **예치금에서 차감**을 누르세요. '계좌입금 완료'는 예치금과 별개로 "
                "계좌로 받은 경우만입니다(예치금이 줄지 않습니다).")
        if _picked:
            st.caption(f"현재 잔액 {fmt(_bnow)}원 − 선택 청구 {fmt(_psum)}원 = 차감 후 "
                       f"**{fmt(_bnow - _psum)}원**"
                       + (" ⚠️ 마이너스 — 추가 예치 필요" if _bnow < _psum else ""))
        if st.button(f"💳 선택 {len(_picked)}일 예치금에서 차감 ({fmt(_psum)}원)", type="primary",
                     key=f"sbu_dep_{_u}", disabled=not _picked):
            _nb = _bnow
            for r in _picked:
                _nb = _pay_by_deposit(str(r['날짜']), _u, int(r.get('청구액') or 0), by=USERNAME)
            st.toast(f"✅ {_name} {len(_picked)}일 {fmt(_psum)}원 예치금 차감 — 잔액 {fmt(_nb)}원",
                     icon="💳")
            st.rerun()
    if st.button(("🏦 계좌입금 완료 저장" if _is_dep_user(_u) else "💰 입금완료 저장")
                 + f" ({len(_picked)}일)",
                 type="secondary" if _is_dep_user(_u) else "primary",
                 key=f"sbu_pay_{_u}", disabled=not _picked):
        for r in _picked:
            _ds.mark_paid(str(r['날짜']), _u, paid_amount=int(r.get('실입금액') or 0),
                          memo=str(r.get('메모') or ''))
        st.toast(f"✅ {_name} {len(_picked)}일 입금완료 처리", icon="💰")
        st.rerun()


def _receipt_original(settle_date, username, name):
    """그날 정산에 쓰인 영수증 원본 품목 전체 — 이 사람 청구에 붙은 품목은 ✅.

    영수증은 관리자가 올리는 공용 기록이라 그날 산 것 전부가 나온다. 청구 근거만
    보면 '영수증에 실제로 뭐가 찍혔나'(수량·할인·남은 것)를 확인할 수 없었다.
    날짜마다 다 읽으면 무거워서 토글을 켤 때만 읽는다.
    """
    if not st.toggle("🧾 그날 영수증 원본 전체 보기", key=f"sbu_rc_{username}_{settle_date}"):
        return
    items = _ds.get_items(settle_date, username=username) or []
    _rdates = sorted({str(it.get('receipt_date') or '') for it in items
                      if str(it.get('receipt_date') or '')}) or [str(settle_date)]
    _mine = {}
    for it in items:
        _k = (str(it.get('receipt_date') or settle_date), str(it.get('product_no') or ''))
        _mine[_k] = _mine.get(_k, 0) + int(it.get('qty') or 1)
    for _rd in _rdates:
        try:
            _rc = get_receipt_items_by_date('', _rd) or []
        except Exception as _e:
            st.caption(f"영수증 조회 실패: {_e}")
            continue
        if not _rc:
            st.caption(f"🧾 {_rd} 영수증이 없습니다(삭제됐거나 다른 날짜로 올라감).")
            continue
        _rows = [{
            '청구': '✅' if (_rd, str(r['상품번호'])) in _mine else '',
            '상품번호': r['상품번호'], '상품명': str(r['상품명'])[:36],
            '영수증수량': int(r['수량'] or 0),
            f'{name} 청구수량': _mine.get((_rd, str(r['상품번호'])), 0) or None,
            '정가': int(r['정가단가'] or 0), '할인': int(r['할인'] or 0),
            '실단가': int(r['단가'] or 0),
            '금액': int(r['단가'] or 0) * int(r['수량'] or 0),
        } for r in _rc]
        _rows.sort(key=lambda x: x['청구'] != '✅')
        st.caption(f"🧾 **{_rd} 영수증** {len(_rc)}종 · 합계 "
                   f"{fmt(sum(x['금액'] for x in _rows))}원 · ✅ {name} 청구에 붙은 품목 "
                   f"{sum(1 for x in _rows if x['청구'])}종")
        st.dataframe(pd.DataFrame(_rows), use_container_width=True, hide_index=True,
                     column_config={k: st.column_config.NumberColumn(k, format='%d')
                                    for k in ('영수증수량', f'{name} 청구수량', '정가',
                                              '할인', '실단가', '금액')})
    st.caption("영수증은 그날 산 것 **전부**입니다 — 다른 판매자 몫과 재고로 남은 것도 "
               "함께 나옵니다. ✅만 이 판매자 청구에 들어간 품목입니다.")


def _stock_credit_fix(_u, _name, by):
    """🛠 재고 판매 적립 바로잡기 — 주문별 적립 합을 보고, 틀린 주문을 맞는 금액으로.

    적립은 정산 확정·취소 때 자동으로 오가는데, 다시 정산하거나 빌려 출고가 섞이면
    적립이 빠지거나 반만 남는 일이 있었다. 줄을 지우지 않고 차액만 정정 줄로 남긴다.
    """
    try:
        _ords = _dep.stock_credit_orders(_u)
    except Exception as _e:
        st.caption(f"재고 판매 적립 조회 실패: {_e}")
        return
    with st.expander(f"🛠 {_name} 재고 판매 적립 바로잡기 — 주문 {len(_ords)}건", expanded=False):
        st.caption("주문마다 **지금 적립된 합**(적립 − 취소)과 그 주문을 다른 사용자에게 **청구한 금액**을 "
                   "나란히 봅니다. 다르면 ⚠️. 영수증+재고로 나눈 주문은 청구액에 영수증 몫이 섞여 "
                   "다를 수 있으니 확인하고 고치세요. 고치면 줄을 지우지 않고 **차액만큼 정정 줄**이 남습니다.")
        if _ords:
            st.dataframe(pd.DataFrame([{
                '': ('⚠️' if (o['billed'] is not None and o['billed'] != o['net']) else ''),
                '주문번호': o['order_no'],
                '내용': o['memo'],
                '지금 적립': o['net'],
                '정산 청구액': o['billed'],
                '기록 줄': o['rows'],
                '마지막': o['last_date'],
            } for o in _ords]), use_container_width=True, hide_index=True,
                column_config={_k: st.column_config.NumberColumn(_k, format='%d')
                               for _k in ('지금 적립', '정산 청구액')})
        _byo = {o['order_no']: o for o in _ords}
        _NEW = '➕ 목록에 없는 주문 (직접 입력)'
        _opts = [o['order_no'] for o in _ords] + [_NEW]
        _sel = st.selectbox("고칠 주문", _opts, key=f"scf_sel_{_u}",
                            format_func=lambda x: x if x == _NEW else
                            f"{'⚠️ ' if (_byo[x]['billed'] is not None and _byo[x]['billed'] != _byo[x]['net']) else ''}"
                            f"{x} · 지금 {fmt(_byo[x]['net'])}원 · {_byo[x]['memo'][:30]}")
        if _sel == _NEW:
            _ono = st.text_input("주문번호", key=f"scf_new_{_u}").strip()
            _cur = 0
            _hint = None
        else:
            _ono = _sel
            _cur = int(_byo[_sel]['net'])
            _hint = _byo[_sel]['billed']
        _default = int(_hint if _hint is not None else _cur)
        c1, c2 = st.columns([1, 2])
        _tgt = c1.number_input("맞는 적립액(원)", min_value=0, step=100, value=_default,
                               key=f"scf_amt_{_u}_{_ono}")
        _why = c2.text_input("사유", key=f"scf_why_{_u}_{_ono}",
                             placeholder="예: 12/11 빌려 출고 재정산 때 적립이 취소됨")
        _diff = int(_tgt) - _cur
        if _ono and _diff:
            st.info(f"주문 {_ono}: 지금 {fmt(_cur)}원 → {fmt(int(_tgt))}원 · "
                    f"예치금 **{'+' if _diff > 0 else '−'}{fmt(abs(_diff))}원** 정정 줄을 남깁니다.")
        if st.button("🛠 적립 정정 저장", key=f"scf_go_{_u}_{_ono}", type="primary",
                     disabled=not (_ono and _diff and _why.strip())):
            _r = _dep.stock_credit_set(_u, _ono, int(_tgt), _why, by=by)
            if _r['ok']:
                st.success(f"✅ 주문 {_ono} 적립을 {fmt(int(_tgt))}원으로 맞췄습니다 "
                           f"({'+' if _r['diff'] > 0 else '−'}{fmt(abs(_r['diff']))}원).")
                st.rerun()
            else:
                st.error(_r['msg'])


def _user_deposit_section(_u, _name, _f, _t, billed=None):
    """한 사람의 예치금 내역 — 입금(예치)·구매 차감·되돌림·조정·매장반품 적립.

    사용자별 화면에 잔액 숫자 하나만 있어 "언제 얼마 넣고 무엇에 빠졌나"를 보려면
    예치금 탭으로 건너가 사람을 다시 골라야 했다. 같은 기간으로 바로 아래에 둔다.
    잔액 열은 기간과 무관하게 **그 시점까지의 누적**이다(원장 합계와 같은 계산).
    반환: 표 행 목록(엑셀용)
    """
    try:
        _all = _dep.ledger(username=_u, limit=5000) or []
    except Exception as _e:
        st.caption(f"예치금 내역 조회 실패: {_e}")
        return []
    st.markdown(f"##### 💳 {_name} 예치금 내역")
    if not _all:
        st.caption("예치금 내역이 없습니다 — 예치금을 쓰지 않는 사용자입니다.")
        return []
    # 시간순으로 누적 잔액을 매긴 뒤 기간으로 자른다
    _asc = sorted(_all, key=lambda x: (str(x['tx_date']), int(x['id'])))
    _run, _bal_at = 0, {}
    for r in _asc:
        _run += int(r['amount'] or 0)
        _bal_at[int(r['id'])] = _run
    _in = [r for r in _asc if str(_f) <= str(r['tx_date'])[:10] <= str(_t)]
    _sum = lambda k: sum(int(r['amount'] or 0) for r in _in if r['kind'] == k)
    d1, d2, d3, d4 = st.columns(4)
    d1.metric("기간 예치 입금", f"{fmt(_sum('charge'))}원")
    d2.metric("기간 구매 차감", f"{fmt(-_sum('spend'))}원")
    d3.metric("기간 적립·조정",
              f"{fmt(_sum('return_credit') + _sum('adjust') + _sum('stock_credit'))}원",
              help="매장반품 적립 + 재고 판매 적립 + 관리자 조정(±)")
    d4.metric("현재 잔액", f"{fmt(_run)}원")
    if not _in:
        st.caption(f"{_f} ~ {_t} 기간에 예치금 움직임이 없습니다.")
        _cross_view(_u, _f, _t)
        return []
    # 통장처럼 — 오래된 순, 들어온 돈/나간 돈/그 직후 잔액 (11/13)
    #   예치금에서 아직 안 뺀 청구(미입금)도 그날 자리에 끼워 '잔액에 안 들어간 돈'임을 보인다.
    def _what(r):
        k = r['kind']
        if k == 'charge':
            return '💳 예치금 입금'
        if k == 'spend':
            return f"🛒 {r.get('settle_date') or str(r['tx_date'])[:10]} 구매분 예치금에서 차감"
        return _dep.KIND_LABEL.get(k, k)
    _rows = []
    for r in _in:
        a = int(r['amount'] or 0)
        _rows.append({
            '날짜': str(r['tx_date'])[:10],
            '내용': _what(r),
            '들어온 돈': a if a > 0 else None,
            '나간 돈': -a if a < 0 else None,
            '예치금 잔액': _bal_at.get(int(r['id']), 0),
            '메모': r.get('memo') or '',
            '처리자': r.get('created_by') or '',
            '_k': (str(r['tx_date'])[:10], 0, int(r['id'])),
        })
    for i in (billed or []):
        _sd = str(i['settle_date'])
        _rows.append({
            '날짜': _sd,
            '내용': f"🟡 {_sd} 구매 {int(i['item_count'] or 0)}품목 — 미입금 (예치금에서 안 뺌)",
            '들어온 돈': None, '나간 돈': int(i['total_amount'] or 0), '예치금 잔액': None,
            '메모': '잔액에 반영 안 됨 — 입금하거나 예치금에서 빼야 함', '처리자': '',
            '_k': (_sd, 1, 0),
        })
    _rows.sort(key=lambda x: x['_k'])
    for x in _rows:
        x.pop('_k', None)
    st.dataframe(pd.DataFrame(_rows), use_container_width=True, hide_index=True,
                 column_config={k: st.column_config.NumberColumn(k, format='%d')
                                for k in ('들어온 돈', '나간 돈', '예치금 잔액')})
    st.caption(f"{len(_rows)}건 · 통장처럼 **오래된 순** · 예치금 잔액 = 그 줄까지 누적 · "
               "🟡 미입금 줄은 예치금에서 빼지 않은 청구라 잔액이 비어 있습니다 · "
               "'차감 취소됨'은 '차감 되돌림'과 짝을 이뤄 상쇄됩니다.")
    _cross_view(_u, _f, _t)
    return _rows


def _cross_view(_u, _f, _t):
    """예치금 내역 아래 — 빌려 쓴 것(남의 재고로 판 것)·빌려준 것(내 재고를 남이 판 것).

    빌려준 것은 '재고 판매 적립'으로 예치금 줄에 나오지만, 빌려 쓴 것은 그날
    '구매 N품목' 청구 안에 섞여 따로 안 보였다(12/19 더블루샾). 둘을 나란히 보인다."""
    try:
        bor, lent = _dep.stock_cross_for_user(_u, str(_f), str(_t))
    except Exception as _e:
        st.caption(f"빌려 쓴/빌려준 내역 조회 실패: {_e}")
        return
    if not bor and not lent:
        return
    dm = _disp_map()
    _nm = lambda x: dm.get(x, x) if x else ''
    st.markdown("##### 🔁 빌려 쓴 재고 · 빌려준 재고")
    c1, c2 = st.columns(2)
    c1.metric(f"📥 빌려 쓴 것 {len(bor)}건", f"{fmt(sum(r['billed'] for r in bor))}원",
              help="남의 재고로 내 주문을 보낸 것. 이 금액은 그날 '구매 N품목' 청구에 들어 있습니다.")
    c2.metric(f"📤 빌려준 것 {len(lent)}건", f"{fmt(sum(r['net'] for r in lent))}원",
              help="내 재고를 다른 판매자가 쓴 것. 이 금액이 '재고 판매 적립'으로 예치금에 들어왔습니다.")
    if bor:
        st.caption("📥 **빌려 쓴 것** — 그날 구매 청구에 포함(따로 빠지지 않음)")
        st.dataframe(pd.DataFrame([{
            '정산일': r['date'], '빌려준 사람': _nm(r['owner']), '품목': r['product'],
            '수량': r['qty'], '청구액': r['billed'], '주문번호': r['order_no']} for r in bor]),
            use_container_width=True, hide_index=True,
            column_config={'청구액': st.column_config.NumberColumn('청구액', format='%d')})
    if lent:
        st.caption("📤 **빌려준 것** — 예치금에 '재고 판매 적립'으로 들어옴")
        st.dataframe(pd.DataFrame([{
            '정산일': r['date'], '빌려 쓴 사람': _nm(r['seller']), '품목': r['product'],
            '수량': r['qty'], '상대 청구액': r['billed'], '적립액': r['net'],
            '확인': ('✅' if r['net'] == r['billed'] else '⚠️ 적립 없음' if not r['net'] else '⚠️ 금액 다름'),
            '주문번호': r['order_no']} for r in lent]),
            use_container_width=True, hide_index=True,
            column_config={k: st.column_config.NumberColumn(k, format='%d')
                           for k in ('상대 청구액', '적립액')})


def _render_reset_draft(ds, drafts, dmap, USERNAME):
    """🗑 청구 전 정산 초기화 — 아직 사용자에게 안 보낸 것만 지운다.

    잘못 매칭한 채로 정산해 버렸을 때, 지금까지는 그 날짜를 다시 정산해 덮는
    수밖에 없었다. 그런데 이번 배치에 안 붙은 옛 품목은 그대로 남아 금액이
    실제보다 커진다. 통째로 비우고 다시 쌓는 길이 있어야 한다.

    **청구 전(⚪ 정산완료)만 지운다.** 청구까지 간 건을 지우면 사용자가 이미
    받아 본 금액이 말없이 사라진다. 그건 정산·청구가 아니라 '정산 취소'로
    따로 판단할 일이다(영수증 정산 › 정산 이력).
    """
    if not drafts:
        return
    _amt = sum(int(i['total_amount'] or 0) for i in drafts)
    with st.expander(f"🗑 청구 전 정산 초기화 — {len(drafts)}명 · {fmt(_amt)}원",
                     expanded=False):
        st.caption("아직 **청구하지 않은** 정산만 지웁니다. 지우면 그 날짜 품목과 "
                   "청구서가 없어지고, 영수증 정산에서 처음부터 다시 매칭할 수 "
                   "있습니다. 잘못 매칭한 채로 정산했을 때 쓰세요.")
        st.dataframe(pd.DataFrame([{
            '판매자': dmap.get(i['username'], i['username']),
            '품목': int(i['item_count'] or 0),
            '청구액': int(i['total_amount'] or 0),
        } for i in sorted(drafts, key=lambda x: -int(x['total_amount'] or 0))]),
            use_container_width=True, hide_index=True,
            column_config={_k: st.column_config.NumberColumn(_k, format='%d')
                           for _k in ('품목', '청구액')})
        st.warning("🟡 **청구됨**·🟢 **입금완료**인 사용자는 지우지 않습니다 — "
                   "이미 사용자가 받아 본 금액이라 말없이 없앨 수 없습니다. "
                   "그 건까지 되돌리려면 **입금완료 취소** 후 "
                   "**영수증 정산 › 정산 이력**에서 그 날짜를 취소하세요.")
        _ok = st.checkbox(f"{len(drafts)}명 · {fmt(_amt)}원을 지웁니다 — 확인했습니다",
                          key=f"sb_reset_ok_{ds}_{_amt}")
        if st.button(f"🗑 청구 전 {len(drafts)}명 정산 초기화", key=f"sb_reset_{ds}",
                     type="primary", disabled=not _ok):
            _n, _kept = _ds.delete_settlement(ds, only_status=('draft',))
            st.success(f"🗑 {ds} 청구 전 정산 {_n}명분을 지웠습니다 — "
                       "영수증 정산에서 그 날짜를 다시 매칭해 정산하세요."
                       + (f" (입금완료라 남긴 사용자: "
                          f"{', '.join(dmap.get(u, u) for u in _kept)})" if _kept else ""))
            st.rerun()


def _unpay(ds, username, is_dep, by, dep_amt=0):
    """입금완료 취소 — 청구서와 예치금은 **반드시 함께** 되돌린다.

    청구서만 되돌리고 예치금을 그대로 두면 사용자는 쓰지도 않은 돈이 빠진 채로
    남는다. 부르는 곳이 둘이라(아래 '입금완료 취소' 목록, 청구 근거 패널의
    인라인 버튼) 한 곳에 모아 둔다 — 나눠 두면 한쪽만 고쳐져 예치금이 안
    돌아오는 경로가 생긴다.
    """
    _ds.unmark_paid(ds, username)
    if is_dep:
        _r = _dep.undo_deduct(ds, username, by=by)
        st.toast(f"💳 {fmt(int(dep_amt or 0))}원 예치금 반환 "
                 f"(잔액 {fmt(_r['balance'])}원)", icon="↩️")


def _amt_of(invs, username):
    for i in invs:
        if i['username'] == username:
            return int(i['total_amount'] or 0)
    return 0


def _render_items_detail(ds, invs, dmap, ded=None, by='', box=None, readonly=False):
    """청구 근거 — 어느 주문의 어느 품목이 얼마인지. 청구액만으로는 설명이 안 된다.

    오매칭 품목을 여기서 뺄 수 있다. 지운 주문은 '이미 정산된 주문' 목록에서
    빠지므로 영수증 정산에서 **자동으로 다시 매칭 후보가 된다** — 잘못 붙은 건을
    고치려고 그날 정산을 통째로 취소할 필요가 없다.

    box: 호출측이 이미 연 컨테이너(사용자별 화면의 날짜 펼침). 주면 그 안에 그리고
         판매자 고르기를 건너뛴다 — expander 안에 expander는 못 연다.
    """
    with (box if box is not None else
          st.expander("🔍 청구 근거 — 품목별 내역 · 오매칭 삭제", expanded=False)):
        if box is not None:
            _u = invs[0]['username']
        else:
            _u = st.selectbox("판매자", [i['username'] for i in invs],
                              format_func=lambda u: dmap.get(u, u), key=f"sb_det_{ds}")
        items = _ds.get_items(ds, username=_u)
        if not items:
            st.caption("품목 내역이 없습니다 (비용만 청구된 날).")
            return
        _inv = next((i for i in invs if i['username'] == _u), None) or {}
        _paid = str(_inv.get('status') or '') == 'paid'

        # 영수증 원본의 정가·할인을 붙인다. 청구 근거에 실단가만 있으면
        # "이 금액이 할인 반영된 값인가"에 답할 수 없다 — 숫자만 보고는
        # 17,790이 할인 전인지 후인지 알 길이 없어 같은 질문이 반복됐다.
        _rmap = _receipt_price_map(items)

        _rows = []
        for it in items:
            _ri = _rmap.get((str(it.get('receipt_date') or ''),
                             str(it.get('product_no') or ''))) or {}
            _list = int(_ri.get('정가단가') or 0)
            _paid_unit = int(_ri.get('단가') or 0)
            # 할인은 영수증 줄 전체 금액이라 행마다 그대로 쓰면 안 된다.
            # 팩 하나당 얼마를 덜 냈는지로 환산해야 팩단가와 나란히 읽힌다.
            _dunit = max(0, _list - _paid_unit) if (_list and _paid_unit) else 0
            _rows.append({
                '선택': False,
                '근거': _ds.SOURCE_LABEL.get(it['source'], it['source']),
                '상품명': str(it['product_name'])[:44],
                '코스트코번호': it['product_no'],
                '수량': int(it['qty'] or 1),
                '정가': _list,
                '할인(팩당)': _dunit,
                '팩단가': int(it['unit_price'] or 0),
                '금액': int(it['amount'] or 0),
                '주문번호': it['order_no'],
                '_id': int(it['id']),
            })
        _cfg = {'선택': st.column_config.CheckboxColumn('선택', help='고치거나 뺄 품목을 체크하세요'), '_id': None,
                '정가': st.column_config.NumberColumn(
                    '정가', format='%d', help='영수증에 찍힌 할인 전 단가. '
                                            '0이면 그 날짜 영수증에서 이 상품을 못 찾은 것입니다.'),
                '할인(팩당)': st.column_config.NumberColumn(
                    '할인(팩당)', format='%d',
                    help='정가 − 영수증 실단가. 0이면 그 영수증 줄에 쿠폰이 없었거나 '
                         '판독이 할인을 못 가른 것입니다.'),
                **{k: st.column_config.NumberColumn(k, format='%d')
                   for k in ('팩단가', '금액')}}
        _dis = ['근거', '상품명', '코스트코번호', '수량', '정가', '할인(팩당)',
                '팩단가', '금액', '주문번호', '_id']

        if readonly:
            # 사용자 본인 화면 — 같은 표를 보여 주되 고치는 버튼은 없다
            st.dataframe(pd.DataFrame([{k: v for k, v in r.items()
                                        if k not in ('선택', '_id')} for r in _rows]),
                         use_container_width=True, hide_index=True,
                         column_config={k: v for k, v in _cfg.items()
                                        if k not in ('선택', '_id')})
        elif _paid:
            # 입금완료 건은 금액이 잠긴다 — 받은 돈과 청구액이 달라지면 무엇을
            # 받은 것인지 설명할 수 없다. 되돌리려면 '입금완료 취소'가 먼저다.
            #
            # 취소 버튼은 여기 둔다. 전에는 "위 입금완료 취소를 누르세요"라고만
            # 했는데, 그 목록은 이 패널보다 **아래**에 있는 접힌 expander라
            # 가리키는 자리에 아무것도 없었다. 고치려는 자리에서 바로 눌러야 한다.
            _isdep = _u in (ded or {})
            _cu1, _cu2 = st.columns([3, 1])
            _cu1.info("🟢 입금완료된 건이라 품목을 뺄 수 없습니다. "
                      f"오른쪽 **입금완료 취소**를 누르면 '청구됨'으로 돌아가 "
                      "고칠 수 있습니다."
                      + (" 💳 예치금으로 결제한 건이라 **차감했던 금액도 "
                         "예치금으로 되돌아갑니다.**" if _isdep else ""))
            with _cu2:
                st.write("")
                if st.button("↩️ 입금완료 취소", key=f"sb_det_unpay_{ds}_{_u}",
                             use_container_width=True,
                             help="받은 돈과 청구액이 어긋나지 않게 입금완료를 먼저 "
                                  "풀어야 품목을 뺄 수 있습니다."):
                    _unpay(ds, _u, _isdep, by, (ded or {}).get(_u, 0))
                    # success는 rerun에 씻겨 나간다 — toast는 다시 그려도 남는다
                    st.toast(f"↩️ {dmap.get(_u, _u)} 입금완료 취소 — "
                             "이제 품목을 뺄 수 있습니다.", icon="✅")
                    st.rerun()
            st.dataframe(pd.DataFrame([{k: v for k, v in r.items()
                                        if k not in ('선택', '_id')} for r in _rows]),
                         use_container_width=True, hide_index=True,
                         column_config={k: st.column_config.NumberColumn(k, format='%d')
                                        for k in ('팩단가', '금액')})
        else:
            _ed = st.data_editor(pd.DataFrame(_rows), use_container_width=True,
                                 hide_index=True, key=f"sb_items_ed_{ds}_{_u}_{st.session_state.get(f'_sb_edit_v_{ds}_{_u}', 0)}",
                                 disabled=_dis, column_config=_cfg)
            _pick = [int(r['_id']) for r in _ed.to_dict('records') if r.get('선택')]
            _emsg = st.session_state.pop(f'_sb_edit_msg_{ds}_{_u}', None)
            if _emsg:
                st.success(_emsg)
            _how = _ED_DEL
            if _pick:
                _how = st.radio(f"✏️ 선택한 {len(_pick)}개 품목을 어떻게 할까요?",
                                [_ED_STK, _ED_RCT, _ED_AMT, _ED_DEL], horizontal=True,
                                key=f"sb_items_how_{ds}_{_u}")
            else:
                st.caption("품목을 체크하면 **재고 보유자 변경 · 영수증 품목으로 · 금액 지정 · 청구에서 "
                           "빼기**를 여기서 바로 할 수 있습니다.")
            if _pick and _how != _ED_DEL:
                _edit_items_panel(ds, _u, [it for it in items if int(it['id']) in set(_pick)],
                                  _inv, dmap, by, _how)
            if _pick and _how == _ED_DEL:
                _sum = sum(int(r['금액']) for r in _ed.to_dict('records') if r.get('선택'))
                st.warning(
                    f"🗑 **{len(_pick)}개 품목 · {fmt(_sum)}원**을 청구에서 뺍니다. "
                    "그 주문은 **영수증 정산에서 다시 매칭 대상**이 되고, 주문 구입가도 "
                    "정산 전 값으로 되돌아갑니다.")
            if _pick and _how == _ED_DEL and st.button(
                    f"🗑 선택 품목 삭제 ({len(_pick)}개)", key=f"sb_items_del_{ds}_{_u}"):
                _n = _ds.delete_items_by_id(_pick)
                st.success(f"✅ {_n}개 품목을 뺐습니다 — 관리자 › 영수증 정산에서 "
                           f"**{ds}** 를 열어 다시 매칭하세요.")
                st.rerun()

            # ── 💰 이날 입금확인 — 품목을 본 그 자리에서 바로 체크한다.
            #   (전엔 이 패널에 삭제만 있어 맨 아래 '입금 확인' 표까지 내려가야 했다)
            #   청구 전(draft)이면 청구 → 입금 순서로 같이 처리해 청구일시도 남긴다.
            _inv_total = int(_inv.get('total_amount') or 0)
            _st = str(_inv.get('status') or '')
            if _inv_total > 0 and _st in ('draft', 'billed') and _is_dep_user(_u):
                # 예치금 사용자 — 나중에 예치한 돈으로 밀린 청구를 뺀다. 여기서 '계좌입금'
                #   으로 체크하면 예치금이 그대로 남아 잔액이 부풀어 보인다(11/27 김미영).
                _bnow = int(_dep.balance(_u))
                st.markdown("**💳 예치금에서 차감**" + (" — 아직 청구 전이라 청구와 함께 처리합니다"
                                                    if _st == 'draft' else ""))
                _q1, _q2 = st.columns([3, 1.2])
                _q1.caption(f"현재 예치금 잔액 **{fmt(_bnow)}원** − 이날 청구 **{fmt(_inv_total)}원** "
                            f"= 차감 후 **{fmt(_bnow - _inv_total)}원**"
                            + (" ⚠️ 마이너스 — 추가 예치가 필요합니다" if _bnow < _inv_total else ""))
                with _q2:
                    if st.button("💳 예치금에서 차감", type="primary", use_container_width=True,
                                 key=f"sb_det_dep_{ds}_{_u}"):
                        _nb = _pay_by_deposit(ds, _u, _inv_total, by=by)
                        st.toast(f"✅ {dmap.get(_u, _u)} {ds} {fmt(_inv_total)}원 예치금 차감 "
                                 f"— 잔액 {fmt(_nb)}원", icon="💳")
                        st.rerun()
            if _inv_total > 0 and _st in ('draft', 'billed'):
                _dep_u = _is_dep_user(_u)
                if _dep_u:
                    _show = st.toggle("🏦 예치금 말고 계좌로 따로 받았음", key=f"sb_det_acct_{ds}_{_u}",
                                      help="예치금과 별개로 계좌이체로 받은 경우만 — 예치금은 줄지 않습니다.")
                else:
                    _show = True
                    st.markdown("**💰 입금확인**" + (" — 아직 청구 전이라 청구와 함께 처리합니다"
                                                    if _st == 'draft' else ""))
            if _inv_total > 0 and _st in ('draft', 'billed') and _show:
                _p1, _p2, _p3 = st.columns([1.2, 2, 1.2])
                _pamt = _p1.number_input("실입금액", min_value=0, step=1000, value=_inv_total,
                                         key=f"sb_det_pamt_{ds}_{_u}",
                                         help="금액이 다르면 고치세요(부분 입금).")
                _pmemo = _p2.text_input("메모", key=f"sb_det_pmemo_{ds}_{_u}",
                                        placeholder="예: 국민 홍길동 입금")
                with _p3:
                    st.write("")
                    if st.button("🏦 계좌입금 확인" if _dep_u else "💰 입금확인",
                                 type="secondary" if _dep_u else "primary",
                                 use_container_width=True, key=f"sb_det_pay_{ds}_{_u}"):
                        if _st == 'draft':
                            _ds.mark_billed(ds, usernames=[_u], by=by)
                        _ds.mark_paid(ds, _u, paid_amount=int(_pamt), memo=str(_pmemo or ''))
                        st.toast(f"✅ {dmap.get(_u, _u)} {ds} 입금완료 "
                                 f"({fmt(int(_pamt))}원)", icon="💰")
                        st.rerun()
                if int(_pamt) != _inv_total:
                    st.caption(f"⚠️ 청구액 {fmt(_inv_total)}원과 "
                               f"{fmt(abs(_inv_total - int(_pamt)))}원 차이 — 부분 입금으로 기록됩니다.")

        _goods_sum = sum(int(i['amount'] or 0) for i in items)
        _inv_amt = int(_inv.get('total_amount') or 0)
        _fee = int(_inv.get('ship_fee') or 0) + int(_inv.get('pack_fee') or 0)
        st.caption(f"물건값 합계 {fmt(_goods_sum)}원 = 청구액 {fmt(_inv_amt)}원 "
                   "— 택배비·포장비는 별도 청구합니다.")

        # 둘이 어긋나면 반드시 말한다. 지금까지는 두 숫자를 나란히 적기만 해서
        # 다른 것을 봐도 그냥 지나쳤다. 입금완료(paid) 뒤에 품목을 더하면
        # recompute_invoice가 금액을 안 올리기 때문에 조용히 벌어진다.
        _diff = _goods_sum + _fee - _inv_amt
        if _diff:
            _msg = (f"⚠️ **물건값 합계와 청구액이 {fmt(abs(_diff))}원 다릅니다.**  ")
            if _paid and _diff > 0:
                _msg += ("입금완료된 뒤에 품목이 추가됐습니다 — 받은 돈과 청구액이 "
                         "달라지면 안 되므로 청구서 금액은 그대로 둡니다. "
                         "예치금으로 결제한 날이면 **차감도 그만큼 덜 됐습니다**. "
                         "고치려면 위 **↩️ 입금완료 취소** → 영수증 정산에서 "
                         "**정산 요청** 다시 → 새 금액으로 청구·차감하세요.")
            else:
                _msg += ("청구서가 품목 합계에서 다시 계산되지 않은 상태입니다. "
                         "영수증 정산에서 이 날짜를 **정산 요청**하면 맞춰집니다.")
            st.warning(_msg)

        # 할인이 반영됐는지 한 줄로 답한다. 열만 보태면 행이 많을 때 다시 못 센다.
        _n_disc = sum(1 for r in _rows if int(r['할인(팩당)']) > 0)
        _n_none = sum(1 for r in _rows if int(r['정가']) and not int(r['할인(팩당)']))
        _n_miss = sum(1 for r in _rows if not int(r['정가']))
        _saved = sum(int(r['할인(팩당)']) * int(r['수량']) for r in _rows)
        if _n_disc:
            st.success(f"💰 할인 반영 **{_n_disc}품목 · {fmt(_saved)}원** "
                       f"(할인 없던 품목 {_n_none}개)")
        elif _n_none:
            st.info("ℹ️ 이 청구에는 **할인이 붙은 품목이 없습니다** — 그 날짜 영수증에 "
                    "쿠폰이 없었거나, 판독이 쿠폰을 품목별로 가르지 못한 것입니다. "
                    "영수증 정산에서 그 날짜를 열어 표의 **할인** 칸과 합계 줄의 "
                    "'− 할인'이 영수증 **쿠폰합계**와 맞는지 확인하세요.")
        if _n_miss:
            st.caption(f"⚠️ {_n_miss}개 품목은 그 날짜 영수증에서 못 찾았습니다 "
                       "(재고 출고·온라인몰·직접청구는 영수증 줄이 없는 것이 정상입니다).")


_ED_STK, _ED_RCT = "📦 재고 보유자 변경", "🧾 영수증 품목으로"
_ED_AMT, _ED_DEL = "✍️ 금액 직접 지정", "🗑 청구에서 빼기"


def _edit_items_panel(ds, u, picked, inv, dmap, by, how):
    """정산된 품목 고치기 — 영수증 정산으로 가지 않고 그 자리에서(settle_edit).

    미리보기는 실제로 해 보고 되돌린 값이라 저장 결과와 같다. 저장은 전부 되거나
    전부 안 된다(재고·예치금·청구가 따로 놀지 않게).
    """
    import settle_edit as _se
    import db_inventory as _inv2
    _ids = "_".join(str(i['id']) for i in picked)
    _k = f"{ds}_{u}_{abs(hash(_ids))}"
    specs = []
    if how == _ED_STK:
        try:
            _all = _inv2.get_stock_summary() or []
        except Exception as e:
            st.error(f"재고를 읽지 못했습니다: {e}")
            return
        _nos = {str(i['product_no'] or '') for i in picked}
        _sno = ''
        if len(picked) == 1:
            _sno = st.text_input("재고 상품번호", value=str(picked[0]['product_no'] or ''),
                                 key=f"se_no_{_k}",
                                 help="재고가 다른 번호로 들어가 있으면 그 번호로 바꾸세요").strip()
            _nos = {_sno}
        _have = {}
        for r in _all:
            if str(r['product_no']) in _nos:
                a = _have.setdefault(str(r['owner']), [0, 0])
                a[0] += int(r['qty_left'] or 0)
                a[1] = max(a[1], int(r['unit_cost'] or 0))
        # 재고가 있는 사람 먼저, 그다음 나머지 전체 — 장부가 정리 안 돼 있어도 고를 수 있게
        _hold = sorted((o for o in _have if o != u), key=lambda o: -_have[o][0])
        _opts = [''] + _hold + [u] + sorted((o for o in dmap if o != u and o not in _have),
                                            key=lambda o: str(dmap.get(o, o)))

        def _lab(o):
            if not o:
                return "— 보유자 선택 —"
            h = _have.get(o)
            return (f"{dmap.get(o, o)}{' (본인)' if o == u else ''}"
                    + (f" · 남은 {h[0]}개" + (f" · 구입가 {fmt(h[1])}원" if len(picked) == 1 else "")
                       if h else " · 장부에 재고 없음(수동)"))
        _own = st.selectbox("실제로 나간 재고의 보유자", _opts, format_func=_lab, key=f"se_own_{_k}")
        if not _hold:
            st.caption("이 상품번호로 **장부에 남은 다른 사람 재고가 없습니다** — 보유자를 골라 **수동**으로 "
                       "처리할 수 있습니다.")
        _man = False
        if _own:
            _man = st.checkbox("🖐 수동 — 장부에 모자란 수량은 이 사람 재고로 등록하고 바로 출고",
                               value=_own not in _have, key=f"se_mk_{_k}_{_own}",
                               help="이 사람이 이미 사 둔 물건으로 보고 '결제됨'으로 등록합니다(따로 청구 안 함). "
                                    "장부에 남은 수량이 있으면 그것부터 빼고 모자란 만큼만 등록합니다.")
        _amt = None
        if len(picked) == 1 and st.toggle("청구액 직접 적기", key=f"se_amton_{_k}",
                                          help="끄면 구입가(할인가로 산 남의 재고는 개당 +1,000원), "
                                               "본인이 낸 재고는 0원으로 자동 계산합니다."):
            _amt = int(st.number_input(
                "청구액(이 주문 전체)", min_value=0, step=100, key=f"se_amt_{_k}",
                value=int(picked[0]['unit_price'] or 0) * max(1, int(picked[0]['qty'] or 1))))
        if not _own:
            return
        # 일부만 재고에서 나감 — 2개 주문 중 1개는 재고, 1개는 그날 영수증 품목 같은 경우
        _split = {}
        _oq = max(1, int(picked[0]['qty'] or 1)) if len(picked) == 1 else 1
        if _oq > 1:
            _kq = int(st.number_input(f"재고에서 나간 수량 (주문 {_oq}개 중)", min_value=1,
                                      max_value=_oq, value=_oq, step=1, key=f"se_kq_{_k}",
                                      help="일부만 재고에서 나갔으면 그 수량만 적으세요. "
                                           "나머지는 그날 영수증 품목으로 붙입니다."))
            if _kq < _oq:
                _rc2 = {}
                for r in (get_receipt_items_by_date(u, ds) or []):
                    _c2 = str(r.get('상품번호') or '').strip()
                    if _c2 and int(r.get('단가') or 0) > 0:
                        a = _rc2.setdefault(_c2, {'n': str(r.get('상품명') or ''), 'q': 0, 'p': int(r['단가'])})
                        a['q'] += int(r.get('수량') or 1)
                if not _rc2:
                    st.info(f"{ds} 에 저장된 영수증 품목이 없어 나머지 {_oq - _kq}개를 붙일 수 없습니다.")
                    return
                _cur = str(picked[0]['product_no'] or '')
                _rl = list(_rc2)
                _c2 = st.selectbox(
                    f"나머지 {_oq - _kq}개를 붙일 {ds} 영수증 품목", _rl,
                    index=_rl.index(_cur) if _cur in _rl else 0, key=f"se_krc_{_k}",
                    format_func=lambda c: f"{_rc2[c]['n'][:30]} · {c} · {fmt(_rc2[c]['p'])}원 · 영수증 {_rc2[c]['q']}개")
                _split = {'stock_qty': _kq, 'costco_no': _c2, 'unit_price': _rc2[_c2]['p'],
                          'receipt_qty': _rc2[_c2]['q']}
        specs = [dict({'id': i['id'], 'mode': 'stock', 'owner': _own, 'amount': _amt, 'manual': _man,
                       'stock_no': _sno or str(i['product_no'] or '')}, **_split) for i in picked]
    elif len(picked) != 1:
        st.info("이 처리는 **품목 하나씩** 합니다 — 하나만 체크하세요.")
        return
    elif how == _ED_RCT:
        _rc = {}
        for r in (get_receipt_items_by_date(u, ds) or []):
            _c = str(r.get('상품번호') or '').strip()
            if _c and int(r.get('단가') or 0) > 0:
                a = _rc.setdefault(_c, {'n': str(r.get('상품명') or ''), 'q': 0, 'p': int(r['단가'])})
                a['q'] += int(r.get('수량') or 1)
        if not _rc:
            st.info(f"{ds} 에 저장된 영수증 품목이 없습니다.")
            return
        _c = st.selectbox(f"{ds} 영수증 품목", [''] + list(_rc), key=f"se_rc_{_k}",
                          format_func=lambda c: "— 품목 선택 —" if not c else
                          f"{_rc[c]['n'][:30]} · {c} · {fmt(_rc[c]['p'])}원 · 영수증 {_rc[c]['q']}개")
        if not _c:
            return
        specs = [{'id': picked[0]['id'], 'mode': 'receipt', 'costco_no': _c,
                  'unit_price': _rc[_c]['p'], 'receipt_qty': _rc[_c]['q']}]
    else:
        _a1, _a2 = st.columns([1, 2])
        _amt = int(_a1.number_input("청구액(이 주문 전체)", min_value=0, step=100,
                                    value=int(picked[0]['amount'] or 0), key=f"se_man_{_k}"))
        _note = _a2.text_input("메모", key=f"se_manm_{_k}")
        if _amt <= 0:
            return
        specs = [{'id': picked[0]['id'], 'mode': 'manual', 'amount': _amt, 'memo': _note}]

    try:
        res = _se.preview(specs, by=by)
    except Exception as e:
        st.error(f"미리보기 실패: {e}")
        return
    _nm = {int(i['id']): str(i['product_name'])[:24] for i in picked}
    _bad = [r for r in res if r.get('err')]
    _ok = [r for r in res if not r.get('err')]
    for r in _bad:
        st.error(f"❌ {_nm.get(int(r['id']), '')} — {r['err']}")
    for r in _ok:
        _what = f"{dmap.get(r['owner'], r['owner'])} 재고" if r['owner'] and r['owner'] != u else r['what']
        st.markdown(f"- **{r['name'][:30]}** → {_what} · 청구 {fmt(r['before'])} → **{fmt(r['after'])}원**"
                    + "".join(f"  \n  ⚠️ {w}" for w in r['warn']))
    if not _ok:
        return
    _net = {}
    for r in _ok:
        for key, v in r['net'].items():
            _net[key] = _net.get(key, 0) + v
    _chg = sum(r['after'] - r['before'] for r in _ok)
    st.info(f"**저장하면** {dmap.get(u, u)} 청구 {'+' if _chg >= 0 else '−'}{fmt(abs(_chg))}원"
            + "".join(f" · {dmap.get(w, w)} {'재고' if t == 'stock' else '예치금'} "
                      f"{'+' if v > 0 else '−'}{fmt(abs(v))}{'개' if t == 'stock' else '원'}"
                      for (t, w), v in sorted(_net.items()) if v))
    if _bad:
        st.caption("고칠 수 없는 품목의 체크를 풀면 저장할 수 있습니다.")
        return
    _go = True
    if str(inv.get('status') or '') == 'billed':
        _go = st.checkbox("이미 청구한 날입니다 — 사용자가 본 청구액이 바뀌는 것을 확인했습니다",
                          key=f"se_ok_{_k}")
    if st.button(f"💾 {len(_ok)}개 품목 고치기 저장", type="primary", key=f"se_go_{_k}", disabled=not _go):
        try:
            _se.apply(specs, by=by, expect=[r['sig'] for r in _ok])
        except _se.EditError as e:
            st.error(f"저장하지 않았습니다 — {e}")
            return
        # 같은 창에서 열어 둔 영수증 정산 매칭이 옛 값으로 덮지 않게
        _keys = {(r['username'], r['order_no']) for r in _ok}
        _stk = st.session_state.get('rs_sticky') or {}
        if _stk.get(str(ds)):
            _stk[str(ds)] = [x for x in _stk[str(ds)]
                             if (x.get('username'), x.get('order_no')) not in _keys]
        st.session_state.pop('rs_alloc', None)
        # 저장한 뒤 체크를 풀어 준다(표를 새로 그림)
        _vk = f'_sb_edit_v_{ds}_{u}'
        st.session_state[_vk] = int(st.session_state.get(_vk) or 0) + 1
        st.session_state[f'_sb_edit_msg_{ds}_{u}'] = (
            f"✅ {len(_ok)}개 품목을 고쳤습니다 — 청구액 {'+' if _chg >= 0 else '−'}{fmt(abs(_chg))}원")
        st.rerun()


def _receipt_price_map(items):
    """{(영수증날짜, 코스트코번호): 영수증 줄} — 청구 금액의 출처를 되짚는다.

    settle_item에는 실단가만 남는다(정가·할인은 영수증 쪽에 있다). 날짜를
    행마다 다시 조회하면 같은 날짜를 수십 번 읽으므로 날짜별로 한 번만 읽는다.
    """
    out = {}
    for _rd in {str(it.get('receipt_date') or '') for it in (items or [])}:
        if not _rd:
            continue
        try:
            for _ri in (get_receipt_items_by_date('', _rd) or []):
                out[(_rd, str(_ri.get('상품번호') or ''))] = _ri
        except Exception:
            continue
    return out


# ── 💳 예치금 차감 (일별) ─────────────────────────────────────
def _deduct_section(ds, invs, dmap, bal, ded, USERNAME):
    """그날 청구액을 미리 맡긴 예치금에서 뺀다.

    차감은 자동으로 하지 않는다. 영수증 정산은 하루에 여러 회차로 나눠 돌리고
    회차마다 금액이 바뀌는데, 바뀔 때마다 돈이 저절로 빠지면 사용자 잔액이
    조용히 오르내린다. 금액이 확정되는 순간(관리자가 청구를 결정하는 순간)에
    한 번만, 눌러서 뺀다.
    """
    st.divider()
    st.subheader("💳 예치금 차감")

    if ded:
        st.success(f"💳 이미 차감됨 — **{len(ded)}명 · {fmt(sum(ded.values()))}원** · "
                   + " · ".join(f"{dmap.get(u, u)} {fmt(a)}원"
                                for u, a in sorted(ded.items(), key=lambda kv: -kv[1])[:6])
                   + (" …" if len(ded) > 6 else ""))

    _todo = [i for i in invs
             if i['status'] != 'paid' and int(i['total_amount'] or 0) > 0]
    if not _todo:
        st.caption("이 날짜에 예치금으로 결제할 청구가 없습니다.")
        return

    st.caption("예치금이 있는 판매자는 입금을 기다리지 않고 여기서 바로 차감합니다. "
               "차감하면 그날 청구서가 **입금완료(💳 예치금)** 가 되고, 되돌리려면 "
               "아래 **💰 입금 확인 › ↩️ 입금완료 취소**를 쓰면 예치금도 함께 "
               "돌아갑니다.")

    _all = st.checkbox("예치금이 없는 판매자도 보기 (차감하면 잔액이 마이너스가 됩니다)",
                       key=f"sb_dep_all_{ds}")
    _rows = []
    for i in _todo:
        u = i['username']
        amt = int(i['total_amount'] or 0)
        b = int(bal.get(u, 0))
        if not _all and b <= 0:
            continue
        _rows.append({'차감': b >= amt, '판매자': dmap.get(u, u), '청구액': amt,
                      '현재 잔액': b, '차감 후': b - amt, '_u': u})
    if not _rows:
        st.info("예치금 잔액이 있는 판매자가 없습니다. "
                "'💳 예치금' 탭에서 입금을 등록하거나, 위 체크박스를 켜서 "
                "마이너스 차감을 하세요.")
        return
    _rows.sort(key=lambda r: -r['현재 잔액'])

    _ed = st.data_editor(
        pd.DataFrame(_rows), use_container_width=True, hide_index=True,
        key=f"sb_dep_ed_{ds}_{int(_all)}",
        disabled=['판매자', '청구액', '현재 잔액', '차감 후', '_u'],
        column_config={
            '차감': st.column_config.CheckboxColumn('차감'),
            '_u': None,
            **{k: st.column_config.NumberColumn(k, format='%d')
               for k in ('청구액', '현재 잔액', '차감 후')},
        })
    _picked = [r for r in _ed.to_dict('records') if r.get('차감')]
    _short = [r for r in _picked if int(r['차감 후']) < 0]
    if _short:
        st.error("⚠️ 잔액이 모자란 판매자가 있습니다 — 차감하면 마이너스로 남고 "
                 "그만큼 추가 예치를 받아야 합니다: "
                 + " · ".join(f"**{r['판매자']}** {fmt(-int(r['차감 후']))}원 부족"
                              for r in _short))
    _sum = sum(int(r['청구액']) for r in _picked)
    if st.button(f"💳 {len(_picked)}명 예치금 차감 ({fmt(_sum)}원)", type="primary",
                 key=f"sb_dep_go_{ds}", disabled=not _picked):
        _ok = 0
        for r in _picked:
            u, amt = str(r['_u']), int(r['청구액'])
            # 아직 청구 전(draft)이면 청구도 함께 남긴다 — 청구일시가 비면
            # 사용자 화면에서 "언제 청구된 건인지"를 알 수 없다.
            _ds.mark_billed(ds, usernames=[u], by=USERNAME)
            _dep.deduct(ds, u, amt, by=USERNAME)
            _ds.mark_paid(ds, u, paid_amount=amt, memo=_DEP_MEMO)
            _ok += 1
        st.success(f"✅ {_ok}명 예치금 차감 완료 ({fmt(_sum)}원) — "
                   "각 판매자 '내 구매내역 정산'에 잔액이 반영됩니다.")
        st.rerun()


# ── 💳 예치금 관리 ────────────────────────────────────────────
_PICK = '— 판매자 선택 —'


def _tab_deposit(USERNAME, dmap):
    st.subheader("💳 예치금")
    st.caption("판매자가 미리 맡긴 돈입니다. 잔액은 아래 **내역의 합계**에서만 나옵니다 — "
               "따로 적어 두는 잔액 숫자가 없어야 잔액과 내역이 어긋날 수 없습니다.")

    _bal = _dep.balances()
    _users = [u['username'] for u in get_all_users()]
    # 잔액만으로는 '얼마를 받았나'에 답할 수 없다 — 많이 받고 많이 쓴 사람과
    # 조금 받고 안 쓴 사람의 잔액이 같다. 받은 돈·쓴 돈을 따로 낸다.
    _sm = _dep.summaries()
    _tt = _dep.totals()

    # ── 잔액 현황 ──
    # 청구 합계도 함께 놓는다. "예치금 − 청구액 = 잔액"이 안 맞는다는 질문이
    # 계속 나오는데, 안 맞는 게 맞다 — 잔액에서 빠지는 것은 **예치금으로 결제한
    # 청구**뿐이고, 계좌입금·미입금 청구는 잔액과 아무 관계가 없다. 숫자를
    # 나란히 놓지 않으면 그 차이가 오류로 읽힌다.
    try:
        _inv = _ds.totals_by_user()
    except Exception:
        _inv = {}

    _rows = [{'판매자': dmap.get(u, u),
              '누적 입금': int((_sm.get(u) or {}).get('charged') or 0),
              '예치금 차감': int((_sm.get(u) or {}).get('spent') or 0),
              # 조정 열이 없으면 '입금 − 차감 = 잔액'이 안 맞는 행이 생기고,
              # 표만 보면 장부가 틀린 것으로 읽힌다(실제로 그 질문이 나왔다).
              '관리자 조정': int((_sm.get(u) or {}).get('adjusted') or 0),
              '매장반품 적립': int((_sm.get(u) or {}).get('returned') or 0),
              # 내 재고를 다른 사용자가 써서 받은 돈 — 이 열이 없으면 잔액이 안 맞아 보인다
              '재고 판매 적립': int((_sm.get(u) or {}).get('stock_sold') or 0),
              '잔액': int(_bal.get(u, 0)),
              '청구 합계': int((_inv.get(u) or {}).get('billed') or 0),
              '예치금 외 결제': (int((_inv.get(u) or {}).get('billed') or 0)
                            - int((_sm.get(u) or {}).get('spent') or 0)),
              '최근 입금일': str((_sm.get(u) or {}).get('last_charge') or ''),
              '상태': ('⚠️ 부족(마이너스)' if int(_bal.get(u, 0)) < 0
                       else ('💳 사용 중' if int(_bal.get(u, 0)) > 0 else '— 예치 없음')),
              '_u': u} for u in _users]
    _rows.sort(key=lambda r: r['잔액'])
    _pos = sum(r['잔액'] for r in _rows if r['잔액'] > 0)
    _neg = [r for r in _rows if r['잔액'] < 0]

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("예치 입금 총액", f"{fmt(_tt['charged'])}원",
              f"{len([r for r in _rows if r['누적 입금'] > 0])}명 입금",
              delta_color="off")
    m2.metric("구매 차감 누계", f"{fmt(_tt['spent'])}원", delta_color="off")
    m3.metric("예치금 총잔액", f"{fmt(_pos)}원",
              f"{len([r for r in _rows if r['잔액'] > 0])}명")
    m4.metric("마이너스", f"{fmt(sum(r['잔액'] for r in _neg))}원", f"{len(_neg)}명")
    # 잔액은 '입금 − 차감 (± 조정)' 하나로 닫힌다. 되돌린 차감은 짝이 되는
    # spend_void와 상쇄되므로 이 식에 나열하면 안 된다 — 전에 그렇게 적어 두어
    # 화면의 숫자를 그대로 더하면 잔액이 685,970원 부풀어 보였다.
    _eq = f"**{fmt(_tt['charged'])}원** 입금 − **{fmt(_tt['spent'])}원** 차감"
    if _tt['adjusted']:
        _eq += (f" {'+' if _tt['adjusted'] > 0 else '−'} "
                f"관리자 조정 **{fmt(abs(_tt['adjusted']))}원**")
    if _tt.get('returned'):
        _eq += f" + 매장반품 적립 **{fmt(_tt['returned'])}원**"
    _sold = int((_tt.get('by_kind') or {}).get('stock_credit') or 0)
    if _sold:
        _eq += f" + 재고 판매 적립 **{fmt(_sold)}원**"
    _eq += f" = 잔액 **{fmt(_tt['net'])}원**"
    st.caption(_eq + f"  (예치 없는 사람 {len([r for r in _rows if r['잔액'] == 0])}명)")
    if _tt.get('refunded'):
        st.caption(f"↩️ 되돌린 차감 **{fmt(_tt['refunded'])}원**은 원래 차감과 짝을 "
                   "이뤄 서로 상쇄되므로 위 계산에 들어가지 않습니다 "
                   "— 내역에는 '차감 취소됨'과 '차감 되돌림' 두 줄로 남습니다.")
    _chk = (_tt['charged'] - _tt['spent'] + _tt['adjusted'] + _tt.get('returned', 0)
            - _tt['net'])
    if _chk:
        # 식이 안 닫히면 예상 못 한 종류의 행이 있다는 뜻이다. 숨기면 안 된다.
        st.warning(f"⚠️ 위 식이 **{fmt(_chk)}원** 어긋납니다 — 원장에 예상하지 못한 "
                   "종류의 행이 있습니다. 아래 예치금 내역을 확인하세요.")

    if _neg:
        st.warning("⚠️ 잔액이 마이너스인 판매자 — 추가 예치를 받아야 합니다: "
                   + " · ".join(f"**{r['판매자']}** {fmt(-r['잔액'])}원" for r in _neg))

    _bal_ev = st.dataframe(
        pd.DataFrame([{k: v for k, v in r.items() if k != '_u'} for r in _rows]),
        use_container_width=True, hide_index=True,
        on_select="rerun", selection_mode="single-row", key="sb_dep_bal_tbl",
        column_config={k: st.column_config.NumberColumn(k, format='%d')
                       for k in ('누적 입금', '예치금 차감', '관리자 조정',
                                 '매장반품 적립', '재고 판매 적립', '잔액', '청구 합계',
                                 '예치금 외 결제')})
    st.caption("👆 판매자 행을 누르면 그 사람의 **예치금 내역**(입금·차감·조정과 "
               "그때그때 잔액)이 바로 아래에 펼쳐집니다.")
    try:
        _bal_sel = list(_bal_ev.selection.rows)
    except Exception:
        _bal_sel = []
    _render_user_deposit_pick(_rows, _bal_sel, dmap)
    st.info(
        "**잔액 = 누적 입금 − 예치금 차감** (± 되돌림·조정 + 매장반품 적립)입니다. "
        "**청구 합계에서 빼는 것이 아닙니다.** "
        "청구했더라도 **계좌로 받았거나 아직 못 받은 건**은 예치금에서 빠지지 "
        "않습니다. 그 몫이 **예치금 외 결제** 열입니다 "
        "— `청구 합계 = 예치금 차감 + 예치금 외 결제`.")

    _recon_user(_rows, dmap)

    _ask({'화면': '정산·청구 — 예치금',
          '합계': {'입금총액': _tt['charged'], '차감누계': _tt['spent'],
                 '관리자조정': _tt['adjusted'], '잔액합계': _tt['net']},
          '사용자별': [{k: v for k, v in r.items() if k != '_u'} for r in _rows]},
         key="sb_dep", settings=None, username=USERNAME,
         hint="예: 고영부 잔액이 왜 이 금액인가요?")

    # ── 예치 등록 ──
    st.divider()
    st.subheader("➕ 예치 등록")
    st.caption("판매자가 보낸 돈을 확인하고 올립니다. 입금일은 실제 통장에 찍힌 날로 "
               "두세요 — 나중에 통장과 맞춰 볼 때 기준이 됩니다.")
    # 결과는 다시 그린 뒤에 보여 준다 — 띄우자마자 st.rerun()하면 메시지가 사라져
    #   등록이 안 된 줄 알고 또 누른다(10/27 김미진 10/20 53,420원이 3번 들어감).
    _ch_msg = st.session_state.pop('_dep_ch_msg', None)
    if _ch_msg:
        (st.success if _ch_msg[0] else st.error)(_ch_msg[1])
    with st.form("dep_charge", clear_on_submit=True):
        c1, c2, c3 = st.columns([2, 1.4, 1.2])
        # 기본값이 목록 첫 사람(관리자)이면 고르지 않고 눌러도 관리자 앞으로 들어간다(12/16)
        _u = c1.selectbox("판매자", [_PICK] + _users,
                          format_func=lambda u: u if u == _PICK else dmap.get(u, u),
                          key="dep_ch_u")
        _amt = c2.number_input("예치 금액(원)", min_value=0, step=10000, key="dep_ch_amt")
        _d = c3.date_input("입금일", value=date.today(), key="dep_ch_d")
        _memo = st.text_input("메모 (은행·입금자명 등)", key="dep_ch_memo",
                              placeholder="예: 국민 홍길동 9/10")
        _again = st.checkbox("같은 날짜·금액이 이미 있어도 한 번 더 등록 (실제로 두 번 입금된 경우만)",
                             key="dep_ch_again")
        if st.form_submit_button("➕ 예치 등록", type="primary", use_container_width=True):
            if _u == _PICK:
                st.session_state['_dep_ch_msg'] = (False, "판매자를 고르세요 — 등록하지 않았습니다.")
                st.rerun()
            _same = [r for r in (_dep.ledger(username=_u, date_from=str(_d), date_to=str(_d)) or [])
                     if r['kind'] == 'charge' and int(r['amount'] or 0) == int(_amt)]
            if _same and not _again:
                st.session_state['_dep_ch_msg'] = (False, (
                    f"⚠️ {dmap.get(_u, _u)} {_d} {fmt(int(_amt))}원 예치가 이미 있습니다"
                    f"(등록 {str(_same[0].get('created_at') or '')[:16]}) — 등록하지 않았습니다. "
                    "실제로 두 번 입금됐으면 '한 번 더 등록'을 켜고 다시 누르세요."))
            else:
                r = _dep.charge(_u, int(_amt), tx_date=str(_d), memo=_memo, by=USERNAME)
                st.session_state['_dep_ch_msg'] = (bool(r['ok']), (
                    f"✅ {dmap.get(_u, _u)} · {_d} · {fmt(int(_amt))}원 예치 — 잔액 {fmt(r['balance'])}원"
                    if r['ok'] else r['msg']))
            st.rerun()

    # ── 수동 조정 ──
    with st.expander("🛠 예치금 수동 조정", expanded=False):
        st.caption("오입금·과입금을 바로잡을 때만 씁니다. 사유는 필수입니다 — "
                   "나중에 '왜 이 잔액이 되었나'에 답할 근거가 이 메모뿐입니다. "
                   "구매 차감을 되돌리는 것은 여기가 아니라 **일별 정산·청구 › 입금완료 취소**입니다.")
        c1, c2 = st.columns([2, 1.4])
        _au = c1.selectbox("판매자", [_PICK] + _users,
                           format_func=lambda u: u if u == _PICK else dmap.get(u, u),
                           key="dep_adj_u")
        _aamt = c2.number_input("조정 금액 (+늘림 / −줄임)", step=1000, value=0,
                                key="dep_adj_amt")
        _amemo = st.text_input("조정 사유 (필수)", key="dep_adj_memo")
        _am = st.session_state.pop('_dep_adj_msg', None)
        if _am:
            st.success(_am)
        if _au != _PICK and int(_aamt):
            st.info(f"**{dmap.get(_au, _au)}** 예치금을 {'+' if int(_aamt) > 0 else '−'}"
                    f"{fmt(abs(int(_aamt)))}원 조정합니다 · 지금 잔액 {fmt(int(_bal.get(_au, 0)))}원 → "
                    f"{fmt(int(_bal.get(_au, 0)) + int(_aamt))}원")
        if st.button("🛠 조정 적용", key="dep_adj_go", disabled=(_au == _PICK)):
            r = _dep.adjust(_au, int(_aamt), _amemo, by=USERNAME)
            if r['ok']:
                st.session_state['_dep_adj_msg'] = (f"✅ {dmap.get(_au, _au)} 조정 {fmt(int(_aamt))}원 — "
                                                    f"잔액 {fmt(r['balance'])}원")
                st.rerun()
            else:
                st.error(r['msg'])

    # ── 원장 ──
    st.divider()
    st.subheader("📜 예치금 내역")
    c1, c2, c3 = st.columns([2, 1.2, 1.2])
    _lu = c1.selectbox("판매자", ['(전체)'] + _users,
                       format_func=lambda u: u if u == '(전체)' else dmap.get(u, u),
                       key="dep_lg_u")
    _lf = c2.date_input("시작", value=date.today() - timedelta(days=30), key="dep_lg_f")
    _lt = c3.date_input("끝", value=date.today(), key="dep_lg_t")
    _lg = _dep.ledger(username=None if _lu == '(전체)' else _lu,
                      date_from=str(_lf), date_to=str(_lt), limit=5000)
    if not _lg:
        st.caption("이 기간 내역이 없습니다.")
        return
    _lg_df = pd.DataFrame([{
        '날짜': r['tx_date'],
        '판매자': dmap.get(r['username'], r['username']),
        '구분': _dep.KIND_LABEL.get(r['kind'], r['kind']),
        '금액': int(r['amount'] or 0),
        '정산일': r['settle_date'] or '',
        '메모': r['memo'] or '',
        '처리자': r['created_by'] or '',
        '등록시각': str(r.get('created_at') or '')[:16],
    } for r in _lg])
    st.dataframe(_lg_df, use_container_width=True, hide_index=True,
                 column_config={'금액': st.column_config.NumberColumn('금액', format='%d')})
    # 통장과 맞춰 보려면 표를 엑셀로 받아야 한다 — 보이는 기간·판매자 그대로
    try:
        import io
        _buf = io.BytesIO()
        with pd.ExcelWriter(_buf, engine='openpyxl') as _xw:
            _lg_df.to_excel(_xw, index=False, sheet_name='예치금 내역')
            _cross_sheets(_xw, None if _lu == '(전체)' else [_lu], _lf, _lt, dmap)
        _who = '전체' if _lu == '(전체)' else _lu
        st.download_button(f"📥 예치금·빌려 쓴/빌려준 내역 엑셀 ({len(_lg_df)}건)", data=_buf.getvalue(),
                           file_name=f"예치금내역_{_who}_{_lf}_{_lt}.xlsx",
                           mime=("application/vnd.openxmlformats-officedocument"
                                 ".spreadsheetml.sheet"), key="dep_lg_xls")
    except Exception as _e:
        st.caption(f"엑셀 생성 실패: {_e}")
    # 기간 합계도 받은 돈·쓴 돈을 갈라서 낸다. 증감 한 줄만으로는
    # "이 달에 얼마 받았나"에 답할 수 없다(입금과 차감이 섞여 상쇄된다).
    _pt = _dep.totals(date_from=str(_lf), date_to=str(_lt),
                      username=None if _lu == '(전체)' else _lu)
    st.markdown(f"📥 이 기간 **예치 입금 {fmt(_pt['charged'])}원** · "
                f"📤 구매 차감 **{fmt(_pt['spent'])}원** · "
                f"증감 **{fmt(_pt['net'])}원**")
    st.caption(f"{len(_lg)}건 — "
               f"'차감 취소됨'은 바로 아래 '차감 되돌림'과 짝을 이뤄 서로 상쇄됩니다.")

    # 잘못 올린 예치·조정 치우기 (차감 관련 행은 db_deposit이 막는다)
    _rm = {int(r['id']): (f"{r['tx_date']} · {dmap.get(r['username'], r['username'])}"
                          f" · {_dep.KIND_LABEL.get(r['kind'], r['kind'])}"
                          f" {fmt(int(r['amount'] or 0))}원 · {r['memo'] or ''}")
           for r in _lg if r['kind'] in ('charge', 'adjust')}
    if _rm:
        with st.expander("🗑 잘못 올린 예치·조정 지우기", expanded=False):
            _pick = st.selectbox("지울 내역", list(_rm),
                                 format_func=lambda i: _rm[i], key="dep_del_pick")
            _dm = st.session_state.pop('_dep_del_msg', None)
            if _dm:
                (st.success if _dm[0] else st.error)(_dm[1])
            if st.button("🗑 이 내역 삭제", key="dep_del_go"):
                ok, msg = _dep.delete_entry(int(_pick))
                st.session_state['_dep_del_msg'] = (ok, f"{msg} — {_rm[int(_pick)]}" if ok else msg)
                st.rerun()


def _render_user_deposit_pick(rows, sel, dmap):
    """예치금 탭 — 한 판매자의 예치금 내역을 잔액 표 바로 아래에 편다.

    잔액 표는 사람마다 합계 한 줄뿐이라 "이 잔액이 어떻게 만들어졌나"를 보려면
    화면 맨 아래 📜 예치금 내역까지 내려가 사람을 다시 골라야 했고, 거긴 그때그때
    잔액도 없다. 표에서 행을 누르거나 여기서 고르면 그 사람 것만 누적 잔액과 함께
    보인다. 기본은 전체 기간 — 잔액은 처음부터 쌓인 값이라 일부만 보면 안 맞아 보인다.
    """
    _opts = [r['_u'] for r in rows if r['누적 입금'] or r['예치금 차감'] or r['잔액']
             or r['관리자 조정'] or r['매장반품 적립'] or r.get('재고 판매 적립')]
    if not _opts:
        return
    # 표에서 누른 행이 있으면 그 사람으로 맞춘다(누를 때마다 한 번만 — 그 뒤엔
    # 아래 선택 상자로도 바꿀 수 있어야 한다)
    _clicked = rows[sel[0]]['_u'] if sel and sel[0] < len(rows) else None
    if _clicked and st.session_state.get('_sb_dep_clicked') != _clicked:
        st.session_state['_sb_dep_clicked'] = _clicked
        if _clicked in _opts:
            st.session_state['sb_dep_pick_u'] = _clicked
    c1, c2 = st.columns([2, 1.4])
    _u = c1.selectbox("👤 판매자별 예치금 내역", ['(선택)'] + _opts,
                      format_func=lambda u: u if u == '(선택)' else
                      (f"{dmap.get(u, u)} ({u})" if dmap.get(u, u) != u else u),
                      key="sb_dep_pick_u")
    _pl = c2.selectbox("기간", ["전체 기간"] + _PERIODS, key="sb_dep_pick_period")
    if _u == '(선택)':
        return
    if _pl == "전체 기간":
        _f, _t = date(2000, 1, 1), date.today()
    else:
        _rng = _period_range(_pl)
        if _rng is None:
            d1, d2 = st.columns(2)
            _f = d1.date_input("시작", value=date.today() - timedelta(days=29),
                               key="sb_dep_pick_f")
            _t = d2.date_input("끝", value=date.today(), key="sb_dep_pick_t")
        else:
            _f, _t = _rng
    if _f > _t:
        st.error("시작일이 끝보다 늦습니다.")
        return
    _name = dmap.get(_u, _u)
    _drows = _user_deposit_section(_u, _name, _f, _t)
    if _drows:
        try:
            import io
            _buf = io.BytesIO()
            with pd.ExcelWriter(_buf, engine='openpyxl') as _xw:
                pd.DataFrame(_drows).to_excel(_xw, index=False, sheet_name='예치금')
                _cross_sheets(_xw, [_u], _f, _t, dmap)
            _per = "전체" if _pl == "전체 기간" else f"{_f}_{_t}"
            st.download_button(f"📥 {_name} 예치금·빌려 쓴/빌려준 내역 엑셀", data=_buf.getvalue(),
                               file_name=f"예치금_{_u}_{_per}.xlsx",
                               mime=("application/vnd.openxmlformats-officedocument"
                                     ".spreadsheetml.sheet"), key=f"sb_dep_xls_{_u}")
        except Exception as _e:
            st.caption(f"엑셀 생성 실패: {_e}")
    st.divider()


# ── ⑧ 미입금자 ───────────────────────────────────────────────
def _recon_user(rows, dmap):
    """한 판매자의 예치금 ↔ 청구 대조 — 차액이 어느 날에서 왔는지까지 짚는다.

    "예치금 585만인데 청구가 554만이면 잔액이 31만이어야 하는 것 아니냐"는
    질문에 답하는 자리다. 답은 **예치금으로 내지 않은 청구가 섞여 있다**인데,
    그게 어느 날 건인지 못 짚으면 설명이 설명으로 안 들린다.
    """
    _cand = [r for r in rows if r['누적 입금'] or r['청구 합계']]
    if not _cand:
        return
    with st.expander("🧮 예치금 ↔ 청구 대조 — 차액이 어디서 왔나", expanded=False):
        _lbl = [f"{r['판매자']} · 잔액 {fmt(r['잔액'])}원" for r in _cand]
        _p = st.selectbox("판매자", _lbl, key="dep_recon_u")
        _r = _cand[_lbl.index(_p)]
        _u = _r['_u']

        c1, c2, c3, c4 = st.columns(4)
        c1.metric("누적 입금", f"{fmt(_r['누적 입금'])}원")
        c2.metric("예치금 차감", f"{fmt(_r['예치금 차감'])}원")
        c3.metric("관리자 조정", f"{fmt(_r['관리자 조정'])}원", delta_color="off")
        c4.metric("잔액", f"{fmt(_r['잔액'])}원")
        _eq = f"`{fmt(_r['누적 입금'])} − {fmt(_r['예치금 차감'])}"
        if _r['관리자 조정']:
            _eq += (f" {'+' if _r['관리자 조정'] > 0 else '−'} "
                    f"{fmt(abs(_r['관리자 조정']))}")
        if _r['매장반품 적립']:
            _eq += f" + 반품적립 {fmt(_r['매장반품 적립'])}"
        _eq += f" = {fmt(_r['잔액'])}`"
        _gap = (_r['누적 입금'] - _r['예치금 차감'] + _r['관리자 조정']
                + _r['매장반품 적립'] - _r['잔액'])
        st.markdown(_eq + ("  ·  ✅ 잔액과 일치합니다" if not _gap else
                           f"  ·  ⚠️ **{fmt(_gap)}원** 어긋납니다 — 아래 "
                           "**예치금 내역**에서 원인을 확인하세요"))

        st.divider()
        st.markdown(f"**청구 합계 {fmt(_r['청구 합계'])}원** 중 "
                    f"예치금으로 낸 것 **{fmt(_r['예치금 차감'])}원** · "
                    f"그 밖 **{fmt(_r['예치금 외 결제'])}원**")
        if not _r['예치금 외 결제']:
            st.success("청구가 전부 예치금으로 결제됐습니다.")
            return

        # 예치금으로 결제하지 않은 날 — 계좌입금분과 미입금분을 갈라 보여 준다
        _invs = _ds.list_invoices('2000-01-01', '2999-12-31', username=_u)
        try:
            _depd = _dep.spend_dates(_u)      # 날짜마다 조회하면 연결을 그만큼 연다
        except Exception:
            _depd = set()
        _drows = []
        for i in _invs:
            _d = str(i['settle_date'])
            _amt = int(i['total_amount'] or 0)
            if not _amt or _d in _depd:
                continue
            _drows.append({
                '정산일': _d,
                '상태': _ST_ICON.get(i['status'], i['status']),
                '금액': _amt,
                '결제': ('🏦 계좌입금' if i['status'] == 'paid'
                       else ('🔴 미입금' if i['status'] == 'billed' else '⚪ 청구 전')),
                '입금일시': str(i['paid_at'] or '')[:16],
            })
        if not _drows:
            st.caption("예치금 밖 결제 건을 찾지 못했습니다 — 금액 차이는 "
                       "관리자 조정이나 차감 되돌림일 수 있습니다. "
                       "아래 **예치금 내역**을 확인하세요.")
            return
        _drows.sort(key=lambda r: r['정산일'])
        st.dataframe(pd.DataFrame(_drows), use_container_width=True, hide_index=True,
                     column_config={'금액': st.column_config.NumberColumn('금액',
                                                                        format='%d')})
        _acc = sum(r['금액'] for r in _drows if r['결제'] == '🏦 계좌입금')
        _un = sum(r['금액'] for r in _drows if r['결제'] == '🔴 미입금')
        _dr = sum(r['금액'] for r in _drows if r['결제'] == '⚪ 청구 전')
        st.caption(f"🏦 계좌입금 {fmt(_acc)}원 · 🔴 미입금 {fmt(_un)}원 · "
                   f"⚪ 아직 청구 전 {fmt(_dr)}원 — 합계 {fmt(_acc + _un + _dr)}원. "
                   "이 금액들은 예치금 잔액과 무관합니다.")


def _tab_unpaid(USERNAME, dmap):
    st.subheader("🔴 미입금자")
    st.caption("청구했는데 아직 입금되지 않은 건입니다. 아직 청구하지 않은 정산분은 "
               "여기 없습니다 — 청구하지 않은 돈을 안 냈다고 할 수는 없으니까요.")

    by_user = _ds.unpaid_by_user()
    if not by_user:
        st.success("🎉 미입금 건이 없습니다.")
        return

    _total = sum(e['amount'] for e in by_user)
    st.metric("미입금 합계", f"{fmt(_total)}원", f"{len(by_user)}명")

    _today = date.today()
    _rows = []
    for e in by_user:
        _old = e['oldest']
        try:
            _dd = (_today - date(int(_old[:4]), int(_old[5:7]), int(_old[8:10]))).days
        except (ValueError, IndexError):
            _dd = 0
        _rows.append({
            '판매자': dmap.get(e['username'], e['username']),
            '미입금액': e['amount'],
            '건수(일)': e['days'],
            '가장 오래된 건': _old,
            '경과일': _dd,
            '최근 건': e['newest'],
        })
    st.dataframe(pd.DataFrame(_rows), use_container_width=True, hide_index=True,
                 column_config={'미입금액': st.column_config.NumberColumn('미입금액',
                                                                     format='%d')})

    st.divider()
    st.subheader("📅 날짜별 미입금 내역")
    _sel_u = st.selectbox("판매자", [e['username'] for e in by_user],
                          format_func=lambda u: dmap.get(u, u), key="sb_unpaid_u")
    _mine = [i for i in _ds.unpaid_invoices() if i['username'] == _sel_u]
    _ed = st.data_editor(
        pd.DataFrame([{
            '입금완료': False,
            '정산일': i['settle_date'],
            '청구액': int(i['total_amount'] or 0),
            '실입금액': int(i['total_amount'] or 0),
            '청구일시': str(i['billed_at'] or '')[:16],
        } for i in _mine]),
        use_container_width=True, hide_index=True, key=f"sb_unpaid_ed_{_sel_u}",
        disabled=['정산일', '청구액', '청구일시'],
        column_config={
            '입금완료': st.column_config.CheckboxColumn('입금완료'),
            '청구액': st.column_config.NumberColumn('청구액', format='%d'),
            '실입금액': st.column_config.NumberColumn('실입금액', format='%d', min_value=0),
        })
    _picked = [r for r in _ed.to_dict('records') if r.get('입금완료')]
    if st.button(f"💰 입금완료 저장 ({len(_picked)}건)", type="primary",
                 key=f"sb_unpaid_save_{_sel_u}", disabled=not _picked):
        for r in _picked:
            _ds.mark_paid(str(r['정산일']), _sel_u,
                          paid_amount=int(r.get('실입금액') or 0))
        st.success(f"✅ {len(_picked)}건 입금완료 처리")
        st.rerun()


# ── 월별 정리 ────────────────────────────────────────────────
def _tab_month(dmap):
    st.subheader("📆 월별 정리")
    st.caption("계산서는 월 단위로 끊기므로 그달 합계를 함께 봅니다.")
    _ym = st.text_input("년월 (YYYY-MM)", value=date.today().strftime("%Y-%m"),
                        key="sb_month")
    try:
        summ = _ds.monthly_summary(_ym)
    except (ValueError, IndexError):
        st.error("년월 형식이 올바르지 않습니다 (예: 2026-09)")
        return
    if not summ:
        st.info(f"{_ym} 정산 내역이 없습니다.")
        return
    # 택배 발송건수 — 물건값 청구와 함께 '그달 몇 건 나갔나'를 같이 본다.
    #   택배비 청구(포장 관리 탭)와 **같은 기준**이어야 한다. dispatch_log를 그냥
    #   세면 한 주문의 여러 품목이 각각 잡혀 건수가 부풀고, 코스트코 온라인몰
    #   직배송(관리자가 보내지 않은 건)까지 섞인다. daily_fees가 주문번호 기준으로
    #   중복을 없애고 온라인몰 건을 빼 주므로 그것을 그대로 쓴다.
    import calendar as _cal
    _last = _cal.monthrange(int(_ym[:4]), int(_ym[5:7]))[1]
    _ship = {u: 0 for u in summ}
    _ship_day = {}          # {(사용자, 날짜): 발송건} — 일별 표가 그대로 쓴다
    try:
        import settle_core as _sc
        with st.spinner(f"{_ym} 발송건수를 세는 중..."):
            for _d in range(1, _last + 1):
                _dt = '%s-%02d' % (_ym, _d)
                for _u, _f in (_sc.fees_for_users(list(summ), _dt) or {}).items():
                    _c = int(_f.get('ship_count') or 0)
                    _ship[_u] = _ship.get(_u, 0) + _c
                    if _c:
                        _ship_day[(_u, _dt)] = _c
    except Exception as _e:
        st.caption(f"⚠️ 발송건수 집계 실패: {_e}")

    _order = [u for u, _ in sorted(summ.items(), key=lambda kv: -kv[1]['total'])]
    rows = [{
        '판매자': dmap.get(u, u),
        '청구액(물건값)': e['total'],
        '입금완료': e['paid'], '미입금': e['unpaid'],
        '택배 발송건': _ship.get(u, 0), '정산일수': e['days'],
    } for u, e in sorted(summ.items(), key=lambda kv: -kv[1]['total'])]
    rows.append({'판매자': '— 합계 —',
                 '청구액(물건값)': sum(r['청구액(물건값)'] for r in rows),
                 '입금완료': sum(r['입금완료'] for r in rows),
                 '미입금': sum(r['미입금'] for r in rows),
                 '택배 발송건': sum(r['택배 발송건'] for r in rows),
                 '정산일수': ''})
    # 행을 클릭하면 아래 상세가 그 사람으로 바뀐다. 이름을 표에서 찾아 놓고
    # 아래 선택칸에서 또 고르는 동작이 반복돼 왔다.
    _ev = st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True,
                       on_select="rerun", selection_mode="single-row",
                       key=f"sb_m_tbl_{_ym}",
                       column_config={k: st.column_config.NumberColumn(k, format='%d')
                                      for k in ('청구액(물건값)', '입금완료', '미입금',
                                                '택배 발송건')})
    _clicked = ''
    try:
        _sr = list(_ev.selection.rows)
        if _sr and _sr[0] < len(_order):      # 마지막 '— 합계 —' 행은 사람이 아니다
            _clicked = _order[_sr[0]]
    except Exception:
        _clicked = ''
    st.caption("👆 판매자 행을 클릭하면 아래에 그 사람의 **일별 내역·예치금·품목**이 "
               "펼쳐집니다.")
    st.caption("택배비·포장비는 이 청구에 포함되지 않습니다 — 별도로 청구합니다. "
               "**택배 발송건**은 그달 실제 발송한 주문 수(주문번호 기준)이며, "
               "코스트코 온라인몰 직배송은 빠집니다 — 포장 관리 › 택배·부자재비 "
               "청구의 발송건수와 같은 기준입니다.")

    _month_online(_ym, _last, dmap)
    _month_detail(_ym, _last, summ, dmap, _ship_day, clicked=_clicked)


def _month_online(_ym, _last, dmap):
    """🛒 그달 온라인몰 직배송 — 카드 명세서와 맞춰 보는 자리.

    온라인몰 결제는 카드 한 장으로 여러 판매자 몫을 한꺼번에 한다. 그런데
    시스템에는 '지정한 건'만 남아서, **지정하지 않은 주문은 청구에서 통째로
    빠진 채 아무도 모른다.** 실제로 9월에 두 건(제스프리 32,490 · 치즈피자
    43,990 = 76,480원)이 그렇게 빠져 있었고, 카드 명세서와 맞춰 보고 나서야
    드러났다.

    실제 결제액을 적어 두면 차액을 늘 띄운다 — 빠진 건을 찾으러 날짜를 하나씩
    뒤질 필요가 없다.
    """
    import db_online_purchase as _op
    from db import get_global_setting, set_global_setting

    _from, _to = '%s-01' % _ym, '%s-%02d' % (_ym, _last)
    try:
        _rows = _op.list_range(_from, _to) or []
    except Exception as _e:
        st.caption(f"온라인몰 내역 조회 실패: {_e}")
        return

    _tot = sum(int(r.get('amount') or 0) for r in _rows)
    st.divider()
    st.markdown(f"##### 🛒 온라인몰 직배송 — {_ym}")

    _key = 'online_actual_%s' % _ym
    try:
        _actual = int(float(get_global_setting(_key) or 0))
    except (TypeError, ValueError):
        _actual = 0

    c1, c2, c3 = st.columns(3)
    c1.metric("정산에 잡힌 금액", f"{fmt(_tot)}원", f"{len(_rows)}건")
    _new_actual = c2.number_input("실제 온라인몰 결제액(원)", min_value=0, step=1000,
                                  value=_actual, key=f"sb_onl_act_{_ym}",
                                  help="코스트코 온라인몰 주문내역·카드 명세서의 "
                                       "그달 합계를 적어 두세요. 차액이 늘 보입니다.")
    _diff = int(_new_actual) - _tot
    c3.metric("차액 (실제 − 정산)", f"{fmt(_diff)}원",
              "맞음" if not _diff else ("정산 누락 의심" if _diff > 0 else "정산이 더 큼"),
              delta_color="off")
    if int(_new_actual) != _actual:
        set_global_setting(_key, str(int(_new_actual)))
        st.rerun()

    if _new_actual and _diff > 0:
        st.error(f"⚠️ **{fmt(_diff)}원이 정산에 안 잡혀 있습니다.** 온라인몰로 "
                 "**지정하지 않은 주문**이 있거나, 단가를 실제 결제액보다 낮게 "
                 "넣은 건이 있습니다. 그대로 두면 그 금액이 그대로 손실입니다 — "
                 "영수증 정산에서 그 날짜를 열어 **📮 송장등록 안 된 주문** 또는 "
                 "**📋 영수증에 없는 발송건**에서 온라인몰로 지정하세요.")
    elif _new_actual and _diff < 0:
        st.warning(f"⚠️ 정산이 실제 결제액보다 **{fmt(-_diff)}원 많습니다.** "
                   "단가를 실제보다 높게 넣었거나, 온라인몰이 아닌 건을 "
                   "온라인몰로 지정했을 수 있습니다.")
    elif _new_actual:
        st.success("✅ 실제 결제액과 정산 금액이 일치합니다.")

    if not _rows:
        st.caption("이 달에 온라인몰로 지정된 건이 없습니다.")
        return
    st.dataframe(pd.DataFrame([{
        '정산일': str(r.get('settle_date') or ''),
        '판매자': dmap.get(str(r.get('username') or ''), str(r.get('username') or '')),
        '주문번호': str(r.get('order_no') or ''),
        '수취인': str(r.get('recipient') or ''),
        '상품명': str(r.get('product_name') or '')[:36],
        '수량': int(r.get('qty') or 1),
        '단가': int(r.get('unit_price') or 0),
        '청구액': int(r.get('amount') or 0),
        '메모': str(r.get('memo') or ''),
    } for r in sorted(_rows, key=lambda x: (str(x.get('settle_date') or ''),
                                            str(x.get('username') or '')))]),
        use_container_width=True, hide_index=True,
        column_config={_k: st.column_config.NumberColumn(_k, format='%d')
                       for _k in ('수량', '단가', '청구액')})
    _byd = {}
    for r in _rows:
        _d = str(r.get('settle_date') or '')
        _byd[_d] = _byd.get(_d, 0) + int(r.get('amount') or 0)
    st.caption("날짜별 — " + " · ".join(f"**{_d}** {fmt(_v)}원"
                                      for _d, _v in sorted(_byd.items()))
               + "  ·  이 건들은 택배비·포장비에서 제외됩니다.")


def _month_deposit(_ym, _from, _to, _u, dmap, invs, spend_dates):
    """그 판매자의 그달 **돈 흐름** — 예치 입금 · 예치금 차감 · 계좌입금.

    청구 표와 갈라 두면 "9월에 얼마 냈나"에 답할 수 없다. 낸 방법이 둘이라
    (예치금 차감 / 계좌입금) 한쪽만 봐서는 늘 반쪽이다. 게다가 예치 입금은
    청구와 날짜가 다르다 — 미리 맡기는 돈이라 그달 청구와 대응하지 않는다.
    그래서 같은 화면에 놓되 **표는 따로** 둔다.
    """
    st.markdown("##### 💳 예치금 · 입금")

    try:
        _mt = _dep.totals(date_from=_from, date_to=_to, username=_u)
    except Exception:
        _mt = {'charged': 0, 'spent': 0, 'adjusted': 0, 'refunded': 0, 'net': 0}
    try:
        _bal_now = _dep.balance(_u)
    except Exception:
        _bal_now = 0
    # 계좌입금 = 입금완료인데 예치금 차감이 아닌 날
    _acct = sum(int(i['paid_amount'] or 0) for i in invs
                if i['status'] == 'paid' and str(i['settle_date']) not in spend_dates)

    d1, d2, d3, d4 = st.columns(4)
    d1.metric("이달 예치 입금", f"{fmt(_mt['charged'])}원")
    d2.metric("이달 예치금 차감", f"{fmt(_mt['spent'])}원")
    d3.metric("이달 계좌입금", f"{fmt(_acct)}원")
    d4.metric("현재 잔액", f"{fmt(_bal_now)}원",
              f"이달 증감 {fmt(_mt['net'])}원", delta_color="off")
    st.caption("**현재 잔액은 오늘 기준 전체 잔액**입니다 — 이달 증감만으로 계산되지 "
               "않습니다. 예치금은 미리 맡기는 돈이라 청구와 날짜가 맞지 않습니다.")

    try:
        _lg = _dep.ledger(username=_u, date_from=_from, date_to=_to) or []
    except Exception as _e:
        st.caption(f"예치금 내역 조회 실패: {_e}")
        return
    if not _lg:
        st.caption(f"{_ym}에 예치금 움직임이 없습니다 "
                   + ("— 이달 청구는 계좌입금으로 받았거나 아직 미입금입니다."
                      if _acct or any(i['status'] == 'billed' for i in invs) else ""))
        return
    st.dataframe(pd.DataFrame([{
        '날짜': r['tx_date'],
        '구분': _dep.KIND_LABEL.get(r['kind'], r['kind']),
        '금액': int(r['amount'] or 0),
        '정산일': r['settle_date'] or '',
        '메모': r['memo'] or '',
        '처리자': r['created_by'] or '',
    } for r in sorted(_lg, key=lambda x: (str(x['tx_date']), int(x['id'])))]),
        use_container_width=True, hide_index=True,
        column_config={'금액': st.column_config.NumberColumn('금액', format='%d')})
    st.caption(f"{len(_lg)}건 · 이달 증감 **{fmt(_mt['net'])}원** "
               "— '차감 취소됨'과 '차감 되돌림'은 짝을 이뤄 서로 상쇄됩니다.")


def _month_detail(_ym, _last, summ, dmap, ship_day, clicked=''):
    """월 합계 밑에 **사용자 한 명의 일별 내역**을 편다.

    합계만 있으면 "이 금액이 어디서 나왔나"에 답할 수 없다. 판매자가 금액을
    물어올 때 관리자가 일별 정산·청구 탭에서 날짜를 하나씩 바꿔 가며 세고
    있었다 — 한 달이면 30번이다. 계산서는 월 단위로 끊기므로, 그 한 장의
    근거도 월 단위 화면에서 나와야 한다.

    세 겹으로 보여 준다:
      ① 일별 — 며칠에 얼마가 청구됐고 **어떻게 냈나** (청구서 한 줄 = 하루)
      ② 예치금 — 그달 맡긴 돈과 빠져나간 돈 (청구와 나란히 봐야 말이 된다)
      ③ 품목별 — 그 금액이 어느 상품에서 나왔나 (필요할 때만 편다)

    셋을 갈라 놓으면 판매자 문의 한 건에 화면을 세 번 옮겨야 한다. 물어보는
    말은 늘 하나다 — "9월에 얼마 썼고 얼마 냈나".
    """
    _from, _to = '%s-01' % _ym, '%s-%02d' % (_ym, _last)
    st.divider()
    st.markdown("##### 🔎 사용자별 일별 내역")

    _users = sorted(summ, key=lambda u: -summ[u]['total'])
    _lbl = [f"{dmap.get(u, u)} · {fmt(summ[u]['total'])}원 · {summ[u]['days']}일"
            for u in _users]
    # 위 표에서 행을 클릭하면 선택칸을 그 사람으로 옮긴다. **새로 클릭했을
    # 때만** 옮긴다 — 클릭 상태는 계속 남아 있어서, 매번 덮으면 선택칸으로
    # 다른 사람을 고를 수가 없다.
    _key, _seen = f"sb_m_u_{_ym}", f"_sb_m_click_{_ym}"
    # 달을 바꾸면 옛 라벨이 남는다. 목록에 없는 값이 세션에 있으면 선택칸이
    # 만들어지는 순간 예외가 난다 — 먼저 치운다.
    if _key in st.session_state and st.session_state[_key] not in _lbl:
        st.session_state.pop(_key, None)
    if clicked and clicked in _users and st.session_state.get(_seen) != clicked:
        st.session_state[_seen] = clicked
        st.session_state[_key] = _lbl[_users.index(clicked)]
    _pick = st.selectbox("판매자", _lbl, key=_key)
    _u = _users[_lbl.index(_pick)]

    _invs = _ds.list_invoices(_from, _to, username=_u)
    if not _invs:
        st.caption("이 달에 정산 내역이 없습니다.")
        return

    # 예치금으로 낸 날 — 결제수단을 같이 보여야 "청구는 됐는데 왜 잔액이
    # 안 줄었나"를 이 표 안에서 답할 수 있다.
    try:
        _spd = _dep.spend_dates(_u)
    except Exception:
        _spd = set()

    def _pay_label(i):
        _d = str(i['settle_date'])
        if _d in _spd:
            return '💳 예치금'
        if i['status'] == 'paid':
            return '🏦 계좌입금'
        return '🔴 미입금' if i['status'] == 'billed' else '⚪ 청구 전'

    _rows = [{
        '정산일': str(i['settle_date']),
        '상태': _ST_ICON.get(i['status'], i['status']),
        '결제': _pay_label(i),
        '품목': int(i['item_count'] or 0),
        '청구액(물건값)': int(i['total_amount'] or 0),
        '입금액': int(i['paid_amount'] or 0),
        '택배 발송건': int(ship_day.get((_u, str(i['settle_date'])), 0)),
        '청구일시': str(i['billed_at'] or '')[:16],
        '입금일시': str(i['paid_at'] or '')[:16],
    } for i in sorted(_invs, key=lambda x: str(x['settle_date']))]
    _rows.append({
        '정산일': '— 합계 —', '상태': '', '결제': '',
        '품목': sum(r['품목'] for r in _rows),
        '청구액(물건값)': sum(r['청구액(물건값)'] for r in _rows),
        '입금액': sum(r['입금액'] for r in _rows),
        '택배 발송건': sum(r['택배 발송건'] for r in _rows),
        '청구일시': '', '입금일시': '',
    })
    st.dataframe(pd.DataFrame(_rows), use_container_width=True, hide_index=True,
                 column_config={k: st.column_config.NumberColumn(k, format='%d')
                                for k in ('품목', '청구액(물건값)', '입금액',
                                          '택배 발송건')})
    _unpaid = sum(int(i['total_amount'] or 0) for i in _invs if i['status'] == 'billed')
    _draft = sum(int(i['total_amount'] or 0) for i in _invs if i['status'] == 'draft')
    _line = f"**{dmap.get(_u, _u)}** · {_ym} · 정산 {len(_invs)}일"
    if _unpaid:
        _line += f"  ·  🔴 미입금 **{fmt(_unpaid)}원**"
    if _draft:
        _line += f"  ·  ⚪ 아직 청구 안 함 **{fmt(_draft)}원**"
    st.markdown(_line)

    _month_deposit(_ym, _from, _to, _u, dmap, _invs, _spd)

    # ── 품목별 — 그 금액이 어느 상품에서 나왔나 ──
    with st.expander(f"📦 {dmap.get(_u, _u)} · {_ym} 품목 내역", expanded=False):
        try:
            _items = _ds.get_items_range(_from, _to, username=_u) or []
        except Exception as _e:
            st.caption(f"품목 조회 실패: {_e}")
            _items = []
        if not _items:
            st.caption("품목 내역이 없습니다 (비용만 청구된 달).")
        else:
            _irows = [{
                '정산일': str(it['settle_date']),
                '근거': _ds.SOURCE_LABEL.get(it['source'], it['source']),
                '상품명': str(it['product_name'])[:40],
                '코스트코번호': str(it['product_no'] or ''),
                '수량': int(it['qty'] or 1),
                '팩단가': int(it['unit_price'] or 0),
                '금액': int(it['amount'] or 0),
                '주문번호': str(it['order_no'] or ''),
            } for it in _items]
            st.dataframe(pd.DataFrame(_irows), use_container_width=True,
                         hide_index=True,
                         column_config={k: st.column_config.NumberColumn(k, format='%d')
                                        for k in ('수량', '팩단가', '금액')})
            # 상품별로도 한 번 접어 본다 — "이 상품을 한 달에 얼마어치 가져갔나"
            _by_p = {}
            for r in _irows:
                e = _by_p.setdefault(r['상품명'], {'수량': 0, '금액': 0})
                e['수량'] += r['수량']
                e['금액'] += r['금액']
            st.caption(f"{len(_irows)}줄 · 합계 {fmt(sum(r['금액'] for r in _irows))}원 "
                       f"· 상품 {len(_by_p)}종")
            if st.checkbox("상품별로 묶어 보기", key=f"sb_m_grp_{_ym}_{_u}"):
                st.dataframe(pd.DataFrame(sorted(
                    [{'상품명': k, '수량': v['수량'], '금액': v['금액']}
                     for k, v in _by_p.items()], key=lambda r: -r['금액'])),
                    use_container_width=True, hide_index=True,
                    column_config={k: st.column_config.NumberColumn(k, format='%d')
                                   for k in ('수량', '금액')})
            try:
                _csv = pd.DataFrame(_irows).to_csv(index=False).encode('utf-8-sig')
                st.download_button("📥 품목 내역 CSV", data=_csv,
                                   file_name=f"정산내역_{_u}_{_ym}.csv",
                                   mime="text/csv", key=f"sb_m_dl_{_ym}_{_u}")
            except Exception:
                pass
