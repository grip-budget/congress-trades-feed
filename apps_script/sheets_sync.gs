/**
 * Authenticated Google Sheets Sync Layer for Private GitHub Repository
 *
 * Fetches strictly formatted UTF-8 CSV exports from a private GitHub repository
 * using a fine-grained read-only PAT stored in Apps Script Properties, then
 * performs safe, stateless overwrites of dedicated import tabs.
 *
 * Required Script Properties (Project Settings -> Script Properties):
 *   - GITHUB_PAT    : Fine-grained PAT with Contents: Read-only on this single repo
 *   - GITHUB_OWNER  : GitHub username or organization (e.g. "grip-budget")
 *   - GITHUB_REPO   : Repository name (e.g. "congress-trades-feed")
 *   - GITHUB_BRANCH : Branch name (defaults to "main")
 */

const FEEDS = [
  {
    name: "Congress Trades (Rolling 12M)",
    repoPath: "data/congress_trades_recent.csv",
    sheetName: "Congress_Trades_12M",
    expectedFirstHeader: "trade_id",
    dateColumns: [8, 9, 19],       // transaction_date, disclosure_date, expiration_date (1-indexed)
    numberColumns: [10, 18, 21, 22, 23], // lag, strike, min, max, midpoint
  },
  {
    name: "Congress Ticker Summary",
    repoPath: "data/congress_ticker_summary.csv",
    sheetName: "Congress_Ticker_Summary",
    expectedFirstHeader: "ticker",
    dateColumns: [23, 24, 25],     // latest_transaction_date, latest_disclosure_date, as_of_date
    numberColumns: [3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22],
  },
];

/**
 * Entry point for manual runs and daily time-driven triggers.
 */
function syncAllCongressFeeds() {
  const cfg = getGitHubConfig_();
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const results = [];

  for (const feed of FEEDS) {
    const csvText = fetchPrivateRepoCsv_(cfg, feed.repoPath);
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

/**
 * Reads GitHub credentials and repository config strictly from Script Properties.
 */
function getGitHubConfig_() {
  const props = PropertiesService.getScriptProperties();
  const pat = (props.getProperty("GITHUB_PAT") || "").trim();
  const owner = (props.getProperty("GITHUB_OWNER") || "").trim();
  const repo = (props.getProperty("GITHUB_REPO") || "").trim();
  const branch = (props.getProperty("GITHUB_BRANCH") || "main").trim();

  if (!pat || !owner || !repo) {
    throw new Error(
      "Missing required Script Properties. Set GITHUB_PAT, GITHUB_OWNER, and GITHUB_REPO " +
      "under Project Settings -> Script Properties."
    );
  }
  return { pat, owner, repo, branch };
}

/**
 * Fetches a raw CSV from a private GitHub repository via raw.githubusercontent.com.
 * Uses raw.githubusercontent.com instead of the Contents API to avoid the 1 MB file cap.
 */
function fetchPrivateRepoCsv_(cfg, repoPath) {
  const url =
    `https://raw.githubusercontent.com/${encodeURIComponent(cfg.owner)}` +
    `/${encodeURIComponent(cfg.repo)}` +
    `/${encodeURIComponent(cfg.branch)}` +
    `/${repoPath}`;

  const response = UrlFetchApp.fetch(url, {
    method: "get",
    muteHttpExceptions: true,
    headers: {
      Authorization: `Bearer ${cfg.pat}`,
      Accept: "text/plain",
      "User-Agent": "congress-trades-sheets-sync/1.0",
    },
  });

  const code = response.getResponseCode();
  if (code !== 200) {
    throw new Error(
      `GitHub fetch failed for ${repoPath} (HTTP ${code}). ` +
      `Verify GITHUB_PAT expiration and Contents:Read-only scope.`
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
