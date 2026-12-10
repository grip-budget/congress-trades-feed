# `congress-trades-feed`

Zero-paid-API Python data pipeline that ingests U.S. Congressional Periodic Transaction Reports (PTRs) directly from official government portals, maintains an incremental filing cache and yearly trade archives in this **public GitHub repository**, and publishes flat UTF-8 CSV exports for zero-maintenance daily ingestion into **Google Sheets**.

## Architecture Overview

- **Phase 1 (Implemented):** U.S. House of Representatives (`disclosures-clerk.house.gov`) — downloads annual `{year}FD.zip` XML indexes across all overlapping calendar years in `[today - LOOKBACK_DAYS, today]`, diffs `DocID`s against the incremental cache, parses new PTR PDFs with `pdfplumber`, detects scanned/image-only PDFs, and enriches `party`/`state` via `unitedstates/congress-legislators`.
- **Phase 2 (Implemented):** U.S. Senate (`efdsearch.senate.gov`) — handles terms-of-use session handshake & CSRF tokens, queries paginated DataTables PTR endpoints across all overlapping calendar years, parses HTML transaction tables (including embedded `<div class="text-muted">` option metadata and leading-ticker asset names), and routes scanned `/paper/` filings to `data/parse_errors.csv`.
- **Phase 3 (Optional Extension):** Executive Branch (`oge.gov`) Form 278-T PDFs & optional OCR/local-LLM `FallbackExtractor` hook.

### How the Incremental Filing Cache Works

To keep daily GitHub Actions runs fast (seconds instead of re-downloading 2+ years of filings):

1. **`data/state/processed_filings.json`** records every processed filing keyed by `"{chamber}:{filing_id}"` along with its status (`parsed`, `scanned_pdf`, `paper_filing`, `http_error`, `parse_error`, `empty_tables`), `parser_version`, and SHA-256 content hash.
2. **`data/archive/trades_{YYYY}.csv`** persists all parsed trades partitioned by `transaction_year` (fallback `disclosure_year`), deduplicated by deterministic `trade_id`.
3. On each daily run, the pipeline fetches only the lightweight filing indexes for every calendar year overlapping `[today - LOOKBACK_DAYS, today]` (e.g., `2024`, `2025`, and `2026` for a 730-day window in December 2026), skips filings outside the window or already `parsed`, and **downloads/parses only new filings or transient failures (`http_error`, `parse_error`)**.
4. Newly parsed trades are merged into `data/archive/trades_{YYYY}.csv` (with periodic checkpoints every 50 filings so partial errors never corrupt the cache), and the output CSVs are sliced cleanly from the archive.
5. Pass `--full-refresh` (or `FULL_REFRESH=true` in GitHub Actions) whenever parser logic changes to force a full re-scrape and cleanly replace trades for re-parsed filings.

### Output Files (Committed to Git)

| File | Purpose |
|---|---|
| `data/archive/trades_{YYYY}.csv` | Full historical trade archive partitioned by `transaction_year` (fallback `disclosure_year`). |
| `data/congress_trades_recent.csv` | Rolling `LOOKBACK_DAYS` (default **730 days / 2 years**) export filtered by `disclosure_date`, sorted `disclosure_date DESC, transaction_date DESC`. Columns **A–Y** strictly preserved; columns **Z–AB** append `is_drip`, `is_managed_account`, and `bioguide_id`. |
| `data/congress_ticker_summary.csv` | Pre-aggregated one-row-per-ticker rollup for `XLOOKUP` joins in Sheets. Columns **A–Y** strictly preserve 30/90/365-day metrics; columns **Z–AF** append 730-day metrics (`trades_730d`, `buy_count_730d`, `sell_count_730d`, `buy_volume_730d`, `sell_volume_730d`, `net_volume_730d`, `unique_politicians_730d`). |
| `data/parse_errors.csv` | Audit log of scanned/image-only PDFs, paper filings, and parse/HTTP errors with direct `source_url` links. |
| `data/state/processed_filings.json` | Incremental filing-level cache manifest preventing duplicate downloads and Git bloat. |
| `data/state/legislators_lookup.json` | Compact legislator party/state crosswalk derived from `unitedstates/congress-legislators`. |

> Raw downloaded PDFs, ZIPs, and XMLs are processed ephemerally (or optionally cached in `.cache/raw/`) and are strictly excluded by `.gitignore`.

---

## Configuration & Local CLI Usage

Requires **Python 3.11+**.

### Environment Variables

| Variable | Default | Description |
|---|---|---|
| `LOOKBACK_DAYS` *(or `CONGRESS_LOOKBACK_DAYS`)* | `730` | Rolling lookback window in days (determines overlapping calendar years indexed and `congress_trades_recent.csv` slice). |
| `FULL_REFRESH` | `false` | Set `true` to ignore cached `parsed` status and re-download/re-parse all filings in scope. |
| `CONGRESS_REQUEST_DELAY` | `0.25` | Polite delay (seconds) between portal requests. |
| `CONGRESS_CHECKPOINT_INTERVAL` | `50` | Flush cache/archive checkpoints every N processed filings. |

### CLI Examples

```bash
uv venv && source .venv/bin/activate
uv pip install -e ".[dev]"

# 1. Refresh legislator party/state lookup (one-time or periodic)
congress-trades refresh-legislators

# 2. Run incremental House + Senate PTR ingest across the default 730-day rolling window
congress-trades ingest --chamber all

# Custom lookback window (e.g., 365 or 1095 days)
congress-trades ingest --chamber all --lookback-days 730

# Force a full re-scrape/re-parse after parser updates
congress-trades ingest --chamber all --lookback-days 730 --full-refresh

# Or target explicit calendar years
congress-trades ingest --chamber house --years 2024-2026

# 3. Rebuild Sheets CSV exports offline from existing yearly archives
congress-trades export --lookback-days 730

# 4. Retry previously skipped scanned/paper filings
congress-trades ingest --chamber all --reprocess-errors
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

The workflow [`.github/workflows/daily_ingest.yml`](.github/workflows/daily_ingest.yml) runs automatically every day at **12:00 UTC** (7:00 AM EST / 8:00 AM EDT) with a 45-minute timeout and supports manual runs via **Actions → Daily Congressional Trades Ingest → Run workflow**:

- `lookback_days` (default `730`) — rolling window in days.
- `full_refresh` (default `false`) — force full re-scrape/re-parse across all overlapping years.
- `chamber` (`all`, `house`, or `senate`)
- `years` (optional explicit override; leave empty to auto-cover `lookback_days`)
- `reprocess_errors` / `refresh_legislators`

It commits both the updated output CSVs and the incremental filing cache (`data/state/processed_filings.json` + `data/archive/`) using the built-in `GITHUB_TOKEN` (`permissions: contents: write`).

---

## Google Sheets Integration

Both CSV exports are published directly over HTTPS from this public repository with **100% backwards-compatible filenames and A–Y column order**:

- **Ticker Summary (`data/congress_ticker_summary.csv`):**
  `https://raw.githubusercontent.com/grip-budget/congress-trades-feed/main/data/congress_ticker_summary.csv`
- **Rolling Trades (`data/congress_trades_recent.csv`, default 730 days):**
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

*(Note: Google Sheets `IMPORTDATA` works great for the compact ticker summary, but can hit size/refresh limits on the multi-year trades file — use Option 2 below for `Congress_Trades_12M`.)*

### Option 2: Scheduled Apps Script Sync (`apps_script/sheets_sync.gs`) — Recommended for Full Feed

[`apps_script/sheets_sync.gs`](apps_script/sheets_sync.gs) fetches directly from `raw.githubusercontent.com`, validates headers before clearing tabs, applies clean date/number formatting, and writes a `_Sync_Status` audit tab with zero configuration required.

1. Open your Google Sheet → **Extensions → Apps Script**.
2. Paste the contents of [`apps_script/sheets_sync.gs`](apps_script/sheets_sync.gs) into `Code.gs` and save.
3. Select `syncAllCongressFeeds` and click **Run** to authorize and populate `Congress_Trades_12M` and `Congress_Ticker_Summary`.
4. Select `installDailyTrigger` and click **Run** once to schedule automatic daily refreshes (~1 hour after the 12:00 UTC GitHub Actions cron).

#### Optional Script Properties (`Project Settings → Script Properties`)

| Property | Default | Purpose |
|---|---|---|
| `SYNC_MODE` | `all` | Set to `summary_only` to sync only `Congress_Ticker_Summary` in a heavy workbook. |
| `GITHUB_OWNER` | `grip-budget` | Override if syncing from a fork. |
| `GITHUB_REPO` | `congress-trades-feed` | Override if syncing from a renamed fork. |
| `GITHUB_BRANCH` | `main` | Override target branch. |
