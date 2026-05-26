"""
CS-side check-in deep dive extract (2025 + YTD 2026).

Builds the three populations (matched / cs_only / booking_only) at order grain
plus a small set of denominator/dimensional summary CSVs. Pattern mirrors
scripts/extract_failed_checkin_diagnostics.py — idempotent, window-parameterized,
streams to CSV via csv.writer (NOT to_dataframe — db_dtypes is missing in container).

Run:
  docker cp scripts/extract_checkin_cs_deepdive.py personal-bi-superset:/tmp/
  docker exec personal-bi-superset python /tmp/extract_checkin_cs_deepdive.py
  docker cp personal-bi-superset:/tmp/checkin_cs_*.csv /tmp/

Cohort definitions (locked 2026-05-22 via discovery_run.py):
  - strict       = fact_customer_service_case.failed_check_in_reason_description IS NOT NULL
  - broad        = strict OR LOWER(case_category_level2_name) LIKE '%check in%'
                          OR LOWER(case_category_level3_name) LIKE '%check in%'
  - adjacent     = LOWER(case_category_level3_name) = 'tiket tidak issued' (post-pay pre-arrival)
                   OR LOWER(case_category_level2_name) = 'pemesanan tidak sesuai' (on-arrival mismatch)
                   OR LOWER(case_category_level2_name) = 'kendala booking'

Verified gotchas:
  - fact_customer_service_case.created_timestamp does NOT carry the +7d ETL bug
    (see reference-fact-customer-service-case-no-plus7-bug). Use as-is.
  - accommodation_failed_check_in_case.case_created_date DOES carry +7d. Not used here.
  - fact_accommodation_order_detail does NOT have customer_type_name or PP flags;
    those live on accommodation_order_summary_daily at daily/property grain.
    Joined via property_hash_id as a property-level lookup (95% match per shared_context).
  - fact_order is the cross-vertical truth and is required for reseller_type_name +
    order_status_failed_check_in_timestamp (post-issuance arrival failure).
"""
import csv
from google.cloud import bigquery
from google.cloud.bigquery import QueryJobConfig

START_DATE = "2025-01-01"
END_DATE_EXCL = "2026-05-23"  # exclusive — equivalent to "through 2026-05-22"

OUT_UNIFIED = "/tmp/checkin_cs_unified_2025_2026.csv"
OUT_DENOM = "/tmp/checkin_cs_denominators_2025_2026.csv"
OUT_ADJ = "/tmp/checkin_cs_adjacent_2025_2026.csv"

CAP_GB = 50


def dry_run_gb(client: bigquery.Client, sql: str, label: str) -> float:
    job = client.query(sql, job_config=QueryJobConfig(dry_run=True, use_query_cache=False))
    gb = job.total_bytes_processed / 1e9
    cost = job.total_bytes_processed / 1e12 * 6.25
    print(f"  [{label}] dry-run: {gb:.2f} GB  ~${cost:.4f}")
    return gb


def stream_to_csv(client: bigquery.Client, sql: str, out_path: str, label: str) -> int:
    print(f"  [{label}] running → {out_path}")
    rows = client.query(sql).result()
    schema = [f.name for f in rows.schema]
    n = 0
    with open(out_path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(schema)
        for r in rows:
            w.writerow([r[c] for c in schema])
            n += 1
    print(f"  [{label}] wrote {n:,} rows")
    return n


# Common WHERE clauses
CS_WHERE = f"""
  created_timestamp >= TIMESTAMP('{START_DATE}')
  AND created_timestamp <  TIMESTAMP('{END_DATE_EXCL}')
  AND case_product_mapping_name = 'Hotel'
""".strip()

AOD_WHERE = f"""
  order_created_timestamp >= TIMESTAMP('{START_DATE}')
  AND order_created_timestamp <  TIMESTAMP('{END_DATE_EXCL}')
""".strip()

FO_WHERE = f"""
  order_created_timestamp >= TIMESTAMP('{START_DATE}')
  AND order_created_timestamp <  TIMESTAMP('{END_DATE_EXCL}')
  AND LOWER(vertical_name) = 'accommodation'
""".strip()

AOSD_WHERE = f"""
  payment_jakarta_date >= DATE('{START_DATE}')
  AND payment_jakarta_date <  DATE('{END_DATE_EXCL}')
""".strip()


# ──────────────────────────────────────────────────────────────────────────────
# 1. UNIFIED order-grain extract: matched + cs_only + booking_only populations
# ──────────────────────────────────────────────────────────────────────────────
UNIFIED_SQL = f"""
WITH cs AS (
  SELECT
    order_id,
    case_id,
    case_number,
    created_timestamp,
    DATE(created_timestamp, 'Asia/Jakarta') AS case_date,
    case_category_level1_name AS l1,
    case_category_level2_name AS l2,
    case_category_level3_name AS l3,
    case_origin_name,
    CASE
      WHEN LOWER(case_origin_name) LIKE 'email%' THEN 'email'
      WHEN LOWER(case_origin_name) LIKE 'whatsapp%' THEN 'whatsapp'
      WHEN LOWER(case_origin_name) LIKE 'phone%' THEN 'phone'
      WHEN case_origin_name IN ('live chat','web','help center') THEN case_origin_name
      WHEN case_origin_name IN ('instagram','twitter','facebook','tiktok','outbound socmed') THEN 'social media'
      WHEN case_origin_name IN ('lpg','google docs','google play store','apple app store','walk in','internal','other') THEN 'other'
      ELSE COALESCE(case_origin_name, 'unknown')
    END AS channel_family,
    failed_check_in_reason_description,
    failed_check_in_penalty_in_idr_amount,
    case_target_sla_in_minute,
    case_actual_sla_in_minute,
    is_case_sla_violated_flag,
    is_fcr_flag,
    is_csat_flag,
    case_customer_rating_name,
    case_solved_timestamp,
    parent_case_id,
    -- cohort flags
    (failed_check_in_reason_description IS NOT NULL) AS is_strict_checkin,
    (failed_check_in_reason_description IS NOT NULL
     OR LOWER(case_category_level2_name) LIKE '%check in%'
     OR LOWER(case_category_level3_name) LIKE '%check in%') AS is_broad_checkin
  FROM `prod-datarangers.data_warehouse.fact_customer_service_case`
  WHERE {CS_WHERE}
    AND order_id IS NOT NULL
    AND case_category_level1_name IN ('request','inquiry','complaint')
),
cs_per_order AS (
  SELECT
    order_id,
    COUNT(*) AS n_cases,
    SUM(CASE WHEN is_strict_checkin THEN 1 ELSE 0 END) AS n_strict_checkin_cases,
    SUM(CASE WHEN is_broad_checkin THEN 1 ELSE 0 END) AS n_broad_checkin_cases,
    MAX(IF(is_broad_checkin, 1, 0)) = 1 AS has_broad_checkin,
    MAX(IF(is_strict_checkin, 1, 0)) = 1 AS has_strict_checkin,
    MIN(created_timestamp) AS first_case_ts,
    MIN(case_date) AS first_case_date,
    -- channel of FIRST case (for routing analysis)
    ANY_VALUE(channel_family HAVING MIN created_timestamp) AS first_case_channel,
    -- escalation depth (cases-per-order is a parent_case crude proxy)
    COUNT(DISTINCT parent_case_id) AS n_distinct_parents,
    -- resolution quality (volume-weighted on each order's cases)
    SUM(CASE WHEN is_case_sla_violated_flag THEN 1 ELSE 0 END) AS n_sla_breach,
    SUM(CASE WHEN is_fcr_flag THEN 1 ELSE 0 END) AS n_fcr,
    SUM(CASE WHEN is_csat_flag THEN 1 ELSE 0 END) AS n_csat,
    AVG(case_actual_sla_in_minute) AS avg_actual_sla_min,
    -- structured reason if any
    MAX(IF(is_strict_checkin, failed_check_in_reason_description, NULL)) AS sample_strict_reason,
    SUM(IFNULL(failed_check_in_penalty_in_idr_amount, 0)) AS total_penalty_idr
  FROM cs
  GROUP BY order_id
),
-- Booking-side: one row per order_id, ANY_VALUE rollup of order_detail-grain dims
aod_rollup AS (
  SELECT
    order_id,
    ANY_VALUE(reseller_type_name) AS reseller_type_name,
    -- supplier_normalized: collapse multi-shard suppliers to one bucket
    ANY_VALUE(
      CASE
        WHEN LOWER(supplier_type_name) LIKE 'agoda%' THEN 'agoda'
        WHEN LOWER(supplier_type_name) LIKE 'travelgate%' THEN 'travelgate'
        WHEN LOWER(supplier_type_name) LIKE 'expedia%' THEN 'expedia'
        ELSE LOWER(supplier_type_name)
      END
    ) AS supplier_normalized,
    ANY_VALUE(supplier_detail_name) AS supplier_detail_name,
    ANY_VALUE(property_hash_id) AS property_hash_id,
    ANY_VALUE(property_chain_name) AS property_chain_name,
    ANY_VALUE(property_country_name) AS property_country_name,
    ANY_VALUE(property_city_name) AS property_city_name,
    ANY_VALUE(property_area_name) AS property_area_name,
    ANY_VALUE(platform_name) AS aod_platform_name,
    ANY_VALUE(check_in_local_date) AS check_in_local_date,
    MIN(order_created_timestamp) AS booking_created_ts,
    MAX(CASE WHEN failed_issued_code IS NOT NULL THEN 1 ELSE 0 END) AS has_failed_issued_code,
    MAX(failed_issued_code) AS failed_issued_code,
    MAX(failed_issued_message_description) AS failed_issued_message_description,
    COUNT(*) AS n_order_details
  FROM `prod-datarangers.data_warehouse.fact_accommodation_order_detail`
  WHERE {AOD_WHERE}
  GROUP BY order_id
),
fo AS (
  SELECT
    order_id,
    ANY_VALUE(account_id) AS account_id,
    ANY_VALUE(reseller_type_name) AS fo_reseller_type_name,
    ANY_VALUE(platform_name) AS fo_platform_name,
    ANY_VALUE(order_status_name) AS order_status_name,
    ANY_VALUE(order_status_failed_check_in_timestamp) AS order_status_failed_check_in_timestamp,
    ANY_VALUE(order_status_failed_check_in_retry_timestamp) AS order_status_failed_check_in_retry_timestamp,
    ANY_VALUE(payment_timestamp) AS payment_timestamp
  FROM `prod-datarangers.data_warehouse.fact_order`
  WHERE {FO_WHERE}
  GROUP BY order_id
),
bookings AS (
  SELECT
    COALESCE(a.order_id, f.order_id) AS order_id,
    a.reseller_type_name,
    a.supplier_normalized,
    a.supplier_detail_name,
    a.property_hash_id,
    a.property_chain_name,
    a.property_country_name,
    a.property_city_name,
    a.property_area_name,
    a.aod_platform_name,
    a.check_in_local_date,
    a.booking_created_ts,
    a.has_failed_issued_code,
    a.failed_issued_code,
    a.failed_issued_message_description,
    a.n_order_details,
    f.account_id,
    f.fo_reseller_type_name,
    f.fo_platform_name,
    f.order_status_name,
    f.order_status_failed_check_in_timestamp,
    f.order_status_failed_check_in_retry_timestamp,
    f.payment_timestamp,
    CASE
      WHEN a.has_failed_issued_code = 1 OR f.order_status_failed_check_in_timestamp IS NOT NULL THEN 1
      ELSE 0
    END AS has_any_booking_failure
  FROM aod_rollup a
  FULL OUTER JOIN fo f USING(order_id)
),
-- Property-level PP / property_type lookup (dominant PP status per property within the window)
prop_pp AS (
  SELECT
    property_hash_id,
    ANY_VALUE(property_type_name) AS property_type_name,
    -- dominant PP status by booking-volume
    MAX(IF(preferred_partner_status_flag, 1, 0)) AS ever_pp_flag,
    ANY_VALUE(preferred_partner_tier_number) AS pp_tier,
    ANY_VALUE(commercial_area_name) AS commercial_area_name,
    ANY_VALUE(commercial_region_name) AS commercial_region_name
  FROM `prod-datarangers.data_mart.accommodation_order_summary_daily`
  WHERE {AOSD_WHERE}
  GROUP BY property_hash_id
)
SELECT
  COALESCE(b.order_id, c.order_id) AS order_id,
  -- POPULATION CLASSIFICATION (the headline of the deep dive)
  CASE
    WHEN b.has_any_booking_failure = 1 AND c.has_broad_checkin
      THEN 'matched'
    WHEN c.has_broad_checkin AND (b.has_any_booking_failure IS NULL OR b.has_any_booking_failure = 0)
      THEN 'cs_only'
    WHEN b.has_any_booking_failure = 1 AND (c.has_broad_checkin IS NULL OR c.has_broad_checkin = FALSE)
      THEN 'booking_only'
    -- ALL OTHER CS HOTEL cases (non-checkin) where booking exists - for context
    WHEN c.n_cases > 0 AND c.has_broad_checkin = FALSE
      THEN 'cs_other_hotel'
    ELSE 'other'
  END AS population,
  c.has_strict_checkin,
  c.has_broad_checkin,
  c.n_cases AS n_cs_cases,
  c.n_strict_checkin_cases,
  c.n_broad_checkin_cases,
  c.first_case_ts,
  c.first_case_date,
  c.first_case_channel,
  c.sample_strict_reason,
  c.total_penalty_idr,
  c.n_sla_breach,
  c.n_fcr,
  c.n_csat,
  c.avg_actual_sla_min,
  c.n_distinct_parents,
  -- booking-side
  b.has_any_booking_failure,
  b.has_failed_issued_code,
  b.failed_issued_code,
  b.failed_issued_message_description,
  b.order_status_name,
  b.order_status_failed_check_in_timestamp,
  b.order_status_failed_check_in_retry_timestamp,
  b.payment_timestamp,
  b.booking_created_ts,
  b.check_in_local_date,
  -- booking-side dims
  COALESCE(b.fo_reseller_type_name, b.reseller_type_name) AS reseller_type_name,
  COALESCE(b.fo_platform_name, b.aod_platform_name) AS platform_name,
  b.supplier_normalized,
  b.supplier_detail_name,
  b.property_hash_id,
  b.property_chain_name,
  b.property_country_name,
  b.property_city_name,
  b.property_area_name,
  b.account_id,
  -- property-level PP/type lookup
  pp.property_type_name,
  pp.ever_pp_flag,
  pp.pp_tier,
  pp.commercial_area_name,
  pp.commercial_region_name,
  -- lead time bucket at booking-side
  CASE
    WHEN b.check_in_local_date IS NULL OR b.payment_timestamp IS NULL THEN NULL
    ELSE DATE_DIFF(b.check_in_local_date, DATE(b.payment_timestamp, 'Asia/Jakarta'), DAY)
  END AS lead_days_at_payment
FROM bookings b
FULL OUTER JOIN cs_per_order c USING(order_id)
LEFT JOIN prop_pp pp ON b.property_hash_id = pp.property_hash_id
-- Filter to populations of interest: any case with broad-checkin tag, OR any booking with failure flag,
-- OR any Hotel CS contact at all (so we can compute the denominator on the CS side)
WHERE c.n_cases > 0
   OR b.has_any_booking_failure = 1
"""


# ──────────────────────────────────────────────────────────────────────────────
# 2. DENOMINATORS — month × dimension cuts, total bookings + total CS cases
# ──────────────────────────────────────────────────────────────────────────────
DENOM_SQL = f"""
WITH
booking_monthly AS (
  SELECT
    DATE_TRUNC(DATE(order_created_timestamp, 'Asia/Jakarta'), MONTH) AS booking_month,
    CASE
      WHEN LOWER(supplier_type_name) LIKE 'agoda%' THEN 'agoda'
      WHEN LOWER(supplier_type_name) LIKE 'travelgate%' THEN 'travelgate'
      WHEN LOWER(supplier_type_name) LIKE 'expedia%' THEN 'expedia'
      ELSE LOWER(supplier_type_name)
    END AS supplier_normalized,
    reseller_type_name,
    platform_name,
    COUNT(*) AS n_order_details,
    COUNT(DISTINCT order_id) AS n_orders,
    SUM(CASE WHEN failed_issued_code IS NOT NULL THEN 1 ELSE 0 END) AS n_failed_issued
  FROM `prod-datarangers.data_warehouse.fact_accommodation_order_detail`
  WHERE {AOD_WHERE}
  GROUP BY 1,2,3,4
),
order_status_monthly AS (
  SELECT
    DATE_TRUNC(DATE(order_created_timestamp, 'Asia/Jakarta'), MONTH) AS booking_month,
    reseller_type_name,
    platform_name,
    COUNT(*) AS n_orders,
    SUM(CASE WHEN order_status_failed_check_in_timestamp IS NOT NULL THEN 1 ELSE 0 END) AS n_failed_checkin_status
  FROM `prod-datarangers.data_warehouse.fact_order`
  WHERE {FO_WHERE}
  GROUP BY 1,2,3
),
aosd_monthly AS (
  SELECT
    DATE_TRUNC(payment_jakarta_date, MONTH) AS booking_month,
    customer_type_name,
    platform_name,
    CASE
      WHEN preferred_partner_status_flag IS TRUE AND preferred_partner_tier_number = '1' THEN 'preferred partner'
      WHEN preferred_partner_status_flag IS TRUE AND preferred_partner_tier_number = '2' THEN 'preferred partner plus'
      ELSE 'Non Preferred Partner'
    END AS property_tier_name,
    property_type_name,
    property_country_name,
    SUM(room_night_quantity) AS room_nights,
    SUM(gbv_amount) AS gbv
  FROM `prod-datarangers.data_mart.accommodation_order_summary_daily`
  WHERE {AOSD_WHERE}
  GROUP BY 1,2,3,4,5,6
),
cs_monthly AS (
  SELECT
    DATE_TRUNC(DATE(created_timestamp, 'Asia/Jakarta'), MONTH) AS case_month,
    case_category_level1_name AS l1,
    CASE
      WHEN LOWER(case_origin_name) LIKE 'email%' THEN 'email'
      WHEN LOWER(case_origin_name) LIKE 'whatsapp%' THEN 'whatsapp'
      WHEN LOWER(case_origin_name) LIKE 'phone%' THEN 'phone'
      WHEN case_origin_name IN ('live chat','web','help center') THEN case_origin_name
      WHEN case_origin_name IN ('instagram','twitter','facebook','tiktok','outbound socmed') THEN 'social media'
      ELSE 'other'
    END AS channel_family,
    COUNT(*) AS n_cases,
    SUM(CASE WHEN failed_check_in_reason_description IS NOT NULL THEN 1 ELSE 0 END) AS n_strict_checkin,
    SUM(CASE
      WHEN failed_check_in_reason_description IS NOT NULL
        OR LOWER(case_category_level2_name) LIKE '%check in%'
        OR LOWER(case_category_level3_name) LIKE '%check in%'
      THEN 1 ELSE 0 END) AS n_broad_checkin,
    SUM(CASE WHEN is_case_sla_violated_flag THEN 1 ELSE 0 END) AS n_sla_breach,
    SUM(CASE WHEN is_fcr_flag THEN 1 ELSE 0 END) AS n_fcr,
    SUM(CASE WHEN is_csat_flag THEN 1 ELSE 0 END) AS n_csat,
    AVG(case_actual_sla_in_minute) AS avg_actual_sla_min
  FROM `prod-datarangers.data_warehouse.fact_customer_service_case`
  WHERE {CS_WHERE}
  GROUP BY 1,2,3
)
SELECT 'booking_by_supplier' AS metric, CAST(booking_month AS STRING) AS dim1,
       supplier_normalized AS dim2, reseller_type_name AS dim3, platform_name AS dim4,
       NULL AS dim5, NULL AS dim6,
       n_order_details AS v_n_details, n_orders AS v_n_orders,
       n_failed_issued AS v_n_failed_issued, NULL AS v_n_failed_checkin_status,
       NULL AS v_room_nights, NULL AS v_gbv,
       NULL AS v_n_cases, NULL AS v_n_strict, NULL AS v_n_broad,
       NULL AS v_n_sla_breach, NULL AS v_n_fcr, NULL AS v_n_csat, NULL AS v_avg_sla_min
FROM booking_monthly
UNION ALL
SELECT 'order_status_monthly', CAST(booking_month AS STRING), reseller_type_name, platform_name, NULL, NULL, NULL,
       NULL, n_orders, NULL, n_failed_checkin_status, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL
FROM order_status_monthly
UNION ALL
SELECT 'aosd_monthly', CAST(booking_month AS STRING), customer_type_name, platform_name, property_tier_name, property_type_name, property_country_name,
       NULL, NULL, NULL, NULL, room_nights, gbv, NULL, NULL, NULL, NULL, NULL, NULL, NULL
FROM aosd_monthly
UNION ALL
SELECT 'cs_monthly', CAST(case_month AS STRING), l1, channel_family, NULL, NULL, NULL,
       NULL, NULL, NULL, NULL, NULL, NULL, n_cases, n_strict_checkin, n_broad_checkin,
       n_sla_breach, n_fcr, n_csat, avg_actual_sla_min
FROM cs_monthly
"""


# ──────────────────────────────────────────────────────────────────────────────
# 3. ADJACENT cohorts (paid→not-issued, pemesanan tidak sesuai, kendala booking)
#    Report-only, kept out of main check-in cohort but as context volume.
# ──────────────────────────────────────────────────────────────────────────────
ADJ_SQL = f"""
SELECT
  DATE_TRUNC(DATE(created_timestamp, 'Asia/Jakarta'), MONTH) AS case_month,
  CASE
    WHEN LOWER(case_category_level3_name) = 'tiket tidak issued' THEN 'paid_not_issued'
    WHEN LOWER(case_category_level2_name) = 'pemesanan tidak sesuai' THEN 'order_mismatch_on_arrival'
    WHEN LOWER(case_category_level2_name) = 'kendala booking' THEN 'pre_checkin_booking_friction'
    ELSE 'other'
  END AS adjacent_cohort,
  case_category_level2_name AS l2,
  case_category_level3_name AS l3,
  CASE
    WHEN LOWER(case_origin_name) LIKE 'email%' THEN 'email'
    WHEN LOWER(case_origin_name) LIKE 'whatsapp%' THEN 'whatsapp'
    WHEN LOWER(case_origin_name) LIKE 'phone%' THEN 'phone'
    WHEN case_origin_name IN ('live chat','web','help center') THEN case_origin_name
    ELSE 'other'
  END AS channel_family,
  COUNT(*) AS n_cases,
  SUM(CASE WHEN is_case_sla_violated_flag THEN 1 ELSE 0 END) AS n_sla_breach,
  SUM(CASE WHEN is_fcr_flag THEN 1 ELSE 0 END) AS n_fcr,
  SUM(CASE WHEN is_csat_flag THEN 1 ELSE 0 END) AS n_csat,
  AVG(case_actual_sla_in_minute) AS avg_actual_sla_min
FROM `prod-datarangers.data_warehouse.fact_customer_service_case`
WHERE {CS_WHERE}
  AND (
       LOWER(case_category_level3_name) = 'tiket tidak issued'
    OR LOWER(case_category_level2_name) = 'pemesanan tidak sesuai'
    OR LOWER(case_category_level2_name) = 'kendala booking'
  )
GROUP BY 1,2,3,4,5
ORDER BY 1,2,3,4,5
"""


def main():
    client = bigquery.Client(project="datamart-tiket")
    print(f"\n=== Dry-run cost estimates (window: {START_DATE} → {END_DATE_EXCL}) ===")
    g1 = dry_run_gb(client, UNIFIED_SQL, "unified")
    g2 = dry_run_gb(client, DENOM_SQL, "denominators")
    g3 = dry_run_gb(client, ADJ_SQL, "adjacent")
    total = g1 + g2 + g3
    print(f"  TOTAL: {total:.2f} GB  ~${total/1000*6.25:.4f}")
    if total > CAP_GB:
        print(f"\n  ABORT — exceeds cap of {CAP_GB} GB. Narrow the window or columns.")
        return

    print("\n=== Executing ===")
    stream_to_csv(client, UNIFIED_SQL, OUT_UNIFIED, "unified")
    stream_to_csv(client, DENOM_SQL, OUT_DENOM, "denominators")
    stream_to_csv(client, ADJ_SQL, OUT_ADJ, "adjacent")

    print("\nDone.")
    print(f"  {OUT_UNIFIED}")
    print(f"  {OUT_DENOM}")
    print(f"  {OUT_ADJ}")


if __name__ == "__main__":
    main()
