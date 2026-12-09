"""Offline tests for the Phase 1 House connector against saved XML and PDF fixtures."""

from __future__ import annotations

import io
import zipfile
from datetime import date
from pathlib import Path

import httpx
import respx

from congress_trades.config import PipelineConfig
from congress_trades.connectors.house import (
    HOUSE_BASE_URL,
    HouseConnector,
    parse_house_fd_xml,
    parse_house_ptr_pdf,
)
from congress_trades.models import (
    AssetType,
    Chamber,
    FilingMeta,
    FilingStatus,
    OptionType,
    OwnerType,
    RawTradeRow,
    TickerStatus,
    TransactionType,
)
from congress_trades.normalizer.pipeline import normalize_filing_trades

FIXTURES = Path(__file__).parent / "fixtures"


def _make_zip(filename: str, payload: bytes) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(filename, payload)
    return buf.getvalue()


def test_parse_house_fd_xml_filters_to_ptrs_only() -> None:
    xml_bytes = (FIXTURES / "house_fd_sample.xml").read_bytes()
    filings = parse_house_fd_xml(xml_bytes, year=2026)

    assert [f.filing_id for f in filings] == ["20026543", "20026544", "20026545"]
    assert filings[0].politician_name == "Nancy Pelosi"
    assert filings[0].state_hint == "CA"
    assert filings[0].disclosure_date == date(2026, 1, 21)
    assert filings[0].source_url.endswith("/public_disc/ptr-pdfs/2026/20026543.pdf")


def test_parse_house_ptr_equities_pdf_fixture() -> None:
    filing = FilingMeta(
        chamber=Chamber.HOUSE,
        filing_id="20026544",
        filing_year=2026,
        politician_name="Dan Crenshaw",
        disclosure_date=date(2026, 2, 10),
        source_url="https://disclosures-clerk.house.gov/public_disc/ptr-pdfs/2026/20026544.pdf",
        state_hint="TX",
    )
    pdf_bytes = (FIXTURES / "house_ptr_equities.pdf").read_bytes()
    res = parse_house_ptr_pdf(pdf_bytes, filing)

    assert res.status == FilingStatus.PARSED
    assert len(res.trades) == 6

    normalized = normalize_filing_trades(filing, res.trades)
    assert normalized[0].ticker == "AAPL"
    assert normalized[0].owner == OwnerType.SPOUSE
    assert normalized[0].transaction_type == TransactionType.PURCHASE
    assert normalized[0].amount_min == 15001
    assert normalized[0].amount_max == 50000

    assert normalized[1].ticker == "MSFT"
    assert normalized[1].owner == OwnerType.JOINT
    assert normalized[1].transaction_type == TransactionType.SALE_PARTIAL

    # Split-lot NVDA trades must have unique deterministic IDs
    assert normalized[2].ticker == "NVDA"
    assert normalized[3].ticker == "NVDA"
    assert normalized[2].trade_id != normalized[3].trade_id

    # Muni bond & private fund classified cleanly without failing
    assert normalized[4].asset_type == AssetType.MUNICIPAL_BOND
    assert normalized[4].ticker_status == TickerStatus.MISSING
    assert normalized[5].asset_type == AssetType.PRIVATE_FUND
    assert normalized[5].ticker_status == TickerStatus.MISSING


def test_parse_house_ptr_options_pdf_fixture() -> None:
    filing = FilingMeta(
        chamber=Chamber.HOUSE,
        filing_id="20026543",
        filing_year=2026,
        politician_name="Nancy Pelosi",
        disclosure_date=date(2026, 1, 21),
        source_url="https://disclosures-clerk.house.gov/public_disc/ptr-pdfs/2026/20026543.pdf",
        state_hint="CA",
    )
    pdf_bytes = (FIXTURES / "house_ptr_options.pdf").read_bytes()
    res = parse_house_ptr_pdf(pdf_bytes, filing)

    assert res.status == FilingStatus.PARSED
    assert len(res.trades) == 2

    normalized = normalize_filing_trades(filing, res.trades)
    nvda = normalized[0]
    assert nvda.ticker == "NVDA"
    assert nvda.is_option is True
    assert nvda.option_type == OptionType.CALL
    assert nvda.strike_price == 80.0
    assert nvda.expiration_date == date(2027, 1, 16)
    assert nvda.amount_min == 250001
    assert nvda.amount_max == 500000

    tsla = normalized[1]
    assert tsla.ticker == "TSLA"
    assert tsla.is_option is True
    assert tsla.option_type == OptionType.PUT
    assert tsla.strike_price == 200.5
    assert tsla.expiration_date == date(2026, 6, 19)
    assert tsla.transaction_type == TransactionType.SALE_FULL


def test_parse_house_ptr_scanned_pdf_and_fallback_hook() -> None:
    filing = FilingMeta(
        chamber=Chamber.HOUSE,
        filing_id="20026545",
        filing_year=2026,
        politician_name="Josh Gottheimer",
        disclosure_date=date(2026, 2, 12),
        source_url="https://disclosures-clerk.house.gov/public_disc/ptr-pdfs/2026/20026545.pdf",
        state_hint="NJ",
    )
    pdf_bytes = (FIXTURES / "house_ptr_scanned.pdf").read_bytes()

    # Default NoOp fallback marks as scanned_pdf
    res = parse_house_ptr_pdf(pdf_bytes, filing)
    assert res.status == FilingStatus.SCANNED_PDF
    assert res.page_count == 1
    assert res.extracted_char_count == 0
    assert res.trades == []

    # Custom OCR/LLM fallback hook recovers trades cleanly
    class StubOcrFallback:
        def extract(self, raw_bytes: bytes, meta: FilingMeta) -> list[RawTradeRow]:
            return [
                RawTradeRow(
                    owner_raw="Self",
                    asset_raw="Alphabet Inc. (GOOGL) [ST]",
                    asset_code_raw="ST",
                    transaction_type_raw="P",
                    transaction_date_raw="02/01/2026",
                    amount_raw="$1,001 - $15,000",
                )
            ]

    recovered = parse_house_ptr_pdf(pdf_bytes, filing, fallback_extractor=StubOcrFallback())
    assert recovered.status == FilingStatus.PARSED
    assert len(recovered.trades) == 1


@respx.mock
def test_house_connector_http_index_and_pdf_fetch(tmp_path: Path) -> None:
    xml_bytes = (FIXTURES / "house_fd_sample.xml").read_bytes()
    zip_bytes = _make_zip("2026FD.xml", xml_bytes)
    respx.get(f"{HOUSE_BASE_URL}/public_disc/financial-pdfs/2026FD.zip").mock(
        return_value=httpx.Response(200, content=zip_bytes)
    )
    respx.get(f"{HOUSE_BASE_URL}/public_disc/ptr-pdfs/2026/20026543.pdf").mock(
        return_value=httpx.Response(200, content=(FIXTURES / "house_ptr_options.pdf").read_bytes())
    )

    cfg = PipelineConfig(data_dir=tmp_path / "data", request_delay_seconds=0.0)
    with HouseConnector(cfg) as connector:
        filings = connector.fetch_filing_index([2026])
        assert len(filings) == 3
        parsed = connector.fetch_and_parse_filing(filings[0])
        assert parsed.status == FilingStatus.PARSED
        assert len(parsed.trades) == 2


def test_parse_house_clerk_null_bytes_and_wrapped_asset_amount() -> None:
    from congress_trades.connectors.house import _parse_lines_from_text

    sample = (
        "Filing ID #20033718\n"
        "P\x00\x00\x00 T\x00\x00\x00 R\x00\x00\x00\n"
        "ID Owner Asset Transaction Date Notification Amount Cap.\n"
        "Type Date Gains >\n"
        "$200?\n"
        "International Business Machines P 12/12/2025 01/02/2026 $1,001 - $15,000\n"
        "Corporation Common Stock (IBM)\n"
        "[ST]\n"
        "F\x00\x00\x00 S\x00\x00\x00: New\n"
        "D\x00\x00\x00: Dividend reinvestment.\n"
        "JT Logan Rogersville MO Reorg No R 08 P 12/04/2025 12/05/2025 $100,001 -\n"
        "Sch 4.00% 3/1/2033 [GS] $250,000\n"
        "F\x00\x00\x00 S\x00\x00\x00: New\n"
        "S\x00\x00\x00 O\x00\x00\x00: Fidelity Trust\n"
        "I\x00\x00\x00 V\x00\x00\x00 D\x00\x00\x00\n"
        "Fidelity Trust (Owner: JT)\n"
    )
    rows = _parse_lines_from_text(sample)
    assert len(rows) == 2
    assert (
        rows[0].asset_raw == "International Business Machines Corporation Common Stock (IBM) [ST]"
    )
    assert rows[0].asset_code_raw == "ST"
    assert rows[0].comment_raw == "Filing Status: New | Description: Dividend reinvestment."
    assert rows[1].owner_raw == "JT"
    assert rows[1].asset_raw == "Logan Rogersville MO Reorg No R 08 Sch 4.00% 3/1/2033 [GS]"
    assert rows[1].amount_raw == "$100,001 - $250,000"
    assert rows[1].comment_raw == "Filing Status: New | Subholding Of: Fidelity Trust"
