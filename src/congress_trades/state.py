"""Compact JSON state manifest for incremental, idempotent pipeline runs."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from congress_trades.models import Chamber, FilingMeta, FilingStateEntry, FilingStatus

# Transient failures (rate limits, 5xx, parser exceptions) auto-retry on the next run.
TRANSIENT_ERROR_STATUSES: frozenset[FilingStatus] = frozenset(
    {
        FilingStatus.HTTP_ERROR,
        FilingStatus.PARSE_ERROR,
    }
)

# Permanent/image-only filings are skipped during daily runs unless explicitly reprocessed.
RETRYABLE_STATUSES: frozenset[FilingStatus] = frozenset(
    {
        FilingStatus.SCANNED_PDF,
        FilingStatus.PAPER_FILING,
        FilingStatus.EMPTY_TABLES,
        FilingStatus.HTTP_ERROR,
        FilingStatus.PARSE_ERROR,
    }
)


def make_state_key(chamber: Chamber, filing_id: str) -> str:
    return f"{chamber.value}:{filing_id}"


class StateManifest:
    """Manages data/state/processed_filings.json without bloating Git."""

    def __init__(self, path: Path, entries: dict[str, FilingStateEntry] | None = None) -> None:
        self.path = path
        self.entries: dict[str, FilingStateEntry] = entries or {}

    @classmethod
    def load(cls, path: Path) -> StateManifest:
        if not path.exists():
            return cls(path=path, entries={})
        raw = json.loads(path.read_text(encoding="utf-8"))
        entries = {key: FilingStateEntry.model_validate(val) for key, val in raw.items()}
        return cls(path=path, entries=entries)

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            key: self.entries[key].model_dump(mode="json") for key in sorted(self.entries.keys())
        }
        tmp_path = self.path.with_suffix(f"{self.path.suffix}.tmp")
        tmp_path.write_text(
            json.dumps(payload, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        tmp_path.replace(self.path)

    def get(self, chamber: Chamber, filing_id: str) -> FilingStateEntry | None:
        return self.entries.get(make_state_key(chamber, filing_id))

    def should_process(
        self,
        chamber: Chamber,
        filing_id: str,
        *,
        reprocess_errors: bool = False,
        min_parser_version: int | None = None,
        full_refresh: bool = False,
    ) -> bool:
        if full_refresh:
            return True
        existing = self.get(chamber, filing_id)
        if existing is None:
            return True
        if existing.status in TRANSIENT_ERROR_STATUSES:
            return True
        if reprocess_errors and existing.status in RETRYABLE_STATUSES:
            return True
        return min_parser_version is not None and existing.parser_version < min_parser_version

    def record(
        self,
        filing: FilingMeta,
        *,
        status: FilingStatus,
        trade_count: int,
        content_sha256: str,
        parser_version: int,
        processed_at_utc: str | None = None,
    ) -> None:
        timestamp = processed_at_utc or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.entries[make_state_key(filing.chamber, filing.filing_id)] = FilingStateEntry(
            filing_year=filing.filing_year,
            disclosure_date=filing.disclosure_date.isoformat(),
            status=status,
            trade_count=trade_count,
            content_sha256=content_sha256,
            parser_version=parser_version,
            processed_at_utc=timestamp,
        )
