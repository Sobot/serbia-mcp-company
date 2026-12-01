"""Download the APR open-data company register into a cached raw snapshot.

The source is one JSON document:
    {"DatumPreseka": "YYYY-MM-DD", "Podaci": {"<MB>": {PoslovnoIme, SifraOpstine, ...}}}

openapi.apr.gov.rs does not send its intermediate certificate, so a stock TLS client fails
verification. We ship that (public) intermediate in certs/ and add it to the normal trust
roots; verification is never turned off.
"""

from __future__ import annotations

import json
import shutil
import ssl
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path

import certifi
import httpx

from . import __version__
from .cache import (
    MANIFEST,
    Manifest,
    Snapshot,
    canonical_sha256,
    fresh_snapshot,
    prune_snapshots,
    sha256_file,
    snapshot_name,
    utcnow,
)
from .config import RAW_FILE, USER_AGENT, Settings

Progress = Callable[[int], None]
"""progress(bytes_so_far)."""

_CHUNK = 1024 * 1024
REQUIRED_FIELDS = (
    "PoslovnoIme",
    "SifraOpstine",
    "NazivOpstine",
    "NazivStatus",
    "DatumOsnivanja",
    "NazivPravneForme",
    "SifraDelatnosti",
)


class FetchError(RuntimeError):
    pass


@dataclass(frozen=True)
class FetchResult:
    snapshot: Snapshot
    reused: bool
    """True when a fresh snapshot was reused and nothing was downloaded."""


def intermediate_pem() -> str:
    return (
        resources.files("serbia_company_mcp")
        .joinpath("certs/apr-intermediate.pem")
        .read_text("ascii")
    )


def make_ssl_context() -> ssl.SSLContext:
    """certifi's roots plus APR's missing intermediate CA, with full verification."""
    ctx = ssl.create_default_context(cafile=certifi.where())
    ctx.load_verify_locations(cadata=intermediate_pem())
    return ctx


def make_client(transport: httpx.BaseTransport | None = None) -> httpx.Client:
    return httpx.Client(
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        timeout=httpx.Timeout(60.0, read=300.0),
        follow_redirects=True,
        verify=make_ssl_context(),
        transport=transport,
    )


# --------------------------------------------------------------------------- files


def download(
    client: httpx.Client, url: str, target: Path, progress: Progress | None = None
) -> None:
    """Stream url to target via target.part; target appears only when complete."""
    partial = target.with_name(target.name + ".part")
    done = 0
    try:
        with client.stream("GET", url) as response, partial.open("wb") as out:
            response.raise_for_status()
            for chunk in response.iter_bytes(_CHUNK):
                out.write(chunk)
                done += len(chunk)
                if progress:
                    progress(done)
        if done == 0:
            raise FetchError(f"empty download: {url}")
        partial.replace(target)
    finally:
        partial.unlink(missing_ok=True)


@dataclass(frozen=True)
class RawData:
    snapshot_date: str
    companies: dict[str, dict]


def load_raw(path: Path) -> RawData:
    """Parse and validate the APR document; raise FetchError when its shape is wrong."""
    try:
        doc = json.loads(path.read_bytes())
    except ValueError as exc:
        raise FetchError(f"{path.name} is not valid JSON: {exc}") from None
    if not isinstance(doc, dict) or not isinstance(doc.get("Podaci"), dict):
        raise FetchError(f"{path.name}: expected an object with 'Podaci'")
    date = doc.get("DatumPreseka")
    if not isinstance(date, str):
        raise FetchError(f"{path.name}: missing 'DatumPreseka'")
    try:
        datetime.strptime(date, "%Y-%m-%d")
    except ValueError:
        raise FetchError(f"{path.name}: bad 'DatumPreseka' {date!r}") from None
    companies = doc["Podaci"]
    if not companies:
        raise FetchError(f"{path.name}: 'Podaci' is empty")
    for mb, row in companies.items():
        missing = [f for f in REQUIRED_FIELDS if f not in row] if isinstance(row, dict) else ["*"]
        if missing or not (len(mb) == 8 and mb.isdigit()):
            raise FetchError(f"{path.name}: bad record {mb!r} (missing {missing})")
    return RawData(date, companies)


def _finish(settings: Settings, snapshot_dir: Path, *, now: datetime, origin: str) -> Snapshot:
    raw_path = snapshot_dir / RAW_FILE
    data = load_raw(raw_path)
    manifest = Manifest(
        downloaded_at=now.astimezone(UTC).isoformat(),
        origin=origin,
        snapshot_date=data.snapshot_date,
        file_sha256=sha256_file(raw_path),
        file_size=raw_path.stat().st_size,
        companies=len(data.companies),
        source_sha256=canonical_sha256(data.companies),
        tool_version=__version__,
    )
    # The manifest is written last and atomically: it is what marks the snapshot complete.
    tmp = snapshot_dir / (MANIFEST + ".tmp")
    tmp.write_text(manifest.to_json(), "utf-8")
    tmp.replace(snapshot_dir / MANIFEST)
    snapshot = Snapshot(snapshot_dir, manifest)
    prune_snapshots(settings.raw_dir, settings.keep_raw, protect=[snapshot_dir])
    return snapshot


def _new_snapshot_dir(settings: Settings, now: datetime) -> Path:
    path = settings.raw_dir / snapshot_name(now)
    if path.exists():  # leftover from a failed run in the same second
        shutil.rmtree(path)
    path.mkdir(parents=True)
    return path


# --------------------------------------------------------------------------- entry points


def fetch(
    settings: Settings,
    *,
    force: bool = False,
    client: httpx.Client | None = None,
    now: datetime | None = None,
    progress: Progress | None = None,
) -> FetchResult:
    """Return a raw snapshot, downloading only if none is fresh enough (or force=True)."""
    now = now or utcnow()
    if not force and (fresh := fresh_snapshot(settings, now)):
        return FetchResult(fresh, reused=True)

    own_client = client is None
    client = client or make_client()
    snapshot_dir = _new_snapshot_dir(settings, now)
    try:
        download(client, settings.source_url, snapshot_dir / RAW_FILE, progress)
        snapshot = _finish(settings, snapshot_dir, now=now, origin="apr-opendata")
    except BaseException:
        shutil.rmtree(snapshot_dir, ignore_errors=True)
        raise
    finally:
        if own_client:
            client.close()
    return FetchResult(snapshot, reused=False)


def seed(settings: Settings, source: Path, *, now: datetime | None = None) -> Snapshot:
    """Create a snapshot from a companies JSON already on disk (e.g. a manual download).

    The snapshot's time is the file's modification time, so the usual age rules apply. The
    manifest records origin 'local' and never the path, so nothing local leaks into releases.
    """
    if not source.is_file():
        raise FetchError(f"missing: {source}")
    if now is None:
        now = datetime.fromtimestamp(source.stat().st_mtime).astimezone()
    snapshot_dir = _new_snapshot_dir(settings, now)
    try:
        shutil.copy2(source, snapshot_dir / RAW_FILE)
        return _finish(settings, snapshot_dir, now=now, origin="local")
    except BaseException:
        shutil.rmtree(snapshot_dir, ignore_errors=True)
        raise
