"""Checks on the complete database: counts, script equivalence, goldens and latency.

Run with `pytest -m full` after `serbia-company-mcp data build` (or with SERBIA_COMPANY_DB).
"""

from __future__ import annotations

import json
import random
import statistics
import time

import pytest

from serbia_company_mcp.cache import latest_snapshot, resolve_db
from serbia_company_mcp.config import Settings
from serbia_company_mcp.db import CompanyDB
from serbia_company_mcp.normalize import latin_text
from serbia_company_mcp.search import CompanySearch

from .test_search import GOLDEN

pytestmark = pytest.mark.full


@pytest.fixture(scope="module")
def search() -> CompanySearch:
    path = resolve_db(Settings.from_env())
    if path is None:
        pytest.skip("no full database (run `data build` or set SERBIA_COMPANY_DB)")
    return CompanySearch(CompanyDB(path))


def test_counts_match_the_raw_snapshot(search):
    snap = latest_snapshot(Settings.from_env())
    if snap is None or snap.manifest.source_sha256 != search.db.meta["source_sha256"]:
        pytest.skip("raw snapshot for this database is not cached")
    raw = json.loads(snap.raw_path.read_bytes())["Podaci"]
    assert search.db.counts["companies"] == len(raw)
    sample = random.Random(1).sample(sorted(raw), 2000)
    found = search.db.by_mbs(sample)
    assert set(found) == set(sample)
    assert search.db.counts["unknown_activity_codes"] == {}
    assert search.db.counts["mb_checksum_failures"] < 5


@pytest.mark.parametrize(("query", "mb"), GOLDEN)
def test_golden(search, query, mb):
    assert search.lookup(query, limit=3)["results"][0]["mb"] == mb


def _sample(search, n: int, seed: int) -> list[tuple[str, str, str]]:
    rows = search.db.con.execute(
        "SELECT c.mb, c.name, m.name_lat FROM company c"
        " JOIN municipality m ON m.code = c.municipality_code"
        " WHERE c.status = 'active' ORDER BY c.rowid"
    ).fetchall()
    return random.Random(seed).sample(rows, n)


def test_name_lookup_accuracy(search):
    """The distinctive name plus the town finds the company in the top 5 almost always."""
    sample = _sample(search, 1000, 7)
    top1 = top5 = 0
    for mb, _name, town in sample:
        core = search.db.by_mb(mb).core_norm
        mbs = [r["mb"] for r in search.lookup(f"{core}, {town}", limit=5)["results"]]
        top1 += bool(mbs) and mbs[0] == mb
        top5 += mb in mbs
    print(f"\naccuracy core+town: top1 {top1 / 10:.1f}%  top5 {top5 / 10:.1f}%")
    assert top5 >= 950
    assert top1 >= 800


def test_full_registered_name_finds_the_company(search):
    """Pasting the name exactly as registered (commas, legal form, seat) finds it first."""
    sample = _sample(search, 1000, 13)
    top1 = sum(
        (r := search.lookup(name, limit=1)["results"]) and r[0]["mb"] == mb
        for mb, name, _town in sample
    )
    print(f"\naccuracy full name: top1 {top1 / 10:.1f}%")
    assert top1 >= 970


def test_scripts_give_the_same_answer(search):
    """A Cyrillic name and its Latin transliteration return the same first company."""
    rows = search.db.con.execute(
        "SELECT mb, name FROM company WHERE name_script = 'cyrl' ORDER BY rowid"
    ).fetchall()
    sample = random.Random(3).sample(rows, 200)
    same = 0
    for _mb, name in sample:
        a = search.lookup(name, limit=1)["results"]
        b = search.lookup(latin_text(name), limit=1)["results"]
        same += bool(a and b) and a[0]["mb"] == b[0]["mb"]
    assert same == len(sample)


def test_latency(search):
    queries = [name for _mb, name, _town in _sample(search, 1000, 11)]
    queries = [" ".join(q.split()[:3]) for q in queries]
    times = []
    for q in queries:
        start = time.perf_counter()
        search.lookup(q, limit=10)
        times.append((time.perf_counter() - start) * 1000)
    p50 = statistics.median(times)
    p95 = statistics.quantiles(times, n=20)[18]
    print(f"\nlatency over {len(times)} queries: p50 {p50:.1f} ms, p95 {p95:.1f} ms")
    assert p95 < 50
