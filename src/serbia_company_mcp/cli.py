"""Command line: serve the MCP server, look up companies, and manage the data."""

from __future__ import annotations

import json
import logging
import sys
from pathlib import Path
from typing import Annotated

import typer

from . import fetch as fetch_mod
from . import release as release_mod
from .cache import latest_snapshot, list_snapshots, resolve_db, utcnow
from .config import NORMALIZER_VERSION, SCHEMA_VERSION, Settings

app = typer.Typer(help="Serbian company lookup MCP server (APR open data).")
data_app = typer.Typer(help="Download, cache and build the company data.")
app.add_typer(data_app, name="data")


def _progress(done: int) -> None:
    typer.echo(f"\r  companies.json: {done / 1024 / 1024:8.1f} MB", nl=False, err=True)


@data_app.command("fetch")
def data_fetch(
    force: Annotated[bool, typer.Option(help="Download even if a fresh snapshot exists.")] = False,
) -> None:
    """Download the APR register, or reuse a snapshot younger than SERBIA_COMPANY_MAX_AGE days."""
    settings = Settings.from_env()
    result = fetch_mod.fetch(settings, force=force, progress=_progress)
    snap = result.snapshot
    if not result.reused:
        typer.echo("", err=True)
    verb = "reused" if result.reused else "downloaded"
    typer.echo(
        f"{verb} {snap.path.name} (APR snapshot {snap.manifest.snapshot_date}, "
        f"{snap.manifest.companies:,} companies, age {snap.age().days} d, "
        f"source sha {snap.manifest.source_sha256[:12]})"
    )


@data_app.command("build")
def data_build(
    force: Annotated[bool, typer.Option(help="Rebuild even if the database exists.")] = False,
) -> None:
    """Build the SQLite database from the newest raw snapshot (skipped if already built)."""
    from .build import build

    settings = Settings.from_env()
    snap = latest_snapshot(settings)
    if snap is None:
        typer.echo("No raw snapshot: run `data fetch` (or `data seed <file>`) first.", err=True)
        raise typer.Exit(1)
    result = build(settings, snap, force=force, progress=lambda m: typer.echo(f"  {m}", err=True))
    verb = "built" if result.built else "already built"
    typer.echo(f"{verb} {result.path.name}")
    typer.echo(json.dumps(result.counts, ensure_ascii=False))


@data_app.command("key")
def data_key() -> None:
    """Print the database key of the newest snapshot (used by CI to name releases)."""
    from .cache import db_key

    snap = latest_snapshot(Settings.from_env())
    if snap is None:
        raise typer.Exit(1)
    typer.echo(db_key(snap.manifest.source_sha256))


@data_app.command("seed")
def data_seed(
    source: Annotated[Path, typer.Argument(help="An APR companies JSON already on disk.")],
) -> None:
    """Create a snapshot from a file already on disk, without downloading."""
    snap = fetch_mod.seed(Settings.from_env(), source)
    typer.echo(
        f"seeded {snap.path.name} (APR snapshot {snap.manifest.snapshot_date}, "
        f"source sha {snap.manifest.source_sha256[:12]})"
    )


@data_app.command("pull")
def data_pull(
    repo: Annotated[str | None, typer.Option(help="owner/repo with data-* releases.")] = None,
) -> None:
    """Download the newest prebuilt database from GitHub Releases."""
    settings = Settings.from_env()
    with fetch_mod.make_client() as client:
        path = release_mod.pull(settings, client, repo=repo)
    typer.echo(f"current database: {path.name}")


@data_app.command("status")
def data_status(as_json: Annotated[bool, typer.Option("--json")] = False) -> None:
    """Show cached snapshots and the database the server would use."""
    settings = Settings.from_env()
    now = utcnow()
    snapshots = [
        {
            "name": s.path.name,
            "downloaded_at": s.manifest.downloaded_at,
            "snapshot_date": s.manifest.snapshot_date,
            "companies": s.manifest.companies,
            "age_days": round(s.age(now).total_seconds() / 86400, 1),
            "origin": s.manifest.origin,
            "source_sha256": s.manifest.source_sha256,
            "fresh": s.age(now).days < settings.max_age_days,
        }
        for s in list_snapshots(settings.raw_dir)
    ]
    try:
        db = resolve_db(settings)
    except FileNotFoundError as exc:
        db = None
        typer.echo(str(exc), err=True)
    status = {
        "cache_dir": str(settings.cache_dir),
        "data_dir": str(settings.data_dir),
        "max_age_days": settings.max_age_days,
        "schema_version": SCHEMA_VERSION,
        "normalizer_version": NORMALIZER_VERSION,
        "snapshots": snapshots,
        "database": str(db) if db else None,
    }
    if as_json:
        typer.echo(json.dumps(status, indent=2))
        return
    typer.echo(f"cache: {status['cache_dir']}\ndata:  {status['data_dir']}")
    typer.echo(f"versions: schema {SCHEMA_VERSION}, normaliser {NORMALIZER_VERSION}")
    if not snapshots:
        typer.echo("snapshots: none")
    for s in snapshots:
        flag = "fresh" if s["fresh"] else "stale"
        typer.echo(
            f"snapshot {s['name']}: APR {s['snapshot_date']}, {s['companies']:,} companies, "
            f"{s['age_days']} d old ({flag}), sha {s['source_sha256'][:12]}, {s['origin']}"
        )
    typer.echo(f"database: {status['database'] or 'none'}")


def _ensure_db(settings: Settings) -> Path:
    try:
        db = resolve_db(settings)
    except FileNotFoundError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc
    if db is not None:
        return db
    if settings.release_repo:
        typer.echo(
            f"No local database; pulling the prebuilt one from {settings.release_repo}...", err=True
        )
        try:
            with fetch_mod.make_client() as client:
                return release_mod.pull(settings, client)
        except Exception as exc:  # fall through to the instructions below
            typer.echo(f"  pull failed: {exc}", err=True)
    typer.echo(
        "No company database. Run `serbia-company-mcp data pull`, or build one locally with "
        "`serbia-company-mcp data fetch && serbia-company-mcp data build`.",
        err=True,
    )
    raise typer.Exit(1)


@app.command()
def serve(
    transport: Annotated[str, typer.Option(help="stdio or http.")] = "stdio",
    host: Annotated[str, typer.Option(help="HTTP bind address.")] = "127.0.0.1",
    port: Annotated[int, typer.Option(envvar="PORT", help="HTTP port.")] = 8000,
) -> None:
    """Run the MCP server (stdio for desktop clients, http for hosting)."""
    from .server import create_server

    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(name)s %(message)s")
    db = _ensure_db(Settings.from_env())
    print(f"serbia-company-mcp: using {db.name}", file=sys.stderr)
    server = create_server(db)
    if transport == "stdio":
        server.run(transport="stdio", show_banner=False)
    elif transport == "http":
        server.run(transport="http", host=host, port=port, path="/mcp", show_banner=False)
    else:
        raise typer.BadParameter("transport must be stdio or http")


def _search():
    from .db import CompanyDB
    from .search import CompanySearch

    return CompanySearch(CompanyDB(_ensure_db(Settings.from_env())))


def _print(result: dict, as_json: bool) -> None:
    if as_json:
        typer.echo(json.dumps(result, ensure_ascii=False, indent=2))
        return
    typer.echo(result["summary"])
    for i, r in enumerate(result["results"], 1):
        activity = r["main_activity"]
        typer.echo(
            f"{i}. {r['name']['text']}  [{r['registered_address']['municipality']}]"
            + (f"  match={r['match']}" if r.get("match") else "")
        )
        typer.echo(
            f"   MB {r['mb']}  {r['legal_form']}  {r['status_label']}"
            + (f"  osnovan {r['founded']}" if r.get("founded") else "")
            + (f"  {activity['code']} {activity['name']}" if activity else "")
        )
    for caveat in result["caveats"][1:]:
        typer.echo(f"note: {caveat}")


def _fail(exc: Exception) -> None:
    from .search import SearchError

    if isinstance(exc, SearchError):
        typer.echo(f"{exc.code}: {exc.message} {exc.hint}", err=True)
        raise typer.Exit(1) from exc
    raise exc


@app.command()
def lookup(
    query: Annotated[str | None, typer.Argument(help="Company name or MB, any script.")] = None,
    municipality: Annotated[str | None, typer.Option(help="Seat municipality or city.")] = None,
    status: Annotated[list[str] | None, typer.Option(help="active, in_liquidation …")] = None,
    legal_form: Annotated[str | None, typer.Option(help="DOO, AD, OD …")] = None,
    activity: Annotated[str | None, typer.Option(help="KD2025 code or prefix.")] = None,
    limit: Annotated[int, typer.Option(min=1, max=20)] = 10,
    offset: Annotated[int, typer.Option(min=0, max=200)] = 0,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Look up companies directly, without MCP."""
    from .search import LookupFilters

    filters = LookupFilters(
        municipality=municipality,
        status=tuple(status or ()),
        legal_form=legal_form,
        activity=activity,
    )
    try:
        result = _search().lookup(query, filters, limit=limit, offset=offset)
    except Exception as exc:
        _fail(exc)
        return
    _print(result, as_json)


@app.command()
def get(
    mb: Annotated[str, typer.Argument(help="Matični broj, 8 digits.")],
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Show one company by MB, without MCP."""
    try:
        result = _search().get(mb)
    except Exception as exc:
        _fail(exc)
        return
    _print(result, as_json)


if __name__ == "__main__":
    app()
