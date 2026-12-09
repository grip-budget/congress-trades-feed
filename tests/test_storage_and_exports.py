"""Unit tests for yearly archive partitioning, rolling 12M export, and ticker summary rollups."""

from __future__ import annotations

import csv
from datetime import date
from pathlib import Path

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


def test_archive_partitioning_and_ticker_summary_rollups(tmp_path: Path) -> None:
    archive_dir = tmp_path / "archive"
    as_of = date(2026, 3, 1)

    trades = [
        # 10 days ago (in 30d, 90d, 365d)
        _make_trade(
            "t1",
            politician="Nancy Pelosi",
            ticker="NVDA",
            tx_type=TransactionType.PURCHASE,
            tx_date=date(2026, 2, 19),
            disc_date=date(2026, 2, 25),
            midpoint=32500.5,
        ),
        # 50 days ago (in 90d, 365d; option trade)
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
        # 200 days ago (in 365d, partitioned into 2025)
        _make_trade(
            "t3",
            politician="Nancy Pelosi",
            ticker="NVDA",
            tx_type=TransactionType.PURCHASE,
            tx_date=date(2025, 8, 13),
            disc_date=date(2025, 8, 25),
            midpoint=75000.5,
        ),
        # 500 days ago (older than 365d -> archive 2024 only, excluded from recent & summary)
        _make_trade(
            "t4",
            politician="Old Filer",
            ticker="OLD",
            tx_type=TransactionType.PURCHASE,
            tx_date=date(2024, 10, 1),
            disc_date=date(2024, 10, 15),
            midpoint=32500.5,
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
    assert set(counts.keys()) == {2024, 2025, 2026}
    assert len(load_all_archive_trades(archive_dir)) == 5

    recent = build_recent_trades(trades, as_of_date=as_of, lookback_days=365)
    assert {t.trade_id for t in recent} == {"t1", "t2", "t3", "t5"}

    summaries = build_ticker_summary(trades, as_of_date=as_of)
    assert len(summaries) == 1
    nvda = summaries[0]
    assert nvda.ticker == "NVDA"
    assert nvda.asset_type_primary == AssetType.STOCK
    assert nvda.buy_count_30d == 1
    assert nvda.sell_count_30d == 0
    assert nvda.net_volume_30d == 32500.5
    assert nvda.buy_count_90d == 1
    assert nvda.sell_count_90d == 1
    assert nvda.net_volume_90d == 24500.0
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

    recent_path = tmp_path / "congress_trades_recent.csv"
    summary_path = tmp_path / "congress_ticker_summary.csv"
    r_cnt, s_cnt = write_sheets_exports(
        archive_dir=archive_dir,
        recent_export_path=recent_path,
        ticker_summary_path=summary_path,
        lookback_days=365,
        as_of_date=as_of,
    )
    assert r_cnt == 4
    assert s_cnt == 1

    with recent_path.open("r", encoding="utf-8") as fh:
        header = next(csv.reader(fh))
        assert tuple(header) == TRADE_CSV_COLUMNS

    with summary_path.open("r", encoding="utf-8") as fh:
        header = next(csv.reader(fh))
        assert tuple(header) == TICKER_SUMMARY_CSV_COLUMNS
