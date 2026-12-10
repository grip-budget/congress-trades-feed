/**
 * Google Sheets Sync Layer for Public GitHub Repository
 *
 * Fetches strictly formatted UTF-8 CSV exports from GitHub and performs safe,
 * chunked overwrites of dedicated import tabs (avoiding Apps Script's single-call
 * setValues() payload limit on multi-year 15k+ row feeds).
 *
 * Zero configuration is required — defaults point to
 * grip-budget/congress-trades-feed (main).
 *
 * Optional Script Properties (Project Settings -> Script Properties):
 *   - GITHUB_OWNER  : GitHub username or org (default: "grip-budget")
 *   - GITHUB_REPO   : Repository name (default: "congress-trades-feed")
 *   - GITHUB_BRANCH : Branch name (default: "main")
 *   - SYNC_MODE     : "all" (default) or "summary_only" (lightweight mode
 *                     ideal for joining into an existing screener workbook)
 */

const DEFAULTS = {
  owner: "grip-budget",
  repo: "congress-trades-feed",
  branch: "main",
  syncMode: "all",
};

// Keep each setValues() RPC comfortably below Google Sheets' payload/cell ceiling.
const WRITE_CHUNK_ROWS = 2000;
const MAX_WRITE_RETRIES = 3;

const FEEDS = [
  {
    key: "trades_12m",
    name: "Congress Trades (Rolling Window)",
    repoPath: "data/congress_trades_recent.csv",
    sheetName: "Congress_Trades_12M",
    expectedFirstHeader: "trade_id",
    dateColumns: [8, 9, 19],            // transaction_date, disclosure_date, expiration_date
    numberColumns: [10, 18, 21, 22, 23], // lag, strike, min, max, midpoint
  },
  {
    key: "ticker_summary",
    name: "Congress Ticker Summary",
    repoPath: "data/congress_ticker_summary.csv",
    sheetName: "Congress_Ticker_Summary",
    expectedFirstHeader: "ticker",
    dateColumns: [23, 24, 25],          // latest_transaction_date, latest_disclosure_date, as_of_date
    numberColumns: [
      3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22,
      26, 27, 28, 29, 30, 31, 32,       // Z-AF: 730-day rolling metrics
    ],
  },
];

/**
 * Default entry point for manual runs and daily time-driven triggers.
 * Respects the optional SYNC_MODE Script Property ("all" or "summary_only").
 */
function syncAllCongressFeeds() {
  const cfg = getGitHubConfig_();
  const selectedFeeds =
    cfg.syncMode === "summary_only"
      ? FEEDS.filter((f) => f.key === "ticker_summary")
      : FEEDS;
  runSync_(cfg, selectedFeeds);
}

/**
 * Convenience entry point that syncs ONLY Congress_Ticker_Summary,
 * ideal for lightweight XLOOKUP joins inside a larger screener workbook.
 */
function syncSummaryOnly() {
  const cfg = getGitHubConfig_();
  runSync_(
    cfg,
    FEEDS.filter((f) => f.key === "ticker_summary")
  );
}

/**
 * Installs a daily trigger running ~1 hour after the 12:00 UTC GitHub Actions cron.
 * Run once manually from the Apps Script editor.
 */
function installDailyTrigger() {
  const triggers = ScriptApp.getProjectTriggers();
  for (const trigger of triggers) {
    if (trigger.getHandlerFunction() === "syncAllCongressFeeds") {
      ScriptApp.deleteTrigger(trigger);
    }
  }

  ScriptApp.newTrigger("syncAllCongressFeeds")
    .timeBased()
    .everyDays(1)
    .atHour(8) // Adjust to match your spreadsheet's local timezone (~1h after 12:00 UTC)
    .create();

  Logger.log("Installed daily trigger for syncAllCongressFeeds.");
}

function runSync_(cfg, feeds) {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const results = [];

  for (const feed of feeds) {
    const csvText = fetchRepoCsv_(cfg, feed.repoPath);
    const rows = Utilities.parseCsv(csvText);

    if (!rows || rows.length === 0 || !rows[0] || rows[0][0] !== feed.expectedFirstHeader) {
      throw new Error(
        `Validation failed for ${feed.repoPath}: expected first header "${feed.expectedFirstHeader}", ` +
        `got "${rows && rows[0] ? rows[0][0] : "EMPTY"}". Sheet was NOT cleared.`
      );
    }

    const rowCount = writeSheetStatelessly_(ss, feed, rows);
    results.push({
      feed: feed.sheetName,
      rowsWritten: Math.max(rowCount - 1, 0),
      syncedAtUtc: new Date().toISOString(),
    });
  }

  recordSyncAudit_(ss, results);
  Logger.log("Sync complete: " + JSON.stringify(results));
}

/**
 * Reads optional overrides from Script Properties; defaults work out of the box.
 */
function getGitHubConfig_() {
  const props = PropertiesService.getScriptProperties();
  return {
    owner: (props.getProperty("GITHUB_OWNER") || DEFAULTS.owner).trim(),
    repo: (props.getProperty("GITHUB_REPO") || DEFAULTS.repo).trim(),
    branch: (props.getProperty("GITHUB_BRANCH") || DEFAULTS.branch).trim(),
    syncMode: (props.getProperty("SYNC_MODE") || DEFAULTS.syncMode).trim().toLowerCase(),
  };
}

/**
 * Fetches a raw CSV from raw.githubusercontent.com.
 */
function fetchRepoCsv_(cfg, repoPath) {
  const url =
    `https://raw.githubusercontent.com/${encodeURIComponent(cfg.owner)}` +
    `/${encodeURIComponent(cfg.repo)}` +
    `/${encodeURIComponent(cfg.branch)}` +
    `/${repoPath}`;

  const response = UrlFetchApp.fetch(url, {
    method: "get",
    muteHttpExceptions: true,
    headers: {
      Accept: "text/plain",
      "User-Agent": "congress-trades-sheets-sync/1.0",
    },
  });

  const code = response.getResponseCode();
  if (code !== 200) {
    throw new Error(
      `GitHub fetch failed for ${repoPath} (HTTP ${code}). Verify repository path and branch.`
    );
  }
  return response.getContentText("UTF-8");
}

/**
 * Runs a SpreadsheetApp write operation with exponential backoff for transient RPC errors.
 */
function withSheetsRetry_(label, fn) {
  for (let attempt = 1; attempt <= MAX_WRITE_RETRIES; attempt++) {
    try {
      return fn();
    } catch (err) {
      if (attempt === MAX_WRITE_RETRIES) {
        throw err;
      }
      Logger.log(
        `Transient Sheets error during ${label} (attempt ${attempt}/${MAX_WRITE_RETRIES}): ${err}`
      );
      Utilities.sleep(attempt * 1500);
    }
  }
}

/**
 * Writes parsed CSV rows in chunks to avoid SpreadsheetApp single-call payload limits,
 * then clears any stale trailing rows/columns from prior larger syncs.
 */
function writeSheetStatelessly_(ss, feed, rows) {
  let sheet = ss.getSheetByName(feed.sheetName);
  if (!sheet) {
    sheet = ss.insertSheet(feed.sheetName);
  }

  const numRows = rows.length;
  const numCols = rows[0].length;
  const prevLastRow = sheet.getLastRow();
  const prevLastCol = sheet.getLastColumn();

  // Ensure grid capacity up front so chunked setValues() never triggers mid-write expansion stalls.
  const maxRows = sheet.getMaxRows();
  if (maxRows < numRows) {
    sheet.insertRowsAfter(maxRows, numRows - maxRows);
  }
  const maxCols = sheet.getMaxColumns();
  if (maxCols < numCols) {
    sheet.insertColumnsAfter(maxCols, numCols - maxCols);
  }

  // Write in 2,000-row chunks (~50k cells/call) with retry and explicit flush.
  for (let startIdx = 0; startIdx < numRows; startIdx += WRITE_CHUNK_ROWS) {
    const endIdx = Math.min(startIdx + WRITE_CHUNK_ROWS, numRows);
    const chunk = rows.slice(startIdx, endIdx);
    const startRow = startIdx + 1;

    withSheetsRetry_(`${feed.sheetName} rows ${startRow}-${endIdx}`, () => {
      sheet.getRange(startRow, 1, chunk.length, numCols).setValues(chunk);
      SpreadsheetApp.flush();
    });
  }

  // Clear any leftover cells if the previous sync had more rows or columns.
  if (prevLastRow > numRows) {
    const clearCols = Math.max(prevLastCol, numCols);
    sheet.getRange(numRows + 1, 1, prevLastRow - numRows, clearCols).clearContent();
  }
  if (prevLastCol > numCols && numRows > 0) {
    sheet.getRange(1, numCols + 1, numRows, prevLastCol - numCols).clearContent();
  }

  sheet.setFrozenRows(1);

  if (numRows > 1) {
    for (const col of feed.dateColumns) {
      if (col <= numCols) {
        sheet.getRange(2, col, numRows - 1, 1).setNumberFormat("yyyy-mm-dd");
      }
    }
    for (const col of feed.numberColumns) {
      if (col <= numCols) {
        sheet.getRange(2, col, numRows - 1, 1).setNumberFormat("#,##0.##");
      }
    }
  }

  return numRows;
}

/**
 * Logs latest sync timestamp and row counts to a small _Sync_Status tab.
 */
function recordSyncAudit_(ss, results) {
  const auditName = "_Sync_Status";
  let sheet = ss.getSheetByName(auditName);
  if (!sheet) {
    sheet = ss.insertSheet(auditName);
  }
  sheet.clearContents();
  const table = [["Tab Name", "Data Rows Written", "Last Synced (UTC)"]];
  for (const r of results) {
    table.push([r.feed, r.rowsWritten, r.syncedAtUtc]);
  }
  sheet.getRange(1, 1, table.length, 3).setValues(table);
  sheet.setFrozenRows(1);
}
