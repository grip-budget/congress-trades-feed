"""Derivation of explicit is_drip and is_managed_account flags from filing text."""

from __future__ import annotations

import re
from dataclasses import dataclass

_DRIP_RE = re.compile(
    r"(?:"
    r"divid[ea]d\s+reinvest|"
    r"dividend\s+reinvest|"
    r"automatic\s+(?:stock\s+)?(?:dividend\s+)?reinvest|"
    r"reinvest\s+shares|"
    r"\bdrip\b|"
    r"reinvestment\s+of\s+dividends"
    r")",
    re.IGNORECASE,
)

# Guard against self-managed/unmanaged wording and ordinary self-directed brokerage names.
_MANAGED_ACCOUNT_RE = re.compile(
    r"(?:"
    r"(?<!self-)(?<!self\s)(?<!un)(?:independent(?:ly)?\s+)?(?:professionally\s+)?managed\s+"
    r"(?:account|portfolio|fund)|"
    r"qualified\s+blind\s+trust|"
    r"\bblind\s+trust\b|"
    r"third[- ]party\s+managed|"
    r"discretionary\s+(?:account|managed|portfolio)|"
    r"no\s+(?:authority|control|input|discretion)\s+(?:to|over)"
    r")",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class TradeFlags:
    is_drip: bool
    is_managed_account: bool


def derive_trade_flags(comment: str, asset_description: str = "") -> TradeFlags:
    """Derive explicit DRIP and managed-account booleans from comment and asset text."""
    combined = f"{comment} {asset_description}".strip()
    if not combined:
        return TradeFlags(is_drip=False, is_managed_account=False)
    return TradeFlags(
        is_drip=bool(_DRIP_RE.search(combined)),
        is_managed_account=bool(_MANAGED_ACCOUNT_RE.search(combined)),
    )
