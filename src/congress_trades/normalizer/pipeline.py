"""End-to-end row normalization, cached-row enrichment, and deterministic trade_id generation."""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from datetime import date, datetime

from congress_trades.legislators import LegislatorLookup, canonicalize_display_name
from congress_trades.models import (
    Chamber,
    FilingMeta,
    OptionType,
    OwnerType,
    RawTradeRow,
    TradeRecord,
    TransactionType,
)
from congress_trades.normalizer.amounts import parse_amount_range
from congress_trades.normalizer.assets import classify_and_extract_asset
from congress_trades.normalizer.flags import derive_trade_flags
from congress_trades.normalizer.options import extract_option_metadata

_ALNUM_SPACE_RE = re.compile(r"[^a-z0-9]+")


def parse_flexible_date(raw: str) -> date | None:
    """Parse common House/Senate date formats into a date object."""
    cleaned = " ".join(raw.split()).strip()
    if not cleaned or cleaned in {"--", "-", "N/A"}:
        return None
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%b %d, %Y", "%B %d, %Y"):
        try:
            return datetime.strptime(cleaned, fmt).date()
        except ValueError:
            continue
    return None


def normalize_owner(raw: str) -> OwnerType:
    cleaned = " ".join(raw.split()).strip().lower()
    if not cleaned or cleaned in {"self", "filer", "member", "--"}:
        return OwnerType.SELF
    if cleaned in {"sp", "spouse"} or "spouse" in cleaned:
        return OwnerType.SPOUSE
    if cleaned in {"jt", "joint"} or "joint" in cleaned:
        return OwnerType.JOINT
    if cleaned in {"dc", "child", "dependent child"} or "child" in cleaned:
        return OwnerType.CHILD
    return OwnerType.UNKNOWN


def normalize_transaction_type(raw: str) -> TransactionType:
    cleaned = " ".join(raw.split()).strip().lower()
    if not cleaned:
        return TransactionType.OTHER
    if cleaned == "p" or cleaned.startswith("purch") or cleaned.startswith("buy"):
        return TransactionType.PURCHASE
    if "partial" in cleaned and ("s" in cleaned or "sale" in cleaned or "sell" in cleaned):
        return TransactionType.SALE_PARTIAL
    if cleaned in {"s", "s (full)", "sale", "sale (full)", "sell"} or cleaned.startswith("sale"):
        return TransactionType.SALE_FULL
    if cleaned == "e" or "exchange" in cleaned:
        return TransactionType.EXCHANGE
    return TransactionType.OTHER


def _normalize_id_text(text: str) -> str:
    return _ALNUM_SPACE_RE.sub(" ", text.lower()).strip()[:80]


def compute_trade_id(
    *,
    chamber: Chamber,
    filing_id: str,
    transaction_date: date | None,
    owner: OwnerType,
    transaction_type: TransactionType,
    ticker: str,
    asset_description: str,
    is_option: bool,
    option_type: OptionType | None,
    strike_price: float | None,
    expiration_date: date | None,
    amount_min: int | None,
    amount_max: int | None,
    occurrence_idx: int,
) -> str:
    """Compute a deterministic 16-char hex trade_id resilient to split-lot collisions."""
    natural_key = "|".join(
        [
            chamber.value,
            filing_id,
            transaction_date.isoformat() if transaction_date else "",
            owner.value,
            transaction_type.value,
            ticker or _normalize_id_text(asset_description),
            "1" if is_option else "0",
            option_type.value if option_type else "",
            f"{strike_price:.4f}" if strike_price is not None else "",
            expiration_date.isoformat() if expiration_date else "",
            str(amount_min) if amount_min is not None else "",
            str(amount_max) if amount_max is not None else "",
        ]
    )
    preimage = f"{natural_key}|{occurrence_idx}"
    return hashlib.sha256(preimage.encode("utf-8")).hexdigest()[:16]


def enrich_trade_record(
    trade: TradeRecord,
    legislators: LegislatorLookup | None = None,
) -> TradeRecord:
    """Re-apply canonical legislator metadata and DRIP/managed-account flags to a TradeRecord."""
    flags = derive_trade_flags(trade.comment, trade.asset_description)

    politician_name = canonicalize_display_name(trade.politician_name)
    party = trade.party
    state = trade.state
    bioguide_id = trade.bioguide_id

    if legislators is not None:
        resolved = legislators.lookup_record(
            trade.politician_name,
            chamber=trade.chamber.value,
            state_hint=trade.state,
            party_hint=trade.party,
        )
        if resolved.matched:
            politician_name = resolved.canonical_name
            party = resolved.party or party
            state = resolved.state or state
            bioguide_id = resolved.bioguide_id or bioguide_id

    if (
        politician_name == trade.politician_name
        and party == trade.party
        and state == trade.state
        and bioguide_id == trade.bioguide_id
        and flags.is_drip == trade.is_drip
        and flags.is_managed_account == trade.is_managed_account
    ):
        return trade

    return trade.model_copy(
        update={
            "politician_name": politician_name,
            "party": party,
            "state": state,
            "bioguide_id": bioguide_id,
            "is_drip": flags.is_drip,
            "is_managed_account": flags.is_managed_account,
        }
    )


def normalize_filing_trades(
    filing: FilingMeta,
    raw_rows: list[RawTradeRow],
    *,
    legislators: LegislatorLookup | None = None,
) -> list[TradeRecord]:
    """Normalize all raw trades in a single filing into canonical TradeRecords."""
    display_name = canonicalize_display_name(filing.politician_name)
    bioguide_id = ""
    if legislators is not None:
        resolved = legislators.lookup_record(
            display_name,
            chamber=filing.chamber.value,
            state_hint=filing.state_hint,
            party_hint=filing.party_hint,
        )
        display_name = resolved.canonical_name
        party = resolved.party
        state = resolved.state
        bioguide_id = resolved.bioguide_id
    else:
        party = filing.party_hint.strip().upper()[:1]
        state = filing.state_hint.strip().upper()[:2]

    occurrence_counter: Counter[str] = Counter()
    normalized: list[TradeRecord] = []

    for row in raw_rows:
        owner = normalize_owner(row.owner_raw)
        tx_type = normalize_transaction_type(row.transaction_type_raw)
        tx_date = parse_flexible_date(row.transaction_date_raw)

        disclosure_date = filing.disclosure_date
        lag_days = (disclosure_date - tx_date).days if tx_date is not None else None

        option_info = extract_option_metadata(
            row.asset_raw,
            comment=row.comment_raw,
            asset_code_raw=row.asset_code_raw,
        )
        asset_info = classify_and_extract_asset(
            row.asset_raw,
            asset_code_raw=row.asset_code_raw,
            ticker_raw=row.ticker_raw,
            is_option_hint=option_info.is_option,
        )
        amount_info = parse_amount_range(row.amount_raw)

        natural_key_base = "|".join(
            [
                filing.chamber.value,
                filing.filing_id,
                tx_date.isoformat() if tx_date else "",
                owner.value,
                tx_type.value,
                asset_info.ticker or _normalize_id_text(asset_info.cleaned_description),
                "1" if option_info.is_option else "0",
                option_info.option_type.value if option_info.option_type else "",
                f"{option_info.strike_price:.4f}" if option_info.strike_price is not None else "",
                option_info.expiration_date.isoformat() if option_info.expiration_date else "",
                str(amount_info.amount_min) if amount_info.amount_min is not None else "",
                str(amount_info.amount_max) if amount_info.amount_max is not None else "",
            ]
        )
        occ_idx = occurrence_counter[natural_key_base]
        occurrence_counter[natural_key_base] += 1

        trade_id = compute_trade_id(
            chamber=filing.chamber,
            filing_id=filing.filing_id,
            transaction_date=tx_date,
            owner=owner,
            transaction_type=tx_type,
            ticker=asset_info.ticker,
            asset_description=asset_info.cleaned_description,
            is_option=option_info.is_option,
            option_type=option_info.option_type,
            strike_price=option_info.strike_price,
            expiration_date=option_info.expiration_date,
            amount_min=amount_info.amount_min,
            amount_max=amount_info.amount_max,
            occurrence_idx=occ_idx,
        )

        cleaned_comment = " ".join(
            row.comment_raw.replace("\r", " ").replace("\n", " ").split()
        ).strip()
        flags = derive_trade_flags(cleaned_comment, asset_info.cleaned_description)

        normalized.append(
            TradeRecord(
                trade_id=trade_id,
                filing_id=filing.filing_id,
                chamber=filing.chamber,
                politician_name=display_name,
                party=party,
                state=state,
                owner=owner,
                transaction_date=tx_date,
                disclosure_date=disclosure_date,
                reporting_lag_days=lag_days,
                transaction_type=tx_type,
                ticker=asset_info.ticker,
                ticker_status=asset_info.ticker_status,
                asset_description=asset_info.cleaned_description,
                asset_type=asset_info.asset_type,
                is_option=option_info.is_option,
                option_type=option_info.option_type,
                strike_price=option_info.strike_price,
                expiration_date=option_info.expiration_date,
                amount_raw=" ".join(row.amount_raw.split()).strip(),
                amount_min=amount_info.amount_min,
                amount_max=amount_info.amount_max,
                amount_midpoint=amount_info.amount_midpoint,
                comment=cleaned_comment,
                source_url=filing.source_url,
                is_drip=flags.is_drip,
                is_managed_account=flags.is_managed_account,
                bioguide_id=bioguide_id,
            )
        )

    return normalized
