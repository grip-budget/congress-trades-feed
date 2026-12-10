"""Sheets-ready rolling multi-year export and per-ticker 30/90/365/730-day summary rollup."""

from __future__ import annotations

import logging
from collections import Counter, defaultdict
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from congress_trades.config import DEFAULT_LOOKBACK_DAYS
from congress_trades.legislators import LegislatorLookup
from congress_trades.models import (
    TICKER_SUMMARY_CSV_COLUMNS,
    TRADE_CSV_COLUMNS,
    AssetType,
    TickerStatus,
    TickerSummaryRecord,
    TradeRecord,
    TransactionType,
)
from congress_trades.normalizer.pipeline import enrich_trade_record
from congress_trades.storage.archive import (
    load_all_archive_trades,
    trade_sort_key,
    upsert_archive_trades,
    write_csv_rows,
)

logger = logging.getLogger(__name__)

_SELL_TYPES: frozenset[TransactionType] = frozenset(
    {TransactionType.SALE_FULL, TransactionType.SALE_PARTIAL}
)


def build_recent_trades(
    trades: list[TradeRecord],
    *,
    as_of_date: date,
    lookback_days: int = DEFAULT_LOOKBACK_DAYS,
) -> list[TradeRecord]:
    """Filter trades whose disclosure_date falls within [as_of_date - lookback_days, as_of_date]."""
    cutoff = as_of_date - timedelta(days=lookback_days)
    recent = [t for t in trades if t.disclosure_date >= cutoff]
    return sorted(recent, key=trade_sort_key)


def _pick_primary_asset_type(trades: list[TradeRecord]) -> AssetType:
    non_option_counts: Counter[AssetType] = Counter(
        t.asset_type for t in trades if t.asset_type != AssetType.OPTION
    )
    if non_option_counts:
        return sorted(non_option_counts.items(), key=lambda kv: (-kv[1], kv[0].value))[0][0]
    all_counts: Counter[AssetType] = Counter(t.asset_type for t in trades)
    return sorted(all_counts.items(), key=lambda kv: (-kv[1], kv[0].value))[0][0]


def build_ticker_summary(
    trades: list[TradeRecord],
    *,
    as_of_date: date,
) -> list[TickerSummaryRecord]:
    """Aggregate valid-ticker activity across strictly-scoped 30/90/365/730-day windows."""
    cutoff_30 = as_of_date - timedelta(days=30)
    cutoff_90 = as_of_date - timedelta(days=90)
    cutoff_365 = as_of_date - timedelta(days=365)
    cutoff_730 = as_of_date - timedelta(days=730)

    by_ticker: dict[str, list[TradeRecord]] = defaultdict(list)
    for trade in trades:
        if trade.ticker_status != TickerStatus.VALID or not trade.ticker:
            continue
        anchor = trade.transaction_date or trade.disclosure_date
        if anchor < cutoff_730:
            continue
        by_ticker[trade.ticker].append(trade)

    summaries: list[TickerSummaryRecord] = []
    for ticker, group in by_ticker.items():
        buy_30 = sell_30 = 0
        buy_vol_30 = sell_vol_30 = 0.0
        pol_30: set[str] = set()

        buy_90 = sell_90 = 0
        buy_vol_90 = sell_vol_90 = 0.0
        pol_90: set[str] = set()

        buy_365 = sell_365 = 0
        buy_vol_365 = sell_vol_365 = 0.0
        option_count_365 = 0
        pol_365: set[str] = set()
        buyers_365: set[str] = set()
        sellers_365: set[str] = set()

        buy_730 = sell_730 = 0
        buy_vol_730 = sell_vol_730 = 0.0
        pol_730: set[str] = set()

        latest_tx: date | None = None
        latest_disc = group[0].disclosure_date

        for t in group:
            anchor = t.transaction_date or t.disclosure_date
            vol = t.amount_midpoint or 0.0
            is_buy = t.transaction_type == TransactionType.PURCHASE
            is_sell = t.transaction_type in _SELL_TYPES

            if t.disclosure_date > latest_disc:
                latest_disc = t.disclosure_date
            if t.transaction_date is not None and (
                latest_tx is None or t.transaction_date > latest_tx
            ):
                latest_tx = t.transaction_date

            # 730-day metrics (all rows in group satisfy anchor >= cutoff_730)
            pol_730.add(t.politician_name)
            if is_buy:
                buy_730 += 1
                buy_vol_730 += vol
            elif is_sell:
                sell_730 += 1
                sell_vol_730 += vol

            # 365-day metrics (strictly scoped to trailing 365 days)
            if anchor >= cutoff_365:
                pol_365.add(t.politician_name)
                if t.is_option:
                    option_count_365 += 1
                if is_buy:
                    buy_365 += 1
                    buy_vol_365 += vol
                    buyers_365.add(t.politician_name)
                elif is_sell:
                    sell_365 += 1
                    sell_vol_365 += vol
                    sellers_365.add(t.politician_name)

            if anchor >= cutoff_90:
                pol_90.add(t.politician_name)
                if is_buy:
                    buy_90 += 1
                    buy_vol_90 += vol
                elif is_sell:
                    sell_90 += 1
                    sell_vol_90 += vol

            if anchor >= cutoff_30:
                pol_30.add(t.politician_name)
                if is_buy:
                    buy_30 += 1
                    buy_vol_30 += vol
                elif is_sell:
                    sell_30 += 1
                    sell_vol_30 += vol

        summaries.append(
            TickerSummaryRecord(
                ticker=ticker,
                asset_type_primary=_pick_primary_asset_type(group),
                trades_30d=buy_30 + sell_30,
                buy_count_30d=buy_30,
                sell_count_30d=sell_30,
                net_volume_30d=round(buy_vol_30 - sell_vol_30, 2),
                trades_90d=buy_90 + sell_90,
                buy_count_90d=buy_90,
                sell_count_90d=sell_90,
                net_volume_90d=round(buy_vol_90 - sell_vol_90, 2),
                trades_365d=buy_365 + sell_365,
                buy_count_365d=buy_365,
                sell_count_365d=sell_365,
                buy_volume_365d=round(buy_vol_365, 2),
                sell_volume_365d=round(sell_vol_365, 2),
                net_volume_365d=round(buy_vol_365 - sell_vol_365, 2),
                option_trade_count_365d=option_count_365,
                unique_politicians_30d=len(pol_30),
                unique_politicians_90d=len(pol_90),
                unique_politicians_365d=len(pol_365),
                unique_buyers_365d=len(buyers_365),
                unique_sellers_365d=len(sellers_365),
                latest_transaction_date=latest_tx,
                latest_disclosure_date=latest_disc,
                as_of_date=as_of_date,
                trades_730d=buy_730 + sell_730,
                buy_count_730d=buy_730,
                sell_count_730d=sell_730,
                buy_volume_730d=round(buy_vol_730, 2),
                sell_volume_730d=round(sell_vol_730, 2),
                net_volume_730d=round(buy_vol_730 - sell_vol_730, 2),
                unique_politicians_730d=len(pol_730),
            )
        )

    summaries.sort(key=lambda s: (-s.trades_365d, -s.trades_730d, s.ticker))
    return summaries


def find_missing_metadata_warnings(trades: list[TradeRecord]) -> list[str]:
    """Return human-readable validation warnings for any rows missing party or state."""
    missing_party: Counter[tuple[str, str, str]] = Counter()
    missing_state: Counter[tuple[str, str, str]] = Counter()
    for t in trades:
        if not t.party:
            missing_party[(t.politician_name, t.chamber.value, t.state)] += 1
        if not t.state:
            missing_state[(t.politician_name, t.chamber.value, t.party)] += 1

    warnings: list[str] = []
    if missing_party:
        total = sum(missing_party.values())
        details = ", ".join(
            f"{name} ({chamber}/{state or '??'}: {cnt})"
            for (name, chamber, state), cnt in missing_party.most_common()
        )
        warnings.append(f"Blank party on {total} row(s): {details}")
    if missing_state:
        total = sum(missing_state.values())
        details = ", ".join(
            f"{name} ({chamber}/{party or '?'}: {cnt})"
            for (name, chamber, party), cnt in missing_state.most_common()
        )
        warnings.append(f"Blank state on {total} row(s): {details}")
    return warnings


def write_sheets_exports(
    *,
    archive_dir: Path,
    recent_export_path: Path,
    ticker_summary_path: Path,
    lookback_days: int = DEFAULT_LOOKBACK_DAYS,
    as_of_date: date | None = None,
    legislators: LegislatorLookup | None = None,
    rewrite_archive: bool = False,
) -> tuple[int, int]:
    """Enrich cached archive trades and rebuild both Google Sheets CSV exports."""
    effective_date = as_of_date or datetime.now(UTC).date()
    loaded_trades = load_all_archive_trades(archive_dir)
    all_trades = [enrich_trade_record(t, legislators=legislators) for t in loaded_trades]

    if rewrite_archive and all_trades:
        upsert_archive_trades(archive_dir, all_trades)

    recent_trades = build_recent_trades(
        all_trades,
        as_of_date=effective_date,
        lookback_days=lookback_days,
    )
    for msg in find_missing_metadata_warnings(recent_trades):
        logger.warning("Post-build metadata validation warning: %s", msg)

    recent_count = write_csv_rows(
        recent_export_path,
        TRADE_CSV_COLUMNS,
        (t.to_csv_row() for t in recent_trades),
    )

    summaries = build_ticker_summary(all_trades, as_of_date=effective_date)
    summary_count = write_csv_rows(
        ticker_summary_path,
        TICKER_SUMMARY_CSV_COLUMNS,
        (s.to_csv_row() for s in summaries),
    )

    return (recent_count, summary_count)
