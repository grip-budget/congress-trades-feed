"""Modular source connectors for official government financial disclosure portals."""

from congress_trades.connectors.base import (
    FallbackExtractor,
    FilingParseResult,
    NoOpFallbackExtractor,
    SourceConnector,
)
from congress_trades.connectors.house import HouseConnector
from congress_trades.connectors.oge import OgeConnector
from congress_trades.connectors.senate import SenateConnector

__all__ = [
    "FallbackExtractor",
    "FilingParseResult",
    "HouseConnector",
    "NoOpFallbackExtractor",
    "OgeConnector",
    "SenateConnector",
    "SourceConnector",
]
