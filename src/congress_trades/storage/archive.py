"""Yearly CSV archive partitioning, deduplication, and parse error logging."""

from __future__ import annotations

import csv
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path

from congress_trades.models import (
    PARSE_ERROR_CSV_COLUMNS,
    TRADE_CSV_COLUMNS,
    Chamber,
    ParseErrorRecord,
    TradeRecord,
)


def trade_sort_key(record: TradeRecord) -> tuple[int, int, str]:
    """Deterministic sort key: disclosure_date DESC, transaction_date DESC, trade_id ASC."""
    disc_ord = record.disclosure_date.toordinal()
    tx_ord = record.transaction_date.toordinal() if record.transaction_date else 0
    return (-disc_ord, -tx_ord, record.trade_id)


def parse_error_sort_key(record: ParseErrorRecord) -> tuple[int, str, str]:
    """Deterministic sort key: disclosure_date DESC, chamber ASC, filing_id ASC."""
    return (-record.disclosure_date.toordinal(), record.chamber.value, record.filing_id)


def write_csv_rows(
    path: Path,
    columns: tuple[str, ...],
    rows: Iterable[dict[str, str]],
) -> int:
    """Write UTF-8 LF CSV with minimal quoting and deterministic headers."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(f"{path.suffix}.tmp")
    count = 0
    with tmp_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(
            fh,
            fieldnames=list(columns),
            extrasaction="ignore",
            lineterminator="\n",
            quoting=csv.QUOTE_MINIMAL,
        )
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
            count += 1
    tmp_path.replace(path)
    return count


def load_trades_csv(path: Path) -> list[TradeRecord]:
    if not path.exists():
        return []
    records: list[TradeRecord] = []
    with path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            if not row.get("trade_id"):
                continue
            records.append(TradeRecord.from_csv_row(row))
    return records


def load_all_archive_trades(archive_dir: Path) -> list[TradeRecord]:
    """Load and deduplicate all trades across data/archive/trades_*.csv."""
    if not archive_dir.exists():
        return []
    by_id: dict[str, TradeRecord] = {}
    for csv_path in sorted(archive_dir.glob("trades_*.csv")):
        for rec in load_trades_csv(csv_path):
            by_id[rec.trade_id] = rec
    return sorted(by_id.values(), key=trade_sort_key)


def upsert_archive_trades(
    archive_dir: Path,
    new_trades: Iterable[TradeRecord],
    *,
    replaced_filing_keys: set[tuple[Chamber, str]] | None = None,
) -> dict[int, int]:
    """Upsert normalized trades into yearly partition CSVs keyed by trade_id."""
    grouped: dict[int, list[TradeRecord]] = defaultdict(list)
    for trade in new_trades:
        grouped[trade.partition_year].append(trade)

    target_years: set[int] = set(grouped.keys())
    if replaced_filing_keys and archive_dir.exists():
        for csv_path in archive_dir.glob("trades_*.csv"):
            suffix = csv_path.stem.removeprefix("trades_")
            if suffix.isdigit():
                target_years.add(int(suffix))

    written_counts: dict[int, int] = {}
    for year in sorted(target_years):
        partition_path = archive_dir / f"trades_{year}.csv"
        existing_rows = load_trades_csv(partition_path)
        existing = {
            rec.trade_id: rec
            for rec in existing_rows
            if not replaced_filing_keys or (rec.chamber, rec.filing_id) not in replaced_filing_keys
        }
        trades = grouped.get(year, [])
        if not trades and len(existing) == len(existing_rows):
            continue
        for trade in trades:
            existing[trade.trade_id] = trade
        ordered = sorted(existing.values(), key=trade_sort_key)
        written_counts[year] = write_csv_rows(
            partition_path,
            TRADE_CSV_COLUMNS,
            (rec.to_csv_row() for rec in ordered),
        )
    return written_counts


def load_parse_errors(path: Path) -> list[ParseErrorRecord]:
    if not path.exists():
        return []
    records: list[ParseErrorRecord] = []
    with path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            if not row.get("filing_id"):
                continue
            records.append(ParseErrorRecord.from_csv_row(row))
    return records


def upsert_parse_errors(
    path: Path,
    new_errors: Iterable[ParseErrorRecord],
    *,
    resolved_keys: set[tuple[Chamber, str]] | None = None,
) -> int:
    """Upsert parse errors by (chamber, filing_id) and optionally remove resolved entries."""
    existing: dict[tuple[Chamber, str], ParseErrorRecord] = {
        (rec.chamber, rec.filing_id): rec for rec in load_parse_errors(path)
    }
    if resolved_keys:
        for key in resolved_keys:
            existing.pop(key, None)

    for err in new_errors:
        existing[(err.chamber, err.filing_id)] = err

    ordered = sorted(existing.values(), key=parse_error_sort_key)
    return write_csv_rows(
        path,
        PARSE_ERROR_CSV_COLUMNS,
        (rec.to_csv_row() for rec in ordered),
    )
