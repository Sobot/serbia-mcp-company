"""Paths, environment variables and the versions that key every built database."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

APP_NAME = "serbia-company-mcp"
USER_AGENT = f"{APP_NAME} (+https://github.com/Sobot/serbia-mcp-company)"

# APR open data: one JSON document with every registered company (privredno društvo) that is
# not deleted. The server sends no ETag, Last-Modified or Content-Length, and its TLS chain
# lacks the intermediate certificate (see fetch.make_ssl_context).
SOURCE_URL = "https://openapi.apr.gov.rs/api/opendata/companies"
SOURCE_PAGE_URL = "https://data.gov.rs/sr/organizations/agentsija-za-privredne-registre/"
RAW_FILE = "companies.json"

# GitHub repo whose `data-*` releases hold prebuilt databases (override or disable with
# SERBIA_COMPANY_RELEASE_REPO; an empty value disables pulling).
DEFAULT_RELEASE_REPO = "Sobot/serbia-mcp-company"

# Bump SCHEMA_VERSION when the SQLite layout changes and NORMALIZER_VERSION when normalize.py
# changes: either one changes the DB key and forces a rebuild.
SCHEMA_VERSION = 1
NORMALIZER_VERSION = 1


def _env_path(name: str, default: Path) -> Path:
    value = os.environ.get(name)
    return Path(value).expanduser() if value else default


def _xdg(name: str, fallback: str) -> Path:
    value = os.environ.get(name)
    return Path(value).expanduser() if value else Path.home() / fallback


@dataclass(frozen=True)
class Settings:
    cache_dir: Path
    """Holds raw downloads: <cache_dir>/raw/<snapshot>/."""
    data_dir: Path
    """Holds built databases and the `current` link."""
    max_age_days: float = 30.0
    """A raw snapshot younger than this is reused instead of downloading again."""
    keep_raw: int = 2
    """How many raw snapshots to keep."""
    db_override: Path | None = None
    """SERBIA_COMPANY_DB: use exactly this database file."""
    release_repo: str | None = None
    """owner/repo whose `data-*` GitHub Releases hold prebuilt databases."""
    source_url: str = SOURCE_URL

    @property
    def raw_dir(self) -> Path:
        return self.cache_dir / "raw"

    @property
    def db_dir(self) -> Path:
        return self.data_dir

    @property
    def current_link(self) -> Path:
        return self.data_dir / "current.sqlite"

    @classmethod
    def from_env(cls) -> Settings:
        db = os.environ.get("SERBIA_COMPANY_DB")
        return cls(
            cache_dir=_env_path(
                "SERBIA_COMPANY_CACHE_DIR", _xdg("XDG_CACHE_HOME", ".cache") / APP_NAME
            ),
            data_dir=_env_path(
                "SERBIA_COMPANY_DATA_DIR", _xdg("XDG_DATA_HOME", ".local/share") / APP_NAME
            ),
            max_age_days=float(os.environ.get("SERBIA_COMPANY_MAX_AGE", "30")),
            keep_raw=int(os.environ.get("SERBIA_COMPANY_KEEP_RAW", "2")),
            db_override=Path(db).expanduser() if db else None,
            release_repo=os.environ.get("SERBIA_COMPANY_RELEASE_REPO", DEFAULT_RELEASE_REPO)
            or None,
            source_url=os.environ.get("SERBIA_COMPANY_SOURCE_URL") or SOURCE_URL,
        )
