from __future__ import annotations

from pathlib import Path

import pytest

from serbia_company_mcp.db import CompanyDB
from serbia_company_mcp.search import (
    CompanySearch,
    LookupFilters,
    SearchError,
    fts_stages,
    parse_query,
)


@pytest.fixture(scope="module")
def search(fixture_db: Path) -> CompanySearch:
    return CompanySearch(CompanyDB(fixture_db))


PLACES = {"beograd", "novi sad", "nis", "kovin", "palilula"}


def test_parse_splits_place_and_drops_legal_forms():
    p = parse_query("Pošta Srbije d.o.o. Beograd", PLACES)
    assert p.words == ["posta", "srbije"]
    assert p.place == ["beograd"]
    p = parse_query("delta holding, bg", PLACES)
    assert (p.words, p.place) == (["delta", "holding"], ["beograd"])
    p = parse_query("novi sad", PLACES)  # a place alone stays the name
    assert p.place == [] or p.words


def test_only_a_known_place_after_the_last_comma_is_a_place():
    p = parse_query("DRUŠTVO ZA PROIZVODNJU, PROMET I USLUGE MIVA DOO, KOVIN", PLACES)
    assert p.place == ["kovin"]
    assert p.core == ["miva"]
    p = parse_query("ZORNIĆ-PROMET DOO, VELJE POLJE", PLACES)
    assert p.place == []
    assert p.core == ["zornic"]


def test_core_drops_boilerplate_but_name_keeps_it():
    p = parse_query("preduzece za trgovinu miva", PLACES)
    assert p.core == ["miva"]
    assert "preduzece" in p.words
    stages = fts_stages(p)
    assert stages[0] == 'core : ("miva"*)'
    assert stages[1].startswith("name : (")


# Golden queries on real register rows: (query, expected MB first).
GOLDEN = [
    ("pošta srbije", "07461429"),
    ("ПОШТА СРБИЈЕ", "07461429"),
    ("posta srbije bg", "07461429"),
    ("ПОШТА", "07461429"),  # whole word beats the prefix look-alike POSTANCI
    ("rubikon trade kacarevo", "08774633"),
    ("rubikon trade", "08774633"),
    ("miva", "08209146"),
    ("ama coffee", "22146696"),
    ("amacoffee", "22146696"),
    ("AMA-COFFEE doo", "22146696"),
    ("delta holding d.o.o.", "17156730"),
    ("gavrilovic frost", "21141194"),
    ("Гавриловић фрост", "21141194"),
    ("telekom srbija", "17162543"),
    ("naftna industrija srbije", "20084693"),
    ("elektroprivreda srbije", "20053658"),
    ("07461429", "07461429"),
    ("07 461 429", "07461429"),
    # Full registered names, commas and all.
    ("ПОШТА СРБИЈЕ ДРУШТВО С ОГРАНИЧЕНОМ ОДГОВОРНОШЋУ, БЕОГРАД", "07461429"),
    (
        "DRUŠTVO SA OGRANIČENOM ODGOVORNOŠĆU ZA PROIZVODNJU I TRGOVINU RUBIKON TRADE, KAČAREVO",
        "08774633",
    ),
    ("DELTA HOLDING DOO, BEOGRAD (NOVI BEOGRAD)", "17156730"),
]


@pytest.mark.parametrize(("query", "mb"), GOLDEN)
def test_golden(search, query, mb):
    env = search.lookup(query, limit=3)
    assert env["results"], env["summary"]
    assert env["results"][0]["mb"] == mb, [r["name"]["text"] for r in env["results"]]


def test_cyrillic_query_returns_cyrillic_name_and_same_record(search):
    lat = search.lookup("posta srbije")["results"][0]
    cyr = search.lookup("пошта србије")["results"][0]
    assert lat["mb"] == cyr["mb"]
    assert cyr["name"]["script"] == "cyrl"
    assert cyr["name"]["text_latin"].startswith("POŠTA SRBIJE")
    assert lat["name"]["script"] == "latn"


def test_result_shape_follows_contract(search):
    r = search.get("07461429")["results"][0]
    assert r["pib"] is None and r["location"] is None
    assert r["legal_form"] == "DOO"
    assert r["status"] == "active" and r["status_label"] == "Активан"
    assert r["registered_address"]["municipality"] == "Palilula (Beograd)"
    assert r["main_activity"]["code"] == "5310"
    c = r["citation"]
    assert c["register"] == "apr" and c["record_id"] == "07461429"
    assert c["source"] == "apr-opendata@2026-11-30"
    assert c["live"] is False


def test_status_maps_bankruptcy(search):
    r = search.get("17202154")["results"][0]
    assert r["status"] == "in_bankruptcy"
    assert r["status_label"] == "У стечају"


def test_filters(search):
    env = search.lookup(None, LookupFilters(municipality="Beograd", status=("active",)))
    assert env["page"]["total"] > 0
    assert all(r["status"] == "active" for r in env["results"])
    assert all(
        "Beograd" in r["registered_address"]["municipality"] or r["municipality_code"]
        for r in env["results"]
    )
    bankrupt = search.lookup(None, LookupFilters(status=("in_bankruptcy",)), limit=20)
    assert {r["status"] for r in bankrupt["results"]} == {"in_bankruptcy"}
    by_activity = search.lookup(None, LookupFilters(activity="53"))
    assert all(r["main_activity"]["code"].startswith("53") for r in by_activity["results"])
    section = search.lookup(None, LookupFilters(activity="h"))
    assert section["results"]


def test_municipality_filter_narrows_a_name_query(search):
    env = search.lookup("posta", LookupFilters(municipality="Палилула"))
    assert env["results"][0]["mb"] == "07461429"


def test_pagination(search):
    first = search.lookup(None, LookupFilters(status=("active",)), limit=5)
    second = search.lookup(None, LookupFilters(status=("active",)), limit=5, offset=5)
    assert first["page"]["next_offset"] == 5
    assert not {r["mb"] for r in first["results"]} & {r["mb"] for r in second["results"]}


@pytest.mark.parametrize(
    ("kwargs", "code"),
    [
        ({"query": None}, "invalid_argument"),
        ({"query": "x", "filters": LookupFilters(municipality="Atlantida")}, "invalid_argument"),
        ({"query": "x", "filters": LookupFilters(status=("sleeping",))}, "invalid_argument"),
        ({"query": "x", "filters": LookupFilters(legal_form="LLC")}, "invalid_argument"),
        ({"query": "x", "filters": LookupFilters(activity="6x")}, "invalid_argument"),
        ({"query": "x", "filters": LookupFilters(founded_from="2020-13-01")}, "invalid_argument"),
    ],
)
def test_bad_input_is_a_tool_error(search, kwargs, code):
    with pytest.raises(SearchError) as err:
        search.lookup(**kwargs)
    assert err.value.code == code
    assert err.value.hint


def test_get_not_found_hints_at_the_check_digit(search):
    with pytest.raises(SearchError) as err:
        search.get("07461428")
    assert err.value.code == "not_found"
    assert "check digit" in err.value.hint
    with pytest.raises(SearchError) as err:
        search.get("12")
    assert err.value.code == "invalid_argument"


def test_unknown_name_says_why_it_may_be_missing(search):
    env = search.lookup("qqzzxx nepostojeca")
    assert env["results"] == []
    assert any("entrepreneurs" in c for c in env["caveats"])


def test_include_officers_is_reported_as_a_gap(search):
    env = search.get("07461429", include=("officers",))
    assert any("Officers" in c for c in env["caveats"])
    assert "redacted" not in env


def test_batch_counts_by_status(search):
    env = search.batch(["07461429", "17202154", "delta holding", "qqzzxx nepostojeca", ""])
    assert env["matched"] == 3
    assert env["unmatched"] == 2
    assert env["by_status"] == {"active": 2, "in_bankruptcy": 1}
    assert [it["index"] for it in env["items"]] == [0, 1, 2, 3, 4]
    assert env["items"][3]["result"] is None


def test_about(search):
    info = search.about()
    assert info["domain"] == "company"
    assert info["sources"][0]["record_date"] == "2026-11-30"
    assert info["counts"]["companies"] > 0
