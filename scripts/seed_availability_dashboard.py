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

    DASHBOARD_TITLE = "Accommodation Availability (LEO 5A)"
    DATASET_NAME = "leo_availability_property_7d"

    chart_names = [
        "Avg Availability Rate (latest day)",
        "Properties Tracked (latest day)",
        "Properties with 0 Availability (latest day)",
        "Daily Availability Rate Trend",
        "Availability Rate Distribution (bucket)",
        "Top 10 Countries by Property Count",
        "Top 50 Non-Available Properties",
    ]
    for d in db.session.query(Dashboard).filter_by(dashboard_title=DASHBOARD_TITLE).all():
        db.session.delete(d)
    for s in db.session.query(Slice).filter(Slice.slice_name.in_(chart_names)).all():
        db.session.delete(s)
    for t in db.session.query(SqlaTable).filter_by(table_name=DATASET_NAME).all():
        db.session.delete(t)
    db.session.commit()

    sql = """
WITH base AS (
  SELECT
    leo.request_date,
    leo.property_hash_id,
    leo.check_in_date,
    leo.supplier_name,
    leo.total_request_count,
    leo.available_request_count,
    leo.property_name,
    leo.property_chain_name,
    leo.country_name,
    leo.commercial_region_name
  FROM `prod-datarangers.data_mart.accommodation_leo_5a_daily` leo
  JOIN (
    SELECT property_hash_id
    FROM `prod-datarangers.data_warehouse.dim_accommodation_property`
    WHERE is_native_property_flag IS TRUE
      AND is_active_flag IS TRUE
      AND is_deleted_flag IS FALSE
      AND is_hard_deleted_flag IS FALSE
  ) dap USING(property_hash_id)
  WHERE leo.request_date >= DATE_SUB(CURRENT_DATE('Asia/Jakarta'), INTERVAL 7 DAY)
    AND leo.check_in_date BETWEEN leo.request_date
                              AND DATE_ADD(leo.request_date, INTERVAL 29 DAY)
    AND leo.user_business_type_name = 'B2C'
)
SELECT
  request_date,
  property_hash_id,
  'Overall B2C' AS supplier_scope,
  ANY_VALUE(property_name) AS property_name,
  ANY_VALUE(property_chain_name) AS property_chain_name,
  ANY_VALUE(country_name) AS country_name,
  ANY_VALUE(commercial_region_name) AS commercial_region_name,
  COUNT(DISTINCT CASE WHEN total_request_count > 0 THEN check_in_date END) AS requested_check_ins,
  COUNT(DISTINCT CASE WHEN available_request_count > 0 THEN check_in_date END) AS available_check_ins,
  SUM(total_request_count) AS total_requests,
  SUM(available_request_count) AS available_requests
FROM base
GROUP BY request_date, property_hash_id
UNION ALL
SELECT
  request_date,
  property_hash_id,
  'Native Supplier (tiket)' AS supplier_scope,
  ANY_VALUE(property_name) AS property_name,
  ANY_VALUE(property_chain_name) AS property_chain_name,
  ANY_VALUE(country_name) AS country_name,
  ANY_VALUE(commercial_region_name) AS commercial_region_name,
  COUNT(DISTINCT CASE WHEN total_request_count > 0 THEN check_in_date END) AS requested_check_ins,
  COUNT(DISTINCT CASE WHEN available_request_count > 0 THEN check_in_date END) AS available_check_ins,
  SUM(total_request_count) AS total_requests,
  SUM(available_request_count) AS available_requests
FROM base
WHERE LOWER(supplier_name) = 'tiket'
GROUP BY request_date, property_hash_id
""".strip()

    ds = SqlaTable(
        database=bq,
        table_name=DATASET_NAME,
        sql=sql,
        is_sqllab_view=False,
        main_dttm_col="request_date",
        cache_timeout=60 * 60 * 24,
    )

    bucket_expr = (
        "CASE "
        "WHEN SAFE_DIVIDE(available_check_ins, requested_check_ins) IS NULL THEN 'no requests' "
        "WHEN SAFE_DIVIDE(available_check_ins, requested_check_ins) < 0.25 THEN '< 25%' "
        "WHEN SAFE_DIVIDE(available_check_ins, requested_check_ins) < 0.50 THEN '25%-50%' "
        "WHEN SAFE_DIVIDE(available_check_ins, requested_check_ins) < 0.75 THEN '50%-75%' "
        "ELSE '75%-100%' END"
    )

    ds.columns = [
        TableColumn(column_name="request_date", type="DATE", is_dttm=True,
                    groupby=True, filterable=True),
        TableColumn(column_name="property_hash_id", type="STRING",
                    groupby=True, filterable=True),
        TableColumn(column_name="supplier_scope", type="STRING",
                    groupby=True, filterable=True),
        TableColumn(column_name="property_name", type="STRING",
                    groupby=True, filterable=True),
        TableColumn(column_name="property_chain_name", type="STRING",
                    groupby=True, filterable=True),
        TableColumn(column_name="country_name", type="STRING",
                    groupby=True, filterable=True),
        TableColumn(column_name="commercial_region_name", type="STRING",
                    groupby=True, filterable=True),
        TableColumn(column_name="requested_check_ins", type="INTEGER",
                    groupby=False, filterable=True),
        TableColumn(column_name="available_check_ins", type="INTEGER",
                    groupby=False, filterable=True),
        TableColumn(column_name="total_requests", type="INTEGER",
                    groupby=False, filterable=True),
        TableColumn(column_name="available_requests", type="INTEGER",
                    groupby=False, filterable=True),
        TableColumn(column_name="availability_bucket", type="STRING",
                    expression=bucket_expr, groupby=True, filterable=True),
    ]
    ds.metrics = [
        SqlMetric(
            metric_name="avg_availability_rate",
            verbose_name="Avg Availability Rate",
            d3format=".2%",
            expression="AVG(SAFE_DIVIDE(available_check_ins, requested_check_ins))",
        ),
        SqlMetric(
            metric_name="weighted_availability_rate",
            verbose_name="Weighted Availability Rate",
            d3format=".2%",
            expression="SAFE_DIVIDE(SUM(available_check_ins), SUM(requested_check_ins))",
        ),
        SqlMetric(
            metric_name="property_count",
            verbose_name="# Properties",
            expression="COUNT(DISTINCT property_hash_id)",
        ),
        SqlMetric(
            metric_name="zero_availability_property_count",
            verbose_name="# Properties w/ 0 Availability",
            expression=(
                "COUNT(DISTINCT CASE "
                "WHEN requested_check_ins > 0 AND COALESCE(available_check_ins, 0) = 0 "
                "THEN property_hash_id END)"
            ),
        ),
        SqlMetric(
            metric_name="total_request_count",
            verbose_name="Total Requests",
            expression="SUM(total_requests)",
        ),
    ]
    db.session.add(ds)
    db.session.flush()
    print(f"created dataset id={ds.id}")

    base = {
        "datasource": f"{ds.id}__table",
        "granularity_sqla": "request_date",
        "adhoc_filters": [
            {
                "expressionType": "SIMPLE",
                "subject": "supplier_scope",
                "operator": "==",
                "comparator": "Overall B2C",
                "clause": "WHERE",
                "filterOptionName": "supplier_scope_default",
            }
        ],
        "color_scheme": "supersetColors",
    }

    latest_day_filter = {
        "time_range": "Last 1 day",
    }
    full_week_filter = {
        "time_range": "Last 7 days",
    }

    chart_specs = [
        {
            "name": "Avg Availability Rate (latest day)",
            "viz_type": "big_number_total",
            "params": {
                **latest_day_filter,
                "metric": "avg_availability_rate",
                "y_axis_format": ".2%",
                "subheader": "B2C, Native Property, latest request_date",
            },
        },
        {
            "name": "Properties Tracked (latest day)",
            "viz_type": "big_number_total",
            "params": {
                **latest_day_filter,
                "metric": "property_count",
                "y_axis_format": "SMART_NUMBER",
                "subheader": "Distinct native properties with requests",
            },
        },
        {
            "name": "Properties with 0 Availability (latest day)",
            "viz_type": "big_number_total",
            "params": {
                **latest_day_filter,
                "metric": "zero_availability_property_count",
                "y_axis_format": "SMART_NUMBER",
                "subheader": "Properties with requests but no availability",
            },
        },
        {
            "name": "Daily Availability Rate Trend",
            "viz_type": "echarts_timeseries_line",
            "params": {
                **full_week_filter,
                "x_axis": "request_date",
                "time_grain_sqla": "P1D",
                "metrics": ["avg_availability_rate"],
                "groupby": ["supplier_scope"],
                "row_limit": 10000,
                "show_legend": True,
                "y_axis_format": ".2%",
                "rich_tooltip": True,
            },
            "adhoc_filters_override": [],
        },
        {
            "name": "Availability Rate Distribution (bucket)",
            "viz_type": "dist_bar",
            "params": {
                **latest_day_filter,
                "metrics": ["property_count"],
                "groupby": ["availability_bucket"],
                "row_limit": 10,
                "order_desc": False,
                "show_legend": False,
                "y_axis_format": "SMART_NUMBER",
                "x_axis_label": "Availability Rate Bucket",
                "y_axis_label": "# Properties",
            },
        },
        {
            "name": "Top 10 Countries by Property Count",
            "viz_type": "dist_bar",
            "params": {
                **latest_day_filter,
                "metrics": ["property_count"],
                "groupby": ["country_name"],
                "row_limit": 10,
                "order_desc": True,
                "show_legend": False,
                "y_axis_format": "SMART_NUMBER",
                "x_axis_label": "Country",
                "y_axis_label": "# Properties",
            },
        },
        {
            "name": "Top 50 Non-Available Properties",
            "viz_type": "table",
            "params": {
                **latest_day_filter,
                "query_mode": "aggregate",
                "metrics": ["total_request_count"],
                "groupby": ["property_name", "property_chain_name", "country_name"],
                "row_limit": 50,
                "order_desc": True,
                "timeseries_limit_metric": "total_request_count",
                "include_search": True,
                "adhoc_filters": [
                    {
                        "expressionType": "SIMPLE",
                        "subject": "supplier_scope",
                        "operator": "==",
                        "comparator": "Overall B2C",
                        "clause": "WHERE",
                        "filterOptionName": "supplier_scope_top50",
                    },
                    {
                        "expressionType": "SQL",
                        "sqlExpression": "requested_check_ins > 0 AND COALESCE(available_check_ins, 0) = 0",
                        "clause": "WHERE",
                        "filterOptionName": "zero_avail_filter",
                    },
                ],
            },
        },
    ]

    slice_ids = []
    for spec in chart_specs:
        params = {
            **base,
            "viz_type": spec["viz_type"],
            **spec["params"],
        }
        # Some charts override adhoc_filters (e.g., trend showing both scopes)
        if "adhoc_filters_override" in spec:
            params["adhoc_filters"] = spec["adhoc_filters_override"]
        if "adhoc_filters" in spec["params"]:
            params["adhoc_filters"] = spec["params"]["adhoc_filters"]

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
                "text": "Accommodation Availability (LEO 5A) - 7-day window, B2C Native Property",
                "headerSize": "LARGE_HEADER",
                "background": "BACKGROUND_TRANSPARENT",
            },
        },
        "ROW-1": {
            "type": "ROW", "id": "ROW-1",
            "parents": ["ROOT_ID", "GRID_ID"],
            "children": [uuids[0], uuids[1], uuids[2]],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        "ROW-2": {
            "type": "ROW", "id": "ROW-2",
            "parents": ["ROOT_ID", "GRID_ID"],
            "children": [uuids[3]],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        "ROW-3": {
            "type": "ROW", "id": "ROW-3",
            "parents": ["ROOT_ID", "GRID_ID"],
            "children": [uuids[4], uuids[5]],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        "ROW-4": {
            "type": "ROW", "id": "ROW-4",
            "parents": ["ROOT_ID", "GRID_ID"],
            "children": [uuids[6]],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
    }

    for i, (cid, sid, spec) in enumerate(zip(uuids, slice_ids, chart_specs)):
        if i < 3:
            parent_row, width, height = "ROW-1", 4, 40
        elif i == 3:
            parent_row, width, height = "ROW-2", 12, 60
        elif i == 4 or i == 5:
            parent_row, width, height = "ROW-3", 6, 50
        else:
            parent_row, width, height = "ROW-4", 12, 70
        position[cid] = {
            "type": "CHART",
            "id": cid,
            "parents": ["ROOT_ID", "GRID_ID", parent_row],
            "meta": {
                "width": width, "height": height,
                "chartId": sid, "sliceName": spec["name"],
            },
        }

    native_filters = [
        {
            "id": "NATIVE_FILTER-time-period",
            "name": "Time period",
            "filterType": "filter_time",
            "type": "NATIVE_FILTER",
            "targets": [{}],
            "controlValues": {"enableEmptyFilter": False},
            "defaultDataMask": {"filterState": {"value": "Last 7 days"}},
            "cascadeParentIds": [],
            "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
        },
        {
            "id": "NATIVE_FILTER-supplier-scope",
            "name": "Supplier scope",
            "filterType": "filter_select",
            "type": "NATIVE_FILTER",
            "targets": [{"datasetId": ds.id, "column": {"name": "supplier_scope"}}],
            "controlValues": {
                "enableEmptyFilter": False,
                "multiSelect": False,
                "defaultToFirstItem": False,
                "inverseSelection": False,
            },
            "defaultDataMask": {
                "filterState": {"value": ["Overall B2C"]},
                "extraFormData": {"filters": [
                    {"col": "supplier_scope", "op": "IN", "val": ["Overall B2C"]}
                ]},
            },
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
        slug="accommodation-availability-leo",
        published=True,
        position_json=json.dumps(position),
        json_metadata=json.dumps(json_metadata),
    )
    dash.slices = db.session.query(Slice).filter(Slice.id.in_(slice_ids)).all()
    db.session.add(dash)
    db.session.commit()

    print(f"\ndashboard id={dash.id} slug={dash.slug}")
    print(f"open: http://localhost:8088/superset/dashboard/{dash.slug}/")
