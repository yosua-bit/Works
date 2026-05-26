"""
Impact-sizing extract for the Offline Travel Agent on B2B Corporate Dashboard initiative.

V3 (2026-05-25): Finance-aligned revenue source. Per BI lead review, GBV and Net
Revenue now come from `prod-datarangers.data_warehouse_order.fact_order_detail_financial_metric`
(the table Finance uses), not from per-vertical fact tables. One join replaces seven.
Net Revenue column is the one that includes cashback + redemption-rate adjustments:
`vertical_net_revenue_include_cashback_issuance_with_redemption_rate_in_idr_amount`.

Window: paid orders with order_created_timestamp in 2025-01-01 to 2026-01-01 (exclusive)
Jakarta time. Full calendar year 2025, 365 days, full seasonality cycle including
Ramadan 2025 (Feb 28 to Mar 30) and December school holidays.

The financial_metric join is filtered on payment_timestamp (the partition column on
that table) for the same date range, so partition pruning is preserved.

Cohort definitions (B2C only, reseller_type_name = 'none'):
  all_b2c           every paid B2C order in window (the denominator)
  broad             orders >= 20 AND distinct_contact_name / orders >= 0.95
  high_confidence   broad AND distinct_order_types >= 2
  very_high         orders >= 50 AND distinct_contact_name / orders >= 0.95
  extreme           orders >= 100 AND distinct_contact_name / orders >= 0.95

Each cohort tier is computed independently. An account can be in multiple tiers.

Outputs (long format so the simulation workbook can SUMIFS over them cleanly):

  /tmp/ota_impact_raw_long_v3.csv
    one row per (cohort_tier, order_type)
    columns: cohort_tier, order_type, accounts_in_tier, paid_orders, gbv_idr, nr_idr

  /tmp/ota_impact_raw_percentiles_v3.csv
    one row per (cohort_tier, percentile)
    columns: cohort_tier, percentile, orders, gbv_idr, nr_idr

  /tmp/ota_impact_raw_b2b_corp_v3.csv
    one row per order_type (the B2B Corporate benchmark, full year 2025).
    nr_idr is Finance-aligned (same column as the B2C cohort) for apples-to-apples.
    columns: cohort_tier, order_type, accounts_in_tier, paid_orders, gbv_idr, nr_idr

Cost cap: USD 1.00. Dry-run before execute.

Run:
  docker cp scripts/extract_ota_impact_sizing.py personal-bi-superset:/tmp/
  docker exec personal-bi-superset python /tmp/extract_ota_impact_sizing.py
"""

import csv
from google.cloud import bigquery

WINDOW_START = "2025-01-01"
WINDOW_END_EXCL = "2026-01-01"
MIN_ORDERS_BROAD = 20
MIN_ORDERS_VERY_HIGH = 50
MIN_ORDERS_EXTREME = 100
NAME_RATIO_THRESHOLD = 0.95
CAP_USD = 1.00

OUT_LONG = "/tmp/ota_impact_raw_long_v3.csv"
OUT_PCTL = "/tmp/ota_impact_raw_percentiles_v3.csv"
OUT_B2B  = "/tmp/ota_impact_raw_b2b_corp_v3.csv"


# ---------------------------------------------------------------------------
# Shared CTE block — B2C base orders + cohort memberships + financial metrics
# ---------------------------------------------------------------------------

# The financial_metric join is on order_id, filtered by payment_timestamp partition.
# Aggregated to order_id grain because financial_metric has one row per order_detail_id
# and multi-detail orders would otherwise inflate the SUM downstream.
B2C_CTE_BLOCK = f"""
WITH base_orders AS (
  SELECT
    account_id,
    order_id,
    LOWER(order_type_name) AS order_type,
    IF(NULLIF(TRIM(contact_name), '') IS NOT NULL,
       FARM_FINGERPRINT(LOWER(TRIM(contact_name))), NULL) AS contact_name_hash
  FROM `prod-datarangers.data_warehouse.fact_order`
  WHERE order_created_timestamp >= TIMESTAMP("{WINDOW_START} 00:00:00+07")
    AND order_created_timestamp <  TIMESTAMP("{WINDOW_END_EXCL} 00:00:00+07")
    AND reseller_type_name = 'none'
    AND order_status_paid_timestamp IS NOT NULL
),

account_features AS (
  SELECT
    account_id,
    COUNT(DISTINCT order_id) AS orders_count,
    COUNT(DISTINCT order_type) AS distinct_order_types,
    SAFE_DIVIDE(COUNT(DISTINCT contact_name_hash), COUNT(DISTINCT order_id)) AS name_ratio
  FROM base_orders
  GROUP BY account_id
),

cohort_memberships AS (
  SELECT account_id, 'all_b2c' AS cohort_tier FROM account_features
  UNION ALL
  SELECT account_id, 'broad'           FROM account_features
    WHERE orders_count >= {MIN_ORDERS_BROAD}     AND name_ratio >= {NAME_RATIO_THRESHOLD}
  UNION ALL
  SELECT account_id, 'high_confidence' FROM account_features
    WHERE orders_count >= {MIN_ORDERS_BROAD}     AND name_ratio >= {NAME_RATIO_THRESHOLD}
      AND distinct_order_types >= 2
  UNION ALL
  SELECT account_id, 'very_high'       FROM account_features
    WHERE orders_count >= {MIN_ORDERS_VERY_HIGH} AND name_ratio >= {NAME_RATIO_THRESHOLD}
  UNION ALL
  SELECT account_id, 'extreme'         FROM account_features
    WHERE orders_count >= {MIN_ORDERS_EXTREME}   AND name_ratio >= {NAME_RATIO_THRESHOLD}
),

cohort_counts AS (
  SELECT cohort_tier, COUNT(DISTINCT account_id) AS accounts_in_tier
  FROM cohort_memberships GROUP BY cohort_tier
),

-- Finance-aligned per-order revenue (Finance uses fact_order_detail_financial_metric).
-- Aggregate to order_id grain because the table has one row per order_detail_id.
financial_metric_rev AS (
  SELECT
    b.account_id,
    b.order_id,
    b.order_type,
    SUM(COALESCE(f.gbv_in_idr_amount, 0)) AS gbv_idr,
    SUM(COALESCE(f.vertical_net_revenue_include_cashback_issuance_with_redemption_rate_in_idr_amount, 0)) AS nr_idr
  FROM base_orders b
  JOIN `prod-datarangers.data_warehouse_order.fact_order_detail_financial_metric` f
    USING (order_id)
  WHERE f.payment_timestamp >= TIMESTAMP("{WINDOW_START} 00:00:00+07")
    AND f.payment_timestamp <  TIMESTAMP("{WINDOW_END_EXCL} 00:00:00+07")
  GROUP BY b.account_id, b.order_id, b.order_type
)
"""


# ---------------------------------------------------------------------------
# Query 1 — Long format: one row per (cohort_tier, order_type)
# ---------------------------------------------------------------------------

LONG_SQL = B2C_CTE_BLOCK + """
, cohort_x_type AS (
  SELECT
    cm.cohort_tier,
    pr.order_type,
    COUNT(DISTINCT pr.order_id) AS paid_orders,
    SUM(pr.gbv_idr) AS gbv_idr,
    SUM(pr.nr_idr)  AS nr_idr
  FROM cohort_memberships cm
  JOIN financial_metric_rev pr USING (account_id)
  GROUP BY cm.cohort_tier, pr.order_type
)

SELECT
  c.cohort_tier,
  c.order_type,
  cc.accounts_in_tier,
  c.paid_orders,
  c.gbv_idr,
  c.nr_idr
FROM cohort_x_type c
JOIN cohort_counts cc USING (cohort_tier)
ORDER BY
  CASE c.cohort_tier
    WHEN 'all_b2c'         THEN 1
    WHEN 'broad'           THEN 2
    WHEN 'high_confidence' THEN 3
    WHEN 'very_high'       THEN 4
    WHEN 'extreme'         THEN 5
    ELSE 6
  END,
  c.order_type
"""


# ---------------------------------------------------------------------------
# Query 2 — Per-agent percentile distribution per cohort_tier
# ---------------------------------------------------------------------------

PCTL_SQL = B2C_CTE_BLOCK + """
, per_agent_rev_totals AS (
  SELECT account_id, SUM(gbv_idr) AS gbv, SUM(nr_idr) AS nr
  FROM financial_metric_rev
  GROUP BY account_id
),
per_agent_order_counts AS (
  SELECT account_id, COUNT(DISTINCT order_id) AS orders
  FROM base_orders
  GROUP BY account_id
),
per_agent_totals AS (
  SELECT poc.account_id,
         poc.orders,
         COALESCE(prt.gbv, 0) AS gbv,
         COALESCE(prt.nr,  0) AS nr
  FROM per_agent_order_counts poc
  LEFT JOIN per_agent_rev_totals prt USING (account_id)
),
cohort_agent AS (
  SELECT cm.cohort_tier, pa.orders, pa.gbv, pa.nr
  FROM cohort_memberships cm
  JOIN per_agent_totals pa USING (account_id)
),
agg AS (
  SELECT cohort_tier,
    APPROX_QUANTILES(orders, 100) AS q_orders,
    APPROX_QUANTILES(gbv,    100) AS q_gbv,
    APPROX_QUANTILES(nr,     100) AS q_nr
  FROM cohort_agent
  GROUP BY cohort_tier
)

SELECT cohort_tier, 'P50' AS percentile, q_orders[OFFSET(50)] AS orders, q_gbv[OFFSET(50)] AS gbv_idr, q_nr[OFFSET(50)] AS nr_idr FROM agg
UNION ALL SELECT cohort_tier, 'P75', q_orders[OFFSET(75)], q_gbv[OFFSET(75)], q_nr[OFFSET(75)] FROM agg
UNION ALL SELECT cohort_tier, 'P95', q_orders[OFFSET(95)], q_gbv[OFFSET(95)], q_nr[OFFSET(95)] FROM agg
UNION ALL SELECT cohort_tier, 'P99', q_orders[OFFSET(99)], q_gbv[OFFSET(99)], q_nr[OFFSET(99)] FROM agg
ORDER BY
  CASE cohort_tier WHEN 'all_b2c' THEN 1 WHEN 'broad' THEN 2 WHEN 'high_confidence' THEN 3
                   WHEN 'very_high' THEN 4 WHEN 'extreme' THEN 5 ELSE 6 END,
  percentile
"""


# ---------------------------------------------------------------------------
# Query 3 — B2B Corporate benchmark (Finance-aligned NR for apples-to-apples)
# ---------------------------------------------------------------------------
#
# Cohort selection still uses b2b_corporate_order_detail_daily (need b2b_corporate_id),
# but GBV and Net Revenue per order come from fact_order_detail_financial_metric so the
# numbers are directly comparable with the B2C cohort above.

B2B_SQL = f"""
WITH b2b_corp_orders AS (
  SELECT
    b2b_corporate_id,
    order_id,
    LOWER(order_type_name) AS order_type
  FROM `prod-datarangers.data_mart.b2b_corporate_order_detail_daily`
  WHERE payment_date BETWEEN DATE("{WINDOW_START}") AND DATE_SUB(DATE("{WINDOW_END_EXCL}"), INTERVAL 1 DAY)
),

financial_metric_rev AS (
  SELECT
    b.b2b_corporate_id,
    b.order_id,
    b.order_type,
    SUM(COALESCE(f.gbv_in_idr_amount, 0)) AS gbv_idr,
    SUM(COALESCE(f.vertical_net_revenue_include_cashback_issuance_with_redemption_rate_in_idr_amount, 0)) AS nr_idr
  FROM b2b_corp_orders b
  JOIN `prod-datarangers.data_warehouse_order.fact_order_detail_financial_metric` f
    USING (order_id)
  WHERE f.payment_timestamp >= TIMESTAMP("{WINDOW_START} 00:00:00+07")
    AND f.payment_timestamp <  TIMESTAMP("{WINDOW_END_EXCL} 00:00:00+07")
  GROUP BY b.b2b_corporate_id, b.order_id, b.order_type
),

agg AS (
  SELECT order_type,
         COUNT(DISTINCT b2b_corporate_id) AS accounts_in_tier,
         COUNT(DISTINCT order_id) AS paid_orders,
         SUM(gbv_idr) AS gbv_idr,
         SUM(nr_idr)  AS nr_idr
  FROM financial_metric_rev
  GROUP BY order_type
)

SELECT 'b2b_corp_benchmark' AS cohort_tier,
       order_type, accounts_in_tier, paid_orders, gbv_idr, nr_idr
FROM agg
ORDER BY order_type
"""


def main():
    client = bigquery.Client(project="datamart-tiket")
    queries = [
        ("raw_long",      LONG_SQL, OUT_LONG),
        ("percentiles",   PCTL_SQL, OUT_PCTL),
        ("b2b_corp",      B2B_SQL,  OUT_B2B),
    ]

    print(f"Window: {WINDOW_START} to {WINDOW_END_EXCL} (full calendar year 2025)")
    print("V3: Finance-aligned via fact_order_detail_financial_metric")
    print("Cohorts: all_b2c, broad, high_confidence, very_high, extreme + b2b_corp_benchmark\n")

    print("=== Dry-run cost ===")
    dry_cfg = bigquery.QueryJobConfig(dry_run=True, use_query_cache=False)
    total_gb = 0
    for name, sql, _ in queries:
        job = client.query(sql, job_config=dry_cfg)
        gb = job.total_bytes_processed / 1e9
        total_gb += gb
        print(f"  {name:<20} {gb:>7.2f} GB   ${gb/1000*6.25:>6.4f}")
    total_cost = total_gb / 1000 * 6.25
    print(f"  {'TOTAL':<20} {total_gb:>7.2f} GB   ${total_cost:>6.4f}")

    if total_cost > CAP_USD:
        print(f"\nABORT: ${total_cost:.4f} exceeds cap ${CAP_USD:.2f}")
        raise SystemExit(1)

    print("\n=== Executing & writing CSVs ===")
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
        print(f"  {name:<20} rows={n:>5}   -> {out_path}")


if __name__ == "__main__":
    main()
