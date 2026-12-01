"""Build the read-only SQLite database from a raw snapshot.

Normalisation happens here, before FTS5 sees anything: FTS5's unicode61 tokenizer cannot
transliterate Cyrillic or fold đ, so every searchable column is a pre-folded shadow column
(see normalize.py) and the query side folds the same way.
"""

from __future__ import annotations

import csv
import io
import json
import re
import sqlite3
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

from . import __version__
from .cache import Snapshot, db_path_for, set_current, utcnow
from .config import NORMALIZER_VERSION, SCHEMA_VERSION, Settings
from .fetch import load_raw
from .normalize import (
    base_place,
    city_of,
    compact,
    core_name,
    is_cyrillic,
    latin_text,
    latin_title,
    legal_form_abbr,
    norm_name,
    script_of,
    status_code,
    tokens,
    valid_mb,
)

SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE municipality (
    code      TEXT PRIMARY KEY,
    name_cyr  TEXT NOT NULL,
    name_lat  TEXT NOT NULL,
    norm      TEXT NOT NULL,         -- 'palilula nis'
    base_norm TEXT NOT NULL,         -- 'palilula'
    city_norm TEXT NOT NULL,         -- 'nis'
    n_companies INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE legal_form (
    id       INTEGER PRIMARY KEY,
    name_cyr TEXT NOT NULL,
    name_lat TEXT NOT NULL,
    abbr     TEXT NOT NULL,
    norm     TEXT NOT NULL
);

CREATE TABLE activity (
    code           TEXT PRIMARY KEY,
    classification TEXT NOT NULL,
    section        TEXT NOT NULL,
    name_cyr       TEXT NOT NULL,
    name_lat       TEXT NOT NULL,
    norm           TEXT NOT NULL
);

CREATE TABLE company (
    rowid             INTEGER PRIMARY KEY,   -- int(mb)
    mb                TEXT NOT NULL UNIQUE,
    name              TEXT NOT NULL,         -- PoslovnoIme as published
    name_script       TEXT NOT NULL,         -- 'cyrl' | 'latn'
    name_lat          TEXT,                  -- Latin transliteration when name is Cyrillic
    core_norm         TEXT NOT NULL,         -- folded distinctive part (normalize.core_name)
    compact           TEXT NOT NULL,         -- core_norm without spaces
    municipality_code TEXT NOT NULL,
    status            TEXT NOT NULL,         -- contract enum
    status_label      TEXT NOT NULL,         -- APR label, verbatim
    legal_form_id     INTEGER NOT NULL,
    founded           TEXT,                  -- ISO date
    activity_code     TEXT
);

-- Contentless: rows are always read back from `company` by rowid.
CREATE VIRTUAL TABLE company_fts USING fts5(
    core, name, place,
    content = '',
    tokenize = 'unicode61 remove_diacritics 2',
    prefix = '2 3 4'
);
"""

INDEXES = """
CREATE INDEX company_municipality ON company(municipality_code, status);
CREATE INDEX company_activity ON company(activity_code);
CREATE INDEX company_legal_form ON company(legal_form_id);
CREATE INDEX company_founded ON company(founded);
CREATE INDEX company_compact ON company(compact);
CREATE INDEX municipality_norm ON municipality(norm);
CREATE INDEX municipality_base ON municipality(base_norm);
CREATE INDEX municipality_city ON municipality(city_norm);
"""

_BATCH = 20_000
_SECTION_PREFIX = re.compile(r"^\s*\S\s*-\s*")

Progress = Callable[[str], None]


@dataclass(frozen=True)
class BuildResult:
    path: Path
    built: bool
    """False when a database with the same key already existed."""
    counts: dict


def activity_rows() -> list[tuple[str, str, str, str, str, str]]:
    text = resources.files("serbia_company_mcp").joinpath("data/activity.csv").read_text("utf-8")
    rows = []
    for row in csv.DictReader(io.StringIO(text)):
        name = row["name"]
        if len(row["code"]) == 1:  # sections: 'А - ПОЉОПРИВРЕДА …' -> 'ПОЉОПРИВРЕДА …'
            name = _SECTION_PREFIX.sub("", name)
        rows.append(
            (
                row["code"],
                row["classification"],
                row["section"],
                name,
                latin_text(name),
                norm_name(name),
            )
        )
    return rows


def _load(con: sqlite3.Connection, snapshot: Snapshot, progress: Progress | None) -> dict:
    data = load_raw(snapshot.raw_path)
    say = progress or (lambda _msg: None)
    say(f"loaded {len(data.companies):,} companies ({data.snapshot_date})")

    con.executemany("INSERT INTO activity VALUES (?,?,?,?,?,?)", activity_rows())
    known_activity = {r[0] for r in con.execute("SELECT code FROM activity")}

    municipalities: dict[str, tuple] = {}
    legal_forms: dict[str, int] = {}
    per_municipality: Counter[str] = Counter()
    status_counts: Counter[str] = Counter()
    unknown_activity: Counter[str] = Counter()
    mb_failures = 0
    batch: list[tuple] = []
    fts: list[tuple] = []

    def flush() -> None:
        con.executemany("INSERT INTO company VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", batch)
        con.executemany("INSERT INTO company_fts(rowid, core, name, place) VALUES (?,?,?,?)", fts)
        batch.clear()
        fts.clear()

    for mb, row in data.companies.items():
        code = row["SifraOpstine"].strip()
        mun_name = row["NazivOpstine"].strip()
        if code not in municipalities:
            municipalities[code] = (
                code,
                mun_name,
                latin_title(mun_name),
                norm_name(mun_name),
                base_place(mun_name),
                city_of(mun_name),
            )
        place_norm = municipalities[code][3]
        city_norm = municipalities[code][5]

        form = row["NazivPravneForme"].strip()
        if form not in legal_forms:
            legal_forms[form] = len(legal_forms) + 1

        name = " ".join(row["PoslovnoIme"].split())
        place_tokens = frozenset(tokens(f"{place_norm} {city_norm}"))
        core = core_name(name, place_tokens)
        script = script_of(name)
        label = row["NazivStatus"].strip()
        status = status_code(label)
        activity = (row.get("SifraDelatnosti") or "").strip() or None
        if activity and activity not in known_activity:
            unknown_activity[activity] += 1
        if not valid_mb(mb):
            mb_failures += 1

        per_municipality[code] += 1
        status_counts[status] += 1
        batch.append(
            (
                int(mb),
                mb,
                name,
                script,
                latin_text(name) if is_cyrillic(name) else None,
                core,
                compact(core),
                code,
                status,
                label,
                legal_forms[form],
                row.get("DatumOsnivanja") or None,
                activity,
            )
        )
        place = place_norm if place_norm == city_norm else f"{place_norm} {city_norm}"
        fts.append((int(mb), core, norm_name(name), place))
        if len(batch) >= _BATCH:
            flush()
    flush()

    con.executemany(
        "INSERT INTO municipality VALUES (?,?,?,?,?,?,?)",
        [(*m, per_municipality[m[0]]) for m in municipalities.values()],
    )
    con.executemany(
        "INSERT INTO legal_form VALUES (?,?,?,?,?)",
        [
            (i, form, latin_text(form), legal_form_abbr(form), norm_name(form))
            for form, i in legal_forms.items()
        ],
    )
    say("indexing")
    con.executescript(INDEXES)
    con.execute("INSERT INTO company_fts(company_fts) VALUES('optimize')")

    counts = {
        "companies": len(data.companies),
        "municipalities": len(municipalities),
        "legal_forms": len(legal_forms),
        "activities": len(known_activity),
        "by_status": dict(status_counts.most_common()),
        "unknown_activity_codes": dict(unknown_activity.most_common()),
        "mb_checksum_failures": mb_failures,
    }
    m = snapshot.manifest
    meta = {
        "source_sha256": m.source_sha256,
        "snapshot_date": m.snapshot_date,
        "downloaded_at": m.downloaded_at,
        "origin": m.origin,
        "schema_version": str(SCHEMA_VERSION),
        "normalizer_version": str(NORMALIZER_VERSION),
        "built_at": utcnow().isoformat(),
        "built_by": f"serbia-company-mcp {__version__}",
        "counts": json.dumps(counts, ensure_ascii=False),
    }
    con.executemany("INSERT INTO meta VALUES (?,?)", meta.items())
    return counts


def build(
    settings: Settings,
    snapshot: Snapshot,
    *,
    force: bool = False,
    progress: Progress | None = None,
) -> BuildResult:
    """Build the database for snapshot unless one with the same key exists (or force)."""
    final = db_path_for(settings, snapshot.manifest.source_sha256)
    if final.is_file() and not force:
        set_current(settings, final)
        return BuildResult(final, built=False, counts=read_counts(final))

    final.parent.mkdir(parents=True, exist_ok=True)
    tmp = final.with_name(final.name + ".tmp")
    tmp.unlink(missing_ok=True)
    try:
        con = sqlite3.connect(tmp)
        try:
            con.executescript(
                "PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF; PRAGMA temp_store=MEMORY;"
                "PRAGMA cache_size=-262144; PRAGMA page_size=4096;"
            )
            con.executescript(SCHEMA)
            counts = _load(con, snapshot, progress)
            con.commit()
            con.execute("ANALYZE")
            con.commit()
            con.execute("VACUUM")
        finally:
            con.close()
        tmp.replace(final)
    finally:
        tmp.unlink(missing_ok=True)
    set_current(settings, final)
    return BuildResult(final, built=True, counts=counts)


def read_counts(path: Path) -> dict:
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        row = con.execute("SELECT value FROM meta WHERE key='counts'").fetchone()
        return json.loads(row[0]) if row else {}
    finally:
        con.close()
