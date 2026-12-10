"""Command-line interface for local runs and GitHub Actions automation."""

from __future__ import annotations

from contextlib import ExitStack
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import typer

from congress_trades.config import PipelineConfig, overlapping_years
from congress_trades.connectors.base import SourceConnector
from congress_trades.connectors.house import HouseConnector
from congress_trades.connectors.senate import SenateConnector
from congress_trades.legislators import LegislatorLookup, refresh_legislators_lookup
from congress_trades.runner import run_ingest
from congress_trades.storage.archive import load_trades_csv
from congress_trades.storage.exports import find_missing_metadata_warnings, write_sheets_exports

app = typer.Typer(
    name="congress-trades",
    help="Zero-paid-API U.S. Congressional PTR ingestion and Google Sheets export pipeline.",
    no_args_is_help=True,
)


def _parse_years(
    years_raw: str | None,
    *,
    as_of_date: date,
    lookback_days: int,
) -> tuple[list[int], date | None]:
    """Return (target_years, min_disclosure_date).

    When --years is omitted, automatically covers every calendar year overlapping
    [as_of_date - lookback_days, as_of_date] and restricts downloads to filings
    disclosed on or after (as_of_date - lookback_days).
    """
    if not years_raw or not years_raw.strip():
        years = overlapping_years(as_of_date, lookback_days)
        min_disclosure = as_of_date - timedelta(days=lookback_days)
        return (years, min_disclosure)

    parsed: list[int] = []
    for part in years_raw.split(","):
        token = part.strip()
        if not token:
            continue
        if "-" in token:
            start_s, end_s = token.split("-", 1)
            start_y, end_y = int(start_s.strip()), int(end_s.strip())
            parsed.extend(range(min(start_y, end_y), max(start_y, end_y) + 1))
        else:
            parsed.append(int(token))
    return (sorted(set(parsed)), None)


@app.command("ingest")
def ingest_cmd(
    chamber: str = typer.Option(
        "all",
        "--chamber",
        help="Chamber(s) to ingest: house, senate, or all.",
    ),
    years: str | None = typer.Option(
        None,
        "--years",
        help=(
            "Explicit comma-separated years or range (e.g. '2024-2026'). "
            "Defaults to all calendar years overlapping [today - lookback_days, today]."
        ),
    ),
    data_dir: Path | None = typer.Option(None, "--data-dir", help="Output data directory."),
    lookback_days: int | None = typer.Option(
        None,
        "--lookback-days",
        help=(
            "Rolling lookback window in days for indexing and congress_trades_recent.csv "
            "(env: LOOKBACK_DAYS, default: 730)."
        ),
    ),
    full_refresh: bool = typer.Option(
        False,
        "--full-refresh",
        help="Force full re-download and re-parse of all filings in scope (env: FULL_REFRESH).",
    ),
    reprocess_errors: bool = typer.Option(
        False,
        "--reprocess-errors",
        help="Retry previously skipped scanned_pdf/paper_filing/empty_tables filings.",
    ),
    min_parser_version: int | None = typer.Option(
        None,
        "--min-parser-version",
        help="Reprocess filings parsed by an older parser_version.",
    ),
    max_filings: int | None = typer.Option(
        None,
        "--max-filings",
        help="Optional cap on number of new filings to process in one run.",
    ),
    as_of: str | None = typer.Option(
        None, "--as-of", help="Override UTC reference date (YYYY-MM-DD)."
    ),
    refresh_legislators: bool = typer.Option(
        False,
        "--refresh-legislators",
        help="Refresh data/state/legislators_lookup.json before ingesting.",
    ),
    keep_cache: bool = typer.Option(
        False,
        "--keep-cache",
        help="Keep raw downloaded ZIPs/PDFs inside .cache/raw/ (gitignored).",
    ),
) -> None:
    """Ingest new PTR filings, update yearly archives, and rebuild Sheets CSV exports."""
    config = PipelineConfig()
    if data_dir is not None:
        config.data_dir = data_dir
    if lookback_days is not None:
        config.lookback_days = lookback_days
    if full_refresh:
        config.full_refresh = True
    if keep_cache:
        config.keep_raw_cache = True

    if refresh_legislators or not config.legislators_lookup_path.exists():
        try:
            count = refresh_legislators_lookup(
                config.legislators_lookup_path,
                timeout=config.request_timeout_seconds,
            )
            typer.echo(f"Refreshed legislator lookup ({count} entries).")
        except Exception as exc:
            typer.echo(
                f"Warning: could not refresh legislator lookup ({exc}); continuing.",
                err=True,
            )

    effective_as_of = date.fromisoformat(as_of) if as_of else datetime.now(UTC).date()
    target_years, min_disclosure_date = _parse_years(
        years,
        as_of_date=effective_as_of,
        lookback_days=config.lookback_days,
    )

    selected = chamber.strip().lower()
    if selected not in {"house", "senate", "all"}:
        raise typer.BadParameter("Supported values for --chamber are: house, senate, all.")

    with ExitStack() as stack:
        connectors: list[SourceConnector] = []
        if selected in {"house", "all"}:
            connectors.append(stack.enter_context(HouseConnector(config)))
        if selected in {"senate", "all"}:
            connectors.append(stack.enter_context(SenateConnector(config)))

        stats = run_ingest(
            config=config,
            connectors=connectors,
            years=target_years,
            reprocess_errors=reprocess_errors,
            min_parser_version=min_parser_version,
            full_refresh=config.full_refresh,
            min_disclosure_date=min_disclosure_date,
            max_filings=max_filings,
            as_of_date=effective_as_of,
        )

    typer.echo(
        "Ingest complete | "
        f"lookback_days={config.lookback_days} years={target_years} "
        f"full_refresh={config.full_refresh} indexed={stats.indexed_filings} "
        f"out_of_window={stats.out_of_window_filings} skipped={stats.skipped_filings} "
        f"processed={stats.processed_filings} parsed={stats.parsed_filings} "
        f"errors={stats.error_filings} new_trades={stats.new_trades} "
        f"recent_rows={stats.recent_export_rows} summary_tickers={stats.summary_export_rows}"
    )
    for warning in find_missing_metadata_warnings(load_trades_csv(config.recent_export_path)):
        typer.echo(f"WARNING: {warning}", err=True)


@app.command("export")
def export_cmd(
    data_dir: Path | None = typer.Option(None, "--data-dir", help="Data directory."),
    lookback_days: int | None = typer.Option(
        None,
        "--lookback-days",
        help=(
            "Rolling window in days for congress_trades_recent.csv "
            "(env: LOOKBACK_DAYS, default: 730)."
        ),
    ),
    as_of: str | None = typer.Option(
        None, "--as-of", help="Override UTC reference date (YYYY-MM-DD)."
    ),
    rewrite_archive: bool = typer.Option(
        False,
        "--rewrite-archive",
        help="Also persist re-enriched metadata/flags back into data/archive/trades_*.csv.",
    ),
) -> None:
    """Re-apply legislator & flag enrichment and rebuild Sheets CSV exports offline."""
    config = PipelineConfig()
    if data_dir is not None:
        config.data_dir = data_dir
    if lookback_days is not None:
        config.lookback_days = lookback_days

    lookup = LegislatorLookup.load(config.legislators_lookup_path)
    as_of_date = date.fromisoformat(as_of) if as_of else None
    recent_count, summary_count = write_sheets_exports(
        archive_dir=config.archive_dir,
        recent_export_path=config.recent_export_path,
        ticker_summary_path=config.ticker_summary_path,
        lookback_days=config.lookback_days,
        as_of_date=as_of_date,
        legislators=lookup,
        rewrite_archive=rewrite_archive,
    )
    typer.echo(
        f"Exports rebuilt | lookback_days={config.lookback_days} "
        f"recent_rows={recent_count} summary_tickers={summary_count}"
    )
    for warning in find_missing_metadata_warnings(load_trades_csv(config.recent_export_path)):
        typer.echo(f"WARNING: {warning}", err=True)


@app.command("refresh-legislators")
def refresh_legislators_cmd(
    data_dir: Path | None = typer.Option(None, "--data-dir", help="Data directory."),
) -> None:
    """Download unitedstates/congress-legislators JSON and rebuild legislators_lookup.json."""
    config = PipelineConfig()
    if data_dir is not None:
        config.data_dir = data_dir
    count = refresh_legislators_lookup(
        config.legislators_lookup_path,
        timeout=config.request_timeout_seconds,
    )
    typer.echo(f"Wrote {count} legislator records to {config.legislators_lookup_path}")


if __name__ == "__main__":
    app()
