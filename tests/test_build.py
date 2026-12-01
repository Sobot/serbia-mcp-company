from __future__ import annotations

import json
import sqlite3

from serbia_company_mcp import build as build_mod
from serbia_company_mcp import cache
from serbia_company_mcp.build import activity_rows, build, read_counts
from serbia_company_mcp.fetch import seed

from .conftest import FIXTURE_JSON, FIXTURE_TIME


def test_build_creates_tables_meta_and_fts(settings):
    snapshot = seed(settings, FIXTURE_JSON, now=FIXTURE_TIME)
    result = build(settings, snapshot)
    assert result.built
    expected = len(json.loads(FIXTURE_JSON.read_bytes())["Podaci"])
    assert result.counts["companies"] == expected
    assert result.counts["unknown_activity_codes"] == {}
    assert result.counts["mb_checksum_failures"] == 1  # 00006666
    con = sqlite3.connect(result.path)
    meta = dict(con.execute("SELECT key, value FROM meta"))
    assert meta["snapshot_date"] == "2026-11-30"
    assert meta["origin"] == "local"
    assert meta["source_sha256"] == snapshot.manifest.source_sha256
    assert con.execute("SELECT count(*) FROM company").fetchone()[0] == expected
    # Contentless FTS: matches come back by rowid, the row is read from `company`.
    rowid = con.execute(
        "SELECT rowid FROM company_fts WHERE company_fts MATCH 'core:posta AND core:srbije'"
    ).fetchone()[0]
    assert con.execute("SELECT mb FROM company WHERE rowid=?", (rowid,)).fetchone()[0] == (
        "07461429"
    )
    row = con.execute(
        "SELECT name_script, name_lat, core_norm FROM company WHERE mb='07461429'"
    ).fetchone()
    latin = "POŠTA SRBIJE DRUŠTVO S OGRANIČENOM ODGOVORNOŠĆU, BEOGRAD"
    assert row == ("cyrl", latin, "posta srbije")
    assert settings.current_link.resolve() == result.path
    assert not list(result.path.parent.glob("*.tmp"))


def test_same_key_is_not_rebuilt(settings):
    snapshot = seed(settings, FIXTURE_JSON, now=FIXTURE_TIME)
    first = build(settings, snapshot)
    mtime = first.path.stat().st_mtime_ns
    again = build(settings, snapshot)
    assert not again.built
    assert again.path == first.path
    assert again.path.stat().st_mtime_ns == mtime
    assert again.counts == read_counts(first.path)


def test_version_bump_changes_the_key(settings, monkeypatch):
    snapshot = seed(settings, FIXTURE_JSON, now=FIXTURE_TIME)
    first = build(settings, snapshot)
    monkeypatch.setattr(cache, "NORMALIZER_VERSION", 99)
    monkeypatch.setattr(build_mod, "NORMALIZER_VERSION", 99)
    monkeypatch.setattr(
        cache, "db_key", lambda sha, schema=1, norm=99: f"companies-{sha[:12]}-s{schema}-n{norm}"
    )
    second = build(settings, snapshot)
    assert second.built
    assert second.path != first.path


def test_activity_list_covers_kd2025_and_kd2010():
    rows = {r[0]: r for r in activity_rows()}
    assert rows["6210"][1] == "KD2025"
    assert rows["6201"][1] == "KD2010"  # still used by some companies
    assert rows["A"][3].startswith("ПОЉОПРИВРЕДА")  # section prefix 'А - ' stripped
    assert rows["6210"][4].startswith("Delatnosti računarskog")
