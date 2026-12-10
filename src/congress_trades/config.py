"""Configuration settings for the congressional trades pipeline."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

DEFAULT_USER_AGENT = (
    "congress-trades-feed/0.1 (+https://github.com/grip-budget/congress-trades-feed)"
)
DEFAULT_LOOKBACK_DAYS = 730


def _env_int(name: str, default: int, *, fallback_names: tuple[str, ...] = ()) -> int:
    for key in (name, *fallback_names):
        raw = os.getenv(key)
        if raw is not None and raw.strip():
            return int(raw.strip())
    return default


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return float(raw.strip())


def _env_bool(name: str, default: bool, *, fallback_names: tuple[str, ...] = ()) -> bool:
    for key in (name, *fallback_names):
        raw = os.getenv(key)
        if raw is not None and raw.strip():
            return raw.strip().lower() in {"1", "true", "yes", "on"}
    return default


def overlapping_years(as_of_date: date, lookback_days: int) -> list[int]:
    """Return every calendar year overlapping [as_of_date - lookback_days, as_of_date]."""
    if lookback_days < 0:
        raise ValueError("lookback_days must be non-negative")
    start_date = as_of_date - timedelta(days=lookback_days)
    return list(range(start_date.year, as_of_date.year + 1))


@dataclass(slots=True)
class PipelineConfig:
    """Runtime settings with environment-variable defaults."""

    data_dir: Path = field(default_factory=lambda: Path(os.getenv("CONGRESS_DATA_DIR", "data")))
    cache_dir: Path = field(
        default_factory=lambda: Path(os.getenv("CONGRESS_CACHE_DIR", ".cache/raw"))
    )
    lookback_days: int = field(
        default_factory=lambda: _env_int(
            "LOOKBACK_DAYS",
            DEFAULT_LOOKBACK_DAYS,
            fallback_names=("CONGRESS_LOOKBACK_DAYS",),
        )
    )
    full_refresh: bool = field(
        default_factory=lambda: _env_bool(
            "FULL_REFRESH",
            False,
            fallback_names=("CONGRESS_FULL_REFRESH",),
        )
    )
    min_text_chars: int = field(default_factory=lambda: _env_int("CONGRESS_MIN_TEXT_CHARS", 50))
    min_chars_per_page: int = field(
        default_factory=lambda: _env_int("CONGRESS_MIN_CHARS_PER_PAGE", 20)
    )
    request_timeout_seconds: float = field(
        default_factory=lambda: _env_float("CONGRESS_REQUEST_TIMEOUT", 30.0)
    )
    request_delay_seconds: float = field(
        default_factory=lambda: _env_float("CONGRESS_REQUEST_DELAY", 0.25)
    )
    user_agent: str = field(
        default_factory=lambda: os.getenv("CONGRESS_USER_AGENT", DEFAULT_USER_AGENT)
    )
    parser_version: int = 1
    keep_raw_cache: bool = field(default_factory=lambda: _env_bool("CONGRESS_KEEP_CACHE", False))
    checkpoint_interval: int = field(
        default_factory=lambda: _env_int("CONGRESS_CHECKPOINT_INTERVAL", 50)
    )

    @property
    def archive_dir(self) -> Path:
        return self.data_dir / "archive"

    @property
    def state_dir(self) -> Path:
        return self.data_dir / "state"

    @property
    def state_manifest_path(self) -> Path:
        return self.state_dir / "processed_filings.json"

    @property
    def legislators_lookup_path(self) -> Path:
        return self.state_dir / "legislators_lookup.json"

    @property
    def recent_export_path(self) -> Path:
        return self.data_dir / "congress_trades_recent.csv"

    @property
    def ticker_summary_path(self) -> Path:
        return self.data_dir / "congress_ticker_summary.csv"

    @property
    def parse_errors_path(self) -> Path:
        return self.data_dir / "parse_errors.csv"
