"""STOCK Act dollar range parser producing min, max, and midpoint values."""

from __future__ import annotations

import re
from dataclasses import dataclass

_RANGE_RE = re.compile(
    r"\$?\s*([0-9][0-9,]*(?:\.[0-9]+)?)\s*(?:-|\u2013|\u2014|to)\s*\$?\s*([0-9][0-9,]*(?:\.[0-9]+)?)",
    re.IGNORECASE,
)
_OVER_RE = re.compile(
    r"(?:over|more\s+than|greater\s+than|>)\s*\$?\s*([0-9][0-9,]*(?:\.[0-9]+)?)",
    re.IGNORECASE,
)
_PLUS_RE = re.compile(r"\$?\s*([0-9][0-9,]*(?:\.[0-9]+)?)\s*\+")
_LESS_THAN_RE = re.compile(
    r"(?:none|less\s+than|under|<)\s*(?:\(or\s+less\s+than\s*)?\$?\s*([0-9][0-9,]*(?:\.[0-9]+)?)",
    re.IGNORECASE,
)
_EXACT_RE = re.compile(r"^\$?\s*([0-9][0-9,]*(?:\.[0-9]+)?)$")


@dataclass(frozen=True, slots=True)
class ParsedAmount:
    amount_min: int | None
    amount_max: int | None
    amount_midpoint: float | None


def _to_int(num_str: str) -> int:
    return round(float(num_str.replace(",", "")))


def parse_amount_range(raw: str) -> ParsedAmount:
    """Parse disclosed dollar range strings into (amount_min, amount_max, amount_midpoint)."""
    cleaned = " ".join(raw.replace("\r", " ").replace("\n", " ").split()).strip()
    if not cleaned:
        return ParsedAmount(None, None, None)

    range_match = _RANGE_RE.search(cleaned)
    if range_match:
        low = _to_int(range_match.group(1))
        high = _to_int(range_match.group(2))
        if low > high:
            low, high = high, low
        midpoint = (low + high) / 2.0
        return ParsedAmount(low, high, midpoint)

    over_match = _OVER_RE.search(cleaned)
    if over_match:
        threshold = _to_int(over_match.group(1))
        lower = threshold + 1
        return ParsedAmount(lower, None, float(lower))

    plus_match = _PLUS_RE.search(cleaned)
    if plus_match:
        lower = _to_int(plus_match.group(1))
        return ParsedAmount(lower, None, float(lower))

    less_match = _LESS_THAN_RE.search(cleaned)
    if less_match:
        upper = max(_to_int(less_match.group(1)) - 1, 0)
        return ParsedAmount(0, upper, upper / 2.0)

    exact_match = _EXACT_RE.fullmatch(cleaned)
    if exact_match:
        val = _to_int(exact_match.group(1))
        return ParsedAmount(val, val, float(val))

    return ParsedAmount(None, None, None)
