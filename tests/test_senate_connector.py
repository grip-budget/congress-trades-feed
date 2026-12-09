"""Offline unit and mocked-session tests for Phase 2 SenateConnector."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import httpx
import respx

from congress_trades.config import PipelineConfig
from congress_trades.connectors.senate import (
    SENATE_BASE_URL,
    SenateConnector,
    parse_senate_datatables_rows,
    parse_senate_ptr_html,
)
from congress_trades.legislators import LegislatorInfo, LegislatorLookup
from congress_trades.models import (
    AssetType,
    Chamber,
    FilingMeta,
    FilingStatus,
    OptionType,
    OwnerType,
    TickerStatus,
    TransactionType,
)
from congress_trades.normalizer.pipeline import normalize_filing_trades

FIXTURES = Path(__file__).parent / "fixtures"

_HOME_HTML = """
<html><body>
  <form method="post">
    <input type="checkbox" name="prohibition_agreement" value="1" />
    <input type="hidden" name="csrfmiddlewaretoken" value="test-csrf-token-123" />
  </form>
</body></html>
"""


def test_parse_senate_datatables_rows_electronic_and_paper() -> None:
    raw = [
        [
            "Thomas H",
            "Tuberville",
            "Tuberville, Tommy (Senator)",
            '<a href="/search/view/ptr/66d86a8b-53af-49e8-b99d-95da7b3bdbe6/">PTR</a>',
            "12/07/2026",
        ],
        [
            "Jane",
            "Doe",
            "Doe, Jane (Former Senator)",
            '<a href="/search/view/paper/aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee/">PTR</a>',
            "11/15/2026",
        ],
    ]
    filings = parse_senate_datatables_rows(raw, year=2026)
    assert len(filings) == 2

    elec = filings[0]
    assert elec.chamber == Chamber.SENATE
    assert elec.filing_id == "66d86a8b-53af-49e8-b99d-95da7b3bdbe6"
    assert elec.politician_name == "Tommy Tuberville"
    assert elec.disclosure_date == date(2026, 12, 7)
    assert elec.raw_metadata["view_kind"] == "ptr"

    paper = filings[1]
    assert paper.filing_id == "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    assert paper.politician_name == "Jane Doe"
    assert paper.raw_metadata["view_kind"] == "paper"


def test_parse_senate_ptr_html_fixture_equities_options_and_muni() -> None:
    filing = FilingMeta(
        chamber=Chamber.SENATE,
        filing_id="66d86a8b-53af-49e8-b99d-95da7b3bdbe6",
        filing_year=2026,
        politician_name="Tommy Tuberville",
        disclosure_date=date(2026, 12, 7),
        source_url=(f"{SENATE_BASE_URL}/search/view/ptr/66d86a8b-53af-49e8-b99d-95da7b3bdbe6/"),
    )
    html_text = (FIXTURES / "senate_ptr_sample.html").read_text(encoding="utf-8")
    res = parse_senate_ptr_html(html_text, filing)

    assert res.status == FilingStatus.PARSED
    assert len(res.trades) == 4

    lookup = LegislatorLookup([LegislatorInfo("Tommy Tuberville", "R", "AL", "senate", "T000278")])
    normalized = normalize_filing_trades(filing, res.trades, legislators=lookup)

    # Row 1: Ticker was '--', recovered from leading 'AAPL - Apple Inc.'
    r0 = normalized[0]
    assert r0.party == "R"
    assert r0.state == "AL"
    assert r0.ticker == "AAPL"
    assert r0.ticker_status == TickerStatus.VALID
    assert r0.transaction_type == TransactionType.SALE_PARTIAL
    assert r0.amount_min == 50001
    assert r0.amount_max == 100000

    # Row 2: Stock Option with <div class="text-muted"> metadata
    r1 = normalized[1]
    assert r1.ticker == "NVDA"
    assert r1.owner == OwnerType.SPOUSE
    assert r1.is_option is True
    assert r1.option_type == OptionType.CALL
    assert r1.strike_price == 140.0
    assert r1.expiration_date == date(2027, 1, 15)
    assert r1.transaction_type == TransactionType.PURCHASE

    # Row 3: Municipal Security with missing ticker
    r2 = normalized[2]
    assert r2.asset_type == AssetType.MUNICIPAL_BOND
    assert r2.ticker == ""
    assert r2.ticker_status == TickerStatus.MISSING

    # Row 4: Full sale
    r3 = normalized[3]
    assert r3.ticker == "MSFT"
    assert r3.transaction_type == TransactionType.SALE_FULL


@respx.mock
def test_senate_connector_csrf_handshake_datatables_and_paper_routing(tmp_path: Path) -> None:
    respx.get(f"{SENATE_BASE_URL}/search/home/").mock(
        return_value=httpx.Response(
            200,
            text=_HOME_HTML,
            headers={"set-cookie": "csrftoken=cookie-token-xyz; Path=/"},
        )
    )
    respx.post(f"{SENATE_BASE_URL}/search/home/").mock(
        return_value=httpx.Response(
            200,
            text="<html><body>Search</body></html>",
            headers={"set-cookie": "sessionid=abc123; Path=/"},
        )
    )
    respx.post(f"{SENATE_BASE_URL}/search/report/data/").mock(
        return_value=httpx.Response(
            200,
            json={
                "draw": 1,
                "recordsTotal": 2,
                "recordsFiltered": 2,
                "data": [
                    [
                        "Thomas H",
                        "Tuberville",
                        "Tuberville, Tommy (Senator)",
                        '<a href="/search/view/ptr/66d86a8b-53af-49e8-b99d-95da7b3bdbe6/">PTR</a>',
                        "12/07/2026",
                    ],
                    [
                        "Jane",
                        "Doe",
                        "Doe, Jane (Senator)",
                        (
                            '<a href="/search/view/paper/'
                            'aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee/">PTR</a>'
                        ),
                        "11/15/2026",
                    ],
                ],
            },
        )
    )
    respx.get(f"{SENATE_BASE_URL}/search/view/ptr/66d86a8b-53af-49e8-b99d-95da7b3bdbe6/").mock(
        return_value=httpx.Response(
            200,
            text=(FIXTURES / "senate_ptr_sample.html").read_text(encoding="utf-8"),
        )
    )

    cfg = PipelineConfig(data_dir=tmp_path / "data", request_delay_seconds=0.0)
    with SenateConnector(cfg) as senate:
        filings = senate.fetch_filing_index([2026])
        assert len(filings) == 2

        # Paper filing routes cleanly to PAPER_FILING without hitting HTTP
        paper_filing = next(f for f in filings if f.raw_metadata["view_kind"] == "paper")
        paper_res = senate.fetch_and_parse_filing(paper_filing)
        assert paper_res.status == FilingStatus.PAPER_FILING
        assert paper_res.trades == []

        # Electronic filing parses HTML table
        ptr_filing = next(f for f in filings if f.raw_metadata["view_kind"] == "ptr")
        ptr_res = senate.fetch_and_parse_filing(ptr_filing)
        assert ptr_res.status == FilingStatus.PARSED
        assert len(ptr_res.trades) == 4
