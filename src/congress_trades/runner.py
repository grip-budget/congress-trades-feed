"""Pipeline orchestration tying connectors, state, normalization, archives, and exports together."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime

from congress_trades.config import PipelineConfig
from congress_trades.connectors.base import FilingParseResult, SourceConnector
from congress_trades.legislators import LegislatorLookup
from congress_trades.models import (
    Chamber,
    FallbackStatus,
    FilingStatus,
    ParseErrorRecord,
    TradeRecord,
)
from congress_trades.normalizer.pipeline import normalize_filing_trades
from congress_trades.state import StateManifest
from congress_trades.storage.archive import upsert_archive_trades, upsert_parse_errors
from congress_trades.storage.exports import write_sheets_exports


@dataclass(slots=True)
class IngestStats:
    indexed_filings: int = 0
    out_of_window_filings: int = 0
    skipped_filings: int = 0
    processed_filings: int = 0
    parsed_filings: int = 0
    error_filings: int = 0
    new_trades: int = 0
    recent_export_rows: int = 0
    summary_export_rows: int = 0


def run_ingest(
    *,
    config: PipelineConfig,
    connectors: Sequence[SourceConnector],
    years: Sequence[int],
    reprocess_errors: bool = False,
    min_parser_version: int | None = None,
    full_refresh: bool = False,
    min_disclosure_date: date | None = None,
    max_filings: int | None = None,
    as_of_date: date | None = None,
    legislators: LegislatorLookup | None = None,
) -> IngestStats:
    """Execute an incremental, checkpointed, idempotent ingestion and export run."""
    stats = IngestStats()
    manifest = StateManifest.load(config.state_manifest_path)
    lookup = legislators or LegislatorLookup.load(config.legislators_lookup_path)

    collected_trades: list[TradeRecord] = []
    replaced_filing_keys: set[tuple[Chamber, str]] = set()
    new_errors: list[ParseErrorRecord] = []
    resolved_error_keys: set[tuple[Chamber, str]] = set()
    dirty_manifest = False

    def flush_checkpoint(*, force_errors_file: bool = False) -> None:
        nonlocal dirty_manifest
        if collected_trades or replaced_filing_keys:
            upsert_archive_trades(
                config.archive_dir,
                collected_trades,
                replaced_filing_keys=replaced_filing_keys or None,
            )
            collected_trades.clear()
            replaced_filing_keys.clear()

        if (
            new_errors
            or resolved_error_keys
            or (force_errors_file and not config.parse_errors_path.exists())
        ):
            upsert_parse_errors(
                config.parse_errors_path,
                new_errors,
                resolved_keys=resolved_error_keys,
            )
            new_errors.clear()
            resolved_error_keys.clear()

        if dirty_manifest or not config.state_manifest_path.exists():
            manifest.save()
            dirty_manifest = False

    try:
        for connector in connectors:
            filings = connector.fetch_filing_index(years)
            stats.indexed_filings += len(filings)

            for filing in filings:
                if min_disclosure_date is not None and filing.disclosure_date < min_disclosure_date:
                    stats.out_of_window_filings += 1
                    continue

                if not manifest.should_process(
                    filing.chamber,
                    filing.filing_id,
                    reprocess_errors=reprocess_errors,
                    min_parser_version=min_parser_version,
                    full_refresh=full_refresh,
                ):
                    stats.skipped_filings += 1
                    continue

                if max_filings is not None and stats.processed_filings >= max_filings:
                    break

                previously_parsed = (
                    existing := manifest.get(filing.chamber, filing.filing_id)
                ) is not None and existing.status == FilingStatus.PARSED

                try:
                    result = connector.fetch_and_parse_filing(filing)
                except Exception as exc:
                    result = FilingParseResult(
                        filing=filing,
                        status=FilingStatus.PARSE_ERROR,
                        error_detail=f"{type(exc).__name__}: {exc}",
                    )

                stats.processed_filings += 1
                now_utc = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

                if result.status == FilingStatus.PARSED:
                    trades = normalize_filing_trades(filing, result.trades, legislators=lookup)
                    collected_trades.extend(trades)
                    if full_refresh or previously_parsed:
                        replaced_filing_keys.add((filing.chamber, filing.filing_id))
                    stats.parsed_filings += 1
                    stats.new_trades += len(trades)
                    resolved_error_keys.add((filing.chamber, filing.filing_id))
                    manifest.record(
                        filing,
                        status=FilingStatus.PARSED,
                        trade_count=len(trades),
                        content_sha256=result.content_sha256,
                        parser_version=config.parser_version,
                        processed_at_utc=now_utc,
                    )
                    dirty_manifest = True
                else:
                    stats.error_filings += 1
                    new_errors.append(
                        ParseErrorRecord(
                            chamber=filing.chamber,
                            filing_id=filing.filing_id,
                            filing_year=filing.filing_year,
                            politician_name=filing.politician_name,
                            disclosure_date=filing.disclosure_date,
                            error_type=result.status,
                            error_detail=result.error_detail or result.status.value,
                            page_count=result.page_count,
                            extracted_char_count=result.extracted_char_count,
                            source_url=filing.source_url,
                            detected_at_utc=now_utc,
                            fallback_status=FallbackStatus.PENDING,
                        )
                    )
                    manifest.record(
                        filing,
                        status=result.status,
                        trade_count=0,
                        content_sha256=result.content_sha256,
                        parser_version=config.parser_version,
                        processed_at_utc=now_utc,
                    )
                    dirty_manifest = True

                if (
                    config.checkpoint_interval > 0
                    and stats.processed_filings % config.checkpoint_interval == 0
                ):
                    flush_checkpoint()
    finally:
        flush_checkpoint(force_errors_file=True)

    recent_count, summary_count = write_sheets_exports(
        archive_dir=config.archive_dir,
        recent_export_path=config.recent_export_path,
        ticker_summary_path=config.ticker_summary_path,
        lookback_days=config.lookback_days,
        as_of_date=as_of_date,
        legislators=lookup,
    )
    stats.recent_export_rows = recent_count
    stats.summary_export_rows = summary_count
    return stats
