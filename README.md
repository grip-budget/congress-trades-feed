# `congress-trades-feed`

Zero-paid-API Python data pipeline that ingests U.S. Congressional Periodic Transaction Reports (PTRs) directly from official government portals, archives full trade history partitioned by year in a **private GitHub repository**, and publishes flat UTF-8 CSV exports for reliable daily sync into **Google Sheets**.

## Architecture Overview

- **Phase 1 (Implemented):** U.S. House of Representatives (`disclosures-clerk.house.gov`) — downloads annual `{year}FD.zip` XML indexes, diffs `DocID`s against `data/state/processed_filings.json`, parses new PTR PDFs with `pdfplumber` (hybrid text-line + table extraction), detects scanned/image-only PDFs, and enriches `party`/`state` via `unitedstates/congress-legislators`.
- **Phase 2 (Implemented):** U.S. Senate (`efdsearch.senate.gov`) — handles terms-of-use session handshake & CSRF tokens, queries paginated DataTables PTR endpoints, parses HTML transaction tables (including embedded `<div class="text-muted">` option metadata and leading-ticker asset names), and routes scanned `/paper/` filings to `data/parse_errors.csv`.
- **Phase 3 (Optional Extension):** Executive Branch (`oge.gov`) Form 278-T PDFs & optional OCR/local-LLM `FallbackExtractor` hook.

### Output Files (Committed to Git)

| File | Purpose |
|---|---|
| `data/archive/trades_{YYYY}.csv` | Full historical trade archive partitioned by `transaction_year` (fallback `disclosure_year`). |
| `data/congress_trades_recent.csv` | Rolling 12-month window (configurable via `--lookback-days` / `CONGRESS_LOOKBACK_DAYS`) for fast Sheets formulas. |
| `data/congress_ticker_summary.csv` | Pre-aggregated one-row-per-ticker 30/90/365-day rollup for `XLOOKUP` joins in Sheets. |
| `data/parse_errors.csv` | Audit log of scanned/image-only PDFs and parse failures with direct `source_url` links. |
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

The workflow [`.github/workflows/daily_ingest.yml`](.github/workflows/daily_ingest.yml) runs automatically every day at **12:00 UTC** (7:00 AM EST / 8:00 AM EDT) and supports manual runs via **Actions → Daily Congressional Trades Ingest → Run workflow** (with optional `years`, `reprocess_errors`, and `refresh_legislators` inputs).

It uses the built-in `GITHUB_TOKEN` with `permissions: contents: write` — no extra repository secrets are required for GitHub Actions.

---

## Authenticated Google Sheets Sync Setup (Private Repo)

Because this repository is **private**, Google Sheets fetches CSVs through [`apps_script/sheets_sync.gs`](apps_script/sheets_sync.gs) authenticated with a **Fine-Grained GitHub Personal Access Token (PAT)** scoped strictly to read-only access on this single repository.

### 1. Create a Scoped Fine-Grained GitHub PAT

1. Open GitHub → **Settings → Developer settings → Personal access tokens → Fine-grained tokens → Generate new token**.
2. Set a descriptive name (e.g., `congress-trades-sheets-readonly`) and an expiration date (e.g., 90 days or 1 year).
3. Under **Repository access**, select **Only select repositories** → choose `grip-budget/congress-trades-feed`.
4. Under **Permissions → Repository permissions**:
   - **Contents:** `Read-only`
   - *(Metadata: `Read-only` is automatically selected.)*
   - Leave all other permissions set to `No access`.
5. Click **Generate token** and copy the token once.

### 2. Configure Google Apps Script

1. Open your Google Sheet → **Extensions → Apps Script**.
2. Paste the contents of [`apps_script/sheets_sync.gs`](apps_script/sheets_sync.gs) into `Code.gs` and save.
3. Open **Project Settings (gear icon) → Script Properties → Add script property** and add:
   - `GITHUB_PAT`: `<paste your fine-grained PAT>` *(never hardcode in `.gs` code)*
   - `GITHUB_OWNER`: `grip-budget`
   - `GITHUB_REPO`: `congress-trades-feed`
   - `GITHUB_BRANCH`: `main`
4. In the Apps Script editor, select `syncAllCongressFeeds` and click **Run** to authorize `UrlFetchApp` / `SpreadsheetApp` and perform the initial import into `Congress_Trades_12M` and `Congress_Ticker_Summary`.
5. Select `installDailyTrigger` and click **Run** once to schedule automatic daily refreshes (~1 hour after the GitHub Actions cron).

### 3. Rotating the PAT

Before your fine-grained PAT expires:
1. Generate a new fine-grained PAT with the exact same single-repo `Contents: Read-only` scope.
2. In Apps Script → **Project Settings → Script Properties**, replace the `GITHUB_PAT` value and save.
3. Run `syncAllCongressFeeds` manually to verify `HTTP 200` and updated timestamps in `_Sync_Status`.
4. Revoke the old PAT in GitHub Developer Settings.
