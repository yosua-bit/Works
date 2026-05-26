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

    DASHBOARD_TITLE = "Accommodation Orders - Destination Breakdown"
    DATASET_NAME = "accommodation_order_summary_last_540d"

    # Wipe prior version (chart names + dataset names from older revisions)
    legacy_chart_names = [
        "Top 10 Destination Countries by GBV",
        "GBV by Customer Type",
        "GBV by Star Rating",
        "Total Room Nights by Destination Country",
        "Top 10 Destination Countries by Orders",
        "Orders by Customer Type",
        "Orders by Star Rating",
        "Room Nights by Destination Country",
        "Weekly Orders Trend (YoY)",
        "Monthly Orders Trend (YoY)",
    ]
    legacy_dataset_names = [
        "accommodation_order_summary_last_90d",
        DATASET_NAME,
    ]

    for d in db.session.query(Dashboard).filter_by(dashboard_title=DASHBOARD_TITLE).all():
        db.session.delete(d)
    for s in db.session.query(Slice).filter(Slice.slice_name.in_(legacy_chart_names)).all():
        db.session.delete(s)
    for t in db.session.query(SqlaTable).filter(SqlaTable.table_name.in_(legacy_dataset_names)).all():
        db.session.delete(t)
    db.session.commit()

    sql = """
SELECT
  payment_jakarta_date,
  property_country_name,
  customer_type_name,
  star_rating_score,
  room_night_quantity,
  gbv_amount,
  order_detail_count
FROM `prod-datarangers.data_mart.accommodation_order_summary_daily`
WHERE payment_jakarta_date >= DATE_SUB(CURRENT_DATE('Asia/Jakarta'), INTERVAL 540 DAY)
""".strip()

    ds = SqlaTable(
        database=bq,
        table_name=DATASET_NAME,
        sql=sql,
        is_sqllab_view=False,
        main_dttm_col="payment_jakarta_date",
    )
    ds.columns = [
        TableColumn(column_name="payment_jakarta_date", type="DATE", is_dttm=True,
                    groupby=True, filterable=True),
        TableColumn(column_name="property_country_name", type="STRING",
                    groupby=True, filterable=True),
        TableColumn(column_name="customer_type_name", type="STRING",
                    groupby=True, filterable=True),
        TableColumn(column_name="star_rating_score", type="NUMERIC",
                    groupby=True, filterable=True),
        TableColumn(column_name="room_night_quantity", type="NUMERIC",
                    groupby=False, filterable=True),
        TableColumn(column_name="gbv_amount", type="NUMERIC",
                    groupby=False, filterable=True),
        TableColumn(column_name="order_detail_count", type="NUMERIC",
                    groupby=False, filterable=True),
    ]
    ds.metrics = [
        SqlMetric(metric_name="total_orders", expression="SUM(order_detail_count)",
                  verbose_name="Total Orders"),
        SqlMetric(metric_name="total_room_nights", expression="SUM(room_night_quantity)",
                  verbose_name="Total Room Nights"),
        SqlMetric(metric_name="total_gbv", expression="SUM(gbv_amount)",
                  verbose_name="Total GBV"),
    ]
    db.session.add(ds)
    db.session.flush()
    print(f"created dataset id={ds.id}")

    default_time = "Last 90 days"
    base = {
        "granularity_sqla": "payment_jakarta_date",
        "adhoc_filters": [],
    }

    breakdown_charts = [
        {
            "name": "Top 10 Destination Countries by Orders",
            "viz_type": "dist_bar",
            "time_range": default_time,
            "params": {
                "metrics": ["total_orders"],
                "groupby": ["property_country_name"],
                "row_limit": 10,
                "order_desc": True,
                "show_legend": False,
                "y_axis_format": "SMART_NUMBER",
                "x_axis_label": "Destination Country",
                "y_axis_label": "Orders",
                "color_scheme": "supersetColors",
            },
        },
        {
            "name": "Orders by Customer Type",
            "viz_type": "pie",
            "time_range": default_time,
            "params": {
                "metric": "total_orders",
                "groupby": ["customer_type_name"],
                "row_limit": 20,
                "donut": True,
                "show_legend": True,
                "number_format": "SMART_NUMBER",
                "color_scheme": "supersetColors",
            },
        },
        {
            "name": "Orders by Star Rating",
            "viz_type": "dist_bar",
            "time_range": default_time,
            "params": {
                "metrics": ["total_orders"],
                "groupby": ["star_rating_score"],
                "row_limit": 10,
                "order_desc": False,
                "show_legend": False,
                "y_axis_format": "SMART_NUMBER",
                "x_axis_label": "Star Rating",
                "y_axis_label": "Orders",
                "color_scheme": "supersetColors",
            },
        },
        {
            "name": "Room Nights by Destination Country",
            "viz_type": "dist_bar",
            "time_range": default_time,
            "params": {
                "metrics": ["total_room_nights"],
                "groupby": ["property_country_name"],
                "row_limit": 10,
                "order_desc": True,
                "show_legend": False,
                "y_axis_format": "SMART_NUMBER",
                "x_axis_label": "Destination Country",
                "y_axis_label": "Room Nights",
                "color_scheme": "supersetColors",
            },
        },
    ]

    trend_charts = [
        {
            "name": "Weekly Orders Trend (YoY)",
            "viz_type": "echarts_timeseries_line",
            "time_range": "Last 90 days",
            "params": {
                "x_axis": "payment_jakarta_date",
                "time_grain_sqla": "P1W",
                "metrics": ["total_orders"],
                "groupby": [],
                "row_limit": 10000,
                "time_compare": ["1 year ago"],
                "comparison_type": "values",
                "show_legend": True,
                "y_axis_format": "SMART_NUMBER",
                "color_scheme": "supersetColors",
                "rich_tooltip": True,
            },
        },
        {
            "name": "Monthly Orders Trend (YoY)",
            "viz_type": "echarts_timeseries_line",
            "time_range": "Last 365 days",
            "params": {
                "x_axis": "payment_jakarta_date",
                "time_grain_sqla": "P1M",
                "metrics": ["total_orders"],
                "groupby": [],
                "row_limit": 10000,
                "time_compare": ["1 year ago"],
                "comparison_type": "values",
                "show_legend": True,
                "y_axis_format": "SMART_NUMBER",
                "color_scheme": "supersetColors",
                "rich_tooltip": True,
            },
        },
    ]

    all_specs = breakdown_charts + trend_charts
    slice_ids = []
    for spec in all_specs:
        params = {
            "datasource": f"{ds.id}__table",
            "viz_type": spec["viz_type"],
            "time_range": spec["time_range"],
            **base,
            **spec["params"],
        }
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

    uuids = [chart_uuid(spec["name"]) for spec in all_specs]
    position = {
        "DASHBOARD_VERSION_KEY": "v2",
        "ROOT_ID": {"type": "ROOT", "id": "ROOT_ID", "children": ["GRID_ID"]},
        "GRID_ID": {
            "type": "GRID",
            "id": "GRID_ID",
            "parents": ["ROOT_ID"],
            "children": ["HEADER-1", "ROW-1", "ROW-2", "ROW-3", "ROW-4"],
        },
        "HEADER-1": {
            "type": "HEADER",
            "id": "HEADER-1",
            "parents": ["ROOT_ID", "GRID_ID"],
            "meta": {
                "text": "Accommodation Orders by Destination",
                "headerSize": "LARGE_HEADER",
                "background": "BACKGROUND_TRANSPARENT",
            },
        },
        "ROW-1": {
            "type": "ROW", "id": "ROW-1",
            "parents": ["ROOT_ID", "GRID_ID"],
            "children": [uuids[0], uuids[1]],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        "ROW-2": {
            "type": "ROW", "id": "ROW-2",
            "parents": ["ROOT_ID", "GRID_ID"],
            "children": [uuids[2], uuids[3]],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        "ROW-3": {
            "type": "ROW", "id": "ROW-3",
            "parents": ["ROOT_ID", "GRID_ID"],
            "children": [uuids[4]],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        "ROW-4": {
            "type": "ROW", "id": "ROW-4",
            "parents": ["ROOT_ID", "GRID_ID"],
            "children": [uuids[5]],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
    }

    for i, (cid, sid, spec) in enumerate(zip(uuids, slice_ids, all_specs)):
        if i < 2:
            parent_row, width = "ROW-1", 6
        elif i < 4:
            parent_row, width = "ROW-2", 6
        elif i == 4:
            parent_row, width = "ROW-3", 12
        else:
            parent_row, width = "ROW-4", 12
        position[cid] = {
            "type": "CHART",
            "id": cid,
            "parents": ["ROOT_ID", "GRID_ID", parent_row],
            "meta": {
                "width": width,
                "height": 50,
                "chartId": sid,
                "sliceName": spec["name"],
            },
        }

    native_filter = {
        "id": "NATIVE_FILTER-time-period",
        "controlValues": {"enableEmptyFilter": False},
        "name": "Time period",
        "filterType": "filter_time",
        "targets": [{}],
        "defaultDataMask": {"filterState": {"value": "Last 90 days"}},
        "cascadeParentIds": [],
        "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
        "type": "NATIVE_FILTER",
    }

    json_metadata = {
        "native_filter_configuration": [native_filter],
        "color_scheme": "supersetColors",
        "refresh_frequency": 0,
        "shared_label_colors": {},
    }

    dash = Dashboard(
        dashboard_title=DASHBOARD_TITLE,
        slug="accommodation-destination",
        published=True,
        position_json=json.dumps(position),
        json_metadata=json.dumps(json_metadata),
    )
    dash.slices = db.session.query(Slice).filter(Slice.id.in_(slice_ids)).all()
    db.session.add(dash)
    db.session.commit()

    print(f"\ndashboard id={dash.id} slug={dash.slug}")
    print(f"open: http://localhost:8088/superset/dashboard/{dash.slug}/")
