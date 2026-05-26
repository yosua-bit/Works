"""
Suspected Offline Travel Agent (OTA) detection — composite behavioural score on B2C accounts.

Plan: /Users/herdiansyah.rhamadan/.claude/plans/act-like-tiket-senior-analyst-and-crystalline-bonbon.md
Question: identify B2C accounts (reseller_type_name='none') whose booking behaviour looks
more like an offline travel agent / reseller than a personal-use customer.

Window: paid orders with order_created_timestamp in [2026-02-20, 2026-05-21) Jakarta.
Population scored: B2C accounts with >=3 paid orders in window. B2B Corporate excluded
by the reseller_type_name='none' filter.
Reference cohort (validation only): reseller_type_name IN ('b2b_affiliate','b2b2c_affiliate')
— the formal offline travel agent / aggregator label.

18 features in 4 families:
  Velocity            : orders_count, distinct_booking_days, max_orders_single_day,
                        median_inter_arrival_hours (lower = more agent-like)
  Multi-vertical      : distinct_verticals, same_day_multi_vertical_days,
                        hotel_flight_same_day_pairs
  Destination diversity: distinct_destination_countries, distinct_destination_cities,
                        distinct_property_hash_ids
  Contact identity    : distinct_contact_names, distinct_contact_phones,
                        distinct_contact_emails, name_to_order_ratio,
                        phone_to_order_ratio, distinct_customer_ips
  Stay heterogeneity  : nights_iqr, pct_last_minute_bookings

Composite score = unweighted mean of 18 percentile ranks. Ranked over the B2C cohort only.

PII handling: contact_name / phone / email / IP are FARM_FINGERPRINT-hashed at source.
Only distinct counts surface in output CSVs.

Outputs (written inside the container, then docker-cp out):
  /tmp/suspected_ota_b2c_scored_top500.csv      Top-500 ranked B2C accounts + 18 features + score
  /tmp/suspected_ota_affiliate_centroid.csv     Median + P25 + P75 of each feature for the affiliate cohort
  /tmp/suspected_ota_b2c_population.csv         Median + P25 + P75 + P95 + P99 of each feature for the full B2C cohort
  /tmp/suspected_ota_top_drilldown.csv          Per-order rows for the top-10 flagged accounts (spot check)

Run:
  docker cp scripts/extract_suspected_offline_travel_agents.py personal-bi-superset:/tmp/
  docker exec personal-bi-superset python /tmp/extract_suspected_offline_travel_agents.py
"""

import csv
from google.cloud import bigquery

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

WINDOW_START = "2026-02-20"
WINDOW_END_EXCL = "2026-05-21"  # exclusive upper bound; last covered day = 2026-05-20
MIN_ORDERS = 3
TOP_N = 500
DRILLDOWN_N = 10
CAP_USD = 0.50

OUT_B2C = "/tmp/suspected_ota_b2c_scored_top500.csv"
OUT_AFFILIATE = "/tmp/suspected_ota_affiliate_centroid.csv"
OUT_B2C_POP = "/tmp/suspected_ota_b2c_population.csv"
OUT_DRILLDOWN = "/tmp/suspected_ota_top_drilldown.csv"

# ---------------------------------------------------------------------------
# Shared CTE block — base orders (single scan of fact_order + accommodation detail)
# ---------------------------------------------------------------------------

BASE_CTES = f"""
WITH base_orders AS (
  SELECT
    account_id,
    order_id,
    LOWER(vertical_name) AS vertical_name,
    DATE(payment_timestamp, 'Asia/Jakarta') AS paid_date,
    payment_timestamp,
    LOWER(platform_name) AS platform_name,
    -- Hash PII fields so they never leave BQ in raw form. Empty / null becomes NULL.
    IF(NULLIF(TRIM(contact_name), '') IS NOT NULL,
       FARM_FINGERPRINT(LOWER(TRIM(contact_name))), NULL) AS contact_name_hash,
    IF(NULLIF(REGEXP_REPLACE(IFNULL(contact_phone_number, ''), r'[^0-9]', ''), '') IS NOT NULL,
       FARM_FINGERPRINT(REGEXP_REPLACE(contact_phone_number, r'[^0-9]', '')), NULL)
       AS contact_phone_hash,
    IF(NULLIF(TRIM(contact_email_address), '') IS NOT NULL,
       FARM_FINGERPRINT(LOWER(TRIM(contact_email_address))), NULL) AS contact_email_hash,
    IF(NULLIF(TRIM(customer_ip_address), '') IS NOT NULL,
       FARM_FINGERPRINT(TRIM(customer_ip_address)), NULL) AS customer_ip_hash,
    CASE
      WHEN reseller_type_name = 'none' THEN 'b2c'
      WHEN reseller_type_name IN ('b2b_affiliate','b2b2c_affiliate') THEN 'affiliate'
      ELSE 'other'
    END AS cohort
  FROM `prod-datarangers.data_warehouse.fact_order`
  WHERE order_created_timestamp >= TIMESTAMP("{WINDOW_START} 00:00:00+07")
    AND order_created_timestamp <  TIMESTAMP("{WINDOW_END_EXCL} 00:00:00+07")
    AND reseller_type_name IN ('none','b2b_affiliate','b2b2c_affiliate')
    AND order_status_paid_timestamp IS NOT NULL
),

account_velocity AS (
  SELECT
    account_id,
    ANY_VALUE(cohort) AS cohort,
    COUNT(DISTINCT order_id) AS orders_count,
    COUNT(DISTINCT paid_date) AS distinct_booking_days,
    COUNT(DISTINCT vertical_name) AS distinct_verticals,
    COUNT(DISTINCT contact_name_hash) AS distinct_contact_names,
    COUNT(DISTINCT contact_phone_hash) AS distinct_contact_phones,
    COUNT(DISTINCT contact_email_hash) AS distinct_contact_emails,
    COUNT(DISTINCT customer_ip_hash) AS distinct_customer_ips,
    SAFE_DIVIDE(COUNTIF(platform_name = 'web'), COUNT(*)) AS platform_web_share
  FROM base_orders
  GROUP BY account_id
),

daily_burst AS (
  SELECT
    account_id,
    paid_date,
    COUNT(DISTINCT order_id) AS orders_that_day,
    COUNT(DISTINCT vertical_name) AS verticals_that_day,
    IF(LOGICAL_OR(vertical_name IN ('hotel','nha')) AND LOGICAL_OR(vertical_name = 'flight'),
       1, 0) AS has_hotel_flight_pair
  FROM base_orders
  GROUP BY account_id, paid_date
),

burst_agg AS (
  SELECT
    account_id,
    MAX(orders_that_day) AS max_orders_single_day,
    COUNTIF(verticals_that_day >= 2) AS same_day_multi_vertical_days,
    SUM(has_hotel_flight_pair) AS hotel_flight_same_day_pairs
  FROM daily_burst
  GROUP BY account_id
),

inter_arrival AS (
  SELECT
    account_id,
    APPROX_QUANTILES(
      TIMESTAMP_DIFF(payment_timestamp, prev_payment_ts, HOUR), 100
    )[OFFSET(50)] AS median_inter_arrival_hours
  FROM (
    SELECT
      account_id,
      payment_timestamp,
      LAG(payment_timestamp) OVER (PARTITION BY account_id ORDER BY payment_timestamp)
        AS prev_payment_ts
    FROM base_orders
  )
  WHERE prev_payment_ts IS NOT NULL
  GROUP BY account_id
),

hotel_detail AS (
  SELECT
    b.account_id,
    d.order_id,
    d.property_hash_id,
    d.property_city_name,
    d.property_country_name,
    d.check_in_local_date,
    d.night_quantity,
    DATE_DIFF(d.check_in_local_date, DATE(b.payment_timestamp, 'Asia/Jakarta'), DAY)
      AS lead_time_days
  FROM `prod-datarangers.data_warehouse.fact_accommodation_order_detail` d
  JOIN base_orders b USING (order_id)
  WHERE d.order_created_timestamp >= TIMESTAMP("{WINDOW_START} 00:00:00+07")
    AND d.order_created_timestamp <  TIMESTAMP("{WINDOW_END_EXCL} 00:00:00+07")
    AND d.is_order_issued_flag = TRUE
),

hotel_agg AS (
  SELECT
    account_id,
    COUNT(DISTINCT property_hash_id) AS distinct_property_hash_ids,
    COUNT(DISTINCT property_city_name) AS distinct_destination_cities,
    COUNT(DISTINCT property_country_name) AS distinct_destination_countries,
    IFNULL(
      APPROX_QUANTILES(night_quantity, 100)[OFFSET(75)]
      - APPROX_QUANTILES(night_quantity, 100)[OFFSET(25)],
      0
    ) AS nights_iqr,
    SAFE_DIVIDE(COUNTIF(lead_time_days <= 1), COUNT(*)) AS pct_last_minute_bookings
  FROM hotel_detail
  GROUP BY account_id
),

account_features AS (
  SELECT
    v.account_id,
    v.cohort,
    v.orders_count,
    v.distinct_booking_days,
    b.max_orders_single_day,
    ia.median_inter_arrival_hours,
    v.distinct_verticals,
    b.same_day_multi_vertical_days,
    b.hotel_flight_same_day_pairs,
    COALESCE(h.distinct_destination_countries, 0) AS distinct_destination_countries,
    COALESCE(h.distinct_destination_cities, 0)    AS distinct_destination_cities,
    COALESCE(h.distinct_property_hash_ids, 0)     AS distinct_property_hash_ids,
    v.distinct_contact_names,
    v.distinct_contact_phones,
    v.distinct_contact_emails,
    SAFE_DIVIDE(v.distinct_contact_names, v.orders_count)  AS name_to_order_ratio,
    SAFE_DIVIDE(v.distinct_contact_phones, v.orders_count) AS phone_to_order_ratio,
    v.distinct_customer_ips,
    COALESCE(h.nights_iqr, 0)               AS nights_iqr,
    COALESCE(h.pct_last_minute_bookings, 0) AS pct_last_minute_bookings,
    v.platform_web_share
  FROM account_velocity v
  LEFT JOIN burst_agg     b  USING (account_id)
  LEFT JOIN inter_arrival ia USING (account_id)
  LEFT JOIN hotel_agg     h  USING (account_id)
  WHERE v.orders_count >= {MIN_ORDERS}
)
"""

# ---------------------------------------------------------------------------
# Query 1: B2C scored top-N
# ---------------------------------------------------------------------------

# 18 features. For each: ASC rank where higher value = more agent-like.
# Exception: median_inter_arrival_hours — lower = more agent-like → DESC rank.
FEATURES_ASC = [
    "orders_count", "distinct_booking_days", "max_orders_single_day",
    "distinct_verticals", "same_day_multi_vertical_days",
    "hotel_flight_same_day_pairs",
    "distinct_destination_countries", "distinct_destination_cities",
    "distinct_property_hash_ids",
    "distinct_contact_names", "distinct_contact_phones", "distinct_contact_emails",
    "name_to_order_ratio", "phone_to_order_ratio",
    "distinct_customer_ips",
    "nights_iqr", "pct_last_minute_bookings",
]
FEATURES_DESC = ["median_inter_arrival_hours"]
ALL_FEATURES = FEATURES_ASC + FEATURES_DESC
N_FEATURES = len(ALL_FEATURES)  # 18

pr_select_lines = []
for f in FEATURES_ASC:
    pr_select_lines.append(
        f"    PERCENT_RANK() OVER (ORDER BY IFNULL({f}, 0) ASC) AS pr_{f}"
    )
for f in FEATURES_DESC:
    pr_select_lines.append(
        f"    PERCENT_RANK() OVER (ORDER BY IFNULL({f}, 999999) DESC) AS pr_{f}"
    )
PR_SQL_BLOCK = ",\n".join(pr_select_lines)

pr_sum = " + ".join(f"pr_{f}" for f in ALL_FEATURES)

SCORE_SQL = BASE_CTES + f""",
b2c_scored AS (
  SELECT
    account_id,
    cohort,
    {", ".join(ALL_FEATURES)},
    platform_web_share,
{PR_SQL_BLOCK}
  FROM account_features
  WHERE cohort = 'b2c'
),
composite AS (
  SELECT
    *,
    ({pr_sum}) / {N_FEATURES}.0 AS composite_score
  FROM b2c_scored
)
SELECT * FROM composite
ORDER BY composite_score DESC
LIMIT {TOP_N}
"""

# ---------------------------------------------------------------------------
# Query 2: Affiliate centroid (median + P25 + P75 per feature)
# ---------------------------------------------------------------------------

centroid_select_lines = []
for f in ALL_FEATURES:
    centroid_select_lines.append(
        f"  APPROX_QUANTILES(IFNULL({f}, 0), 100)[OFFSET(25)] AS p25_{f}"
    )
    centroid_select_lines.append(
        f"  APPROX_QUANTILES(IFNULL({f}, 0), 100)[OFFSET(50)] AS p50_{f}"
    )
    centroid_select_lines.append(
        f"  APPROX_QUANTILES(IFNULL({f}, 0), 100)[OFFSET(75)] AS p75_{f}"
    )
CENTROID_SQL_BLOCK = ",\n".join(centroid_select_lines)

AFFILIATE_SQL = BASE_CTES + f"""
SELECT
  cohort,
  COUNT(*) AS account_count,
{CENTROID_SQL_BLOCK}
FROM account_features
WHERE cohort = 'affiliate'
GROUP BY cohort
"""

# ---------------------------------------------------------------------------
# Query 3: B2C population distribution (p25 / p50 / p75 / p95 / p99 per feature)
# ---------------------------------------------------------------------------

popdist_select_lines = []
for f in ALL_FEATURES:
    popdist_select_lines.append(
        f"  APPROX_QUANTILES(IFNULL({f}, 0), 100)[OFFSET(25)] AS p25_{f}"
    )
    popdist_select_lines.append(
        f"  APPROX_QUANTILES(IFNULL({f}, 0), 100)[OFFSET(50)] AS p50_{f}"
    )
    popdist_select_lines.append(
        f"  APPROX_QUANTILES(IFNULL({f}, 0), 100)[OFFSET(75)] AS p75_{f}"
    )
    popdist_select_lines.append(
        f"  APPROX_QUANTILES(IFNULL({f}, 0), 100)[OFFSET(95)] AS p95_{f}"
    )
    popdist_select_lines.append(
        f"  APPROX_QUANTILES(IFNULL({f}, 0), 100)[OFFSET(99)] AS p99_{f}"
    )
POPDIST_SQL_BLOCK = ",\n".join(popdist_select_lines)

B2C_POP_SQL = BASE_CTES + f"""
SELECT
  cohort,
  COUNT(*) AS account_count,
{POPDIST_SQL_BLOCK}
FROM account_features
WHERE cohort = 'b2c'
GROUP BY cohort
"""

# ---------------------------------------------------------------------------
# Driver
# ---------------------------------------------------------------------------

def main():
    client = bigquery.Client(project="datamart-tiket")

    queries = [
        ("b2c_scored",         SCORE_SQL,     OUT_B2C),
        ("affiliate_centroid", AFFILIATE_SQL, OUT_AFFILIATE),
        ("b2c_population",     B2C_POP_SQL,   OUT_B2C_POP),
    ]

    print(f"Window: {WINDOW_START} .. {WINDOW_END_EXCL} (exclusive)")
    print(f"Min orders to score: {MIN_ORDERS}")
    print(f"Output cap: top {TOP_N} accounts, drilldown for top {DRILLDOWN_N}\n")

    print("=== Dry-run cost estimates ===")
    dry_cfg = bigquery.QueryJobConfig(dry_run=True, use_query_cache=False)
    total_gb = 0
    for name, sql, _ in queries:
        job = client.query(sql, job_config=dry_cfg)
        gb = job.total_bytes_processed / 1e9
        total_gb += gb
        print(f"  {name:<22} {gb:>7.2f} GB   ${gb / 1000 * 6.25:>5.3f}")
    total_cost = total_gb / 1000 * 6.25
    print(f"  {'TOTAL':<22} {total_gb:>7.2f} GB   ${total_cost:>5.3f}")

    if total_cost > CAP_USD:
        print(f"\nABORT: total cost ${total_cost:.3f} exceeds cap ${CAP_USD:.2f}.")
        raise SystemExit(1)

    print("\n=== Executing & writing CSVs ===")
    top_account_ids = []
    for name, sql, out_path in queries:
        rows_iter = client.query(sql).result()
        schema = [f.name for f in rows_iter.schema]
        n = 0
        with open(out_path, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(schema)
            for r in rows_iter:
                w.writerow([r[c] for c in schema])
                n += 1
                if name == "b2c_scored" and n <= DRILLDOWN_N:
                    top_account_ids.append(r["account_id"])
        print(f"  {name:<22} rows={n:>7,}   -> {out_path}")

    if not top_account_ids:
        print("\nNo B2C accounts qualified; skipping drill-down.")
        return

    # -------------------------------------------------------------------
    # Drill-down: per-order detail for top-N flagged accounts (spot check)
    # -------------------------------------------------------------------
    id_list = ",".join(f"'{a}'" for a in top_account_ids)
    DRILLDOWN_SQL = f"""
    SELECT
      f.account_id,
      f.order_id,
      LOWER(f.vertical_name) AS vertical_name,
      DATE(f.payment_timestamp, 'Asia/Jakarta') AS paid_date,
      f.payment_timestamp,
      LOWER(f.platform_name) AS platform_name,
      -- hashed PII so spot-check stays anonymous
      IF(NULLIF(TRIM(f.contact_name), '') IS NOT NULL,
         FARM_FINGERPRINT(LOWER(TRIM(f.contact_name))), NULL) AS contact_name_hash,
      IF(NULLIF(REGEXP_REPLACE(IFNULL(f.contact_phone_number, ''), r'[^0-9]', ''), '') IS NOT NULL,
         FARM_FINGERPRINT(REGEXP_REPLACE(f.contact_phone_number, r'[^0-9]', '')), NULL)
         AS contact_phone_hash,
      IF(NULLIF(TRIM(f.contact_email_address), '') IS NOT NULL,
         FARM_FINGERPRINT(LOWER(TRIM(f.contact_email_address))), NULL) AS contact_email_hash,
      d.property_country_name,
      d.property_city_name,
      d.check_in_local_date,
      d.night_quantity,
      DATE_DIFF(d.check_in_local_date, DATE(f.payment_timestamp, 'Asia/Jakarta'), DAY)
        AS lead_time_days
    FROM `prod-datarangers.data_warehouse.fact_order` f
    LEFT JOIN `prod-datarangers.data_warehouse.fact_accommodation_order_detail` d
      ON d.order_id = f.order_id
      AND d.order_created_timestamp >= TIMESTAMP("{WINDOW_START} 00:00:00+07")
      AND d.order_created_timestamp <  TIMESTAMP("{WINDOW_END_EXCL} 00:00:00+07")
    WHERE f.order_created_timestamp >= TIMESTAMP("{WINDOW_START} 00:00:00+07")
      AND f.order_created_timestamp <  TIMESTAMP("{WINDOW_END_EXCL} 00:00:00+07")
      AND f.reseller_type_name = 'none'
      AND f.order_status_paid_timestamp IS NOT NULL
      AND f.account_id IN ({id_list})
    ORDER BY f.account_id, f.payment_timestamp
    """

    print("\n=== Drill-down dry-run ===")
    dd_job = client.query(DRILLDOWN_SQL, job_config=dry_cfg)
    dd_gb = dd_job.total_bytes_processed / 1e9
    dd_cost = dd_gb / 1000 * 6.25
    print(f"  drilldown            {dd_gb:>7.2f} GB   ${dd_cost:>5.3f}")
    if total_cost + dd_cost > CAP_USD:
        print(f"  Skipping drilldown — would exceed cap.")
        return

    print("\n=== Executing drilldown ===")
    rows_iter = client.query(DRILLDOWN_SQL).result()
    schema = [f.name for f in rows_iter.schema]
    n = 0
    with open(OUT_DRILLDOWN, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(schema)
        for r in rows_iter:
            w.writerow([r[c] for c in schema])
            n += 1
    print(f"  drilldown            rows={n:>7,}   -> {OUT_DRILLDOWN}")


if __name__ == "__main__":
    main()
