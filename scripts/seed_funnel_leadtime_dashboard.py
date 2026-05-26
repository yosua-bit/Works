import json
import uuid
from superset.app import create_app

app = create_app()

# ============================================================================
# Search -> PDP -> Purchase CVR funnel, segmented by lead-time bucket.
#
# Two virtual datasets:
#   1. funnel_leadtime_daily  (event-side, Jinja-templated)
#      Per (event_date, bucket, dims): searchers, pdp_viewers, purchasers.
#      Lead-time bucket is fixed at SEARCH event time. 7-day forward window
#      for PDP and purchase attribution.
#   2. orders_leadtime_daily  (order-side, Jinja-templated)
#      Per (payment_date, bucket, dims): orders, room_nights, gbv.
#      Bucket = checkin_date - payment_date (no 'Now' here — orders are
#      day-grain, no event hour).
#
# Lookup datasets for filter dropdowns (non-templated).
#
# Buckets (event side):
#   Now      = check_in_date = event_date - 1 AND HOUR(visit_dttm) in 0..2
#   Same Day = check_in_date = event_date
#   +1..+7   = check_in_date - event_date = 1..7
#   >+7      = check_in_date - event_date >= 8
# ============================================================================

DATASET_NAME = "funnel_leadtime_daily"
LOOKUP_NAME = "funnel_leadtime_dims"
ORDERS_NAME = "orders_leadtime_daily"
ORDERS_LOOKUP = "orders_leadtime_dims"

DASHBOARD_TITLE = "Search → PDP → Purchase CVR by Lead Time"
DASHBOARD_SLUG = "funnel-leadtime"

# Shared bucket-order CASE expression (string for SQL embedding).
# Order: Now=0, Same Day=1, +1=2, +2=3, ..., +7=8, >+7=9
BUCKET_CASE_EVENT = """
CASE
  WHEN calendar_diff = -1 AND event_hour BETWEEN 0 AND 2 THEN 'Now'
  WHEN calendar_diff = 0  THEN 'Same Day'
  WHEN calendar_diff = 1  THEN '+1'
  WHEN calendar_diff = 2  THEN '+2'
  WHEN calendar_diff = 3  THEN '+3'
  WHEN calendar_diff = 4  THEN '+4'
  WHEN calendar_diff = 5  THEN '+5'
  WHEN calendar_diff = 6  THEN '+6'
  WHEN calendar_diff = 7  THEN '+7'
  WHEN calendar_diff >= 8 THEN '>+7'
END
""".strip()

BUCKET_ORDER_EVENT = """
CASE
  WHEN calendar_diff = -1 AND event_hour BETWEEN 0 AND 2 THEN 0
  WHEN calendar_diff = 0  THEN 1
  WHEN calendar_diff BETWEEN 1 AND 7 THEN 1 + calendar_diff
  WHEN calendar_diff >= 8 THEN 9
END
""".strip()

BUCKET_CASE_ORDER = """
CASE
  WHEN DATE_DIFF(checkin_date, payment_jakarta_date, DAY) = 0  THEN 'Same Day'
  WHEN DATE_DIFF(checkin_date, payment_jakarta_date, DAY) = 1  THEN '+1'
  WHEN DATE_DIFF(checkin_date, payment_jakarta_date, DAY) = 2  THEN '+2'
  WHEN DATE_DIFF(checkin_date, payment_jakarta_date, DAY) = 3  THEN '+3'
  WHEN DATE_DIFF(checkin_date, payment_jakarta_date, DAY) = 4  THEN '+4'
  WHEN DATE_DIFF(checkin_date, payment_jakarta_date, DAY) = 5  THEN '+5'
  WHEN DATE_DIFF(checkin_date, payment_jakarta_date, DAY) = 6  THEN '+6'
  WHEN DATE_DIFF(checkin_date, payment_jakarta_date, DAY) = 7  THEN '+7'
  WHEN DATE_DIFF(checkin_date, payment_jakarta_date, DAY) >= 8 THEN '>+7'
END
""".strip()

BUCKET_ORDER_ORDER = """
CASE
  WHEN DATE_DIFF(checkin_date, payment_jakarta_date, DAY) BETWEEN 0 AND 7 THEN 1 + DATE_DIFF(checkin_date, payment_jakarta_date, DAY)
  WHEN DATE_DIFF(checkin_date, payment_jakarta_date, DAY) >= 8 THEN 9
END
""".strip()

# ----------------------------------------------------------------------------
# Event-side funnel dataset (Jinja-templated)
# ----------------------------------------------------------------------------
DATASET_SQL = f"""
WITH base AS (
  SELECT
    event_date,
    visitor_id,
    visit_datetime,
    LOWER(event_category_name) AS event_category,
    apps_screen_name,
    COALESCE(utm_source_name, 'none') AS utm_source_name,
    LOWER(vertical_name) AS vertical_name,
    platform_name,
    COALESCE(SAFE_CAST(REGEXP_EXTRACT(lead_time, r'^(-?\\d+) days') AS INT64), 0) AS lt_days,
    COALESCE(SAFE_CAST(REGEXP_EXTRACT(lead_time, r'(-?\\d+) hours\\s*$') AS INT64), 0) AS lt_hours,
    lead_time
  FROM `prod-datarangers.data_warehouse.fact_event_property`
  WHERE event_date BETWEEN DATE('{{{{ from_dttm }}}}') AND DATE('{{{{ to_dttm }}}}')
    AND data_source_name IN ('amplitude', 'mixpanel')
    AND LOWER(vertical_name) IN ('hotel', 'nha')
    AND visitor_id IS NOT NULL
    AND (
      (LOWER(event_category_name) = 'searchloaded' AND apps_screen_name IN ('hotelsearchresult','nhasearchresult'))
      OR (LOWER(event_category_name) = 'pageloaded' AND apps_screen_name IN ('hoteldetail','nhadetail'))
      OR LOWER(event_category_name) = 'purchase'
    )
),
search_bucketed AS (
  SELECT
    event_date, visitor_id, visit_datetime,
    utm_source_name, vertical_name, platform_name,
    DATE_DIFF(
      DATE(DATETIME_ADD(DATETIME_ADD(visit_datetime, INTERVAL lt_days DAY), INTERVAL lt_hours HOUR)),
      event_date, DAY
    ) AS calendar_diff,
    EXTRACT(HOUR FROM visit_datetime) AS event_hour
  FROM base
  WHERE event_category = 'searchloaded'
    AND lead_time IS NOT NULL
    AND event_date <= DATE_SUB(DATE('{{{{ to_dttm }}}}'), INTERVAL 7 DAY)
),
search_labeled AS (
  SELECT
    event_date, visitor_id,
    utm_source_name, vertical_name, platform_name,
    {BUCKET_CASE_EVENT} AS lead_time_bucket,
    {BUCKET_ORDER_EVENT} AS lead_time_bucket_order
  FROM search_bucketed
),
pdp_events AS (
  SELECT event_date, visitor_id
  FROM base
  WHERE event_category = 'pageloaded'
),
purchase_events AS (
  SELECT event_date, visitor_id
  FROM base
  WHERE event_category = 'purchase'
)
SELECT
  s.event_date,
  s.lead_time_bucket,
  s.lead_time_bucket_order,
  s.utm_source_name,
  s.vertical_name,
  s.platform_name,
  COUNT(DISTINCT s.visitor_id) AS searchers,
  COUNT(DISTINCT IF(p.visitor_id IS NOT NULL, s.visitor_id, NULL)) AS pdp_viewers,
  COUNT(DISTINCT IF(pur.visitor_id IS NOT NULL, s.visitor_id, NULL)) AS purchasers
FROM search_labeled s
LEFT JOIN pdp_events p
  ON s.visitor_id = p.visitor_id
  AND p.event_date BETWEEN s.event_date AND DATE_ADD(s.event_date, INTERVAL 7 DAY)
LEFT JOIN purchase_events pur
  ON s.visitor_id = pur.visitor_id
  AND pur.event_date BETWEEN s.event_date AND DATE_ADD(s.event_date, INTERVAL 7 DAY)
WHERE s.lead_time_bucket IS NOT NULL
GROUP BY ALL
""".strip()

# Event-side lookup dataset — last 7d distinct dim combos, non-templated.
LOOKUP_SQL = """
SELECT DISTINCT
  COALESCE(utm_source_name, 'none') AS utm_source_name,
  LOWER(vertical_name) AS vertical_name,
  platform_name
FROM `prod-datarangers.data_warehouse.fact_event_property`
WHERE event_date BETWEEN DATE_SUB(CURRENT_DATE('Asia/Jakarta'), INTERVAL 7 DAY)
                     AND CURRENT_DATE('Asia/Jakarta')
  AND data_source_name IN ('amplitude', 'mixpanel')
  AND LOWER(vertical_name) IN ('hotel', 'nha')
""".strip()

# ----------------------------------------------------------------------------
# Order-side dataset (Jinja-templated). Bucket = checkin - payment.
# ----------------------------------------------------------------------------
ORDERS_SQL = f"""
SELECT
  payment_jakarta_date AS order_date,
  {BUCKET_CASE_ORDER} AS lead_time_bucket,
  {BUCKET_ORDER_ORDER} AS lead_time_bucket_order,
  property_country_name AS destination_country,
  property_region_name AS destination_region,
  property_city_name AS destination_city,
  commercial_area_name,
  property_type_name,
  CAST(star_rating_score AS STRING) AS star_rating,
  CASE WHEN preferred_partner_status_flag THEN 'Preferred Partner' ELSE 'Non PP' END AS pp_flag,
  customer_type_name,
  platform_name,
  SUM(order_detail_count) AS orders,
  SUM(room_night_quantity) AS room_nights,
  SUM(total_order_amount) AS gbv
FROM `prod-datarangers.data_mart.accommodation_order_summary_daily`
WHERE payment_jakarta_date BETWEEN DATE('{{{{ from_dttm }}}}') AND DATE('{{{{ to_dttm }}}}')
  AND DATE_DIFF(checkin_date, payment_jakarta_date, DAY) >= 0
GROUP BY ALL
""".strip()

ORDERS_LOOKUP_SQL = """
SELECT DISTINCT
  property_country_name AS destination_country,
  property_region_name AS destination_region,
  property_city_name AS destination_city,
  property_type_name,
  CASE WHEN preferred_partner_status_flag THEN 'Preferred Partner' ELSE 'Non PP' END AS pp_flag,
  customer_type_name,
  platform_name
FROM `prod-datarangers.data_mart.accommodation_order_summary_daily`
WHERE payment_jakarta_date BETWEEN DATE_SUB(CURRENT_DATE('Asia/Jakarta'), INTERVAL 30 DAY)
                              AND CURRENT_DATE('Asia/Jakarta')
""".strip()


# ----------------------------------------------------------------------------
# Bucket ordering for chart axis sort.
# ----------------------------------------------------------------------------
BUCKET_ORDER_LIST = ["Now", "Same Day", "+1", "+2", "+3", "+4", "+5", "+6", "+7", ">+7"]

DEFAULT_TIME_RANGE = "2026-02-01 : 2026-05-01"  # Feb-Apr 2026, exclusive upper bound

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
    chart_names_to_purge = [
        "Funnel CVR by Lead Time (S→PDP, PDP→Purch, S→Purch)",
        "Volume by Stage and Lead Time",
        "Room-Nights × Lead Time (Order Side)",
        "Top Destinations × Lead Time (Order Side)",
    ]
    for s in db.session.query(Slice).filter(Slice.slice_name.in_(chart_names_to_purge)).all():
        db.session.delete(s)
    for t in db.session.query(SqlaTable).filter(
        SqlaTable.table_name.in_([DATASET_NAME, LOOKUP_NAME, ORDERS_NAME, ORDERS_LOOKUP])
    ).all():
        db.session.delete(t)
    db.session.commit()

    # ---- Event-side funnel dataset ----------------------------------------
    ds = SqlaTable(
        database=bq,
        table_name=DATASET_NAME,
        sql=DATASET_SQL,
        is_sqllab_view=False,
        main_dttm_col="event_date",
        cache_timeout=60 * 60 * 24,
    )
    ds.columns = [
        TableColumn(column_name="event_date", type="DATE", is_dttm=True, groupby=True, filterable=True),
        TableColumn(column_name="lead_time_bucket", type="STRING", groupby=True, filterable=True),
        TableColumn(column_name="lead_time_bucket_order", type="INTEGER", groupby=True, filterable=True),
        TableColumn(column_name="utm_source_name", type="STRING", groupby=True, filterable=True),
        TableColumn(column_name="vertical_name", type="STRING", groupby=True, filterable=True),
        TableColumn(column_name="platform_name", type="STRING", groupby=True, filterable=True),
        TableColumn(column_name="searchers", type="INTEGER", groupby=False, filterable=True),
        TableColumn(column_name="pdp_viewers", type="INTEGER", groupby=False, filterable=True),
        TableColumn(column_name="purchasers", type="INTEGER", groupby=False, filterable=True),
    ]
    ds.metrics = [
        SqlMetric(metric_name="searchers", expression="SUM(searchers)", verbose_name="Searchers"),
        SqlMetric(metric_name="pdp_viewers", expression="SUM(pdp_viewers)", verbose_name="PDP Viewers"),
        SqlMetric(metric_name="purchasers", expression="SUM(purchasers)", verbose_name="Purchasers"),
        SqlMetric(metric_name="cvr_s_pdp", expression="SAFE_DIVIDE(SUM(pdp_viewers), SUM(searchers))",
                  verbose_name="CVR Search→PDP", d3format=".2%"),
        SqlMetric(metric_name="cvr_pdp_purch", expression="SAFE_DIVIDE(SUM(purchasers), SUM(pdp_viewers))",
                  verbose_name="CVR PDP→Purchase", d3format=".2%"),
        SqlMetric(metric_name="cvr_s_purch", expression="SAFE_DIVIDE(SUM(purchasers), SUM(searchers))",
                  verbose_name="CVR Search→Purchase", d3format=".2%"),
    ]
    db.session.add(ds)
    db.session.flush()
    print(f"created funnel dataset id={ds.id}")

    # ---- Event-side lookup ------------------------------------------------
    lookup_ds = SqlaTable(
        database=bq, table_name=LOOKUP_NAME, sql=LOOKUP_SQL,
        is_sqllab_view=False, cache_timeout=60 * 60 * 24,
    )
    lookup_ds.columns = [
        TableColumn(column_name=c, type="STRING", groupby=True, filterable=True)
        for c in ["utm_source_name", "vertical_name", "platform_name"]
    ]
    db.session.add(lookup_ds)
    db.session.flush()
    print(f"created funnel lookup id={lookup_ds.id}")

    # ---- Order-side dataset -----------------------------------------------
    orders_ds = SqlaTable(
        database=bq, table_name=ORDERS_NAME, sql=ORDERS_SQL,
        is_sqllab_view=False, main_dttm_col="order_date", cache_timeout=60 * 60 * 24,
    )
    orders_ds.columns = [
        TableColumn(column_name="order_date", type="DATE", is_dttm=True, groupby=True, filterable=True),
        TableColumn(column_name="lead_time_bucket", type="STRING", groupby=True, filterable=True),
        TableColumn(column_name="lead_time_bucket_order", type="INTEGER", groupby=True, filterable=True),
        TableColumn(column_name="destination_country", type="STRING", groupby=True, filterable=True),
        TableColumn(column_name="destination_region", type="STRING", groupby=True, filterable=True),
        TableColumn(column_name="destination_city", type="STRING", groupby=True, filterable=True),
        TableColumn(column_name="commercial_area_name", type="STRING", groupby=True, filterable=True),
        TableColumn(column_name="property_type_name", type="STRING", groupby=True, filterable=True),
        TableColumn(column_name="star_rating", type="STRING", groupby=True, filterable=True),
        TableColumn(column_name="pp_flag", type="STRING", groupby=True, filterable=True),
        TableColumn(column_name="customer_type_name", type="STRING", groupby=True, filterable=True),
        TableColumn(column_name="platform_name", type="STRING", groupby=True, filterable=True),
        TableColumn(column_name="orders", type="FLOAT", groupby=False, filterable=True),
        TableColumn(column_name="room_nights", type="FLOAT", groupby=False, filterable=True),
        TableColumn(column_name="gbv", type="FLOAT", groupby=False, filterable=True),
    ]
    orders_ds.metrics = [
        SqlMetric(metric_name="orders", expression="SUM(orders)", verbose_name="Orders"),
        SqlMetric(metric_name="room_nights", expression="SUM(room_nights)", verbose_name="Room-Nights"),
        SqlMetric(metric_name="gbv", expression="SUM(gbv)", verbose_name="GBV (IDR)"),
        SqlMetric(metric_name="rn_per_order",
                  expression="SAFE_DIVIDE(SUM(room_nights), SUM(orders))",
                  verbose_name="Avg Room-Nights / Order", d3format=".2f"),
    ]
    db.session.add(orders_ds)
    db.session.flush()
    print(f"created orders dataset id={orders_ds.id}")

    # ---- Orders lookup ----------------------------------------------------
    orders_lookup = SqlaTable(
        database=bq, table_name=ORDERS_LOOKUP, sql=ORDERS_LOOKUP_SQL,
        is_sqllab_view=False, cache_timeout=60 * 60 * 24,
    )
    orders_lookup.columns = [
        TableColumn(column_name=c, type="STRING", groupby=True, filterable=True)
        for c in ["destination_country", "destination_region", "destination_city",
                  "property_type_name", "pp_flag", "customer_type_name", "platform_name"]
    ]
    db.session.add(orders_lookup)
    db.session.flush()
    print(f"created orders lookup id={orders_lookup.id}")

    # ========================================================================
    # CHARTS
    # ========================================================================
    def make_chart(name, dataset, viz_type, params):
        params = {**params, "datasource": f"{dataset.id}__table"}
        s = Slice(
            slice_name=name,
            viz_type=viz_type,
            datasource_type="table",
            datasource_id=dataset.id,
            datasource_name=dataset.table_name,
            params=json.dumps(params),
        )
        db.session.add(s)
        db.session.flush()
        return s

    # --- Chart 1: CVR funnel by bucket (3 CVR lines) ----------------------
    chart1 = make_chart(
        "Funnel CVR by Lead Time (S→PDP, PDP→Purch, S→Purch)",
        ds,
        "echarts_timeseries_bar",
        {
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "lead_time_bucket",
            "x_axis_sort_series": "name",
            "metrics": ["cvr_s_pdp", "cvr_pdp_purch", "cvr_s_purch"],
            "groupby": [],
            "adhoc_filters": [
                {"expressionType": "SIMPLE", "subject": "event_date",
                 "operator": "TEMPORAL_RANGE", "comparator": DEFAULT_TIME_RANGE, "clause": "WHERE"},
                {"expressionType": "SIMPLE", "subject": "lead_time_bucket",
                 "operator": "IN", "comparator": BUCKET_ORDER_LIST, "clause": "WHERE"},
            ],
            "row_limit": 10000,
            "y_axis_format": ".2%",
            "show_legend": True,
            "rich_tooltip": False,  # rates -> tooltip sum is misleading
            "color_scheme": "supersetColors",
            "orientation": "vertical",
            "bar_stacked": False,
        },
    )

    # --- Chart 2: Volume per stage per bucket (log scale) ------------------
    chart2 = make_chart(
        "Volume by Stage and Lead Time",
        ds,
        "echarts_timeseries_bar",
        {
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "lead_time_bucket",
            "x_axis_sort_series": "name",
            "metrics": ["searchers", "pdp_viewers", "purchasers"],
            "groupby": [],
            "adhoc_filters": [
                {"expressionType": "SIMPLE", "subject": "event_date",
                 "operator": "TEMPORAL_RANGE", "comparator": DEFAULT_TIME_RANGE, "clause": "WHERE"},
                {"expressionType": "SIMPLE", "subject": "lead_time_bucket",
                 "operator": "IN", "comparator": BUCKET_ORDER_LIST, "clause": "WHERE"},
            ],
            "row_limit": 10000,
            "logAxis": True,
            "show_legend": True,
            "rich_tooltip": True,
            "color_scheme": "supersetColors",
            "bar_stacked": False,
        },
    )

    # --- Chart 3: Room-nights per bucket (order side) ----------------------
    chart3 = make_chart(
        "Room-Nights × Lead Time (Order Side)",
        orders_ds,
        "echarts_timeseries_bar",
        {
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "lead_time_bucket",
            "x_axis_sort_series": "name",
            "metrics": ["room_nights", "orders"],
            "groupby": [],
            "adhoc_filters": [
                {"expressionType": "SIMPLE", "subject": "order_date",
                 "operator": "TEMPORAL_RANGE", "comparator": DEFAULT_TIME_RANGE, "clause": "WHERE"},
                {"expressionType": "SIMPLE", "subject": "lead_time_bucket",
                 "operator": "IN", "comparator": BUCKET_ORDER_LIST, "clause": "WHERE"},
            ],
            "row_limit": 10000,
            "show_legend": True,
            "rich_tooltip": True,
            "color_scheme": "supersetColors",
        },
    )

    # --- Chart 4: Top destinations × bucket (table, order side) ------------
    chart4 = make_chart(
        "Top Destinations × Lead Time (Order Side)",
        orders_ds,
        "table",
        {
            "viz_type": "table",
            "query_mode": "aggregate",
            "groupby": ["lead_time_bucket", "destination_city"],
            "metrics": ["orders", "room_nights"],
            "adhoc_filters": [
                {"expressionType": "SIMPLE", "subject": "order_date",
                 "operator": "TEMPORAL_RANGE", "comparator": DEFAULT_TIME_RANGE, "clause": "WHERE"},
                {"expressionType": "SIMPLE", "subject": "lead_time_bucket",
                 "operator": "IN", "comparator": BUCKET_ORDER_LIST, "clause": "WHERE"},
                {"expressionType": "SIMPLE", "subject": "destination_city",
                 "operator": "IS NOT NULL", "comparator": None, "clause": "WHERE"},
            ],
            "row_limit": 100,
            "order_by_cols": ['["orders", false]'],
            "color_scheme": "supersetColors",
            "show_cell_bars": True,
            "table_timestamp_format": "smart_date",
        },
    )

    print(f"charts created: {[c.id for c in (chart1, chart2, chart3, chart4)]}")

    # ========================================================================
    # DASHBOARD
    # ========================================================================
    # Position: 2x2 grid (4 charts), with a header + markdown intro.
    chart_uuids = [f"CHART-{uuid.uuid4().hex[:10]}" for _ in range(4)]
    charts = [chart1, chart2, chart3, chart4]
    layout_meta = [(6, 50), (6, 50), (6, 50), (12, 80)]  # widths sum per row

    rows = [
        ["ROW-0", [0, 1]],
        ["ROW-1", [2]],
        ["ROW-2", [3]],
    ]
    # Recompute width-balanced rows
    rows = [
        ("ROW-0", [0, 1]),  # chart1+chart2 side by side
        ("ROW-1", [2]),     # chart3 wide
        ("ROW-2", [3]),     # chart4 (table) wide
    ]
    # Adjust widths
    layout_meta = [(6, 50), (6, 50), (12, 50), (12, 60)]

    markdown_text = (
        "## Search → PDP → Purchase CVR, segmented by lead-time bucket\n\n"
        "**Default window: Feb 1 – Apr 30, 2026.**\n\n"
        "Lead-time buckets are fixed at the **search event time** "
        "(check-in date − search date). PDP and purchase are attributed to "
        "the searching visitor within a **7-day forward window**.\n\n"
        "- **Now** = search 00:00–02:59 with check-in *yesterday* (post-midnight booking).\n"
        "- **Same Day** = search on check-in date.\n"
        "- **+1 to +7** = days between check-in and search.\n"
        "- **>+7** = long-lead; numbers are **floors** (7-day attribution window + visitor-id leakage).\n\n"
        "Event-side charts (1, 2) and order-side charts (3, 4) are independent — "
        "no row-level join. Order-side has no 'Now' (orders are day-grain, no event hour).\n\n"
        "**Known caveats:** ~6% of searches lack `lead_time` and are dropped silently. "
        "Searcher counts are daily-distinct (sum over date range double-counts repeat visitors). "
        "`fact_event_property.lead_time` is a string (\"N days, H hours\") parsed inline."
    )

    position = {
        "DASHBOARD_VERSION_KEY": "v2",
        "ROOT_ID": {"type": "ROOT", "id": "ROOT_ID", "children": ["GRID_ID"]},
        "GRID_ID": {
            "type": "GRID", "id": "GRID_ID", "parents": ["ROOT_ID"],
            "children": ["HEADER-1", "MARKDOWN-1"] + [r[0] for r in rows],
        },
        "HEADER-1": {
            "type": "HEADER", "id": "HEADER-1", "parents": ["ROOT_ID", "GRID_ID"],
            "meta": {"text": DASHBOARD_TITLE, "headerSize": "LARGE_HEADER",
                     "background": "BACKGROUND_TRANSPARENT"},
        },
        "MARKDOWN-1": {
            "type": "MARKDOWN", "id": "MARKDOWN-1", "parents": ["ROOT_ID", "GRID_ID"],
            "meta": {"width": 12, "height": 32, "code": markdown_text},
        },
    }
    for row_id, idxs in rows:
        position[row_id] = {
            "type": "ROW", "id": row_id, "parents": ["ROOT_ID", "GRID_ID"],
            "children": [chart_uuids[i] for i in idxs],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        }
        for i in idxs:
            w, h = layout_meta[i]
            cid = chart_uuids[i]
            position[cid] = {
                "type": "CHART", "id": cid,
                "parents": ["ROOT_ID", "GRID_ID", row_id],
                "meta": {"width": w, "height": h,
                         "chartId": charts[i].id,
                         "sliceName": charts[i].slice_name},
            }

    # ---- Native filters ---------------------------------------------------
    # Filters that target the event-side datasets (funnel + funnel lookup).
    event_filters = [
        ("utm_source_name",   "UTM Source",   "utm_source_name"),
        ("platform_name",     "Platform (events)", "platform_name"),
        ("vertical_name",     "Vertical",     "vertical_name"),
    ]
    # Filters that target the order-side datasets.
    order_filters = [
        ("destination_country", "Destination Country", "destination_country"),
        ("destination_city",    "Destination City",    "destination_city"),
        ("property_type_name",  "Property Type",       "property_type_name"),
        ("pp_flag",             "PP Status",           "pp_flag"),
    ]

    native_filters = []
    for col, name, lookup_col in event_filters:
        native_filters.append({
            "id": f"NATIVE_FILTER-event-{col}",
            "name": name,
            "filterType": "filter_select",
            "type": "NATIVE_FILTER",
            "targets": [
                {"datasetId": lookup_ds.id, "column": {"name": lookup_col}},
                {"datasetId": ds.id, "column": {"name": col}},
            ],
            "controlValues": {"enableEmptyFilter": False, "multiSelect": True,
                              "inverseSelection": False, "searchAllOptions": False},
            "defaultDataMask": {"filterState": {}},
            "cascadeParentIds": [],
            "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
        })
    for col, name, lookup_col in order_filters:
        native_filters.append({
            "id": f"NATIVE_FILTER-order-{col}",
            "name": name,
            "filterType": "filter_select",
            "type": "NATIVE_FILTER",
            "targets": [
                {"datasetId": orders_lookup.id, "column": {"name": lookup_col}},
                {"datasetId": orders_ds.id, "column": {"name": col}},
            ],
            "controlValues": {"enableEmptyFilter": False, "multiSelect": True,
                              "inverseSelection": False, "searchAllOptions": False},
            "defaultDataMask": {"filterState": {}},
            "cascadeParentIds": [],
            "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
        })
    # Time-range filter
    native_filters.append({
        "id": "NATIVE_FILTER-time-range",
        "name": "Time range",
        "filterType": "filter_time",
        "type": "NATIVE_FILTER",
        "targets": [{}],
        "controlValues": {"enableEmptyFilter": False},
        "defaultDataMask": {"filterState": {"value": DEFAULT_TIME_RANGE}},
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
        position_json=json.dumps(position),
        json_metadata=json.dumps(json_metadata),
    )
    dash.slices = charts
    db.session.add(dash)
    db.session.commit()
    print(f"created dashboard id={dash.id} slug={dash.slug}")
    print(f"open: http://localhost:8088/superset/dashboard/{dash.slug}/")
