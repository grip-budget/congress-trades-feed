"""End-to-end offline integration test verifying idempotency, archives, errors, and Sheets CSVs."""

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
from congress_trades.models import PARSE_ERROR_CSV_COLUMNS, TRADE_CSV_COLUMNS
from congress_trades.runner import run_ingest

FIXTURES = Path(__file__).parent / "fixtures"


def _make_zip(filename: str, payload: bytes) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(filename, payload)
    return buf.getvalue()


@respx.mock
def test_pipeline_e2e_idempotent_two_runs(tmp_path: Path) -> None:
    xml_bytes = (FIXTURES / "house_fd_sample.xml").read_bytes()
    zip_bytes = _make_zip("2026FD.xml", xml_bytes)

    respx.get(f"{HOUSE_BASE_URL}/public_disc/financial-pdfs/2026FD.zip").mock(
        return_value=httpx.Response(200, content=zip_bytes)
    )
    respx.get(f"{HOUSE_BASE_URL}/public_disc/ptr-pdfs/2026/20026543.pdf").mock(
        return_value=httpx.Response(200, content=(FIXTURES / "house_ptr_options.pdf").read_bytes())
    )
    respx.get(f"{HOUSE_BASE_URL}/public_disc/ptr-pdfs/2026/20026544.pdf").mock(
        return_value=httpx.Response(200, content=(FIXTURES / "house_ptr_equities.pdf").read_bytes())
    )
    respx.get(f"{HOUSE_BASE_URL}/public_disc/ptr-pdfs/2026/20026545.pdf").mock(
        return_value=httpx.Response(200, content=(FIXTURES / "house_ptr_scanned.pdf").read_bytes())
    )

    cfg = PipelineConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / ".cache/raw",
        lookback_days=365,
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

    # Verify yearly partitioning (Dec 2025 Pelosi trade -> trades_2025.csv; rest -> trades_2026.csv)
    assert (cfg.archive_dir / "trades_2025.csv").exists()
    assert (cfg.archive_dir / "trades_2026.csv").exists()
    assert cfg.parse_errors_path.exists()
    assert cfg.state_manifest_path.exists()

    # Verify Sheets formatting invariants on recent export
    with cfg.recent_export_path.open("r", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        assert tuple(reader.fieldnames or ()) == TRADE_CSV_COLUMNS
        rows = list(reader)
        assert len(rows) == 8
        for row in rows:
            assert row["is_option"] in {"TRUE", "FALSE"}
            for num_col in ("amount_min", "amount_max", "amount_midpoint", "strike_price"):
                assert "$" not in row[num_col]
                assert "," not in row[num_col]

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

    # Run 2: Must skip all 3 filings and produce byte-for-byte identical outputs!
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

    snapshot_2 = {
        p.relative_to(cfg.data_dir): p.read_bytes()
        for p in sorted(cfg.data_dir.rglob("*"))
        if p.is_file()
    }
    assert snapshot_1 == snapshot_2
