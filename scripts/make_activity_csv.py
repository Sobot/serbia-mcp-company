"""Regenerate src/serbia_company_mcp/data/activity.csv from the RZS activity classifications.

APR records most companies under KD2025 (NACE Rev. 2.1); about 70 still carry a KD2010 code
that KD2025 dropped. Both lists are open data from the Statistical Office (RZS), published on
data.gov.rs under the Open Data License of Serbia:
    KD2025  https://data.gov.rs/datasets/6ae6ab33105fe511c556eaec
    KD2010  https://data.gov.rs/datasets/607fd54a7de272771a0d3779

    uv run python scripts/make_activity_csv.py
"""

from __future__ import annotations

import csv
import sys
from pathlib import Path

import httpx

BASE = "https://opendata.stat.gov.rs/data/WcfJsonRestService.Service1.svc/dataset"
SOURCES = (
    ("KD2025", "KD25", "idkd25", "nkd251", "rbrkd25"),
    ("KD2010", "KD08", "idkd08", "nkd081", "rbrkd08"),
)
OUT = Path(__file__).resolve().parents[1] / "src/serbia_company_mcp/data/activity.csv"
UA = "serbia-company-mcp (+https://github.com/Sobot/serbia-mcp-company)"


def main() -> int:
    rows: dict[str, tuple[str, str, str, str]] = {}
    with httpx.Client(headers={"User-Agent": UA}, timeout=60) as client:
        for classification, dataset, key, name, path in SOURCES:
            response = client.get(f"{BASE}/{dataset}/1/json")
            response.raise_for_status()
            for item in response.json():
                code = item[key].strip()
                if code == "0" or item.get("idjezik") != 1 or not item.get(name):
                    continue
                section = item[path].strip()[:1]
                # KD2025 wins; KD2010 only fills codes KD2025 does not have.
                rows.setdefault(code, (code, classification, section, item[name].strip()))
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with OUT.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        writer.writerow(["code", "classification", "section", "name"])
        writer.writerows(sorted(rows.values(), key=lambda r: (len(r[0]) > 1, r[0])))
    print(f"wrote {len(rows)} codes to {OUT}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
