"""Legislator canonicalization, party/state enrichment, and bioguide_id resolution."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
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
_NON_ALNUM_RE = re.compile(r"[^a-z0-9\s]")

# Honorifics, suffixes, and medical/professional credentials stripped anywhere in a name.
_STRIP_TOKENS: frozenset[str] = frozenset(
    {
        "hon",
        "honorable",
        "rep",
        "representative",
        "sen",
        "senator",
        "dr",
        "mr",
        "mrs",
        "ms",
        "miss",
        "jr",
        "sr",
        "ii",
        "iii",
        "iv",
        "v",
        "md",
        "facs",
        "phd",
        "dds",
        "dmd",
        "do",
        "jd",
        "esq",
        "rn",
        "cpa",
        "mba",
        "mph",
        "mha",
    }
)

_PARTY_MAP: dict[str, str] = {
    "democrat": "D",
    "democratic": "D",
    "d": "D",
    "republican": "R",
    "r": "R",
    "independent": "I",
    "i": "I",
}

# Bidirectional nickname equivalence groups for congressional first/middle name resolution.
_NICKNAME_GROUPS: tuple[frozenset[str], ...] = (
    frozenset({"rob", "bob", "bobby", "robbie", "robert"}),
    frozenset({"rick", "ricky", "rich", "richie", "dick", "richard"}),
    frozenset({"mike", "mikey", "michael"}),
    frozenset({"jim", "jimmy", "jamie", "james"}),
    frozenset({"bernie", "bernard", "bernardo"}),
    frozenset({"chris", "christopher"}),
    frozenset({"greg", "gregory"}),
    frozenset({"mitch", "mitchell"}),
    frozenset({"tom", "tommy", "thomas"}),
    frozenset({"tim", "timmy", "timothy"}),
    frozenset({"dan", "danny", "daniel"}),
    frozenset({"dave", "david"}),
    frozenset({"don", "donny", "donald"}),
    frozenset({"bill", "billy", "will", "willy", "william"}),
    frozenset({"joe", "joey", "joseph"}),
    frozenset({"josh", "joshua"}),
    frozenset({"matt", "matthew"}),
    frozenset({"steve", "steven", "stephen"}),
    frozenset({"tony", "anthony"}),
    frozenset({"ed", "eddie", "edward"}),
    frozenset({"ted", "teddy", "edward", "theodore"}),
    frozenset({"chuck", "charlie", "charles"}),
    frozenset({"pete", "peter"}),
    frozenset({"pat", "patrick", "patricia"}),
    frozenset({"ro", "rohit"}),
    frozenset({"suzie", "susie", "susan", "suzanne"}),
    frozenset({"debbie", "deb", "deborah", "debra"}),
    frozenset({"kathy", "kate", "katie", "katherine", "kathryn"}),
    frozenset({"liz", "beth", "betty", "elizabeth"}),
    frozenset({"andy", "andrew"}),
    frozenset({"alex", "alexander", "alexandra"}),
    frozenset({"ben", "benjamin"}),
    frozenset({"sam", "samuel"}),
    frozenset({"nick", "nicholas"}),
    frozenset({"brad", "bradley"}),
    frozenset({"jeff", "jeffrey"}),
    frozenset({"jerry", "gerald", "jerome"}),
    frozenset({"larry", "lawrence"}),
    frozenset({"jack", "john", "jonathan"}),
    frozenset({"jon", "jonathan"}),
    frozenset({"ken", "kenneth"}),
    frozenset({"ron", "ronald"}),
    frozenset({"hal", "harold"}),
    frozenset({"hank", "henry"}),
    frozenset({"al", "alan", "albert", "alfred"}),
    frozenset({"max", "maxwell"}),
    frozenset({"nick", "nicholas"}),
    frozenset({"guss", "gus", "augustus"}),
    frozenset({"chip", "charles"}),
    frozenset({"buddy", "earl"}),
)

_NICKNAME_INDEX: dict[str, frozenset[str]] = {}
for _group in _NICKNAME_GROUPS:
    for _tok in _group:
        _NICKNAME_INDEX[_tok] = _NICKNAME_INDEX.get(_tok, frozenset()) | _group

# Small explicit alias override map (normalized raw name -> bioguide_id) for rare filing edge cases.
EXPLICIT_ALIAS_BIOGUIDE: dict[str, str] = {
    "a mitchell mcconnell": "M000355",
    "bernardo moreno": "M001242",
    "james french hill": "H001072",
    "greg steube": "S001214",
}


@dataclass(frozen=True, slots=True)
class LegislatorInfo:
    canonical_name: str
    party: str
    state: str
    chamber: str = ""
    bioguide_id: str = ""
    aliases: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True, slots=True)
class LegislatorMatch:
    canonical_name: str
    party: str
    state: str
    bioguide_id: str
    matched: bool


def _only_strip_tokens(text: str) -> bool:
    tokens = _NON_ALNUM_RE.sub(" ", text.lower()).split()
    return bool(tokens) and all(tok in _STRIP_TOKENS for tok in tokens)


def normalize_person_name(name: str) -> str:
    """Normalize a politician name: strip honorifics, credentials, suffixes, and punctuation."""
    cleaned = " ".join(name.split()).strip()
    if not cleaned:
        return ""

    # Convert "Last, First" -> "First Last" unless trailing tokens are suffixes/credentials.
    if "," in cleaned:
        left, right = [p.strip() for p in cleaned.split(",", 1)]
        if left and right and not _only_strip_tokens(right):
            # Guard against "Neal Patrick MD, Facs Dunn" where comma separates credentials mid-name.
            left_tokens = _NON_ALNUM_RE.sub(" ", left.lower()).split()
            right_tokens = _NON_ALNUM_RE.sub(" ", right.lower()).split()
            if len(left_tokens) == 1 and right_tokens and right_tokens[0] not in _STRIP_TOKENS:
                cleaned = f"{right} {left}"

    cleaned = re.sub(r"\bthe\s+honorable\b", " ", cleaned, flags=re.IGNORECASE)
    tokens = _NON_ALNUM_RE.sub(" ", cleaned.lower()).split()
    filtered = [tok for tok in tokens if tok not in _STRIP_TOKENS]
    return " ".join(filtered)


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


def _given_name_variants(token: str) -> set[str]:
    if not token:
        return set()
    return set(_NICKNAME_INDEX.get(token, frozenset({token})))


def _candidate_given_last_keys(norm_name: str) -> list[tuple[str, str]]:
    """Generate (given, last) lookup keys from first name, middle names, and nickname expansions."""
    tokens = norm_name.split()
    if len(tokens) < 2:
        return []
    last = tokens[-1]
    given_tokens = [tokens[0]]
    # Include non-initial middle tokens (e.g. "james french hill" -> "french").
    for mid in tokens[1:-1]:
        if len(mid) > 1:
            given_tokens.append(mid)

    keys: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for gt in given_tokens:
        for variant in sorted(_given_name_variants(gt)):
            pair = (variant, last)
            if pair not in seen:
                seen.add(pair)
                keys.append(pair)
    return keys


class LegislatorLookup:
    """In-memory crosswalk resolving names to canonical_name, party, state, and bioguide_id."""

    def __init__(self, records: list[LegislatorInfo] | None = None) -> None:
        self._by_bioguide: dict[str, LegislatorInfo] = {}
        self._by_norm_cs: dict[tuple[str, str, str], LegislatorInfo] = {}
        self._by_norm_s: dict[tuple[str, str], LegislatorInfo] = {}
        self._by_norm_c: dict[tuple[str, str], LegislatorInfo] = {}
        self._by_norm: dict[str, LegislatorInfo] = {}

        self._by_gl_cs: dict[tuple[str, str, str, str], list[LegislatorInfo]] = {}
        self._by_gl_s: dict[tuple[str, str, str], list[LegislatorInfo]] = {}
        self._by_gl_c: dict[tuple[str, str, str], list[LegislatorInfo]] = {}
        self._by_gl: dict[tuple[str, str], list[LegislatorInfo]] = {}

        self._by_last_cs: dict[tuple[str, str, str], list[LegislatorInfo]] = {}
        self._by_last_s: dict[tuple[str, str], list[LegislatorInfo]] = {}

        merged = self._consolidate_by_bioguide(records or [])
        for rec in merged:
            self._index(rec)

    @staticmethod
    def _consolidate_by_bioguide(records: list[LegislatorInfo]) -> list[LegislatorInfo]:
        """Ensure every bioguide_id has one canonical_name while indexing all name aliases."""
        by_bio: dict[str, list[LegislatorInfo]] = {}
        without_bio: list[LegislatorInfo] = []
        for rec in records:
            if rec.bioguide_id:
                by_bio.setdefault(rec.bioguide_id, []).append(rec)
            else:
                without_bio.append(rec)

        consolidated: list[LegislatorInfo] = list(without_bio)
        for bio_id, group in by_bio.items():
            # Prefer a non-initial canonical display name (e.g. "Neal Dunn" over "W. Steube").
            def _name_rank(info: LegislatorInfo) -> tuple[int, int, str]:
                first_tok = info.canonical_name.split()[0] if info.canonical_name.split() else ""
                is_initial = 1 if len(first_tok.rstrip(".")) == 1 else 0
                return (is_initial, len(info.canonical_name), info.canonical_name)

            primary = sorted(group, key=_name_rank)[0]
            all_aliases: set[str] = set()
            for item in group:
                all_aliases.add(item.canonical_name)
                all_aliases.update(item.aliases)
            consolidated.append(
                LegislatorInfo(
                    canonical_name=primary.canonical_name,
                    party=primary.party,
                    state=primary.state,
                    chamber=primary.chamber,
                    bioguide_id=bio_id,
                    aliases=tuple(sorted(all_aliases)),
                )
            )
        return consolidated

    @staticmethod
    def _append_unique(bucket: list[LegislatorInfo], rec: LegislatorInfo) -> None:
        if rec.bioguide_id:
            if any(existing.bioguide_id == rec.bioguide_id for existing in bucket):
                return
        elif any(existing.canonical_name == rec.canonical_name for existing in bucket):
            return
        bucket.append(rec)

    def _index(self, rec: LegislatorInfo) -> None:
        if rec.bioguide_id:
            self._by_bioguide[rec.bioguide_id] = rec

        state = rec.state.upper()
        chamber = rec.chamber.lower()
        name_forms = [rec.canonical_name, *rec.aliases]

        for raw_form in name_forms:
            norm = normalize_person_name(raw_form)
            if not norm:
                continue
            self._by_norm[norm] = rec
            if state:
                self._by_norm_s[(norm, state)] = rec
            if chamber:
                self._by_norm_c[(norm, chamber)] = rec
            if chamber and state:
                self._by_norm_cs[(norm, chamber, state)] = rec

            for given, last in _candidate_given_last_keys(norm):
                self._append_unique(self._by_gl.setdefault((given, last), []), rec)
                if state:
                    self._append_unique(self._by_gl_s.setdefault((given, last, state), []), rec)
                if chamber:
                    self._append_unique(self._by_gl_c.setdefault((given, last, chamber), []), rec)
                if chamber and state:
                    self._append_unique(
                        self._by_gl_cs.setdefault((given, last, chamber, state), []),
                        rec,
                    )

            tokens = norm.split()
            if tokens and state:
                last = tokens[-1]
                self._append_unique(self._by_last_s.setdefault((last, state), []), rec)
                if chamber:
                    self._append_unique(
                        self._by_last_cs.setdefault((last, chamber, state), []),
                        rec,
                    )

    @staticmethod
    def _unique_candidate(candidates: list[LegislatorInfo]) -> LegislatorInfo | None:
        return candidates[0] if len(candidates) == 1 else None

    def _match_from_gl_keys(
        self,
        gl_keys: list[tuple[str, str]],
        *,
        chamber: str,
        state: str,
    ) -> LegislatorInfo | None:
        if chamber and state:
            for given, last in gl_keys:
                hit = self._unique_candidate(self._by_gl_cs.get((given, last, chamber, state), []))
                if hit is not None:
                    return hit
        if state:
            for given, last in gl_keys:
                hit = self._unique_candidate(self._by_gl_s.get((given, last, state), []))
                if hit is not None:
                    return hit
        if chamber:
            for given, last in gl_keys:
                hit = self._unique_candidate(self._by_gl_c.get((given, last, chamber), []))
                if hit is not None:
                    return hit
        for given, last in gl_keys:
            hit = self._unique_candidate(self._by_gl.get((given, last), []))
            if hit is not None:
                return hit
        return None

    def lookup_record(
        self,
        name: str,
        *,
        chamber: str = "",
        state_hint: str = "",
        party_hint: str = "",
    ) -> LegislatorMatch:
        """Resolve a filing name to canonical_name, party, state, and bioguide_id."""
        display = canonicalize_display_name(name)
        norm = normalize_person_name(name)
        state = state_hint.strip().upper()[:2]
        party = _normalize_party(party_hint)
        ch = chamber.strip().lower()

        match: LegislatorInfo | None = None

        # 1. Explicit alias override by bioguide_id (if loaded).
        override_bio = EXPLICIT_ALIAS_BIOGUIDE.get(norm)
        if override_bio and override_bio in self._by_bioguide:
            match = self._by_bioguide[override_bio]

        # 2. Exact normalized full name match (chamber+state > state > chamber > global).
        if match is None and norm:
            if ch and state:
                match = self._by_norm_cs.get((norm, ch, state))
            if match is None and state:
                match = self._by_norm_s.get((norm, state))
            if match is None and ch:
                match = self._by_norm_c.get((norm, ch))
            if match is None:
                match = self._by_norm.get(norm)

        # 3. Given-name / middle-name / nickname expansion match.
        if match is None and norm:
            gl_keys = _candidate_given_last_keys(norm)
            if gl_keys:
                match = self._match_from_gl_keys(gl_keys, chamber=ch, state=state)

        # 4. Unique (last_name, chamber, state) or (last_name, state) disambiguation.
        tokens = norm.split()
        if match is None and tokens and state:
            last = tokens[-1]
            if ch:
                match = self._unique_candidate(self._by_last_cs.get((last, ch, state), []))
            if match is None:
                match = self._unique_candidate(self._by_last_s.get((last, state), []))

        if match is not None:
            return LegislatorMatch(
                canonical_name=match.canonical_name,
                party=match.party or party,
                state=match.state or state,
                bioguide_id=match.bioguide_id,
                matched=True,
            )

        return LegislatorMatch(
            canonical_name=display,
            party=party,
            state=state,
            bioguide_id="",
            matched=False,
        )

    def lookup(
        self,
        name: str,
        *,
        chamber: str = "",
        state_hint: str = "",
        party_hint: str = "",
    ) -> tuple[str, str]:
        """Backwards-compatible helper returning (party, state)."""
        resolved = self.lookup_record(
            name,
            chamber=chamber,
            state_hint=state_hint,
            party_hint=party_hint,
        )
        return (resolved.party, resolved.state)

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
                aliases=tuple(item.get("aliases") or ()),
            )
            for item in raw
        ]
        return cls(records)

    @staticmethod
    def build_compact_records(
        legislators_json: list[dict[str, Any]],
        *,
        min_term_end_year: int = 2012,
    ) -> list[dict[str, Any]]:
        """Extract one canonical record per legislator with full name/middle/nickname aliases."""
        compact: list[dict[str, Any]] = []
        seen_bioguides: set[str] = set()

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
            middle = str(name_block.get("middle") or "").strip()
            last = str(name_block.get("last") or "").strip()
            nickname = str(name_block.get("nickname") or "").strip()
            suffix = str(name_block.get("suffix") or "").strip()

            party = _normalize_party(str(latest.get("party") or ""))
            state = str(latest.get("state") or "").strip().upper()
            term_type = str(latest.get("type") or "").strip().lower()
            chamber = "house" if term_type == "rep" else ("senate" if term_type == "sen" else "")
            bioguide_id = str((entry.get("id") or {}).get("bioguide") or "")

            if bioguide_id and bioguide_id in seen_bioguides:
                continue
            if bioguide_id:
                seen_bioguides.add(bioguide_id)

            # Choose one consistent canonical display name per bioguide_id.
            canonical = official_full or " ".join(p for p in (first, last) if p)
            if not canonical:
                continue

            aliases: set[str] = {canonical}
            if first and last:
                aliases.add(f"{first} {last}")
            if first and middle and last:
                aliases.add(f"{first} {middle} {last}")
            if nickname and last:
                aliases.add(f"{nickname} {last}")
            if middle and last and len(middle.rstrip(".")) > 1:
                aliases.add(f"{middle} {last}")
            if first and last and suffix:
                aliases.add(f"{first} {last} {suffix}")

            compact.append(
                {
                    "canonical_name": canonical,
                    "party": party,
                    "state": state,
                    "chamber": chamber,
                    "bioguide_id": bioguide_id,
                    "aliases": sorted(aliases),
                }
            )

        compact.sort(
            key=lambda r: (str(r["canonical_name"]), str(r["state"]), str(r["bioguide_id"]))
        )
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
