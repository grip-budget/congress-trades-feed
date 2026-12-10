"""Strict Pydantic v2 data models and CSV schema contracts."""

from __future__ import annotations

from datetime import date
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class Chamber(StrEnum):
    HOUSE = "house"
    SENATE = "senate"
    EXECUTIVE = "executive"


class OwnerType(StrEnum):
    SELF = "self"
    SPOUSE = "spouse"
    JOINT = "joint"
    CHILD = "child"
    UNKNOWN = "unknown"


class TransactionType(StrEnum):
    PURCHASE = "purchase"
    SALE_FULL = "sale_full"
    SALE_PARTIAL = "sale_partial"
    EXCHANGE = "exchange"
    OTHER = "other"


class TickerStatus(StrEnum):
    VALID = "valid"
    MISSING = "missing"
    UNMAPPED = "unmapped"
    DIRTY = "dirty"


class AssetType(StrEnum):
    STOCK = "stock"
    ETF = "etf"
    OPTION = "option"
    CORPORATE_BOND = "corporate_bond"
    MUNICIPAL_BOND = "municipal_bond"
    TREASURY = "treasury"
    MUTUAL_FUND = "mutual_fund"
    PRIVATE_FUND = "private_fund"
    CRYPTO = "crypto"
    OTHER = "other"


class OptionType(StrEnum):
    CALL = "call"
    PUT = "put"


class FilingStatus(StrEnum):
    PARSED = "parsed"
    SCANNED_PDF = "scanned_pdf"
    PAPER_FILING = "paper_filing"
    EMPTY_TABLES = "empty_tables"
    HTTP_ERROR = "http_error"
    PARSE_ERROR = "parse_error"


class FallbackStatus(StrEnum):
    PENDING = "pending"
    RESOLVED = "resolved"
    SKIPPED = "skipped"


TRADE_CSV_COLUMNS: tuple[str, ...] = (
    "trade_id",
    "filing_id",
    "chamber",
    "politician_name",
    "party",
    "state",
    "owner",
    "transaction_date",
    "disclosure_date",
    "reporting_lag_days",
    "transaction_type",
    "ticker",
    "ticker_status",
    "asset_description",
    "asset_type",
    "is_option",
    "option_type",
    "strike_price",
    "expiration_date",
    "amount_raw",
    "amount_min",
    "amount_max",
    "amount_midpoint",
    "comment",
    "source_url",
    # Columns Z-AB (derived trade flags and canonical legislator ID)
    "is_drip",
    "is_managed_account",
    "bioguide_id",
)

TICKER_SUMMARY_CSV_COLUMNS: tuple[str, ...] = (
    # Columns A-Y (strictly preserved for backwards compatibility)
    "ticker",
    "asset_type_primary",
    "trades_30d",
    "buy_count_30d",
    "sell_count_30d",
    "net_volume_30d",
    "trades_90d",
    "buy_count_90d",
    "sell_count_90d",
    "net_volume_90d",
    "trades_365d",
    "buy_count_365d",
    "sell_count_365d",
    "buy_volume_365d",
    "sell_volume_365d",
    "net_volume_365d",
    "option_trade_count_365d",
    "unique_politicians_30d",
    "unique_politicians_90d",
    "unique_politicians_365d",
    "unique_buyers_365d",
    "unique_sellers_365d",
    "latest_transaction_date",
    "latest_disclosure_date",
    "as_of_date",
    # Columns Z-AF (2-year / 730-day rolling metrics)
    "trades_730d",
    "buy_count_730d",
    "sell_count_730d",
    "buy_volume_730d",
    "sell_volume_730d",
    "net_volume_730d",
    "unique_politicians_730d",
)

PARSE_ERROR_CSV_COLUMNS: tuple[str, ...] = (
    "chamber",
    "filing_id",
    "filing_year",
    "politician_name",
    "disclosure_date",
    "error_type",
    "error_detail",
    "page_count",
    "extracted_char_count",
    "source_url",
    "detected_at_utc",
    "fallback_status",
)


def format_number(value: int | float | None) -> str:
    """Format numeric values cleanly for Google Sheets with no commas or currency symbols."""
    if value is None:
        return ""
    if isinstance(value, int):
        return str(value)
    rounded = round(value, 4)
    if rounded.is_integer():
        return str(int(rounded))
    return f"{rounded:.4f}".rstrip("0").rstrip(".")


def sanitize_sheet_text(value: str) -> str:
    """Collapse whitespace, strip null bytes, and guard against spreadsheet formula injection."""
    cleaned = value.replace("\x00", "").replace("\r", " ").replace("\n", " ")
    collapsed = " ".join(cleaned.split()).strip()
    if collapsed and collapsed[0] in ("=", "+", "-", "@"):
        return f"'{collapsed}"
    return collapsed


class FilingMeta(BaseModel):
    """Metadata describing a single PTR filing from an official index."""

    model_config = ConfigDict(extra="forbid")

    chamber: Chamber
    filing_id: str
    filing_year: int
    politician_name: str
    disclosure_date: date
    source_url: str
    state_hint: str = ""
    party_hint: str = ""
    raw_metadata: dict[str, Any] = Field(default_factory=dict)


class RawTradeRow(BaseModel):
    """Connector-extracted raw trade row prior to shared normalization."""

    model_config = ConfigDict(extra="forbid")

    owner_raw: str = ""
    asset_raw: str
    asset_code_raw: str = ""
    ticker_raw: str = ""
    transaction_type_raw: str = ""
    transaction_date_raw: str = ""
    notification_date_raw: str = ""
    amount_raw: str = ""
    comment_raw: str = ""


class TradeRecord(BaseModel):
    """Canonical normalized trade row matching TRADE_CSV_COLUMNS."""

    model_config = ConfigDict(extra="forbid")

    trade_id: str
    filing_id: str
    chamber: Chamber
    politician_name: str
    party: str = ""
    state: str = ""
    owner: OwnerType = OwnerType.UNKNOWN
    transaction_date: date | None = None
    disclosure_date: date
    reporting_lag_days: int | None = None
    transaction_type: TransactionType = TransactionType.OTHER
    ticker: str = ""
    ticker_status: TickerStatus = TickerStatus.MISSING
    asset_description: str
    asset_type: AssetType = AssetType.OTHER
    is_option: bool = False
    option_type: OptionType | None = None
    strike_price: float | None = None
    expiration_date: date | None = None
    amount_raw: str = ""
    amount_min: int | None = None
    amount_max: int | None = None
    amount_midpoint: float | None = None
    comment: str = ""
    source_url: str
    is_drip: bool = False
    is_managed_account: bool = False
    bioguide_id: str = ""

    @property
    def partition_year(self) -> int:
        """Partition archives by transaction_year, falling back to disclosure_year."""
        if self.transaction_date is not None:
            return self.transaction_date.year
        return self.disclosure_date.year

    def to_csv_row(self) -> dict[str, str]:
        return {
            "trade_id": self.trade_id,
            "filing_id": self.filing_id,
            "chamber": self.chamber.value,
            "politician_name": sanitize_sheet_text(self.politician_name),
            "party": self.party,
            "state": self.state,
            "owner": self.owner.value,
            "transaction_date": self.transaction_date.isoformat() if self.transaction_date else "",
            "disclosure_date": self.disclosure_date.isoformat(),
            "reporting_lag_days": (
                str(self.reporting_lag_days) if self.reporting_lag_days is not None else ""
            ),
            "transaction_type": self.transaction_type.value,
            "ticker": self.ticker,
            "ticker_status": self.ticker_status.value,
            "asset_description": sanitize_sheet_text(self.asset_description),
            "asset_type": self.asset_type.value,
            "is_option": "TRUE" if self.is_option else "FALSE",
            "option_type": self.option_type.value if self.option_type else "",
            "strike_price": format_number(self.strike_price),
            "expiration_date": self.expiration_date.isoformat() if self.expiration_date else "",
            "amount_raw": sanitize_sheet_text(self.amount_raw),
            "amount_min": format_number(self.amount_min),
            "amount_max": format_number(self.amount_max),
            "amount_midpoint": format_number(self.amount_midpoint),
            "comment": sanitize_sheet_text(self.comment),
            "source_url": self.source_url,
            "is_drip": "TRUE" if self.is_drip else "FALSE",
            "is_managed_account": "TRUE" if self.is_managed_account else "FALSE",
            "bioguide_id": self.bioguide_id,
        }

    @classmethod
    def from_csv_row(cls, row: dict[str, str]) -> TradeRecord:
        return cls(
            trade_id=row["trade_id"],
            filing_id=row["filing_id"],
            chamber=Chamber(row["chamber"]),
            politician_name=row["politician_name"],
            party=row.get("party", ""),
            state=row.get("state", ""),
            owner=OwnerType(row["owner"]) if row.get("owner") else OwnerType.UNKNOWN,
            transaction_date=(
                date.fromisoformat(row["transaction_date"]) if row.get("transaction_date") else None
            ),
            disclosure_date=date.fromisoformat(row["disclosure_date"]),
            reporting_lag_days=(
                int(row["reporting_lag_days"]) if row.get("reporting_lag_days") else None
            ),
            transaction_type=(
                TransactionType(row["transaction_type"])
                if row.get("transaction_type")
                else TransactionType.OTHER
            ),
            ticker=row.get("ticker", ""),
            ticker_status=(
                TickerStatus(row["ticker_status"])
                if row.get("ticker_status")
                else TickerStatus.MISSING
            ),
            asset_description=row.get("asset_description", ""),
            asset_type=AssetType(row["asset_type"]) if row.get("asset_type") else AssetType.OTHER,
            is_option=row.get("is_option", "").upper() == "TRUE",
            option_type=OptionType(row["option_type"]) if row.get("option_type") else None,
            strike_price=float(row["strike_price"]) if row.get("strike_price") else None,
            expiration_date=(
                date.fromisoformat(row["expiration_date"]) if row.get("expiration_date") else None
            ),
            amount_raw=row.get("amount_raw", ""),
            amount_min=int(row["amount_min"]) if row.get("amount_min") else None,
            amount_max=int(row["amount_max"]) if row.get("amount_max") else None,
            amount_midpoint=float(row["amount_midpoint"]) if row.get("amount_midpoint") else None,
            comment=row.get("comment", ""),
            source_url=row["source_url"],
            is_drip=row.get("is_drip", "").upper() == "TRUE",
            is_managed_account=row.get("is_managed_account", "").upper() == "TRUE",
            bioguide_id=row.get("bioguide_id", ""),
        )


class TickerSummaryRecord(BaseModel):
    """Per-ticker 30/90/365/730-day rollup matching TICKER_SUMMARY_CSV_COLUMNS."""

    model_config = ConfigDict(extra="forbid")

    ticker: str
    asset_type_primary: AssetType
    trades_30d: int
    buy_count_30d: int
    sell_count_30d: int
    net_volume_30d: float
    trades_90d: int
    buy_count_90d: int
    sell_count_90d: int
    net_volume_90d: float
    trades_365d: int
    buy_count_365d: int
    sell_count_365d: int
    buy_volume_365d: float
    sell_volume_365d: float
    net_volume_365d: float
    option_trade_count_365d: int
    unique_politicians_30d: int
    unique_politicians_90d: int
    unique_politicians_365d: int
    unique_buyers_365d: int
    unique_sellers_365d: int
    latest_transaction_date: date | None
    latest_disclosure_date: date
    as_of_date: date
    trades_730d: int = 0
    buy_count_730d: int = 0
    sell_count_730d: int = 0
    buy_volume_730d: float = 0.0
    sell_volume_730d: float = 0.0
    net_volume_730d: float = 0.0
    unique_politicians_730d: int = 0

    def to_csv_row(self) -> dict[str, str]:
        return {
            "ticker": self.ticker,
            "asset_type_primary": self.asset_type_primary.value,
            "trades_30d": str(self.trades_30d),
            "buy_count_30d": str(self.buy_count_30d),
            "sell_count_30d": str(self.sell_count_30d),
            "net_volume_30d": format_number(self.net_volume_30d),
            "trades_90d": str(self.trades_90d),
            "buy_count_90d": str(self.buy_count_90d),
            "sell_count_90d": str(self.sell_count_90d),
            "net_volume_90d": format_number(self.net_volume_90d),
            "trades_365d": str(self.trades_365d),
            "buy_count_365d": str(self.buy_count_365d),
            "sell_count_365d": str(self.sell_count_365d),
            "buy_volume_365d": format_number(self.buy_volume_365d),
            "sell_volume_365d": format_number(self.sell_volume_365d),
            "net_volume_365d": format_number(self.net_volume_365d),
            "option_trade_count_365d": str(self.option_trade_count_365d),
            "unique_politicians_30d": str(self.unique_politicians_30d),
            "unique_politicians_90d": str(self.unique_politicians_90d),
            "unique_politicians_365d": str(self.unique_politicians_365d),
            "unique_buyers_365d": str(self.unique_buyers_365d),
            "unique_sellers_365d": str(self.unique_sellers_365d),
            "latest_transaction_date": (
                self.latest_transaction_date.isoformat() if self.latest_transaction_date else ""
            ),
            "latest_disclosure_date": self.latest_disclosure_date.isoformat(),
            "as_of_date": self.as_of_date.isoformat(),
            "trades_730d": str(self.trades_730d),
            "buy_count_730d": str(self.buy_count_730d),
            "sell_count_730d": str(self.sell_count_730d),
            "buy_volume_730d": format_number(self.buy_volume_730d),
            "sell_volume_730d": format_number(self.sell_volume_730d),
            "net_volume_730d": format_number(self.net_volume_730d),
            "unique_politicians_730d": str(self.unique_politicians_730d),
        }


class ParseErrorRecord(BaseModel):
    """Audit record for scanned PDFs, empty tables, or failed downloads."""

    model_config = ConfigDict(extra="forbid")

    chamber: Chamber
    filing_id: str
    filing_year: int
    politician_name: str
    disclosure_date: date
    error_type: FilingStatus
    error_detail: str
    page_count: int | None = None
    extracted_char_count: int | None = None
    source_url: str
    detected_at_utc: str
    fallback_status: FallbackStatus = FallbackStatus.PENDING

    def to_csv_row(self) -> dict[str, str]:
        return {
            "chamber": self.chamber.value,
            "filing_id": self.filing_id,
            "filing_year": str(self.filing_year),
            "politician_name": sanitize_sheet_text(self.politician_name),
            "disclosure_date": self.disclosure_date.isoformat(),
            "error_type": self.error_type.value,
            "error_detail": sanitize_sheet_text(self.error_detail),
            "page_count": str(self.page_count) if self.page_count is not None else "",
            "extracted_char_count": (
                str(self.extracted_char_count) if self.extracted_char_count is not None else ""
            ),
            "source_url": self.source_url,
            "detected_at_utc": self.detected_at_utc,
            "fallback_status": self.fallback_status.value,
        }

    @classmethod
    def from_csv_row(cls, row: dict[str, str]) -> ParseErrorRecord:
        return cls(
            chamber=Chamber(row["chamber"]),
            filing_id=row["filing_id"],
            filing_year=int(row["filing_year"]),
            politician_name=row["politician_name"],
            disclosure_date=date.fromisoformat(row["disclosure_date"]),
            error_type=FilingStatus(row["error_type"]),
            error_detail=row.get("error_detail", ""),
            page_count=int(row["page_count"]) if row.get("page_count") else None,
            extracted_char_count=(
                int(row["extracted_char_count"]) if row.get("extracted_char_count") else None
            ),
            source_url=row["source_url"],
            detected_at_utc=row["detected_at_utc"],
            fallback_status=(
                FallbackStatus(row["fallback_status"])
                if row.get("fallback_status")
                else FallbackStatus.PENDING
            ),
        )


class FilingStateEntry(BaseModel):
    """Compact state entry stored in data/state/processed_filings.json."""

    model_config = ConfigDict(extra="forbid")

    filing_year: int
    disclosure_date: str
    status: FilingStatus
    trade_count: int = 0
    content_sha256: str = ""
    parser_version: int = 1
    processed_at_utc: str
