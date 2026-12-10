"""Unit tests for yearly archive partitioning, 730d rolling exports, and ticker summary rollups."""

from __future__ import annotations

import csv
from datetime import date
from pathlib import Path

from congress_trades.config import DEFAULT_LOOKBACK_DAYS, overlapping_years
from congress_trades.models import (
    TICKER_SUMMARY_CSV_COLUMNS,
    TRADE_CSV_COLUMNS,
    AssetType,
    Chamber,
    OwnerType,
    TickerStatus,
    TradeRecord,
    TransactionType,
)
from congress_trades.storage.archive import load_all_archive_trades, upsert_archive_trades
from congress_trades.storage.exports import (
    build_recent_trades,
    build_ticker_summary,
    write_sheets_exports,
)

EXPECTED_TRADES_A_TO_Y: tuple[str, ...] = (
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
)

EXPECTED_SUMMARY_A_TO_Y: tuple[str, ...] = (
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
)


def _make_trade(
    trade_id: str,
    *,
    politician: str,
    ticker: str,
    tx_type: TransactionType,
    tx_date: date,
    disc_date: date,
    midpoint: float,
    is_option: bool = False,
    ticker_status: TickerStatus = TickerStatus.VALID,
) -> TradeRecord:
    return TradeRecord(
        trade_id=trade_id,
        filing_id="9001",
        chamber=Chamber.HOUSE,
        politician_name=politician,
        party="D",
        state="CA",
        owner=OwnerType.SELF,
        transaction_date=tx_date,
        disclosure_date=disc_date,
        reporting_lag_days=(disc_date - tx_date).days,
        transaction_type=tx_type,
        ticker=ticker,
        ticker_status=ticker_status,
        asset_description=f"{ticker} Common Stock",
        asset_type=AssetType.OPTION if is_option else AssetType.STOCK,
        is_option=is_option,
        amount_raw="$15,001 - $50,000",
        amount_min=15001,
        amount_max=50000,
        amount_midpoint=midpoint,
        source_url="https://disclosures-clerk.house.gov/public_disc/ptr-pdfs/2026/9001.pdf",
    )


def test_overlapping_years_730d_default() -> None:
    assert DEFAULT_LOOKBACK_DAYS == 730
    assert overlapping_years(date(2026, 12, 9), 730) == [2024, 2025, 2026]
    assert overlapping_years(date(2026, 12, 9), 365) == [2025, 2026]
    assert overlapping_years(date(2026, 6, 15), 30) == [2026]


def test_schema_columns_a_to_y_strictly_preserved() -> None:
    assert TRADE_CSV_COLUMNS[:25] == EXPECTED_TRADES_A_TO_Y
    assert TRADE_CSV_COLUMNS[25:] == ("is_drip", "is_managed_account", "bioguide_id")
    assert TICKER_SUMMARY_CSV_COLUMNS[:25] == EXPECTED_SUMMARY_A_TO_Y
    assert TICKER_SUMMARY_CSV_COLUMNS[25:] == (
        "trades_730d",
        "buy_count_730d",
        "sell_count_730d",
        "buy_volume_730d",
        "sell_volume_730d",
        "net_volume_730d",
        "unique_politicians_730d",
    )


def test_archive_partitioning_730d_export_and_strict_30_90_365_730_rollups(tmp_path: Path) -> None:
    archive_dir = tmp_path / "archive"
    as_of = date(2026, 3, 1)

    trades = [
        # 10 days ago (in 30d, 90d, 365d, 730d)
        _make_trade(
            "t1",
            politician="Nancy Pelosi",
            ticker="NVDA",
            tx_type=TransactionType.PURCHASE,
            tx_date=date(2026, 2, 19),
            disc_date=date(2026, 2, 25),
            midpoint=32500.5,
        ),
        # 50 days ago (in 90d, 365d, 730d; option trade)
        _make_trade(
            "t2",
            politician="Dan Crenshaw",
            ticker="NVDA",
            tx_type=TransactionType.SALE_FULL,
            tx_date=date(2026, 1, 10),
            disc_date=date(2026, 1, 20),
            midpoint=8000.5,
            is_option=True,
        ),
        # 200 days ago (in 365d, 730d; partitioned into 2025)
        _make_trade(
            "t3",
            politician="Nancy Pelosi",
            ticker="NVDA",
            tx_type=TransactionType.PURCHASE,
            tx_date=date(2025, 8, 13),
            disc_date=date(2025, 8, 25),
            midpoint=75000.5,
        ),
        # 500 days ago (in 730d ONLY, must NOT leak into 365d metrics)
        _make_trade(
            "t4",
            politician="Old Filer",
            ticker="OLD",
            tx_type=TransactionType.PURCHASE,
            tx_date=date(2024, 10, 1),
            disc_date=date(2024, 10, 15),
            midpoint=32500.5,
        ),
        # 510 days ago for NVDA (in 730d ONLY, must NOT inflate NVDA's 365d counts)
        _make_trade(
            "t4b",
            politician="Third Lawmaker",
            ticker="NVDA",
            tx_type=TransactionType.PURCHASE,
            tx_date=date(2024, 10, 5),
            disc_date=date(2024, 10, 18),
            midpoint=175000.5,
        ),
        # 800 days ago (older than 730d -> archive 2023 only, excluded from recent & summary)
        _make_trade(
            "t_ancient",
            politician="Ancient Filer",
            ticker="ANCIENT",
            tx_type=TransactionType.PURCHASE,
            tx_date=date(2023, 12, 1),
            disc_date=date(2023, 12, 15),
            midpoint=8000.5,
        ),
        # Non-public asset -> in recent feed, excluded from ticker summary
        _make_trade(
            "t5",
            politician="Dan Crenshaw",
            ticker="",
            tx_type=TransactionType.PURCHASE,
            tx_date=date(2026, 2, 1),
            disc_date=date(2026, 2, 10),
            midpoint=175000.5,
            ticker_status=TickerStatus.MISSING,
        ),
    ]

    counts = upsert_archive_trades(archive_dir, trades)
    assert set(counts.keys()) == {2023, 2024, 2025, 2026}
    assert len(load_all_archive_trades(archive_dir)) == 7

    # 730-day export filters strictly on disclosure_date >= cutoff
    recent_730 = build_recent_trades(trades, as_of_date=as_of, lookback_days=730)
    assert {t.trade_id for t in recent_730} == {"t1", "t2", "t3", "t4", "t4b", "t5"}

    # 365-day export excludes 500-day-old disclosures
    recent_365 = build_recent_trades(trades, as_of_date=as_of, lookback_days=365)
    assert {t.trade_id for t in recent_365} == {"t1", "t2", "t3", "t5"}

    summaries = build_ticker_summary(trades, as_of_date=as_of)
    assert [s.ticker for s in summaries] == ["NVDA", "OLD"]

    nvda = summaries[0]
    # 30/90/365-day metrics must remain strictly scoped (unaffected by t4b at day 510)
    assert nvda.asset_type_primary == AssetType.STOCK
    assert nvda.buy_count_30d == 1
    assert nvda.sell_count_30d == 0
    assert nvda.net_volume_30d == 32500.5
    assert nvda.buy_count_90d == 1
    assert nvda.sell_count_90d == 1
    assert nvda.net_volume_90d == 24500.0
    assert nvda.trades_365d == 3
    assert nvda.buy_count_365d == 2
    assert nvda.sell_count_365d == 1
    assert nvda.buy_volume_365d == 107501.0
    assert nvda.sell_volume_365d == 8000.5
    assert nvda.net_volume_365d == 99500.5
    assert nvda.option_trade_count_365d == 1
    assert nvda.unique_politicians_30d == 1
    assert nvda.unique_politicians_90d == 2
    assert nvda.unique_politicians_365d == 2
    assert nvda.unique_buyers_365d == 1
    assert nvda.unique_sellers_365d == 1
    assert nvda.latest_transaction_date == date(2026, 2, 19)
    assert nvda.latest_disclosure_date == date(2026, 2, 25)

    # 730-day columns (Z-AF) include t4b
    assert nvda.trades_730d == 4
    assert nvda.buy_count_730d == 3
    assert nvda.sell_count_730d == 1
    assert nvda.buy_volume_730d == 282501.5
    assert nvda.sell_volume_730d == 8000.5
    assert nvda.net_volume_730d == 274501.0
    assert nvda.unique_politicians_730d == 3

    old = summaries[1]
    assert old.trades_365d == 0
    assert old.unique_politicians_365d == 0
    assert old.trades_730d == 1
    assert old.buy_count_730d == 1
    assert old.net_volume_730d == 32500.5
    assert old.unique_politicians_730d == 1

    recent_path = tmp_path / "congress_trades_recent.csv"
    summary_path = tmp_path / "congress_ticker_summary.csv"
    r_cnt, s_cnt = write_sheets_exports(
        archive_dir=archive_dir,
        recent_export_path=recent_path,
        ticker_summary_path=summary_path,
        lookback_days=730,
        as_of_date=as_of,
    )
    assert r_cnt == 6
    assert s_cnt == 2

    with recent_path.open("r", encoding="utf-8") as fh:
        header = next(csv.reader(fh))
        assert tuple(header) == TRADE_CSV_COLUMNS
        assert tuple(header[:25]) == EXPECTED_TRADES_A_TO_Y

    with summary_path.open("r", encoding="utf-8") as fh:
        header = next(csv.reader(fh))
        assert tuple(header) == TICKER_SUMMARY_CSV_COLUMNS
        assert tuple(header[:25]) == EXPECTED_SUMMARY_A_TO_Y
