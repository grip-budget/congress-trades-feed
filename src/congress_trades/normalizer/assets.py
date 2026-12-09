"""Ticker hygiene and asset classification for congressional disclosures."""

from __future__ import annotations

import re
from dataclasses import dataclass

from congress_trades.models import AssetType, TickerStatus

# Matches standard US equity/ETF ticker symbols such as AAPL, NVDA, BRK.B, BF-B.
_TICKER_RE = re.compile(r"^[A-Z]{1,5}([.-][A-Z]{1,2})?$")

# Matches parenthesized tokens like "(NVDA)" or "(BRK.B)" inside House asset strings.
_PAREN_TICKER_RE = re.compile(r"\(([A-Za-z0-9._\-/\s]{1,12})\)")

# Matches House PTR 2-letter asset class codes in square brackets, e.g. "[ST]", "[OP]".
_HOUSE_CODE_RE = re.compile(r"\[([A-Z]{2})\]")

_PLACEHOLDER_TOKENS: frozenset[str] = frozenset(
    {
        "",
        "--",
        "-",
        "N/A",
        "NA",
        "NONE",
        "NULL",
        "TBD",
        "UNKNOWN",
        "VARIOUS",
        "OTHER",
        "CASH",
        "USD",
        "LLC",
        "INC",
        "CORP",
        "LP",
        "LTD",
        "PLC",
        "ETF",
        "FUND",
        "BOND",
        "BONDS",
        "NOTE",
        "NOTES",
        "BILL",
        "BILLS",
        "CALL",
        "PUT",
        "OPT",
        "SP",
        "JT",
        "DC",
        "SELF",
        "NEW",
        "PART",
        "FULL",
    }
)

_HOUSE_CODE_MAP: dict[str, AssetType] = {
    "ST": AssetType.STOCK,
    "OP": AssetType.OPTION,
    "EF": AssetType.ETF,
    "CS": AssetType.CORPORATE_BOND,
    "GS": AssetType.TREASURY,
    "MN": AssetType.MUNICIPAL_BOND,
    "MF": AssetType.MUTUAL_FUND,
    "HN": AssetType.PRIVATE_FUND,
    "OL": AssetType.PRIVATE_FUND,
    "PE": AssetType.PRIVATE_FUND,
    "HE": AssetType.PRIVATE_FUND,
    "CT": AssetType.CRYPTO,
    "OT": AssetType.OTHER,
    "PS": AssetType.STOCK,
    "RE": AssetType.OTHER,
    "DC": AssetType.MUTUAL_FUND,
}

_PUBLIC_TICKER_ASSET_TYPES: frozenset[AssetType] = frozenset(
    {
        AssetType.STOCK,
        AssetType.ETF,
        AssetType.OPTION,
        AssetType.MUTUAL_FUND,
    }
)


@dataclass(frozen=True, slots=True)
class ParsedAsset:
    ticker: str
    ticker_status: TickerStatus
    asset_type: AssetType
    cleaned_description: str


def _classify_asset_type(
    description: str,
    asset_code_raw: str,
    *,
    is_option_hint: bool = False,
) -> AssetType:
    if is_option_hint:
        return AssetType.OPTION

    code = asset_code_raw.strip().strip("[]").upper()
    if not code:
        code_match = _HOUSE_CODE_RE.search(description)
        if code_match:
            code = code_match.group(1)

    lowered = description.lower()
    code_lower = asset_code_raw.strip().lower()

    # Keyword overrides for specific instrument types.
    if any(k in lowered for k in ("call option", "put option", "stock option")) or (
        "option" in code_lower
    ):
        return AssetType.OPTION
    if (
        any(k in lowered for k in (" etf", "exchange traded fund", "ishares ", "spdr "))
        or "etf" in code_lower
    ):
        return AssetType.ETF
    if any(
        k in lowered
        for k in (
            "u.s. treasury",
            "us treasury",
            "treasury bill",
            "treasury note",
            "treasury bond",
            "t-bill",
            "t-note",
            "ust ",
        )
    ):
        return AssetType.TREASURY
    if (
        any(
            k in lowered
            for k in (
                "municipal",
                "muni bond",
                "g.o. bond",
                "go bd",
                "go bds",
                "gen oblig",
                "general obligation",
                "revenue bond",
                "rev bd",
                "school district",
                "cmnty sch",
                "reorg no",
                "water authority",
                "housing authority",
            )
        )
        or "municipal" in code_lower
    ):
        return AssetType.MUNICIPAL_BOND
    if (
        any(
            k in lowered
            for k in (
                "corporate bond",
                "senior notes",
                "subordinated notes",
                "medium term note",
                "debenture",
                "% due ",
            )
        )
        or "corporate bond" in code_lower
    ):
        return AssetType.CORPORATE_BOND
    if (
        any(k in lowered for k in ("bitcoin", "ethereum", "cryptocurrency", "crypto ", "solana"))
        or "crypto" in code_lower
    ):
        return AssetType.CRYPTO
    if (
        any(
            k in lowered
            for k in (
                "private equity",
                "hedge fund",
                "venture capital",
                "partners, l.p.",
                "partners lp",
                "fund lp",
                "fund, l.p.",
                "non-public",
                "private fund",
            )
        )
        or "non-public" in code_lower
    ):
        return AssetType.PRIVATE_FUND
    if (
        any(k in lowered for k in ("mutual fund", "index fund", "money market"))
        or "mutual fund" in code_lower
    ):
        return AssetType.MUTUAL_FUND

    if code in _HOUSE_CODE_MAP:
        return _HOUSE_CODE_MAP[code]

    if "stock" in code_lower or "common stock" in lowered or "class a" in lowered:
        return AssetType.STOCK
    if "bond" in lowered or "notes" in lowered:
        return AssetType.CORPORATE_BOND

    return AssetType.OTHER


def _is_valid_ticker(candidate: str) -> bool:
    if candidate in _PLACEHOLDER_TOKENS:
        return False
    return bool(_TICKER_RE.fullmatch(candidate))


_LEADING_TICKER_RE = re.compile(r"^([A-Z]{1,5}(?:[.-][A-Z]{1,2})?)\s*(?:-|\u2013|\u2014)\s+\S")


def _extract_ticker_from_description(
    description: str,
    *,
    allow_leading_ticker: bool = False,
) -> tuple[str | None, bool]:
    """Return (candidate_or_None, had_dirty_candidate) from description tokens."""
    matches = _PAREN_TICKER_RE.findall(description)
    if matches:
        # Prefer the rightmost valid parenthesized ticker, as House format places
        # "(TICKER)" right before "[ST]" / "[OP]" at the end of the asset name.
        for raw_token in reversed(matches):
            token = raw_token.strip().upper().lstrip("$")
            if _is_valid_ticker(token):
                return (token, False)

    if allow_leading_ticker:
        lead_match = _LEADING_TICKER_RE.match(description)
        if lead_match:
            token = lead_match.group(1).strip().upper()
            if _is_valid_ticker(token):
                return (token, False)

    # Check if any parenthesized token looks like a malformed ticker (not ordinary prose).
    for raw_token in reversed(matches):
        token = raw_token.strip().upper()
        if token in _PLACEHOLDER_TOKENS:
            continue
        if len(token.split()) == 1 and any(ch.isdigit() for ch in token):
            return (None, True)
    return (None, False)


def classify_and_extract_asset(
    asset_raw: str,
    *,
    asset_code_raw: str = "",
    ticker_raw: str = "",
    is_option_hint: bool = False,
) -> ParsedAsset:
    """Classify asset type and extract/validate a clean ticker without failing the run."""
    cleaned_desc = " ".join(asset_raw.replace("\r", " ").replace("\n", " ").split()).strip()
    asset_type = _classify_asset_type(
        cleaned_desc,
        asset_code_raw,
        is_option_hint=is_option_hint,
    )

    explicit_raw = ticker_raw.strip().upper().lstrip("$")
    if explicit_raw and explicit_raw not in _PLACEHOLDER_TOKENS:
        if _is_valid_ticker(explicit_raw):
            return ParsedAsset(
                ticker=explicit_raw,
                ticker_status=TickerStatus.VALID,
                asset_type=asset_type,
                cleaned_description=cleaned_desc,
            )
        return ParsedAsset(
            ticker="",
            ticker_status=TickerStatus.DIRTY,
            asset_type=asset_type,
            cleaned_description=cleaned_desc,
        )

    extracted, had_dirty = _extract_ticker_from_description(
        cleaned_desc,
        allow_leading_ticker=asset_type in _PUBLIC_TICKER_ASSET_TYPES,
    )
    if extracted is not None:
        return ParsedAsset(
            ticker=extracted,
            ticker_status=TickerStatus.VALID,
            asset_type=asset_type,
            cleaned_description=cleaned_desc,
        )
    if had_dirty:
        return ParsedAsset(
            ticker="",
            ticker_status=TickerStatus.DIRTY,
            asset_type=asset_type,
            cleaned_description=cleaned_desc,
        )

    if asset_type in _PUBLIC_TICKER_ASSET_TYPES:
        return ParsedAsset(
            ticker="",
            ticker_status=TickerStatus.UNMAPPED,
            asset_type=asset_type,
            cleaned_description=cleaned_desc,
        )

    return ParsedAsset(
        ticker="",
        ticker_status=TickerStatus.MISSING,
        asset_type=asset_type,
        cleaned_description=cleaned_desc,
    )
