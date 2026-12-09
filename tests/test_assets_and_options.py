"""Unit tests for ticker hygiene, asset classification, and options metadata parsing."""

from __future__ import annotations

from datetime import date

from congress_trades.models import AssetType, OptionType, TickerStatus
from congress_trades.normalizer.assets import classify_and_extract_asset
from congress_trades.normalizer.options import extract_option_metadata


def test_stock_etf_and_class_share_tickers() -> None:
    stock = classify_and_extract_asset("Apple Inc. - Common Stock (AAPL) [ST]")
    assert stock.ticker == "AAPL"
    assert stock.ticker_status == TickerStatus.VALID
    assert stock.asset_type == AssetType.STOCK

    brk = classify_and_extract_asset("Berkshire Hathaway Inc. (BRK.B) [ST]")
    assert brk.ticker == "BRK.B"
    assert brk.ticker_status == TickerStatus.VALID
    assert brk.asset_type == AssetType.STOCK

    etf = classify_and_extract_asset("iShares Core S&P 500 ETF (IVV) [EF]")
    assert etf.ticker == "IVV"
    assert etf.ticker_status == TickerStatus.VALID
    assert etf.asset_type == AssetType.ETF


def test_bonds_munis_treasuries_and_private_funds() -> None:
    treasury = classify_and_extract_asset("U.S. Treasury Bill 4.5% due 06/15/2026 [GS]")
    assert treasury.asset_type == AssetType.TREASURY
    assert treasury.ticker == ""
    assert treasury.ticker_status == TickerStatus.MISSING

    muni = classify_and_extract_asset("California State General Obligation Municipal Bond [MN]")
    assert muni.asset_type == AssetType.MUNICIPAL_BOND
    assert muni.ticker == ""
    assert muni.ticker_status == TickerStatus.MISSING

    corp = classify_and_extract_asset("Goldman Sachs Senior Notes 5.25% due 2029 [CS]")
    assert corp.asset_type == AssetType.CORPORATE_BOND
    assert corp.ticker == ""

    priv = classify_and_extract_asset("Summit Private Equity Partners, L.P. [HN]")
    assert priv.asset_type == AssetType.PRIVATE_FUND
    assert priv.ticker == ""
    assert priv.ticker_status == TickerStatus.MISSING


def test_dirty_and_unmapped_tickers_flagged_cleanly() -> None:
    dirty = classify_and_extract_asset(
        "Some Weird Security",
        asset_code_raw="ST",
        ticker_raw="912828YV6",  # CUSIP, not a ticker
    )
    assert dirty.ticker == ""
    assert dirty.ticker_status == TickerStatus.DIRTY

    unmapped = classify_and_extract_asset("Acme Robotics Common Stock [ST]")
    assert unmapped.ticker == ""
    assert unmapped.ticker_status == TickerStatus.UNMAPPED
    assert unmapped.asset_type == AssetType.STOCK


def test_option_metadata_extraction_variants() -> None:
    call_opt = extract_option_metadata(
        "NVIDIA Corporation - Common Stock (NVDA) [OP]",
        comment=(
            "D : Purchased 50 call options with a strike price of $80 "
            "and an expiration date of 01/16/2027."
        ),
    )
    assert call_opt.is_option is True
    assert call_opt.option_type == OptionType.CALL
    assert call_opt.strike_price == 80.0
    assert call_opt.expiration_date == date(2027, 1, 16)

    put_opt = extract_option_metadata(
        "Tesla, Inc. (TSLA) [OP]",
        comment="Sold 20 put options @ $200.50 Strike, Exp. 06/19/2026",
    )
    assert put_opt.is_option is True
    assert put_opt.option_type == OptionType.PUT
    assert put_opt.strike_price == 200.5
    assert put_opt.expiration_date == date(2026, 6, 19)

    partial_opt = extract_option_metadata("Alphabet Inc. (GOOGL) [OP]")
    assert partial_opt.is_option is True
    assert partial_opt.option_type is None
    assert partial_opt.strike_price is None
    assert partial_opt.expiration_date is None

    non_opt = extract_option_metadata("Microsoft Corporation (MSFT) [ST]")
    assert non_opt.is_option is False
