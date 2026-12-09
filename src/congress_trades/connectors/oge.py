"""Phase 3 optional connector stub for Executive Branch OGE Form 278-T filings (oge.gov)."""

from __future__ import annotations

from collections.abc import Sequence

from congress_trades.config import PipelineConfig
from congress_trades.connectors.base import FilingParseResult
from congress_trades.models import Chamber, FilingMeta


class OgeConnector:
    """Optional Phase 3 extension stub for OGE Form 278-T PDF disclosures."""

    def __init__(self, config: PipelineConfig) -> None:
        self.config = config

    @property
    def chamber(self) -> Chamber:
        return Chamber.EXECUTIVE

    def fetch_filing_index(self, years: Sequence[int]) -> list[FilingMeta]:
        raise NotImplementedError("OgeConnector is an optional Phase 3 extension (oge.gov).")

    def fetch_and_parse_filing(self, filing: FilingMeta) -> FilingParseResult:
        raise NotImplementedError("OgeConnector is an optional Phase 3 extension (oge.gov).")
