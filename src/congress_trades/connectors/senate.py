"""Phase 2 connector for U.S. Senate eFD PTR filings (efdsearch.senate.gov)."""

from __future__ import annotations

import hashlib
import re
import time
from collections.abc import Sequence
from datetime import date

import httpx
from bs4 import BeautifulSoup, Tag
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from congress_trades.config import PipelineConfig
from congress_trades.connectors.base import FilingParseResult
from congress_trades.models import Chamber, FilingMeta, FilingStatus, RawTradeRow
from congress_trades.normalizer.pipeline import parse_flexible_date

SENATE_BASE_URL = "https://efdsearch.senate.gov"
SENATE_HOME_PATH = "/search/home/"
SENATE_SEARCH_PATH = "/search/"
SENATE_REPORT_DATA_PATH = "/search/report/data/"

# Senate eFD report_type ID 11 corresponds to Periodic Transaction Reports (PTRs).
SENATE_PTR_REPORT_TYPES = "[11]"
SENATE_PAGE_SIZE = 100

_REPORT_HREF_RE = re.compile(r"/search/view/(?P<kind>ptr|paper)/(?P<uuid>[^/]+)/?", re.IGNORECASE)
_ROLE_SUFFIX_RE = re.compile(r"\s*\((?:former\s+)?(?:senator|candidate)[^)]*\)\s*$", re.IGNORECASE)


def _clean_senate_name(first_raw: str, last_raw: str, filer_display: str) -> str:
    """Resolve a clean 'First Last' display name from Senate DataTables fields."""
    stripped_display = _ROLE_SUFFIX_RE.sub("", filer_display).strip()
    if "," in stripped_display:
        last_part, first_part = [p.strip() for p in stripped_display.split(",", 1)]
        if first_part and last_part:
            return " ".join(f"{first_part} {last_part}".split())

    combined = " ".join(f"{first_raw} {last_raw}".split()).strip()
    return combined or stripped_display or "Unknown"


def parse_senate_datatables_rows(
    rows: Sequence[Sequence[str]],
    *,
    year: int,
    base_url: str = SENATE_BASE_URL,
) -> list[FilingMeta]:
    """Convert raw Senate eFD DataTables JSON rows into FilingMeta objects."""
    filings: list[FilingMeta] = []
    clean_base = base_url.rstrip("/")

    for row in rows:
        if len(row) < 5:
            continue
        first_raw, last_raw, filer_display, link_html, received_raw = (
            str(row[0] or "").strip(),
            str(row[1] or "").strip(),
            str(row[2] or "").strip(),
            str(row[3] or "").strip(),
            str(row[4] or "").strip(),
        )

        link_soup = BeautifulSoup(link_html, "lxml")
        anchor = link_soup.find("a")
        href = str(anchor.get("href") or "").strip() if isinstance(anchor, Tag) else ""
        href_match = _REPORT_HREF_RE.search(href)
        if not href_match:
            continue

        view_kind = href_match.group("kind").lower()
        report_uuid = href_match.group("uuid").strip()
        disclosure_date = parse_flexible_date(received_raw) or date(year, 1, 1)
        politician_name = _clean_senate_name(first_raw, last_raw, filer_display)
        source_url = href if href.startswith("http") else f"{clean_base}{href}"

        filings.append(
            FilingMeta(
                chamber=Chamber.SENATE,
                filing_id=report_uuid,
                filing_year=disclosure_date.year,
                politician_name=politician_name,
                disclosure_date=disclosure_date,
                source_url=source_url,
                raw_metadata={
                    "view_kind": view_kind,
                    "first_name": first_raw,
                    "last_name": last_raw,
                    "filer_display": filer_display,
                },
            )
        )

    return filings


def _clean_html_cell(text: str) -> str:
    cleaned = " ".join(text.replace("\r", " ").replace("\n", " ").split()).strip()
    return "" if cleaned in {"--", "-", "N/A"} else cleaned


def parse_senate_ptr_html(html_text: str, filing: FilingMeta) -> FilingParseResult:
    """Parse an electronic Senate eFD PTR HTML report into RawTradeRows."""
    content_sha = hashlib.sha256(html_text.encode("utf-8", errors="replace")).hexdigest()

    try:
        soup = BeautifulSoup(html_text, "lxml")
        target_table = None
        col_map: dict[str, int] = {}

        for table in soup.find_all("table"):
            headers = [th.get_text(" ", strip=True).lower() for th in table.find_all("th")]
            if not headers:
                continue
            if any("asset" in h for h in headers) and any("amount" in h for h in headers):
                target_table = table
                col_map = _detect_senate_columns(headers)
                break

        if target_table is None:
            return FilingParseResult(
                filing=filing,
                status=FilingStatus.EMPTY_TABLES,
                trades=[],
                content_sha256=content_sha,
                error_detail="No transaction table found in Senate PTR HTML",
            )

        body = target_table.find("tbody") or target_table
        trades: list[RawTradeRow] = []

        for tr in body.find_all("tr"):
            tds = tr.find_all("td")
            if not tds:
                continue
            cells = [td.get_text(" ", strip=True) for td in tds]

            def cell_at(key: str, current_cells: list[str] = cells) -> str:
                idx = col_map.get(key)
                if idx is None or idx >= len(current_cells):
                    return ""
                return current_cells[idx]

            asset_raw = " ".join(cell_at("asset_name").split()).strip()
            amount_raw = " ".join(cell_at("amount").split()).strip()
            tx_type_raw = _clean_html_cell(cell_at("tx_type"))
            if not asset_raw and not amount_raw:
                continue

            trades.append(
                RawTradeRow(
                    owner_raw=_clean_html_cell(cell_at("owner")),
                    asset_raw=asset_raw,
                    asset_code_raw=_clean_html_cell(cell_at("asset_type")),
                    ticker_raw=_clean_html_cell(cell_at("ticker")),
                    transaction_type_raw=tx_type_raw,
                    transaction_date_raw=_clean_html_cell(cell_at("tx_date")),
                    notification_date_raw="",
                    amount_raw=amount_raw,
                    comment_raw=_clean_html_cell(cell_at("comment")),
                )
            )

        if not trades:
            return FilingParseResult(
                filing=filing,
                status=FilingStatus.EMPTY_TABLES,
                trades=[],
                content_sha256=content_sha,
                error_detail="Senate PTR HTML table contained 0 transaction rows",
            )

        return FilingParseResult(
            filing=filing,
            status=FilingStatus.PARSED,
            trades=trades,
            content_sha256=content_sha,
        )
    except Exception as exc:
        return FilingParseResult(
            filing=filing,
            status=FilingStatus.PARSE_ERROR,
            trades=[],
            content_sha256=content_sha,
            error_detail=f"{type(exc).__name__}: {exc}",
        )


def _detect_senate_columns(headers: list[str]) -> dict[str, int]:
    col_map: dict[str, int] = {}
    for idx, text in enumerate(headers):
        if "transaction date" in text or (text == "date" and "tx_date" not in col_map):
            col_map["tx_date"] = idx
        elif "owner" in text and "owner" not in col_map:
            col_map["owner"] = idx
        elif "ticker" in text and "ticker" not in col_map:
            col_map["ticker"] = idx
        elif "asset name" in text or ("asset" in text and "type" not in text):
            col_map["asset_name"] = idx
        elif "asset type" in text:
            col_map["asset_type"] = idx
        elif text == "type" or ("transaction" in text and "type" in text):
            col_map["tx_type"] = idx
        elif "amount" in text:
            col_map["amount"] = idx
        elif "comment" in text:
            col_map["comment"] = idx
    return col_map


class _RetryableHttpError(RuntimeError):
    """Raised on HTTP 429/5xx responses so tenacity retries with exponential backoff."""


class SenateConnector:
    """Connector for U.S. Senate eFD PTR filings handling CSRF/agreement sessions & HTML tables."""

    def __init__(
        self,
        config: PipelineConfig,
        *,
        client: httpx.Client | None = None,
        base_url: str = SENATE_BASE_URL,
    ) -> None:
        self.config = config
        self.base_url = base_url.rstrip("/")
        self._owns_client = client is None
        self._client = client or httpx.Client(
            timeout=config.request_timeout_seconds,
            follow_redirects=True,
            headers={"User-Agent": config.user_agent},
        )
        self._csrf_token: str = ""
        self._session_ready: bool = False

    @property
    def chamber(self) -> Chamber:
        return Chamber.SENATE

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> SenateConnector:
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
    def _request(self, method: str, url: str, **kwargs: object) -> httpx.Response:
        resp = self._client.request(method, url, **kwargs)  # type: ignore[arg-type]
        if resp.status_code in {429, 500, 502, 503, 504}:
            retry_after = resp.headers.get("Retry-After", "").strip()
            if retry_after.isdigit():
                time.sleep(min(int(retry_after), 15))
            raise _RetryableHttpError(f"Transient HTTP {resp.status_code} for {url}")
        return resp

    def _ensure_session(self, *, force: bool = False) -> None:
        """Perform the eFD terms-of-use handshake and store the active CSRF token."""
        if self._session_ready and not force:
            return

        home_url = f"{self.base_url}{SENATE_HOME_PATH}"
        resp_home = self._request("GET", home_url)
        resp_home.raise_for_status()

        soup = BeautifulSoup(resp_home.text, "lxml")
        csrf_input = soup.find("input", {"name": "csrfmiddlewaretoken"})
        form_token = str(csrf_input.get("value") or "") if isinstance(csrf_input, Tag) else ""
        cookie_token = self._client.cookies.get("csrftoken") or ""
        handshake_token = form_token or cookie_token
        if not handshake_token:
            raise RuntimeError("Could not locate csrfmiddlewaretoken on Senate eFD home page")

        resp_agree = self._request(
            "POST",
            home_url,
            data={
                "prohibition_agreement": "1",
                "csrfmiddlewaretoken": handshake_token,
            },
            headers={"Referer": home_url},
        )
        resp_agree.raise_for_status()

        self._csrf_token = (
            self._client.cookies.get("csrftoken")
            or self._client.cookies.get("csrf")
            or handshake_token
        )
        self._session_ready = True

    def fetch_filing_index(self, years: Sequence[int]) -> list[FilingMeta]:
        """Query the Senate eFD DataTables endpoint for PTR filings across target years."""
        self._ensure_session()
        by_id: dict[str, FilingMeta] = {}
        data_url = f"{self.base_url}{SENATE_REPORT_DATA_PATH}"
        search_referer = f"{self.base_url}{SENATE_SEARCH_PATH}"

        for year in sorted(set(years)):
            start = 0
            draw = 1
            while True:
                if self.config.request_delay_seconds > 0 and draw > 1:
                    time.sleep(self.config.request_delay_seconds)

                payload = {
                    "draw": str(draw),
                    "start": str(start),
                    "length": str(SENATE_PAGE_SIZE),
                    "report_types": SENATE_PTR_REPORT_TYPES,
                    "filer_types": "[]",
                    "submitted_start_date": f"01/01/{year} 00:00:00",
                    "submitted_end_date": f"12/31/{year} 23:59:59",
                    "candidate_state": "",
                    "senator_state": "",
                    "office_id": "",
                    "first_name": "",
                    "last_name": "",
                    "csrfmiddlewaretoken": self._csrf_token,
                }
                resp = self._request(
                    "POST",
                    data_url,
                    data=payload,
                    headers={
                        "Referer": search_referer,
                        "X-CSRFToken": self._csrf_token,
                        "X-Requested-With": "XMLHttpRequest",
                    },
                )
                if resp.status_code == 403:
                    self._ensure_session(force=True)
                    payload["csrfmiddlewaretoken"] = self._csrf_token
                    resp = self._request(
                        "POST",
                        data_url,
                        data=payload,
                        headers={
                            "Referer": search_referer,
                            "X-CSRFToken": self._csrf_token,
                            "X-Requested-With": "XMLHttpRequest",
                        },
                    )
                resp.raise_for_status()

                body = resp.json()
                raw_rows = body.get("data") or []
                for filing in parse_senate_datatables_rows(
                    raw_rows,
                    year=year,
                    base_url=self.base_url,
                ):
                    by_id[filing.filing_id] = filing

                total_filtered = int(body.get("recordsFiltered") or 0)
                start += len(raw_rows)
                draw += 1
                if not raw_rows or start >= total_filtered:
                    break

        return sorted(by_id.values(), key=lambda f: (f.disclosure_date, f.filing_id))

    def fetch_and_parse_filing(self, filing: FilingMeta) -> FilingParseResult:
        """Fetch and parse a single Senate PTR HTML page, routing paper scans to parse_errors."""
        view_kind = str(filing.raw_metadata.get("view_kind") or "").lower()
        if view_kind == "paper" or "/view/paper/" in filing.source_url.lower():
            return FilingParseResult(
                filing=filing,
                status=FilingStatus.PAPER_FILING,
                trades=[],
                error_detail="Senate paper-scanned filing (image-only; no electronic HTML table)",
            )

        self._ensure_session()
        if self.config.request_delay_seconds > 0:
            time.sleep(self.config.request_delay_seconds)

        search_referer = f"{self.base_url}{SENATE_SEARCH_PATH}"
        try:
            resp = self._request("GET", filing.source_url, headers={"Referer": search_referer})
            if "/search/home/" in str(resp.url) or resp.status_code == 403:
                self._ensure_session(force=True)
                resp = self._request("GET", filing.source_url, headers={"Referer": search_referer})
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

        return parse_senate_ptr_html(resp.text, filing)
