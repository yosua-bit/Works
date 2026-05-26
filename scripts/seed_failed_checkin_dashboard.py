import json
import uuid

from superset.app import create_app

app = create_app()


def chart_uuid(name: str) -> str:
    return f"CHART-{uuid.uuid5(uuid.NAMESPACE_DNS, name).hex[:10]}"


with app.app_context():
    from superset import db
    from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn
    from superset.models.core import Database
    from superset.models.dashboard import Dashboard
    from superset.models.slice import Slice

    bq = (
        db.session.query(Database)
        .filter_by(database_name="BigQuery - datamart-tiket")
        .one()
    )

    OLD_DASHBOARD_TITLE = "Failed Check-In Insights"  # legacy single dashboard, replaced by the two below
    SCORECARD_TITLE = "Failed Check-In Scorecard"
    DIAGNOSTICS_TITLE = "Failed Check-In Diagnostics"
    SCORECARD_SLUG = "failed-checkin-scorecard"
    DIAGNOSTICS_SLUG = "failed-checkin-diagnostics"
    DATASET_NAME = "accommodation_failed_checkin_with_checkin_date"
    RATE_DATASET_NAME = "accommodation_failed_checkin_daily_rate"

    chart_names = [
        "FCI - Failure Rate This Period",
        "FCI - Total Bookings This Period",
        "FCI - Daily Failure Rate Trend (90d)",
        "FCI - Cases This Period",
        "FCI - Cases Prior Period",
        "FCI - Distinct Properties Affected",
        "FCI - Failure Rate by Tier",
        "FCI - Daily Cases by Root Cause (90d)",
        "FCI - Root Cause Pareto",
        "FCI - Action Taken Mix",
        "FCI - Failure Rate by Supplier",
        "FCI - Failure Rate: Native vs 3rd-party",
        "FCI - Property Type x Customer Type",
        "FCI - Case Timing vs Check-in",
        "FCI - Days From Case to Check-in (Histogram)",
        "FCI - Top Preferred-Partner Property Offenders",
        "FCI - Top Non-Preferred Property Offenders",
        "FCI - Top Commercial Areas",
        "FCI - Root Cause Tagging Completeness by Supplier",
        "FCI - Failure Rate by Supplier Group",
    ]

    # Idempotent cleanup. Include deprecated names so renamed/removed charts don't orphan.
    deprecated_chart_names = [
        "FCI - % Cases on Preferred Partners",
        "FCI - Daily Failure Rate Trend",        # brief intermediate name during May 2026 refactor
        "FCI - Daily Cases by Root Cause",       # brief intermediate name during May 2026 refactor
        "FCI - Supplier Breakdown",              # renamed → "Failure Rate by Supplier" (rate instead of count)
    ]
    dashboard_titles_to_clear = [OLD_DASHBOARD_TITLE, SCORECARD_TITLE, DIAGNOSTICS_TITLE]
    for d in db.session.query(Dashboard).filter(Dashboard.dashboard_title.in_(dashboard_titles_to_clear)).all():
        db.session.delete(d)
    for s in db.session.query(Slice).filter(Slice.slice_name.in_(chart_names + deprecated_chart_names)).all():
        db.session.delete(s)
    for t in db.session.query(SqlaTable).filter(SqlaTable.table_name.in_([DATASET_NAME, RATE_DATASET_NAME])).all():
        db.session.delete(t)
    db.session.commit()

    # Virtual dataset SQL: cases LEFT JOIN check-in date from fact_accommodation_itinerary
    # Join on order_id (per data analysis: identical match rate to itinerary_id, simpler grain).
    # Fact partition pruned to last 24 months (cheap: ~0.5 GB scan, columnar projection).
    #
    # Jinja-templated columns (Scorecard window-flex feature):
    #   - `report_date`: sentinel = curr_start. The Scorecard's native Time-range filter
    #     targets report_date and Superset adds `WHERE report_date >= from_dttm AND < to_dttm`.
    #     With report_date = curr_start = from_dttm, the auto-WHERE always passes, so
    #     prior-period rows aren't filtered out and the dataset can carry both windows.
    #     Why curr_start and not curr_end? Superset treats to_dttm as EXCLUSIVE — using
    #     curr_end (= to_dttm - 1 day) would still work but is unnecessarily clever.
    #   - `period` ∈ {'curr', 'prior', NULL}: labels each row by which window it falls in.
    #     Scorecard KPI metrics slice on this column.
    #   - `cmp_mode`: reflects the user's URL ?cmp= choice; default 'Previous month' = same
    #     window shifted back 1 month; 'Previous period' = immediately preceding equal-length.
    sql = """
{%- set curr_start_str = from_dttm[:10] if from_dttm else None -%}
{%- set curr_end_str = to_dttm[:10] if to_dttm else None -%}
{%- set cmp_mode = url_param('cmp', default='Previous month') -%}

-- Superset treats to_dttm as EXCLUSIVE (auto-WHERE uses `<`). We translate to
-- inclusive curr_end (= to_dttm - 1 day) for use in BETWEEN clauses, so the
-- period labels match what the user picked.
WITH bounds AS (
  SELECT
    {% if curr_start_str %}DATE('{{ curr_start_str }}'){% else %}DATE_TRUNC(CURRENT_DATE('Asia/Jakarta'), MONTH){% endif %} AS curr_start,
    {% if curr_end_str %}DATE_SUB(DATE('{{ curr_end_str }}'), INTERVAL 1 DAY){% else %}CURRENT_DATE('Asia/Jakarta'){% endif %} AS curr_end,
    '{{ cmp_mode }}' AS cmp_mode
),
windows AS (
  SELECT
    curr_start, curr_end, cmp_mode,
    IF(cmp_mode = 'Previous period',
       DATE_SUB(curr_start, INTERVAL DATE_DIFF(curr_end, curr_start, DAY) + 1 DAY),
       DATE_SUB(curr_start, INTERVAL 1 MONTH)) AS prior_start,
    IF(cmp_mode = 'Previous period',
       DATE_SUB(curr_start, INTERVAL 1 DAY),
       DATE_SUB(curr_end, INTERVAL 1 MONTH)) AS prior_end
  FROM bounds
),
cases AS (
  SELECT
    case_created_date,
    order_id,
    order_detail_id,
    itinerary_id,
    property_hash_id,
    property_native_id,
    property_name,
    property_type_name,
    property_tier_name,
    property_pic_email_address,
    commercial_area_name,
    property_chain_name,
    case_number,
    case_category_code,
    cs_root_cause_name,
    action_taken_to_customer_name,
    supplier_type_name,
    cs_customer_type_name
  FROM `prod-datarangers.data_mart.accommodation_failed_check_in_case`
),
itin_checkin AS (
  SELECT
    f.order_id,
    MIN(d.check_in_local_date) AS check_in_date
  FROM `prod-datarangers.data_warehouse.fact_accommodation_itinerary` f,
       UNNEST(f.itinerary_detail_list) d
  WHERE DATE(f.created_timestamp) >= DATE_SUB(CURRENT_DATE(), INTERVAL 24 MONTH)
    AND f.order_id IN (SELECT DISTINCT order_id FROM cases)
  GROUP BY f.order_id
)
SELECT
  c.case_created_date,
  c.order_id,
  c.order_detail_id,
  c.itinerary_id,
  c.property_hash_id,
  c.property_native_id,
  c.property_name,
  c.property_type_name,
  c.property_tier_name,
  c.property_pic_email_address,
  c.commercial_area_name,
  c.property_chain_name,
  c.case_number,
  c.case_category_code,
  COALESCE(c.cs_root_cause_name, '(Unknown / not tagged)') AS cs_root_cause_name,
  COALESCE(c.action_taken_to_customer_name, '(Unknown / not recorded)') AS action_taken_to_customer_name,
  c.supplier_type_name,
  c.cs_customer_type_name,
  i.check_in_date,
  CASE
    WHEN LOWER(c.supplier_type_name) LIKE 'agoda%' THEN 'agoda'
    WHEN LOWER(c.supplier_type_name) LIKE 'travelgate%' THEN 'travelgate'
    ELSE LOWER(c.supplier_type_name)
  END AS supplier_normalized,
  CASE
    WHEN LOWER(c.property_tier_name) = 'preferred partner plus' THEN 1
    WHEN LOWER(c.property_tier_name) = 'preferred partner' THEN 2
    ELSE 3
  END AS tier_rank,
  CASE
    WHEN i.check_in_date IS NULL THEN 'Unknown'
    WHEN c.case_created_date < i.check_in_date THEN 'Before check-in'
    WHEN c.case_created_date = i.check_in_date THEN 'On check-in day'
    ELSE 'After check-in'
  END AS case_timing_vs_checkin,
  DATE_DIFF(i.check_in_date, c.case_created_date, DAY) AS days_case_to_checkin,
  CASE
    WHEN i.check_in_date IS NULL THEN '9. (Unknown)'
    WHEN DATE_DIFF(i.check_in_date, c.case_created_date, DAY) > 14 THEN '1. >14d before'
    WHEN DATE_DIFF(i.check_in_date, c.case_created_date, DAY) > 7 THEN '2. 8-14d before'
    WHEN DATE_DIFF(i.check_in_date, c.case_created_date, DAY) > 0 THEN '3. 1-7d before'
    WHEN DATE_DIFF(i.check_in_date, c.case_created_date, DAY) = 0 THEN '4. Day of check-in'
    WHEN DATE_DIFF(i.check_in_date, c.case_created_date, DAY) >= -7 THEN '5. 1-7d after'
    WHEN DATE_DIFF(i.check_in_date, c.case_created_date, DAY) >= -30 THEN '6. 8-30d after'
    ELSE '7. >30d after'
  END AS days_to_checkin_bucket,
  CASE WHEN c.cs_root_cause_name IS NULL OR c.cs_root_cause_name = ''
       THEN 'Missing' ELSE 'Filled' END AS root_cause_tag_status,
  -- report_date = curr_start (NOT curr_end) so Superset's auto-WHERE `report_date >=
  -- from_dttm AND < to_dttm` always passes: curr_start = from_dttm (inclusive lower).
  w.curr_start AS report_date,
  w.cmp_mode,
  CASE
    WHEN c.case_created_date BETWEEN w.curr_start AND w.curr_end THEN 'curr'
    WHEN c.case_created_date BETWEEN w.prior_start AND w.prior_end THEN 'prior'
  END AS period
FROM cases c
LEFT JOIN itin_checkin i USING(order_id)
CROSS JOIN windows w
""".strip()

    ds = SqlaTable(
        database=bq,
        table_name=DATASET_NAME,
        sql=sql,
        is_sqllab_view=False,
        # main_dttm_col stays `case_created_date` so the Diagnostics dashboard's filter
        # (targets=[{}], i.e. fall back to main_dttm_col) keeps working. The Scorecard
        # filter targets `report_date` explicitly — see scorecard_filters below.
        main_dttm_col="case_created_date",
        cache_timeout=60 * 60 * 24 * 30,  # 30 days — dashboard is read monthly; use UI "Refresh dashboard" to force-bust
    )

    ds.columns = [
        TableColumn(column_name="case_created_date", type="DATE", is_dttm=True,
                    groupby=True, filterable=True),
        TableColumn(column_name="check_in_date", type="DATE", is_dttm=False,
                    groupby=True, filterable=True),
        TableColumn(column_name="order_id", type="STRING", groupby=True, filterable=True),
        TableColumn(column_name="order_detail_id", type="STRING", groupby=True, filterable=True),
        TableColumn(column_name="itinerary_id", type="STRING", groupby=True, filterable=True),
        TableColumn(column_name="property_hash_id", type="STRING", groupby=True, filterable=True),
        TableColumn(column_name="property_native_id", type="STRING", groupby=True, filterable=True),
        TableColumn(column_name="property_name", type="STRING", groupby=True, filterable=True),
        TableColumn(column_name="property_type_name", type="STRING", groupby=True, filterable=True),
        TableColumn(column_name="property_tier_name", type="STRING", groupby=True, filterable=True),
        TableColumn(column_name="property_pic_email_address", type="STRING", groupby=True, filterable=True),
        TableColumn(column_name="commercial_area_name", type="STRING", groupby=True, filterable=True),
        TableColumn(column_name="property_chain_name", type="STRING", groupby=True, filterable=True),
        TableColumn(column_name="case_number", type="STRING", groupby=True, filterable=True),
        TableColumn(column_name="case_category_code", type="STRING", groupby=True, filterable=True),
        TableColumn(column_name="cs_root_cause_name", type="STRING", groupby=True, filterable=True),
        TableColumn(column_name="action_taken_to_customer_name", type="STRING", groupby=True, filterable=True),
        TableColumn(column_name="supplier_type_name", type="STRING", groupby=True, filterable=True),
        TableColumn(column_name="supplier_normalized", type="STRING", groupby=True, filterable=True),
        TableColumn(column_name="cs_customer_type_name", type="STRING", groupby=True, filterable=True),
        TableColumn(column_name="tier_rank", type="INTEGER", groupby=True, filterable=True),
        TableColumn(column_name="case_timing_vs_checkin", type="STRING", groupby=True, filterable=True),
        TableColumn(column_name="days_case_to_checkin", type="INTEGER", groupby=False, filterable=True),
        TableColumn(column_name="days_to_checkin_bucket", type="STRING", groupby=True, filterable=True),
        TableColumn(column_name="root_cause_tag_status", type="STRING", groupby=True, filterable=True),
        # Scorecard window-flex columns (see dataset SQL header):
        TableColumn(column_name="report_date", type="DATE", is_dttm=True, groupby=False, filterable=True),
        TableColumn(column_name="period", type="STRING", groupby=True, filterable=True),
        TableColumn(column_name="cmp_mode", type="STRING", groupby=False, filterable=False),
    ]

    ds.metrics = [
        # `count` is the default metric Superset's native filter UI fires when
        # introspecting the time column — must exist on the dataset or you get
        # "Metric 'count' does not exist" when interacting with the Time period filter.
        SqlMetric(
            metric_name="count",
            verbose_name="COUNT(*)",
            expression="COUNT(*)",
        ),
        SqlMetric(
            metric_name="case_count",
            verbose_name="# Cases",
            expression="COUNT(*)",
        ),
        SqlMetric(
            metric_name="distinct_property_count",
            verbose_name="# Distinct Properties",
            expression="COUNT(DISTINCT property_hash_id)",
        ),
        SqlMetric(
            metric_name="distinct_order_count",
            verbose_name="# Distinct Orders",
            expression="COUNT(DISTINCT order_id)",
        ),
        SqlMetric(
            metric_name="preferred_partner_case_pct",
            verbose_name="% Cases on Preferred Partners",
            d3format=".2%",
            expression=(
                "SAFE_DIVIDE("
                "  COUNTIF(LOWER(property_tier_name) LIKE 'preferred%'),"
                "  COUNT(*)"
                ")"
            ),
        ),
        SqlMetric(
            metric_name="root_cause_filled_pct",
            verbose_name="% Cases with Root Cause Tagged",
            d3format=".2%",
            expression=(
                "SAFE_DIVIDE("
                "  COUNTIF(cs_root_cause_name <> '(Unknown / not tagged)'),"
                "  COUNT(*)"
                ")"
            ),
        ),
        SqlMetric(
            metric_name="last_case_date",
            verbose_name="Last Case Date",
            expression="MAX(case_created_date)",
        ),
    ]
    db.session.add(ds)
    db.session.flush()
    print(f"created dataset id={ds.id}")

    # ---------------- Second dataset: daily failure rate (booking-date denominator) ----------------
    # Carries 4 dimension columns so rate charts respond to customer/tier/area/property-type filters.
    # Both numerator and denominator are aggregated by the same dim keys so SUM/SUM rate is correct.
    # Cost: ~1.31 GB on cache miss (cached 30 days via Redis).
    # Same Jinja-templated window-flex columns as the cases dataset — see header on `sql` above.
    rate_sql = """
{%- set curr_start_str = from_dttm[:10] if from_dttm else None -%}
{%- set curr_end_str = to_dttm[:10] if to_dttm else None -%}
{%- set cmp_mode = url_param('cmp', default='Previous month') -%}

-- Superset treats to_dttm as EXCLUSIVE (auto-WHERE uses `<`). We translate to
-- inclusive curr_end (= to_dttm - 1 day) for use in BETWEEN clauses, so the
-- period labels match what the user picked.
WITH bounds AS (
  SELECT
    {% if curr_start_str %}DATE('{{ curr_start_str }}'){% else %}DATE_TRUNC(CURRENT_DATE('Asia/Jakarta'), MONTH){% endif %} AS curr_start,
    {% if curr_end_str %}DATE_SUB(DATE('{{ curr_end_str }}'), INTERVAL 1 DAY){% else %}CURRENT_DATE('Asia/Jakarta'){% endif %} AS curr_end,
    '{{ cmp_mode }}' AS cmp_mode
),
windows AS (
  SELECT
    curr_start, curr_end, cmp_mode,
    IF(cmp_mode = 'Previous period',
       DATE_SUB(curr_start, INTERVAL DATE_DIFF(curr_end, curr_start, DAY) + 1 DAY),
       DATE_SUB(curr_start, INTERVAL 1 MONTH)) AS prior_start,
    IF(cmp_mode = 'Previous period',
       DATE_SUB(curr_start, INTERVAL 1 DAY),
       DATE_SUB(curr_end, INTERVAL 1 MONTH)) AS prior_end
  FROM bounds
),
-- IMPORTANT: cases must be aligned to booking-date via `fact_accommodation_order_detail`,
-- NOT via `fact_accommodation_itinerary`. The itinerary fact only contains tiket-native
-- bookings (verified May 2026: 100% match for tiket, 0% for agoda/expedia/travelgate/etc.).
-- order_detail fact covers ALL suppliers at 100% match. We use order_created_timestamp
-- as the booking-date proxy; it tracks orders_summary.payment_jakarta_date to within a
-- day for the overwhelming majority of orders (create+pay typically same-day).
-- Cost: ~5-10 GB scan with partition prune to 24 months, column-projected to 2 cols.
order_id_to_date AS (
  SELECT order_id, MIN(DATE(order_created_timestamp, 'Asia/Jakarta')) AS booking_date
  FROM `prod-datarangers.data_warehouse.fact_accommodation_order_detail`
  WHERE DATE(order_created_timestamp) >= DATE_SUB(CURRENT_DATE(), INTERVAL 24 MONTH)
  GROUP BY order_id
),
cases_agg AS (
  SELECT
    o.booking_date,
    c.cs_customer_type_name,
    c.property_type_name,
    c.commercial_area_name,
    c.property_tier_name,
    -- Same normalization as cases dataset (agoda%, travelgate% folded; rest lowercased)
    CASE
      WHEN LOWER(c.supplier_type_name) LIKE 'agoda%' THEN 'agoda'
      WHEN LOWER(c.supplier_type_name) LIKE 'travelgate%' THEN 'travelgate'
      ELSE LOWER(c.supplier_type_name)
    END AS supplier_normalized,
    COUNT(DISTINCT c.order_detail_id) AS failed_details
  FROM `prod-datarangers.data_mart.accommodation_failed_check_in_case` c
  JOIN order_id_to_date o USING(order_id)
  GROUP BY 1, 2, 3, 4, 5, 6
),
orders_agg AS (
  SELECT
    payment_jakarta_date AS booking_date,
    -- Roll up B2B Online API / Non-API / Corporate to 'B2B' to match cases vocabulary
    CASE WHEN customer_type_name = 'B2C' THEN 'B2C' ELSE 'B2B' END AS cs_customer_type_name,
    property_type_name,
    commercial_area_name,
    -- Tier mapping verified via property_hash_id join (95% match on dominant pattern):
    -- pp_flag=True + tier='1' = preferred partner; tier='2' = preferred partner plus
    CASE
      WHEN preferred_partner_status_flag IS TRUE AND preferred_partner_tier_number = '1' THEN 'preferred partner'
      WHEN preferred_partner_status_flag IS TRUE AND preferred_partner_tier_number = '2' THEN 'preferred partner plus'
      ELSE 'Non Preferred Partner'
    END AS property_tier_name,
    -- orders.ext_source_name == cases.supplier_type_name (verified: same value set).
    -- Apply identical normalization so cases.supplier_normalized = orders.supplier_normalized.
    CASE
      WHEN LOWER(ext_source_name) LIKE 'agoda%' THEN 'agoda'
      WHEN LOWER(ext_source_name) LIKE 'travelgate%' THEN 'travelgate'
      ELSE LOWER(ext_source_name)
    END AS supplier_normalized,
    SUM(order_detail_count) AS total_details
  FROM `prod-datarangers.data_mart.accommodation_order_summary_daily`
  WHERE payment_jakarta_date >= DATE_SUB(CURRENT_DATE(), INTERVAL 24 MONTH)
  GROUP BY 1, 2, 3, 4, 5, 6
)
SELECT
  COALESCE(o.booking_date, c.booking_date) AS booking_date,
  COALESCE(o.cs_customer_type_name, c.cs_customer_type_name) AS cs_customer_type_name,
  COALESCE(o.property_type_name, c.property_type_name) AS property_type_name,
  COALESCE(o.commercial_area_name, c.commercial_area_name) AS commercial_area_name,
  COALESCE(o.property_tier_name, c.property_tier_name) AS property_tier_name,
  COALESCE(o.supplier_normalized, c.supplier_normalized) AS supplier_normalized,
  COALESCE(c.failed_details, 0) AS failed_details,
  COALESCE(o.total_details, 0) AS total_details,
  SAFE_DIVIDE(c.failed_details, o.total_details) AS failure_rate_per_order,
  -- report_date = curr_start (NOT curr_end) so Superset's auto-WHERE `report_date >=
  -- from_dttm AND < to_dttm` always passes: curr_start = from_dttm (inclusive lower).
  w.curr_start AS report_date,
  w.cmp_mode,
  CASE
    WHEN COALESCE(o.booking_date, c.booking_date) BETWEEN w.curr_start AND w.curr_end THEN 'curr'
    WHEN COALESCE(o.booking_date, c.booking_date) BETWEEN w.prior_start AND w.prior_end THEN 'prior'
  END AS period
FROM orders_agg o
FULL OUTER JOIN cases_agg c
  USING(booking_date, cs_customer_type_name, property_type_name, commercial_area_name, property_tier_name, supplier_normalized)
CROSS JOIN windows w
""".strip()

    rate_ds = SqlaTable(
        database=bq,
        table_name=RATE_DATASET_NAME,
        sql=rate_sql,
        is_sqllab_view=False,
        main_dttm_col="booking_date",
        cache_timeout=60 * 60 * 24 * 30,  # 30 days — dashboard is read monthly; use UI "Refresh dashboard" to force-bust
    )
    rate_ds.columns = [
        TableColumn(column_name="booking_date", type="DATE", is_dttm=True, groupby=True, filterable=True),
        TableColumn(column_name="cs_customer_type_name", type="STRING", groupby=True, filterable=True),
        TableColumn(column_name="property_type_name", type="STRING", groupby=True, filterable=True),
        TableColumn(column_name="commercial_area_name", type="STRING", groupby=True, filterable=True),
        TableColumn(column_name="property_tier_name", type="STRING", groupby=True, filterable=True),
        TableColumn(
            column_name="tier_group",
            type="STRING",
            expression="CASE WHEN LOWER(property_tier_name) LIKE 'preferred%' THEN 'Preferred (incl. Plus)' ELSE 'Non Preferred' END",
            groupby=True, filterable=True,
        ),
        TableColumn(column_name="supplier_normalized", type="STRING", groupby=True, filterable=True),
        TableColumn(
            column_name="supplier_group",
            type="STRING",
            # Binary split for hotelier follow-up triage: tiket-native (we own the supplier
            # relationship) vs 3rd-party (we don't — escalate via channel/aggregator).
            expression="CASE WHEN supplier_normalized = 'tiket' THEN 'Native (tiket)' ELSE '3rd-party' END",
            groupby=True, filterable=True,
        ),
        TableColumn(column_name="failed_details", type="INTEGER", groupby=False, filterable=True),
        TableColumn(column_name="total_details", type="INTEGER", groupby=False, filterable=True),
        TableColumn(column_name="failure_rate_per_order", type="FLOAT", groupby=False, filterable=True),
        # Scorecard window-flex columns (see dataset SQL header on cases dataset):
        TableColumn(column_name="report_date", type="DATE", is_dttm=True, groupby=False, filterable=True),
        TableColumn(column_name="period", type="STRING", groupby=True, filterable=True),
        TableColumn(column_name="cmp_mode", type="STRING", groupby=False, filterable=False),
    ]
    rate_ds.metrics = [
        # See cases dataset: required by native filter introspection.
        SqlMetric(
            metric_name="count",
            verbose_name="COUNT(*)",
            expression="COUNT(*)",
        ),
        SqlMetric(
            metric_name="weighted_failure_rate",
            verbose_name="Failure Rate (weighted)",
            d3format=".2%",
            expression="SAFE_DIVIDE(SUM(failed_details), SUM(total_details))",
        ),
        SqlMetric(
            metric_name="total_bookings",
            verbose_name="Total Bookings",
            expression="SUM(total_details)",
        ),
        SqlMetric(
            metric_name="total_failed_in_period",
            verbose_name="Total Failed (matched to bookings)",
            expression="SUM(failed_details)",
        ),
        SqlMetric(
            metric_name="daily_failure_rate",
            verbose_name="Daily Failure Rate",
            d3format=".2%",
            expression="SAFE_DIVIDE(SUM(failed_details), SUM(total_details))",
        ),
    ]
    db.session.add(rate_ds)
    db.session.flush()
    print(f"created rate dataset id={rate_ds.id}")

    base = {
        "datasource": f"{ds.id}__table",
        "granularity_sqla": "case_created_date",
        "color_scheme": "supersetColors",
    }
    rate_base = {
        "datasource": f"{rate_ds.id}__table",
        "granularity_sqla": "booking_date",
        "color_scheme": "supersetColors",
    }

    # Default time range: this month (start of current month → end of today, dynamic).
    # `DATEADD(...,1,day)` gives tomorrow midnight as the exclusive upper bound, so
    # today's data IS included (Superset's time-range parser treats the until value as
    # exclusive). Used as the Scorecard's Time-period filter default and the Diagnostics
    # dashboard's Time period (case created) filter default.
    THIS_MONTH = "DATETRUNC(DATETIME(\"today\"), month) : DATEADD(DATETIME(\"today\"), 1, day)"
    LAST_90_DAYS = "Last 90 days"

    # Tiket.com brand colors (approx — user can correct):
    # primary blue ~ #0064D2, accent yellow ~ #FFB800
    SEGMENT_COLORS = {"B2C": "#0064D2", "B2B": "#FFB800"}
    # Conditional formatting for the Δ% column: green when value < 0 (decrease),
    # red when value > 0 (increase). Applied uniformly to all 5 KPI tiles per
    # user preference, even though for Bookings a decrease isn't strictly "good".
    DELTA_COL = "Δ% vs prior"
    DELTA_CF = [
        {
            "operator": "<",
            "targetValue": 0,
            "colorScheme": "#5AC189",
            "column": DELTA_COL,
        },
        {
            "operator": ">",
            "targetValue": 0,
            "colorScheme": "#E04355",
            "column": DELTA_COL,
        },
    ]
    KPI_TABLE_DEFAULTS = {
        "query_mode": "aggregate",
        "groupby": ["cs_customer_type_name"],
        "row_limit": 10,
        "order_desc": True,
        "include_search": False,
        "show_cell_bars": False,
        "page_length": 0,
        "color_pn": False,
        "label_colors": SEGMENT_COLORS,
        "conditional_formatting": DELTA_CF,
    }

    # Adhoc metric expressions for the KPI tiles. Each tile's dataset SQL emits a
    # `period` column ∈ {'curr', 'prior', NULL} computed from the user-selected window
    # (native Time-range filter on report_date → from_dttm/to_dttm → bounds CTE) and
    # the user-selected comparison mode (URL ?cmp=Previous+month|Previous+period).
    # Tiles slice on `period` rather than baking date predicates into the SQL.

    def adhoc_sql(label: str, expr: str, option_name: str, fmt: str = None) -> dict:
        m = {
            "expressionType": "SQL",
            "sqlExpression": expr,
            "column": None,
            "aggregate": None,
            "hasCustomLabel": True,
            "label": label,
            "optionName": option_name,
        }
        if fmt:
            m["d3format"] = fmt
        return m

    rate_this = (
        "SAFE_DIVIDE("
        " SUM(IF(period='curr', failed_details, 0)),"
        " NULLIF(SUM(IF(period='curr', total_details, 0)), 0)"
        ")"
    )
    rate_prior_expr = (
        "SAFE_DIVIDE("
        " SUM(IF(period='prior', failed_details, 0)),"
        " NULLIF(SUM(IF(period='prior', total_details, 0)), 0)"
        ")"
    )
    rate_pct_change = (
        f"SAFE_DIVIDE({rate_this} - {rate_prior_expr}, NULLIF({rate_prior_expr}, 0))"
    )

    bookings_this = "SUM(IF(period='curr', total_details, 0))"
    bookings_prior = "SUM(IF(period='prior', total_details, 0))"
    bookings_pct_change = (
        f"SAFE_DIVIDE({bookings_this} - {bookings_prior}, NULLIF({bookings_prior}, 0))"
    )

    cases_this = "COUNTIF(period='curr')"
    cases_prior_expr = "COUNTIF(period='prior')"
    cases_pct_change = (
        f"SAFE_DIVIDE({cases_this} - {cases_prior_expr}, NULLIF({cases_prior_expr}, 0))"
    )

    props_this = "COUNT(DISTINCT IF(period='curr', property_hash_id, NULL))"
    props_prior = "COUNT(DISTINCT IF(period='prior', property_hash_id, NULL))"
    props_pct_change = (
        f"SAFE_DIVIDE({props_this} - {props_prior}, NULLIF({props_prior}, 0))"
    )

    # Scorecard charts: KPI tiles + trend + root-cause-bar. All in scope of the native
    # Time-range filter on report_date (sentinel = always matches). Tiles slice on
    # `period` for current vs prior comparison. Trend/bar additionally filter to
    # period='curr' so they show only the selected window's daily data.
    SCORECARD_TIME_OVERRIDE = {
        "time_range": "No filter",  # native filter on report_date drives the window
        "granularity_sqla": "report_date",
    }
    chart_specs = [
        {
            "name": "FCI - Failure Rate This Period",
            "viz_type": "table",
            "dataset": "rate",
            "params": {
                **KPI_TABLE_DEFAULTS,
                **SCORECARD_TIME_OVERRIDE,
                "metrics": [
                    adhoc_sql("Failure Rate", rate_this, "fci_rate_this", ".2%"),
                    adhoc_sql(DELTA_COL, rate_pct_change, "fci_rate_pct_change", ".2%"),
                ],
                "timeseries_limit_metric": adhoc_sql("Failure Rate", rate_this, "fci_rate_this_srt", ".2%"),
                "column_config": {
                    "Failure Rate": {"d3NumberFormat": ".2%"},
                    DELTA_COL: {"d3NumberFormat": ".2%"},
                },
                "subheader": "B2C vs B2B failure rate (failed details / total bookings) over the selected window. Δ% column compares against the prior window (toggle via Comparison mode link in the header).",
            },
        },
        {
            "name": "FCI - Total Bookings This Period",
            "viz_type": "table",
            "dataset": "rate",
            "params": {
                **KPI_TABLE_DEFAULTS,
                **SCORECARD_TIME_OVERRIDE,
                "metrics": [
                    adhoc_sql("Total Bookings", bookings_this, "fci_bookings_this", "SMART_NUMBER"),
                    adhoc_sql(DELTA_COL, bookings_pct_change, "fci_bookings_pct_change", ".2%"),
                ],
                "timeseries_limit_metric": adhoc_sql("Total Bookings", bookings_this, "fci_bookings_this_srt", "SMART_NUMBER"),
                "column_config": {
                    "Total Bookings": {"d3NumberFormat": "SMART_NUMBER"},
                    DELTA_COL: {"d3NumberFormat": ".2%"},
                },
                "subheader": "B2C vs B2B booking volume — denominator context for the rate. Δ% column compares vs the prior window.",
            },
        },
        {
            # Fixed 90-day window — excluded from the Scorecard's Time-period filter
            # below so it always shows recency context regardless of the KPI tiles' window.
            #
            # rich_tooltip=False: the default rich tooltip (multi-series view) adds a
            # "Total" row and a share-of-total % column that are MATHEMATICALLY MEANINGLESS
            # for rate metrics — summing two rates doesn't give the overall rate (volume-
            # weighting matters). Single-series tooltip avoids the misleading numbers.
            # Hover near each line to see that segment's rate. Superset 4.1.1 has no
            # finer-grained showTooltipTotal control — added in 5.x.
            "name": "FCI - Daily Failure Rate Trend (90d)",
            "viz_type": "echarts_timeseries_line",
            "dataset": "rate",
            "params": {
                "time_range": LAST_90_DAYS,
                "x_axis": "booking_date",
                "time_grain_sqla": "P1D",
                "metrics": ["daily_failure_rate"],
                "groupby": ["cs_customer_type_name"],
                "row_limit": 10000,
                "show_legend": True,
                "y_axis_format": ".2%",
                "x_axis_title": "Booking date",
                "y_axis_title": "Failure rate",
                "rich_tooltip": False,
                "label_colors": SEGMENT_COLORS,
                "subheader": "B2C vs B2B daily failure rate over the last 90 days (fixed). Diverging lines = segment-specific issue (supplier mix shift, channel regression). Hover near each line to see that segment's rate.",
            },
        },
        {
            "name": "FCI - Cases This Period",
            "viz_type": "table",
            "params": {
                **KPI_TABLE_DEFAULTS,
                **SCORECARD_TIME_OVERRIDE,
                "metrics": [
                    adhoc_sql("# Cases", cases_this, "fci_cases_this", "SMART_NUMBER"),
                    adhoc_sql(DELTA_COL, cases_pct_change, "fci_cases_pct_change", ".2%"),
                ],
                "timeseries_limit_metric": adhoc_sql("# Cases", cases_this, "fci_cases_this_srt", "SMART_NUMBER"),
                "column_config": {
                    "# Cases": {"d3NumberFormat": "SMART_NUMBER"},
                    DELTA_COL: {"d3NumberFormat": ".2%"},
                },
                "subheader": "Absolute case count in the selected window, B2C vs B2B (case-created date basis). Δ% vs prior window. Compare with rate row above — high count + low rate = high-volume segment.",
            },
        },
        {
            "name": "FCI - Cases Prior Period",
            "viz_type": "table",
            "params": {
                **KPI_TABLE_DEFAULTS,
                **SCORECARD_TIME_OVERRIDE,
                "metrics": [
                    adhoc_sql("# Cases (Prior)", cases_prior_expr, "fci_cases_prior", "SMART_NUMBER"),
                ],
                "timeseries_limit_metric": adhoc_sql("# Cases (Prior)", cases_prior_expr, "fci_cases_prior_srt", "SMART_NUMBER"),
                "column_config": {
                    "# Cases (Prior)": {"d3NumberFormat": "SMART_NUMBER"},
                },
                "conditional_formatting": [],  # no Δ% on this card
                "subheader": "Prior-window case count for the active comparison mode (header toggle: Previous month vs Previous period). Stable baseline; the Δ% in 'Cases This Period' is computed against this.",
            },
        },
        {
            "name": "FCI - Distinct Properties Affected",
            "viz_type": "table",
            "params": {
                **KPI_TABLE_DEFAULTS,
                **SCORECARD_TIME_OVERRIDE,
                "metrics": [
                    adhoc_sql("# Properties", props_this, "fci_props_this", "SMART_NUMBER"),
                    adhoc_sql(DELTA_COL, props_pct_change, "fci_props_pct_change", ".2%"),
                ],
                "timeseries_limit_metric": adhoc_sql("# Properties", props_this, "fci_props_this_srt", "SMART_NUMBER"),
                "column_config": {
                    "# Properties": {"d3NumberFormat": "SMART_NUMBER"},
                    DELTA_COL: {"d3NumberFormat": ".2%"},
                },
                "subheader": "Distinct properties with at least one failed check-in in the selected window, per segment. Δ% vs prior window. If a single property fails for both B2C and B2B guests, it's counted in both rows.",
            },
        },
        {
            "name": "FCI - Failure Rate by Tier",
            "viz_type": "table",
            "dataset": "rate",
            "params": {
                **KPI_TABLE_DEFAULTS,
                **SCORECARD_TIME_OVERRIDE,
                "groupby": ["tier_group"],
                "metrics": [
                    adhoc_sql("Failure Rate", rate_this, "fci_tier_rate_this", ".2%"),
                    adhoc_sql(DELTA_COL, rate_pct_change, "fci_tier_rate_pct_change", ".2%"),
                ],
                "timeseries_limit_metric": adhoc_sql("Failure Rate", rate_this, "fci_tier_rate_this_srt", ".2%"),
                "column_config": {
                    "Failure Rate": {"d3NumberFormat": ".2%"},
                    DELTA_COL: {"d3NumberFormat": ".2%"},
                },
                "subheader": "Per-booking failure rate over the selected window, Preferred Partners vs Non-Preferred. Δ% vs prior. PP consistently runs 25-70% HIGHER than Non-PP across all recency windows — counter to brand promise. Worth investigating PP onboarding/SLA criteria.",
            },
        },
        {
            # Fixed 90-day window — excluded from the Scorecard's Time-period filter below.
            "name": "FCI - Daily Cases by Root Cause (90d)",
            "viz_type": "echarts_timeseries_bar",
            "params": {
                "time_range": LAST_90_DAYS,
                "x_axis": "case_created_date",
                "time_grain_sqla": "P1D",
                "metrics": ["case_count"],
                "groupby": ["cs_root_cause_name"],
                "row_limit": 10000,
                "show_legend": True,
                "stack": "Stack",
                "y_axis_format": "SMART_NUMBER",
                "x_axis_title": "Case created date",
                "y_axis_title": "Cases",
                "rich_tooltip": True,
                "subheader": "Daily cases by root cause over the last 90 days (fixed). Look for spikes around peak travel windows (Lebaran, NYE, long weekends). Sustained step-changes = supplier or system regression.",
            },
        },
        {
            "name": "FCI - Root Cause Pareto",
            "viz_type": "dist_bar",
            "params": {
                "time_range": THIS_MONTH,
                "metrics": ["case_count"],
                "groupby": ["cs_root_cause_name"],
                "row_limit": 15,
                "order_desc": True,
                "show_legend": False,
                "y_axis_format": "SMART_NUMBER",
                "x_axis_label": "Root cause",
                "y_axis_label": "# Cases",
                "subheader": "Overbooking dominates identified causes (~97%). The '(Unknown / not tagged)' bar is the data-quality story — push CS to tag.",
            },
        },
        {
            "name": "FCI - Action Taken Mix",
            "viz_type": "pie",
            "params": {
                "time_range": THIS_MONTH,
                "metric": "case_count",
                "groupby": ["action_taken_to_customer_name"],
                "row_limit": 10,
                "show_legend": True,
                "label_type": "key_percent",
                "subheader": "Refund-only = lost guest. Track Relocation/Upgrade share as the inverse health metric — higher is better.",
            },
        },
        {
            # Switched May 2026 from absolute case count → failure RATE (failed details
            # / total bookings) per supplier. Rate is the actionable metric for hotelier
            # follow-up: high count alone reflects supplier volume, not supplier health.
            "name": "FCI - Failure Rate by Supplier",
            "viz_type": "dist_bar",
            "dataset": "rate",
            "params": {
                "time_range": THIS_MONTH,
                "metrics": ["weighted_failure_rate"],
                "groupby": ["supplier_normalized"],
                "row_limit": 20,
                "order_desc": True,
                "timeseries_limit_metric": "total_failed_in_period",  # sort by absolute volume, not noisy rate
                "show_legend": False,
                "y_axis_format": ".2%",
                "x_axis_label": "Supplier (normalized)",
                "y_axis_label": "Failure rate",
                "subheader": "Per-booking failure rate by supplier (failed details / total bookings). Sorted by absolute volume so the most-impactful suppliers appear first — read the BAR HEIGHT to triage which suppliers need hotelier follow-up. Agoda / travelgate variants are merged.",
            },
        },
        {
            # Companion chart: binary split for hotelier-follow-up triage. Tiket-native
            # = we own the supplier relationship and can call hoteliers directly. 3rd-party
            # = aggregator/channel-manager inventory — escalate via the channel.
            "name": "FCI - Failure Rate: Native vs 3rd-party",
            "viz_type": "dist_bar",
            "dataset": "rate",
            "params": {
                "time_range": THIS_MONTH,
                "metrics": ["weighted_failure_rate"],
                "groupby": ["supplier_group"],
                "row_limit": 5,
                "order_desc": True,
                "timeseries_limit_metric": "total_failed_in_period",
                "show_legend": False,
                "y_axis_format": ".2%",
                "x_axis_label": "Supplier group",
                "y_axis_label": "Failure rate",
                "subheader": "Two-group view for follow-up triage. Native (tiket) failures: contact hoteliers directly. 3rd-party failures: escalate via the aggregator/channel manager. Compare the bar heights — a divergence flags whether the problem is supply-side or channel-side.",
            },
        },
        {
            "name": "FCI - Property Type x Customer Type",
            "viz_type": "dist_bar",
            "params": {
                "time_range": THIS_MONTH,
                "metrics": ["case_count"],
                "groupby": ["property_type_name"],
                "columns": ["cs_customer_type_name"],
                "row_limit": 10,
                "order_desc": True,
                "show_legend": True,
                "y_axis_format": "SMART_NUMBER",
                "x_axis_label": "Property type",
                "y_axis_label": "# Cases",
                "subheader": "B2B is ~39% of pain — agent relationships at stake. NHA failures lean host-responsiveness; Hotel failures lean overbooking/systems.",
            },
        },
        {
            "name": "FCI - Case Timing vs Check-in",
            "viz_type": "pie",
            "params": {
                "time_range": THIS_MONTH,
                "metric": "case_count",
                "groupby": ["case_timing_vs_checkin"],
                "row_limit": 10,
                "show_legend": True,
                "label_type": "key_percent",
                "subheader": "DOMINANT pattern: 'After check-in' (~70%) = guest filed complaint AFTER the disrupted check-in. 'On check-in day' = real-time turn-away (worst CX). 'Before' = supplier notified us pre-arrival (best-case for prevention). 'Unknown' = older bookings outside 24mo lookup window.",
            },
        },
        {
            "name": "FCI - Days From Case to Check-in (Histogram)",
            "viz_type": "dist_bar",
            "params": {
                "time_range": THIS_MONTH,
                "metrics": ["case_count"],
                "groupby": ["days_to_checkin_bucket"],
                "row_limit": 20,
                "order_desc": False,
                "show_legend": False,
                "y_axis_format": "SMART_NUMBER",
                "x_axis_label": "Days from case to check-in (left=ahead, right=after)",
                "y_axis_label": "# Cases",
                "sort_by_metric": False,
                "subheader": "Reads left-to-right chronologically. The '1-7d after' bar is THE dominant bucket — this is the typical 'turned away → complained when home' pattern. Bars on the LEFT (case before check-in) are higher-leverage: each is a chance for proactive intervention. '>14d before' = supplier cancelled with advance notice — easiest to relocate.",
            },
        },
        {
            "name": "FCI - Top Preferred-Partner Property Offenders",
            "viz_type": "table",
            "params": {
                "time_range": THIS_MONTH,
                "query_mode": "aggregate",
                "metrics": ["case_count", "last_case_date"],
                "groupby": [
                    "property_name",
                    "property_tier_name",
                    "property_chain_name",
                    "commercial_area_name",
                    "property_pic_email_address",
                ],
                "row_limit": 25,
                "order_desc": True,
                "timeseries_limit_metric": "case_count",
                "include_search": True,
                "adhoc_filters": [
                    {
                        "expressionType": "SQL",
                        "sqlExpression": "LOWER(property_tier_name) LIKE 'preferred%'",
                        "clause": "WHERE",
                        "filterOptionName": "preferred_only_filter",
                    },
                ],
                "subheader": "BRAND-RISK PRIORITY LIST. These are partners we vouch for. Each row = a market-manager call. Use the PIC email column directly.",
            },
        },
        {
            "name": "FCI - Top Non-Preferred Property Offenders",
            "viz_type": "table",
            "params": {
                "time_range": THIS_MONTH,
                "query_mode": "aggregate",
                "metrics": ["case_count", "last_case_date"],
                "groupby": [
                    "property_name",
                    "property_chain_name",
                    "commercial_area_name",
                    "property_pic_email_address",
                ],
                "row_limit": 25,
                "order_desc": True,
                "timeseries_limit_metric": "case_count",
                "include_search": True,
                "adhoc_filters": [
                    {
                        "expressionType": "SQL",
                        "sqlExpression": "LOWER(property_tier_name) NOT LIKE 'preferred%' OR property_tier_name IS NULL",
                        "clause": "WHERE",
                        "filterOptionName": "non_preferred_only_filter",
                    },
                ],
                "subheader": "Volume offenders outside our preferred network. Decision lens: should any of these be deboarded, or upgraded to preferred (after fixing)?",
            },
        },
        {
            "name": "FCI - Top Commercial Areas",
            "viz_type": "dist_bar",
            "params": {
                "time_range": THIS_MONTH,
                "metrics": ["case_count"],
                "groupby": ["commercial_area_name"],
                "row_limit": 15,
                "order_desc": True,
                "show_legend": False,
                "y_axis_format": "SMART_NUMBER",
                "x_axis_label": "Commercial area",
                "y_axis_label": "# Cases",
                "subheader": "Geographic concentration = local market manager workload. Recurring areas hint at regional supply/demand mismatch.",
            },
        },
        {
            "name": "FCI - Root Cause Tagging Completeness by Supplier",
            "viz_type": "dist_bar",
            "params": {
                "time_range": THIS_MONTH,
                "metrics": ["case_count"],
                "groupby": ["supplier_normalized"],
                "columns": ["root_cause_tag_status"],
                "row_limit": 15,
                "order_desc": True,
                "show_legend": True,
                "y_axis_format": "SMART_NUMBER",
                "x_axis_label": "Supplier",
                "y_axis_label": "# Cases",
                "subheader": "DATA-QUALITY CONTROL. Suppliers with high 'Missing' share = CS team isn't tagging cases for them. Fix tagging → trust the rest of the dashboard more.",
            },
        },
        {
            # Scorecard tile version of the Native-vs-3P breakdown (idx 19; SCORECARD_CHART_IDX).
            # Same data as the Diagnostics dist_bar (idx 11) but presented as a 2-row KPI table
            # with current rate + Δ% vs prior — matches the styling of "Failure Rate by Tier".
            "name": "FCI - Failure Rate by Supplier Group",
            "viz_type": "table",
            "dataset": "rate",
            "params": {
                **KPI_TABLE_DEFAULTS,
                **SCORECARD_TIME_OVERRIDE,
                "groupby": ["supplier_group"],
                "metrics": [
                    adhoc_sql("Failure Rate", rate_this, "fci_supgrp_rate_this", ".2%"),
                    adhoc_sql(DELTA_COL, rate_pct_change, "fci_supgrp_rate_pct_change", ".2%"),
                ],
                "timeseries_limit_metric": adhoc_sql("Failure Rate", rate_this, "fci_supgrp_rate_this_srt", ".2%"),
                "column_config": {
                    "Failure Rate": {"d3NumberFormat": ".2%"},
                    DELTA_COL: {"d3NumberFormat": ".2%"},
                },
                "subheader": "Per-booking failure rate, Native (tiket) vs 3rd-party — hotelier-follow-up triage. Native = call hoteliers directly; 3rd-party = escalate via aggregator/channel. Δ% vs prior window.",
            },
        },
    ]

    slice_ids = []
    for spec in chart_specs:
        use_rate = spec.get("dataset") == "rate"
        chart_base = rate_base if use_rate else base
        chart_ds = rate_ds if use_rate else ds
        params = {**chart_base, "viz_type": spec["viz_type"], **spec["params"]}
        chart = Slice(
            slice_name=spec["name"],
            viz_type=spec["viz_type"],
            datasource_type="table",
            datasource_id=chart_ds.id,
            datasource_name=chart_ds.table_name,
            params=json.dumps(params),
        )
        db.session.add(chart)
        db.session.flush()
        slice_ids.append(chart.id)
        print(f"created chart id={chart.id}: {spec['name']}")

    uuids = [chart_uuid(spec["name"]) for spec in chart_specs]

    # ---- Dashboard split ----
    # Scorecard (charts 0..7): stable MoM-locked tiles + fixed-window trends.
    #   NO time filter (every chart here has its own locked window).
    # Diagnostics (charts 8..17): explore-by-dimension charts that all respond
    #   to the Time period filter consistently.
    # Scorecard tile for Native-vs-3P (idx 19) is INSERTED between Failure Rate by Tier (6)
    # and the Cases trend (7) in display order so it pairs with Tier-rate on a dedicated
    # "supplier-cut" row (each w=6, together filling 12).
    SCORECARD_CHART_IDX = [0, 1, 2, 3, 4, 5, 6, 19, 7]
    DIAGNOSTICS_CHART_IDX = list(range(8, 19))

    # Width/height per chart (Superset grid is 12 columns wide)
    layout_meta = [
        (3, 45),   # 0 failure rate KPI
        (3, 45),   # 1 total bookings KPI
        (6, 45),   # 2 RATE trend (90d)
        (4, 40),   # 3 cases this period KPI (widened to 4; row 2 has 3 tiles now)
        (4, 40),   # 4 cases prior period KPI
        (4, 40),   # 5 distinct properties KPI
        (6, 40),   # 6 failure rate by tier KPI (widened to 6; pairs with idx 19)
        (12, 60),  # 7 cases by root cause trend (90d)
        (6, 50),   # 8 root cause pareto
        (6, 50),   # 9 action donut
        (8, 50),   # 10 failure rate by supplier
        (4, 50),   # 11 native vs 3p (companion, narrower)
        (6, 50),   # 12 prop type x cust
        (6, 50),   # 13 timing donut
        (6, 50),   # 14 days histogram
        (12, 65),  # 15 PP offenders
        (12, 65),  # 16 non-PP offenders
        (6, 55),   # 17 commercial areas
        (6, 55),   # 18 root cause completeness
        (6, 40),   # 19 SCORECARD tile: Native vs 3P (pairs with idx 6 on same row)
    ]

    SCORECARD_MARKDOWN = (
        "**Failed Check-In Scorecard — pick any window, compare against prior.**\n\n"
        "Use the **Time period** filter (top-left) to pick any window. The Δ% column "
        "on each tile compares against the **prior** window — color-coded green↓ / red↑. "
        "The 90-day trend + daily-cases bar stay fixed at 90 days for stable recency context.\n\n"
        "**Comparison mode:** "
        "[Previous month (shift -1mo)](?cmp=Previous+month) · "
        "[Previous period (immediately preceding)](?cmp=Previous+period) — "
        "click to switch. Default: Previous month (e.g., May 1-15 vs Apr 1-15). "
        "Previous period uses the equal-length window right before your selection "
        "(e.g., Apr 8-14 vs Apr 1-7).\n\n"
        "For ad-hoc filtering by root cause, supplier, tier, area, etc., open "
        "[Failed Check-In Diagnostics](/superset/dashboard/" + DIAGNOSTICS_SLUG + "/).\n\n"
        "**Standing insights** (rates corrected May 2026 after the 3rd-party-undercount fix; previous figures cited ~0.13% — those were ~40% too low because the cases→fact join dropped all non-tiket cases):\n"
        "1. Baseline failure rate ~**0.20%** (~1 per 500 bookings). Treat 1.5x (~0.30%) as the investigation trigger.\n"
        "2. Preferred Partners fail MORE per booking than Non-Preferred (~**25-30% higher** at recent windows, up to ~70% on longer lookbacks) — counter to brand promise.\n"
        "3. B2B is ~40% of cases — agent relationships at stake.\n"
        "4. ~70% of cases filed AFTER check-in date (mostly 1-7d after); minority BEFORE check-in are higher-leverage.\n"
        "5. **Native (tiket) vs 3rd-party rates are roughly equal in aggregate** (~0.2% each), but spread varies by supplier — see Diagnostics' 'Failure Rate by Supplier' for per-supplier ranking.\n\n"
        "_**Two date concepts:** Rate tiles (row 1) align to **booking date**. Case-count tiles (row 2) align to **case-created date**. Same window logic, different meaning._\n"
        "_Check-in date matches ~79% of cases (older bookings drop out of the 24-month fact window)._"
    )

    DIAGNOSTICS_MARKDOWN = (
        "**Failed Check-In Diagnostics — explore by root cause, supplier, property, area.**\n\n"
        "All charts respond to the **Time period (case-created)** filter (default: this month) "
        "and to the dimension filters in the left rail. Use this dashboard for incident "
        "investigation and root-cause analysis.\n\n"
        "For stable MoM scorecard tiles (failure rate, bookings, cases, properties) "
        "open [Failed Check-In Scorecard](/superset/dashboard/" + SCORECARD_SLUG + "/).\n\n"
        "**Key context:**\n"
        "- Overbooking dominates identified causes (~97%). Cures are mostly an overbooking-prevention play.\n"
        "- Refund is ~70% of resolutions; track Relocation/Upgrade share as the inverse health metric.\n"
        "- '(Unknown / not tagged)' in Root Cause Pareto is a data-quality story — push CS to tag.\n"
        "- DOMINANT case-timing pattern is 'After check-in' (~70%) — 'I was turned away, complained when I got home'."
    )

    def build_position(chart_indices: list[int], header_text: str, markdown_text: str) -> dict:
        """Build a position_json dict for a dashboard containing the given chart indices.

        Each chart sits in its own ROW (one chart per row would be too tall; instead we
        pack 1-4 charts per row based on layout_meta widths summing to 12).
        """
        # Group consecutive charts into rows by accumulating widths up to 12.
        rows: list[list[int]] = []
        current_row: list[int] = []
        current_width = 0
        for idx in chart_indices:
            w = layout_meta[idx][0]
            if current_row and current_width + w > 12:
                rows.append(current_row)
                current_row = [idx]
                current_width = w
            else:
                current_row.append(idx)
                current_width += w
        if current_row:
            rows.append(current_row)

        row_ids = [f"ROW-{i}" for i in range(len(rows))]

        position = {
            "DASHBOARD_VERSION_KEY": "v2",
            "ROOT_ID": {"type": "ROOT", "id": "ROOT_ID", "children": ["GRID_ID"]},
            "GRID_ID": {
                "type": "GRID",
                "id": "GRID_ID",
                "parents": ["ROOT_ID"],
                "children": ["HEADER-1", "MARKDOWN-1"] + row_ids,
            },
            "HEADER-1": {
                "type": "HEADER",
                "id": "HEADER-1",
                "parents": ["ROOT_ID", "GRID_ID"],
                "meta": {
                    "text": header_text,
                    "headerSize": "LARGE_HEADER",
                    "background": "BACKGROUND_TRANSPARENT",
                },
            },
            "MARKDOWN-1": {
                "type": "MARKDOWN",
                "id": "MARKDOWN-1",
                "parents": ["ROOT_ID", "GRID_ID"],
                "meta": {"width": 12, "height": 16, "code": markdown_text},
            },
        }
        for row_id, indices in zip(row_ids, rows):
            position[row_id] = {
                "type": "ROW", "id": row_id,
                "parents": ["ROOT_ID", "GRID_ID"],
                "children": [uuids[i] for i in indices],
                "meta": {"background": "BACKGROUND_TRANSPARENT"},
            }
            for idx in indices:
                width, height = layout_meta[idx]
                cid = uuids[idx]
                position[cid] = {
                    "type": "CHART",
                    "id": cid,
                    "parents": ["ROOT_ID", "GRID_ID", row_id],
                    "meta": {
                        "width": width, "height": height,
                        "chartId": slice_ids[idx], "sliceName": chart_specs[idx]["name"],
                    },
                }
        return position

    scorecard_position = build_position(SCORECARD_CHART_IDX, SCORECARD_TITLE, SCORECARD_MARKDOWN)
    diagnostics_position = build_position(DIAGNOSTICS_CHART_IDX, DIAGNOSTICS_TITLE, DIAGNOSTICS_MARKDOWN)

    # Scorecard native filters:
    #   1. Time period — targets the sentinel `report_date` column on BOTH datasets.
    #      report_date = curr_end for every row, so the auto-WHERE always matches and
    #      prior-period rows are NOT filtered out. The user-picked from_dttm/to_dttm
    #      flow into the dataset SQL via Jinja and bake the curr/prior bounds.
    #   Comparison mode toggle (Previous month vs Previous period) is driven by the
    #   `?cmp=` URL param — see SCORECARD_MARKDOWN below for the click-to-switch links.
    # Trend (idx 2) and root-cause bar (idx 7) keep their own fixed 90-day windows
    # — they're recency context, not point-in-time comparisons. Exclude them from the
    # Time-period filter scope so the user's KPI-tile window doesn't override their 90d.
    scorecard_trend_idx = [2, 7]
    scorecard_filters = [
        {
            "id": "NATIVE_FILTER-scorecard-time-period",
            "name": "Time period",
            "filterType": "filter_time",
            "type": "NATIVE_FILTER",
            # Explicit target on the sentinel `report_date` column for both datasets.
            # report_date = curr_start for every row, so the auto-WHERE always matches
            # and prior-period rows aren't filtered out. Native filter values flow into
            # the dataset SQL via Jinja (from_dttm/to_dttm) and drive the bounds CTE.
            "targets": [
                {"datasetId": ds.id, "column": {"name": "report_date"}},
                {"datasetId": rate_ds.id, "column": {"name": "report_date"}},
            ],
            "controlValues": {"enableEmptyFilter": False},
            "defaultDataMask": {"filterState": {"value": THIS_MONTH}},
            "cascadeParentIds": [],
            # `excluded` is populated below once slice_ids are known.
            "scope": {"rootPath": ["ROOT_ID"], "excluded": [slice_ids[i] for i in scorecard_trend_idx]},
        },
    ]

    # Diagnostics: time filter (default this month) + dimension filters.
    # All filters apply to ALL charts in this dashboard (no scope exclusions needed
    # because every chart here is filter-responsive by design).
    diagnostics_filters = [
        {
            "id": "NATIVE_FILTER-time-period",
            "name": "Time period (case created)",
            "filterType": "filter_time",
            "type": "NATIVE_FILTER",
            "targets": [{}],
            "controlValues": {"enableEmptyFilter": False},
            "defaultDataMask": {"filterState": {"value": THIS_MONTH}},
            "cascadeParentIds": [],
            "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
        },
        {
            "id": "NATIVE_FILTER-supplier",
            "name": "Supplier",
            "filterType": "filter_select",
            "type": "NATIVE_FILTER",
            # Both datasets carry supplier_normalized (added to rate dataset May 2026
            # to power the failure-rate-by-supplier and native-vs-3p charts).
            "targets": [
                {"datasetId": ds.id, "column": {"name": "supplier_normalized"}},
                {"datasetId": rate_ds.id, "column": {"name": "supplier_normalized"}},
            ],
            "controlValues": {"enableEmptyFilter": False, "multiSelect": True, "inverseSelection": False},
            "defaultDataMask": {"filterState": {}},
            "cascadeParentIds": [],
            "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
        },
        {
            "id": "NATIVE_FILTER-tier",
            "name": "Property tier",
            "filterType": "filter_select",
            "type": "NATIVE_FILTER",
            "targets": [
                {"datasetId": ds.id, "column": {"name": "property_tier_name"}},
                {"datasetId": rate_ds.id, "column": {"name": "property_tier_name"}},
            ],
            "controlValues": {"enableEmptyFilter": False, "multiSelect": True, "inverseSelection": False},
            "defaultDataMask": {"filterState": {}},
            "cascadeParentIds": [],
            "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
        },
        {
            "id": "NATIVE_FILTER-area",
            "name": "Commercial area",
            "filterType": "filter_select",
            "type": "NATIVE_FILTER",
            "targets": [
                {"datasetId": ds.id, "column": {"name": "commercial_area_name"}},
                {"datasetId": rate_ds.id, "column": {"name": "commercial_area_name"}},
            ],
            "controlValues": {"enableEmptyFilter": False, "multiSelect": True, "inverseSelection": False},
            "defaultDataMask": {"filterState": {}},
            "cascadeParentIds": [],
            "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
        },
        {
            "id": "NATIVE_FILTER-rootcause",
            "name": "Root cause",
            "filterType": "filter_select",
            "type": "NATIVE_FILTER",
            "targets": [{"datasetId": ds.id, "column": {"name": "cs_root_cause_name"}}],
            "controlValues": {"enableEmptyFilter": False, "multiSelect": True, "inverseSelection": False},
            "defaultDataMask": {"filterState": {}},
            "cascadeParentIds": [],
            "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
        },
        {
            "id": "NATIVE_FILTER-customertype",
            "name": "Customer type",
            "filterType": "filter_select",
            "type": "NATIVE_FILTER",
            "targets": [
                {"datasetId": ds.id, "column": {"name": "cs_customer_type_name"}},
                {"datasetId": rate_ds.id, "column": {"name": "cs_customer_type_name"}},
            ],
            "controlValues": {"enableEmptyFilter": False, "multiSelect": True, "inverseSelection": False},
            "defaultDataMask": {"filterState": {}},
            "cascadeParentIds": [],
            "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
        },
        {
            "id": "NATIVE_FILTER-timing",
            "name": "Case timing vs check-in",
            "filterType": "filter_select",
            "type": "NATIVE_FILTER",
            "targets": [{"datasetId": ds.id, "column": {"name": "case_timing_vs_checkin"}}],
            "controlValues": {"enableEmptyFilter": False, "multiSelect": True, "inverseSelection": False},
            "defaultDataMask": {"filterState": {}},
            "cascadeParentIds": [],
            "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
        },
    ]

    def make_dashboard(title: str, slug: str, position: dict, filters: list[dict], chart_indices: list[int]) -> Dashboard:
        meta = {
            "native_filter_configuration": filters,
            "color_scheme": "supersetColors",
            "refresh_frequency": 0,
            "shared_label_colors": {},
            "default_filters": "{}",
        }
        d = Dashboard(
            dashboard_title=title,
            slug=slug,
            published=True,
            position_json=json.dumps(position),
            json_metadata=json.dumps(meta),
        )
        d.slices = db.session.query(Slice).filter(
            Slice.id.in_([slice_ids[i] for i in chart_indices])
        ).all()
        return d

    scorecard_dash = make_dashboard(
        SCORECARD_TITLE, SCORECARD_SLUG, scorecard_position, scorecard_filters, SCORECARD_CHART_IDX,
    )
    diagnostics_dash = make_dashboard(
        DIAGNOSTICS_TITLE, DIAGNOSTICS_SLUG, diagnostics_position, diagnostics_filters, DIAGNOSTICS_CHART_IDX,
    )
    db.session.add(scorecard_dash)
    db.session.add(diagnostics_dash)
    db.session.commit()

    print(f"\nscorecard:   id={scorecard_dash.id} → http://localhost:8088/superset/dashboard/{scorecard_dash.slug}/")
    print(f"diagnostics: id={diagnostics_dash.id} → http://localhost:8088/superset/dashboard/{diagnostics_dash.slug}/")
