"""Build a small database from tests/fixtures (about 280 real companies) for CI and demos.

uv run python scripts/fixture_db.py build/companies.sqlite
"""

from __future__ import annotations

import shutil
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from serbia_company_mcp.build import build
from serbia_company_mcp.config import Settings
from serbia_company_mcp.fetch import seed

FIXTURE = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "companies.json"


def main() -> None:
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "build/companies.sqlite")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        settings = Settings(cache_dir=root / "cache", data_dir=root / "data")
        snapshot = seed(settings, FIXTURE, now=datetime.now(UTC))
        result = build(settings, snapshot)
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(result.path, out)
    print(f"{out} ({result.counts['companies']} companies)")


if __name__ == "__main__":
    main()
