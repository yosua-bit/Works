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

    DASHBOARD_TITLE = "Monthly Transacting Users — Accommodation"
    DATASETS = {
        "mtu_headline": "summary_monthly_transacting_user",
        "mtu_per_order_type": "summary_monthly_transacting_user_per_order_type",
        "mtu_per_channel": "summary_monthly_transacting_user_per_channel",
        "mau_per_utm": "summary_monthly_active_user_per_utm",
    }
    SOURCE_DATASET = "prod-datarangers.data_warehouse_summary_member"

    chart_names = [
        "MTU - Total (Latest Complete Month)",
        "MTU - Accommodation (Latest Complete Month)",
        "MTU - MoM Growth Ratio",
        "MTU - New Transacting Users",
        "MTU - Retained (consecutive months)",
        "MTU - Returned after a gap",
        "MTU - Inactive this month vs last",
        "MTU - Accommodation Trend (13mo)",
        "MTU - Total Trend with Components (13mo)",
        "MTU - Channel Mix (Latest Complete Month, level_1 → level_4)",
        "MTU - Top Channels level_4 (Latest Complete Month)",
        "MAU - Top UTM Sources (Latest Complete Month)",
    ]

    # Idempotent cleanup
    for d in db.session.query(Dashboard).filter_by(dashboard_title=DASHBOARD_TITLE).all():
        db.session.delete(d)
    for s in db.session.query(Slice).filter(Slice.slice_name.in_(chart_names)).all():
        db.session.delete(s)
    for t in db.session.query(SqlaTable).filter(SqlaTable.table_name.in_(DATASETS.keys())).all():
        db.session.delete(t)
    db.session.commit()

    # ---------------- Dataset 1: MTU headline (no breakdown) ----------------
    headline_sql = f"""
SELECT
  summary_jakarta_date,
  monthly_transacting_user_count,
  monthly_transacting_new_user_count,
  monthly_transacting_retained_user_count,
  monthly_transacting_resurrected_user_count,
  monthly_transacting_new_churned_user_count,
  monthly_growth_ratio,
  IF(summary_jakarta_date < DATE_TRUNC(CURRENT_DATE('Asia/Jakarta'), MONTH),
     'Complete', 'In progress') AS month_status
FROM `{SOURCE_DATASET}.summary_monthly_transacting_user`
""".strip()

    ds_headline = SqlaTable(
        database=bq,
        table_name="mtu_headline",
        sql=headline_sql,
        is_sqllab_view=False,
        main_dttm_col="summary_jakarta_date",
        cache_timeout=60 * 60 * 24,
    )
    ds_headline.columns = [
        TableColumn(column_name="summary_jakarta_date", type="DATE", is_dttm=True, groupby=True, filterable=True),
        TableColumn(column_name="month_status", type="STRING", groupby=True, filterable=True),
        TableColumn(column_name="monthly_transacting_user_count", type="INTEGER", groupby=False, filterable=True),
        TableColumn(column_name="monthly_transacting_new_user_count", type="INTEGER", groupby=False, filterable=True),
        TableColumn(column_name="monthly_transacting_retained_user_count", type="INTEGER", groupby=False, filterable=True),
        TableColumn(column_name="monthly_transacting_resurrected_user_count", type="INTEGER", groupby=False, filterable=True),
        TableColumn(column_name="monthly_transacting_new_churned_user_count", type="INTEGER", groupby=False, filterable=True),
        TableColumn(column_name="monthly_growth_ratio", type="NUMERIC", groupby=False, filterable=True),
    ]
    ds_headline.metrics = [
        SqlMetric(metric_name="total_mtu", verbose_name="Total MTU",
                  expression="SUM(monthly_transacting_user_count)"),
        SqlMetric(metric_name="new_mtu", verbose_name="New Transacting Users",
                  expression="SUM(monthly_transacting_new_user_count)"),
        SqlMetric(metric_name="retained_mtu", verbose_name="Retained Transacting Users",
                  expression="SUM(monthly_transacting_retained_user_count)"),
        SqlMetric(metric_name="resurrected_mtu", verbose_name="Resurrected Transacting Users",
                  expression="SUM(monthly_transacting_resurrected_user_count)"),
        SqlMetric(metric_name="new_churned_mtu", verbose_name="New Churned Transacting Users",
                  expression="SUM(monthly_transacting_new_churned_user_count)"),
        SqlMetric(metric_name="growth_ratio", verbose_name="MoM Growth Ratio",
                  d3format=".2f",
                  expression="AVG(monthly_growth_ratio)"),
    ]
    db.session.add(ds_headline)
    db.session.flush()
    print(f"created dataset id={ds_headline.id} (headline)")

    # ---------------- Dataset 2: MTU per order_type (filtered to accommodation) ----------------
    order_type_sql = f"""
SELECT
  summary_jakarta_date,
  order_type_name,
  monthly_transacting_user_count,
  monthly_transacting_new_user_count,
  monthly_transacting_new_user_to_order_type_count,
  monthly_transacting_retained_user_to_order_type_count,
  monthly_transacting_resurrected_user_to_order_type_count,
  monthly_transacting_new_churned_user_to_order_type_count,
  monthly_growth_to_order_type_ratio,
  IF(summary_jakarta_date < DATE_TRUNC(CURRENT_DATE('Asia/Jakarta'), MONTH),
     'Complete', 'In progress') AS month_status
FROM `{SOURCE_DATASET}.summary_monthly_transacting_user_per_order_type`
WHERE order_type_name = 'accommodation'
""".strip()

    ds_order = SqlaTable(
        database=bq,
        table_name="mtu_per_order_type",
        sql=order_type_sql,
        is_sqllab_view=False,
        main_dttm_col="summary_jakarta_date",
        cache_timeout=60 * 60 * 24,
    )
    ds_order.columns = [
        TableColumn(column_name="summary_jakarta_date", type="DATE", is_dttm=True, groupby=True, filterable=True),
        TableColumn(column_name="order_type_name", type="STRING", groupby=True, filterable=True),
        TableColumn(column_name="month_status", type="STRING", groupby=True, filterable=True),
        TableColumn(column_name="monthly_transacting_user_count", type="INTEGER", groupby=False, filterable=True),
        TableColumn(column_name="monthly_transacting_new_user_to_order_type_count", type="INTEGER", groupby=False, filterable=True),
        TableColumn(column_name="monthly_transacting_retained_user_to_order_type_count", type="INTEGER", groupby=False, filterable=True),
        TableColumn(column_name="monthly_transacting_resurrected_user_to_order_type_count", type="INTEGER", groupby=False, filterable=True),
        TableColumn(column_name="monthly_transacting_new_churned_user_to_order_type_count", type="INTEGER", groupby=False, filterable=True),
        TableColumn(column_name="monthly_growth_to_order_type_ratio", type="NUMERIC", groupby=False, filterable=True),
    ]
    ds_order.metrics = [
        SqlMetric(metric_name="accommodation_mtu", verbose_name="Accommodation MTU",
                  expression="SUM(monthly_transacting_user_count)"),
        SqlMetric(metric_name="new_to_accommodation", verbose_name="New to Accommodation",
                  expression="SUM(monthly_transacting_new_user_to_order_type_count)"),
        SqlMetric(metric_name="retained_to_accommodation", verbose_name="Retained to Accommodation",
                  expression="SUM(monthly_transacting_retained_user_to_order_type_count)"),
        SqlMetric(metric_name="resurrected_to_accommodation", verbose_name="Resurrected to Accommodation",
                  expression="SUM(monthly_transacting_resurrected_user_to_order_type_count)"),
        SqlMetric(metric_name="churned_from_accommodation", verbose_name="Churned from Accommodation",
                  expression="SUM(monthly_transacting_new_churned_user_to_order_type_count)"),
    ]
    db.session.add(ds_order)
    db.session.flush()
    print(f"created dataset id={ds_order.id} (per_order_type)")

    # ---------------- Dataset 3: MTU per channel (4-level attribution) ----------------
    channel_sql = f"""
SELECT
  summary_jakarta_date,
  level_1_attribution_name,
  level_2_attribution_name,
  level_3_attribution_name,
  level_4_attribution_name,
  monthly_transacting_user_count,
  monthly_transacting_new_user_count,
  monthly_order_count,
  monthly_gbv_in_idr_amount,
  monthly_gross_revenue_in_idr_amount,
  IF(summary_jakarta_date < DATE_TRUNC(CURRENT_DATE('Asia/Jakarta'), MONTH),
     'Complete', 'In progress') AS month_status,
  -- Flag accommodation-attributable level_4 labels (hotel-tagged metasearch + general)
  CASE
    WHEN LOWER(level_4_attribution_name) LIKE '%hotel%' THEN 'Accommodation-specific'
    WHEN LOWER(level_4_attribution_name) LIKE '%flight%' THEN 'Flight-specific'
    ELSE 'Cross-vertical'
  END AS channel_vertical_scope
FROM `{SOURCE_DATASET}.summary_monthly_transacting_user_per_channel`
""".strip()

    ds_channel = SqlaTable(
        database=bq,
        table_name="mtu_per_channel",
        sql=channel_sql,
        is_sqllab_view=False,
        main_dttm_col="summary_jakarta_date",
        cache_timeout=60 * 60 * 24,
    )
    ds_channel.columns = [
        TableColumn(column_name="summary_jakarta_date", type="DATE", is_dttm=True, groupby=True, filterable=True),
        TableColumn(column_name="level_1_attribution_name", type="STRING", groupby=True, filterable=True),
        TableColumn(column_name="level_2_attribution_name", type="STRING", groupby=True, filterable=True),
        TableColumn(column_name="level_3_attribution_name", type="STRING", groupby=True, filterable=True),
        TableColumn(column_name="level_4_attribution_name", type="STRING", groupby=True, filterable=True),
        TableColumn(column_name="month_status", type="STRING", groupby=True, filterable=True),
        TableColumn(column_name="channel_vertical_scope", type="STRING", groupby=True, filterable=True),
        TableColumn(column_name="monthly_transacting_user_count", type="INTEGER", groupby=False, filterable=True),
        TableColumn(column_name="monthly_order_count", type="INTEGER", groupby=False, filterable=True),
        TableColumn(column_name="monthly_gbv_in_idr_amount", type="NUMERIC", groupby=False, filterable=True),
    ]
    ds_channel.metrics = [
        SqlMetric(metric_name="channel_mtu", verbose_name="MTU",
                  expression="SUM(monthly_transacting_user_count)"),
        SqlMetric(metric_name="channel_new_mtu", verbose_name="New MTU",
                  expression="SUM(monthly_transacting_new_user_count)"),
        SqlMetric(metric_name="channel_orders", verbose_name="Orders",
                  expression="SUM(monthly_order_count)"),
        SqlMetric(metric_name="channel_gbv_bn",
                  verbose_name="GBV (bn IDR)",
                  d3format=".2f",
                  expression="SUM(monthly_gbv_in_idr_amount) / 1e9"),
    ]
    db.session.add(ds_channel)
    db.session.flush()
    print(f"created dataset id={ds_channel.id} (per_channel)")

    # ---------------- Dataset 4: MAU per UTM ----------------
    utm_sql = f"""
SELECT
  summary_jakarta_date,
  COALESCE(utm_source_name, '(not set)') AS utm_source_name,
  COALESCE(utm_medium_name, '(not set)') AS utm_medium_name,
  COALESCE(utm_campaign_name, '(not set)') AS utm_campaign_name,
  monthly_active_user_count,
  monthly_active_new_user_count,
  monthly_session_count,
  IF(summary_jakarta_date < DATE_TRUNC(CURRENT_DATE('Asia/Jakarta'), MONTH),
     'Complete', 'In progress') AS month_status
FROM `{SOURCE_DATASET}.summary_monthly_active_user_per_utm`
""".strip()

    ds_utm = SqlaTable(
        database=bq,
        table_name="mau_per_utm",
        sql=utm_sql,
        is_sqllab_view=False,
        main_dttm_col="summary_jakarta_date",
        cache_timeout=60 * 60 * 24,
    )
    ds_utm.columns = [
        TableColumn(column_name="summary_jakarta_date", type="DATE", is_dttm=True, groupby=True, filterable=True),
        TableColumn(column_name="utm_source_name", type="STRING", groupby=True, filterable=True),
        TableColumn(column_name="utm_medium_name", type="STRING", groupby=True, filterable=True),
        TableColumn(column_name="utm_campaign_name", type="STRING", groupby=True, filterable=True),
        TableColumn(column_name="month_status", type="STRING", groupby=True, filterable=True),
        TableColumn(column_name="monthly_active_user_count", type="INTEGER", groupby=False, filterable=True),
        TableColumn(column_name="monthly_active_new_user_count", type="INTEGER", groupby=False, filterable=True),
        TableColumn(column_name="monthly_session_count", type="INTEGER", groupby=False, filterable=True),
    ]
    ds_utm.metrics = [
        SqlMetric(metric_name="utm_mau", verbose_name="Monthly Active Users",
                  expression="SUM(monthly_active_user_count)"),
        SqlMetric(metric_name="utm_new_mau", verbose_name="New Active Users",
                  expression="SUM(monthly_active_new_user_count)"),
        SqlMetric(metric_name="utm_sessions", verbose_name="Sessions",
                  expression="SUM(monthly_session_count)"),
    ]
    db.session.add(ds_utm)
    db.session.flush()
    print(f"created dataset id={ds_utm.id} (per_utm)")

    # ---------------- Chart specs ----------------

    # Tiket brand colors
    PRIMARY_BLUE = "#0064D2"
    ACCENT_YELLOW = "#FFB800"

    # Default: only show Complete months on KPI tiles (one row per filter)
    COMPLETE_ONLY_FILTER = [
        {
            "expressionType": "SIMPLE",
            "subject": "month_status",
            "operator": "==",
            "comparator": "Complete",
            "clause": "WHERE",
            "filterOptionName": "complete_only",
        }
    ]

    # Trends: keep 13 months by default; tie to Complete via dashboard filter
    TREND_TIME_RANGE = (
        "DATEADD(DATETRUNC(DATETIME('today'), month), -13, month) : "
        "DATETRUNC(DATETIME('today'), month)"
    )
    # KPI tiles: latest complete month only
    LATEST_COMPLETE_RANGE = (
        "DATEADD(DATETRUNC(DATETIME('today'), month), -1, month) : "
        "DATETRUNC(DATETIME('today'), month)"
    )

    chart_specs = [
        # ---- KPI Row 1: Volume tiles ----
        {
            "name": "MTU - Total (Latest Complete Month)",
            "viz_type": "big_number_total",
            "dataset_key": "headline",
            "params": {
                "time_range": LATEST_COMPLETE_RANGE,
                "metric": "total_mtu",
                "adhoc_filters": COMPLETE_ONLY_FILTER,
                "y_axis_format": "SMART_NUMBER",
                "subheader": "Total unique users who transacted in the latest complete month (any product).",
            },
        },
        {
            "name": "MTU - Accommodation (Latest Complete Month)",
            "viz_type": "big_number_total",
            "dataset_key": "order",
            "params": {
                "time_range": LATEST_COMPLETE_RANGE,
                "metric": "accommodation_mtu",
                "adhoc_filters": COMPLETE_ONLY_FILTER,
                "y_axis_format": "SMART_NUMBER",
                "subheader": "Unique users who booked accommodation in the latest complete month. ('accommodation' is the broader bucket; mart also exposes a separate 'hotel' order_type for hotel rooms only.)",
            },
        },
        {
            "name": "MTU - MoM Growth Ratio",
            "viz_type": "big_number_total",
            "dataset_key": "headline",
            "params": {
                "time_range": LATEST_COMPLETE_RANGE,
                "metric": "growth_ratio",
                "adhoc_filters": COMPLETE_ONLY_FILTER,
                "y_axis_format": ".2f",
                "subheader": "monthly_growth_ratio from the mart. >1.0 = MTU grew vs prior month, <1.0 = shrank.",
            },
        },
        # ---- KPI Row 2: Component decomposition (MoM cadence — see caveat above!) ----
        {
            "name": "MTU - New Transacting Users",
            "viz_type": "big_number_total",
            "dataset_key": "headline",
            "params": {
                "time_range": LATEST_COMPLETE_RANGE,
                "metric": "new_mtu",
                "adhoc_filters": COMPLETE_ONLY_FILTER,
                "y_axis_format": "SMART_NUMBER",
                "subheader": "First-ever transactors landing this month. True acquisition signal — not window-dependent.",
            },
        },
        {
            "name": "MTU - Retained (consecutive months)",
            "viz_type": "big_number_total",
            "dataset_key": "headline",
            "params": {
                "time_range": LATEST_COMPLETE_RANGE,
                "metric": "retained_mtu",
                "adhoc_filters": COMPLETE_ONLY_FILTER,
                "y_axis_format": "SMART_NUMBER",
                "subheader": "Transacted in BOTH this month AND last month. ⚠ This is the strict MoM definition — most OTA customers don't book back-to-back months, so this only catches the high-frequency segment. For OTA-appropriate retention see the Cohort dashboard.",
            },
        },
        {
            "name": "MTU - Returned after a gap",
            "viz_type": "big_number_total",
            "dataset_key": "headline",
            "params": {
                "time_range": LATEST_COMPLETE_RANGE,
                "metric": "resurrected_mtu",
                "adhoc_filters": COMPLETE_ONLY_FILTER,
                "y_axis_format": "SMART_NUMBER",
                "subheader": "Transacted this month, NOT last month, but transacted at some prior point. This is the 'normal OTA cadence' bucket — the modal customer who books every few months, not every month.",
            },
        },
        {
            "name": "MTU - Inactive this month vs last",
            "viz_type": "big_number_total",
            "dataset_key": "headline",
            "params": {
                "time_range": LATEST_COMPLETE_RANGE,
                "metric": "new_churned_mtu",
                "adhoc_filters": COMPLETE_ONLY_FILTER,
                "y_axis_format": "SMART_NUMBER",
                "subheader": "Transacted last month, did NOT this month. ⚠ This is NOT real churn for OTA — it's the inter-trip gap. ~25% of last month's transactors land here every month and most will return within 6 months. For real churn, use the 365-day window on the Cohort dashboard.",
            },
        },
        # ---- Trends ----
        {
            "name": "MTU - Accommodation Trend (13mo)",
            "viz_type": "echarts_timeseries_line",
            "dataset_key": "order",
            "params": {
                "time_range": TREND_TIME_RANGE,
                "x_axis": "summary_jakarta_date",
                "time_grain_sqla": "P1M",
                "metrics": ["accommodation_mtu", "new_to_accommodation"],
                "groupby": [],
                "row_limit": 10000,
                "show_legend": True,
                "y_axis_format": "SMART_NUMBER",
                "x_axis_title": "Month",
                "y_axis_title": "Users",
                "rich_tooltip": True,
                "color_scheme": "supersetColors",
                "subheader": "Accommodation MTU and 'new to accommodation' (first time booking this vertical) over the last 13 complete months. Watch the gap — new-user share is the leading acquisition signal for the vertical.",
            },
        },
        {
            "name": "MTU - Total Trend with Components (13mo)",
            "viz_type": "echarts_timeseries_bar",
            "dataset_key": "headline",
            "params": {
                "time_range": TREND_TIME_RANGE,
                "x_axis": "summary_jakarta_date",
                "time_grain_sqla": "P1M",
                "metrics": ["new_mtu", "retained_mtu", "resurrected_mtu"],
                "groupby": [],
                "row_limit": 10000,
                "show_legend": True,
                "stack": "Stack",
                "y_axis_format": "SMART_NUMBER",
                "x_axis_title": "Month",
                "y_axis_title": "Users",
                "rich_tooltip": True,
                "subheader": "Total MTU decomposed into new / retained / resurrected. Healthy growth = retained core + steady new acquisition. If retained shrinks while new grows, you're churning hard.",
            },
        },
        # ---- Channel ----
        {
            "name": "MTU - Channel Mix (Latest Complete Month, level_1 → level_4)",
            "viz_type": "treemap_v2",
            "dataset_key": "channel",
            "params": {
                "time_range": LATEST_COMPLETE_RANGE,
                "metric": "channel_mtu",
                "groupby": [
                    "level_1_attribution_name",
                    "level_2_attribution_name",
                    "level_4_attribution_name",
                ],
                "adhoc_filters": COMPLETE_ONLY_FILTER,
                "row_limit": 200,
                "number_format": "SMART_NUMBER",
                "subheader": "Drill: level_1 (B2B/B2C/organic) → level_2 (PPC/Metasearch/etc) → level_4 (google-hotel/tiktok-hotel/google/etc). Channel data is GLOBAL (not order-type-scoped), but '-hotel' suffix labels are accommodation-specific by definition. Note: per_channel mart is one month behind the headline (channel attribution commits after the month closes).",
            },
        },
        {
            "name": "MTU - Top Channels level_4 (Latest Complete Month)",
            "viz_type": "echarts_timeseries_bar",
            "dataset_key": "channel",
            "params": {
                "time_range": LATEST_COMPLETE_RANGE,
                "x_axis": "level_4_attribution_name",
                "metrics": ["channel_mtu"],
                "groupby": ["channel_vertical_scope"],
                "adhoc_filters": COMPLETE_ONLY_FILTER,
                "row_limit": 20,
                "order_desc": True,
                "show_legend": True,
                "y_axis_format": "SMART_NUMBER",
                "x_axis_title": "Channel (level_4)",
                "y_axis_title": "MTU",
                "orientation": "horizontal",
                "stack": "Stack",
                "subheader": "Top 20 level_4 channels in the latest complete month. Color = vertical scope: 'Accommodation-specific' (the -hotel labels) is clean signal for accommodation channels; 'Cross-vertical' rolls up traffic across all order_types.",
            },
        },
        # ---- UTM ----
        {
            "name": "MAU - Top UTM Sources (Latest Complete Month)",
            "viz_type": "echarts_timeseries_bar",
            "dataset_key": "utm",
            "params": {
                "time_range": LATEST_COMPLETE_RANGE,
                "x_axis": "utm_source_name",
                "metrics": ["utm_mau"],
                "groupby": ["utm_medium_name"],
                "adhoc_filters": COMPLETE_ONLY_FILTER,
                "row_limit": 20,
                "order_desc": True,
                "show_legend": True,
                "y_axis_format": "SMART_NUMBER",
                "x_axis_title": "UTM source",
                "y_axis_title": "Active users",
                "orientation": "horizontal",
                "stack": "Stack",
                "subheader": "Top 20 utm_source values by ACTIVE users (not transacting — there's no transacting-per-utm table in the mart). Color = utm_medium. Use as upper-funnel acquisition reference, not as transaction attribution.",
            },
        },
    ]

    dataset_map = {
        "headline": ds_headline,
        "order": ds_order,
        "channel": ds_channel,
        "utm": ds_utm,
    }

    slice_ids = []
    for spec in chart_specs:
        ds_obj = dataset_map[spec["dataset_key"]]
        params = {
            "datasource": f"{ds_obj.id}__table",
            "granularity_sqla": "summary_jakarta_date",
            "viz_type": spec["viz_type"],
            **spec["params"],
        }
        chart = Slice(
            slice_name=spec["name"],
            viz_type=spec["viz_type"],
            datasource_type="table",
            datasource_id=ds_obj.id,
            datasource_name=ds_obj.table_name,
            params=json.dumps(params),
        )
        db.session.add(chart)
        db.session.flush()
        slice_ids.append(chart.id)
        print(f"created chart id={chart.id}: {spec['name']}")

    uuids = [chart_uuid(spec["name"]) for spec in chart_specs]

    position = {
        "DASHBOARD_VERSION_KEY": "v2",
        "ROOT_ID": {"type": "ROOT", "id": "ROOT_ID", "children": ["GRID_ID"]},
        "GRID_ID": {
            "type": "GRID",
            "id": "GRID_ID",
            "parents": ["ROOT_ID"],
            "children": [
                "HEADER-1", "MARKDOWN-1",
                "ROW-0", "ROW-0B", "ROW-1", "ROW-2", "ROW-3", "ROW-4",
            ],
        },
        "HEADER-1": {
            "type": "HEADER", "id": "HEADER-1",
            "parents": ["ROOT_ID", "GRID_ID"],
            "meta": {
                "text": "Monthly Transacting Users — Accommodation",
                "headerSize": "LARGE_HEADER",
                "background": "BACKGROUND_TRANSPARENT",
            },
        },
        "MARKDOWN-1": {
            "type": "MARKDOWN", "id": "MARKDOWN-1",
            "parents": ["ROOT_ID", "GRID_ID"],
            "meta": {
                "width": 12, "height": 26,
                "code": (
                    "**Source:** `prod-datarangers.data_warehouse_summary_member.*` — canonical pre-aggregated MTU/MAU mart. Monthly snapshots only (no weekly).\n\n"
                    "**Reading the dashboard:**\n"
                    "- **KPI tiles** show the latest *complete* month (currently April 2026). May 2026 is in-progress and excluded by default.\n"
                    "- **Trends** show last 13 complete months — same 'Complete' filter applies. Toggle `month_status` to `In progress` to surface partial current month.\n"
                    "- **Channel data lags one month** vs headline (channel attribution commits after a month closes).\n\n"
                    "**⚠ MoM cadence caveat — important for the user-component tiles below:**\n"
                    "The mart defines Retained/Resurrected/Churned with a strict *consecutive-months* window. For an OTA where the modal customer books every 3-6 months (not every month), this means ~25-30% of last month's transactors get flagged as 'inactive' every month — that's the **normal inter-trip gap**, not real churn. The strict MoM view is useful for short-term acquisition operations but not for strategic retention analysis.\n\n"
                    "**For OTA-appropriate definitions** (90-day and 365-day rolling windows), see the companion dashboard: `Accommodation Cohort Analysis` (slug `accommodation-cohort`).\n\n"
                    "**Other limitations:**\n"
                    "1. Single-dimensional mart — no cross-cube of *channel × order_type*. Channel chart shows global MTU; only `-hotel` suffix labels (google-hotel, tiktok-hotel) are accommodation-specific by construction.\n"
                    "2. UTM data covers MAU, not MTU (no transacting-per-utm table in the mart). Treat as upper-funnel reference.\n"
                ),
            },
        },
        # KPI row 1: Volume tiles (Total MTU, Accom MTU, Growth ratio)
        "ROW-0": {
            "type": "ROW", "id": "ROW-0",
            "parents": ["ROOT_ID", "GRID_ID"],
            "children": [uuids[0], uuids[1], uuids[2]],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        # KPI row 2: Component decomposition (New, Retained-consec, Returned, Inactive)
        "ROW-0B": {
            "type": "ROW", "id": "ROW-0B",
            "parents": ["ROOT_ID", "GRID_ID"],
            "children": [uuids[3], uuids[4], uuids[5], uuids[6]],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        # Accommodation trend (full width)
        "ROW-1": {
            "type": "ROW", "id": "ROW-1",
            "parents": ["ROOT_ID", "GRID_ID"],
            "children": [uuids[7]],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        # Total trend with components (full width)
        "ROW-2": {
            "type": "ROW", "id": "ROW-2",
            "parents": ["ROOT_ID", "GRID_ID"],
            "children": [uuids[8]],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        # Channel mix treemap + top channels bar
        "ROW-3": {
            "type": "ROW", "id": "ROW-3",
            "parents": ["ROOT_ID", "GRID_ID"],
            "children": [uuids[9], uuids[10]],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        # UTM
        "ROW-4": {
            "type": "ROW", "id": "ROW-4",
            "parents": ["ROOT_ID", "GRID_ID"],
            "children": [uuids[11]],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
    }

    layout_meta = [
        ("ROW-0",  4, 40),  # 0 Total MTU
        ("ROW-0",  4, 40),  # 1 Accommodation MTU
        ("ROW-0",  4, 40),  # 2 Growth ratio
        ("ROW-0B", 3, 50),  # 3 New
        ("ROW-0B", 3, 50),  # 4 Retained consec
        ("ROW-0B", 3, 50),  # 5 Returned after gap
        ("ROW-0B", 3, 50),  # 6 Inactive vs last
        ("ROW-1", 12, 60),  # 7 Accommodation trend
        ("ROW-2", 12, 60),  # 8 Total trend stacked
        ("ROW-3",  7, 70),  # 9 Channel treemap
        ("ROW-3",  5, 70),  # 10 Top channels bar
        ("ROW-4", 12, 65),  # 11 UTM sources
    ]

    for i, (cid, sid, spec) in enumerate(zip(uuids, slice_ids, chart_specs)):
        parent_row, width, height = layout_meta[i]
        position[cid] = {
            "type": "CHART", "id": cid,
            "parents": ["ROOT_ID", "GRID_ID", parent_row],
            "meta": {
                "width": width, "height": height,
                "chartId": sid, "sliceName": spec["name"],
            },
        }

    # Native filter: month_status (the "complete only" toggle)
    # Applies to all datasets that have the month_status column.
    native_filters = [
        {
            "id": "NATIVE_FILTER-month-status",
            "name": "Month status (toggle complete-only)",
            "filterType": "filter_select",
            "type": "NATIVE_FILTER",
            "targets": [
                {"datasetId": ds_headline.id, "column": {"name": "month_status"}},
                {"datasetId": ds_order.id, "column": {"name": "month_status"}},
                {"datasetId": ds_channel.id, "column": {"name": "month_status"}},
                {"datasetId": ds_utm.id, "column": {"name": "month_status"}},
            ],
            "controlValues": {
                "enableEmptyFilter": False,
                "multiSelect": True,
                "inverseSelection": False,
                "defaultToFirstItem": False,
            },
            "defaultDataMask": {"filterState": {"value": ["Complete"]}},
            "cascadeParentIds": [],
            "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
        },
        {
            "id": "NATIVE_FILTER-channel-level1",
            "name": "Channel level_1",
            "filterType": "filter_select",
            "type": "NATIVE_FILTER",
            "targets": [
                {"datasetId": ds_channel.id, "column": {"name": "level_1_attribution_name"}},
            ],
            "controlValues": {"enableEmptyFilter": False, "multiSelect": True, "inverseSelection": False},
            "defaultDataMask": {"filterState": {}},
            "cascadeParentIds": [],
            "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
        },
    ]

    json_metadata = {
        "native_filter_configuration": native_filters,
        "color_scheme": "supersetColors",
        "refresh_frequency": 0,
        "shared_label_colors": {},
        "default_filters": "{}",
    }

    dash = Dashboard(
        dashboard_title=DASHBOARD_TITLE,
        slug="monthly-transacting-users",
        published=True,
        position_json=json.dumps(position),
        json_metadata=json.dumps(json_metadata),
    )
    dash.slices = db.session.query(Slice).filter(Slice.id.in_(slice_ids)).all()
    db.session.add(dash)
    db.session.commit()

    print(f"\ndashboard id={dash.id} slug={dash.slug}")
    print(f"open: http://localhost:8088/superset/dashboard/{dash.slug}/")
