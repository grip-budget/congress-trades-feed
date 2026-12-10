"""Phase 1 connector for U.S. House of Representatives PTR filings (disclosures-clerk.house.gov)."""

from __future__ import annotations

import hashlib
import io
import re
import time
import zipfile
from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import Any

import httpx
import pdfplumber
from lxml import etree
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from congress_trades.config import PipelineConfig
from congress_trades.connectors.base import (
    FallbackExtractor,
    FilingParseResult,
    NoOpFallbackExtractor,
)
from congress_trades.models import Chamber, FilingMeta, FilingStatus, RawTradeRow
from congress_trades.normalizer.pipeline import parse_flexible_date

HOUSE_BASE_URL = "https://disclosures-clerk.house.gov"
HOUSE_FD_ZIP_TEMPLATE = "{base}/public_disc/financial-pdfs/{year}FD.zip"
HOUSE_PTR_PDF_TEMPLATE = "{base}/public_disc/ptr-pdfs/{year}/{doc_id}.pdf"

_OWNER_TOKENS = {"SP", "JT", "DC", "SELF"}

# Matches transaction lines in borderless/text-extracted House PTR PDFs:
# [optional owner] <asset> <P|S|S (partial)|E> <MM/DD/YYYY> <MM/DD/YYYY> <$amount...>
_TX_LINE_RE = re.compile(
    r"^(?:(?P<owner>SP|JT|DC|Self)\s+)?"
    r"(?P<asset>.+?)\s+"
    r"(?P<tx_type>S\s*\(partial\)|S\s*\(full\)|Sale\s*\(partial\)|Sale\s*\(full\)|Purchase|Sale|Exchange|P|S|E)\s+"
    r"(?P<tx_date>\d{1,2}/\d{1,2}/\d{2,4})\s+"
    r"(?P<notif_date>\d{1,2}/\d{1,2}/\d{2,4})\s+"
    r"(?P<amount>(?:\$|Over\s+\$|None).+)$",
    re.IGNORECASE,
)

# Metadata continuation lines commonly emitted inside House Clerk PTR PDFs
_META_LINE_RE = re.compile(
    r"^(?P<label>F\s*S|Filing\s+Status|D|Description|S\s*O|Subholding\s+Of|C|Comment|L|Location)"
    r"\s*:\s*(?P<value>.*)$",
    re.IGNORECASE,
)
_META_LABEL_MAP: dict[str, str] = {
    "fs": "Filing Status",
    "filingstatus": "Filing Status",
    "d": "Description",
    "description": "Description",
    "so": "Subholding Of",
    "subholdingof": "Subholding Of",
    "c": "Comment",
    "comment": "Comment",
    "l": "Location",
    "location": "Location",
}
_AMOUNT_CONT_RE = re.compile(
    r"^(?P<prefix>.*?)\s*(?P<amt>\$\s*[0-9][0-9,]*(?:\.[0-9]+)?(?:\s*\+)?)$"
)
_HOUSE_CODE_RE = re.compile(r"\[([A-Z]{2})\]")
_HEADER_SKIP_RE = re.compile(
    r"^(?:ID\s+Owner\s+Asset|Owner\s+Asset|Asset\s+Transaction|Type\s+Date\s+Gains|"
    r"\$200\?|Filing\s+ID|Clerk\s+of\s+the\s+House|"
    r"P\s*E\s*R\s*I\s*O\s*D\s*I\s*C|P\s+T\s+R\b|F\s+I\b|T\b$|"
    r"Name:|Status:|State/District:|Page\s+\d+\s+of\s+\d+|"
    r"\*?\s*For\s+the\s+complete\s+list)",
    re.IGNORECASE,
)
_FOOTER_STOP_RE = re.compile(
    r"^(?:I\s+P\s+O\b|Initial\s+Public\s+Offerings|I\s+V\s+D\b|Investment\s+Vehicle\s+Details|"
    r"C\s+A\s+S\b|Certification\s+and\s+Signature|Yes\s+No$)",
    re.IGNORECASE,
)


def parse_house_fd_xml(
    xml_bytes: bytes,
    *,
    year: int,
    base_url: str = HOUSE_BASE_URL,
) -> list[FilingMeta]:
    """Parse House annual FD XML index bytes and return PTR (FilingType='P') records."""
    parser = etree.XMLParser(recover=True, remove_blank_text=True)
    root = etree.fromstring(xml_bytes, parser=parser)
    filings: list[FilingMeta] = []

    for member in root.findall(".//Member"):
        filing_type = (member.findtext("FilingType") or "").strip().upper()
        if filing_type != "P":
            continue

        doc_id = (member.findtext("DocID") or "").strip()
        if not doc_id:
            continue

        first = (member.findtext("First") or "").strip()
        last = (member.findtext("Last") or "").strip()
        suffix = (member.findtext("Suffix") or "").strip()
        name_parts = [p for p in (first, last, suffix) if p]
        politician_name = " ".join(name_parts) or "Unknown"

        filing_date_raw = (member.findtext("FilingDate") or "").strip()
        disclosure_date = parse_flexible_date(filing_date_raw) or date(year, 1, 1)

        state_dst = (member.findtext("StateDst") or "").strip().upper()
        state_hint = state_dst[:2] if len(state_dst) >= 2 and state_dst[:2].isalpha() else ""

        xml_year_raw = (member.findtext("Year") or "").strip()
        filing_year = int(xml_year_raw) if xml_year_raw.isdigit() else year

        source_url = HOUSE_PTR_PDF_TEMPLATE.format(
            base=base_url.rstrip("/"),
            year=filing_year,
            doc_id=doc_id,
        )

        filings.append(
            FilingMeta(
                chamber=Chamber.HOUSE,
                filing_id=doc_id,
                filing_year=filing_year,
                politician_name=politician_name,
                disclosure_date=disclosure_date,
                source_url=source_url,
                state_hint=state_hint,
                raw_metadata={
                    "prefix": (member.findtext("Prefix") or "").strip(),
                    "state_dst": state_dst,
                    "filing_type": filing_type,
                },
            )
        )

    filings.sort(key=lambda f: (f.disclosure_date, f.filing_id))
    return filings


def extract_xml_from_house_zip(zip_bytes: bytes) -> bytes:
    """Extract the FD XML payload from a House {year}FD.zip archive in memory."""
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        xml_names = [name for name in zf.namelist() if name.lower().endswith(".xml")]
        if not xml_names:
            raise ValueError("House FD ZIP archive did not contain an XML file")
        return zf.read(xml_names[0])


def _clean_cell(val: str | None) -> str:
    if not val:
        return ""
    cleaned = val.replace("\x00", "").replace("\r", " ").replace("\n", " ")
    return " ".join(cleaned.split()).strip()


def _extract_house_code(text: str) -> str:
    match = _HOUSE_CODE_RE.search(text)
    return match.group(1) if match else ""


def _normalize_meta_line(label: str, value: str) -> str:
    key = "".join(label.lower().split())
    canonical = _META_LABEL_MAP.get(key, label.strip())
    return f"{canonical}: {value.strip()}".strip()


def _parse_tables_from_pdf(pdf: Any) -> list[RawTradeRow]:
    """Secondary fallback: parse structured gridded tables emitted by pdfplumber."""
    rows: list[RawTradeRow] = []
    col_map: dict[str, int] = {}

    for page in pdf.pages:
        tables = page.extract_tables() or []
        for table in tables:
            for raw_row in table:
                cells = [_clean_cell(c) for c in raw_row]
                if not any(cells):
                    continue

                lower_cells = [c.lower() for c in cells]
                if any("asset" in c for c in lower_cells) and any(
                    ("amount" in c or "transaction" in c) for c in lower_cells
                ):
                    col_map = _detect_table_columns(lower_cells)
                    continue

                if not col_map:
                    continue

                asset_idx = col_map.get("asset", 1)
                tx_idx = col_map.get("tx_type", asset_idx + 1)
                date_idx = col_map.get("tx_date", tx_idx + 1)
                notif_idx = col_map.get("notif_date", date_idx + 1)
                amount_idx = col_map.get("amount", notif_idx + 1)
                owner_idx = col_map.get("owner")

                def cell_at(idx: int | None, current_cells: list[str] = cells) -> str:
                    if idx is None or idx >= len(current_cells):
                        return ""
                    return current_cells[idx]

                asset_text = cell_at(asset_idx)
                tx_type = cell_at(tx_idx)
                tx_date = cell_at(date_idx)
                notif_date = cell_at(notif_idx)
                amount = cell_at(amount_idx)
                owner = cell_at(owner_idx)

                if not tx_type and not amount and rows:
                    continuation = " ".join(c for c in cells if c).strip()
                    if continuation:
                        prev = rows[-1]
                        prev.comment_raw = (
                            f"{prev.comment_raw} | {continuation}".strip(" |")
                            if prev.comment_raw
                            else continuation
                        )
                    continue

                if not asset_text or not (tx_type or amount):
                    continue

                asset_main, embedded_comment = _split_asset_and_metadata(asset_text)
                rows.append(
                    RawTradeRow(
                        owner_raw=owner,
                        asset_raw=asset_main,
                        asset_code_raw=_extract_house_code(asset_main),
                        transaction_type_raw=tx_type,
                        transaction_date_raw=tx_date,
                        notification_date_raw=notif_date,
                        amount_raw=amount,
                        comment_raw=embedded_comment,
                    )
                )

    return rows


def _detect_table_columns(lower_cells: list[str]) -> dict[str, int]:
    col_map: dict[str, int] = {}
    for idx, text in enumerate(lower_cells):
        if "owner" in text and "owner" not in col_map:
            col_map["owner"] = idx
        elif "asset" in text and "asset" not in col_map:
            col_map["asset"] = idx
        elif ("transaction" in text and "type" in text) or text == "type":
            col_map["tx_type"] = idx
        elif "notification" in text:
            col_map["notif_date"] = idx
        elif "date" in text and "tx_date" not in col_map:
            col_map["tx_date"] = idx
        elif "amount" in text:
            col_map["amount"] = idx
    return col_map


def _split_asset_and_metadata(asset_cell: str) -> tuple[str, str]:
    """Separate inline F S:/D:/S O:/Comment: notes merged into a table's Asset cell."""
    marker_re = re.compile(
        r"\b(?:F\s*S|Filing\s+Status|D|Description|S\s*O|Subholding\s+Of|C|Comment)\s*:",
        re.IGNORECASE,
    )
    match = marker_re.search(asset_cell)
    if not match:
        return (asset_cell, "")
    return (asset_cell[: match.start()].strip(), asset_cell[match.start() :].strip())


def _parse_lines_from_text(full_text: str) -> list[RawTradeRow]:
    """Primary parser: parse House PTR PDFs line-by-line handling shaded rows & wraps."""
    rows: list[RawTradeRow] = []
    in_metadata = False

    for raw_line in full_text.replace("\x00", "").splitlines():
        line = " ".join(raw_line.split()).strip()
        if not line:
            continue
        if _FOOTER_STOP_RE.match(line):
            break
        if _HEADER_SKIP_RE.match(line):
            continue

        tx_match = _TX_LINE_RE.match(line)
        if tx_match:
            owner = (tx_match.group("owner") or "").strip()
            asset = tx_match.group("asset").strip()
            amount = re.sub(r"\s+(?:Yes|No|✓|✔|X)$", "", tx_match.group("amount").strip())

            rows.append(
                RawTradeRow(
                    owner_raw=owner,
                    asset_raw=asset,
                    asset_code_raw=_extract_house_code(asset),
                    transaction_type_raw=tx_match.group("tx_type").strip(),
                    transaction_date_raw=tx_match.group("tx_date").strip(),
                    notification_date_raw=tx_match.group("notif_date").strip(),
                    amount_raw=amount,
                    comment_raw="",
                )
            )
            in_metadata = False
            continue

        if not rows:
            continue

        meta_match = _META_LINE_RE.match(line)
        if meta_match:
            formatted = _normalize_meta_line(meta_match.group("label"), meta_match.group("value"))
            prev = rows[-1]
            prev.comment_raw = (
                f"{prev.comment_raw} | {formatted}".strip(" |") if prev.comment_raw else formatted
            )
            in_metadata = True
            continue

        # Handle wrapped dollar range upper bound (potentially sharing a line with wrapped asset).
        prev = rows[-1]
        if prev.amount_raw.rstrip().endswith(("-", "\u2013", "\u2014")):
            amt_match = _AMOUNT_CONT_RE.match(line)
            if amt_match:
                prefix = amt_match.group("prefix").strip()
                prev.amount_raw = f"{prev.amount_raw} {amt_match.group('amt').strip()}".strip()
                if prefix and not in_metadata:
                    prev.asset_raw = f"{prev.asset_raw} {prefix}".strip()
                    if not prev.asset_code_raw:
                        prev.asset_code_raw = _extract_house_code(prev.asset_raw)
                continue

        if in_metadata:
            prev.comment_raw = f"{prev.comment_raw} {line}".strip()
        else:
            prev.asset_raw = f"{prev.asset_raw} {line}".strip()
            if not prev.asset_code_raw:
                prev.asset_code_raw = _extract_house_code(prev.asset_raw)

    return rows


def parse_house_ptr_pdf(
    pdf_bytes: bytes,
    filing: FilingMeta,
    *,
    min_text_chars: int = 50,
    min_chars_per_page: int = 20,
    fallback_extractor: FallbackExtractor | None = None,
) -> FilingParseResult:
    """Parse a House PTR PDF into RawTradeRows, detecting scanned/image-only PDFs."""
    content_sha = hashlib.sha256(pdf_bytes).hexdigest()
    fallback = fallback_extractor or NoOpFallbackExtractor()

    try:
        with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
            page_count = len(pdf.pages)
            page_texts: list[str] = []
            image_count = 0
            for page in pdf.pages:
                text = (page.extract_text() or "").replace("\x00", "").strip()
                page_texts.append(text)
                image_count += len(page.images)

            full_text = "\n".join(page_texts)
            extracted_chars = len("".join(full_text.split()))
            chars_per_page = extracted_chars / max(page_count, 1)

            is_scanned = extracted_chars < min_text_chars or (
                image_count > 0 and chars_per_page < min_chars_per_page
            )
            if is_scanned:
                recovered = fallback.extract(pdf_bytes, filing)
                if recovered:
                    return FilingParseResult(
                        filing=filing,
                        status=FilingStatus.PARSED,
                        trades=recovered,
                        content_sha256=content_sha,
                        page_count=page_count,
                        extracted_char_count=extracted_chars,
                    )
                return FilingParseResult(
                    filing=filing,
                    status=FilingStatus.SCANNED_PDF,
                    trades=[],
                    content_sha256=content_sha,
                    page_count=page_count,
                    extracted_char_count=extracted_chars,
                    error_detail=(
                        f"extracted {extracted_chars} chars across {page_count} page(s) "
                        f"({image_count} embedded image(s))"
                    ),
                )

            trades = _parse_lines_from_text(full_text)
            if not trades:
                trades = _parse_tables_from_pdf(pdf)

            if not trades:
                return FilingParseResult(
                    filing=filing,
                    status=FilingStatus.EMPTY_TABLES,
                    trades=[],
                    content_sha256=content_sha,
                    page_count=page_count,
                    extracted_char_count=extracted_chars,
                    error_detail=f"text present ({extracted_chars} chars) but 0 trade rows parsed",
                )

            return FilingParseResult(
                filing=filing,
                status=FilingStatus.PARSED,
                trades=trades,
                content_sha256=content_sha,
                page_count=page_count,
                extracted_char_count=extracted_chars,
            )
    except Exception as exc:
        return FilingParseResult(
            filing=filing,
            status=FilingStatus.PARSE_ERROR,
            trades=[],
            content_sha256=content_sha,
            error_detail=f"{type(exc).__name__}: {exc}",
        )


class _RetryableHttpError(RuntimeError):
    """Raised on HTTP 429/5xx responses so tenacity retries with exponential backoff."""


class HouseConnector:
    """Connector for U.S. House Clerk bulk FD XML index and PTR PDF filings."""

    def __init__(
        self,
        config: PipelineConfig,
        *,
        client: httpx.Client | None = None,
        fallback_extractor: FallbackExtractor | None = None,
        base_url: str = HOUSE_BASE_URL,
    ) -> None:
        self.config = config
        self.base_url = base_url.rstrip("/")
        self.fallback_extractor = fallback_extractor or NoOpFallbackExtractor()
        self._owns_client = client is None
        self._client = client or httpx.Client(
            timeout=config.request_timeout_seconds,
            follow_redirects=True,
            headers={"User-Agent": config.user_agent},
        )

    @property
    def chamber(self) -> Chamber:
        return Chamber.HOUSE

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> HouseConnector:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    @retry(
        reraise=True,
        stop=stop_after_attempt(4),
        wait=wait_exponential(multiplier=1, min=1, max=16),
        retry=retry_if_exception_type(
            (httpx.TransportError, httpx.TimeoutException, _RetryableHttpError)
        ),
    )
    def _get_bytes(self, url: str) -> httpx.Response:
        resp = self._client.get(url)
        if resp.status_code in {429, 500, 502, 503, 504}:
            retry_after = resp.headers.get("Retry-After", "").strip()
            if retry_after.isdigit():
                time.sleep(min(int(retry_after), 15))
            raise _RetryableHttpError(f"Transient HTTP {resp.status_code} for {url}")
        return resp

    def _maybe_cache(self, rel_path: str, payload: bytes) -> None:
        if not self.config.keep_raw_cache:
            return
        target: Path = self.config.cache_dir / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(payload)

    def fetch_filing_index(self, years: Sequence[int]) -> list[FilingMeta]:
        all_filings: list[FilingMeta] = []
        for year in sorted(set(years)):
            zip_url = HOUSE_FD_ZIP_TEMPLATE.format(base=self.base_url, year=year)
            resp = self._get_bytes(zip_url)
            if resp.status_code == 404:
                continue
            resp.raise_for_status()
            self._maybe_cache(f"house/{year}FD.zip", resp.content)
            xml_bytes = extract_xml_from_house_zip(resp.content)
            all_filings.extend(parse_house_fd_xml(xml_bytes, year=year, base_url=self.base_url))
        return all_filings

    def fetch_and_parse_filing(self, filing: FilingMeta) -> FilingParseResult:
        if self.config.request_delay_seconds > 0:
            time.sleep(self.config.request_delay_seconds)

        try:
            resp = self._get_bytes(filing.source_url)
            if resp.status_code >= 400:
                return FilingParseResult(
                    filing=filing,
                    status=FilingStatus.HTTP_ERROR,
                    error_detail=f"HTTP {resp.status_code} fetching {filing.source_url}",
                )
        except (httpx.HTTPError, _RetryableHttpError) as exc:
            return FilingParseResult(
                filing=filing,
                status=FilingStatus.HTTP_ERROR,
                error_detail=f"{type(exc).__name__}: {exc}",
            )

        pdf_bytes = resp.content
        self._maybe_cache(f"house/ptr/{filing.filing_year}/{filing.filing_id}.pdf", pdf_bytes)
        return parse_house_ptr_pdf(
            pdf_bytes,
            filing,
            min_text_chars=self.config.min_text_chars,
            min_chars_per_page=self.config.min_chars_per_page,
            fallback_extractor=self.fallback_extractor,
        )
