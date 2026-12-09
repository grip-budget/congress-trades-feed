"""Protocol interfaces for source connectors and optional OCR/LLM fallback extractors."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Protocol

from congress_trades.models import Chamber, FilingMeta, FilingStatus, RawTradeRow


class FallbackExtractor(Protocol):
    """Hook for optional OCR or local-LLM extraction of scanned/image-only PDFs."""

    def extract(self, pdf_bytes: bytes, filing: FilingMeta) -> list[RawTradeRow]:
        """Attempt to extract raw trade rows from an image-only PDF."""
        ...


class NoOpFallbackExtractor:
    """Default fallback extractor used in Phases 1-2 (routes scanned PDFs to parse_errors.csv)."""

    def extract(self, pdf_bytes: bytes, filing: FilingMeta) -> list[RawTradeRow]:
        return []


@dataclass(slots=True)
class FilingParseResult:
    """Result returned by a connector after fetching and parsing one filing."""

    filing: FilingMeta
    status: FilingStatus
    trades: list[RawTradeRow] = field(default_factory=list)
    content_sha256: str = ""
    page_count: int | None = None
    extracted_char_count: int | None = None
    error_detail: str | None = None


class SourceConnector(Protocol):
    """Unified interface implemented by House, Senate, and future OGE connectors."""

    @property
    def chamber(self) -> Chamber: ...

    def fetch_filing_index(self, years: Sequence[int]) -> list[FilingMeta]: ...

    def fetch_and_parse_filing(self, filing: FilingMeta) -> FilingParseResult: ...
