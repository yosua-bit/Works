# Offline Travel Agent (OTA) Detection — Topic Context

Companion to `shared_context.md`. Read this file when working on questions about informal offline travel agents hiding in the B2C taxonomy on tiket.com.

To resume work in a new session: read both `shared_context.md` and this file.

Last updated: 2026-05-20.

---

## Question this work answers

Can we identify B2C accounts (`reseller_type_name = 'none'`) whose booking behaviour matches an informal offline travel agent / neighbourhood reseller, rather than a personal-use customer? Examples include rapid-cadence multi-vertical bookings, many distinct end-customer identities tied to a single account, wide destination footprint.

Always exclude B2B Corporate (covered by `reseller_type_name = 'none'` filter automatically since corporate uses `b2b_corporate`).

## Primary data source — `fact_order` per-order contact fields

`prod-datarangers.data_warehouse.fact_order` (83 GB, 220M rows, partitioned on `order_created_timestamp`, clustered on `payment_timestamp, order_status_name, vertical_name, platform_name`) is the anchor. The four PII fields used as identity-heterogeneity signals:

| Field | Type | Use |
|---|---|---|
| `contact_name` | STRING | Booker-submitted contact for the booking. For an offline agent this is usually the END CUSTOMER's name. |
| `contact_phone_number` | STRING | Normalise via `REGEXP_REPLACE(x, r'[^0-9]', '')` before hashing. |
| `contact_email_address` | STRING | Normalise to lowercase + trim. |
| `customer_ip_address` | STRING | Per-order IP. |

**Privacy pattern (mandatory):** hash via `FARM_FINGERPRINT` at source. Empty / NULL inputs must stay NULL (don't fingerprint empty string, it returns a constant that inflates distinct counts):

```sql
IF(NULLIF(TRIM(contact_name), '') IS NOT NULL,
   FARM_FINGERPRINT(LOWER(TRIM(contact_name))), NULL) AS contact_name_hash
```

Only distinct-count aggregates of these hashes should leave BigQuery. Never write raw values to CSV.

**Why these fields matter:** the per-vertical detail tables (`fact_accommodation_order_detail`, `fact_flight_order_detail`, `fact_train_order_detail`) do NOT carry a flat passenger/guest name column. `fact_accommodation_order_detail.guest_list` is a RECORD that's expensive to UNNEST. `fact_order` contact_name is flat, cross-vertical, and for offline-agent detection it's the stronger signal anyway (agents fill in the client's contact at checkout).

## Secondary data source — `fact_accommodation_order_detail`

Used only for hotel-side destination diversity and lead-time features. Join on `order_id` after filtering both sides on `order_created_timestamp` (the partition key on both tables — same name, same type).

Useful columns: `property_hash_id`, `property_city_name`, `property_country_name`, `check_in_local_date`, `night_quantity`, `is_order_issued_flag`. No `account_id` here — must come from `fact_order`.

## Feature set — 18 features in 4 families

Computed per B2C account, 90-day window, accounts with ≥3 paid orders only.

| Family | Feature | Source | Signal direction |
|---|---|---|---|
| Velocity | `orders_count` | fact_order | ASC (more = more agent-like) |
| Velocity | `distinct_booking_days` | fact_order | ASC |
| Velocity | `max_orders_single_day` | fact_order | ASC |
| Velocity | `median_inter_arrival_hours` | fact_order | **DESC** (lower = more agent-like) |
| Multi-vertical | `distinct_verticals` | fact_order | ASC |
| Multi-vertical | `same_day_multi_vertical_days` | fact_order | ASC |
| Multi-vertical | `hotel_flight_same_day_pairs` | fact_order | ASC |
| Destination diversity | `distinct_destination_countries` | accom detail | ASC |
| Destination diversity | `distinct_destination_cities` | accom detail | ASC |
| Destination diversity | `distinct_property_hash_ids` | accom detail | ASC |
| Contact identity | `distinct_contact_names` | fact_order | ASC |
| Contact identity | `distinct_contact_phones` | fact_order | ASC |
| Contact identity | `distinct_contact_emails` | fact_order | ASC |
| Contact identity | `name_to_order_ratio` | derived | ASC (only meaningful when `orders_count` is large) |
| Contact identity | `phone_to_order_ratio` | derived | ASC |
| Contact identity | `distinct_customer_ips` | fact_order | ASC |
| Stay heterogeneity | `nights_iqr` | accom detail | ASC |
| Stay heterogeneity | `pct_last_minute_bookings` | accom detail | ASC |

Composite score = mean of 18 percentile ranks computed within the B2C ≥3-orders pool. Range 0 to 1. Higher = more agent-like.

## Financial impact reporting standard (locked 2026-05-21)

When sizing the financial impact of the Offline Travel Agent initiative, **always report four metrics in this order**:

1. **Total paid orders generated** (the headline, most stable across periods)
2. **GBV in IDR** (volume × value)
3. **Net Revenue in IDR** (canonical tiket-side margin KPI; matches the deck's "NR" target)
4. **NR per order in IDR** (unit economics)

**Why orders is the lead metric**: IDR is currently volatile. GBV and NR figures move quarter to quarter from currency drift alone, not from cohort behaviour change. Order count is invariant to that. When we present impact externally or commit to targets, lead with orders so the number is defensible regardless of FX swings, then layer the IDR figures with the understood caveat.

**Why NR over Gross Revenue**: NR (`revenue_component`) is the canonical tiket curated financial KPI used in tribe-level reporting. Gross Revenue (NR + subsidies + incentives + cashback) is constructible per vertical but each vertical splits the subsidy components into different fields, so it's high-friction and not requested. Only `fact_train_order_detail` exposes both `gross_revenue_component_amount` and `net_revenue_component_amount` cleanly paired. Do not build Gross Revenue across verticals unless someone specifically asks.

### Financial field mapping (single source, V3 2026-05-25)

**Use the unified Finance table for GBV and Net Revenue.** Per-vertical fact tables are no longer the source for impact sizing.

| Field | Source |
|---|---|
| GBV per order, all verticals | `prod-datarangers.data_warehouse_order.fact_order_detail_financial_metric.gbv_in_idr_amount` |
| Net Revenue per order, all verticals | `prod-datarangers.data_warehouse_order.fact_order_detail_financial_metric.vertical_net_revenue_include_cashback_issuance_with_redemption_rate_in_idr_amount` |
| Join key | `order_id` (table is at `order_detail_id` grain; aggregate to order_id via SUM in the CTE) |
| Partition column | `payment_timestamp` (NOT `order_created_timestamp`) |
| Clustering | `data_source_name, b2b_type_name, order_type_name, platform_name` |
| Size | 76 GB, 80M rows |

The NR column above includes cashback issuance cost adjusted by expected redemption rate. This matches what Finance reports. See [[reference-fact-order-detail-financial-metric]].

V2 used per-vertical fact tables (`fact_accommodation_order_detail`, `fact_flight_order_detail`, etc.) — that mapping is DEPRECATED. V2 missed ferry and giftcard_product verticals entirely, and used a "gross" NR column that didn't subtract cashback. Do not use the V2 mapping for new work.

### Comparison anchor

When benchmarking the cohort against B2B Corporate, use **per-corporate orders** as the primary anchor (not Net Revenue per corporate), for the same FX-stability reason. The B2B Corp benchmark sits in `prod-datarangers.data_mart.b2b_corporate_order_detail_daily` with `gbv_amount` and `b2b_corporate_service_fee_amount` as the IDR fields.

## Build artefacts

### Round 1 - Detection (90-day window, 2026-02-20 to 2026-05-20)

| File | Purpose |
|---|---|
| [scripts/extract_suspected_offline_travel_agents.py](scripts/extract_suspected_offline_travel_agents.py) | OTA detection extract. 18-feature composite score, top 500 ranked accounts. |
| [notes/suspected_ota_methodology_2026_q1.md](notes/suspected_ota_methodology_2026_q1.md) | VP-ready memo: methodology, caveats, findings, sizing, cross-functional asks. |
| `/tmp/suspected_ota_b2c_scored_top500.csv` | Top-500 ranked B2C accounts + 18 features + composite_score. |
| `/tmp/suspected_ota_affiliate_centroid.csv` | Affiliate cohort centroid (p25 / p50 / p75 per feature). |
| `/tmp/suspected_ota_b2c_population.csv` | B2C population distribution (p25 / p50 / p75 / p95 / p99 per feature). |
| `/tmp/suspected_ota_top_drilldown.csv` | Per-order rows (1,711 rows) for the top 10 flagged accounts (spot check). |

Cost to rebuild: $0.07 (4 queries, ~10 GB total scan).

### Round 2 - Impact simulation (full calendar year 2025, all verticals)

| File | Purpose |
|---|---|
| [scripts/extract_ota_impact_sizing.py](scripts/extract_ota_impact_sizing.py) | Pulls cohort x order_type aggregates (orders, GBV, NR), per-agent percentile distribution, and B2B Corporate benchmark. Long-format outputs. |
| [scripts/build_ota_impact_simulation.py](scripts/build_ota_impact_simulation.py) | Builds the 10-tab impact simulation workbook. SUMIFS-driven; raw data and assumption layers decoupled. |
| `../product-ideation/offline-travel-agent/analyses/ota_impact_simulation_2026_05_21.xlsx` | **V1 (deprecated)**. Used non-industry-standard mechanics (NR uplift as service fee, markup capture from agent). Kept for comparison. |
| `../product-ideation/offline-travel-agent/analyses/ota_impact_simulation_2026_05_21_v2_industry_standard.xlsx` | **V2 (deprecated)**. Industry-standard mechanics from via.com/TBO benchmark, but used per-vertical fact tables for revenue and missed ferry+giftcard. Kept for comparison. |
| `../product-ideation/offline-travel-agent/analyses/ota_impact_simulation_2026_05_25_v3_finance_aligned.xlsx` | **V3 (current)**. Finance-aligned via `fact_order_detail_financial_metric` per BI lead review 2026-05-25. Includes new Tab 9 v2_vs_v3_diff for side-by-side comparison. |
| `/tmp/ota_impact_raw_long.csv` | Cohort x order_type long format (5 cohorts x 7 verticals = 35 rows). |
| `/tmp/ota_impact_raw_percentiles.csv` | Per-agent P50, P75, P95, P99 by cohort. |
| `/tmp/ota_impact_raw_b2b_corp.csv` | B2B Corporate benchmark by order_type. |

Cost to rebuild: $0.085 (3 queries, ~13.5 GB total scan).

### Workbook structure (10 tabs)

| Tab | Purpose | Editable |
|---|---|---|
| `1_readme` | Purpose, how-to-read, glossary, year mapping | No |
| `2a_raw_data_long` | Cohort x order_type aggregates (5 cohorts, 7 verticals, 35 rows) | BI refresh only |
| `2b_raw_data_b2b_corp` | B2B Corporate benchmark | BI refresh only |
| `2c_raw_data_percentiles` | Per-agent percentile distribution | BI refresh only |
| `3_methodology_sql` | The 3 SQL queries pasted as text for BI re-run | No |
| `4_assumptions` | Yellow editable cells. Conservative + Base + Stretch + Override | Yes |
| `5_calc_engine` | SUMIFS / formula chain pulling baseline from `2a_raw_data_long` | No |
| `6_scenarios` | Slide-ready output. 4 scenarios x 4 years (2026 H2 / 2027 / 2028 / 2029) | No |
| `7_sensitivity` | Two two-way tables (active x uplift, walk-away x markup capture) | Headers editable |
| `8_risks` | Risk register with quantified probability x impact haircuts | Probability + impact editable |

### Round 2 key findings (full year 2025 data)

Validates and extends the Round 1 sizing on a full-year window.

| Cohort tier | Accounts | Paid orders | Share of B2C orders |
|---|---:|---:|---:|
| all_b2c | 4,109,788 | 17,008,318 | 100.00 percent |
| broad (orders >= 20 AND name ratio >= 0.95) | 122,038 | 5,420,481 | 31.87 percent |
| high_confidence (broad AND 2+ verticals) | 109,388 | 4,919,517 | 28.92 percent |
| very_high (orders >= 50 AND name ratio >= 0.95) | 24,340 | 2,627,375 | 15.45 percent |
| extreme (orders >= 100 AND name ratio >= 0.95) | 7,228 | 1,509,580 | 8.88 percent |

Per-agent Net Revenue distribution (full year 2025, IDR):

| Cohort | P50 | P75 | P95 | P99 |
|---|---:|---:|---:|---:|
| extreme | 13,411,098 | 22,367,716 | 59,803,536 | 130,011,234 |
| very_high | 6,368,132 | 10,781,962 | 30,699,758 | 76,141,871 |
| high_confidence | 2,564,177 | 4,410,342 | 12,004,205 | 31,387,264 |
| broad | 2,453,588 | 4,253,655 | 11,707,244 | 31,438,674 |
| all_b2c | 101,898 | 285,875 | 1,317,317 | 3,928,195 |

The April deck's implied IDR 256M Net Revenue per agent per year sits just above the 99th percentile of the extreme cohort. Even the Stretch scenario in the workbook reaches IDR 11M Net Revenue per agent in 2027 Y1, **23 times below the deck's IDR 256M per agent**. The 2029 Y3 Stretch case reaches IDR 6.07B total Net Incremental NR, mapping the deck's Y1 number to roughly 2030 to 2031 in a defensible ramp.

### Round 2 V2 - Industry-standard revenue mechanics (locked 2026-05-21)

After benchmarking via.com Indonesia and TBO Holidays (the two closest competitor neck-to-neck matches), the revenue stream model was replaced. The old mechanics (NR uplift as service fee, markup capture from agent) are not industry-practice. Industry-standard mechanics:

- **B2B rate negotiation lift** (positive): tiket negotiates better supplier rates as a B2B aggregator. Captured as uplift on baseline NR per order, invisible to the agent. Requires Commercial-Supply negotiation. Defaults Cons 5 / Base 15 / Stretch 30 percent.
- **Commission share to agent** (negative, cost to tiket): tiket gives the agent a slice of supplier commission as their incentive to formalise. Industry standard (Expedia TAAP, Viator, Traveloka Affiliate all do this). Requires the Commission Engine product. Defaults Cons 20 / Base 40 / Stretch 60 percent.
- **Subscription revenue** (positive): per-agent monthly fee for Agent Mode platform access. Opsigo-style SaaS. Requires billing infrastructure. Defaults Cons 0 / Base IDR 250k / Stretch IDR 1M per month.
- **Deposit float** (context only, not revenue): via.com Indonesia minimum IDR 1M. Working capital benefit. Defaults Cons IDR 5M / Base IDR 15M / Stretch IDR 50M per agent.

Key finding under V2 mechanics: **subscription is the load-bearing revenue stream**. Without subscription, even the Stretch scenario produces roughly IDR 110M Net Incremental NR in 2027, very similar to V1. With subscription at IDR 1M per agent per month, Stretch 2027 reaches IDR 1.07B, with subscription contributing IDR 960M (about 90 percent of the incremental).

V2 Net Incremental NR table (2027 Y1):

| Scenario | V1 (service-fee model) | V2 (industry-standard) |
|---:|---:|---:|
| Conservative | -39M | -104M |
| Base | +393M | +107M |
| Stretch | +1,100M | +1,070M |

The Conservative case is more negative under V2 because the commission-share-to-agent cost exceeds the B2B rate lift gain at low subscription assumptions. The Stretch case is roughly unchanged because subscription replaces the removed service-fee and markup-capture streams.

**Override usage pattern**: if any of the new revenue features are not built yet (Commission Engine, subscription billing), set the corresponding lever to 0 in the Override column. The model handles zeroes gracefully and shows what revenue we earn from JUST volume lift in that case (typically much lower than Base).

### Round 2 V3 - Finance-aligned source (locked 2026-05-25)

After BI lead review of the V2 workbook, two methodology issues surfaced and got fixed in V3:

1. **GBV and Net Revenue now pull from `fact_order_detail_financial_metric`** (the table Finance uses). The Finance NR column subtracts cashback issuance cost at expected redemption rate; V2 used a gross NR that did not.
2. **Ferry and giftcard_product verticals are now captured.** V2 only joined to 7 per-vertical fact tables and silently excluded these. Ferry turned out to be a major behaviour for the suspect cohort: extreme tier averages ~99 ferry orders per agent per year (Indonesian neighbourhood agents heavily book inter-island ferry tickets).

V2 vs V3 cohort totals (full year 2025):

| Cohort | Orders V2 → V3 | GBV V2 → V3 | NR V2 → V3 | NR per agent per year V2 → V3 |
|---|---|---|---|---|
| all_b2c | +4.0 percent | +2.7 percent | -31.3 percent | IDR 359k → 247k |
| broad | +13.1 percent | +5.6 percent | -31.6 percent | IDR 4.17M → 2.85M |
| high_confidence | +1.2 percent | +1.6 percent | -31.4 percent | IDR 4.31M → 2.96M |
| very_high | +27.2 percent | +9.6 percent | -36.4 percent | IDR 10.48M → 6.66M |
| extreme | **+46.8 percent** | +14.7 percent | **-42.3 percent** | IDR 20.7M → **12.0M** |

Per-agent NR percentile for the extreme cohort (V2 → V3):
- P50: IDR 13.4M → 8.0M (-40 percent)
- P95: IDR 59.8M → 37.4M (-37 percent)
- P99: IDR 130M → 75.7M (-42 percent)

B2B Corp benchmark: V2 used `b2b_corporate_service_fee_amount` (narrow platform fee). V3 uses Finance NR (full tiket margin). Result: B2B Corp NR per account is 2.5x to 4.7x higher than V2 reported — this is the correct apples-to-apples reference.

**Implication for the April deck IDR 256M / agent / year target**:
- Under V3, target sits at ~3.4x the P99 of extreme cohort (wider gap than V2's 2.0x).
- BUT V3 shows a typical B2B Corp account already generates IDR 100M to 200M per year of Finance-NR.
- So the deck target IS achievable IF Agent Mode agents perform at B2B-Corp-scale volume per account. Requires Agent Mode to be a real share-of-wallet shift, not a thin overlay.

Workbook scenario output (2027 Y1 Net Incremental NR) barely changed for Base/Stretch because subscription is the dominant lever and is unaffected by per-order NR. The lower V3 baseline NR roughly cancels with the lower V3 cannibalization haircut (both derive from baseline NR per agent).

| Scenario | V2 2027 NI NR | V3 2027 NI NR |
|---|---:|---:|
| Conservative | -IDR 104M | -IDR 60M (less negative; subscription = 0 so lower baseline NR mostly helps) |
| Base | +IDR 107M | +IDR 111M |
| Stretch | +IDR 1.07B | +IDR 1.04B |

See [Tab 9 v2_vs_v3_diff in the V3 workbook](../product-ideation/offline-travel-agent/analyses/ota_impact_simulation_2026_05_25_v3_finance_aligned.xlsx) for side-by-side numerical detail.

## Findings cache (90 days, 2026-02-20 to 2026-05-20)

**Segment sizing**:

| Threshold | Accounts | Paid orders | % of B2C accounts | % of B2C orders |
|---|---:|---:|---:|---:|
| Overall B2C in window | 1,634,392 | 3,926,413 | 100.00% | 100.00% |
| 3+ orders (scored pool) | 381,176 | 2,347,138 | 23.32% | 59.78% |
| 20+ orders AND ratio≥0.95 | 10,448 | 445,943 | 0.64% | 11.36% |
| 20+ orders AND ratio≥0.95 AND 2+ verticals | **7,812** | **331,706** | **0.48%** | **8.45%** |
| 50+ orders AND ratio≥0.95 | 2,014 | 209,903 | 0.12% | 5.35% |
| 100+ orders AND ratio≥0.95 | 635 | 117,148 | 0.04% | 2.98% |

**Top of the score** (composite ≥0.74, top 500): 100% have `name_to_order_ratio = 1.0`. 91% have ≥20 orders. 44% have ≥50. 19% have ≥100. Maximum is 742 orders / 90 days. Median inter-arrival = 13 hours. 82% book again within 24 hours on average.

**Vertical mix is transport-led, NOT flight-led**: among the top 10, transport orders (train, bus, transfer, car rental) outnumber accommodation by 1.5 to 4×. Zero of the top 500 have any hotel+flight same-day pair. Footprint is Indonesian domestic (Jakarta, Surabaya, Medan, Bandung, Semarang, Balikpapan, Denpasar). Profile fits: small Indonesian neighbourhood travel shops booking train + hotel for local walk-in clients.

## Critical gotchas

1. **Do NOT use formal affiliate cohort as positive labels.** `reseller_type_name IN ('b2b_affiliate','b2b2c_affiliate')` accounts have median 4 orders / 1 vertical / 1 property in 90 days. They look like metasearch downstream pipes, not bulk-booking offline agents. The B2C tail is the offline-agent population; the formal affiliates are something else entirely. Any V2 supervised model must find a different positive label source.

2. **The `name_to_order_ratio` is bimodal in B2C.** Median across the full population is 1.0 because the median B2C account only has 4 paid orders in 90 days (and 4 different friends/family contacts is normal). The ratio is informative ONLY in combination with high `orders_count`. Do not threshold on ratio alone.

3. **`hotel_flight_same_day_pairs` is degenerate at the top tier** — 0% of top 500 have any. Keep it in the feature set for completeness, but don't expect it to discriminate within the suspect tail. It still earns its keep elsewhere by suppressing some false positives (true power-user trip planners DO bundle hotel + flight).

4. **`fact_accommodation_order_detail` is hotel + nha only.** Transport / entertainment vertical-detail tables exist separately (`fact_train_order_detail`, `fact_bus_order_detail`, `fact_car_rental_order_detail`, `fact_airport_transfer_order_detail`). Destination diversity features in V1 only cover the hotel side. If the question becomes "transport reseller behaviour", join the relevant per-vertical fact table.

5. **The composite_score range across the top 500 is tight (0.7478 to 0.8006).** The score doesn't have a sharp cliff at top-500 — the right operational threshold is the rule-based one (e.g., "20+ orders AND ratio≥0.95 AND 2+ verticals"), not a composite percentile.

6. **`contact_name` is the BOOKER's submitted contact, not guaranteed to be the END CUSTOMER.** If an agent enters their own name and only puts the client in nested `guest_list`, the ratio is upper-bounded by 1/N. A small sample check on `fact_accommodation_order_detail.guest_list[0].name` vs `fact_order.contact_name` would close this. Not yet done.

## What's out of scope for V1 (and why)

- Productionised dashboard or recurring refresh — Dadan asked for one-shot.
- Logistic-regression supervised model — no valid positive labels (see gotcha #1).
- Cross-checking against `fact_event_property` for device or IP geographic mismatch — expensive and current behavioural score is already decisive.
- Payment-instrument repetition signal — requires joining payment fact tables not yet inventoried.
- Action workflow for flagged accounts — B2B Affiliate Sales decides, not the analyst.

## Recommended V2 follow-ups (in priority order)

1. Sample check `contact_name` vs `guest_list` to confirm contact_name is the end customer (closes gotcha #6).
2. Cross-check top-500 list against B2B Affiliate Sales CRM for existing leads.
3. Extend the window to 180 days and check whether the segment is stable or fluctuates with Indonesian holiday cycles (June school holidays + Ramadan).
4. Score over rolling 90-day windows monthly to identify newly-emerged agent accounts (operational monitoring use case).
5. Add transport-vertical destination diversity using `fact_train_order_detail` station fields.
6. Pull payment-instrument data and check whether flagged accounts use one or two payment methods across hundreds of "different customer" bookings (corroboration signal).

## Competitor benchmarks (researched 2026-05-21)

The two closest neck-to-neck competitors to what tiket is building.

### via.com Indonesia (the direct match)

- Live in Indonesia, same target market. Same model tiket is trying to replicate.
- Active deposit: minimum IDR 1M to register. Single balance covers flights, hotels, train, bus, tour packages, plus PPOB utility bills, phone top-up, BPJS, GoPay.
- Wallet top-up 24/7.
- Agent revenue mechanic: gets NTA (Net Ticketing Agency) wholesale rates, plus passes airline commission to agent, plus agent adds their own markup and keeps 100 percent of it.
- via.com revenue mechanic: wholesale-to-NTA-price spread (markup invisible to agent), plus float on deposit pool.
- Scale: Via India revenue FY2024 INR 95.1 Cr (~IDR 175B). Combined Via+Mercury (after Ebix acquisition) USD 2.5B GMV across 500,000 agents and 18,000 corporates. Implied take rate on GMV: 0.44 percent.
- Network: 100,000+ partners across 10,000 Indian cities. Built since mid-2000s.
- Cross-sell beyond travel: PPOB, phone credit, BPJS, GoPay — tiket Agent Mode does not have this today.

### TBO Holidays (global B2B reference)

- B2B travel platform serving 71,000+ travel distributors across 100+ countries.
- Two revenue streams disclosed publicly:
  - B2B Rate Model: TBO buys supplier inventory at net rates, marks up, sells to agent at marked-up rate. Agent does not see the underlying net rate. TBO keeps the spread.
  - Commission Model: Supplier sets retail price, TBO takes commission, shares some with agent.
- Agent does not pay a per-transaction service fee. Agent keeps own markup added on top.
- Scale: TBO Tek revenue FY2024 approximately USD 200M (INR 1,650 Cr).

### Other reference points

- Expedia TAAP: tiered commission 5 to 13 percent on hotels, paid to the agent. Free to join. As of 2025 TAAP lets agents add a service charge up to 30 percent of booking value to their customer; Expedia takes NONE of that markup.
- Viator: flat 8 percent commission to agent on all bookings.
- Traveloka Affiliate: 5.6 to 8 percent commission, paid to affiliate, no service fee charged.
- Opsigo (Indonesian): 70 percent of conventional Indonesian travel agency market, IDR 1T+ monthly transaction value. Specific pricing not public; positioning suggests SaaS subscription plus per-agency setup.

### Pattern across all five

| Mechanic | via.com | TBO | TAAP | Viator | Opsigo (inferred) |
|---|---|---|---|---|---|
| Agent pays per-transaction service fee | No | No | No | No | No |
| Platform captures share of agent's markup | No | No | No | No | No |
| Platform shares supplier commission with agent | Yes (via airline pass-through) | Yes | Yes (5-13 percent) | Yes (8 percent) | Likely |
| Platform earns wholesale-to-B2B-rate spread | Yes (the primary stream) | Yes (primary) | Indirect | Indirect | Likely |
| Platform charges SaaS subscription | No | No | No | No | Likely yes |
| Platform holds agent deposit as float | Yes (IDR 1M min) | Optional | No | No | Likely |

**Industry verdict**: agents do not pay service fees or hand over markup. They GET paid (commission share) or GET cheaper rates (B2B rate). Platform makes money via wholesale margin, subscription, and float. This is the V2 model now reflected in the workbook.

## Long-run product roadmap derived from competitor benchmark (locked 2026-05-22)

Six features to plan for after H2 2026 R1-R6 land. Each is derived from a competitor pattern in the benchmark above; year tags are planning guides, not commitments. Used in kickoff deck v4 slide 16. Actual sequence depends on R1-R6 pilot signal.

| When | Feature | Why we'd build it | Competitor exemplar |
|---|---|---|---|
| R6 / 2027 Y1 | Open API for mid-Tier agents | Lets mid-Tier agents integrate Tiket inventory into their own booking flow. Unlocks scale beyond hand-onboarded Tier 2. Already in the H2 roadmap as R6. | TBO Holidays (71K distributors via API) |
| 2027 Y1 | Tiered commission structure | Agents earn 5-13 percent based on volume tier (e.g., Bronze / Silver / Gold). Bigger agents get a bigger share — retention incentive that scales with growth. | Expedia TAAP (5-13 percent tiered), Viator (8 percent flat) |
| 2027-28 | Sub-agent network | Tier 2 agents recruit downstream sub-agents. Each sub-agent settles through the parent agent's deposit. Force multiplier on acquisition. | via.com (100K partners across 10K Indian cities, built since mid-2000s) |
| 2028 Y2 | Insurance + ancillaries packaging at the cart | Bundle travel insurance, baggage, seat selection. Higher GBV per booking, higher commission share to agent. | Expedia, TBO standard |
| 2028 Y2 | Mobile-first agent app | Indonesian Tier 2 are field-mobile, WhatsApp-native. App with photo voucher + offline mode for areas with weak connectivity. Indonesian SMB pattern; no direct exemplar in the 5-competitor benchmark. | Indonesian SMB behaviour (inferred) |
| 2029 Y3 | Cross-sell beyond travel | Phone credit, PPOB utility bills, BPJS top-up, GoPay top-up. Agents become one-stop shops for their walk-in customers. Largest GBV unlock at scale. | via.com Indonesia (PPOB + BPJS + GoPay + phone credit + utility bills, already live) |

### How to use this roadmap

- Each feature has a competitor exemplar from the benchmark table above. If a future session questions "why build X", point to the competitor row.
- Year tags assume R1-R6 ship on plan. If R3 (Markup Engine) signal is weak in Oct 2026, the tiered commission feature (which sits on top of Markup Engine logic) shifts right.
- The mobile-first agent app is the one feature without a direct competitor exemplar — its priority is driven by Indonesian SMB behaviour (WhatsApp-native, field-mobile), not by industry benchmark. Hold to the year tag only if July discovery interviews confirm the demand.
- Cross-sell beyond travel (PPOB / BPJS / phone credit) is the largest long-tail GBV unlock per via.com Indonesia. But it pulls in non-travel payment infrastructure (PPOB switch integration), so it's deliberately last.

### What is NOT in this long-run roadmap

- Tier 1 segment features (Opsigo's domain — we don't compete there per locked plan).
- Multi-country expansion beyond Indonesia (out of H2 scope; not in V2 workbook either).
- Standalone platform / separate identity service (rejected per the architecture decision).
- Per-transaction service fees from agents (industry standard says no — share commission TO the agent instead).

## Plain-English quick reference

For future sessions or anyone reading the workbook output.

### cohort_tier (the behavioural label on B2C accounts)

A label invented for this analysis to make the agent-shaped continuum tangible. Five values:
- **all_b2c**: every B2C paid order in window. The denominator.
- **broad**: orders >= 20 AND name-to-order ratio >= 0.95. Wide net, catches some power users.
- **high_confidence**: broad rules AND 2+ distinct verticals. Excludes single-vertical power users.
- **very_high**: orders >= 50 AND name ratio >= 0.95. Strict on volume, loose on vertical mix.
- **extreme**: orders >= 100 AND name ratio >= 0.95. The most agent-like B2C accounts. Use as the operational target.

### name-to-order ratio

Distinct contact names divided by paid orders, per account. Ratio of 1.0 means every order has a different end-customer name. Informative ONLY at scale (orders >= 20). Median B2C account has 1.0 ratio at low N (different friends and family per booking is normal).

### PCTL_SQL

The percentile query (one of the three BigQuery queries in `scripts/extract_ota_impact_sizing.py`). For each cohort tier, returns the P50, P75, P95, P99 of orders, GBV, and Net Revenue per agent. Lives in raw data tab `2c_raw_data_percentiles`. Without this, the model would only see cohort averages, which hide the right-skewed distribution. The deck's IDR 256M per agent per year target sits just above the P99 of the extreme cohort — a finding only visible because PCTL_SQL exists.

### Cannibalization (how the model computes it)

Two-step formula:
1. Existing NR captured today = active agents × cohort NR per agent × ramp factor
2. Cannibalized NR = Existing NR × walk-away loss factor

The walk-away loss factor (Tab 4 lever, defaults Conservative 25 percent / Base 15 percent / Stretch 8 percent) is a haircut. It is not "agents who said no and disappeared." It is the revenue equivalent of agents who refused Agent Mode AND moved their existing bookings to a competitor. Simplification: rolls the acceptance rate, defection rate, and per-defector NR into one ratio expressed as a fraction of the active agents' existing NR.

Known modelling choice: ramp factor is applied to both new Agent Mode volume AND the existing B2C baseline. Alternative view (existing B2C continues at full rate regardless of Agent Mode transition) would increase Y1 cannibalization roughly 55 percent. Not modelled in V2; flag for V3 if Commercial wants it.

### Three revenue streams in V2

Replaces the non-industry-standard V1 streams (NR uplift as service fee, markup capture from agent).

1. **B2B rate negotiation lift** (positive): supplier-side margin tiket captures by negotiating better wholesale rates as a B2B aggregator. Invisible to the agent. Defaults Cons 5 / Base 15 / Stretch 30 percent on baseline NR per order.
2. **Supplier commission share to agent** (cost to tiket): the slice of supplier commission tiket gives to the agent as their incentive. Defaults Cons 20 / Base 40 / Stretch 60 percent of baseline NR per order.
3. **Monthly subscription fee per active agent** (positive): SaaS access layer, Opsigo-style. Defaults Cons 0 / Base IDR 250k / Stretch IDR 1M per month per active agent, multiplied by 12 and ramp.

Plus deposit float as context (not booked as revenue). Average deposit per active agent defaults Cons IDR 5M / Base IDR 15M / Stretch IDR 50M.

## Workbook architecture quick reference

### Data flow

```
Tab 2a/2b/2c raw_data (BigQuery output, read-only)
     │
     ▼
Tab 4 assumptions (yellow editable cells, 4 scenario columns including Override)
     │
     ▼
Tab 5 calc_engine (formula chain, 4 scenario columns)
     │
     ├──▶ Tab 6 scenarios (4 scenario blocks side by side, slide-ready output)
     │
     ├──▶ Tab 8 risks (references 2027 Base Net Incremental NR as anchor)
     │
     └──▶ Tab 7 sensitivity (Override column only, sandboxed, no feedback)
```

### Tab 7 sandbox rule (important and non-obvious)

Tab 7 sensitivity is **read-only downstream of Tab 4 Override**. Tab 7 does not feed back into Tab 5, Tab 6, or Tab 8.

- Editing yellow row or column headers inside a Tab 7 grid changes only that grid's green cells. Nothing outside Tab 7 reacts.
- Editing Tab 4 Override values updates BOTH Tab 6 Override block AND Tab 7 grids together, because both read from the same Tab 4 source.
- Editing Tab 4 Conservative / Base / Stretch values updates Tab 6's matching scenario block but does NOT touch Tab 7 (Tab 7 only references Override).

Design intent: sensitivity analysis is exploratory. You should be able to scan ranges without committing changes to the scenario output. If you want to commit a sensitivity finding to the scenario output, manually copy the row/column header values into Tab 4 Override.

### SUMIFS / COUNTIF pattern for accounts_in_tier

In the raw data tab (`2a_raw_data_long`), the `accounts_in_tier` column is replicated across the 7 vertical rows per cohort. To pull the single per-cohort value, the calc engine uses:

```
= SUMIFS(accounts_in_tier_column, cohort_tier_column, target_tier)
  / COUNTIF(cohort_tier_column, target_tier)
```

For "extreme" cohort: SUMIFS returns `7,228 × 7 = 50,596`, COUNTIF returns 7, division yields 7,228. Works in Excel, Google Sheets, and the `formulas` verification library. INDEX/MATCH and VLOOKUP both work in Excel/Sheets but failed in the verification library, so SUMIFS/COUNTIF was chosen for portability.

## Related memories

- [[reference-fact-order-contact-fields]] — schema reference for the four PII fields
- [[project-suspected-ota-segment-2026-q1]] — Round 1 detection finding summary
- [[feedback-orders-as-stable-anchor-vs-idr]] — reporting convention for IDR-volatile environments
- [[project-ota-competitor-benchmark-2026-q2]] — via.com / TBO mechanic confirmation, V2 workbook anchor
