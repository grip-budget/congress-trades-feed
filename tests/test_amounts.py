"""Unit tests for STOCK Act dollar range normalization."""

from __future__ import annotations

import pytest

from congress_trades.normalizer.amounts import parse_amount_range


@pytest.mark.parametrize(
    ("raw", "exp_min", "exp_max", "exp_mid"),
    [
        ("$1 - $1,000", 1, 1000, 500.5),
        ("$1,001 - $15,000", 1001, 15000, 8000.5),
        ("$15,001 - $50,000", 15001, 50000, 32500.5),
        ("$50,001 - $100,000", 50001, 100000, 75000.5),
        ("$100,001 - $250,000", 100001, 250000, 175000.5),
        ("$250,001 -\n$500,000", 250001, 500000, 375000.5),
        ("$500,001 \u2013 $1,000,000", 500001, 1000000, 750000.5),
        ("$1,000,001 - $5,000,000", 1000001, 5000000, 3000000.5),
        ("$5,000,001 - $25,000,000", 5000001, 25000000, 15000000.5),
        ("$25,000,001 - $50,000,000", 25000001, 50000000, 37500000.5),
        ("Over $50,000,000", 50000001, None, 50000001.0),
        ("Over $1,000,000", 1000001, None, 1000001.0),
        ("$50,000,001+", 50000001, None, 50000001.0),
        ("None (or less than $1,001)", 0, 1000, 500.0),
        ("$12,500", 12500, 12500, 12500.0),
        ("", None, None, None),
        ("Undisclosed", None, None, None),
    ],
)
def test_parse_amount_range(
    raw: str,
    exp_min: int | None,
    exp_max: int | None,
    exp_mid: float | None,
) -> None:
    parsed = parse_amount_range(raw)
    assert parsed.amount_min == exp_min
    assert parsed.amount_max == exp_max
    assert parsed.amount_midpoint == exp_mid
