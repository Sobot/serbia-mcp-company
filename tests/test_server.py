"""The MCP surface, through FastMCP's in-memory client."""

from __future__ import annotations

from pathlib import Path

import jsonschema
import pytest
from fastmcp import Client

from serbia_company_mcp.schemas import ABOUT, BATCH, ENVELOPE
from serbia_company_mcp.server import RESULTS_URI, SYNC_BATCH_LIMIT, create_server

TOOLS = {"company_lookup", "company_get", "company_lookup_batch", "about"}


@pytest.fixture
async def client(fixture_db: Path):
    async with Client(create_server(fixture_db)) as c:
        yield c


async def test_tools_are_listed_with_schemas_and_view(client):
    tools = {t.name: t for t in await client.list_tools()}
    assert set(tools) == TOOLS
    for name in TOOLS - {"about"}:
        t = tools[name]
        assert t.output_schema
        assert t.meta["ui"] == {"resourceUri": RESULTS_URI, "visibility": ["model", "app"]}
        assert t.meta["rs.mcpsrbija/domain"] == "company"
        assert t.annotations.read_only_hint is True
    assert tools["about"].meta["rs.mcpsrbija/domain"] == "all"
    assert tools["company_get"].input_schema["properties"]["mb"]["pattern"] == "^[0-9]{8}$"


async def test_lookup_returns_summary_and_structured_content(client):
    r = await client.call_tool("company_lookup", {"query": "pošta srbije"})
    jsonschema.validate(r.structured_content, ENVELOPE)
    assert r.content[0].text == r.structured_content["summary"]
    assert r.structured_content["results"][0]["mb"] == "07461429"


async def test_lookup_with_filters_only(client):
    r = await client.call_tool(
        "company_lookup", {"municipality": "Beograd", "status": ["active"], "limit": 3}
    )
    jsonschema.validate(r.structured_content, ENVELOPE)
    assert r.structured_content["page"]["total"] >= 3


async def test_get(client):
    r = await client.call_tool("company_get", {"mb": "17202154"})
    jsonschema.validate(r.structured_content, ENVELOPE)
    assert r.structured_content["results"][0]["status"] == "in_bankruptcy"


async def test_tool_errors_carry_code_and_hint(client):
    r = await client.call_tool("company_get", {"mb": "07461428"}, raise_on_error=False)
    assert r.is_error
    assert r.structured_content["error"]["code"] == "not_found"
    assert "company_lookup" in r.content[0].text
    r = await client.call_tool(
        "company_lookup", {"query": "x", "municipality": "Atlantida"}, raise_on_error=False
    )
    assert r.is_error and r.structured_content["error"]["code"] == "invalid_argument"


async def test_schema_rejects_a_malformed_mb(client):
    r = await client.call_tool("company_get", {"mb": "123"}, raise_on_error=False)
    assert r.is_error


async def test_about(client):
    r = await client.call_tool("about", {})
    jsonschema.validate(r.structured_content, ABOUT)
    assert r.structured_content["domains"][0]["domain"] == "company"
    r = await client.call_tool("about", {"domain": "law"})
    assert r.structured_content["domains"] == []


async def test_batch_inline(client):
    r = await client.call_tool(
        "company_lookup_batch", {"queries": ["07461429", "17202154", "qqzzxx"]}
    )
    jsonschema.validate(r.structured_content, BATCH)
    assert r.structured_content["by_status"] == {"active": 1, "in_bankruptcy": 1}


async def test_large_batch_runs_for_a_task_capable_client(client):
    # FastMCP runs task=True tools as tasks whenever the client supports them.
    queries = ["07461429"] * (SYNC_BATCH_LIMIT + 1)
    r = await client.call_tool("company_lookup_batch", {"queries": queries})
    assert r.structured_content["matched"] == SYNC_BATCH_LIMIT + 1


async def test_large_batch_without_tasks_is_refused(client, monkeypatch):
    from serbia_company_mcp import server

    monkeypatch.setattr(server, "_in_task", lambda ctx: False)
    queries = ["07461429"] * (SYNC_BATCH_LIMIT + 1)
    r = await client.call_tool("company_lookup_batch", {"queries": queries}, raise_on_error=False)
    assert r.is_error
    assert r.structured_content["error"]["code"] == "invalid_argument"
    small = await client.call_tool("company_lookup_batch", {"queries": queries[:SYNC_BATCH_LIMIT]})
    assert small.structured_content["matched"] == SYNC_BATCH_LIMIT


async def test_stateless_deployments_can_raise_the_inline_limit(client, monkeypatch):
    from serbia_company_mcp import server

    monkeypatch.setattr(server, "_in_task", lambda ctx: False)
    monkeypatch.setenv("SERBIA_COMPANY_SYNC_BATCH_LIMIT", "1000")
    queries = ["07461429", "delta holding"] * 60
    r = await client.call_tool("company_lookup_batch", {"queries": queries})
    assert r.structured_content["matched"] == 120


@pytest.mark.parametrize(("value", "limit"), [("5", 5), ("0", 1), ("99999", 1000), ("x", 20)])
def test_sync_batch_limit_is_clamped(monkeypatch, value, limit):
    from serbia_company_mcp.server import sync_batch_limit

    monkeypatch.setenv("SERBIA_COMPANY_SYNC_BATCH_LIMIT", value)
    assert sync_batch_limit() == limit


async def test_batch_as_background_task(client):
    from fastmcp_tasks import call_tool_task

    queries = ["07461429", "delta holding"] * 30
    task = await call_tool_task(client, "company_lookup_batch", {"queries": queries})
    result = await task.result()
    jsonschema.validate(result.structured_content, BATCH)
    assert result.structured_content["matched"] == 60


async def test_results_view_is_a_self_contained_mcp_app(client):
    listed = {str(r.uri): r for r in await client.list_resources()}
    ui = listed[RESULTS_URI]
    assert ui.mime_type == "text/html;profile=mcp-app"
    assert ui.meta["ui"]["csp"] == {"connectDomains": [], "resourceDomains": []}
    html = (await client.read_resource(RESULTS_URI))[0].text
    assert "ui/initialize" in html and "company_get" in html
    assert "http://" not in html.replace("http://www.w3.org", "")
    assert "<script src" not in html and "<link" not in html


async def test_resources(client):
    templates = {t.uri_template for t in await client.list_resource_templates()}
    assert "company://{mb}" in templates
    body = (await client.read_resource("company://07461429"))[0].text
    assert '"07461429"' in body
    about = (await client.read_resource("about://company"))[0].text
    assert '"apr-opendata"' in about


async def test_prompt_and_completions(client):
    msg = await client.get_prompt("company_check", {"mb_or_name": "delta holding"})
    assert "company_lookup" in msg.messages[0].content.text
    ref = {"type": "ref/prompt", "name": "company_check"}
    done = await client.complete(ref, {"name": "municipality", "value": "pali"})
    assert "Palilula (Beograd)" in done.values


async def test_mounts_into_a_hub_without_prefix(fixture_db: Path):
    """mcp-srbija mounts this server; the hub needs the tasks extension too."""
    from fastmcp import FastMCP
    from fastmcp_tasks import TasksExtension

    hub = FastMCP("mcp-srbija")
    hub.add_extension(TasksExtension())
    hub.mount(create_server(fixture_db))
    async with Client(hub) as c:
        names = {t.name for t in await c.list_tools()}
        assert names >= TOOLS
        r = await c.call_tool("company_get", {"mb": "07461429"})
        assert r.structured_content["results"][0]["mb"] == "07461429"


@pytest.mark.parametrize("path", ["/health", "/healthz"])
def test_health_routes_report_data_but_no_paths(fixture_db: Path, path: str):
    from starlette.testclient import TestClient

    with TestClient(create_server(fixture_db).http_app()) as http:
        resp = http.get(path)
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["snapshot_date"] == "2026-11-30"
    assert str(fixture_db.parent) not in resp.text
    assert "/tmp" not in resp.text and "/home" not in resp.text
