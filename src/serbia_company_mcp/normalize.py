"""Serbian text normalisation shared by the database build and the query path.

Both sides must produce identical tokens, so any change here must bump
config.NORMALIZER_VERSION (which forces a rebuild).

    to_latin("ПОШТА СРБИЈЕ")        -> "pošta srbije"      script only, diacritics kept
    fold("Đurđevdan")               -> "djurdjevdan"       bald Latin, used for matching
    norm_name("KRALjA  PETRA I")    -> "kralja petra i"
    core_name("AMA COFFEE DOO BEOGRAD") -> "ama coffee"   distinctive part of a company name
"""

from __future__ import annotations

import re
import unicodedata

# ----------------------------------------------------------------------------- scripts
# The script and folding core is the same as serbia-address-mcp's normalize.py, so a name
# folds to the same tokens in both servers.

_CYR = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "ђ": "đ", "е": "e", "ж": "ž",
    "з": "z", "и": "i", "ј": "j", "к": "k", "л": "l", "љ": "lj", "м": "m", "н": "n",
    "њ": "nj", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "ћ": "ć", "у": "u",
    "ф": "f", "х": "h", "ц": "c", "ч": "č", "џ": "dž", "ш": "š",
}  # fmt: skip
_CYR_TABLE = str.maketrans(_CYR)

# Letters NFKD does not decompose, folded by hand. ž/č/ć/š decompose and lose the caron.
_FOLD_TABLE = str.maketrans({"đ": "dj", "ł": "l", "ø": "o", "ß": "ss", "æ": "ae", "œ": "oe"})

_NON_WORD = re.compile(r"[^0-9a-z]+")
_CYRILLIC = re.compile(r"[Ѐ-ӿ]")
_LATIN = re.compile(r"[A-Za-z]")


def is_cyrillic(text: str) -> bool:
    return bool(_CYRILLIC.search(text))


def script_of(text: str) -> str:
    """'cyrl' when Cyrillic letters outnumber Latin ones, else 'latn'."""
    return "cyrl" if len(_CYRILLIC.findall(text)) > len(_LATIN.findall(text)) else "latn"


def to_latin(text: str) -> str:
    """NFC, lowercase, Cyrillic -> Serbian Latin. Keeps č ć š ž đ."""
    return unicodedata.normalize("NFC", text).lower().translate(_CYR_TABLE)


def fold(text: str) -> str:
    """to_latin, then strip every diacritic: č/ć->c, š->s, ž->z, đ->dj, dž->dz."""
    latin = to_latin(text).translate(_FOLD_TABLE)
    decomposed = unicodedata.normalize("NFKD", latin)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def tokens(text: str) -> list[str]:
    """Folded words: punctuation and whitespace separate tokens."""
    return [t for t in _NON_WORD.split(fold(text)) if t]


def norm_name(text: str) -> str:
    """The shadow-column form of a name: folded tokens joined by single spaces."""
    return " ".join(tokens(text))


def compact(text: str) -> str:
    """norm_name without spaces: 'ama coffee' and 'amacoffee' meet here."""
    return "".join(tokens(text))


def _cap(word: str) -> str:
    for i, ch in enumerate(word):
        if ch.isalpha():
            return word[:i] + ch.upper() + word[i + 1 :]
    return word


def latin_title(text: str) -> str:
    """Serbian Latin with diacritics, title-cased: 'НОВИ САД' -> 'Novi Sad'."""
    return " ".join(_cap(w) for w in to_latin(text).split())


def latin_text(text: str) -> str:
    """Transliterate Cyrillic to Latin, keeping the original case and diacritics.

    'ПОШТА СРБИЈЕ' -> 'POŠTA SRBIJE', 'Љубав' -> 'Ljubav'. Latin input comes back unchanged.
    """
    if not is_cyrillic(text):
        return text
    return re.sub(r"\S+", _latin_word, unicodedata.normalize("NFC", text))


def _latin_word(match: re.Match[str]) -> str:
    word = match.group(0)
    if len(word) > 1 and word.isupper():  # 'ЉУБА' -> 'LJUBA', not 'LjUBA'
        return word.lower().translate(_CYR_TABLE).upper()
    out = []
    for ch in word:
        lat = _CYR.get(ch.lower())
        if lat is None:
            out.append(ch)
        elif ch.islower():
            out.append(lat)
        else:
            out.append(lat[0].upper() + lat[1:])
    return "".join(out)


# ----------------------------------------------------------------------------- places

PLACE_ALIASES: dict[str, str] = {
    "bg": "beograd",
    "bgd": "beograd",
    "blgd": "beograd",
    "ns": "novi sad",
    "ni": "nis",
    "kg": "kragujevac",
    "su": "subotica",
    "zr": "zrenjanin",
    "pa": "pancevo",
    "ca": "cacak",
    "ks": "krusevac",
    "kv": "kraljevo",
    "nbgd": "novi beograd",
    "nbg": "novi beograd",
}


def expand_place(words: list[str]) -> list[str]:
    out: list[str] = []
    for word in words:
        out.extend(PLACE_ALIASES.get(word, word).split())
    return out


def base_place(municipality_name: str) -> str:
    """The municipality name without its parenthesis: 'ПАЛИЛУЛА (НИШ)' -> 'palilula'."""
    return norm_name(municipality_name.split("(")[0])


def city_of(municipality_name: str) -> str:
    """The city a municipality belongs to, folded.

    APR writes city seats as 'НИШ (ГРАД)', city parts either 'ПАЛИЛУЛА (БЕОГРАД)' or plainly
    ('ЗЕМУН', 'МЕДИЈАНА'); the plain ones come from CITY_PARTS.
    """
    base = base_place(municipality_name)
    match = re.search(r"\(([^)]*)\)", municipality_name)
    inner = norm_name(match.group(1)) if match else ""
    if inner and inner != "grad":
        return inner
    return CITY_PARTS.get(base, base)


# City municipalities APR names without their city.
CITY_PARTS = {
    **dict.fromkeys(
        ("barajevo", "vozdovac", "vracar", "grocka", "zvezdara", "zemun", "lazarevac",
         "mladenovac", "novi beograd", "obrenovac", "palilula", "rakovica", "savski venac",
         "sopot", "stari grad", "surcin", "cukarica"),
        "beograd",
    ),
    **dict.fromkeys(("medijana", "pantelej", "crveni krst", "niska banja"), "nis"),
    "petrovaradin": "novi sad",
    "kostolac": "pozarevac",
    "vranjska banja": "vranje",
    "sevojno": "uzice",
}  # fmt: skip


# ----------------------------------------------------------------------------- company names

# Legal-form words and generic activity boilerplate. core_name() drops them, so 'DRUŠTVO SA
# OGRANIČENOM ODGOVORNOŠĆU ZA PROIZVODNJU I TRGOVINU MIVA, KOVIN' indexes 'miva kovin' as its
# distinctive part. Seeded from the most frequent tokens of the 2026-11 register.
LEGAL_NOISE = frozenset((
    # legal forms
    "doo", "d", "o", "od", "ad", "kd", "jp", "dp", "ao", "zad", "oad", "sa", "ogranicenom",
    "odgovornoscu", "odgovornosti", "drustvo", "preduzece", "privredno", "akcionarsko",
    "ortacko", "komanditno", "javno", "drustveno", "zadruga", "zadruzni", "savez", "ogranak",
    "predstavnistvo", "stranog", "strano",
    # connectives
    "za", "i", "u", "na", "s", "do", "iz",
    # generic activity words
    "proizvodnju", "proizvodnja", "trgovinu", "trgovina", "trgovinsko", "proizvodno",
    "usluzno", "prometno", "usluge", "usluga", "promet", "pruzanje", "posredovanje", "spoljnu",
    "unutrasnju", "spoljnotrgovinski", "veliko", "malo", "export", "import", "eksport",
    "izvoz", "uvoz",
    # status suffixes ("- U STEČAJU")
    "likvidaciji", "prinudnoj", "stecaju",
))  # fmt: skip

# Query words that only name a legal form; dropped from a query when something else remains.
QUERY_NOISE = frozenset({"doo", "ad", "od", "kd", "jp", "dp", "oad", "zad"})
# The same forms written with dots ('d.o.o.', 'a.d.') fold to runs of single letters.
_DOTTED_FORMS = re.compile(r"(?:^| )(?:d o o|a d|o d|k d|j p|d p)(?= |$)")


def drop_legal_forms(words: list[str]) -> list[str]:
    """Drop legal-form words from query words; keeps them if nothing else is left."""
    text = _DOTTED_FORMS.sub(" ", " ".join(words))
    kept = [w for w in text.split() if w not in QUERY_NOISE]
    return kept or words


# Text after which a name only repeats the place or a status ("... DOO BEOGRAD - U STEČAJU").
_FORM_MARKERS = ("doo", "d o o", "ad", "a d", "od", "o d", "kd", "k d")


def core_name(name: str, place_tokens: frozenset[str] = frozenset()) -> str:
    """The distinctive part of a company name, folded.

    1. Cut at the last legal-form marker (DOO, D.O.O., AD …) when it is not the first word:
       what follows is the seat and the status. 2. Drop LEGAL_NOISE words. 3. Drop trailing
    words that name the company's own municipality. Falls back to the full name when nothing
    is left, so every company has a non-empty core.
    """
    words = tokens(name)
    full = " ".join(words)
    padded = f" {full} "
    cut = -1
    for marker in _FORM_MARKERS:
        pos = padded.rfind(f" {marker} ")
        if pos > 0:  # pos 0 means the name starts with it
            cut = max(cut, pos)
    if cut > 0:
        words = padded[:cut].split()
    core = [w for w in words if w not in LEGAL_NOISE]
    while len(core) > 1 and core[-1] in place_tokens:
        core.pop()
    return " ".join(core) if core else full


# ----------------------------------------------------------------------------- legal forms

LEGAL_FORM_ABBR: dict[str, str] = {
    "drustvo sa ogranicenom odgovornoscu": "DOO",
    "akcionarsko drustvo": "AD",
    "otvoreno akcionarsko drustvo": "OAD",
    "zatvoreno akcionarsko drustvo": "ZAD",
    "ortacko drustvo": "OD",
    "komanditno drustvo": "KD",
    "javno preduzece": "JP",
    "drustveno preduzece": "DP",
    "zadruga": "ZADRUGA",
    "zadruzni savez": "ZADRUŽNI SAVEZ",
    "ogranak stranog privrednog drustva": "OGRANAK",
    "predstavnistvo stranog privrednog drustva": "PREDSTAVNIŠTVO",
    "drugo": "DRUGO",
}


def legal_form_abbr(name: str) -> str:
    return LEGAL_FORM_ABBR.get(norm_name(name), latin_text(name).upper())


# ----------------------------------------------------------------------------- status

STATUS_MAP: dict[str, str] = {
    "aktivan": "active",
    "u likvidaciji": "in_liquidation",
    "u prinudnoj likvidaciji": "in_liquidation",
    "u stecaju": "in_bankruptcy",
    "brisan": "deleted",
}
STATUSES = ("active", "in_liquidation", "in_bankruptcy", "deleted", "other")


def status_code(label: str) -> str:
    """APR status label (any script) -> contract enum; unknown labels map to 'other'."""
    return STATUS_MAP.get(norm_name(label), "other")


# ----------------------------------------------------------------------------- MB

MB_RE = re.compile(r"^[0-9]{8}$")
_MB_WEIGHTS = (9, 4, 5, 6, 7, 8, 9)


def mb_check_digit(first7: str) -> int:
    """Check digit of a company registration number (matični broj).

    Fitted on the 2026-11 APR register: 134,202 of 134,203 MBs satisfy it (the exception is
    a foreign representative office, 00006666), so a failed check is a hint, never a reason
    to refuse a lookup.
    """
    total = sum(w * int(d) for w, d in zip(_MB_WEIGHTS, first7, strict=True))
    return total % 11 % 10


def valid_mb(mb: str) -> bool:
    return bool(MB_RE.match(mb)) and mb_check_digit(mb[:7]) == int(mb[7])


def clean_mb(text: str) -> str | None:
    """'08 774 633', '08.774.633' -> '08774633'; None when it is not 8 digits."""
    digits = re.sub(r"[\s.\-/]", "", text.strip())
    return digits if MB_RE.match(digits) else None
