"""Legislator party and state enrichment backed by unitedstates/congress-legislators."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

LEGISLATORS_CURRENT_URL = (
    "https://unitedstates.github.io/congress-legislators/legislators-current.json"
)
LEGISLATORS_HISTORICAL_URL = (
    "https://unitedstates.github.io/congress-legislators/legislators-historical.json"
)

_PREFIX_RE = re.compile(
    r"^(?:hon\.?|rep\.?|sen\.?|dr\.?|mr\.?|mrs\.?|ms\.?|miss|the\s+honorable)\s+",
    re.IGNORECASE,
)
_SUFFIX_RE = re.compile(
    r",?\s+(?:jr\.?|sr\.?|ii|iii|iv|v|esq\.?|m\.?d\.?|ph\.?d\.?)$",
    re.IGNORECASE,
)
_NON_ALNUM_RE = re.compile(r"[^a-z0-9\s]")

_PARTY_MAP: dict[str, str] = {
    "democrat": "D",
    "democratic": "D",
    "d": "D",
    "republican": "R",
    "r": "R",
    "independent": "I",
    "i": "I",
}


@dataclass(frozen=True, slots=True)
class LegislatorInfo:
    canonical_name: str
    party: str
    state: str
    chamber: str = ""
    bioguide_id: str = ""


def normalize_person_name(name: str) -> str:
    """Normalize a politician's name for deterministic lookup matching."""
    cleaned = " ".join(name.split()).strip()
    if "," in cleaned:
        parts = [p.strip() for p in cleaned.split(",", 1)]
        # Convert "Last, First" -> "First Last" unless the second half is a suffix.
        if len(parts) == 2 and parts[1] and not _SUFFIX_RE.fullmatch(f", {parts[1]}"):
            cleaned = f"{parts[1]} {parts[0]}"
    while True:
        updated = _PREFIX_RE.sub("", cleaned).strip()
        if updated == cleaned:
            break
        cleaned = updated
    while True:
        updated = _SUFFIX_RE.sub("", cleaned).strip()
        if updated == cleaned:
            break
        cleaned = updated
    cleaned = _NON_ALNUM_RE.sub(" ", cleaned.lower())
    return " ".join(cleaned.split())


def canonicalize_display_name(name: str) -> str:
    """Produce a clean display name without honorific prefixes."""
    cleaned = " ".join(name.split()).strip()
    while True:
        updated = _PREFIX_RE.sub("", cleaned).strip()
        if updated == cleaned:
            break
        cleaned = updated
    return cleaned


def _normalize_party(raw_party: str) -> str:
    return _PARTY_MAP.get(raw_party.strip().lower(), "")


class LegislatorLookup:
    """In-memory crosswalk from politician name + optional state to party/state."""

    def __init__(self, records: list[LegislatorInfo] | None = None) -> None:
        self._by_name_state: dict[tuple[str, str], LegislatorInfo] = {}
        self._by_name: dict[str, LegislatorInfo] = {}
        self._by_first_last_state: dict[tuple[str, str], LegislatorInfo] = {}
        self._by_first_last: dict[str, LegislatorInfo] = {}
        self._by_last_state: dict[tuple[str, str], list[LegislatorInfo]] = {}

        for rec in records or []:
            self._index(rec)

    def _index(self, rec: LegislatorInfo) -> None:
        norm = normalize_person_name(rec.canonical_name)
        if not norm:
            return
        state = rec.state.upper()
        self._by_name[norm] = rec
        if state:
            self._by_name_state[(norm, state)] = rec

        tokens = norm.split()
        if len(tokens) >= 2:
            first_last = f"{tokens[0]} {tokens[-1]}"
            self._by_first_last[first_last] = rec
            if state:
                self._by_first_last_state[(first_last, state)] = rec
                self._by_last_state.setdefault((tokens[-1], state), []).append(rec)

    def lookup(
        self,
        name: str,
        *,
        state_hint: str = "",
        party_hint: str = "",
    ) -> tuple[str, str]:
        """Return (party, state) enriched from lookup with safe fallbacks."""
        norm = normalize_person_name(name)
        state = state_hint.strip().upper()[:2]
        party = _normalize_party(party_hint)

        match: LegislatorInfo | None = None
        if norm and state:
            match = self._by_name_state.get((norm, state))
        if match is None and norm:
            match = self._by_name.get(norm)

        tokens = norm.split()
        if match is None and len(tokens) >= 2:
            first_last = f"{tokens[0]} {tokens[-1]}"
            if state:
                match = self._by_first_last_state.get((first_last, state))
            if match is None:
                match = self._by_first_last.get(first_last)

        if match is None and len(tokens) >= 1 and state:
            candidates = self._by_last_state.get((tokens[-1], state), [])
            if len(candidates) == 1:
                match = candidates[0]

        if match is not None:
            return (party or match.party, state or match.state)
        return (party, state)

    @classmethod
    def load(cls, path: Path) -> LegislatorLookup:
        if not path.exists():
            return cls([])
        raw = json.loads(path.read_text(encoding="utf-8"))
        records = [
            LegislatorInfo(
                canonical_name=item["canonical_name"],
                party=item.get("party", ""),
                state=item.get("state", ""),
                chamber=item.get("chamber", ""),
                bioguide_id=item.get("bioguide_id", ""),
            )
            for item in raw
        ]
        return cls(records)

    @staticmethod
    def build_compact_records(
        legislators_json: list[dict[str, Any]],
        *,
        min_term_end_year: int = 2012,
    ) -> list[dict[str, str]]:
        """Extract compact legislator records from congress-legislators JSON arrays."""
        compact: list[dict[str, str]] = []
        seen_keys: set[tuple[str, str, str]] = set()

        for entry in legislators_json:
            terms = entry.get("terms") or []
            if not terms:
                continue
            latest = terms[-1]
            end_str = str(latest.get("end", ""))
            if len(end_str) >= 4 and end_str[:4].isdigit() and int(end_str[:4]) < min_term_end_year:
                continue

            name_block = entry.get("name") or {}
            official_full = str(name_block.get("official_full") or "").strip()
            first = str(name_block.get("first") or "").strip()
            last = str(name_block.get("last") or "").strip()
            nickname = str(name_block.get("nickname") or "").strip()
            party = _normalize_party(str(latest.get("party") or ""))
            state = str(latest.get("state") or "").strip().upper()
            term_type = str(latest.get("type") or "").strip().lower()
            chamber = "house" if term_type == "rep" else ("senate" if term_type == "sen" else "")
            bioguide_id = str((entry.get("id") or {}).get("bioguide") or "")

            candidate_names = [n for n in {official_full, f"{first} {last}".strip()} if n]
            if nickname and last:
                candidate_names.append(f"{nickname} {last}")

            for cname in sorted(set(candidate_names)):
                dedupe_key = (normalize_person_name(cname), state, bioguide_id)
                if dedupe_key in seen_keys:
                    continue
                seen_keys.add(dedupe_key)
                compact.append(
                    {
                        "canonical_name": cname,
                        "party": party,
                        "state": state,
                        "chamber": chamber,
                        "bioguide_id": bioguide_id,
                    }
                )

        compact.sort(key=lambda r: (r["canonical_name"], r["state"], r["bioguide_id"]))
        return compact


def refresh_legislators_lookup(
    output_path: Path,
    *,
    client: httpx.Client | None = None,
    timeout: float = 30.0,
) -> int:
    """Download congress-legislators JSON files and persist a compact lookup file."""
    owns_client = client is None
    http = client or httpx.Client(timeout=timeout, follow_redirects=True)
    try:
        combined: list[dict[str, Any]] = []
        for url in (LEGISLATORS_CURRENT_URL, LEGISLATORS_HISTORICAL_URL):
            resp = http.get(url)
            resp.raise_for_status()
            data = resp.json()
            if isinstance(data, list):
                combined.extend(data)
    finally:
        if owns_client:
            http.close()

    compact = LegislatorLookup.build_compact_records(combined)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(compact, indent=2) + "\n", encoding="utf-8")
    return len(compact)
