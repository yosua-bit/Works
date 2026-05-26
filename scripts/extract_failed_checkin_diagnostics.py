"""
Pull raw data behind the Failed Check-In Diagnostics dashboard for 2026-01-01 .. 2026-05-19.

Mirrors the two virtual datasets defined in
scripts/seed_failed_checkin_dashboard.py, simplified to drop the Jinja
window-comparison machinery (no period labels, no prior-window union).

Run:
  python /tmp/pull_failed_checkin_diagnostics_jan_may.py
or via docker if you don't have BQ creds locally:
  docker cp /tmp/pull_failed_checkin_diagnostics_jan_may.py personal-bi-superset:/tmp/
  docker exec personal-bi-superset python /tmp/pull_failed_checkin_diagnostics_jan_may.py
"""
from google.cloud import bigquery

CURR_START = "2026-01-01"
CURR_END = "2026-05-19"
CAP_GB = 500
OUT_CASES = "/tmp/failed_checkin_cases_jan_may_2026.csv"
OUT_RATE = "/tmp/failed_checkin_daily_rate_jan_may_2026.csv"

CASES_SQL = f"""
WITH cases AS (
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
  WHERE case_created_date BETWEEN DATE('{CURR_START}') AND DATE('{CURR_END}')
),
itin_checkin AS (
  SELECT
    f.order_id,
    MIN(d.check_in_local_date) AS check_in_date
  FROM `prod-datarangers.data_warehouse.fact_accommodation_itinerary` f,
       UNNEST(f.itinerary_detail_list) d
  WHERE DATE(f.created_timestamp) >= DATE_SUB(DATE('{CURR_END}'), INTERVAL 24 MONTH)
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
    WHEN LOWER(c.supplier_type_name) LIKE 'agoda%'
      OR LOWER(c.supplier_type_name) LIKE 'expedia%'
      OR LOWER(c.supplier_type_name) LIKE 'travelgate%'
      OR LOWER(c.supplier_type_name) IN ('bcom','hotelbeds','pkfare','webbeds')
    THEN '3rd-party' ELSE 'Native (tiket)'
  END AS supplier_group,
  CASE
    WHEN i.check_in_date IS NULL THEN 'Unknown'
    WHEN c.case_created_date < i.check_in_date THEN 'Before check-in'
    WHEN c.case_created_date = i.check_in_date THEN 'On check-in day'
    ELSE 'After check-in'
  END AS case_timing_vs_checkin,
  DATE_DIFF(i.check_in_date, c.case_created_date, DAY) AS days_case_to_checkin,
  CASE WHEN c.cs_root_cause_name IS NULL OR c.cs_root_cause_name = ''
       THEN 'Missing' ELSE 'Filled' END AS root_cause_tag_status
FROM cases c
LEFT JOIN itin_checkin i USING(order_id)
"""

RATE_SQL = f"""
WITH order_id_to_date AS (
  SELECT order_id, MIN(DATE(order_created_timestamp, 'Asia/Jakarta')) AS booking_date
  FROM `prod-datarangers.data_warehouse.fact_accommodation_order_detail`
  WHERE DATE(order_created_timestamp)
        BETWEEN DATE_SUB(DATE('{CURR_START}'), INTERVAL 7 DAY) AND DATE('{CURR_END}')
  GROUP BY order_id
),
cases_agg AS (
  SELECT
    o.booking_date,
    c.cs_customer_type_name,
    c.property_type_name,
    c.commercial_area_name,
    c.property_tier_name,
    CASE
      WHEN LOWER(c.supplier_type_name) LIKE 'agoda%' THEN 'agoda'
      WHEN LOWER(c.supplier_type_name) LIKE 'travelgate%' THEN 'travelgate'
      ELSE LOWER(c.supplier_type_name)
    END AS supplier_normalized,
    COUNT(DISTINCT c.order_detail_id) AS failed_details
  FROM `prod-datarangers.data_mart.accommodation_failed_check_in_case` c
  JOIN order_id_to_date o USING(order_id)
  WHERE o.booking_date BETWEEN DATE('{CURR_START}') AND DATE('{CURR_END}')
  GROUP BY 1, 2, 3, 4, 5, 6
),
orders_agg AS (
  SELECT
    payment_jakarta_date AS booking_date,
    CASE WHEN customer_type_name = 'B2C' THEN 'B2C' ELSE 'B2B' END AS cs_customer_type_name,
    property_type_name,
    commercial_area_name,
    CASE
      WHEN preferred_partner_status_flag IS TRUE AND preferred_partner_tier_number = '1' THEN 'preferred partner'
      WHEN preferred_partner_status_flag IS TRUE AND preferred_partner_tier_number = '2' THEN 'preferred partner plus'
      ELSE 'Non Preferred Partner'
    END AS property_tier_name,
    CASE
      WHEN LOWER(ext_source_name) LIKE 'agoda%' THEN 'agoda'
      WHEN LOWER(ext_source_name) LIKE 'travelgate%' THEN 'travelgate'
      ELSE LOWER(ext_source_name)
    END AS supplier_normalized,
    SUM(order_detail_count) AS total_details
  FROM `prod-datarangers.data_mart.accommodation_order_summary_daily`
  WHERE payment_jakarta_date BETWEEN DATE('{CURR_START}') AND DATE('{CURR_END}')
  GROUP BY 1, 2, 3, 4, 5, 6
)
SELECT
  COALESCE(o.booking_date, c.booking_date) AS booking_date,
  COALESCE(o.cs_customer_type_name, c.cs_customer_type_name) AS cs_customer_type_name,
  COALESCE(o.property_type_name, c.property_type_name) AS property_type_name,
  COALESCE(o.commercial_area_name, c.commercial_area_name) AS commercial_area_name,
  COALESCE(o.property_tier_name, c.property_tier_name) AS property_tier_name,
  COALESCE(o.supplier_normalized, c.supplier_normalized) AS supplier_normalized,
  CASE WHEN COALESCE(o.supplier_normalized, c.supplier_normalized) = 'tiket'
       THEN 'Native (tiket)' ELSE '3rd-party' END AS supplier_group,
  COALESCE(c.failed_details, 0) AS failed_details,
  COALESCE(o.total_details, 0) AS total_details,
  SAFE_DIVIDE(c.failed_details, o.total_details) AS failure_rate_per_order
FROM orders_agg o
FULL OUTER JOIN cases_agg c
  USING(booking_date, cs_customer_type_name, property_type_name, commercial_area_name, property_tier_name, supplier_normalized)
"""

client = bigquery.Client(project="datamart-tiket")

queries = [("cases", CASES_SQL, OUT_CASES), ("daily_rate", RATE_SQL, OUT_RATE)]

print(f"Window: {CURR_START} .. {CURR_END}\n")
print("=== Dry-run cost estimates ===")
dry_cfg = bigquery.QueryJobConfig(dry_run=True, use_query_cache=False)
total_gb = 0
for name, sql, _ in queries:
    job = client.query(sql, job_config=dry_cfg)
    gb = job.total_bytes_processed / 1e9
    total_gb += gb
    print(f"  {name:<12}  {gb:>7.2f} GB   ${gb / 1000 * 6.25:>5.2f}")
print(f"  {'TOTAL':<12}  {total_gb:>7.2f} GB   ${total_gb / 1000 * 6.25:>5.2f}")

if total_gb > CAP_GB:
    print(f"\nABORT: total scan {total_gb:.1f} GB exceeds {CAP_GB} GB cap. "
          "Reduce window (e.g. last 3 months: CURR_START='2026-02-19') and rerun.")
    raise SystemExit(1)

print("\n=== Executing & writing CSVs ===")
import csv
for name, sql, out_path in queries:
    rows = client.query(sql).result()
    schema = [f.name for f in rows.schema]
    n = 0
    with open(out_path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(schema)
        for r in rows:
            w.writerow([r[c] for c in schema])
            n += 1
    print(f"  {name:<12}  rows={n:>7,}   -> {out_path}")
