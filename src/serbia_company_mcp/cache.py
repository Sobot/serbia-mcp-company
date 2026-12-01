"""Raw-download snapshots, database keys and database resolution.

Layout:
    <cache_dir>/raw/<YYYYMMDDTHHMMSSZ>/
        manifest.json     written last: a snapshot without it is incomplete
        companies.json    the APR open-data document, as downloaded
    <data_dir>/companies-<sha12>-s<schema>-n<norm>.sqlite
    <data_dir>/current.sqlite -> companies-....sqlite

APR sends no ETag, Last-Modified or size, so freshness is a time limit on the newest snapshot,
and "did the data change" is a sha256 over the canonical form of the companies (see
canonical_sha256), which ignores key order and whitespace.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .config import NORMALIZER_VERSION, RAW_FILE, SCHEMA_VERSION, Settings

MANIFEST = "manifest.json"
_CHUNK = 1024 * 1024


def utcnow() -> datetime:
    return datetime.now(UTC)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def canonical_sha256(companies: dict[str, dict]) -> str:
    """One hash for the register content: sorted by MB, keys sorted, compact separators.

    The snapshot date (DatumPreseka) is deliberately left out: the same companies published
    on two different days give the same key, so nothing is rebuilt or released.
    """
    digest = hashlib.sha256()
    for mb in sorted(companies):
        row = json.dumps(companies[mb], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        digest.update(f"{mb}\t{row}\n".encode())
    return digest.hexdigest()


# --------------------------------------------------------------------------- snapshots


@dataclass
class Manifest:
    downloaded_at: str
    """ISO 8601 UTC."""
    origin: str
    """'apr-opendata' or 'local' for a seeded snapshot (never a local path)."""
    snapshot_date: str
    """APR's DatumPreseka: the date the register was exported."""
    file_sha256: str
    file_size: int
    companies: int
    source_sha256: str
    """canonical_sha256 of the companies: the content key."""
    tool_version: str = ""

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, indent=2)

    @classmethod
    def from_json(cls, text: str) -> Manifest:
        return cls(**json.loads(text))

    @property
    def downloaded(self) -> datetime:
        return datetime.fromisoformat(self.downloaded_at)


@dataclass(frozen=True)
class Snapshot:
    path: Path
    manifest: Manifest

    @property
    def raw_path(self) -> Path:
        return self.path / RAW_FILE

    def age(self, now: datetime | None = None) -> timedelta:
        return (now or utcnow()) - self.manifest.downloaded


def snapshot_name(now: datetime) -> str:
    return now.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


def list_snapshots(raw_dir: Path) -> list[Snapshot]:
    """Complete snapshots (those with a readable manifest and data file), newest first."""
    if not raw_dir.is_dir():
        return []
    snapshots = []
    for child in raw_dir.iterdir():
        manifest = child / MANIFEST
        if not manifest.is_file() or not (child / RAW_FILE).is_file():
            continue
        try:
            snapshots.append(Snapshot(child, Manifest.from_json(manifest.read_text("utf-8"))))
        except (ValueError, KeyError, TypeError):
            continue  # corrupt manifest: treat as incomplete
    snapshots.sort(key=lambda s: s.manifest.downloaded, reverse=True)
    return snapshots


def latest_snapshot(settings: Settings) -> Snapshot | None:
    snapshots = list_snapshots(settings.raw_dir)
    return snapshots[0] if snapshots else None


def fresh_snapshot(settings: Settings, now: datetime | None = None) -> Snapshot | None:
    """The newest snapshot if it is younger than settings.max_age_days, else None."""
    newest = latest_snapshot(settings)
    if newest and newest.age(now) < timedelta(days=settings.max_age_days):
        return newest
    return None


def prune_snapshots(raw_dir: Path, keep: int, protect: Iterable[Path] = ()) -> list[Path]:
    """Keep the `keep` newest complete snapshots; drop older ones and incomplete leftovers."""
    protected = {p.resolve() for p in protect}
    complete = list_snapshots(raw_dir)
    keep_paths = {s.path.resolve() for s in complete[: max(keep, 1)]} | protected
    removed = []
    for child in raw_dir.iterdir() if raw_dir.is_dir() else []:
        if child.is_dir() and child.resolve() not in keep_paths:
            shutil.rmtree(child)
            removed.append(child)
    return removed


# --------------------------------------------------------------------------- databases


def db_key(source_sha: str, schema: int = SCHEMA_VERSION, norm: int = NORMALIZER_VERSION) -> str:
    return f"companies-{source_sha[:12]}-s{schema}-n{norm}"


def db_path_for(settings: Settings, source_sha: str) -> Path:
    return settings.db_dir / f"{db_key(source_sha)}.sqlite"


def compatible_suffix() -> str:
    """Databases built by other schema or normaliser versions can't be read by this code."""
    return f"-s{SCHEMA_VERSION}-n{NORMALIZER_VERSION}"


def set_current(settings: Settings, db_file: Path) -> None:
    """Point the `current` link at db_file, atomically."""
    link = settings.current_link
    link.parent.mkdir(parents=True, exist_ok=True)
    tmp = link.with_name(link.name + ".tmp")
    tmp.unlink(missing_ok=True)
    target = db_file.name if db_file.parent.resolve() == link.parent.resolve() else db_file
    tmp.symlink_to(target)
    os.replace(tmp, link)


def resolve_db(settings: Settings) -> Path | None:
    """The database the server should open, without downloading or building anything.

    1. SERBIA_COMPANY_DB (must exist), 2. the local `current` link, if it points at a database
    this code can read. Pulling a release or building is the caller's decision.
    """
    if settings.db_override is not None:
        if not settings.db_override.is_file():
            raise FileNotFoundError(f"SERBIA_COMPANY_DB not found: {settings.db_override}")
        return settings.db_override
    link = settings.current_link
    if link.exists():
        target = link.resolve()
        if target.is_file() and target.stem.endswith(compatible_suffix()):
            return target
    return None
