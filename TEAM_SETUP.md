# Personal BI — Team Setup Guide

Self-hosted Apache Superset that queries `datamart-tiket` BigQuery using **your own Google login** (not a service account). Runs locally on Docker. Claude Code in VS Code drives all the dashboard build scripts.

---

## 0. What you need installed (one-time)

```bash
# macOS — install everything in one go
brew install git gh
brew install --cask docker google-cloud-sdk visual-studio-code
```

Then in VS Code, install the **Claude Code** extension from the Marketplace and sign in with your Anthropic account.

Confirm Docker Desktop is running before step 4.

## 1. Clone the repo

```bash
gh auth login                 # HTTPS, browser flow
gh repo clone herdiansyah91/personal-bi
cd personal-bi
code .                        # opens the project in VS Code
```

## 2. Configure environment

```bash
cp .env.example .env
```

Edit `.env` and set both values:

```
SUPERSET_SECRET_KEY=<paste output of: openssl rand -base64 42>
GOOGLE_CLOUD_PROJECT=datamart-tiket
```

`.env` is gitignored — your secret key stays local. Keep the same `SUPERSET_SECRET_KEY` across your own devices if you ever copy the Superset metadata DB between them.

## 3. Connect to BigQuery (the part most people get wrong)

We use **Application Default Credentials (ADC)** — your personal Google login, not a service account JSON. Docker mounts `~/.config/gcloud/` read-only into the container so Superset uses the same credentials gcloud writes.

```bash
# 3a. Log in with your @tiket.com account; consent to cloud-platform scope.
gcloud auth application-default login

# 3b. Set the billing/quota project for any ad-hoc gcloud commands.
gcloud config set project datamart-tiket

# 3c. Verify ADC file exists where docker-compose expects it.
ls -la ~/.config/gcloud/application_default_credentials.json
```

**Expected gotcha:** if you run `gcloud auth application-default set-quota-project datamart-tiket`, it will fail with a `serviceusage.services.use` permission error. **That is OK.** Jobs still run because the cost cap (`maximum_bytes_billed = 500 GB`) is enforced inside Superset via [superset_config.py](superset_config.py) (the `DB_CONNECTION_MUTATOR` function).

**Re-auth when the token expires** (typically every few days):
```bash
gcloud auth application-default login
```

## 4. Start the stack

```bash
docker compose up -d --build           # ~2-3 min first time (builds image)
docker logs -f personal-bi-superset    # wait for "Booting worker"
```

Open http://localhost:8088 → log in with `admin` / `admin`.

## 5. Register the BigQuery connection in Superset (one-time, UI)

1. **Settings → Database Connections → + Database**
2. Pick **Google BigQuery**.
3. **Display name:** `BigQuery - datamart-tiket` (exact string — seed scripts look it up by this name).
4. **SQLAlchemy URI:** `bigquery://datamart-tiket`
5. Leave the service-account-key field **empty** (we use ADC from the mounted volume).
6. **Test connection → Save.**

Verify the cost cap is live:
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
Should print `maximum_bytes_billed = 500000000000`.

## 6. Hand the project to Claude Code

In VS Code, open the Claude Code panel (Cmd+Esc) inside the `personal-bi` folder and paste **the prompt in the next section** as your first message.

---

## The first-run prompt for Claude Code

Copy everything inside the fenced block below and paste it into Claude Code as your first message.

```
You are joining a self-hosted Superset + BigQuery analytics project at tiket.com.
Before doing anything else:

1. Read shared_context.md end to end — that is the canonical map of the stack,
   the BigQuery auth model, the 500 GB cost cap, every existing dashboard, and
   the conventions for adding a new one.

2. Read shared_context_offline_travel_agent.md for the current active analysis
   thread (suspected offline travel agent segment).

3. Skim scripts/ to see the idempotent seed-script pattern. The two reference
   templates are scripts/seed_accommodation_dashboard.py and
   scripts/seed_availability_dashboard.py.

4. Confirm the stack is alive with:
   - docker ps  (expect personal-bi-superset and personal-bi-redis)
   - curl -s http://localhost:8088/health  (expect "OK")
   - the cost-cap verification snippet from shared_context.md section "Cost cap"

Operating rules — follow these every time:

- BigQuery billing project is datamart-tiket. Cross-project reads go to
  prod-datarangers.* with the full project.dataset.table path. Do not invent
  table or column names — inspect schema first with bigquery.Client.get_table().

- Before running any new query, do a dry-run with QueryJobConfig(dry_run=True),
  report total_bytes_processed in GB, and quote the dollar cost at $6.25/TB.
  Do not execute if it would exceed 500 GB (the hard cap will reject it anyway).

- All Python runs inside the Superset container, not on the host:
    docker cp scripts/foo.py personal-bi-superset:/tmp/
    docker exec personal-bi-superset python /tmp/foo.py
  Do not use client.query(sql).to_dataframe() — the container lacks db_dtypes.
  Use csv.writer to stream rows.

- New dashboards are built as idempotent Python seed scripts (virtual SqlaTable +
  TableColumn + SqlMetric + Slice + Dashboard). Follow the section "How to add a
  new dashboard" in shared_context.md.

- Raw CSV extracts for external analysis: follow the section "Raw data extracts"
  in shared_context.md — mirror the dashboard's virtual-dataset SQL, drop the
  Jinja period-comparison machinery, hardcode the window, stream to /tmp inside
  the container, then docker cp out.

- Default audience for any written output (slide captions, dashboard markdown,
  PRD snippets, Slack drafts) is Indonesian business English — plain words,
  not American consultant idiom. Keep Tiket-specific acronyms as-is
  (OTA, NHA, SRP, PDP, GBV, NR, CVR, MTU, ABT/AAT, etc.).

Once you have read both context files and confirmed the stack is healthy,
summarize: (a) which dashboards already exist, (b) which BigQuery tables they
depend on, (c) the current open analysis threads. Then ask me what to work on.
```

---

## Day-to-day cheat sheet

```bash
docker compose up -d                     # start
docker compose down                      # stop
docker compose restart superset          # after superset_config.py change
docker compose up -d --build             # after Dockerfile change
docker logs personal-bi-superset --tail 50

# Re-auth BigQuery when queries start failing with 401
gcloud auth application-default login
```

**Each teammate's Superset instance is fully independent.** Dashboards are stored in a per-device Docker volume (`superset_home`), not in git. Code (seed scripts, configs) syncs via git; dashboards do not. To share a dashboard, share the seed script — the receiver runs `docker cp` + `docker exec` and the dashboard rebuilds locally.

---

## When something breaks

| Symptom | Likely cause | Fix |
|---|---|---|
| `Invalid decryption key` on Superset startup | `SUPERSET_SECRET_KEY` in `.env` does not match the key that encrypted the BigQuery connection password in `superset.db` | Set the same key as the device that created the metadata DB, or delete the BigQuery connection in UI and re-add it |
| BigQuery queries return 401 / `Reauthentication required` | ADC token expired | `gcloud auth application-default login` |
| `attempt to write a readonly database` | Metadata DB file is owned by root after a `docker cp` | `docker exec -u root personal-bi-superset chown -R superset:superset /app/superset_home` |
| Cost cap shows `None` in the verification snippet | `superset_config.py` not mounted or not picked up | `docker compose restart superset` and re-check |
| Seed script errors on `bigquery.Client(...)` inside container | ADC volume mount missing | Check `docker-compose.yml` mounts `${HOME}/.config/gcloud:/app/gcp:ro` and that `application_default_credentials.json` exists on the host |
