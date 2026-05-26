import json
from superset.app import create_app

app = create_app()

with app.app_context():
    from superset import db
    from superset.connectors.sqla.models import SqlaTable, TableColumn, SqlMetric
    from superset.models.core import Database
    from superset.models.dashboard import Dashboard
    from superset.models.slice import Slice

    bq = (
        db.session.query(Database)
        .filter_by(database_name="BigQuery - datamart-tiket")
        .one()
    )

    table_name = "shakespeare_smoke"
    sql = (
        "SELECT word, word_count, corpus "
        "FROM `bigquery-public-data.samples.shakespeare`"
    )

    table = (
        db.session.query(SqlaTable)
        .filter_by(database_id=bq.id, table_name=table_name)
        .first()
    )
    if not table:
        table = SqlaTable(
            database=bq,
            table_name=table_name,
            sql=sql,
            is_sqllab_view=False,
        )
        table.columns = [
            TableColumn(column_name="word", type="STRING", groupby=True, filterable=True),
            TableColumn(column_name="corpus", type="STRING", groupby=True, filterable=True),
            TableColumn(column_name="word_count", type="INTEGER", groupby=False, filterable=True),
        ]
        table.metrics = [
            SqlMetric(metric_name="total_word_count", expression="SUM(word_count)"),
            SqlMetric(metric_name="row_count", expression="COUNT(*)"),
        ]
        db.session.add(table)
        db.session.flush()
        print(f"created dataset id={table.id}")
    else:
        print(f"dataset already exists id={table.id}")

    slice_name = "Top 20 Words in Shakespeare"
    chart = db.session.query(Slice).filter_by(slice_name=slice_name).first()
    chart_params = {
        "datasource": f"{table.id}__table",
        "viz_type": "table",
        "metrics": ["total_word_count"],
        "groupby": ["word"],
        "row_limit": 20,
        "order_desc": True,
        "timeseries_limit_metric": "total_word_count",
        "include_search": True,
    }
    if not chart:
        chart = Slice(
            slice_name=slice_name,
            viz_type="table",
            datasource_type="table",
            datasource_id=table.id,
            datasource_name=table.table_name,
            params=json.dumps(chart_params),
        )
        db.session.add(chart)
        db.session.flush()
        print(f"created chart id={chart.id}")
    else:
        chart.params = json.dumps(chart_params)
        print(f"chart already exists id={chart.id}")

    dashboard_title = "Smoke Test - Shakespeare"
    dash = db.session.query(Dashboard).filter_by(dashboard_title=dashboard_title).first()
    if not dash:
        dash = Dashboard(
            dashboard_title=dashboard_title,
            slug="smoke-test-shakespeare",
            published=True,
        )
        dash.slices = [chart]
        db.session.add(dash)
        db.session.flush()
        print(f"created dashboard id={dash.id} slug=smoke-test-shakespeare")
    else:
        if chart not in dash.slices:
            dash.slices.append(chart)
        print(f"dashboard already exists id={dash.id}")

    db.session.commit()
    print("OK")
    print(f"open: http://localhost:8088/superset/dashboard/{dash.slug}/")
