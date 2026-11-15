"""
DB 레이어 — 하위 호환 re-export
기존 코드가 'from db import ...' / 'import db' 로 사용하던 모든 심볼을
도메인별 모듈에서 가져와 그대로 노출.

실제 로직은 아래 모듈에 있음:
  db_core.py     — 경로 상수, get_user_db
  db_auth.py     — 인증 / 세션
  db_products.py — 공유·개인 제품
  db_orders.py   — 주문 / 발송 이력
  db_stats.py    — 통계 / 영수증 / 가격 이력
  db_ranks.py    — 키워드 순위 추적
  db_inventory.py— 대량구매 추천건 / 재고 원장 / 판매 차감
"""

from db_core import (
    BASE_DIR, DATA_DIR, AUTH_DB,
    get_user_db,
)

from db_auth import (
    hash_pw, _sha256,
    init_auth_db,
    check_login,
    get_global_setting, set_global_setting,
    register_user, ensure_local_user, get_pending_users,
    approve_user, reject_user,
    get_all_users, add_user, delete_user,
    change_password, get_user_info,
    create_session, get_session_user, delete_session,
)

from db_products import (
    get_shared_products,
    _upsert_shared_internal,
    upsert_shared_store_price,
    get_split_rules, upsert_split_rule, delete_split_rule, split_qty_by_name,
    get_price_log, PRICE_SOURCES,
    find_shared_by_code, set_shared_barcode,
    collect_shared_naver_map, resolve_costco_no,
    get_option_map, list_option_map, upsert_option_map,
    get_costco_conflicts, resolve_costco_conflict, clear_costco_mapping,
    upsert_shared_online_price,
    upsert_shared_product,
    delete_shared_product,
    get_product_detail,
    init_user_db,
    get_all_settings, get_setting, set_setting,
    _ensure_products_columns,
    get_all_products,
    delete_user_products_by_ids,
    link_naver_to_shared, unlink_naver_from_shared,
    upsert_shared_naver_map, get_shared_naver_map_rows, get_shared_naver_costco_map,
    set_naver_origin_pno,
    bulk_update_category,
    upsert_user_private,
    get_all_products_merged,
    upsert_product,
    link_costco_to_naver,
    set_pack_multiplier, get_pack_ambiguous_products,
)

from db_orders import (
    save_daily_orders,
    get_daily_orders,
    get_option_rows,
    recalc_daily_orders_for_products,
    get_saved_dates,
    get_daily_order_counts,
    get_daily_order_date_counts,
    delete_daily_orders,
    save_order_history,
    ACTIVE_ORDER_STATUSES,
    get_active_orders,
    get_order_contacts,
    save_order_delivery,
    get_order_delivery,
    delete_orders_from_history,
    get_excluded_order_nos,
    get_excluded_orders,
    add_excluded_orders,
    remove_excluded_orders,
    update_order_status_bulk,
    _NAVER_EXCEL_COLUMNS,
    _db_row_to_naver_excel_row,
    active_orders_to_naver_excel_df,
    db_rows_to_orders_df,
    search_order_history,
    get_orders_by_order_ids,
)

from db_stats import (
    get_date_range_stats,
    get_monthly_stats,
    get_product_ranking,
    get_dashboard_kpi,
    get_cumulative_sales,
    get_daily_profit_trend,
    get_week_best_products,
    get_price_history_monthly,
    save_price_changes_to_history,
    get_price_change_history,
    save_receipt_items, get_receipt_items_by_date, receipt_dates_with_items,
    get_recent_receipt_items,
    delete_receipt_items_by_date,
    get_receipt_dates,
)

from db_ranks import (
    _ensure_rank_tables,
    add_keyword_tracking,
    get_keyword_trackings,
    delete_keyword_tracking,
    update_keyword_tracking,
    save_rank_result,
    get_daily_ranks_in_month,
    get_yearly_rank_history,
    get_rank_drops,
    delete_trackings_bulk,
    get_rank_history,
    get_latest_ranks,
    ingest_rank_rows,
    find_or_create_tracking,
)

from db_shopping import (
    submit_shopping_list,
    get_recent_shopping_submissions,
    normalize_shopping_items,
    get_shopping_submissions_range,
    get_shopping_submissions_detail,
    get_shopping_submission_dates,
    delete_shopping_submission,
    get_shopping_exclusions,
    get_shopping_exclusion_rows,
    add_shopping_exclusions,
    remove_shopping_exclusions,
    clear_shopping_exclusions,
)

from db_settlements import (
    save_naver_settlements,
    save_naver_settlements_from_csv,
    get_naver_settlements_by_date,
    get_naver_settlements_in_range,
    get_settled_product_order_nos,
    save_coupang_settlements,
    get_coupang_settlements_by_date,
    get_coupang_settle_dates,
    get_coupang_settled_map,
    get_coupang_deposit_map,
    save_settlement_matches,
    get_settlement_matches,
    get_actual_settlements_map,
    delete_naver_settlements_by_date,
)

from db_receipt_purchase import (
    STORE_TYPES,
    save_purchase, list_purchases,
    get_purchase_items, get_purchase_items_range,
    delete_purchase,
)

from db_accounting import (
    get_pl_summary,
    get_ledger_rows,
    get_monthly_pl,
    get_sheet_ledger_rows,
)

from db_banktx import (
    save_bank_tx,
    get_bank_tx,
    update_tx_category,
    get_uncategorized_tx,
    get_tx_category_summary,
)

from db_dispatch_log import (
    log_dispatch_success,
    business_dispatch_date,
    get_dispatch_log_by_date,
    get_dispatch_by_order_nos,
    get_dispatch_by_order_id,
    get_dispatched_orders_with_details,
    get_dispatch_dates,
    get_dispatch_counts,
    move_dispatch_date,
)

from db_notices import (
    LEVELS as NOTICE_LEVELS,
    create_notice, update_notice, get_notices,
    set_notice_active, delete_notice,
)

from db_inventory import (
    DEFAULT_CROSS_SURCHARGE, get_cross_surcharge,
    create_bulk_deal, get_bulk_deals, get_bulk_deal,
    set_deal_status, delete_bulk_deal,
    request_bulk_purchase, get_bulk_requests, decide_bulk_request,
    get_deal_request_summary,
    receive_deal_lots, add_lot, add_lot_units, adjust_stock, find_lots_by_memo,
    get_inventory_lots, get_stock_summary,
    consume_for_sale, revert_sale, get_surcharge_map, get_moves,
    get_cross_settlement_summary, mark_cross_settled,
    get_return_due_lots, set_lot_status,
)

from db_profit_calc import (
    save_profit_settlements,
    apply_actual_settlements_to_profit,
    get_profit_settlements,
    get_saved_profit_dates,
    delete_profit_settlements,
    get_profit_history,
    save_settlement_override,
    get_settlement_overrides_map,
    delete_settlement_override,
)
