import os

SECRET_KEY = os.environ["SUPERSET_SECRET_KEY"]

SQLALCHEMY_DATABASE_URI = "sqlite:////app/superset_home/superset.db"

CACHE_CONFIG = {
    "CACHE_TYPE": "RedisCache",
    "CACHE_DEFAULT_TIMEOUT": 300,
    "CACHE_KEY_PREFIX": "superset_",
    "CACHE_REDIS_HOST": os.environ["REDIS_HOST"],
    "CACHE_REDIS_PORT": int(os.environ["REDIS_PORT"]),
    "CACHE_REDIS_DB": 1,
}

DATA_CACHE_CONFIG = {
    "CACHE_TYPE": "RedisCache",
    "CACHE_DEFAULT_TIMEOUT": 60 * 60 * 24,
    "CACHE_KEY_PREFIX": "superset_data_",
    "CACHE_REDIS_HOST": os.environ["REDIS_HOST"],
    "CACHE_REDIS_PORT": int(os.environ["REDIS_PORT"]),
    "CACHE_REDIS_DB": 2,
}

ROW_LIMIT = 10_000
SAMPLES_ROW_LIMIT = 1_000
SQL_MAX_ROW = 10_000
DISPLAY_MAX_ROW = 10_000
SQLLAB_TIMEOUT = 300
SUPERSET_WEBSERVER_TIMEOUT = 300

FEATURE_FLAGS = {
    "DASHBOARD_NATIVE_FILTERS": True,
    "ENABLE_TEMPLATE_PROCESSING": True,
    "ESTIMATE_QUERY_COST": True,
}

WTF_CSRF_ENABLED = True
WTF_CSRF_EXEMPT_LIST = []

BIGQUERY_MAX_BYTES_BILLED = 500_000_000_000


def DB_CONNECTION_MUTATOR(uri, params, username, security_manager, source):
    if uri.drivername.startswith("bigquery"):
        from google.cloud import bigquery

        client = bigquery.Client(
            project=uri.host,
            default_query_job_config=bigquery.QueryJobConfig(
                maximum_bytes_billed=BIGQUERY_MAX_BYTES_BILLED,
                use_query_cache=True,
            ),
        )
        connect_args = params.setdefault("connect_args", {})
        connect_args["client"] = client
    return uri, params
