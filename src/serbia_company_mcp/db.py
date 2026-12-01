"""Read-only access to a built company database."""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path


@dataclass(frozen=True)
class CompanyRow:
    mb: str
    name: str
    name_script: str
    name_lat: str
    core_norm: str
    compact: str
    status: str
    status_label: str
    founded: str | None
    municipality_code: str
    municipality_cyr: str
    municipality_lat: str
    municipality_norm: str
    city_norm: str
    legal_form_cyr: str
    legal_form_lat: str
    legal_form_abbr: str
    activity_code: str | None
    activity_cyr: str | None
    activity_lat: str | None
    activity_classification: str | None


_SELECT = """
SELECT c.mb, c.name, c.name_script, COALESCE(c.name_lat, c.name), c.core_norm, c.compact,
       c.status, c.status_label, c.founded,
       m.code, m.name_cyr, m.name_lat, m.norm, m.city_norm,
       lf.name_cyr, lf.name_lat, lf.abbr,
       c.activity_code, a.name_cyr, a.name_lat, a.classification
FROM company c
JOIN municipality m ON m.code = c.municipality_code
JOIN legal_form lf ON lf.id = c.legal_form_id
LEFT JOIN activity a ON a.code = c.activity_code
"""


@dataclass(frozen=True)
class Filters:
    """SQL filters every search stage applies. Empty fields do not filter."""

    municipality_codes: tuple[str, ...] = ()
    statuses: tuple[str, ...] = ()
    legal_form_ids: tuple[int, ...] = ()
    activity_prefix: str | None = None
    activity_codes: tuple[str, ...] = ()
    founded_from: str | None = None
    founded_to: str | None = None

    def sql(self) -> tuple[str, list]:
        where, args = [], []
        for column, values in (
            ("c.municipality_code", self.municipality_codes),
            ("c.status", self.statuses),
            ("c.legal_form_id", self.legal_form_ids),
            ("c.activity_code", self.activity_codes),
        ):
            if values:
                where.append(f"{column} IN ({','.join('?' * len(values))})")
                args.extend(values)
        if self.activity_prefix:
            where.append("c.activity_code LIKE ? || '%'")
            args.append(self.activity_prefix)
        if self.founded_from:
            where.append("c.founded >= ?")
            args.append(self.founded_from)
        if self.founded_to:
            where.append("c.founded <= ?")
            args.append(self.founded_to)
        return (" AND ".join(where), args)

    @property
    def empty(self) -> bool:
        return not self.sql()[0]


class CompanyDB:
    """One read-only connection per thread; the file is opened immutable and memory-mapped."""

    def __init__(self, path: Path):
        self.path = Path(path)
        if not self.path.is_file():
            raise FileNotFoundError(self.path)
        self._local = threading.local()

    @property
    def con(self) -> sqlite3.Connection:
        con = getattr(self._local, "con", None)
        if con is None:
            con = sqlite3.connect(
                f"file:{self.path}?mode=ro&immutable=1", uri=True, check_same_thread=False
            )
            con.executescript(
                "PRAGMA query_only=ON; PRAGMA mmap_size=268435456; PRAGMA cache_size=-32768;"
            )
            self._local.con = con
        return con

    @cached_property
    def meta(self) -> dict[str, str]:
        return dict(self.con.execute("SELECT key, value FROM meta"))

    @property
    def counts(self) -> dict:
        return json.loads(self.meta.get("counts", "{}"))

    # ------------------------------------------------------------------ records

    def by_mb(self, mb: str) -> CompanyRow | None:
        row = self.con.execute(_SELECT + " WHERE c.rowid = ?", (int(mb),)).fetchone()
        return CompanyRow(*row) if row and row[0] == mb else None

    def by_mbs(self, mbs: Sequence[str]) -> dict[str, CompanyRow]:
        if not mbs:
            return {}
        marks = ",".join("?" * len(mbs))
        rows = self.con.execute(_SELECT + f" WHERE c.mb IN ({marks})", list(mbs))
        return {r[0]: CompanyRow(*r) for r in rows}

    def by_compact(self, compact: str, filters: Filters, limit: int) -> list[CompanyRow]:
        where, args = filters.sql()
        sql = _SELECT + " WHERE c.compact = ?" + (f" AND {where}" if where else "") + " LIMIT ?"
        return [CompanyRow(*r) for r in self.con.execute(sql, [compact, *args, limit])]

    def search(
        self, fts_query: str, filters: Filters, limit: int
    ) -> list[tuple[CompanyRow, float]]:
        """FTS5 candidates with their bm25 score (lower is better); [] on a bad query."""
        where, args = filters.sql()
        sql = (
            _SELECT.replace("SELECT ", "SELECT bm25(company_fts, 10.0, 2.0, 1.0), ", 1)
            + " JOIN company_fts ON company_fts.rowid = c.rowid"
            + " WHERE company_fts MATCH ?"
            + (f" AND {where}" if where else "")
            + " ORDER BY bm25(company_fts, 10.0, 2.0, 1.0) LIMIT ?"
        )
        try:
            rows = self.con.execute(sql, [fts_query, *args, limit]).fetchall()
        except sqlite3.OperationalError:
            return []
        return [(CompanyRow(*r[1:]), r[0]) for r in rows]

    def count(self, fts_query: str | None, filters: Filters) -> int:
        where, args = filters.sql()
        if fts_query:
            sql = (
                "SELECT count(*) FROM company c JOIN company_fts ON company_fts.rowid = c.rowid"
                " WHERE company_fts MATCH ?" + (f" AND {where}" if where else "")
            )
            args = [fts_query, *args]
        else:
            sql = "SELECT count(*) FROM company c" + (f" WHERE {where}" if where else "")
        try:
            return self.con.execute(sql, args).fetchone()[0]
        except sqlite3.OperationalError:
            return 0

    def browse(self, filters: Filters, limit: int, offset: int) -> list[CompanyRow]:
        """No query text: filtered list, active first, newest first."""
        where, args = filters.sql()
        sql = (
            _SELECT
            + (f" WHERE {where}" if where else "")
            + " ORDER BY c.status != 'active', c.founded DESC, c.mb LIMIT ? OFFSET ?"
        )
        return [CompanyRow(*r) for r in self.con.execute(sql, [*args, limit, offset])]

    # ------------------------------------------------------------------ dimensions

    def municipalities_matching(self, norm: str) -> list[str]:
        """Municipality codes whose name or city equals the folded place name."""
        rows = self.con.execute(
            "SELECT code FROM municipality"
            " WHERE norm = ? OR base_norm = ? OR city_norm = ? OR code = ?",
            (norm, norm, norm, norm),
        )
        return [r[0] for r in rows]

    def municipalities(self, prefix_norm: str, limit: int = 20) -> list[tuple[str, str]]:
        """(Latin name, code) whose name starts with the prefix, biggest first."""
        rows = self.con.execute(
            "SELECT name_lat, code FROM municipality WHERE norm LIKE ? || '%'"
            " ORDER BY n_companies DESC LIMIT ?",
            (prefix_norm, limit),
        )
        return list(rows)

    def place_names(self) -> set[str]:
        """Every folded municipality and city name, for query parsing."""
        rows = self.con.execute("SELECT norm, base_norm, city_norm FROM municipality")
        return {name for row in rows for name in row}

    def legal_forms(self) -> list[tuple[int, str, str, str]]:
        """(id, abbr, Latin name, norm)."""
        return list(self.con.execute("SELECT id, abbr, name_lat, norm FROM legal_form"))

    def activities(self, prefix: str, limit: int = 20) -> list[tuple[str, str]]:
        """(code, Latin name) by code prefix or folded name prefix."""
        rows = self.con.execute(
            "SELECT code, name_lat FROM activity WHERE code LIKE ? || '%' OR norm LIKE ? || '%'"
            " ORDER BY length(code), code LIMIT ?",
            (prefix.upper() if len(prefix) == 1 else prefix, prefix, limit),
        )
        return list(rows)

    def activity(self, code: str) -> tuple[str, str, str] | None:
        """(code, Latin name, classification)."""
        row = self.con.execute(
            "SELECT code, name_lat, classification FROM activity WHERE code = ?", (code,)
        ).fetchone()
        return tuple(row) if row else None

    def section_codes(self, section: str) -> tuple[str, ...]:
        rows = self.con.execute(
            "SELECT code FROM activity WHERE section = ? AND length(code) = 4", (section,)
        )
        return tuple(r[0] for r in rows)

    def status_counts(self) -> dict[str, int]:
        return dict(self.con.execute("SELECT status, count(*) FROM company GROUP BY status"))
