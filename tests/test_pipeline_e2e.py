"""End-to-end offline tests for incremental cache, retries, full-refresh, and CSV invariants."""

from __future__ import annotations

import csv
import io
import zipfile
from datetime import date
from pathlib import Path

import httpx
import respx

from congress_trades.config import PipelineConfig
from congress_trades.connectors.house import HOUSE_BASE_URL, HouseConnector
from congress_trades.legislators import LegislatorInfo, LegislatorLookup
from congress_trades.models import (
    PARSE_ERROR_CSV_COLUMNS,
    TICKER_SUMMARY_CSV_COLUMNS,
    TRADE_CSV_COLUMNS,
)
from congress_trades.runner import run_ingest

FIXTURES = Path(__file__).parent / "fixtures"


def _make_zip(filename: str, payload: bytes) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(filename, payload)
    return buf.getvalue()


@respx.mock
def test_pipeline_e2e_idempotent_two_runs_and_full_refresh(tmp_path: Path) -> None:
    xml_bytes = (FIXTURES / "house_fd_sample.xml").read_bytes()
    zip_bytes = _make_zip("2026FD.xml", xml_bytes)

    respx.get(f"{HOUSE_BASE_URL}/public_disc/financial-pdfs/2026FD.zip").mock(
        return_value=httpx.Response(200, content=zip_bytes)
    )
    opt_route = respx.get(f"{HOUSE_BASE_URL}/public_disc/ptr-pdfs/2026/20026543.pdf").mock(
        return_value=httpx.Response(200, content=(FIXTURES / "house_ptr_options.pdf").read_bytes())
    )
    eq_route = respx.get(f"{HOUSE_BASE_URL}/public_disc/ptr-pdfs/2026/20026544.pdf").mock(
        return_value=httpx.Response(200, content=(FIXTURES / "house_ptr_equities.pdf").read_bytes())
    )
    scan_route = respx.get(f"{HOUSE_BASE_URL}/public_disc/ptr-pdfs/2026/20026545.pdf").mock(
        return_value=httpx.Response(200, content=(FIXTURES / "house_ptr_scanned.pdf").read_bytes())
    )

    cfg = PipelineConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / ".cache/raw",
        lookback_days=730,
        request_delay_seconds=0.0,
    )
    lookup = LegislatorLookup(
        [
            LegislatorInfo("Nancy Pelosi", "D", "CA", "house", "P000197"),
            LegislatorInfo("Dan Crenshaw", "R", "TX", "house", "C001120"),
            LegislatorInfo("Josh Gottheimer", "D", "NJ", "house", "G000583"),
        ]
    )
    as_of = date(2026, 3, 1)

    with HouseConnector(cfg) as house:
        stats_1 = run_ingest(
            config=cfg,
            connectors=[house],
            years=[2026],
            as_of_date=as_of,
            legislators=lookup,
        )

    assert stats_1.indexed_filings == 3
    assert stats_1.processed_filings == 3
    assert stats_1.parsed_filings == 2
    assert stats_1.error_filings == 1
    assert stats_1.new_trades == 8
    assert stats_1.recent_export_rows == 8
    assert stats_1.summary_export_rows == 4  # AAPL, MSFT, NVDA, TSLA
    assert opt_route.call_count == 1
    assert eq_route.call_count == 1
    assert scan_route.call_count == 1

    # Verify yearly partitioning (Dec 2025 Pelosi trade -> trades_2025.csv; rest -> trades_2026.csv)
    assert (cfg.archive_dir / "trades_2025.csv").exists()
    assert (cfg.archive_dir / "trades_2026.csv").exists()
    assert cfg.parse_errors_path.exists()
    assert cfg.state_manifest_path.exists()

    # Verify Sheets formatting invariants and zero duplicate trade_ids
    with cfg.recent_export_path.open("r", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        assert tuple(reader.fieldnames or ()) == TRADE_CSV_COLUMNS
        rows = list(reader)
        assert len(rows) == 8
        assert len({r["trade_id"] for r in rows}) == 8
        for row in rows:
            assert row["is_option"] in {"TRUE", "FALSE"}
            for num_col in ("amount_min", "amount_max", "amount_midpoint", "strike_price"):
                assert "$" not in row[num_col]
                assert "," not in row[num_col]

    with cfg.ticker_summary_path.open("r", encoding="utf-8") as fh:
        s_reader = csv.DictReader(fh)
        assert tuple(s_reader.fieldnames or ()) == TICKER_SUMMARY_CSV_COLUMNS

    # Verify scanned PDF logged in parse_errors.csv
    with cfg.parse_errors_path.open("r", encoding="utf-8") as fh:
        err_reader = csv.DictReader(fh)
        assert tuple(err_reader.fieldnames or ()) == PARSE_ERROR_CSV_COLUMNS
        err_rows = list(err_reader)
        assert len(err_rows) == 1
        assert err_rows[0]["filing_id"] == "20026545"
        assert err_rows[0]["error_type"] == "scanned_pdf"

    # Snapshot all generated CSV + JSON bytes after Run 1
    snapshot_1 = {
        p.relative_to(cfg.data_dir): p.read_bytes()
        for p in sorted(cfg.data_dir.rglob("*"))
        if p.is_file()
    }

    # Run 2: Must hit incremental cache (zero PDF downloads!) and produce identical outputs
    with HouseConnector(cfg) as house:
        stats_2 = run_ingest(
            config=cfg,
            connectors=[house],
            years=[2026],
            as_of_date=as_of,
            legislators=lookup,
        )

    assert stats_2.indexed_filings == 3
    assert stats_2.skipped_filings == 3
    assert stats_2.processed_filings == 0
    assert stats_2.new_trades == 0
    assert opt_route.call_count == 1
    assert eq_route.call_count == 1
    assert scan_route.call_count == 1

    snapshot_2 = {
        p.relative_to(cfg.data_dir): p.read_bytes()
        for p in sorted(cfg.data_dir.rglob("*"))
        if p.is_file()
    }
    assert snapshot_1 == snapshot_2

    # Run 3: full_refresh=True forces re-download/re-parse with zero duplicate trade_ids
    with HouseConnector(cfg) as house:
        stats_3 = run_ingest(
            config=cfg,
            connectors=[house],
            years=[2026],
            full_refresh=True,
            as_of_date=as_of,
            legislators=lookup,
        )

    assert stats_3.processed_filings == 3
    assert stats_3.parsed_filings == 2
    assert stats_3.recent_export_rows == 8
    assert opt_route.call_count == 2
    assert eq_route.call_count == 2
    assert scan_route.call_count == 2
    with cfg.recent_export_path.open("r", encoding="utf-8") as fh:
        rows_after = list(csv.DictReader(fh))
        assert len(rows_after) == 8
        assert len({r["trade_id"] for r in rows_after}) == 8


@respx.mock
def test_transient_http_error_auto_retried_and_out_of_window_skipped(tmp_path: Path) -> None:
    xml_bytes = (FIXTURES / "house_fd_sample.xml").read_bytes()
    zip_bytes = _make_zip("2026FD.xml", xml_bytes)

    respx.get(f"{HOUSE_BASE_URL}/public_disc/financial-pdfs/2026FD.zip").mock(
        return_value=httpx.Response(200, content=zip_bytes)
    )
    # 20026543 disclosed 2026-01-21 -> skipped by min_disclosure_date=2026-02-01
    opt_route = respx.get(f"{HOUSE_BASE_URL}/public_disc/ptr-pdfs/2026/20026543.pdf").mock(
        return_value=httpx.Response(200, content=(FIXTURES / "house_ptr_options.pdf").read_bytes())
    )
    # 20026544 fails with 404 on Run 1, succeeds on Run 2 -> must auto-retry without reprocess flag
    eq_route = respx.get(f"{HOUSE_BASE_URL}/public_disc/ptr-pdfs/2026/20026544.pdf").mock(
        side_effect=[
            httpx.Response(404),
            httpx.Response(200, content=(FIXTURES / "house_ptr_equities.pdf").read_bytes()),
        ]
    )
    # 20026545 is a permanent scanned_pdf -> NOT re-downloaded on Run 2
    scan_route = respx.get(f"{HOUSE_BASE_URL}/public_disc/ptr-pdfs/2026/20026545.pdf").mock(
        return_value=httpx.Response(200, content=(FIXTURES / "house_ptr_scanned.pdf").read_bytes())
    )

    cfg = PipelineConfig(
        data_dir=tmp_path / "data",
        lookback_days=730,
        request_delay_seconds=0.0,
    )
    as_of = date(2026, 3, 1)

    with HouseConnector(cfg) as house:
        s1 = run_ingest(
            config=cfg,
            connectors=[house],
            years=[2026],
            min_disclosure_date=date(2026, 2, 1),
            as_of_date=as_of,
        )

    assert s1.out_of_window_filings == 1
    assert s1.processed_filings == 2
    assert s1.error_filings == 2
    assert opt_route.call_count == 0
    assert eq_route.call_count == 1
    assert scan_route.call_count == 1

    # Run 2: automatically retries HTTP_ERROR (20026544), skips scanned_pdf (20026545)
    with HouseConnector(cfg) as house:
        s2 = run_ingest(
            config=cfg,
            connectors=[house],
            years=[2026],
            min_disclosure_date=date(2026, 2, 1),
            as_of_date=as_of,
        )

    assert s2.out_of_window_filings == 1
    assert s2.skipped_filings == 1
    assert s2.processed_filings == 1
    assert s2.parsed_filings == 1
    assert s2.new_trades == 6
    assert eq_route.call_count == 2
    assert scan_route.call_count == 1
