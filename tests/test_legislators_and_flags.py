"""Unit tests for legislator canonicalization, party/state backfill, and DRIP/managed flags."""

from __future__ import annotations

import csv
from datetime import date
from pathlib import Path

import pytest

from congress_trades.legislators import LegislatorInfo, LegislatorLookup
from congress_trades.models import (
    AssetType,
    Chamber,
    OwnerType,
    TickerStatus,
    TradeRecord,
    TransactionType,
)
from congress_trades.normalizer.flags import derive_trade_flags
from congress_trades.storage.archive import upsert_archive_trades
from congress_trades.storage.exports import find_missing_metadata_warnings, write_sheets_exports


def _sample_lookup() -> LegislatorLookup:
    return LegislatorLookup(
        [
            LegislatorInfo("Robert Bresnahan", "R", "PA", "house", "B001327"),
            LegislatorInfo("Rick Allen", "R", "GA", "house", "A000372", ("Rick W. Allen",)),
            LegislatorInfo("J. French Hill", "R", "AR", "house", "H001072", ("French Hill",)),
            LegislatorInfo("Mike Collins", "R", "GA", "house", "C001129"),
            LegislatorInfo("Doug Collins", "R", "GA", "house", "C001093"),
            LegislatorInfo("Mitch McConnell", "R", "KY", "senate", "M000355"),
            LegislatorInfo("Bernie Moreno", "R", "OH", "senate", "M001242"),
            LegislatorInfo("Neal Dunn", "R", "FL", "house", "D000628", ("Neal P. Dunn",)),
            LegislatorInfo("W. Gregory Steube", "R", "FL", "house", "S001214"),
            LegislatorInfo("Jim Banks", "R", "IN", "senate", "B001299"),
            LegislatorInfo(
                "Christopher A. Coons", "D", "DE", "senate", "C001088", ("Christopher Coons",)
            ),
            LegislatorInfo("Marjorie Taylor Greene", "R", "GA", "house", "G000596"),
            LegislatorInfo("Thomas H. Kean Jr.", "R", "NJ", "house", "K000398"),
        ]
    )


@pytest.mark.parametrize(
    ("raw_name", "chamber", "state_hint", "exp_party", "exp_state", "exp_bio"),
    [
        ("Rob Bresnahan", "house", "PA", "R", "PA", "B001327"),
        ("Richard W. Allen", "house", "GA", "R", "GA", "A000372"),
        ("James French Hill", "house", "AR", "R", "AR", "H001072"),
        ("Michael A. Collins Jr", "house", "GA", "R", "GA", "C001129"),
        ("Michael A. Collins", "house", "GA", "R", "GA", "C001129"),
        ("A. Mitchell Jr. McConnell", "senate", "", "R", "KY", "M000355"),
        ("Bernardo Moreno", "senate", "", "R", "OH", "M001242"),
        ("Neal Patrick MD, Facs Dunn", "house", "FL", "R", "FL", "D000628"),
        ("Neal Patrick Dunn, MD, FACS", "house", "FL", "R", "FL", "D000628"),
        ("Greg Steube", "house", "FL", "R", "FL", "S001214"),
        ("James E. Banks", "senate", "", "R", "IN", "B001299"),
        ("Chris Coons", "senate", "", "D", "DE", "C001088"),
        ("Marjorie Taylor Mrs Greene", "house", "GA", "R", "GA", "G000596"),
        ("Thomas H. Kean Jr", "house", "NJ", "R", "NJ", "K000398"),
        ("Thomas H. Kean Jr.", "house", "NJ", "R", "NJ", "K000398"),
    ],
)
def test_legislator_resolution_and_canonicalization(
    raw_name: str,
    chamber: str,
    state_hint: str,
    exp_party: str,
    exp_state: str,
    exp_bio: str,
) -> None:
    lookup = _sample_lookup()
    res = lookup.lookup_record(raw_name, chamber=chamber, state_hint=state_hint)
    assert res.matched is True
    assert res.party == exp_party
    assert res.state == exp_state
    assert res.bioguide_id == exp_bio


def test_split_names_consolidate_to_single_canonical_name() -> None:
    lookup = _sample_lookup()
    c1 = lookup.lookup_record("Michael A. Collins Jr", chamber="house", state_hint="GA")
    c2 = lookup.lookup_record("Michael A. Collins", chamber="house", state_hint="GA")
    assert c1.canonical_name == c2.canonical_name == "Mike Collins"

    d1 = lookup.lookup_record("Neal Patrick MD, Facs Dunn", chamber="house", state_hint="FL")
    d2 = lookup.lookup_record("Neal Patrick Dunn, MD, FACS", chamber="house", state_hint="FL")
    assert d1.canonical_name == d2.canonical_name == "Neal Dunn"

    g1 = lookup.lookup_record("Marjorie Taylor Greene", chamber="house", state_hint="GA")
    g2 = lookup.lookup_record("Marjorie Taylor Mrs Greene", chamber="house", state_hint="GA")
    assert g1.canonical_name == g2.canonical_name == "Marjorie Taylor Greene"


@pytest.mark.parametrize(
    ("comment", "asset", "exp_drip", "exp_managed"),
    [
        ("Description: Dividend reinvestment", "Apple Inc (AAPL)", True, False),
        ("Description: Divided reinvestment in trust", "MSFT", True, False),
        ("Description: Automatic reinvestment of dividends earned.", "KO", True, False),
        ("Description: Automatic stock dividend reinvestment.", "JNJ", True, False),
        ("Description: Reinvest Shares", "PG", True, False),
        ("DRIP purchase", "VTI", True, False),
        (
            "Description: Dividend reinvestment in a professionally managed account",
            "AAPL",
            True,
            True,
        ),
        (
            (
                "Subholding Of: RBC Wealth Management > IRA | "
                "Description: Independent professionally managed account"
            ),
            "NVDA",
            False,
            True,
        ),
        (
            "Comment: Held within a widely held independently managed portfolio",
            "MSFT",
            False,
            True,
        ),
        ("Subholding Of: Merrill Lynch Managed Account", "AMZN", False, True),
        ("Subholding Of: Qualified Blind Trust", "GOOGL", False, True),
        (
            "Comment: Third-party managed discretionary account with no authority over trades",
            "XOM",
            False,
            True,
        ),
        # False-positive guards for ordinary self-directed brokerages
        (
            "Filing Status: New | Subholding Of: Charles Schwab Brokerage Account 924",
            "NVDA",
            False,
            False,
        ),
        ("Filing Status: New | Subholding Of: JP Morgan Brokerage Account", "AAPL", False, False),
        (
            "Filing Status: New | Subholding Of: Chase Brokerage Account (3935)",
            "MSFT",
            False,
            False,
        ),
        ("Filing Status: New | Subholding Of: UBS Brokerage Account", "META", False, False),
        (
            "Filing Status: New | Subholding Of: 150 Main Street Trust > Wells Fargo Advisors",
            "VZ",
            False,
            False,
        ),
        ("Filing Status: New | Subholding Of: Self-Managed Account", "SPY", False, False),
    ],
)
def test_derive_trade_flags(
    comment: str,
    asset: str,
    exp_drip: bool,
    exp_managed: bool,
) -> None:
    flags = derive_trade_flags(comment, asset)
    assert flags.is_drip is exp_drip
    assert flags.is_managed_account is exp_managed


def test_export_re_enriches_cached_archive_trades(tmp_path: Path) -> None:
    archive_dir = tmp_path / "archive"
    lookup = _sample_lookup()

    cached_trades = [
        TradeRecord(
            trade_id="cached1",
            filing_id="20099999",
            chamber=Chamber.HOUSE,
            politician_name="Rob Bresnahan",
            party="",
            state="PA",
            owner=OwnerType.SELF,
            transaction_date=date(2026, 2, 1),
            disclosure_date=date(2026, 2, 10),
            reporting_lag_days=9,
            transaction_type=TransactionType.PURCHASE,
            ticker="NVDA",
            ticker_status=TickerStatus.VALID,
            asset_description="NVIDIA Corp (NVDA) [ST]",
            asset_type=AssetType.STOCK,
            amount_raw="$15,001 - $50,000",
            amount_min=15001,
            amount_max=50000,
            amount_midpoint=32500.5,
            comment="Filing Status: New | Subholding Of: Charles Schwab Brokerage Account 924",
            source_url="https://disclosures-clerk.house.gov/public_disc/ptr-pdfs/2026/20099999.pdf",
        ),
        TradeRecord(
            trade_id="cached2",
            filing_id="sen-uuid-1",
            chamber=Chamber.SENATE,
            politician_name="A. Mitchell Jr. McConnell",
            party="",
            state="",
            owner=OwnerType.SPOUSE,
            transaction_date=date(2026, 2, 5),
            disclosure_date=date(2026, 2, 12),
            reporting_lag_days=7,
            transaction_type=TransactionType.PURCHASE,
            ticker="WFC",
            ticker_status=TickerStatus.VALID,
            asset_description="Wells Fargo & Co",
            asset_type=AssetType.STOCK,
            amount_raw="$1,001 - $15,000",
            amount_min=1001,
            amount_max=15000,
            amount_midpoint=8000.5,
            comment="Automatic reinvestment of dividends earned.",
            source_url="https://efdsearch.senate.gov/search/view/ptr/sen-uuid-1/",
        ),
    ]
    upsert_archive_trades(archive_dir, cached_trades)

    recent_path = tmp_path / "congress_trades_recent.csv"
    summary_path = tmp_path / "congress_ticker_summary.csv"
    write_sheets_exports(
        archive_dir=archive_dir,
        recent_export_path=recent_path,
        ticker_summary_path=summary_path,
        lookback_days=730,
        as_of_date=date(2026, 3, 1),
        legislators=lookup,
    )

    with recent_path.open("r", encoding="utf-8") as fh:
        rows = {r["trade_id"]: r for r in csv.DictReader(fh)}

    assert rows["cached1"]["party"] == "R"
    assert rows["cached1"]["state"] == "PA"
    assert rows["cached1"]["bioguide_id"] == "B001327"
    assert rows["cached1"]["is_drip"] == "FALSE"
    assert rows["cached1"]["is_managed_account"] == "FALSE"

    assert rows["cached2"]["politician_name"] == "Mitch McConnell"
    assert rows["cached2"]["party"] == "R"
    assert rows["cached2"]["state"] == "KY"
    assert rows["cached2"]["bioguide_id"] == "M000355"
    assert rows["cached2"]["is_drip"] == "TRUE"
    assert rows["cached2"]["is_managed_account"] == "FALSE"

    assert find_missing_metadata_warnings([]) == []
