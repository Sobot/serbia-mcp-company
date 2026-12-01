"""The FastMCP server: tools, resources, prompt, completions and the results view (MCP App)."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
from collections.abc import Callable
from importlib import resources
from pathlib import Path
from typing import Annotated, Literal

from fastmcp import Context, FastMCP
from fastmcp.apps import AppConfig, ResourceCSP
from fastmcp.tools import ToolResult
from fastmcp_tasks import TasksExtension
from mcp.types import ToolAnnotations
from pydantic import Field
from starlette.requests import Request
from starlette.responses import JSONResponse

from . import __version__
from .cache import resolve_db
from .config import Settings
from .db import CompanyDB
from .normalize import STATUSES, norm_name
from .schemas import ABOUT, BATCH, ENVELOPE
from .search import CompanySearch, LookupFilters, SearchError

CONTRACT_VERSION = "0.2"
RESULTS_URI = "ui://srbija/company/results.html"
SYNC_BATCH_LIMIT = 20
MAX_BATCH = 1000


def sync_batch_limit() -> int:
    """Most queries company_lookup_batch runs inline, without a background task.

    20 by default, as the contract asks. Stateless deployments have no session to hold a task,
    so they raise it with SERBIA_COMPANY_SYNC_BATCH_LIMIT (the Cloudflare Container sets 1000,
    as serbia-address-mcp runs its batches there). Clamped to 1..1000.
    """
    try:
        value = int(os.environ.get("SERBIA_COMPANY_SYNC_BATCH_LIMIT", SYNC_BATCH_LIMIT))
    except ValueError:
        return SYNC_BATCH_LIMIT
    return max(1, min(value, MAX_BATCH))


# Query text can be confidential (a lawyer's client), so it is never logged: only the tool,
# its latency and the result count.
log = logging.getLogger("serbia_company_mcp")

INSTRUCTIONS = (
    "Serbian company register lookup over APR open data (Агенција за привредне регистре). "
    "Put the company name in `query` as the user wrote it, in Cyrillic or Latin, with or "
    "without diacritics and legal form ('Пошта Србије', 'posta srbije doo'); an 8-digit "
    "matični broj (MB) works too. Narrow with municipality, status, legal_form or activity "
    "(KD2025 code). Results carry the MB, status (active, in_liquidation, in_bankruptcy), "
    "legal form, seat municipality, founding date and main activity. Call company_get with "
    "an MB for one record. Cite the result's `citation`. The data has no PIB, street "
    "address, officers, entrepreneurs or deleted companies. Call `about` for freshness."
)

_META = {
    "rs.mcpsrbija/domain": "company",
    "rs.mcpsrbija/tier": "free",
    "rs.mcpsrbija/status": "live",
}
_READ_ONLY = ToolAnnotations(
    readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
)
_RESULTS_APP = AppConfig(resource_uri=RESULTS_URI, visibility=["model", "app"])

Status = Literal["active", "in_liquidation", "in_bankruptcy", "deleted", "other"]
assert set(Status.__args__) == set(STATUSES)  # type: ignore[attr-defined]


class _State:
    """Opens the database lazily, once."""

    def __init__(self, db_path: Path | None = None) -> None:
        self._db_path = db_path
        self._search: CompanySearch | None = None
        self._lock = threading.Lock()

    @property
    def search(self) -> CompanySearch:
        if self._search is None:
            with self._lock:
                if self._search is None:
                    path = self._db_path or resolve_db(Settings.from_env())
                    if path is None:
                        raise RuntimeError(
                            "No company database. Run `serbia-company-mcp data pull` "
                            "(prebuilt) or `data fetch` + `data build`."
                        )
                    self._search = CompanySearch(CompanyDB(path))
        return self._search


def _error(exc: SearchError) -> ToolResult:
    """A tool error the model can act on: isError with the contract's error object."""
    return ToolResult(
        content=f"{exc.message} {exc.hint}",
        structured_content={"error": exc.to_dict()},
        is_error=True,
    )


def _run(tool: str, fn: Callable[[], dict], count_key: str = "results") -> ToolResult:
    started = time.perf_counter()
    try:
        envelope = fn()
    except SearchError as exc:
        log.info("tool=%s error=%s ms=%.1f", tool, exc.code, _ms(started))
        return _error(exc)
    log.info("tool=%s results=%d ms=%.1f", tool, len(envelope.get(count_key, [])), _ms(started))
    return ToolResult(content=envelope["summary"], structured_content=envelope)


def _ms(started: float) -> float:
    return (time.perf_counter() - started) * 1000


def create_server(db_path: Path | None = None) -> FastMCP:
    state = _State(db_path)
    mcp = FastMCP(name="serbia-company-mcp", instructions=INSTRUCTIONS, version=__version__)
    # Background tasks (company_lookup_batch). The backend is in-memory unless
    # FASTMCP_DOCKET_URL points at Redis, which multi-instance deployments need.
    mcp.add_extension(TasksExtension())

    # ------------------------------------------------------------------ tools

    @mcp.tool(
        name="company_lookup",
        title="Pretraga privrednih subjekata",
        description=(
            "Find Serbian companies (privredna društva) by name in any script, or by MB, in "
            "the APR register -> ranked candidates with MB, status, legal form, seat "
            "municipality, founding date and main activity (KD2025). Filters narrow by "
            "municipality, status, legal form, activity code and founding date; with no query "
            "they list matching companies (e.g. active IT companies in Novi Sad: "
            "municipality='Novi Sad', activity='62', status=['active']). Paginate with offset."
        ),
        output_schema=ENVELOPE,
        annotations=_READ_ONLY,
        meta={**_META, "rs.mcpsrbija/p95Ms": 100},
        app=_RESULTS_APP,
    )
    def company_lookup(
        query: Annotated[
            str | None,
            Field(description="Company name as the user wrote it, or an MB.", max_length=300),
        ] = None,
        municipality: Annotated[
            str | None,
            Field(description="Seat municipality or city (any script), or its APR code."),
        ] = None,
        status: Annotated[
            list[Status] | None,
            Field(description="Keep only these statuses, e.g. ['active']."),
        ] = None,
        legal_form: Annotated[
            str | None,
            Field(description="DOO, AD, OAD, ZAD, OD, KD, JP, DP, ZADRUGA, OGRANAK …"),
        ] = None,
        activity: Annotated[
            str | None,
            Field(
                description="KD2025 activity code or prefix ('62', '6210'), or a section "
                "letter ('J').",
                max_length=4,
            ),
        ] = None,
        founded_from: Annotated[
            str | None, Field(description="Founded on or after, YYYY-MM-DD.")
        ] = None,
        founded_to: Annotated[
            str | None, Field(description="Founded on or before, YYYY-MM-DD.")
        ] = None,
        limit: Annotated[int, Field(ge=1, le=20)] = 10,
        offset: Annotated[int, Field(ge=0, le=200)] = 0,
    ) -> ToolResult:
        filters = LookupFilters(
            municipality=municipality,
            status=tuple(status or ()),
            legal_form=legal_form,
            activity=activity,
            founded_from=founded_from,
            founded_to=founded_to,
        )
        return _run(
            "company_lookup",
            lambda: state.search.lookup(query, filters, limit=limit, offset=offset),
        )

    @mcp.tool(
        name="company_get",
        title="Privredni subjekt",
        description=(
            "One Serbian company by matični broj (MB, 8 digits) from the APR register: name "
            "(Cyrillic and Latin), legal form, status as APR labels it, founding date, seat "
            "municipality and main activity. Use company_lookup first when you only have a "
            "name. PIB, street address and officers are not in APR open data."
        ),
        output_schema=ENVELOPE,
        annotations=_READ_ONLY,
        meta={**_META, "rs.mcpsrbija/p95Ms": 50},
        app=_RESULTS_APP,
    )
    def company_get(
        mb: Annotated[
            str,
            Field(
                description="Matični broj (company registration number), 8 digits.",
                pattern=r"^[0-9]{8}$",
            ),
        ],
        include: Annotated[
            list[Literal["officers", "activities", "history"]],
            Field(description="Extra sections; APR open data has none of them yet."),
        ] = [],  # noqa: B006 - pydantic copies defaults
    ) -> ToolResult:
        return _run("company_get", lambda: state.search.get(mb, tuple(include)))

    @mcp.tool(
        name="company_lookup_batch",
        title="Provera više privrednih subjekata",
        description=(
            "Up to 1,000 company names or MBs at once (e.g. a column of suppliers). Returns "
            "the best match per query, or null, and counts by status, so it answers 'which "
            "of these are in liquidation or bankruptcy'. Runs as a background task with "
            "progress when the client supports tasks; otherwise inline, at most 20 queries "
            "unless the deployment allows more."
        ),
        output_schema=BATCH,
        annotations=_READ_ONLY,
        meta={**_META, "rs.mcpsrbija/p95Ms": 1000},
        app=_RESULTS_APP,
        task=True,
    )
    async def company_lookup_batch(
        queries: Annotated[list[str], Field(min_length=1, max_length=1000)],
        ctx: Context,
        municipality: Annotated[
            str | None, Field(description="Optional municipality applied to every name query.")
        ] = None,
    ) -> ToolResult:
        started = time.perf_counter()
        limit = sync_batch_limit()
        if len(queries) > limit and not _in_task(ctx):
            return _error(
                SearchError(
                    "invalid_argument",
                    f"{len(queries)} queries need a background task; this client did not "
                    "request one.",
                    f"Send at most {limit} queries per call, or call it as a task.",
                )
            )
        search = state.search
        filters = LookupFilters(municipality=municipality)
        items: list[dict] = []
        total = len(queries)
        chunk = 50
        try:
            for start in range(0, total, chunk):
                part = queries[start : start + chunk]
                items += await asyncio.to_thread(search.batch_items, part, filters, start)
                await ctx.report_progress(min(start + chunk, total), total)
        except SearchError as exc:
            return _error(exc)
        envelope = search.batch_envelope(items)
        log.info("tool=company_lookup_batch items=%d ms=%.1f", total, _ms(started))
        return ToolResult(content=envelope["summary"], structured_content=envelope)

    @mcp.tool(
        name="about",
        title="O MCP Srbija",
        description=(
            "What this server covers: sources, how fresh the company data is, counts by "
            "status and known gaps. Call it when unsure whether a question can be answered "
            "here, or when a result looks stale."
        ),
        output_schema=ABOUT,
        annotations=_READ_ONLY,
        meta={**_META, "rs.mcpsrbija/domain": "all", "rs.mcpsrbija/p95Ms": 100},
    )
    def about(
        domain: Annotated[str | None, Field(description="Domain slug, e.g. 'company'.")] = None,
    ) -> ToolResult:
        info = state.search.about()
        domains = [info] if domain in (None, "company") else []
        record = info["sources"][0]["record_date"]
        by_status = info["counts"].get("by_status", {})
        summary = (
            f"APR company register exported on {record}: "
            f"{info['counts'].get('companies', 0):,} companies "
            f"({by_status.get('active', 0):,} active, "
            f"{by_status.get('in_liquidation', 0):,} in liquidation, "
            f"{by_status.get('in_bankruptcy', 0):,} in bankruptcy)."
            if domains
            else f"No domain '{domain}' on this server; it serves 'company'."
        )
        return ToolResult(
            content=summary,
            structured_content={
                "summary": summary,
                "profile": "company",
                "contract_version": CONTRACT_VERSION,
                "domains": domains,
            },
        )

    # ------------------------------------------------------------------ resources

    @mcp.resource(
        RESULTS_URI,
        name="company-results",
        title="Privredni subjekti",
        description="Results view for company lookups and batch checks (MCP App).",
        # Self-contained page: no external scripts, styles, fonts or fetches.
        app=AppConfig(
            csp=ResourceCSP(resource_domains=[], connect_domains=[]), prefers_border=True
        ),
    )
    def results_view() -> str:
        return resources.files("serbia_company_mcp").joinpath("ui/results.html").read_text("utf-8")

    @mcp.resource(
        "company://{mb}",
        name="company",
        description="One company record by MB, as JSON.",
        mime_type="application/json",
    )
    def company_resource(mb: str) -> str:
        try:
            return json.dumps(state.search.get(mb), ensure_ascii=False)
        except SearchError as exc:
            return json.dumps({"error": exc.to_dict()}, ensure_ascii=False)

    @mcp.resource(
        "about://company",
        name="about-company",
        description="Freshness and coverage of the company data, as JSON.",
        mime_type="application/json",
    )
    def about_resource() -> str:
        return json.dumps(state.search.about(), ensure_ascii=False)

    # ------------------------------------------------------------------ prompt + completion

    @mcp.prompt(
        name="company_check",
        title="Provera privrednog subjekta",
        description="Check a company's registration status before doing business with it.",
    )
    def company_check(mb_or_name: str, municipality: str | None = None) -> str:
        where = f" (seat: {municipality})" if municipality else ""
        return (
            f"Check the Serbian company '{mb_or_name}'{where} in the APR register.\n"
            "1. If it is an 8-digit MB, call company_get with it. Otherwise call "
            "company_lookup with the name as `query`"
            + (f" and municipality '{municipality}'" if municipality else "")
            + ".\n2. If several companies match, show the top candidates (name, MB, "
            "municipality, status) and ask which one is meant.\n3. Report the status "
            "(active, in liquidation, in bankruptcy), legal form, founding date, seat and main "
            "activity, with the citation and its snapshot date.\n4. Say plainly that APR open "
            "data has no PIB, street address or officers, that entrepreneurs and deleted "
            "companies are not covered, and that an official APR extract is the authentic "
            "record."
        )

    @mcp.completion
    def complete(ref, argument, context):
        value = argument.value or ""
        db = state.search.db
        if argument.name == "municipality":
            return [name for name, _code in db.municipalities(norm_name(value), limit=100)]
        if argument.name == "legal_form":
            forms = sorted({abbr for _i, abbr, _lat, _norm in db.legal_forms()})
            return [f for f in forms if f.lower().startswith(value.lower())]
        if argument.name == "activity":
            return [code for code, _name in db.activities(value.strip(), limit=100)]
        if argument.name == "status":
            return [s for s in STATUSES if s.startswith(value)]
        return None

    # ------------------------------------------------------------------ health

    # Cloud Run's front end answers paths ending in "z" itself (404), so /healthz never reaches
    # the container there: /health is the one to probe. Neither reports file paths.
    async def health(_request: Request) -> JSONResponse:
        try:
            meta = state.search.db.meta
        except Exception:  # report, don't crash the probe; details stay in the server log
            log.exception("health check failed")
            return JSONResponse({"status": "error"}, status_code=503)
        return JSONResponse(
            {
                "status": "ok",
                "version": __version__,
                "snapshot_date": meta.get("snapshot_date"),
                "source_sha256": meta.get("source_sha256"),
                "schema_version": meta.get("schema_version"),
                "normalizer_version": meta.get("normalizer_version"),
                "counts": json.loads(meta.get("counts", "{}")),
            }
        )

    mcp.custom_route("/health", methods=["GET"])(health)
    mcp.custom_route("/healthz", methods=["GET"])(health)

    mcp._company_state = state  # type: ignore[attr-defined]  # for tests
    return mcp


def _in_task(ctx: Context) -> bool:
    """True when this call runs as a background task (the client asked for one)."""
    return ctx.is_background_task
