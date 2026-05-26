import json
from superset.app import create_app

app = create_app()

# ============================================================================
# Funnel Search -> Purchase CVR chart + dashboard with native filters.
#
# Two virtual datasets:
#   1. funnel_search_to_purchase_daily  - Jinja-templated, drives the chart.
#      Attribution: search-event-side dims; purchase must occur within 1 day.
#      Cost: 7d ~50 GB / $0.31, 30d ~197 GB / $1.23, ~60d hits 500 GB cap.
#   2. funnel_dim_values_recent         - non-templated, last 7d distinct dim
#      values. Populates native filter dropdowns. ~23 GB / $0.15, 24h cached.
#
# Dashboard "Search → Purchase CVR" wraps the chart + 10 native filters
# (one per dim). Each filter targets BOTH datasets so the dropdown populates
# from the lookup dataset, while the filter applies to the chart's dataset.
# ============================================================================

CHART_NAME = "Search -> Purchase CVR (visitor-level, 1-day window)"
DATASET_NAME = "funnel_search_to_purchase_daily"
LOOKUP_NAME = "funnel_dim_values_recent"
DASHBOARD_TITLE = "Search → Purchase CVR"
DASHBOARD_SLUG = "funnel-search-to-purchase"

# Order matters: this is the order filters appear in the dashboard sidebar.
BREAKDOWN_DIMS = [
    ("utm_source_name",   "UTM Source"),
    ("utm_medium_name",   "UTM Medium"),
    ("utm_campaign_name", "UTM Campaign"),
    ("vertical_name",     "Vertical"),
    ("platform_name",     "Platform"),
    ("device_os_name",    "Device OS"),
    ("user_country_name", "User Country"),
    ("user_region_name",  "User Region"),
    ("search_type_name",  "Search Type"),
    ("data_source_name",  "Data Source"),
]

DATASET_SQL = """
WITH events AS (
  SELECT
    event_date,
    visitor_id,
    LOWER(event_category_name) AS event_category,
    COALESCE(utm_source_name, 'none')   AS utm_source_name,
    COALESCE(utm_medium_name, 'none')   AS utm_medium_name,
    COALESCE(utm_campaign_name, 'none') AS utm_campaign_name,
    LOWER(vertical_name)                 AS vertical_name,
    platform_name,
    device_os_name,
    user_country_name,
    user_region_name,
    search_type_name,
    data_source_name
  FROM `prod-datarangers.data_warehouse.fact_event_property`
  WHERE event_date BETWEEN DATE('{{ from_dttm }}') AND DATE('{{ to_dttm }}')
    AND data_source_name IN ('amplitude', 'mixpanel')
    AND LOWER(vertical_name) IN ('hotel', 'nha')
    AND LOWER(event_category_name) IN ('searchloaded', 'purchase')
    AND visitor_id IS NOT NULL
),
search_events AS (
  SELECT *
  FROM events
  WHERE event_category = 'searchloaded'
    AND event_date <= DATE_SUB(DATE('{{ to_dttm }}'), INTERVAL 1 DAY)
),
purchase_events AS (
  SELECT event_date, visitor_id
  FROM events
  WHERE event_category = 'purchase'
)
SELECT
  s.event_date,
  s.utm_source_name,
  s.utm_medium_name,
  s.utm_campaign_name,
  s.vertical_name,
  s.platform_name,
  s.device_os_name,
  s.user_country_name,
  s.user_region_name,
  s.search_type_name,
  s.data_source_name,
  COUNT(DISTINCT s.visitor_id) AS searchers,
  COUNT(DISTINCT IF(p.visitor_id IS NOT NULL, s.visitor_id, NULL)) AS purchasers
FROM search_events s
LEFT JOIN purchase_events p
  ON s.visitor_id = p.visitor_id
  AND p.event_date BETWEEN s.event_date AND DATE_ADD(s.event_date, INTERVAL 1 DAY)
GROUP BY
  s.event_date,
  s.utm_source_name, s.utm_medium_name, s.utm_campaign_name,
  s.vertical_name, s.platform_name, s.device_os_name,
  s.user_country_name, s.user_region_name,
  s.search_type_name, s.data_source_name
""".strip()

# Last 7d distinct dim combos. Non-templated so filter dropdowns can query it
# without time-range context. Cached 24h.
LOOKUP_SQL = """
SELECT
  COALESCE(utm_source_name, 'none')   AS utm_source_name,
  COALESCE(utm_medium_name, 'none')   AS utm_medium_name,
  COALESCE(utm_campaign_name, 'none') AS utm_campaign_name,
  LOWER(vertical_name)                 AS vertical_name,
  platform_name,
  device_os_name,
  user_country_name,
  user_region_name,
  search_type_name,
  data_source_name
FROM `prod-datarangers.data_warehouse.fact_event_property`
WHERE event_date BETWEEN DATE_SUB(CURRENT_DATE('Asia/Jakarta'), INTERVAL 7 DAY)
                     AND CURRENT_DATE('Asia/Jakarta')
  AND data_source_name IN ('amplitude', 'mixpanel')
  AND LOWER(vertical_name) IN ('hotel', 'nha')
GROUP BY ALL
""".strip()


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

    # ---- Idempotent cleanup ------------------------------------------------
    for d in db.session.query(Dashboard).filter_by(dashboard_title=DASHBOARD_TITLE).all():
        db.session.delete(d)
    for s in db.session.query(Slice).filter_by(slice_name=CHART_NAME).all():
        db.session.delete(s)
    for t in db.session.query(SqlaTable).filter(SqlaTable.table_name.in_([DATASET_NAME, LOOKUP_NAME])).all():
        db.session.delete(t)
    db.session.commit()

    # ---- Main dataset (chart) ---------------------------------------------
    ds = SqlaTable(
        database=bq,
        table_name=DATASET_NAME,
        sql=DATASET_SQL,
        is_sqllab_view=False,
        main_dttm_col="event_date",
        cache_timeout=60 * 60 * 24,
    )
    ds.columns = [
        TableColumn(column_name="event_date", type="DATE", is_dttm=True,
                    groupby=True, filterable=True),
        *[
            TableColumn(column_name=name, type="STRING",
                        groupby=True, filterable=True)
            for name, _ in BREAKDOWN_DIMS
        ],
        TableColumn(column_name="searchers",  type="INTEGER",
                    groupby=False, filterable=True),
        TableColumn(column_name="purchasers", type="INTEGER",
                    groupby=False, filterable=True),
    ]
    ds.metrics = [
        SqlMetric(metric_name="searchers",
                  expression="SUM(searchers)",
                  verbose_name="Searchers"),
        SqlMetric(metric_name="purchasers",
                  expression="SUM(purchasers)",
                  verbose_name="Purchasers"),
        SqlMetric(metric_name="cvr_search_to_purchase",
                  expression="SAFE_DIVIDE(SUM(purchasers), SUM(searchers))",
                  verbose_name="CVR (search -> purchase, 1d)",
                  d3format=".2%"),
    ]
    db.session.add(ds)
    db.session.flush()
    print(f"created main dataset id={ds.id}")

    # ---- Lookup dataset (filter dropdowns) --------------------------------
    lookup_ds = SqlaTable(
        database=bq,
        table_name=LOOKUP_NAME,
        sql=LOOKUP_SQL,
        is_sqllab_view=False,
        cache_timeout=60 * 60 * 24,
    )
    lookup_ds.columns = [
        TableColumn(column_name=name, type="STRING",
                    groupby=True, filterable=True)
        for name, _ in BREAKDOWN_DIMS
    ]
    db.session.add(lookup_ds)
    db.session.flush()
    print(f"created lookup dataset id={lookup_ds.id}")

    # ---- Chart -------------------------------------------------------------
    chart_params = {
        "datasource": f"{ds.id}__table",
        "viz_type": "echarts_timeseries_line",
        "x_axis": "event_date",
        "time_grain_sqla": "P1D",
        "metrics": ["cvr_search_to_purchase"],
        "groupby": [],
        "adhoc_filters": [
            {
                "expressionType": "SIMPLE",
                "subject": "event_date",
                "operator": "TEMPORAL_RANGE",
                "comparator": "Last 30 days",
                "clause": "WHERE",
            }
        ],
        "row_limit": 10_000,
        "y_axis_format": ".2%",
        "rich_tooltip": True,
        "show_legend": True,
        "color_scheme": "supersetColors",
        "comparison_type": "values",
    }

    chart = Slice(
        slice_name=CHART_NAME,
        viz_type="echarts_timeseries_line",
        datasource_type="table",
        datasource_id=ds.id,
        datasource_name=ds.table_name,
        params=json.dumps(chart_params),
    )
    db.session.add(chart)
    db.session.flush()
    print(f"created chart id={chart.id}")

    # ---- Native filters: one per dim --------------------------------------
    # First target = lookup dataset (populates dropdown without needing time range).
    # Second target = main dataset (where the filter actually applies to the chart).
    native_filters = []
    for col_name, display_name in BREAKDOWN_DIMS:
        native_filters.append({
            "id": f"NATIVE_FILTER-{col_name}",
            "name": display_name,
            "filterType": "filter_select",
            "type": "NATIVE_FILTER",
            "targets": [
                {"datasetId": lookup_ds.id, "column": {"name": col_name}},
                {"datasetId": ds.id,        "column": {"name": col_name}},
            ],
            "controlValues": {
                "enableEmptyFilter": False,
                "multiSelect": True,
                "inverseSelection": False,
                "searchAllOptions": False,
            },
            "defaultDataMask": {"filterState": {}},
            "cascadeParentIds": [],
            "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
        })

    # Time-range filter (native) — overrides the chart's default 30d window.
    native_filters.append({
        "id": "NATIVE_FILTER-time-range",
        "name": "Time range",
        "filterType": "filter_time",
        "type": "NATIVE_FILTER",
        "targets": [{}],
        "controlValues": {"enableEmptyFilter": False},
        "defaultDataMask": {
            "filterState": {"value": "Last 30 days"},
        },
        "cascadeParentIds": [],
        "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
    })

    json_metadata = {
        "native_filter_configuration": native_filters,
        "color_scheme": "supersetColors",
        "refresh_frequency": 0,
        "shared_label_colors": {},
        "default_filters": "{}",
    }

    dash = Dashboard(
        dashboard_title=DASHBOARD_TITLE,
        slug=DASHBOARD_SLUG,
        published=True,
        json_metadata=json.dumps(json_metadata),
    )
    dash.slices = [chart]
    db.session.add(dash)
    db.session.commit()
    print(f"created dashboard id={dash.id} slug={dash.slug}")
    print(f"open: http://localhost:8088/superset/dashboard/{dash.slug}/")
