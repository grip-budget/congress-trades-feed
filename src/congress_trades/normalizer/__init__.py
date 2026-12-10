"""Normalization engine converting raw filing rows into canonical TradeRecords."""

from congress_trades.normalizer.amounts import ParsedAmount, parse_amount_range
from congress_trades.normalizer.assets import ParsedAsset, classify_and_extract_asset
from congress_trades.normalizer.flags import TradeFlags, derive_trade_flags
from congress_trades.normalizer.options import ParsedOption, extract_option_metadata
from congress_trades.normalizer.pipeline import (
    compute_trade_id,
    enrich_trade_record,
    normalize_filing_trades,
)

__all__ = [
    "ParsedAmount",
    "ParsedAsset",
    "ParsedOption",
    "TradeFlags",
    "classify_and_extract_asset",
    "compute_trade_id",
    "derive_trade_flags",
    "enrich_trade_record",
    "extract_option_metadata",
    "normalize_filing_trades",
    "parse_amount_range",
]
