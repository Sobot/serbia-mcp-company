"""Cut tests/fixtures/companies.json from a full APR snapshot.

The fixture holds real (public) register rows: the companies the golden tests name, every
status and legal form, Cyrillic names, Belgrade and Niš municipalities, look-alike names, and
a seeded random sample. Re-run it after a schema change in the source, then fix the goldens.

    uv run python scripts/make_fixtures.py [path/to/companies.json]
"""

from __future__ import annotations

import json
import random
import sys
from collections import defaultdict
from pathlib import Path

from serbia_company_mcp.cache import latest_snapshot
from serbia_company_mcp.config import Settings
from serbia_company_mcp.normalize import is_cyrillic, tokens

OUT = Path(__file__).resolve().parents[1] / "tests/fixtures/companies.json"

WANTED = [
    "07461429",  # ПОШТА СРБИЈЕ (Cyrillic, Belgrade)
    "08774633",  # RUBIKON TRADE, KAČAREVO (boilerplate prefix)
    "08209146",  # MIVA, KOVIN
    "22146696",  # AMA COFFEE DOO BEOGRAD
    "17156730",  # DELTA HOLDING
    "20053658",  # Elektroprivreda Srbije AD
    "09016252",  # ELEKTROPRIVREDA SRBIJE JP
    "21141194",  # ГАВРИЛОВИЋ ФРОСТ (Cyrillic)
    "17162543",  # Telekom Srbija
    "20084693",  # NIS (long boilerplate name)
    "00006666",  # the one MB that fails the check digit
    "20513837",  # POSTANCI (prefix look-alike of 'pošta')
    "21163759",  # ZADRUŽNI SAVEZ JUŽNE SRBIJE NIŠ
    "17202154",  # ELUPLASTIC - U STEČAJU
    "08443815",  # ... PROMET NIS KOVIN
]
MATCH_ANY = ["miva", "delta", "posta", "telekom", "restoran", "beograd"]


def main() -> int:
    source = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    if source is None:
        snap = latest_snapshot(Settings.from_env())
        if snap is None:
            print("no snapshot: run `serbia-company-mcp data fetch` first", file=sys.stderr)
            return 1
        source = snap.raw_path
    doc = json.loads(source.read_bytes())
    data: dict[str, dict] = doc["Podaci"]

    keep: dict[str, dict] = {mb: data[mb] for mb in WANTED if mb in data}
    by_group: dict[tuple[str, str], list[str]] = defaultdict(list)
    for mb, row in data.items():
        by_group[("status", row["NazivStatus"])].append(mb)
        by_group[("form", row["NazivPravneForme"])].append(mb)
        by_group[("municipality", row["NazivOpstine"])].append(mb)
        if is_cyrillic(row["PoslovnoIme"]):
            by_group[("script", "cyrl")].append(mb)
        words = set(tokens(row["PoslovnoIme"]))
        for w in MATCH_ANY:
            if w in words:
                by_group[("word", w)].append(mb)

    rng = random.Random(20261201)
    for (kind, value), mbs in sorted(by_group.items()):
        if kind == "municipality" and not any(
            k in value for k in ("БЕОГРАД", "НИШ", "МЕДИЈАНА", "ЗЕМУН", "НОВИ САД")
        ):
            continue
        n = {"status": 6, "form": 3, "municipality": 4, "script": 15, "word": 8}[kind]
        for mb in rng.sample(sorted(mbs), min(n, len(mbs))):
            keep[mb] = data[mb]
    for mb in rng.sample(sorted(data), 120):
        keep[mb] = data[mb]

    OUT.parent.mkdir(parents=True, exist_ok=True)
    fixture = {"DatumPreseka": doc["DatumPreseka"], "Podaci": dict(sorted(keep.items()))}
    OUT.write_text(json.dumps(fixture, ensure_ascii=False, indent=1) + "\n", "utf-8")
    print(f"wrote {len(keep)} companies to {OUT}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
