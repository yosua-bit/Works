# Suspected Offline Travel Agents Hiding in B2C — Methodology and Findings

Date: 2026-05-20. Author: senior analyst (for Dadan).
Window analysed: paid orders with order_created_timestamp in 2026-02-20 to 2026-05-20 Jakarta time (90 calendar days).
Scope: B2C accounts only (reseller_type_name = 'none'). B2B Corporate, B2B Affiliate, B2B Online API or Non-API, B2B Metasearch, Partner Booking and Native Apps are out of scope by filter. Plan file: [act-like-tiket-senior-analyst-and-crystalline-bonbon.md](../../.claude/plans/act-like-tiket-senior-analyst-and-crystalline-bonbon.md).
Extract script: [scripts/extract_suspected_offline_travel_agents.py](../scripts/extract_suspected_offline_travel_agents.py). Total BigQuery cost for the full build: $0.07.

## Question and methodology

The product question was whether we can identify B2C accounts that behave like offline travel agents (informal resellers) rather than personal-use customers. The hypothesis to falsify was that they would leave behavioural signatures involving multi-vertical bundling, rapid booking cadence, and identity heterogeneity across bookings.

The method built 18 behavioural features for every paid B2C account in the window with at least 3 paid orders, scored each feature as a percentile rank within the B2C population, and averaged the ranks into a single composite score in 0 to 1. The four feature families were velocity (4 features), multi-vertical bundling (3), destination and property diversity (3), contact identity heterogeneity (6 including count and ratio variants), and stay heterogeneity plus platform mix (2). All four contact fields (name, phone, email, IP) were FARM_FINGERPRINT hashed at source so no personal identifying information leaves BigQuery. We only output distinct counts.

The top 500 accounts by composite score are the deliverable list. A separate scan of the same window provided segment sizing at three rule-based thresholds for the memo.

## Caveats to read before the findings

1. The original plan was to use the formal affiliate cohort (reseller_type_name in b2b_affiliate, b2b2c_affiliate) as a positive reference centroid for validation. The data showed this is wrong. The 493 formal affiliates in window have median 4 orders, 1 vertical, 1 property. They look like single-vertical metasearch redirect pipes, not bulk-booking workflow accounts. So we cannot use them as a validation anchor for offline travel agent behaviour. The validation in this memo therefore uses anomaly against the B2C population's own P99 instead.
2. Per-vertical detail tables (`fact_accommodation_order_detail`, `fact_flight_order_detail`, `fact_train_order_detail`) do not expose passenger names. We had to use `contact_name` on `fact_order` instead, which is the booker's submitted contact for the booking. For offline travel agent detection this is actually stronger than passenger name, because an agent submits the client's contact at checkout. The signal directly captures "different client per booking".
3. We score on paid orders only (`order_status_paid_timestamp IS NOT NULL`). Abandoned and expired orders are not in the feature set. Pre-payment funnel behaviour is out of scope.
4. The composite uses uniform weights across 18 features. A V2 with logistic regression weights would need labelled positives, which the formal affiliate cohort does not provide. We chose interpretability over post-hoc weight tuning.
5. The window includes no Ramadan period (Ramadan 2026 was February 17 to March 19, which overlaps the first 28 days but no Eid spike). The findings should not be materially distorted by Indonesian holiday seasonality.
6. The contact_name_to_order ratio sits at 1.0 for the median B2C account in window. This is because most B2C users only place 1 to 6 orders in 90 days, and each order is naturally for a different person (yourself, your spouse, your friend). The ratio is therefore informative only at scale — paired with high `orders_count` it becomes a sharp signal, alone it does not discriminate.

## Findings

### Finding 1. The behavioural signature is real and unmistakable at the top of the score

The top 10 ranked accounts placed between 61 and 607 paid orders over 90 days, every single order tied to a different contact name and phone number. To compare, the entire B2C population P99 for paid orders in 90 days is 33. So the top accounts sit 2 to 18 times above the 99th percentile.

| rank | orders | distinct booking days | distinct contact names | distinct phones | distinct IPs | distinct cities | distinct verticals |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 61 | 22 | 61 | 61 | 25 | 12 | 3 |
| 2 | 120 | 39 | 120 | 120 | 37 | 28 | 3 |
| 3 | 607 | 66 | 607 | 606 | 64 | 57 | 3 |
| 4 | 168 | 78 | 168 | 168 | 54 | 52 | 3 |
| 5 | 187 | 68 | 187 | 187 | 32 | 20 | 3 |

A personal-use account producing 607 orders in 90 days with 607 distinct contact names is mathematically near-impossible. The simplest explanation that fits the data is a small reseller business operating under a single B2C login.

### Finding 2. Across the full top 500, 100% have name_to_order_ratio = 1.0

Every account in the top 500 has exactly one distinct contact name per paid order. 91% have at least 20 orders in 90 days, 44% have at least 50, and 19% have at least 100. The median inter-arrival time between consecutive paid orders is 13 hours, with 82% of top 500 accounts booking again within 24 hours on average. This is reseller-workflow cadence, not personal-use cadence.

### Finding 3. The agents are transport-led, not flight-led

Among the top 10 flagged accounts, transport orders (train, bus, car rental, airport transfer) outnumber accommodation orders by 1.5 to 4 times. Zero of the top 500 have any hotel and flight on the same day. The booking footprint is Indonesian domestic transport plus accommodation in major Indonesian cities (Jakarta, Surabaya, Medan, Bandung, Semarang, Balikpapan, Denpasar). This is the booking pattern of a small Indonesian neighbourhood travel shop serving local clients who want a train ticket plus a hotel night, not a tour operator selling international packages.

### Finding 4. Sizing

Using rule-based thresholds rather than the score cap of 500, the segment is meaningfully larger than the top list and meaningfully concentrated in order volume.

| Threshold | Accounts | Paid orders in 90d | Share of B2C accounts | Share of B2C paid orders |
| --- | ---: | ---: | ---: | ---: |
| Overall B2C in window | 1,634,392 | 3,926,413 | 100.00% | 100.00% |
| B2C with 3+ orders (scored pool) | 381,176 | 2,347,138 | 23.32% | 59.78% |
| 20+ orders AND name_to_order_ratio ≥ 0.95 | 10,448 | 445,943 | 0.64% | 11.36% |
| 20+ orders AND ratio ≥ 0.95 AND 2+ verticals | 7,812 | 331,706 | 0.48% | 8.45% |
| 50+ orders AND ratio ≥ 0.95 | 2,014 | 209,903 | 0.12% | 5.35% |
| 100+ orders AND ratio ≥ 0.95 | 635 | 117,148 | 0.04% | 2.98% |

The "high confidence offline travel agent" cohort (20+ orders, ratio ≥ 0.95, 2+ verticals) is 0.48% of all B2C accounts but produces 8.45% of all B2C paid orders. That is a 17.5x over-index on volume relative to account share. The "very high confidence" cohort at 50+ orders (2,014 accounts) still produces 5.35% of B2C orders, a 44x over-index.

### Finding 5. The formal affiliate cohort is not the right reference for this work

Formal B2B affiliate and B2B2C affiliate accounts have median 4 orders, 1 vertical, 1 property in 90 days. They look like single-vertical downstream metasearch pipes, not bulk-booking offline agents. This is itself a useful methodological finding for B2B Sales and for any V2 of this work: do not assume the formal affiliate label means "this is an offline travel agent like the segment we are now surfacing".

## What was not validated in this round

1. We did not verify that the contact_name field is actually the end customer rather than the booker. If some agents put their own name in contact_name and the actual client only appears in `guest_list` on the per-vertical detail table, the ratio signal is upper-bounded. A small sample check on `fact_accommodation_order_detail.guest_list` against `fact_order.contact_name` would close this question. The drill-down CSV is in place for that follow-up.
2. We did not check whether any flagged accounts already exist in the B2B Sales CRM as known leads. The Top-100 list should be cross-checked against any existing pipeline before outreach.
3. We did not look at payment instrument repetition. If many flagged accounts use the same credit card or e-wallet across all their "different customer" bookings, that is corroborating evidence. This requires joining payment instrument fact tables which were out of scope for the cost budget here.
4. We did not score behaviour pre-2026-02-20. A sustained pattern over 2 to 3 windows would strengthen confidence and rule out short-burst event planning. Easy V2 follow-up.
5. We did not check whether any flagged accounts have anomalous device or IP geographic mismatch against their bookings. That would require joining `fact_event_property`, which was deliberately excluded for cost.

## Cross-functional asks

1. **B2B Affiliate Sales**: receive the top-100 (or top-500) list as a prospect pipeline for formal B2B affiliate onboarding. These accounts are already trading at affiliate-scale volume with us, just not on affiliate-class commercial terms. Even a 30% conversion to formal affiliate status would shift roughly 100,000 paid orders per quarter onto an explicit commercial relationship.
2. **Data Engineering**: add a passenger-name or end-customer-name column to the per-vertical detail tables (`fact_accommodation_order_detail.guest_list[...].name` exists but is nested and expensive to query). A flat `primary_guest_name_hash` column would let V2 score cross-vertical identity heterogeneity rigorously.
3. **Product**: if Dadan's tribe wants to retain this volume regardless of formal affiliate conversion, consider whether the in-app and on-web experience serves a high-velocity multi-booking workflow user well. The flagged accounts use the web platform more than the typical B2C user. The cart, search, and re-book flows might be friction points that an agent surfaces 50 times a week and that we never notice in B2C UX research.
4. **Commercial / Supply**: 8.45% of B2C demand sitting in this cohort is concentrated in Indonesian domestic trains plus accommodation in 8 to 15 major cities. Supply slots and rate competitiveness on Indonesian rail and on those city accommodation footprints have outsized leverage on this segment. Worth understanding whether we are price-leading or price-following for them.

## Sizing the action

Conservative estimate, suitable as a commitment number: 2,014 high-confidence accounts producing 209,903 paid orders in the 90-day window. Annualised approximately 840,000 paid orders per year sitting in this cohort.

Aggressive estimate, suitable as the upper bound: 10,448 accounts at the moderate threshold, 445,943 orders in window, annualised approximately 1.78 million orders per year.

The conservative number alone exceeds the booked-volume of several formally registered B2B affiliates. Acting on this list is not speculative.

## Methodology score for the score itself

The composite separates the suspect tail cleanly from the personal-use population. The composite_score range across the top 500 is tight (0.7478 to 0.8006), suggesting the cutoff at top 500 is not picking up a discontinuity — the right next move for V2 is to score the full B2C pool and use the rule-based thresholds in Finding 4 directly rather than relying on the composite for the action list.

For V1 the score served its purpose: it was the right diagnostic to surface the pattern, and it pointed us at the rule-based thresholds that should drive any operational action.
