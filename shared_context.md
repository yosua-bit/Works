# Personal BI - Shared Context

A self-hosted Apache Superset stack for personal/PM use, querying company BigQuery via the user's Google ADC. Built 2026-05-13.

To resume work in a new session: ask Claude to read this file first.

---

## Stack

- **Apache Superset 4.1.1** — http://localhost:8088 (admin / admin)
- **Redis 7** — query result cache (24h TTL)
- **SQLite** — Superset's own metadata DB (mounted as `superset_home` volume)
- **No Postgres** — dropped, since data lives in BigQuery; SQLite is enough for personal use

Custom image: `personal-bi-superset:latest` baked from `apache/superset:4.1.1` plus pinned `numpy==1.23.5`, `sqlalchemy-bigquery`, `google-cloud-bigquery`.

## Files

| Path | Purpose |
|---|---|
| `docker-compose.yml` | Two services: superset + redis. Mounts `~/.config/gcloud:/app/gcp:ro` for ADC. |
| `Dockerfile` | Extends apache/superset with BQ driver + pinned numpy. |
| `superset_config.py` | Cache config, row limits, **DB_CONNECTION_MUTATOR** injecting BQ `maximum_bytes_billed` cap. |
| `docker-init.sh` | Container entrypoint: runs `superset db upgrade`, creates admin, then `run-server.sh`. |
| `.env` | `SUPERSET_SECRET_KEY` + `GOOGLE_CLOUD_PROJECT=datamart-tiket`. Gitignored. |
| `scripts/seed_*.py` | Idempotent build scripts for each dashboard. Run via `docker exec`. |

## BigQuery auth & cost setup

- **Auth: user ADC** (Application Default Credentials), NOT a service account. Stored at `~/.config/gcloud/application_default_credentials.json`, mounted read-only into the container at `/app/gcp/`.
- Re-auth if creds expire: `gcloud auth application-default login` (consent to `cloud-platform` scope).
- **Quota / billing project**: `datamart-tiket`. User has `bigquery.jobs.create` here but lacks `serviceusage.services.use` (so `set-quota-project` fails — that's OK, jobs still run).
- User has **no project-level metadata permissions** — can't list datasets via `INFORMATION_SCHEMA.SCHEMATA` or auto-discover tables in Superset's schema dropdown. Must type schema/table names manually or query with full path `project.dataset.table`.

### Cost cap (critical)

`superset_config.py` sets `BIGQUERY_MAX_BYTES_BILLED = 500_000_000_000` (500 GB; raised from 150 GB in May 2026 to accommodate the `fact_event_property`-backed funnel CVR chart). Implemented via `DB_CONNECTION_MUTATOR` which constructs a `bigquery.Client(default_query_job_config=QueryJobConfig(maximum_bytes_billed=N, use_query_cache=True))` and injects it as `connect_args['client']`. This is the **only correct injection point** — Superset's UI Engine Parameters field doesn't work (`connect()` rejects both `maximum_bytes_billed` and `default_query_job_config` as direct kwargs).

To verify the cap is live:
```bash
docker exec personal-bi-superset python -c "
from superset.app import create_app
app = create_app()
with app.app_context():
    from superset import db
    from superset.models.core import Database
    d = db.session.query(Database).filter_by(database_name='BigQuery - datamart-tiket').one()
    with d.get_sqla_engine() as engine:
        with engine.connect() as conn:
            cfg = conn.connection._client._default_query_job_config
            print('maximum_bytes_billed =', cfg.maximum_bytes_billed)
"
```

To change the cap: edit `BIGQUERY_MAX_BYTES_BILLED` in `superset_config.py` and `docker compose restart superset`.

## Operating commands

```bash
# Start / stop
docker compose up -d
docker compose down

# Rebuild image (after Dockerfile changes)
docker compose up -d --build

# Restart only Superset (after superset_config.py changes)
docker compose restart superset

# Logs
docker logs personal-bi-superset --tail 50

# Run an admin task in the Superset app context
docker exec personal-bi-superset python -c "
from superset.app import create_app
app = create_app()
with app.app_context():
    from superset import db
    # ... your code
"

# Wait until healthy
curl -s http://localhost:8088/health
```

## Multi-device setup

Repo lives at **`herdiansyah91/personal-bi`** (private GitHub). Code syncs via `git pull` / `git push`; the Superset metadata DB does **not** — it's a per-device Docker volume (`superset_home`) holding all dashboards, charts, datasets, connections, and users.

### Setting up a new device

1. Install: `brew install git gh`, `brew install --cask docker google-cloud-sdk`, `gh auth login` (HTTPS).
2. Clone: `gh repo clone herdiansyah91/personal-bi && cd personal-bi`.
3. `cp .env.example .env`, then populate `SUPERSET_SECRET_KEY` (`openssl rand -base64 42`) and `GOOGLE_CLOUD_PROJECT=datamart-tiket`.
4. `gcloud auth application-default login && gcloud config set project datamart-tiket`.
5. `docker compose up -d --build`.

### Syncing dashboards across devices

Two paths:

- **Re-run seed scripts** (preferred going forward) — `docker cp scripts/seed_*.py personal-bi-superset:/tmp/ && docker exec personal-bi-superset python /tmp/seed_*.py`. Requires the `BigQuery - datamart-tiket` connection to already exist in Superset UI.
- **One-shot metadata DB transfer** (preserves UI edits):
  ```bash
  # source device
  docker cp personal-bi-superset:/app/superset_home/superset.db /tmp/superset.db
  # transfer file (AirDrop, scp, etc.)
  # target device
  docker compose stop superset
  docker cp /path/to/superset.db personal-bi-superset:/app/superset_home/superset.db
  docker exec -u root personal-bi-superset chown -R superset:superset /app/superset_home
  docker compose down && docker compose up -d   # NOT just `start` if .env changed
  ```
  **Both devices must share the same `SUPERSET_SECRET_KEY`** — encrypted BQ connection passwords in the DB are tied to it. Mismatch → `ValueError: Invalid decryption key` on startup. After `docker cp`-ing the DB in, **chown to `superset:superset`** or you'll get `attempt to write a readonly database`.

## Connections

One database connection registered in Superset:

- **`BigQuery - datamart-tiket`** — SQLAlchemy URI `bigquery://datamart-tiket`
  - Billing project: datamart-tiket
  - Reads data cross-project (e.g., `prod-datarangers.*`) — no second connection needed
  - DML disabled (read-only by default)

Cross-project tables that have been queried: `prod-datarangers.data_mart.*`, `prod-datarangers.data_warehouse.*`.

## Built dashboards

| Slug | Title | Source | Window | Est. cost/refresh |
|---|---|---|---|---|
| `smoke-test-shakespeare` | Smoke Test - Shakespeare | `bigquery-public-data.samples.shakespeare` | n/a | <$0.01 |
| `accommodation-destination` | Accommodation Orders - Destination Breakdown | `prod-datarangers.data_mart.accommodation_order_summary_daily` (51 GB, partitioned `payment_jakarta_date`) | 540 days | ~$0.30 first load |
| `accommodation-availability-leo` | Accommodation Availability (LEO 5A) | `prod-datarangers.data_mart.accommodation_leo_5a_daily` (**13.3 TB**, partitioned `request_date`) + `data_warehouse.dim_accommodation_property` | **7 days hardcoded** | ~$3-4 first load |
| `failed-checkin-scorecard` | Failed Check-In Scorecard | Same two datasets as Diagnostics (shared). 9 charts: **6 KPI tables** (Failure Rate, Total Bookings, Cases, Distinct Properties, Failure Rate by Tier, **Failure Rate by Supplier Group = Native (tiket) vs 3rd-party** — each with current-window value + Δ% vs prior window, color-coded green↓/red↑), Cases Prior Period card; plus 90d-fixed daily failure-rate trend (`rich_tooltip=False` to avoid the misleading sum-of-rates Total) + 90d-fixed daily cases-by-root-cause stacked bar (excluded from the Time-period filter scope — they're always-90d recency context). **Native Time-period filter** (default: this month) drives the KPI tiles. **Comparison mode** toggled via `?cmp=` URL param (default `Previous month` = MoM-shift; alt `Previous period` = immediately preceding equal-length window) — clickable links in the dashboard markdown. | KPI tiles: any window. Trend + bar: fixed 90d. | ~$0.03 first load (rate ~1.7 GB after May 2026 join-source fix; case ~0.5 GB) |
| `failed-checkin-diagnostics` | Failed Check-In Diagnostics | Same two datasets. 11 explore-by-dimension charts: root cause Pareto, action taken donut, **Failure Rate by Supplier** (rate dataset; replaces the old absolute-count supplier breakdown — May 2026), **Failure Rate: Native vs 3rd-party** (rate dataset; 2-bar group-by-supplier_group companion view), property type × customer type, case timing vs check-in, days-to-check-in histogram, top PP offenders, top non-PP offenders, top commercial areas, root cause tagging completeness. | Default this month (Time period filter); 7 dimension filters (supplier, tier, area, root cause, customer type, timing) — supplier/tier/area/customer-type now target BOTH datasets so they apply to the new rate charts too. | Shared with Scorecard |
| `monthly-transacting-users` | Monthly Transacting Users — Accommodation | `prod-datarangers.data_warehouse_summary_member.{summary_monthly_transacting_user,_per_order_type,_per_channel}` + `summary_monthly_active_user_per_utm`. Pre-aggregated mart (10 tables, <1 MB each). 12 charts: 7 KPI tiles (Total/Accom MTU, growth ratio, 4 component tiles with MoM-cadence caveat), Accom trend (13mo), Total stacked trend, channel level_1→level_4 treemap, top-20 channels bar (colored by accom-specific vs cross-vertical), top-20 UTM sources. `month_status` filter defaults to 'Complete' to exclude in-progress current month. | Default last 13 complete months (KPI tiles: latest complete month) | <$0.01 first load (mart pre-aggregated) |
| `accommodation-cohort` | Accommodation Cohort Analysis — 90d & 365d Rolling Windows | `prod-datarangers.data_mart.accommodation_user_summary_daily` (9.5 GB, partitioned `payment_jakarta_date`, clustered on `account_id`). Computes 24 month-end snapshots × 2 windows (90/365) × full accommodation user history. 12 charts: 4 KPI tiles per window (Active, Retention rate, Resurrected, Churn rate), stacked components trend per window, retention rate comparison line, side-by-side comparison table for last 6 months. Identity verified: `active = new + retained + resurrected`. | 24 month-end snapshots; rolling 90d & 365d cohort windows | ~430 MB first load (~$0.003), free on cache hit |
| `funnel-search-to-purchase` | Search → Purchase CVR (visitor-level, 1-day window) | Two datasets: (1) `funnel_search_to_purchase_daily` — Jinja-templated virtual dataset on `prod-datarangers.data_warehouse.fact_event_property` (42.9 TB, partitioned `event_date` with `require_partition_filter=True`, clustered on `data_source_name, event_category_name, vertical_name, apps_screen_name`). Pre-aggregates to daily grain × 10 breakdown dims (`utm_source_name`/`medium`/`campaign`, `vertical_name`, `platform_name`, `device_os_name`, `user_country_name`/`region`, `search_type_name`, `data_source_name`). Saved metric `cvr_search_to_purchase = SAFE_DIVIDE(SUM(purchasers), SUM(searchers))` — volume-weighted exact CVR (NOT avg-of-daily). Attribution: search-event-side dims; purchase must occur within 1 day of search. Filters `data_source_name IN ('amplitude','mixpanel')` and `vertical_name IN ('hotel','nha')`. UTM convention: `COALESCE(utm_source_name, 'none')`. (2) `funnel_dim_values_recent` — non-templated lookup dataset, last 7d distinct dim values, **populates the native filter dropdowns** (Jinja-templated dataset can't be queried for distinct values without time-range context). Dashboard has 1 chart + 11 native filters (10 dim filters with `targets=[lookup_ds, main_ds]`, plus Time-range filter, default Last 30 days). | User-selectable via Time-range picker; recommended ≤30d daily / ≤60d weekly to stay under cap. | Main: 7d ~50 GB ($0.31), 30d ~197 GB ($1.23), ~60d hits 500 GB cap. Lookup: ~23 GB ($0.15). 24h Redis cache on both. |
| `funnel-leadtime` | Search → PDP → Purchase CVR by Lead Time (May 2026) | Two Jinja-templated datasets: (1) `funnel_leadtime_daily` (event-side, `fact_event_property`) — per (event_date, lead_time_bucket, utm_source, vertical, platform): searchers, pdp_viewers, purchasers. **Lead-time bucket computed by parsing the `lead_time` STRING field** (format `"N days, H hours"` or `"H hours"`, hours can be negative). Bucket = calendar diff between reconstructed check-in date and event date, with 'Now' = calendar_diff=-1 AND event_hour∈[0,2]. 10 buckets: Now, Same Day, +1..+7, >+7. **Search event** = `searchloaded` on `hotelsearchresult`/`nhasearchresult`. **PDP** = `pageloaded` on `hoteldetail`/`nhadetail` (lt 100%). **Purchase** = `purchase` (lt empty — attribute via search visitor). Default 1-day attribution + purchase-time bucket for converters / search-time for non-converters (Option B; matches funnel-search-to-purchase convention). (2) `orders_leadtime_daily` (order-side, `accommodation_order_summary_daily`) — per (payment_date, bucket, destination, property_type, pp_flag, customer_type, platform): orders, room_nights, gbv. Bucket = `checkin_date - payment_jakarta_date`. No 'Now' on order side (no event hour). 4 charts: CVR funnel by bucket, volume by stage, room-nights × bucket, top destinations × bucket. Default window: Feb 1–Apr 30, 2026. | Default Feb–Apr 2026; recommended ≤90d to stay under cap. | Event funnel: 89d ~440 GB ($2.77). Orders: 89d ~0.3 GB. Lookups: ~14 GB + 0.05 GB. 24h Redis cache. |

All dashboards use Redis-cached results. Default TTL is 24h (from `DATA_CACHE_CONFIG`). The two failed-checkin datasets (`accommodation_failed_checkin_with_checkin_date`, `accommodation_failed_checkin_daily_rate`) override to **30 days** since that dashboard is read monthly — force-refresh via the dashboard kebab menu → "Refresh dashboard" (or `?force=true` URL param) when you want fresh data.

## How to add a new dashboard

Pattern: idempotent Python script that creates dataset + charts + dashboard inside the Superset app context. See `scripts/seed_accommodation_dashboard.py` or `scripts/seed_availability_dashboard.py` as templates.

Workflow:
1. **Inspect schema first** (free `tables.get` API call):
   ```bash
   docker exec personal-bi-superset python -c "
   from google.cloud import bigquery
   c = bigquery.Client(project='datamart-tiket')
   t = c.get_table('prod-datarangers.dataset.table')
   print('size_gb:', t.num_bytes/1e9, 'partitioning:', t.time_partitioning)
   for f in t.schema: print(' ', f.name, f.field_type)
   "
   ```
2. **Dry-run cost estimate** before building — wrap the planned dataset SQL in `QueryJobConfig(dry_run=True)` and check `job.total_bytes_processed`. BQ on-demand pricing is $6.25/TB.
3. Build script: virtual `SqlaTable` (with `sql=` for the underlying query), `TableColumn`s, `SqlMetric`s, `Slice`s, `Dashboard` with `position_json` and `json_metadata`.
4. Copy and run: `docker cp scripts/foo.py personal-bi-superset:/tmp/ && docker exec personal-bi-superset python /tmp/foo.py`

## Raw data extracts (CSV pulls for external analysis)

When the user wants the raw rows behind a dashboard (Excel/Sheets/notebook), run a one-shot extract script that mirrors the dashboard's virtual-dataset SQL (simplified: drop the Jinja period-comparison machinery, hardcode the window).

Pattern:
1. **Map dashboard → upstream tables** by grepping the seed script for `FROM ` and `JOIN ` clauses. Never invent column names.
2. **Dry-run first** with `QueryJobConfig(dry_run=True)` and quote GB scan + dollar cost ($6.25/TB) before executing.
3. **Stream rows to CSV via `csv.writer`** — do NOT use `client.query(sql).to_dataframe()`: the `personal-bi-superset` container is missing `db_dtypes` and the call fails. Use:
   ```python
   rows = client.query(sql).result()
   schema = [f.name for f in rows.schema]
   with open(out_path, "w", newline="") as f:
       w = csv.writer(f); w.writerow(schema)
       for r in rows: w.writerow([r[c] for c in schema])
   ```
4. **Copy CSVs out of the container** to host `/tmp/` after generation: `docker cp personal-bi-superset:/tmp/X.csv /tmp/`.
5. Save the extract script as `scripts/extract_<dashboard>.py` (idempotent, parameterized window via constants at top).

Existing extracts:
- `scripts/extract_failed_checkin_diagnostics.py` → produces `failed_checkin_cases_jan_may_2026.csv` (case-grain) + `failed_checkin_daily_rate_jan_may_2026.csv` (daily × dim aggregate). Sources: `accommodation_failed_check_in_case`, `fact_accommodation_itinerary` (tiket-native only), `fact_accommodation_order_detail`, `accommodation_order_summary_daily`. Verified Jan-May 2026 pull: 0.91 GB / $0.006, 9.5k cases + 83.7k daily-rate rows.

## Known gotchas

- **`fact_event_property` hotel-event columns: schema lies (May 2026)**. Many natively-named columns are 0% populated for hotel/nha events even though the schema declares them. Confirmed empty: `check_in_date`, `check_out_date`, `destination_name`, `destination_country_name`, `destination_city_name`, `city_name`, `total_night_quantity`, `selected_night_quantity`, `hotel_room_quantity`, `hotel_id`, `selected_hotel_id`, `event_property_hotel_id`, `hotel_lead_datetime`. Their `event_property_*` and `user_property_*` variants are also ~0% populated. **For check-in date**: parse the `lead_time` STRING field (`"N days, H hours"` / `"H hours"`; hours can be negative for post-checkin), add to `visit_datetime` to reconstruct. **For destination / room-nights**: join `accommodation_order_summary_daily` (purchase side only — not available at search/PDP time).
- **Hotel funnel event identification on `fact_event_property`**: Search = `event_category_name='searchloaded'` AND `apps_screen_name IN ('hotelsearchresult','nhasearchresult')`. PDP = `event_category_name='pageloaded'` AND `apps_screen_name IN ('hoteldetail','nhadetail')` (lt 100%). Purchase = `event_category_name='purchase'` (lt empty — attribute via search visitor in attribution window).
- **Funnel-by-lead-time attribution convention (Option B, May 2026)**: 1-day window from search; converter rows bucketed by lead-time at purchase event time, non-converter rows by lead-time at search event time. Max ±1 bucket shift per converter under 1-day window. Wider windows (e.g. 7d) inflate mid-lead CVR by capturing delayed conversions. Matches the `funnel-search-to-purchase` dataset's 1d convention. See `seed_funnel_leadtime_dashboard.py`.
- **Superset UI Engine Parameters JSON editor**: typing `}` crashes with `e.match is not a function`. Workaround: paste the whole JSON in one Cmd+V, or skip the field and patch via Python (`Database.extra`). For BQ specifically, prefer `DB_CONNECTION_MUTATOR` — it's the only thing that works for `maximum_bytes_billed`.
- **BigQuery connection form**: the default UI requires service-account JSON upload. Click the bottom link "Connect this database with a SQLAlchemy URI string instead?" to use the URI form (works with ADC).
- **Schema dropdown empty in SQL Lab**: user lacks `bigquery.datasets.list`. Type schema name manually or query with full path `\`project.dataset.table\``.
- **Cross-project test connection fails**: a 2nd database for a project where user lacks `bigquery.jobs.create` will fail Test Connection (e.g., `prod-datarangers`). Query those tables cross-project from the `datamart-tiket` connection instead.
- **`time_compare` in trend charts**: format is `"1 year ago"` (with "ago"); some Superset versions also accept `"1 year"`.
- **JSON editor bug applies to Engine Params, NOT to chart configs** — those use different controls.
- **Dashboard split rationale (Scorecard vs Diagnostics)**: previously a single `failed-checkin-insights` dashboard mixed KPI tiles with filter-responsive diagnostic charts. Split into two dashboards in May 2026. Both seeded from the same script (`seed_failed_checkin_dashboard.py`) sharing the same two virtual datasets.
  - **Scorecard window-flex (May 2026)**: Both datasets are Jinja-templated to compute curr/prior bounds from `from_dttm`/`to_dttm` (native Time-period filter) and `url_param('cmp')` (comparison mode). Every row gets a `period ∈ {'curr', 'prior', NULL}` label, plus a sentinel `report_date = curr_start` column. The Scorecard filter explicitly targets `report_date` (`curr_start = from_dttm`, so the auto-WHERE `report_date >= from_dttm AND < to_dttm` always matches and prior rows survive). KPI tiles slice on `period` for the comparison. Note `curr_end` inside the bounds CTE is `to_dttm - 1 day` since Superset's auto-WHERE treats `to_dttm` as exclusive. Diagnostics still uses `main_dttm_col = case_created_date` (unchanged) — the `period` column is just an extra column its charts ignore.
- **Joining cases to itinerary**: for `accommodation_failed_check_in_case`, `order_id` and `itinerary_id` give identical match rates (78.7%). Use `order_id` (simpler grain, matches CS/customer mental model). Multi-itinerary orders are 0.75% and only 1 order in the entire history has multiple distinct check-in dates — so no fan-out worry.
- **`fact_accommodation_itinerary` is TIKET-NATIVE ONLY** (verified May 2026): 100% match rate for tiket supplier, **0% for agoda / expedia_rapid / travelgate / bcom / hotelbeds / pkfare / webbeds**. Any rate/ratio calculation joining cases to this fact silently drops all 3rd-party cases → undercounts failure rate. Use `fact_accommodation_order_detail` instead (100% match for all suppliers; partitioned on `order_created_timestamp`; ~5 GB scan with column projection). The rate dataset (`accommodation_failed_checkin_daily_rate`) was originally on the itinerary fact and was fixed in May 2026 — historical "Failure Rate" tile values increased by ~10-20% after the fix.
- **"This month" default time range in native filters**: use the literal `DATETRUNC(DATETIME("today"), month) : DATETIME("today")` — Superset evaluates the DATETRUNC/DATEADD expression at query time. Same pattern works for prior month with `DATETRUNC(DATEADD(DATETIME("today"), -1, month), month) : DATETRUNC(DATETIME("today"), month)`.
- **Native time filter overrides chart-level `time_range`**: by default a `filter_time` native filter applies to all charts (replacing each chart's own `time_range`). To preserve a chart's locked window (e.g., "always 90d", "always prior month"), populate `scope.excluded` with that chart's slice_id. Build native_filters AFTER chart creation so slice_ids are available.
- **Failed check-in case_created_date is CS workflow time, not failure event time**: ~70% of cases have `case_created_date >= check_in_date`. This is mostly CS logging lag (CS opens the ticket days after the actual incident), not customer behavior. Don't read sub-day buckets as customer-side timing; for "actual failure event time" use `check_in_date` from the booking instead.
- **`accommodation_failed_check_in_case.case_created_date` is +7 days off (upstream ETL bug, confirmed by BI lead May 2026)**: the stored `case_created_date` is 7 days *later* than the true CS case creation date. Workaround until BI fixes the mart: apply `DATE_SUB(fc.case_created_date, INTERVAL 7 DAY)` everywhere — in SELECT, WHERE date-window filter, and DATE_DIFF lag calculations. Practical impact on past analyses:
  - The "78% of late-submitted cases cluster at 4–7 days lag" finding is **the bug, not a CS workflow cadence**. After correction, most of that cluster sits at ~0–1 days (same-day logging).
  - Any "submitted after check-in" count is **inflated** before the fix. The list shrinks meaningfully after applying -7d.
  - Any time-window filter (e.g. "May 2026 cases") shifts: real May 2026 maps to stored `case_created_date` between May 8 and June 7.
  - Re-validate any earlier finding on this table that depended on absolute `case_created_date` or on `case_created_date - check_in_date` lag.
- **Cases ↔ orders dimension mapping for rate calcs**:
  - `customer_type`: cases has 2 values (B2C, B2B). Orders has 4 (B2C, B2B Online API, B2B Online Non-API, B2B Corporate). Roll up `customer_type_name LIKE 'B2B%'` → 'B2B' on the orders side.
  - `property_tier`: cases has 3 string values. Orders has `preferred_partner_status_flag` (BOOL) + `preferred_partner_tier_number` (STRING). Mapping: `pp_flag=True AND tier='1'` → `'preferred partner'`; `pp_flag=True AND tier='2'` → `'preferred partner plus'`; else → `'Non Preferred Partner'`. ~95% match on dominant pattern when verified via property_hash_id join.
  - `commercial_area_name`, `property_type_name`: same column names, same value sets — no mapping needed.
- **Dual-dataset filters**: when a dashboard has 2 virtual datasets (e.g., FCI + rate), native filters that should apply to both need to list both datasets in `targets`. Filters that only exist on one dataset (e.g., `cs_root_cause_name` only in cases dataset) should keep `targets` to that dataset only — they'll silently no-op on charts using the other dataset, which is expected.
- **PP failure rate finding**: per-booking failure rate at Preferred Partners is HIGHER than Non-Preferred — counter to brand promise. Post-May-2026 join-source fix, the gap is **~25-30% on recent month-scale windows, up to ~70% on longer lookbacks** (the original "25-70%" claim came from buggy data that undercounted 3rd-party Non-PP cases — fix surfaced more Non-PP failures, narrowing the recent-window gap). The 24mo selection bias inflates the gap somewhat (Non-PP cases drop out at 31% vs PP at 16%), but PP-worse still holds in every recency window including this-month. Action implication: PP onboarding criteria don't actually predict fulfillment quality; treat the Top PP Offenders table as load-bearing.
- **Baseline failure rate ~0.20%** (~1 per 500 bookings) per the corrected rate dataset; investigation trigger ~0.30% (1.5×). Native (tiket) and 3rd-party aggregate to roughly the same baseline (~0.2% each); per-supplier spread is wide — see Diagnostics' Failure Rate by Supplier for the ranking. Prior figures cited ~0.13% were ~40% too low (3rd-party undercount).
- **`rich_tooltip` on rate-metric charts is misleading**: Superset 4.1.1's rich tooltip adds a "Total" row + share% column that arithmetically SUM the series values. Fine for stacked counts; wrong for rates (sum of two rates ≠ overall rate, which is volume-weighted). For line charts on rates, set `rich_tooltip: False` so only the hovered series shows. Superset 5.x exposes finer `showTooltipTotal`/`showTooltipPercentage` flags — 4.1.1 doesn't, so it's all-or-nothing.
- **`% Cases on Tier X` is NOT a quality metric** — it's just tier's natural booking share. To compare quality across tiers, always use per-booking rate (failed_details / total_details), not case share. (See PP analysis above for why.)
- **Jinja-templated virtual datasets break native filter dropdowns**: if a dataset's SQL uses `{{ from_dttm }}` / `{{ to_dttm }}`, Superset's filter-value-population query runs WITHOUT a time-range context → the Jinja renders to invalid SQL → the dropdown is silently empty. Pattern fix (used by `funnel-search-to-purchase`): create a companion non-templated lookup dataset that does a fixed-window distinct scan, and configure each native filter with `targets=[{lookup_ds, col}, {main_ds, col}]` — first target populates the dropdown, second target applies the filter to the chart.

## Event analytics: `fact_event_property` reference

The behemoth event table (`prod-datarangers.data_warehouse.fact_event_property`, 42.9 TB, `require_partition_filter=True`, clustered on `data_source_name, event_category_name, vertical_name, apps_screen_name`) is the source of truth for all session/event-level analysis. Findings from May 2026 hotel funnel work — always re-check if questioning these in future sessions.

### Cluster pruning that works

For hotel work, this filter combo prunes 42.9 TB → roughly **3 GB/day** scanned:
```sql
WHERE event_date BETWEEN ... AND ...                  -- partition (required)
  AND data_source_name IN ('amplitude', 'mixpanel')   -- cluster key
  AND LOWER(vertical_name) IN ('hotel', 'nha')        -- cluster key
```
Add `AND LOWER(event_category_name) IN (...)` (cluster key) to prune further.

### Event taxonomy

The **funnel ladder lives in `event_category_name`**, not in screen names:

| event_category_name | What it is | Typical share (hotel, 1 day) |
|---|---|---:|
| `searchloaded` | Search results page loaded | ~6% |
| `pageloaded` | PDP (hotel detail) page loaded | ~7% |
| `chooseproduct` | Product impression (fires per listing seen) — NOT a true funnel step, ~7-8× pageloaded | ~37% |
| `viewusp` | USP / value-prop view | ~6% |
| `viewphoto` | Photo gallery interaction | ~3% |
| `chooseroom` | Room selected (independent event, not strictly downstream of selectroom) | ~2% |
| `selectdate` | Date picker interaction | ~2% |
| `purchase` | Transaction complete | varies |
| `paymentprocessing` | Mid-payment | varies |

`apps_screen_name` / `web_page_title_name` (identical for hotel) carry **screen-level** info:

| apps_screen_name | Meaning |
|---|---|
| `hoteldetail` | **Hotel PDP** ← this is the PDP identifier |
| `hotelsearchresult` | SRP (Search Results Page) |
| `hotelsearchform` | Search form |
| `hotelroomlist` | Room list on PDP |
| `home` | Tiket homepage |
| `hotelmainpage` | Likely the hotel landing page (verify before using) |
| `productdetailpage`, `searchresultpage`, `promosuggestionpage`, `paymentlanding` | Cross-vertical or auxiliary |

### Attribution data quality

- **`utm_source_name` is ~81% NULL for hotel events.** Use `COALESCE(utm_source_name, 'none')` — see [[feedback-utm-none-convention]]. The 19% non-NULL breaks down roughly: ~64% TikTok (`tiktok-hotel`, `tiktok`, `aff-tiktok`), ~22% Google (`google-hotel`, `google`), ~5% CRM (`braze`, `email`, `pushnotification`), ~3% sharing nudges, ~2% affiliates (`blibli-affiliate-hotel`, `shopback_*`, `akulaku*`), the rest is app-internal / partner brands / app-store / emerging (`chatgpt.com`, `perplexity`).
- **Variants worth rolling up**: `google-hotel` + `google` → `google` (the `-hotel` suffix marks vertical-targeted paid). Same for `tiktok-hotel` + `tiktok`, `shopback_*` family.
- **Malformed UTM rows exist** (e.g., `blibli-affiliate-hotelhttps://tiket.com/...`) — flag to data eng if it matters.
- **External referrer columns are 100% NULL for hotel vertical** (verified May 2026): `referring_domain_name`, `initial_referrer_name`, `initial_referring_domain_url`, `user_property_referrer_name`, `event_property_previous_page_name`. **SEO vs Direct vs internal-nav cannot be separated from these columns** for hotel — only via session-sequence reconstruction (`LAG(apps_screen_name) OVER (PARTITION BY session_id ORDER BY hit_sequential_number)`).
- **Previous-page reconstruction approach** for PDP entry attribution (SRP / Hotel Landing / Homepage / DLP / SEO / Ads): combine `LAG(apps_screen_name)` (internal nav) + `hit_sequential_number = 1` & UTM (external entry) into a classifier CASE. Discovery before committing — actual screen-name strings vary per vertical.

### Cost-saving patterns

- **Single-scan two-event-category trick**: when you need both `searchloaded` AND `purchase` (or any 2+ categories), pull them in ONE base CTE with `WHERE event_category_name IN (...)`, then split into per-category CTEs. Halves the scan vs querying the table twice. See `seed_funnel_cvr_chart.py`.
- **Column projection matters more than time window**: scanning 4 cols × 90d cost less than 15 cols × 30d in this session. Cut projection ruthlessly.
- **Jinja `{{ from_dttm }}` substitutes as literal date** → BQ can statically prune partitions. Don't compute date bounds via CTE values if you can avoid it; literal dates prune better.

## B2B Corporate and cross-vertical order data

For any question that crosses verticals (hotel, flight, train, bus, car_rental, airport_transfer) or touches B2B Corporate orders, the anchor table is **`prod-datarangers.data_warehouse.fact_order`** (83 GB / 220M rows / 49 cols). This is the only cross-vertical unified order mart. Partitioned on `order_created_timestamp`, clustered on `payment_timestamp, order_status_name, vertical_name, platform_name`.

### B2B Corporate filter

`fact_order` does NOT carry `customer_type_name`. Use **`reseller_type_name`** instead. Distinct values: `none` (B2C), `b2b_affiliate`, `b2b_corporate`, `b2b_metasearch`, `b2b2c_affiliate`, `native_apps`, `partner_booking`. `b2b_corporate` is the B2B Corporate filter at the cross-vertical grain.

### Status taxonomy (Failed Issuance vs Failed Check-In)

`fact_order.order_status_name` distinct terminal values: `eticket_issued` / `finished` (success), `booking_unsuccessful`, `failed_checkin`, `cancelled`, `expired`, `refunded`, `abandoned`, `deleted`, `paid` (transient), `processing_eticket` (transient), `change_payment`, `changed_to_a_new_booking`, `new`, `waiting_payment`, `unknown`.

**Critical disambiguation:**
- `booking_unsuccessful` = post-payment, pre-issuance failure. "Failed Issuance." ~0.2% of overall orders. Per-failure-status timestamps on the same row: `order_status_booking_unsuccessful_timestamp`, `order_status_booking_unsuccessful_retry_timestamp`, `order_status_booking_unsuccessful_expired_timestamp`.
- `failed_checkin` = post-issuance arrival failure. "Failed Check-In." Sibling concept, tracked separately (`order_status_failed_check_in_timestamp` / `order_status_failed_check_in_retry_timestamp`). This is what `accommodation_failed_check_in_case` covers.

These are different events at different stages of the funnel. Do not conflate. `fact_order` is the only place that exposes Failed Issuance at cross-vertical grain.

### Pre-payment funnel loss (`expired`, `abandoned`, `cancelled`)

For pre-payment loss analysis, filter `fact_order` with `order_status_name IN ('expired', 'abandoned', 'cancelled') AND order_status_paid_timestamp IS NULL`. The `paid_timestamp IS NULL` gate keeps the scope clean (excludes post-paid cancellations and refunds).

Empirical pattern from the May 2026 B2B Corp analysis (90d):
- `expired` and `abandoned` are functionally identical: both timer-driven, p50 lifespan ~32 minutes. Treat as one cohort for loss analysis. The label difference reflects internal state machines, not user behavior.
- `cancelled` is user-active (p50 lifespan ~5 minutes). Different problem, different intervention.
- `fact_order` carries `order_status_expired_timestamp` AND `order_status_payment_expired_timestamp` as SEPARATE fields. Coalesce both when computing terminal timestamp for lifespan.
- `fact_order` does NOT carry `payment_method_name` or `payment_type_name`. For payment-method analysis on loss orders, derive from the corporate-level `b2b_corporate_payment_type_name` on `b2b_corporate_order_detail_daily` (success mart) via a separate join.

### B2B Corporate-specific marts

- **`prod-datarangers.data_mart.b2b_corporate_order_detail_daily`** (1.89 GB / 1.46M rows / 100 cols, partitioned on `payment_date`, clustered on `order_id, order_detail_id, b2b_corporate_id, order_type_name`) — **SUCCESS-ONLY scope**: contains only `paid` / `refunded` / `rescheduled` orders. No `booking_unsuccessful`, no `abandoned`, no `cancelled`, no `failed_checkin`. Designed for revenue + account reporting. Carries rich corporate fields: `b2b_corporate_id`, `b2b_corporate_name`, `b2b_corporate_industry_category_name`, `b2b_corporate_group_tag_name`, `b2b_corporate_payment_type_name` (invoice / deposit / cash / instant_payment), `b2b_corporate_credit_limit_amount`, `b2b_corporate_tiket_pic_name`, `b2b_corporate_tiket_manager_name`, `b2b_corporate_approver_email_address`, `approval_note_description`, `cost_center_description`. Nested per-vertical RECORDs (`hotel_product_detail_list`, `flight_product_detail_list`, etc.) are thinner than they look — `hotel_product_detail_list` is only `room_name + room_quantity`, no property name. For property/airline/operator names, join per-vertical fact tables. **Approval workflow discriminator (May 2026)**: `b2b_corporate_approver_email_address` is populated on essentially every paid order (>95% density per corporate), so it does NOT discriminate auto vs human approval. The discriminating signal is `approval_note_description = 'auto approve by sistem'` — orders carrying this exact note skipped human approval. Of 823 active corporates, 642 are 0% auto (full human), 186 are 1–49% mixed, 0 are ≥50% auto.

- **`prod-datarangers.data_mart.b2b_corporate_account_summary_daily`** (0 GB / 45k rows / 8 cols) — the cheapest account→corporate lookup. Fields: `account_id`, `b2b_corporate_id`, `b2b_corporate_name`, `is_b2b_corporate_flag`, `is_b2b_corporate_account_active_flag`, `is_active_flag`, `account_activated_date`, `processed_dttm`. Use this instead of `dim_account` (14.6 GB) for joining failed orders to corporate company name/ID.

- **`prod-datarangers.data_warehouse.dim_account`** (14.6 GB / 42M rows / 69 cols) — has `is_b2b_corporate_flag`, `is_b2b_affiliate_flag`, `business_id`, `business_name`. Use only if you need fields beyond what `b2b_corporate_account_summary_daily` provides.

### Per-vertical fact tables (all partitioned on `order_created_timestamp`)

| Table | Size | Cols | Vertical-specific fields |
|---|---|---|---|
| `fact_accommodation_order_detail` | 142 GB | 339 | `failed_issued_code`, `failed_issued_message_description` (structured failure reasons: ROOM_UNAVAILABLE, FAILED, SLA_BREACH_FAILURE, PRICE_CHANGE, INTERNAL_OUTBOUND_ERROR), `supplier_type_name`, `supplier_detail_name`, `property_hash_id`, `property_chain_name`, `property_city_name`, `property_country_name` (NOT in dim_accommodation_property, this fact carries them) |
| `fact_flight_order_detail` | 116 GB | 148 | `airline_name`, `flight_ticket_supplier_name`, `flight_route_name`, `flight_number`, `flight_departure_airport_code`, `flight_arrival_airport_code`, `ticket_status_name` |
| `fact_train_order_detail` | 10 GB | 52 | `train_name`, `train_number`, `train_class_name`, `train_station_depart_name`, `train_station_arrival_name` |
| `fact_bus_order_detail` | 2 GB | 47 | `bus_operator_name`, `bus_vendor_name` |
| `fact_car_rental_order_detail` | 0.4 GB | 87 | `vendor_name`, `is_with_driver_flag` |
| `fact_airport_transfer_order_detail` | 0.8 GB | 64 | `vendor_name` |
| `fact_attraction_order_detail` | (not found) | — | Attraction is not modeled under this naming. Probe further if needed. |

None of the per-vertical detail tables carry `customer_type_name` or `reseller_type_name` directly (with the minor exception of `reseller_type_name` on `fact_accommodation_order_detail`). The B2B Corporate filter must be applied via `fact_order` for cross-vertical questions.

### Standard join graph for B2B Corporate failure forensics

```
fact_order (filter reseller_type_name='b2b_corporate' AND order_status_name=...)
  └─ LEFT JOIN b2b_corporate_account_summary_daily ON account_id     → corp company name + id
  └─ LEFT JOIN fact_<vertical>_order_detail ON order_id              → supplier + product specifics
                                                                       (partition-filter on order_created_timestamp)
  └─ LEFT JOIN dim_accommodation_property ON property_hash_id        → property_name (hotel only)
```

### Discovery tip: enumerate tables via INFORMATION_SCHEMA

The user lacks `bigquery.datasets.list` so Superset's schema dropdown is empty, but `INFORMATION_SCHEMA.TABLES` works at the dataset level. Pattern:
```sql
SELECT table_name FROM `prod-datarangers.data_mart.INFORMATION_SCHEMA.TABLES`
WHERE LOWER(table_name) LIKE '%b2b%' OR LOWER(table_name) LIKE '%corp%'
```
This is how the `b2b_corporate_*_daily` mart set was discovered. Use it before guessing table names.

### Failed-issuance findings cache (May 2026 deep dive)

- **Hotel supplier failure rate** (B2B Corp, 90d): `tiket` 0.10% / `pkfare` 7.70% / `convergent` 12.96% / `travelgate_mgho` 5.66% / `agoda_v2` 3.34%. 30–130× gap between native and worst third-parties.
- **Flight failure airlines** (B2B Corp, 90d): Citilink 0/14,975 and Garuda 0/7,233. All failures land on Lion Group (Batik / Lion / Super Air Jet / Wings) + AirAsia. Citilink and Garuda are bulletproof at this volume.
- **Train and bus failure latency**: 92–100% of failures occur 15–60 min after payment, not instantly. Accommodation and flight fail in seconds. Different supplier confirmation pattern (likely polling).
- **Failure reason mix on accommodation**: ROOM_UNAVAILABLE 58.3%, FAILED (generic) 23.9%, SLA_BREACH_FAILURE 12.0%, PRICE_CHANGE 5.4%.
- **Recovery + refund signals are dormant**: 0/831 orders had `refunded_timestamp` or `changed_to_a_new_booking_timestamp` populated; only 5/831 had retry attempted. Two open questions for Finance / Engineering: (a) does invoice-payment B2B Corp use credit reversal instead of refund (likely), (b) is retry enabled for B2B Corporate.

## Accommodation check-in CS deep dive (2026-05-22)

A full 17-month deep dive (Jan 2025 to May 22 2026) on accommodation check-in problems anchored on `fact_customer_service_case`. Goes beyond the existing `failed-checkin-scorecard` (which is booking-side only).

### Final deliverables

| Artifact | Path | Purpose |
|---|---|---|
| Consolidated workbook (11 tabs) | `Accommodation_CheckIn_DeepDive_v2.xlsx` | Main deliverable. Front-matter, dimensional breakdowns, MoM trends, asks, competitor benchmark, appendix. Jump-to-section links on each tab. 16 embedded charts. |
| Verbose workbook (49 tabs) | `Accommodation_CheckIn_DeepDive_2025-01_to_2026-05_v1.xlsx` | Same content broken into one sheet per insight. Use as reference if v2 is too consolidated. |
| Mind map | `checkin_deepdive_mindmap.md` | Mermaid mindmap + plain-text outline of the whole factual situation. |
| Extract script | `scripts/extract_checkin_cs_deepdive.py` | Idempotent, parameterized window. Produces 3 CSVs. |

### Three bugs found and fixed during this deep dive (memory references)

1. **`fact_order.vertical_name = 'accommodation'`** (NOT `'hotel'`/`'nha'` which is `fact_event_property` convention). Filter trap; using the wrong value returns zero matches. Memory: `reference-fact-order-vertical-name-accommodation`.
2. **`case_product_mapping_name` routes B2B traffic separately** — `Hotel` mapping is essentially B2C-only. B2B Affiliate routes to `B2B Online`, B2B Corp routes to `B2B Corporate`. Filtering on `Hotel` alone misses ~50% of accommodation CS volume. Memory: `reference-cs-product-mapping-b2b-routing`.
3. **`fact_customer_service_case.created_timestamp` does NOT carry the +7d ETL bug** — verified on 54,562 joined cases; bug is isolated to `accommodation_failed_check_in_case.case_created_date`. Memory: `reference-fact-customer-service-case-no-plus7-bug`.

### Headline numbers (corrected cohort)

- **90,503 broad check-in cases over 17 months**. 73,500 affected orders. 178.7 B IDR original GBV at risk. **~126 B IDR per year annualized**.
- **User type split: B2C 52.7% / B2B Affiliate 46.7% / B2B Corp 0.5%**. B2C-only sizing missed half the cohort.
- **B2B Affiliate is 100% on tiket native inventory**. 62% of all tiket-native check-in cases come from B2B Affiliate, not B2C.
- **B2B Affiliate per-booking rate: 3x B2C** (9.6 vs 3.1 per 1000 bookings). Gap widened from 2.4x in Jan 2025 to 4.4x in Feb 2026.
- **B2B Corp tags failures differently**: strict cohort is 480 cases but adjacent `paid | tiket tidak issued` adds 4,079. Wider cohort 4,559 = 17.7 per 1000 bookings (highest rate).
- **96.86% of CS check-in cases have NO booking-side failure flag**. The on-arrival problem is mostly invisible to the operational scorecard.
- **Root cause is 75% property-side**: inventory sync 36% (Hotel telat tutup allotment + CM disconnect + voucher delivery), property closed/changed 17%, property unreachable 13%.
- **Refund is the dominant action (43.6%)**, ~35 B IDR/year walks out of platform.
- **Biggest single financial bucket: B2B Affiliate refunds on tiket native = 13,195 cases / 29.9 B IDR over 17 months (~21 B IDR/year)**. All on inventory we own.

### Twelve MoM trends worth knowing for future analyses

1. B2B Affiliate per-booking rate climbing 0.91% → 1.39% while B2C is flat. 
2. Tiket native share of cohort rose 63% → 81%; Agoda dropped 27% → 5%. 
3. New 3rd-party suppliers entered in late 2025: Pkfare (4.8% booking-side fail rate), Convergent (7.5%), Bcom.
4. SLA breach dropped dramatically in May 2025 (B2C 22% → 2%); climbing back from March 2026.
5. **September 2025 action-tagging step change**: `no_action_recorded` share fell from 34% → 21% in one month. Treat as data quality discontinuity, NOT a real shift in customer outcomes. Do not compare action mix across the Sept 2025 boundary without flagging.
6. Property-initiated share rose 51% → 64%. Properties are flagging more proactively.
7. WhatsApp share dropped 18% → 5%; chatbot went to 0% from Jan 2026. Self-service collapsed.
8. Voucher delivery failure (`pemesanan belum terdaftar`) rose 14.5% → 22% of cases.
9. Contract gap (`hotel tidak kerjasama`) and closed property (`hotel tidak beroperasi`) reasons rising.
10. 31% of cases reach tiket BEFORE check-in date through property channels (mainly `email hotel`, `internal`). 88% within 24 hours of check-in date.
11. Check-in cases 2.16x more SLA breach than other Hotel CS. Order-level FCR only 28.4% (vs case-level 88.75%).
12. `order_status_failed_check_in_timestamp` on fact_order is 0% populated; `failed_check_in_penalty_in_idr_amount` is 99.9% empty; `rebooking_order_id` mostly NULL. Dormant fields confirmed.

### Window correction note

Per `reference-fact-customer-service-case`, `case_product_mapping_name='Hotel'` is B2C-only routing. For any accommodation cross-segment analysis, use `case_product_mapping_name IN ('Hotel','B2B Online','B2B Corporate','Non Product')` then constrain to accommodation orders via the fact_order join.

## Cost discipline

- Always **dry-run** new heavy queries before adding to a dashboard.
- For tables >1 TB: narrow time window aggressively, project only needed columns, use partition column in WHERE.
- LEO 5A table specifically: ~$1.50 per 30-day scan. The current availability dashboard hardcodes 7 days at the dataset SQL level so it can't be widened by a user-facing filter accidentally.
- Redis cache (24h) makes repeat loads free. Cache invalidates on filter changes.

## User context

- User is a Product Manager at tiket.com (Indonesian OTA — accommodations, flights, etc.).
- Primary metrics they care about: # orders, # room nights sold, availability rate. GBV is too volatile for them.
- Default segmentations they care about: destination country, customer type, star rating, supplier scope (Overall B2C vs Native Supplier "tiket"), platform, login/loyalty/metasearch flags.
- BQ access is via their company Google account — read perms on specific datasets in `prod-datarangers`, job-create on `datamart-tiket`. No write perms anywhere.
- They've explicitly asked: don't alter any data; run queries as efficient as possible.
