/**
 * Google Sheets Sync Layer for Public GitHub Repository (No PAT Required)
 *
 * Fetches strictly formatted UTF-8 CSV exports from GitHub and performs safe,
 * stateless overwrites of dedicated import tabs.
 *
 * Zero configuration is required for the public repository — defaults point to
 * grip-budget/congress-trades-feed (main).
 *
 * Optional Script Properties (Project Settings -> Script Properties):
 *   - GITHUB_OWNER  : GitHub username or org (default: "grip-budget")
 *   - GITHUB_REPO   : Repository name (default: "congress-trades-feed")
 *   - GITHUB_BRANCH : Branch name (default: "main")
 *   - SYNC_MODE     : "all" (default) or "summary_only" (lightweight ~30k-cell mode
 *                     ideal for joining into an existing screener workbook)
 *   - GITHUB_PAT    : Optional; only needed if you fork this repo privately
 */

const DEFAULTS = {
  owner: "grip-budget",
  repo: "congress-trades-feed",
  branch: "main",
  syncMode: "all",
};

const FEEDS = [
  {
    key: "trades_12m",
    name: "Congress Trades (Rolling 12M)",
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
    numberColumns: [3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22],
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
 * Convenience entry point that syncs ONLY Congress_Ticker_Summary (~1,200 rows),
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
 * Reads optional overrides from Script Properties; defaults work out of the box for public repos.
 */
function getGitHubConfig_() {
  const props = PropertiesService.getScriptProperties();
  return {
    owner: (props.getProperty("GITHUB_OWNER") || DEFAULTS.owner).trim(),
    repo: (props.getProperty("GITHUB_REPO") || DEFAULTS.repo).trim(),
    branch: (props.getProperty("GITHUB_BRANCH") || DEFAULTS.branch).trim(),
    syncMode: (props.getProperty("SYNC_MODE") || DEFAULTS.syncMode).trim().toLowerCase(),
    pat: (props.getProperty("GITHUB_PAT") || "").trim(),
  };
}

/**
 * Fetches a raw CSV via raw.githubusercontent.com (avoids the 1 MB Contents API limit).
 * Sends an Authorization header only if GITHUB_PAT is explicitly configured.
 */
function fetchRepoCsv_(cfg, repoPath) {
  const url =
    `https://raw.githubusercontent.com/${encodeURIComponent(cfg.owner)}` +
    `/${encodeURIComponent(cfg.repo)}` +
    `/${encodeURIComponent(cfg.branch)}` +
    `/${repoPath}`;

  const headers = {
    Accept: "text/plain",
    "User-Agent": "congress-trades-sheets-sync/1.0",
  };
  if (cfg.pat) {
    headers.Authorization = `Bearer ${cfg.pat}`;
  }

  const response = UrlFetchApp.fetch(url, {
    method: "get",
    muteHttpExceptions: true,
    headers: headers,
  });

  const code = response.getResponseCode();
  if (code !== 200) {
    throw new Error(
      `GitHub fetch failed for ${repoPath} (HTTP ${code}). ` +
      `Verify repository visibility/path (or GITHUB_PAT if forked privately).`
    );
  }
  return response.getContentText("UTF-8");
}

/**
 * Atomically clears and writes parsed CSV rows to the target sheet.
 */
function writeSheetStatelessly_(ss, feed, rows) {
  let sheet = ss.getSheetByName(feed.sheetName);
  if (!sheet) {
    sheet = ss.insertSheet(feed.sheetName);
  }

  const numRows = rows.length;
  const numCols = rows[0].length;

  sheet.clearContents();
  sheet.getRange(1, 1, numRows, numCols).setValues(rows);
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
