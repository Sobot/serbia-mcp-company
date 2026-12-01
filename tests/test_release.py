from __future__ import annotations

import hashlib

import httpx
import pytest

from serbia_company_mcp import release
from serbia_company_mcp.cache import compatible_suffix, resolve_db
from serbia_company_mcp.config import Settings
from serbia_company_mcp.fetch import make_client

REPO = "owner/serbia-company-mcp"
DB_BYTES = b"SQLite format 3\x00" + b"\x01" * 1000


def _compress(data: bytes) -> bytes:
    try:
        from compression import zstd

        return zstd.compress(data)
    except ImportError:  # Python < 3.14
        import zstandard

        return zstandard.ZstdCompressor().compress(data)


def _asset(name: str) -> dict:
    return {"name": name, "browser_download_url": f"https://dl.example/{name}"}


class ReleaseServer:
    def __init__(self, name: str | None = None, sha_override: str | None = None):
        self.name = name or f"companies-0123456789ab{compatible_suffix()}.sqlite.zst"
        self.blob = _compress(DB_BYTES)
        self.sha = sha_override or hashlib.sha256(self.blob).hexdigest()
        self.downloads = 0

    def releases(self) -> list[dict]:
        old = "companies-ffffffffffff-s0-n0.sqlite.zst"
        return [
            {"tag_name": "v0.1.0", "draft": False, "assets": [_asset("whl")]},
            {"tag_name": "data-draft", "draft": True, "assets": [_asset(self.name)]},
            {
                "tag_name": f"data-{self.name}",
                "draft": False,
                "assets": [_asset(self.name), _asset(self.name + ".sha256")],
            },
            {
                "tag_name": "data-old",
                "draft": False,
                "assets": [_asset(old), _asset(old + ".sha256")],
            },
        ]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.startswith(f"{release.GITHUB_API}/repos/{REPO}/releases"):
            return httpx.Response(200, json=self.releases())
        if url.endswith(".sha256"):
            return httpx.Response(200, text=f"{self.sha}  {self.name}\n")
        if url.endswith(self.name):
            self.downloads += 1
            return httpx.Response(200, content=self.blob)
        return httpx.Response(404)


def test_pull_downloads_verifies_and_sets_current(settings: Settings):
    srv = ReleaseServer()
    with make_client(httpx.MockTransport(srv)) as client:
        path = release.pull(settings, client, repo=REPO)
    assert path.read_bytes() == DB_BYTES
    assert path.name == srv.name.removesuffix(".zst")
    assert resolve_db(settings) == path.resolve()
    assert list(settings.db_dir.glob("*.part")) == []


def test_pull_skips_download_when_db_present(settings: Settings):
    srv = ReleaseServer()
    with make_client(httpx.MockTransport(srv)) as client:
        release.pull(settings, client, repo=REPO)
        release.pull(settings, client, repo=REPO)
    assert srv.downloads == 1


def test_pull_rejects_checksum_mismatch(settings: Settings):
    srv = ReleaseServer(sha_override="0" * 64)
    with (
        make_client(httpx.MockTransport(srv)) as client,
        pytest.raises(release.ReleaseError, match="sha256"),
    ):
        release.pull(settings, client, repo=REPO)
    assert resolve_db(settings) is None
    assert list(settings.db_dir.iterdir()) == []


def test_pull_ignores_incompatible_releases(settings: Settings):
    srv = ReleaseServer(name="companies-0123456789ab-s99-n99.sqlite.zst")
    with (
        make_client(httpx.MockTransport(srv)) as client,
        pytest.raises(release.ReleaseError, match="no data release"),
    ):
        release.pull(settings, client, repo=REPO)


def test_pull_needs_a_repo(settings: Settings):
    with (
        make_client(httpx.MockTransport(ReleaseServer())) as client,
        pytest.raises(release.ReleaseError, match="SERBIA_COMPANY_RELEASE_REPO"),
    ):
        release.pull(settings, client)
