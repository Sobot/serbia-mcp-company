from __future__ import annotations

import json
import ssl
from datetime import timedelta

import httpx
import pytest

from serbia_company_mcp.cache import canonical_sha256, latest_snapshot, list_snapshots
from serbia_company_mcp.config import RAW_FILE
from serbia_company_mcp.fetch import (
    FetchError,
    fetch,
    intermediate_pem,
    load_raw,
    make_client,
    make_ssl_context,
    seed,
)

from .conftest import FIXTURE_JSON, FIXTURE_TIME, FakeAPR


def test_first_fetch_downloads_and_writes_manifest(settings, client, apr):
    result = fetch(settings, client=client, now=FIXTURE_TIME)
    assert not result.reused
    assert apr.downloads == 1
    m = result.snapshot.manifest
    assert m.snapshot_date == "2026-11-30"
    assert m.origin == "apr-opendata"
    assert m.companies == len(json.loads(FIXTURE_JSON.read_bytes())["Podaci"])
    assert (result.snapshot.path / RAW_FILE).is_file()
    assert not list(result.snapshot.path.glob("*.part"))


def test_fresh_snapshot_is_reused_without_any_request(settings, client, apr):
    fetch(settings, client=client, now=FIXTURE_TIME)
    again = fetch(settings, client=client, now=FIXTURE_TIME + timedelta(days=29))
    assert again.reused
    assert apr.downloads == 1


def test_stale_snapshot_or_force_downloads_again(settings, client, apr):
    fetch(settings, client=client, now=FIXTURE_TIME)
    fetch(settings, client=client, now=FIXTURE_TIME + timedelta(days=31))
    fetch(settings, client=client, now=FIXTURE_TIME + timedelta(days=31, hours=1), force=True)
    assert apr.downloads == 3


def test_only_the_newest_snapshots_are_kept(settings, client):
    for day in range(4):
        fetch(settings, client=client, now=FIXTURE_TIME + timedelta(days=day), force=True)
    assert len(list_snapshots(settings.raw_dir)) == settings.keep_raw


def test_failed_download_keeps_the_previous_snapshot(settings, client, apr):
    first = fetch(settings, client=client, now=FIXTURE_TIME).snapshot
    apr.status = 503
    with pytest.raises(httpx.HTTPStatusError):
        fetch(settings, client=client, now=FIXTURE_TIME + timedelta(days=40))
    assert latest_snapshot(settings) == first
    assert len(list(settings.raw_dir.iterdir())) == 1


def test_bad_document_is_rejected(settings, write_json):
    apr = FakeAPR(body=b'{"DatumPreseka": "2026-11-30", "Podaci": {"123": {}}}')
    with (
        make_client(transport=httpx.MockTransport(apr)) as client,
        pytest.raises(FetchError, match="bad record"),
    ):
        fetch(settings, client=client, now=FIXTURE_TIME)
    assert not list(settings.raw_dir.iterdir())


@pytest.mark.parametrize(
    "doc",
    [
        {"Podaci": {}},
        {"DatumPreseka": "30.11.2026", "Podaci": {"08774633": {}}},
        {"DatumPreseka": "2026-11-30", "Podaci": {}},
        [],
    ],
)
def test_load_raw_validates_shape(write_json, doc):
    with pytest.raises(FetchError):
        load_raw(write_json(doc))


def test_source_sha_ignores_key_order_and_snapshot_date(write_json):
    doc = json.loads(FIXTURE_JSON.read_bytes())
    shuffled = {
        "Podaci": {mb: dict(reversed(row.items())) for mb, row in reversed(doc["Podaci"].items())},
        "DatumPreseka": "2026-12-01",
    }
    a = load_raw(write_json(doc, "a.json"))
    b = load_raw(write_json(shuffled, "b.json"))
    assert canonical_sha256(a.companies) == canonical_sha256(b.companies)
    changed = json.loads(FIXTURE_JSON.read_bytes())
    first = next(iter(changed["Podaci"]))
    changed["Podaci"][first]["NazivStatus"] = "У стечају"
    c = load_raw(write_json(changed, "c.json"))
    assert canonical_sha256(c.companies) != canonical_sha256(a.companies)


def test_seed_records_no_local_path(settings):
    snapshot = seed(settings, FIXTURE_JSON, now=FIXTURE_TIME)
    assert snapshot.manifest.origin == "local"
    text = (snapshot.path / "manifest.json").read_text("utf-8")
    assert str(FIXTURE_JSON.parent) not in text


def test_tls_context_adds_apr_intermediate_and_keeps_verification():
    ctx = make_ssl_context()
    assert ctx.verify_mode == ssl.CERT_REQUIRED
    assert ctx.check_hostname
    subjects = [dict(x[0] for x in c["subject"]) for c in ctx.get_ca_certs()]
    assert any("SSL2BUY" in s.get("commonName", "") for s in subjects)
    assert "BEGIN CERTIFICATE" in intermediate_pem()
