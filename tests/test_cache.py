from __future__ import annotations

import pytest

from serbia_company_mcp.cache import (
    compatible_suffix,
    db_key,
    db_path_for,
    resolve_db,
    set_current,
)
from serbia_company_mcp.config import NORMALIZER_VERSION, SCHEMA_VERSION, Settings

SHA = "0123456789abcdef" * 4


def test_db_key_carries_data_schema_and_normaliser_versions():
    assert db_key(SHA) == f"companies-0123456789ab-s{SCHEMA_VERSION}-n{NORMALIZER_VERSION}"
    assert db_key(SHA, schema=9) != db_key(SHA)
    assert db_key(SHA).endswith(compatible_suffix())


def test_current_link_resolves_to_a_compatible_db(settings):
    db = db_path_for(settings, SHA)
    db.parent.mkdir(parents=True)
    db.write_bytes(b"x")
    assert resolve_db(settings) is None
    set_current(settings, db)
    assert resolve_db(settings) == db.resolve()
    set_current(settings, db)  # idempotent and atomic
    assert settings.current_link.is_symlink()


def test_incompatible_db_is_ignored(settings):
    old = settings.db_dir / f"{db_key(SHA, schema=0)}.sqlite"
    old.parent.mkdir(parents=True)
    old.write_bytes(b"x")
    set_current(settings, old)
    assert resolve_db(settings) is None


def test_override_wins_and_must_exist(tmp_path, settings):
    db = tmp_path / "any.sqlite"
    with pytest.raises(FileNotFoundError):
        resolve_db(Settings(settings.cache_dir, settings.data_dir, db_override=db))
    db.write_bytes(b"x")
    assert resolve_db(Settings(settings.cache_dir, settings.data_dir, db_override=db)) == db


def test_settings_from_env(monkeypatch, tmp_path):
    monkeypatch.setenv("SERBIA_COMPANY_CACHE_DIR", str(tmp_path / "c"))
    monkeypatch.setenv("SERBIA_COMPANY_DATA_DIR", str(tmp_path / "d"))
    monkeypatch.setenv("SERBIA_COMPANY_MAX_AGE", "7")
    monkeypatch.setenv("SERBIA_COMPANY_RELEASE_REPO", "")
    s = Settings.from_env()
    assert s.cache_dir == tmp_path / "c"
    assert s.max_age_days == 7
    assert s.release_repo is None
