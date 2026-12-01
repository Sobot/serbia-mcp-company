from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from serbia_company_mcp.build import build
from serbia_company_mcp.config import SOURCE_URL, Settings
from serbia_company_mcp.fetch import seed

FIXTURES = Path(__file__).parent / "fixtures"
FIXTURE_JSON = FIXTURES / "companies.json"
FIXTURE_TIME = datetime(2026, 12, 1, 6, 0, tzinfo=UTC)


class FakeAPR:
    """httpx MockTransport handler serving the APR open-data document."""

    def __init__(self, body: bytes | None = None) -> None:
        self.body = body if body is not None else FIXTURE_JSON.read_bytes()
        self.downloads = 0
        self.status = 200

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if str(request.url) != SOURCE_URL:
            return httpx.Response(404, json={"title": "404 Not Found"})
        self.downloads += 1
        return httpx.Response(
            self.status, content=self.body, headers={"content-type": "application/json"}
        )


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(cache_dir=tmp_path / "cache", data_dir=tmp_path / "data")


@pytest.fixture
def apr() -> FakeAPR:
    return FakeAPR()


@pytest.fixture
def client(apr: FakeAPR):
    from serbia_company_mcp.fetch import make_client

    with make_client(transport=httpx.MockTransport(apr)) as c:
        yield c


@pytest.fixture
def write_json(tmp_path: Path):
    def write(doc: dict, name: str = "companies.json") -> Path:
        path = tmp_path / name
        path.write_text(json.dumps(doc, ensure_ascii=False), "utf-8")
        return path

    return write


@pytest.fixture(scope="session")
def fixture_db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("fixture-db")
    settings = Settings(cache_dir=root / "cache", data_dir=root / "data")
    snapshot = seed(settings, FIXTURE_JSON, now=FIXTURE_TIME)
    return build(settings, snapshot).path
