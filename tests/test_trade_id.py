"""Unit tests for deterministic trade_id generation, split-lot handling, and sheet sanitization."""

from __future__ import annotations

from datetime import date

from congress_trades.legislators import LegislatorInfo, LegislatorLookup
from congress_trades.models import Chamber, FilingMeta, RawTradeRow, sanitize_sheet_text
from congress_trades.normalizer.pipeline import normalize_filing_trades


def test_deterministic_trade_id_and_split_lot_non_collision() -> None:
    filing = FilingMeta(
        chamber=Chamber.HOUSE,
        filing_id="20026544",
        filing_year=2026,
        politician_name="Hon. Dan Crenshaw",
        disclosure_date=date(2026, 2, 10),
        source_url="https://disclosures-clerk.house.gov/public_disc/ptr-pdfs/2026/20026544.pdf",
        state_hint="TX",
    )
    raw_rows = [
        RawTradeRow(
            owner_raw="",
            asset_raw="NVIDIA Corporation (NVDA) [ST]",
            asset_code_raw="ST",
            transaction_type_raw="P",
            transaction_date_raw="01/25/2026",
            notification_date_raw="02/01/2026",
            amount_raw="$1,001 - $15,000",
        ),
        RawTradeRow(
            owner_raw="",
            asset_raw="NVIDIA Corporation (NVDA) [ST]",
            asset_code_raw="ST",
            transaction_type_raw="P",
            transaction_date_raw="01/25/2026",
            notification_date_raw="02/01/2026",
            amount_raw="$1,001 - $15,000",
        ),
    ]
    lookup = LegislatorLookup([LegislatorInfo("Dan Crenshaw", "R", "TX", "house", "C001120")])

    run1 = normalize_filing_trades(filing, raw_rows, legislators=lookup)
    run2 = normalize_filing_trades(filing, raw_rows, legislators=lookup)

    assert len(run1) == 2
    assert run1[0].trade_id != run1[1].trade_id
    assert [r.trade_id for r in run1] == [r.trade_id for r in run2]
    assert len(run1[0].trade_id) == 16
    assert run1[0].politician_name == "Dan Crenshaw"
    assert run1[0].party == "R"
    assert run1[0].state == "TX"
    assert run1[0].reporting_lag_days == 16


def test_formula_injection_sanitization() -> None:
    assert sanitize_sheet_text('=HYPERLINK("http://evil")') == '\'=HYPERLINK("http://evil")'
    assert sanitize_sheet_text("+1+1") == "'+1+1"
    assert sanitize_sheet_text("Normal\nAsset   Name") == "Normal Asset Name"
