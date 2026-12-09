"""Phase 2 placeholder connector for U.S. Senate eFD PTR filings (efdsearch.senate.gov)."""

from __future__ import annotations

from collections.abc import Sequence

from congress_trades.config import PipelineConfig
from congress_trades.connectors.base import FilingParseResult
from congress_trades.models import Chamber, FilingMeta


class SenateConnector:
    """Stub for Phase 2 Senate eFD CSRF + DataTables + HTML table connector."""

    def __init__(self, config: PipelineConfig) -> None:
        self.config = config

    @property
    def chamber(self) -> Chamber:
        return Chamber.SENATE

    def fetch_filing_index(self, years: Sequence[int]) -> list[FilingMeta]:
        raise NotImplementedError(
            "SenateConnector is scheduled for Phase 2 (efdsearch.senate.gov)."
        )

    def fetch_and_parse_filing(self, filing: FilingMeta) -> FilingParseResult:
        raise NotImplementedError(
            "SenateConnector is scheduled for Phase 2 (efdsearch.senate.gov)."
        )
