from __future__ import annotations

import pytest

from serbia_company_mcp.normalize import (
    base_place,
    city_of,
    clean_mb,
    core_name,
    drop_legal_forms,
    fold,
    latin_text,
    legal_form_abbr,
    norm_name,
    script_of,
    status_code,
    tokens,
    valid_mb,
)


@pytest.mark.parametrize(
    "text",
    ["ПОШТА СРБИЈЕ", "Pošta Srbije", "posta srbije", "POŠTA  SRBIJE", "Пошта Србије"],
)
def test_every_script_folds_to_the_same_tokens(text):
    assert tokens(text) == ["posta", "srbije"]


@pytest.mark.parametrize(
    ("text", "folded"),
    [
        ("Ђурђевдан", "djurdjevdan"),
        ("ĐURĐEVDAN", "djurdjevdan"),
        ("Џак", "dzak"),
        ("KRALjA", "kralja"),
        ("Љубав", "ljubav"),
    ],
)
def test_fold(text, folded):
    assert fold(text) == folded


@pytest.mark.parametrize(
    ("text", "latin"),
    [
        ("ПОШТА СРБИЈЕ", "POŠTA SRBIJE"),
        ("ЉУБА", "LJUBA"),
        ("Љубав џак", "Ljubav džak"),
        ("Already Latin", "Already Latin"),
    ],
)
def test_latin_text_keeps_case_and_diacritics(text, latin):
    assert latin_text(text) == latin


@pytest.mark.parametrize(
    ("name", "places", "core"),
    [
        ("AMA COFFEE DOO BEOGRAD", set(), "ama coffee"),
        ("MAXEE 2020 D.O.O. NOVI SAD", set(), "maxee 2020"),
        (
            "DRUŠTVO SA OGRANIČENOM ODGOVORNOŠĆU ZA PROIZVODNJU I TRGOVINU MIVA, KOVIN",
            {"kovin"},
            "miva",
        ),
        ("ПОШТА СРБИЈЕ ДРУШТВО С ОГРАНИЧЕНОМ ОДГОВОРНОШЋУ, БЕОГРАД", {"beograd"}, "posta srbije"),
        ("DOO NEŠTO", set(), "nesto"),  # a leading DOO is not a cut point
        ("DRUŠTVO SA OGRANIČENOM ODGOVORNOŠĆU", set(), "drustvo sa ogranicenom odgovornoscu"),
    ],
)
def test_core_name(name, places, core):
    assert core_name(name, frozenset(places)) == core


@pytest.mark.parametrize(
    ("words", "kept"),
    [
        (["delta", "holding", "d", "o", "o"], ["delta", "holding"]),
        (["nis", "a", "d"], ["nis"]),
        (["delta", "doo"], ["delta"]),
        (["doo"], ["doo"]),  # nothing else left: keep it
    ],
)
def test_drop_legal_forms(words, kept):
    assert drop_legal_forms(words) == kept


@pytest.mark.parametrize(
    ("name", "city", "base"),
    [
        ("ПАЛИЛУЛА (БЕОГРАД)", "beograd", "palilula"),
        ("ПАЛИЛУЛА (НИШ)", "nis", "palilula"),
        ("Београд (град)", "beograd", "beograd"),
        ("НИШ (ГРАД)", "nis", "nis"),
        ("ЗЕМУН", "beograd", "zemun"),
        ("МЕДИЈАНА", "nis", "medijana"),
        ("НОВИ САД", "novi sad", "novi sad"),
        ("КОСТОЛАЦ", "pozarevac", "kostolac"),
    ],
)
def test_city_of(name, city, base):
    assert city_of(name) == city
    assert base_place(name) == base


@pytest.mark.parametrize(
    ("label", "code"),
    [
        ("Активан", "active"),
        ("У ликвидацији", "in_liquidation"),
        ("У принудној ликвидацији", "in_liquidation"),
        ("У стечају", "in_bankruptcy"),
        ("Нешто ново", "other"),
    ],
)
def test_status_code(label, code):
    assert status_code(label) == code


def test_legal_form_abbreviations():
    assert legal_form_abbr("Друштво са ограниченом одговорношћу") == "DOO"
    assert legal_form_abbr("Огранак страног привредног друштва") == "OGRANAK"
    assert legal_form_abbr("Нова форма") == "NOVA FORMA"


@pytest.mark.parametrize(
    ("mb", "ok"),
    [
        ("07461429", True),
        ("08774633", True),
        ("20084693", True),
        ("21141194", True),
        ("07461428", False),
        ("00006666", False),  # registered, but fails the check digit
        ("1234567", False),
    ],
)
def test_mb_check_digit(mb, ok):
    assert valid_mb(mb) is ok


def test_clean_mb():
    assert clean_mb(" 07 461 429 ") == "07461429"
    assert clean_mb("07.461.429") == "07461429"
    assert clean_mb("posta") is None
    assert clean_mb("123") is None


def test_script_of_and_norm_name():
    assert script_of("ПОШТА abc") == "cyrl"
    assert script_of("POŠTA ДОО") == "latn"
    assert norm_name("  Delta-Holding,  d.o.o. ") == "delta holding d o o"
