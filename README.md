# `congress-trades-feed`

Zero-paid-API Python data pipeline that ingests U.S. Congressional Periodic Transaction Reports (PTRs) directly from official government portals, archives full trade history partitioned by year in this **public GitHub repository**, and publishes flat UTF-8 CSV exports for zero-maintenance daily ingestion into **Google Sheets**.

## Architecture Overview

- **Phase 1 (Implemented):** U.S. House of Representatives (`disclosures-clerk.house.gov`) — downloads annual `{year}FD.zip` XML indexes, diffs `DocID`s against `data/state/processed_filings.json`, parses new PTR PDFs with `pdfplumber` (hybrid text-line + table extraction), detects scanned/image-only PDFs, and enriches `party`/`state` via `unitedstates/congress-legislators`.
- **Phase 2 (Implemented):** U.S. Senate (`efdsearch.senate.gov`) — handles terms-of-use session handshake & CSRF tokens, queries paginated DataTables PTR endpoints, parses HTML transaction tables (including embedded `<div class="text-muted">` option metadata and leading-ticker asset names), and routes scanned `/paper/` filings to `data/parse_errors.csv`.
- **Phase 3 (Optional Extension):** Executive Branch (`oge.gov`) Form 278-T PDFs & optional OCR/local-LLM `FallbackExtractor` hook.

### Output Files (Committed to Git)

| File | Purpose |
|---|---|
| `data/archive/trades_{YYYY}.csv` | Full historical trade archive partitioned by `transaction_year` (fallback `disclosure_year`). |
| `data/congress_trades_recent.csv` | Rolling 12-month window (configurable via `--lookback-days` / `CONGRESS_LOOKBACK_DAYS`) for drill-down analysis. |
| `data/congress_ticker_summary.csv` | Pre-aggregated one-row-per-ticker 30/90/365-day rollup (~1,200 rows) for fast `XLOOKUP` joins in Sheets. |
| `data/parse_errors.csv` | Audit log of scanned/image-only PDFs and paper filings with direct `source_url` links. |
| `data/state/processed_filings.json` | Compact idempotency manifest preventing duplicate processing and Git bloat. |
| `data/state/legislators_lookup.json` | Compact legislator party/state crosswalk derived from `unitedstates/congress-legislators`. |

> Raw downloaded PDFs, ZIPs, and XMLs are processed ephemerally (or optionally cached in `.cache/raw/`) and are strictly excluded by `.gitignore`.

---

## Local Setup & CLI Usage

Requires **Python 3.11+**.

```bash
uv venv && source .venv/bin/activate
uv pip install -e ".[dev]"

# 1. Refresh legislator party/state lookup (one-time or periodic)
congress-trades refresh-legislators

# 2. Run incremental House + Senate PTR ingest for 2025-2026
congress-trades ingest --chamber all --years 2025,2026

# Or run a single chamber
congress-trades ingest --chamber house --years 2025,2026
congress-trades ingest --chamber senate --years 2025,2026

# 3. Rebuild Sheets CSV exports offline from existing yearly archives
congress-trades export --lookback-days 365

# 4. Retry previously scanned/errored filings after parser improvements
congress-trades ingest --chamber all --years 2025,2026 --reprocess-errors
```

### Development Checks

```bash
ruff check src tests
ruff format --check src tests
mypy src
pytest
```

---

## GitHub Actions (Daily Serverless Execution)

The workflow [`.github/workflows/daily_ingest.yml`](.github/workflows/daily_ingest.yml) runs automatically every day at **12:00 UTC** (7:00 AM EST / 8:00 AM EDT) and supports manual runs via **Actions → Daily Congressional Trades Ingest → Run workflow** (with optional `years`, `chamber`, `reprocess_errors`, and `refresh_legislators` inputs).

It uses the built-in `GITHUB_TOKEN` with `permissions: contents: write` — no extra repository secrets are required.

---

## Google Sheets Integration (Public Repo — Zero Tokens Required)

Because this repository is **public**, both CSV exports are directly accessible over HTTPS with no GitHub PAT or secret rotation needed:

- **Ticker Summary (~113 KB / ~1,200 rows):**
  `https://raw.githubusercontent.com/grip-budget/congress-trades-feed/main/data/congress_ticker_summary.csv`
- **Rolling 12-Month Trades (~2.1 MB / ~6,300 rows):**
  `https://raw.githubusercontent.com/grip-budget/congress-trades-feed/main/data/congress_trades_recent.csv`

### Option 1: Zero-Script Formula (`IMPORTDATA`) — Best for Joining Into an Existing Screener

For lightweight ticker lookups inside an existing workbook (such as a stock screener), create a tab named `Congress_Ticker_Summary` and paste this single formula into cell `A1`:

```gs
=IMPORTDATA("https://raw.githubusercontent.com/grip-budget/congress-trades-feed/main/data/congress_ticker_summary.csv")
```

Then join congressional activity against your ticker column with `XLOOKUP`:

```gs
=XLOOKUP(A2, Congress_Ticker_Summary!$A:$A, Congress_Ticker_Summary!$J:$J, 0)
```

*(Note: Google Sheets `IMPORTDATA` works great for the ~113 KB ticker summary, but can hit size/refresh limits on the 2+ MB rolling 12-month trades file — use Option 2 below for `Congress_Trades_12M`.)*

### Option 2: Scheduled Apps Script Sync (`apps_script/sheets_sync.gs`) — Recommended for Full 12M Feed

[`apps_script/sheets_sync.gs`](apps_script/sheets_sync.gs) fetches directly from `raw.githubusercontent.com`, validates headers before clearing tabs, applies clean date/number formatting, and writes a `_Sync_Status` audit tab — with **zero Script Properties or tokens required** for the public repo.

1. Open your Google Sheet → **Extensions → Apps Script**.
2. Paste the contents of [`apps_script/sheets_sync.gs`](apps_script/sheets_sync.gs) into `Code.gs` and save.
3. Select `syncAllCongressFeeds` and click **Run** to authorize and populate `Congress_Trades_12M` and `Congress_Ticker_Summary`.
4. Select `installDailyTrigger` and click **Run** once to schedule automatic daily refreshes (~1 hour after the 12:00 UTC GitHub Actions cron).

#### Optional Script Properties (`Project Settings → Script Properties`)

You only need to configure Script Properties if you want to customize the defaults:

| Property | Default | Purpose |
|---|---|---|
| `SYNC_MODE` | `all` | Set to `summary_only` to sync only `Congress_Ticker_Summary` (~30k cells) in a heavy workbook. |
| `GITHUB_OWNER` | `grip-budget` | Override if syncing from a fork. |
| `GITHUB_REPO` | `congress-trades-feed` | Override if syncing from a renamed fork. |
| `GITHUB_BRANCH` | `main` | Override target branch. |
| `GITHUB_PAT` | *(empty)* | Optional; only required if you fork this repository privately (fine-grained PAT with `Contents: Read-only`). |
