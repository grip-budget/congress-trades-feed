"""Command-line interface for local runs and GitHub Actions automation."""

from __future__ import annotations

from contextlib import ExitStack
from datetime import UTC, date, datetime
from pathlib import Path

import typer

from congress_trades.config import PipelineConfig
from congress_trades.connectors.base import SourceConnector
from congress_trades.connectors.house import HouseConnector
from congress_trades.connectors.senate import SenateConnector
from congress_trades.legislators import refresh_legislators_lookup
from congress_trades.runner import run_ingest
from congress_trades.storage.exports import write_sheets_exports

app = typer.Typer(
    name="congress-trades",
    help="Zero-paid-API U.S. Congressional PTR ingestion and Google Sheets export pipeline.",
    no_args_is_help=True,
)


def _parse_years(years_raw: str | None) -> list[int]:
    if not years_raw or not years_raw.strip():
        current = datetime.now(UTC).year
        return [current - 1, current]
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
    return sorted(set(parsed))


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
            "Comma-separated years or range (e.g. '2025,2026' or '2024-2026'). "
            "Defaults to prior+current year."
        ),
    ),
    data_dir: Path | None = typer.Option(None, "--data-dir", help="Output data directory."),
    lookback_days: int | None = typer.Option(
        None, "--lookback-days", help="Rolling window in days for congress_trades_recent.csv."
    ),
    reprocess_errors: bool = typer.Option(
        False,
        "--reprocess-errors",
        help="Retry filings previously logged as scanned_pdf/http_error/parse_error.",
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

    target_years = _parse_years(years)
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
            max_filings=max_filings,
        )

    typer.echo(
        "Ingest complete | "
        f"years={target_years} indexed={stats.indexed_filings} "
        f"skipped={stats.skipped_filings} processed={stats.processed_filings} "
        f"parsed={stats.parsed_filings} errors={stats.error_filings} "
        f"new_trades={stats.new_trades} recent_rows={stats.recent_export_rows} "
        f"summary_tickers={stats.summary_export_rows}"
    )


@app.command("export")
def export_cmd(
    data_dir: Path | None = typer.Option(None, "--data-dir", help="Data directory."),
    lookback_days: int | None = typer.Option(
        None, "--lookback-days", help="Rolling window in days for congress_trades_recent.csv."
    ),
    as_of: str | None = typer.Option(
        None, "--as-of", help="Override UTC reference date (YYYY-MM-DD)."
    ),
) -> None:
    """Rebuild Sheets CSV exports purely from existing yearly archives (offline)."""
    config = PipelineConfig()
    if data_dir is not None:
        config.data_dir = data_dir
    if lookback_days is not None:
        config.lookback_days = lookback_days

    as_of_date = date.fromisoformat(as_of) if as_of else None
    recent_count, summary_count = write_sheets_exports(
        archive_dir=config.archive_dir,
        recent_export_path=config.recent_export_path,
        ticker_summary_path=config.ticker_summary_path,
        lookback_days=config.lookback_days,
        as_of_date=as_of_date,
    )
    typer.echo(f"Exports rebuilt | recent_rows={recent_count} summary_tickers={summary_count}")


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
