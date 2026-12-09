"""Option derivative metadata parser (call/put, strike price, expiration date)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime

from congress_trades.models import OptionType

_OPTION_SIGNAL_RE = re.compile(
    r"\b(?:call\s+options?|put\s+options?|stock\s+options?|strike\s+price|"
    r"purchased\s+\d+\s+(?:call|put)s?|sold\s+\d+\s+(?:call|put)s?|"
    r"exercised\s+\d+\s+(?:call|put)s?|exp\.?\s*\d{1,2}/\d{1,2}/\d{2,4})\b",
    re.IGNORECASE,
)
_CALL_RE = re.compile(r"\bcalls?\b", re.IGNORECASE)
_PUT_RE = re.compile(r"\bputs?\b", re.IGNORECASE)

_STRIKE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"strike(?:\s+price)?(?:\s+of)?\s*[:=@]?\s*\$?\s*([0-9][0-9,]*(?:\.[0-9]+)?)",
        re.IGNORECASE,
    ),
    re.compile(
        r"@\s*\$?\s*([0-9][0-9,]*(?:\.[0-9]+)?)\s*(?:strike|call|put)?",
        re.IGNORECASE,
    ),
    re.compile(
        r"\$\s*([0-9][0-9,]*(?:\.[0-9]+)?)\s*(?:strike|calls?|puts?)",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:calls?|puts?)\s*(?:at|@)?\s*\$\s*([0-9][0-9,]*(?:\.[0-9]+)?)",
        re.IGNORECASE,
    ),
)

_EXP_NUMERIC_RE = re.compile(
    r"(?:exp(?:iration)?(?:\s+date)?(?:\s+of)?|expires?)\s*[:.]?\s*"
    r"(\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{2,4})",
    re.IGNORECASE,
)
_EXP_TEXT_DATE_RE = re.compile(
    r"(?:exp(?:iration)?(?:\s+date)?(?:\s+of)?|expires?)\s*[:.]?\s*"
    r"([A-Za-z]{3,9}\.?\s+\d{1,2},?\s+\d{4})",
    re.IGNORECASE,
)
_ANY_NUMERIC_DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{2,4})\b")
_ANY_TEXT_DATE_RE = re.compile(
    r"\b((?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2},?\s+\d{4})\b",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class ParsedOption:
    is_option: bool
    option_type: OptionType | None
    strike_price: float | None
    expiration_date: date | None


def _parse_date_token(token: str) -> date | None:
    cleaned = token.strip().replace("Sept.", "Sep").replace("Sept ", "Sep ").replace(".", "")
    formats = (
        "%Y-%m-%d",
        "%m/%d/%Y",
        "%m/%d/%y",
        "%b %d, %Y",
        "%b %d %Y",
        "%B %d, %Y",
        "%B %d %Y",
    )
    for fmt in formats:
        try:
            return datetime.strptime(cleaned, fmt).date()
        except ValueError:
            continue
    return None


def extract_option_metadata(
    asset_description: str,
    *,
    comment: str = "",
    asset_code_raw: str = "",
) -> ParsedOption:
    """Detect options and parse call/put, strike price, and expiration date."""
    combined = f"{asset_description} {comment}".strip()
    code = asset_code_raw.strip().strip("[]").upper()
    is_option = (
        code == "OP"
        or "[OP]" in asset_description.upper()
        or "option" in asset_code_raw.lower()
        or bool(_OPTION_SIGNAL_RE.search(combined))
    )
    if not is_option:
        return ParsedOption(False, None, None, None)

    has_call = bool(_CALL_RE.search(combined))
    has_put = bool(_PUT_RE.search(combined))
    option_type: OptionType | None = None
    if has_call and not has_put:
        option_type = OptionType.CALL
    elif has_put and not has_call:
        option_type = OptionType.PUT

    strike_price: float | None = None
    for pattern in _STRIKE_PATTERNS:
        match = pattern.search(combined)
        if match:
            try:
                strike_price = float(match.group(1).replace(",", ""))
                break
            except ValueError:
                continue

    expiration_date: date | None = None
    for pattern in (_EXP_NUMERIC_RE, _EXP_TEXT_DATE_RE, _ANY_NUMERIC_DATE_RE, _ANY_TEXT_DATE_RE):
        match = pattern.search(combined)
        if match:
            parsed = _parse_date_token(match.group(1))
            if parsed is not None:
                expiration_date = parsed
                break

    return ParsedOption(
        is_option=True,
        option_type=option_type,
        strike_price=strike_price,
        expiration_date=expiration_date,
    )
