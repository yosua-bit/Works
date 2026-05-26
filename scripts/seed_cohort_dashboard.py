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

    DASHBOARD_TITLE = "Accommodation Cohort Analysis"
    DATASET_NAME = "accommodation_cohort_monthly"

    chart_names = [
        "Cohort - Active Users 365d (latest)",
        "Cohort - Retained 365d (latest)",
        "Cohort - Resurrected 365d (latest)",
        "Cohort - Churned 365d (latest)",
        "Cohort - Active Users 90d (latest)",
        "Cohort - Retained 90d (latest)",
        "Cohort - Resurrected 90d (latest)",
        "Cohort - Churned 90d (latest)",
        "Cohort - 365d Components Trend",
        "Cohort - 90d Components Trend",
        "Cohort - Retention Rate Trend (90d vs 365d)",
        "Cohort - Side-by-side Comparison (last 6 months)",
    ]

    # Idempotent cleanup
    for d in db.session.query(Dashboard).filter_by(dashboard_title=DASHBOARD_TITLE).all():
        db.session.delete(d)
    for s in db.session.query(Slice).filter(Slice.slice_name.in_(chart_names)).all():
        db.session.delete(s)
    for t in db.session.query(SqlaTable).filter(SqlaTable.table_name == DATASET_NAME).all():
        db.session.delete(t)
    db.session.commit()

    # Cohort dataset SQL — dry-runs at ~430 MB; 24h Redis cached.
    # Computes 90d AND 365d rolling-window cohort buckets for last 24 month-end snapshots.
    # Identity guaranteed: active = new + retained + resurrected (verified at dry-run).
    cohort_sql = """
WITH
user_dates AS (
  SELECT DISTINCT account_id, payment_jakarta_date AS d
  FROM `prod-datarangers.data_mart.accommodation_user_summary_daily`
  WHERE payment_jakarta_date >= DATE_SUB(CURRENT_DATE('Asia/Jakarta'), INTERVAL 48 MONTH)
    AND account_id IS NOT NULL
),
user_first AS (
  SELECT account_id, MIN(d) AS first_d
  FROM user_dates
  GROUP BY 1
),
snapshots AS (
  SELECT snapshot_date, window_days,
         DATE_SUB(snapshot_date, INTERVAL window_days DAY) AS current_start,
         DATE_SUB(snapshot_date, INTERVAL 2 * window_days DAY) AS prior_start
  FROM UNNEST(GENERATE_DATE_ARRAY(
         DATE_TRUNC(DATE_SUB(CURRENT_DATE('Asia/Jakarta'), INTERVAL 23 MONTH), MONTH),
         DATE_TRUNC(CURRENT_DATE('Asia/Jakarta'), MONTH),
         INTERVAL 1 MONTH
       )) AS snapshot_date,
       UNNEST([90, 365]) AS window_days
),
user_cohort_status AS (
  SELECT
    s.snapshot_date, s.window_days,
    ud.account_id,
    MAX(IF(ud.d >= s.current_start AND ud.d <= s.snapshot_date, 1, 0)) AS in_current,
    MAX(IF(ud.d >= s.prior_start AND ud.d < s.current_start, 1, 0)) AS in_prior
  FROM snapshots s
  JOIN user_dates ud
    ON ud.d >= s.prior_start AND ud.d <= s.snapshot_date
  GROUP BY 1, 2, 3
)
SELECT
  ucs.snapshot_date,
  ucs.window_days,
  CAST(ucs.window_days AS STRING) AS window_label,
  COUNTIF(ucs.in_current=1) AS active_users,
  COUNTIF(ucs.in_current=1 AND uf.first_d >= DATE_SUB(ucs.snapshot_date, INTERVAL ucs.window_days DAY)) AS new_users,
  COUNTIF(ucs.in_current=1 AND ucs.in_prior=1) AS retained_users,
  COUNTIF(ucs.in_current=1 AND ucs.in_prior=0 AND uf.first_d < DATE_SUB(ucs.snapshot_date, INTERVAL 2*ucs.window_days DAY)) AS resurrected_users,
  COUNTIF(ucs.in_current=0 AND ucs.in_prior=1) AS churned_users,
  COUNTIF(ucs.in_prior=1) AS prior_active_users
FROM user_cohort_status ucs
LEFT JOIN user_first uf USING(account_id)
GROUP BY 1, 2, 3
""".strip()

    ds = SqlaTable(
        database=bq,
        table_name=DATASET_NAME,
        sql=cohort_sql,
        is_sqllab_view=False,
        main_dttm_col="snapshot_date",
        cache_timeout=60 * 60 * 24,
    )
    ds.columns = [
        TableColumn(column_name="snapshot_date", type="DATE", is_dttm=True, groupby=True, filterable=True),
        TableColumn(column_name="window_days", type="INTEGER", groupby=True, filterable=True),
        TableColumn(column_name="window_label", type="STRING", groupby=True, filterable=True),
        TableColumn(column_name="active_users", type="INTEGER", groupby=False, filterable=True),
        TableColumn(column_name="new_users", type="INTEGER", groupby=False, filterable=True),
        TableColumn(column_name="retained_users", type="INTEGER", groupby=False, filterable=True),
        TableColumn(column_name="resurrected_users", type="INTEGER", groupby=False, filterable=True),
        TableColumn(column_name="churned_users", type="INTEGER", groupby=False, filterable=True),
        TableColumn(column_name="prior_active_users", type="INTEGER", groupby=False, filterable=True),
    ]
    ds.metrics = [
        SqlMetric(metric_name="active", verbose_name="Active Users",
                  expression="SUM(active_users)"),
        SqlMetric(metric_name="new_users_m", verbose_name="New Users",
                  expression="SUM(new_users)"),
        SqlMetric(metric_name="retained", verbose_name="Retained Users",
                  expression="SUM(retained_users)"),
        SqlMetric(metric_name="resurrected", verbose_name="Resurrected Users",
                  expression="SUM(resurrected_users)"),
        SqlMetric(metric_name="churned", verbose_name="Churned Users",
                  expression="SUM(churned_users)"),
        SqlMetric(metric_name="retention_rate", verbose_name="Retention Rate",
                  d3format=".1%",
                  expression="SAFE_DIVIDE(SUM(retained_users), SUM(prior_active_users))"),
        SqlMetric(metric_name="churn_rate", verbose_name="Churn Rate",
                  d3format=".1%",
                  expression="SAFE_DIVIDE(SUM(churned_users), SUM(prior_active_users))"),
    ]
    db.session.add(ds)
    db.session.flush()
    print(f"created dataset id={ds.id}")

    # Latest snapshot = current month-start (e.g., 2026-05-01)
    LATEST_RANGE = (
        "DATETRUNC(DATETIME('today'), month) : "
        "DATEADD(DATETRUNC(DATETIME('today'), month), 1, day)"
    )
    TREND_RANGE = (
        "DATEADD(DATETRUNC(DATETIME('today'), month), -23, month) : "
        "DATEADD(DATETRUNC(DATETIME('today'), month), 1, day)"
    )

    def w_filter(window: int):
        return [{
            "expressionType": "SIMPLE",
            "subject": "window_days",
            "operator": "==",
            "comparator": str(window),
            "clause": "WHERE",
            "filterOptionName": f"window_{window}",
        }]

    base = {"datasource": f"{ds.id}__table", "granularity_sqla": "snapshot_date"}

    chart_specs = [
        # ---- Row 1: 365d KPIs (primary window) ----
        {
            "name": "Cohort - Active Users 365d (latest)",
            "viz_type": "big_number_total",
            "params": {
                "time_range": LATEST_RANGE,
                "metric": "active",
                "adhoc_filters": w_filter(365),
                "y_axis_format": "SMART_NUMBER",
                "subheader": "Unique accommodation users with ≥1 booking in the last 365 days, as of the latest month-end snapshot. The strategic 'active customer base' for OTA.",
            },
        },
        {
            "name": "Cohort - Retained 365d (latest)",
            "viz_type": "big_number_total",
            "params": {
                "time_range": LATEST_RANGE,
                "metric": "retention_rate",
                "adhoc_filters": w_filter(365),
                "y_axis_format": ".1%",
                "subheader": "Annual retention rate = retained / (retained + churned). What % of users active in the prior 365d window are still active in the current 365d window.",
            },
        },
        {
            "name": "Cohort - Resurrected 365d (latest)",
            "viz_type": "big_number_total",
            "params": {
                "time_range": LATEST_RANGE,
                "metric": "resurrected",
                "adhoc_filters": w_filter(365),
                "y_axis_format": "SMART_NUMBER",
                "subheader": "Users active in last 365d, NOT active in the prior 365d window, but had at least one earlier transaction. The 'won back from dormancy' bucket.",
            },
        },
        {
            "name": "Cohort - Churned 365d (latest)",
            "viz_type": "big_number_total",
            "params": {
                "time_range": LATEST_RANGE,
                "metric": "churn_rate",
                "adhoc_filters": w_filter(365),
                "y_axis_format": ".1%",
                "subheader": "Annual churn rate = churned / (retained + churned). What % of users from the prior 365d window did NOT transact in the current 365d window — this is real attrition, not the MoM gap.",
            },
        },
        # ---- Row 2: 90d KPIs (operational window) ----
        {
            "name": "Cohort - Active Users 90d (latest)",
            "viz_type": "big_number_total",
            "params": {
                "time_range": LATEST_RANGE,
                "metric": "active",
                "adhoc_filters": w_filter(90),
                "y_axis_format": "SMART_NUMBER",
                "subheader": "Unique accommodation users with ≥1 booking in the last 90 days. Operational signal — quarterly cadence.",
            },
        },
        {
            "name": "Cohort - Retained 90d (latest)",
            "viz_type": "big_number_total",
            "params": {
                "time_range": LATEST_RANGE,
                "metric": "retention_rate",
                "adhoc_filters": w_filter(90),
                "y_axis_format": ".1%",
                "subheader": "Quarterly retention rate. Lower than 365d retention is expected (tighter window = harder to be 'retained').",
            },
        },
        {
            "name": "Cohort - Resurrected 90d (latest)",
            "viz_type": "big_number_total",
            "params": {
                "time_range": LATEST_RANGE,
                "metric": "resurrected",
                "adhoc_filters": w_filter(90),
                "y_axis_format": "SMART_NUMBER",
                "subheader": "Users active in last 90d, NOT in the prior 90d, but transacted before. Most of this is the normal OTA cadence (~3-6 month inter-trip gap), not true reactivation.",
            },
        },
        {
            "name": "Cohort - Churned 90d (latest)",
            "viz_type": "big_number_total",
            "params": {
                "time_range": LATEST_RANGE,
                "metric": "churn_rate",
                "adhoc_filters": w_filter(90),
                "y_axis_format": ".1%",
                "subheader": "Quarterly churn rate. Expect much higher than 365d churn — most 'churned' here will return in the next 1-2 quarters as part of normal travel cadence.",
            },
        },
        # ---- Trends ----
        {
            "name": "Cohort - 365d Components Trend",
            "viz_type": "echarts_timeseries_bar",
            "params": {
                "time_range": TREND_RANGE,
                "x_axis": "snapshot_date",
                "time_grain_sqla": "P1M",
                "metrics": ["new_users_m", "retained", "resurrected"],
                "groupby": [],
                "adhoc_filters": w_filter(365),
                "row_limit": 10000,
                "show_legend": True,
                "stack": "Stack",
                "y_axis_format": "SMART_NUMBER",
                "x_axis_title": "Snapshot month-end",
                "y_axis_title": "Active users (stacked: new + retained + resurrected)",
                "rich_tooltip": True,
                "subheader": "Each bar's total = active users in the trailing 365 days, decomposed into acquisition (new) + retention (retained from prior year) + reactivation (resurrected from dormancy). Healthy growth = retained stack expanding faster than new shrinks.",
            },
        },
        {
            "name": "Cohort - 90d Components Trend",
            "viz_type": "echarts_timeseries_bar",
            "params": {
                "time_range": TREND_RANGE,
                "x_axis": "snapshot_date",
                "time_grain_sqla": "P1M",
                "metrics": ["new_users_m", "retained", "resurrected"],
                "groupby": [],
                "adhoc_filters": w_filter(90),
                "row_limit": 10000,
                "show_legend": True,
                "stack": "Stack",
                "y_axis_format": "SMART_NUMBER",
                "x_axis_title": "Snapshot month-end",
                "y_axis_title": "Active users (stacked)",
                "rich_tooltip": True,
                "subheader": "Same decomposition but on a 90-day window. The 'resurrected' bucket here dominates — most OTA users have a 3-6 month inter-trip gap so they cycle in and out of the 90d window naturally.",
            },
        },
        {
            "name": "Cohort - Retention Rate Trend (90d vs 365d)",
            "viz_type": "echarts_timeseries_line",
            "params": {
                "time_range": TREND_RANGE,
                "x_axis": "snapshot_date",
                "time_grain_sqla": "P1M",
                "metrics": ["retention_rate"],
                "groupby": ["window_label"],
                "row_limit": 10000,
                "show_legend": True,
                "y_axis_format": ".1%",
                "x_axis_title": "Snapshot month-end",
                "y_axis_title": "Retention rate",
                "rich_tooltip": True,
                "subheader": "Two lines: 90d retention (more volatile, lower) and 365d retention (more stable, higher). 365d is the strategic signal — sustained decline is real attrition. Cross over = something's structurally changing.",
            },
        },
        {
            "name": "Cohort - Side-by-side Comparison (last 6 months)",
            "viz_type": "table",
            "params": {
                "time_range": (
                    "DATEADD(DATETRUNC(DATETIME('today'), month), -5, month) : "
                    "DATEADD(DATETRUNC(DATETIME('today'), month), 1, day)"
                ),
                "query_mode": "aggregate",
                "groupby": ["snapshot_date", "window_label"],
                "metrics": ["active", "new_users_m", "retained", "resurrected", "churned",
                            "retention_rate", "churn_rate"],
                "row_limit": 50,
                "order_desc": True,
                "include_search": False,
                "show_cell_bars": False,
                "page_length": 0,
                "subheader": "Numbers side-by-side: last 6 snapshots × 2 windows. Sanity-check: 365d 'active' should be 2-3x the 90d 'active' (longer window catches more travelers). Use this to pick which window your team rallies around.",
            },
        },
    ]

    slice_ids = []
    for spec in chart_specs:
        params = {**base, "viz_type": spec["viz_type"], **spec["params"]}
        chart = Slice(
            slice_name=spec["name"],
            viz_type=spec["viz_type"],
            datasource_type="table",
            datasource_id=ds.id,
            datasource_name=ds.table_name,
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
            "type": "GRID", "id": "GRID_ID",
            "parents": ["ROOT_ID"],
            "children": [
                "HEADER-1", "MARKDOWN-1",
                "ROW-365K", "ROW-90K",
                "ROW-365T", "ROW-90T",
                "ROW-RET", "ROW-TABLE",
            ],
        },
        "HEADER-1": {
            "type": "HEADER", "id": "HEADER-1",
            "parents": ["ROOT_ID", "GRID_ID"],
            "meta": {
                "text": "Accommodation Cohort Analysis — 90d & 365d Rolling Windows",
                "headerSize": "LARGE_HEADER",
                "background": "BACKGROUND_TRANSPARENT",
            },
        },
        "MARKDOWN-1": {
            "type": "MARKDOWN", "id": "MARKDOWN-1",
            "parents": ["ROOT_ID", "GRID_ID"],
            "meta": {
                "width": 12, "height": 24,
                "code": (
                    "**Source:** `prod-datarangers.data_mart.accommodation_user_summary_daily` "
                    "(fresh through today, 9.5 GB partitioned + clustered on account_id). "
                    "Dataset rebuilds last 24 month-end snapshots × 2 windows × all accommodation transactors over the last 4 years. "
                    "~430 MB scan per refresh; 24h Redis cache.\n\n"
                    "**Why two windows?** OTA users don't book monthly. Monthly-grain retention (in the companion `Monthly Transacting Users` dashboard) misclassifies normal inter-trip gaps as 'churn'. Two rolling windows give better signal:\n\n"
                    "- **365-day (annual) — strategic:** Captures the typical traveler who books 1-2x/year (Lebaran, year-end, summer). Use this for board-level customer-base health.\n"
                    "- **90-day (quarterly) — operational:** Higher-frequency segment. Use for shorter feedback loops on retention initiatives, but expect more volatility.\n\n"
                    "**Definitions (W = window length in days):**\n"
                    "- **Active** = ≥1 booking in [M − W, M]\n"
                    "- **New** = first-ever booking falls in [M − W, M]\n"
                    "- **Retained** = active in [M − W, M] **AND** active in [M − 2W, M − W]\n"
                    "- **Resurrected** = active in [M − W, M], **not** in [M − 2W, M − W], but had a booking before M − 2W\n"
                    "- **Churned** = active in [M − 2W, M − W], **not** in [M − W, M]\n"
                    "- **Retention rate** = retained / (retained + churned) = % of prior-window active who returned\n\n"
                    "Identity: `active = new + retained + resurrected` holds exactly (verified at dry-run, diff=0 across all 48 snapshot×window combos).\n"
                ),
            },
        },
        "ROW-365K": {"type": "ROW", "id": "ROW-365K",
                     "parents": ["ROOT_ID", "GRID_ID"],
                     "children": [uuids[0], uuids[1], uuids[2], uuids[3]],
                     "meta": {"background": "BACKGROUND_TRANSPARENT"}},
        "ROW-90K":  {"type": "ROW", "id": "ROW-90K",
                     "parents": ["ROOT_ID", "GRID_ID"],
                     "children": [uuids[4], uuids[5], uuids[6], uuids[7]],
                     "meta": {"background": "BACKGROUND_TRANSPARENT"}},
        "ROW-365T": {"type": "ROW", "id": "ROW-365T",
                     "parents": ["ROOT_ID", "GRID_ID"],
                     "children": [uuids[8]],
                     "meta": {"background": "BACKGROUND_TRANSPARENT"}},
        "ROW-90T":  {"type": "ROW", "id": "ROW-90T",
                     "parents": ["ROOT_ID", "GRID_ID"],
                     "children": [uuids[9]],
                     "meta": {"background": "BACKGROUND_TRANSPARENT"}},
        "ROW-RET":  {"type": "ROW", "id": "ROW-RET",
                     "parents": ["ROOT_ID", "GRID_ID"],
                     "children": [uuids[10]],
                     "meta": {"background": "BACKGROUND_TRANSPARENT"}},
        "ROW-TABLE":{"type": "ROW", "id": "ROW-TABLE",
                     "parents": ["ROOT_ID", "GRID_ID"],
                     "children": [uuids[11]],
                     "meta": {"background": "BACKGROUND_TRANSPARENT"}},
    }

    layout_meta = [
        ("ROW-365K", 3, 45),  # 0 active 365
        ("ROW-365K", 3, 45),  # 1 retention 365
        ("ROW-365K", 3, 45),  # 2 resurrected 365
        ("ROW-365K", 3, 45),  # 3 churn 365
        ("ROW-90K",  3, 45),  # 4 active 90
        ("ROW-90K",  3, 45),  # 5 retention 90
        ("ROW-90K",  3, 45),  # 6 resurrected 90
        ("ROW-90K",  3, 45),  # 7 churn 90
        ("ROW-365T", 12, 65), # 8 365d stacked trend
        ("ROW-90T",  12, 65), # 9 90d stacked trend
        ("ROW-RET",  12, 60), # 10 retention rate trend (both windows)
        ("ROW-TABLE",12, 60), # 11 comparison table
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

    # Native filters: snapshot range only. window_days is fixed per chart via adhoc filter.
    native_filters = [
        {
            "id": "NATIVE_FILTER-snapshot-range",
            "name": "Snapshot range",
            "filterType": "filter_time",
            "type": "NATIVE_FILTER",
            "targets": [{}],
            "controlValues": {"enableEmptyFilter": False},
            "defaultDataMask": {"filterState": {}},
            "cascadeParentIds": [],
            "scope": {"rootPath": ["ROOT_ID"], "excluded": slice_ids},  # don't override chart-level time_ranges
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
        slug="accommodation-cohort",
        published=True,
        position_json=json.dumps(position),
        json_metadata=json.dumps(json_metadata),
    )
    dash.slices = db.session.query(Slice).filter(Slice.id.in_(slice_ids)).all()
    db.session.add(dash)
    db.session.commit()

    print(f"\ndashboard id={dash.id} slug={dash.slug}")
    print(f"open: http://localhost:8088/superset/dashboard/{dash.slug}/")
