"""Pull a prebuilt database from a GitHub Release.

The data workflow publishes releases tagged `data-<sha12>-s<schema>-n<norm>` with two assets:
    companies-<sha12>-s<schema>-n<norm>.sqlite.zst
    companies-<sha12>-s<schema>-n<norm>.sqlite.zst.sha256   ("<hex>  <file name>")
Only releases built for this code's schema and normaliser versions are considered.
"""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from pathlib import Path

import httpx

from .cache import compatible_suffix, set_current, sha256_file
from .config import Settings

try:  # Python 3.14+
    from compression import zstd as _zstd

    def _decompress(src: Path, dest: Path) -> None:
        with _zstd.open(src, "rb") as fin, dest.open("wb") as fout:
            shutil.copyfileobj(fin, fout, 1024 * 1024)

except ImportError:  # pragma: no cover - exercised on Python < 3.14
    import zstandard as _zstandard

    def _decompress(src: Path, dest: Path) -> None:
        with src.open("rb") as fin, dest.open("wb") as fout:
            _zstandard.ZstdDecompressor().copy_stream(fin, fout)


GITHUB_API = "https://api.github.com"
DB_ASSET_SUFFIX = ".sqlite.zst"


class ReleaseError(RuntimeError):
    pass


@dataclass(frozen=True)
class ReleaseAsset:
    tag: str
    name: str
    url: str
    sha256_url: str

    @property
    def db_name(self) -> str:
        return self.name.removesuffix(".zst")


def find_release(client: httpx.Client, repo: str) -> ReleaseAsset:
    """The newest published data release whose database this code can read."""
    headers = {"Accept": "application/vnd.github+json"}
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if token:  # optional: avoids the anonymous API rate limit in CI
        headers["Authorization"] = f"Bearer {token}"
    response = client.get(
        f"{GITHUB_API}/repos/{repo}/releases", params={"per_page": 30}, headers=headers
    )
    response.raise_for_status()
    wanted = compatible_suffix() + DB_ASSET_SUFFIX
    for release in response.json():  # GitHub returns newest first
        if release.get("draft") or not release.get("tag_name", "").startswith("data-"):
            continue
        assets = {a["name"]: a["browser_download_url"] for a in release.get("assets", [])}
        for name, url in assets.items():
            if name.endswith(wanted) and f"{name}.sha256" in assets:
                return ReleaseAsset(release["tag_name"], name, url, assets[f"{name}.sha256"])
    raise ReleaseError(f"no data release in {repo} with a '*{wanted}' asset")


def pull(settings: Settings, client: httpx.Client, *, repo: str | None = None) -> Path:
    """Download, verify and unpack the newest compatible release DB; make it current."""
    repo = repo or settings.release_repo
    if not repo:
        raise ReleaseError("no release repo: set SERBIA_COMPANY_RELEASE_REPO=owner/repo")
    asset = find_release(client, repo)
    settings.db_dir.mkdir(parents=True, exist_ok=True)
    final = settings.db_dir / asset.db_name
    if final.is_file():
        set_current(settings, final)
        return final

    expected_resp = client.get(asset.sha256_url)
    expected_resp.raise_for_status()
    expected = expected_resp.text.split()[0].strip().lower()

    compressed = settings.db_dir / (asset.name + ".part")
    unpacked = settings.db_dir / (asset.db_name + ".tmp")
    try:
        with client.stream("GET", asset.url) as response, compressed.open("wb") as out:
            response.raise_for_status()
            for chunk in response.iter_bytes(1024 * 1024):
                out.write(chunk)
        actual = sha256_file(compressed)
        if actual != expected:
            raise ReleaseError(f"{asset.name}: sha256 {actual} != published {expected}")
        _decompress(compressed, unpacked)
        unpacked.replace(final)
    finally:
        compressed.unlink(missing_ok=True)
        unpacked.unlink(missing_ok=True)
    set_current(settings, final)
    return final
