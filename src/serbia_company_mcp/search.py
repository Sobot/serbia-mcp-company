"""Company search over the SQLite database, and contract-shaped results.

A query is resolved in steps:
1. An 8-digit query (spaces, dots allowed) is an MB: primary-key lookup.
2. Parse: text after the last comma, or trailing words, become a place filter when they name a
   municipality or city; legal-form words (doo, d.o.o., ad …) are dropped; the core is cut
   as the build cuts registered names.
3. Candidates: exact compact-name match, then FTS5 stages until one returns rows:
   core AND -> full name AND -> drop one word -> core OR. Every stage applies the filters.
4. Rerank bm25 with exact-name, all-words, active-status and place boosts; paginate.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Literal

from .db import CompanyDB, CompanyRow, Filters
from .normalize import (
    LEGAL_NOISE,
    QUERY_NOISE,
    STATUSES,
    clean_mb,
    core_name,
    drop_legal_forms,
    expand_place,
    is_cyrillic,
    norm_name,
    tokens,
    valid_mb,
)

CANDIDATES = 300
MAX_LIMIT = 20
MAX_OFFSET = 200
STALE_DAYS = 45  # monthly refresh plus the contract's 14-day margin

MatchLevel = Literal["exact", "all_words", "partial", "filter"]

COVERAGE_GAPS = [
    "PIB, street address, officers and history are not in APR open data; "
    "an official APR extract has them.",
    "Entrepreneurs (preduzetnici) and deleted companies are not in APR open data.",
]


class SearchError(ValueError):
    """A tool error the model can act on (contract error codes)."""

    def __init__(self, code: str, message: str, hint: str, **extra: object) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint
        self.extra = extra

    def to_dict(self) -> dict:
        return {"code": self.code, "message": self.message, "hint": self.hint, **self.extra}


# --------------------------------------------------------------------------- parsing


@dataclass
class ParsedQuery:
    words: list[str]
    """Folded words of the name part, legal-form words dropped (unless nothing else)."""
    core: list[str]
    """The distinctive part (normalize.core_name): what the `core` column holds."""
    place: list[str] = field(default_factory=list)


def parse_query(query: str, place_names: set[str]) -> ParsedQuery:
    """Split a free-text query into name words, the distinctive core, and a place.

    Only the text after the last comma can be a place, and only when it names a municipality
    or city: registered names are full of commas ('ZA PROIZVODNJU, PROMET I USLUGE …').
    """
    place: list[str] = []
    name_part, sep, tail = query.rpartition(",")
    tail_words = expand_place(tokens(tail)) if sep else []
    if tail_words and " ".join(tail_words) in place_names and tokens(name_part):
        place = tail_words
        words = tokens(name_part)
    else:
        words = tokens(query)

    if not place and len(words) > 1:
        # Trailing words that name a municipality or city ("posta srbije beograd", "… bg").
        expanded = [expand_place([w]) for w in words]
        for take in (3, 2, 1):
            if len(words) - take < 1:
                continue
            candidate = [t for group in expanded[-take:] for t in group]
            if " ".join(candidate) in place_names:
                place = candidate
                words = words[:-take]
                break

    # The core is cut exactly as the build cuts registered names (normalize.core_name), so a
    # pasted registered name meets its company's core.
    core = core_name(" ".join(words), frozenset(place)).split()
    words = drop_legal_forms(words)
    core = (
        [w for w in core if w not in QUERY_NOISE]
        or [w for w in words if w not in LEGAL_NOISE]
        or words
    )
    return ParsedQuery(words, core, place)


def _term(token: str) -> str:
    # One-letter prefixes would match half the register; keep them exact.
    return f'"{token}"' if len(token) < 2 else f'"{token}"*'


def _and(column: str, words: list[str]) -> str:
    return f"{column} : ({' AND '.join(_term(w) for w in words)})"


def fts_stages(parsed: ParsedQuery) -> list[str]:
    stages = [_and("core", parsed.core), _and("name", parsed.words)]
    if len(parsed.core) >= 3:
        for i in range(len(parsed.core)):
            stages.append(_and("core", parsed.core[:i] + parsed.core[i + 1 :]))
    if len(parsed.core) >= 2:
        stages.append(f"core : ({' OR '.join(_term(w) for w in parsed.core)})")
    return list(dict.fromkeys(stages))


# --------------------------------------------------------------------------- ranking


@dataclass
class Candidate:
    row: CompanyRow
    score: float
    match: MatchLevel


def _rerank(parsed: ParsedQuery, row: CompanyRow, bm25: float) -> tuple[float, MatchLevel]:
    core_words = row.core_norm.split()
    query_core = " ".join(parsed.core)
    score = bm25
    if row.core_norm == query_core:
        score -= 20
        level: MatchLevel = "exact"
    elif row.compact == "".join(parsed.core):
        score -= 15
        level = "exact"
    else:
        name_words = set(core_words) | set(norm_name(row.name).split())
        missing = [w for w in parsed.core if not any(n.startswith(w) for n in name_words)]
        if not missing:
            score -= 5
            level = "all_words"
        else:
            score += 6 * len(missing)
            level = "partial"
        score += 0.5 * max(0, len(core_words) - len(parsed.core))
        # Whole words beat prefixes: 'posta' is the word POŠTA, not the start of POSTANCI.
        score -= 3 * sum(1 for w in parsed.core if w in name_words)
        # Words matched in order at the start of the core name.
        for q, n in zip(parsed.core, core_words, strict=False):
            if not n.startswith(q):
                break
            score -= 2
    if row.status == "active":
        score -= 3
    if parsed.place and " ".join(parsed.place) in (row.municipality_norm, row.city_norm):
        score -= 6
    return score, level


# --------------------------------------------------------------------------- formatting


class Formatter:
    """Builds contract-shaped results from database rows."""

    def __init__(self, db: CompanyDB) -> None:
        self.db = db
        meta = db.meta
        self.snapshot_date = meta.get("snapshot_date", "")
        self.downloaded_at = meta.get("downloaded_at", "")

    @property
    def caveat(self) -> str:
        return (
            f"From the APR open-data register as exported on {self.snapshot_date}; "
            "an official APR extract is the authentic record."
        )

    def citation(self, mb: str) -> dict:
        now = datetime.now(UTC)
        age = None
        if self.downloaded_at:
            age = int((now - datetime.fromisoformat(self.downloaded_at)).total_seconds())
        return {
            "kind": "registry",
            "register": "apr",
            "record_id": mb,
            "record_uri": None,
            "source": f"apr-opendata@{self.snapshot_date}",
            "retrieved_at": now.isoformat(timespec="seconds"),
            "live": False,
            "cache_age_s": age,
            "caveat": self.caveat,
        }

    def company(self, r: CompanyRow, match: MatchLevel | None = None, cyr: bool = False) -> dict:
        if cyr and r.name_script == "cyrl":
            name = {"text": r.name, "script": "cyrl", "text_latin": r.name_lat}
        else:
            name = {"text": r.name_lat, "script": "latn", "text_latin": r.name_lat}
        municipality = r.municipality_cyr.title() if cyr else r.municipality_lat
        item: dict = {
            "mb": r.mb,
            "pib": None,
            "name": name,
            "short_name": None,
            "legal_form": r.legal_form_abbr,
            "legal_form_label": r.legal_form_cyr if cyr else r.legal_form_lat,
            "status": r.status,
            "status_label": r.status_label,
            "founded": r.founded,
            "registered_address": {
                "text": municipality,
                "address_id": None,
                "municipality": municipality,
            },
            "municipality_code": r.municipality_code,
            "main_activity": (
                {
                    "code": r.activity_code,
                    "name": (r.activity_cyr if cyr else r.activity_lat) or "",
                    "classification": r.activity_classification or "",
                }
                if r.activity_code
                else None
            ),
            "activities": [],
            "location": None,
            "citation": self.citation(r.mb),
        }
        if match:
            item["match"] = match
        return item


_STATUS_TEXT = {
    "active": "active",
    "in_liquidation": "in liquidation",
    "in_bankruptcy": "in bankruptcy",
    "deleted": "deleted",
    "other": "other status",
}


def describe(item: dict) -> str:
    text = f"{item['name']['text_latin']} (MB {item['mb']}), {_STATUS_TEXT[item['status']]}"
    text += f", {item['registered_address']['municipality']}"
    if item.get("founded"):
        text += f", founded {item['founded']}"
    return text


def envelope(
    summary: str,
    results: list[dict],
    caveats: list[str],
    *,
    snapshot_date: str | None = None,
    page: dict | None = None,
) -> dict:
    env = {
        "summary": summary[:400],
        "results": results,
        "caveats": list(dict.fromkeys(caveats)),
        "coverage_gaps": list(COVERAGE_GAPS),
    }
    if page is not None:
        env["page"] = page
    if snapshot_date:
        env["as_of_date"] = snapshot_date
    return env


# --------------------------------------------------------------------------- entry points


@dataclass(frozen=True)
class LookupFilters:
    municipality: str | None = None
    status: tuple[str, ...] = ()
    legal_form: str | None = None
    activity: str | None = None
    founded_from: str | None = None
    founded_to: str | None = None


class CompanySearch:
    def __init__(self, db: CompanyDB) -> None:
        self.db = db
        self.fmt = Formatter(db)
        self._places = db.place_names()
        self._forms = db.legal_forms()

    # ------------------------------------------------------------------ filters

    def _filters(self, f: LookupFilters, place: list[str]) -> tuple[Filters, list[str]]:
        """SQL filters plus caveats for filter values that matched nothing."""
        caveats: list[str] = []
        codes: tuple[str, ...] = ()
        place_text = " ".join(place)
        if f.municipality:
            norm = norm_name(" ".join(expand_place(tokens(f.municipality))))
            codes = tuple(self.db.municipalities_matching(norm))
            if not codes:
                raise SearchError(
                    "invalid_argument",
                    f"Unknown municipality: {f.municipality!r}.",
                    "Use a municipality or city name (any script) or its 5-digit APR code; "
                    "completion lists them.",
                )
        elif place_text:
            codes = tuple(self.db.municipalities_matching(place_text))
        bad = [s for s in f.status if s not in STATUSES]
        if bad:
            raise SearchError(
                "invalid_argument",
                f"Unknown status: {', '.join(bad)}.",
                f"Use any of: {', '.join(STATUSES)}.",
            )
        form_ids: tuple[int, ...] = ()
        if f.legal_form:
            want = norm_name(f.legal_form)
            form_ids = tuple(
                i for i, abbr, _lat, norm in self._forms if want in (norm_name(abbr), norm)
            )
            if not form_ids:
                raise SearchError(
                    "invalid_argument",
                    f"Unknown legal form: {f.legal_form!r}.",
                    "Use an abbreviation: "
                    + ", ".join(sorted({abbr for _i, abbr, _l, _n in self._forms}))
                    + ".",
                )
        activity = f.activity.strip().upper() if f.activity else None
        if activity and not (activity.isdigit() or (len(activity) == 1 and activity.isalpha())):
            raise SearchError(
                "invalid_argument",
                f"Bad activity code: {f.activity!r}.",
                "Use a KD2025 code or prefix (e.g. '62', '6210') or a section letter.",
            )
        for value in (f.founded_from, f.founded_to):
            if value:
                try:
                    date.fromisoformat(value)
                except ValueError:
                    raise SearchError(
                        "invalid_argument", f"Bad date: {value!r}.", "Use YYYY-MM-DD."
                    ) from None
        filters = Filters(
            municipality_codes=codes,
            statuses=tuple(f.status),
            legal_form_ids=form_ids,
            activity_prefix=activity if activity and activity.isdigit() else None,
            # A section letter filters by the codes listed under it.
            activity_codes=self.db.section_codes(activity)
            if activity and activity.isalpha()
            else (),
            founded_from=f.founded_from,
            founded_to=f.founded_to,
        )
        return filters, caveats

    # ------------------------------------------------------------------ lookup

    def lookup(
        self,
        query: str | None,
        filters: LookupFilters | None = None,
        limit: int = 10,
        offset: int = 0,
    ) -> dict:
        filters = filters or LookupFilters()
        limit = max(1, min(limit, MAX_LIMIT))
        offset = max(0, min(offset, MAX_OFFSET))
        caveats = [self.fmt.caveat]
        query = (query or "").strip()

        if query and (mb := clean_mb(query)):
            return self.get(mb)

        if not query:
            sql_filters, extra = self._filters(filters, [])
            if sql_filters.empty:
                raise SearchError(
                    "invalid_argument",
                    "Give a query (name or MB) or at least one filter.",
                    "e.g. query='pošta srbije' or municipality='Novi Sad' with activity='6210'.",
                )
            total = self.db.count(None, sql_filters)
            rows = self.db.browse(sql_filters, limit, offset)
            results = [self.fmt.company(r, "filter") for r in rows]
            summary = f"{total:,} companies match the filters"
            summary += f"; showing {len(results)} from {offset + 1}." if results else "."
            return envelope(
                summary,
                results,
                caveats + extra,
                snapshot_date=self.fmt.snapshot_date,
                page=_page(total, len(results), offset, limit),
            )

        cyr = is_cyrillic(query)
        parsed = parse_query(query, self._places)
        if not parsed.words:
            raise SearchError(
                "invalid_argument",
                "The query has no searchable words.",
                "Give part of the company name, or its 8-digit MB.",
            )
        sql_filters, extra = self._filters(filters, parsed.place)
        caveats += extra
        candidates, total = self._candidates(parsed, sql_filters)
        if not candidates and parsed.place and not filters.municipality:
            # The trailing words may be part of the name ("… novi sad" in the name itself).
            caveats.append(
                f"Nothing matched in '{' '.join(parsed.place)}'; searched the whole name."
            )
            parsed = ParsedQuery(parsed.words + parsed.place, parsed.core + parsed.place, place=[])
            sql_filters, _ = self._filters(filters, [])
            candidates, total = self._candidates(parsed, sql_filters)

        page_items = candidates[offset : offset + limit]
        results = [self.fmt.company(c.row, c.match, cyr) for c in page_items]
        if not results:
            summary = f"No company matches '{query}'."
            caveats.append(
                "Not found does not mean it does not exist: entrepreneurs and deleted "
                "companies are not in APR open data, and new ones appear after the next refresh."
            )
        else:
            best = results[0]
            summary = f"{total:,} match{'es' if total != 1 else ''} for '{query}'. "
            summary += f"Best: {describe(best)}."
            same = [c for c in candidates[:10] if c.row.core_norm == candidates[0].row.core_norm]
            if len(same) > 1:
                caveats.append(
                    f"{len(same)} companies share the name '{candidates[0].row.core_norm}'; "
                    "tell them apart by MB, municipality and status."
                )
        return envelope(
            summary,
            results,
            caveats,
            snapshot_date=self.fmt.snapshot_date,
            page=_page(total, len(results), offset, limit),
        )

    def _candidates(self, parsed: ParsedQuery, filters: Filters) -> tuple[list[Candidate], int]:
        # Exact compact-name hits ('amacoffee', 'ama-coffee') come first, whatever FTS says.
        exact = self.db.by_compact("".join(parsed.core), filters, 20)
        cands = {r.mb: Candidate(r, *_rerank(parsed, r, -50.0)) for r in exact}
        total = len(cands)
        for expr in fts_stages(parsed):
            rows = self.db.search(expr, filters, CANDIDATES)
            if not rows:
                continue
            extra = sum(1 for r, _ in rows if r.mb not in cands)
            for r, bm25 in rows:
                cands.setdefault(r.mb, Candidate(r, *_rerank(parsed, r, bm25)))
            # The stage total is exact; only the few compact hits outside it are added on.
            stage_total = self.db.count(expr, filters) if len(rows) >= CANDIDATES else len(rows)
            total = stage_total + (total - (len(rows) - extra))
            break
        ranked = sorted(cands.values(), key=lambda c: (c.score, c.row.mb))
        return ranked, total

    # ------------------------------------------------------------------ get

    def get(self, mb: str, include: tuple[str, ...] = ()) -> dict:
        mb = clean_mb(mb) or mb.strip()
        if not (len(mb) == 8 and mb.isdigit()):
            raise SearchError(
                "invalid_argument",
                f"An MB has 8 digits; got {mb!r}.",
                "Pass the matični broj, e.g. '07461429', or use company_lookup by name.",
            )
        row = self.db.by_mb(mb)
        if row is None:
            hint = "It may be deleted, an entrepreneur, or newer than this snapshot; "
            hint += "try company_lookup by name."
            if not valid_mb(mb):
                hint = "The MB's check digit is wrong: check for a typo. " + hint
            raise SearchError("not_found", f"No company with MB {mb}.", hint)
        caveats = [self.fmt.caveat]
        missing = [part for part in include if part in ("officers", "history")]
        if missing:
            caveats.append(
                f"{' and '.join(missing).capitalize()} are not in APR open data; "
                "an official APR extract has them."
            )
        item = self.fmt.company(row, "exact")
        summary = describe(item)
        if item["main_activity"]:
            summary += f"; activity {item['main_activity']['code']} {item['main_activity']['name']}"
        summary += "."
        return envelope(summary, [item], caveats, snapshot_date=self.fmt.snapshot_date)

    # ------------------------------------------------------------------ batch

    def batch_items(
        self, queries: list[str], filters: LookupFilters | None = None, start: int = 0
    ) -> list[dict]:
        """Best match per query (MBs looked up together); item index counts from `start`."""
        mbs = {q: m for q in queries if (m := clean_mb(q))}
        found = self.db.by_mbs(list(set(mbs.values())))
        items: list[dict] = []
        for i, query in enumerate(queries):
            result: dict | None = None
            candidates = 0
            caveats: list[str] = []
            if query in mbs:
                row = found.get(mbs[query])
                result = self.fmt.company(row, "exact") if row else None
                candidates = int(row is not None)
            elif query.strip():
                try:
                    env = self.lookup(query, filters, limit=1)
                except SearchError as exc:
                    caveats.append(exc.message)
                else:
                    result = env["results"][0] if env["results"] else None
                    candidates = env.get("page", {}).get("total", len(env["results"]))
                    caveats += env["caveats"][1:]
            items.append(
                {
                    "index": start + i,
                    "query": query,
                    "result": result,
                    "candidates": candidates,
                    "caveats": caveats,
                }
            )
        return items

    def batch_envelope(self, items: list[dict]) -> dict:
        by_status = Counter(it["result"]["status"] for it in items if it["result"])
        matched = sum(by_status.values())
        parts = [f"{len(items)} checked"]
        parts += [f"{n} {_STATUS_TEXT[s]}" for s, n in by_status.most_common()]
        if matched < len(items):
            parts.append(f"{len(items) - matched} not found")
        summary = ", ".join(parts) + "."
        caveats = [self.fmt.caveat]
        if any(it["result"] and it["candidates"] > 1 for it in items):
            caveats.append(
                "Name queries return the best match only; check rows with several candidates by MB."
            )
        return {
            "summary": summary,
            "items": items,
            "matched": matched,
            "unmatched": len(items) - matched,
            "by_status": dict(by_status),
            "caveats": caveats,
            "coverage_gaps": list(COVERAGE_GAPS),
            "as_of_date": self.fmt.snapshot_date,
        }

    def batch(self, queries: list[str], filters: LookupFilters | None = None) -> dict:
        return self.batch_envelope(self.batch_items(queries, filters))

    # ------------------------------------------------------------------ about

    def about(self) -> dict:
        meta = self.db.meta
        stale = False
        snapshot = meta.get("snapshot_date")
        if snapshot:
            stale = (datetime.now(UTC).date() - date.fromisoformat(snapshot)).days > STALE_DAYS
        return {
            "domain": "company",
            "tools": ["company_lookup", "company_get", "company_lookup_batch"],
            "sources": [
                {
                    "name": "apr-opendata",
                    "mode": "indexed",
                    "enabled": True,
                    "backend": None,
                    "record_date": snapshot,
                    "stale": stale,
                }
            ],
            "gaps": list(COVERAGE_GAPS),
            "counts": self.db.counts,
            "source_sha256": meta.get("source_sha256"),
        }


def _page(total: int, shown: int, offset: int, limit: int) -> dict:
    nxt = offset + limit
    return {
        "total": total,
        "shown": shown,
        "offset": offset,
        "next_offset": nxt if nxt < min(total, MAX_OFFSET + limit) and nxt <= MAX_OFFSET else None,
    }
