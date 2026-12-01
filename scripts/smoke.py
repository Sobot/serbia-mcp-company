"""Smoke-test a running server over Streamable HTTP.

    uv run python scripts/smoke.py https://<service>.run.app/mcp [--expect-full]

Checks the tool list, one lookup and one get with structured content, a tool error, and the
results view. --expect-full also checks the row count (the full database is loaded).
"""

from __future__ import annotations

import asyncio
import sys

from fastmcp import Client

EXPECTED_TOOLS = {"company_lookup", "company_get", "company_lookup_batch", "about"}
RESULTS_URI = "ui://srbija/company/results.html"


async def main(url: str, expect_full: bool) -> None:
    async with Client(url, timeout=60) as client:
        tools = {t.name for t in await client.list_tools()}
        missing = EXPECTED_TOOLS - tools
        assert not missing, f"missing tools: {missing}"

        result = await client.call_tool("company_lookup", {"query": "pošta srbije"})
        data = result.structured_content
        assert data and data["results"], f"no results: {data}"
        best = data["results"][0]
        print(f"lookup: {best['name']['text_latin']} (MB {best['mb']}, {best['status']})")
        assert best["mb"] == "07461429", best

        got = await client.call_tool("company_get", {"mb": "07461429"})
        assert got.structured_content["results"][0]["citation"]["register"] == "apr"

        missing_mb = await client.call_tool("company_get", {"mb": "07461428"}, raise_on_error=False)
        assert missing_mb.is_error, missing_mb

        about = await client.call_tool("about", {})
        print(f"about: {about.content[0].text}")
        if expect_full:
            counts = about.structured_content["domains"][0]["counts"]
            assert counts["companies"] > 100_000, counts

        html = (await client.read_resource(RESULTS_URI))[0].text
        assert "ui/initialize" in html
    print("smoke test passed")


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if not args:
        sys.exit(__doc__)
    asyncio.run(main(args[0], "--expect-full" in sys.argv))
