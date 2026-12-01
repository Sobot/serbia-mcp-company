# serbia-company-mcp

An MCP server that finds Serbian companies (privredna društva) in the APR register. Names can be
in Cyrillic or Latin, with or without diacritics and legal form, and an 8-digit matični broj (MB)
works too. Answers come from a read-only SQLite copy of APR's open-data file, which is refreshed
monthly, so nothing queries APR at request time. The server runs as a CLI over stdio for desktop
clients and as an HTTP server (FastMCP Streamable HTTP) for hosting.

It is the `company` domain of Serbia MCP. Hubs such as mcp-srbija mount it without a prefix,
because the tool names already carry `company_`.

## Install and run

```bash
uv tool install git+https://github.com/Sobot/serbia-mcp-company
serbia-company-mcp data pull          # newest prebuilt database (about 17 MB download)
serbia-company-mcp lookup "pošta srbije"
serbia-company-mcp serve              # stdio
serbia-company-mcp serve --transport http --port 8000   # http://127.0.0.1:8000/mcp
```

To add it to Claude Code:

```bash
claude mcp add serbia-company -- serbia-company-mcp serve
```

To add it to Claude Desktop (`claude_desktop_config.json`):

```json
{ "mcpServers": { "serbia-company": { "command": "serbia-company-mcp", "args": ["serve"] } } }
```

## What it offers

| | |
| --- | --- |
| `company_lookup` | Name (any script) or MB. Filters: municipality, status, legal form, activity (KD2025 code, prefix or section) and founding dates. With filters only, it lists the matching companies. Results are paginated. |
| `company_get` | One company by MB: name in both scripts, legal form, APR status, founding date, seat municipality and main activity |
| `company_lookup_batch` | Up to 1,000 names or MBs, run as an MCP task with progress (inline on stateless deployments). Results are counted by status (e.g. "which suppliers are in bankruptcy") |
| `about` | Snapshot date, counts by status, and known gaps |
| MCP App | `ui://srbija/company/results.html`: a sortable results table with status badges and a detail panel. It is self-contained (no CDN, empty CSP) |
| Resources | `company://{mb}` and `about://company` |
| Prompt | `company_check`: lookup, then get, then a status report with caveats |
| Completions | `municipality`, `legal_form`, `activity` and `status` |
| HTTP | `/mcp`, plus `/health` (snapshot date, counts; no paths) |

Every result follows the Serbia MCP Contract (spec 2026-07-28). Each one comes as an envelope
(`summary`, `results`, `caveats`, `coverage_gaps`, `page`, `as_of_date`) and carries a
`RegistryCitation`: `register: apr`, `source: apr-opendata@<snapshot date>`, `live: false`.

**Not covered.** APR open data has no PIB, street address, officers or history, and leaves out
entrepreneurs (preduzetnici) and deleted companies. Every answer says so in `coverage_gaps`.
An official APR extract is the authentic record.

## Data

- **Source:** `https://openapi.apr.gov.rs/api/opendata/companies`, one 58 MB JSON document with
  about 134k companies, re-exported daily.
- **Refresh:** monthly. A raw download younger than 30 days is reused, and the database is
  rebuilt only when the content hash, the schema version or the normaliser version changes.
- **Activity names:** the Statistical Office's KD2025 and KD2010 code lists are bundled in
  `src/serbia_company_mcp/data/activity.csv`.
- **Licence:** both sources are published under the Open Data License of Serbia
  ([data.gov.rs](https://data.gov.rs)).

More detail is in [docs/data.md](docs/data.md) (data and caching), [docs/search.md](docs/search.md)
(normalisation and ranking), [docs/mcp.md](docs/mcp.md) (MCP surface) and
[docs/deployment.md](docs/deployment.md) (GitHub Actions and Cloud Run, plus a Cloudflare
Containers deployment for na-snazi).

## Data commands

| Command | Does |
| --- | --- |
| `data fetch [--force]` | Downloads the register, or reuses a snapshot younger than 30 days |
| `data build [--force]` | Builds the SQLite DB, or skips the build when the same key exists (about 15 s) |
| `data pull [--repo]` | Downloads the newest compatible `data-*` release and checks its sha256 |
| `data seed FILE` | Makes a snapshot from a JSON already on disk |
| `data status [--json]` | Shows the snapshots, their age and the database in use |
| `data key` | Prints the database key of the newest snapshot |

| Environment variable | Default |
| --- | --- |
| `SERBIA_COMPANY_DB` | Use exactly this database file |
| `SERBIA_COMPANY_CACHE_DIR` | `~/.cache/serbia-company-mcp` (raw downloads) |
| `SERBIA_COMPANY_DATA_DIR` | `~/.local/share/serbia-company-mcp` (databases) |
| `SERBIA_COMPANY_MAX_AGE` | `30` (days a raw download is reused) |
| `SERBIA_COMPANY_RELEASE_REPO` | `Sobot/serbia-mcp-company`; empty disables pulling |
| `FASTMCP_DOCKET_URL` | Task backend; in-memory unless this is a Redis URL |
| `SERBIA_COMPANY_SYNC_BATCH_LIMIT` | `20`: most batch queries run inline without a task (up to 1,000; Cloudflare sets 1,000) |

## Development

```bash
uv sync
uv run ruff check . && uv run ruff format --check .
uv run pytest                    # unit tests on a fixture DB of about 280 real companies
uv run pytest -m full -s         # after `data build`: counts, accuracy, latency
```

On the full register:
- **Name with town:** the right company is first 99.6% of the time and in the top 5 100% of the time.
- **Full registered name:** first 99.6% of the time.
- **Script:** Cyrillic and Latin queries give the same answer.
- **Latency:** p50 0.6 ms, p95 9 ms.
