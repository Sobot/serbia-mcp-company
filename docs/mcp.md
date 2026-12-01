# MCP surface

The server is built on FastMCP 4.2 with `fastmcp-tasks` and follows the company domain of the
Serbia MCP Contract (spec 2026-07-28).

- **Annotations.** Every tool is read-only: `readOnlyHint` and `idempotentHint` are set, and
  `openWorldHint` is false because the data is a local snapshot.
- **`_meta`.** Every tool carries `rs.mcpsrbija/domain: company`, `tier: free`,
  `status: live` and `p95Ms`.
- **Results.** A tool returns `structuredContent` that matches its `outputSchema`
  (`schemas.py`), plus a one-line text summary.

## Tools

### `company_lookup`

| Argument | |
| --- | --- |
| `query` | Name as the user wrote it (any script, legal form optional) or an MB |
| `municipality` | Seat municipality or city (any script) or its APR code. `Beograd` and `Niš` cover all their municipalities |
| `status` | List of `active`, `in_liquidation`, `in_bankruptcy`, `deleted`, `other` |
| `legal_form` | `DOO`, `AD`, `OAD`, `ZAD`, `OD`, `KD`, `JP`, `DP`, `ZADRUGA`, `OGRANAK`, `PREDSTAVNIŠTVO` … |
| `activity` | KD2025 code or prefix (`62`, `6210`) or section letter (`J`) |
| `founded_from`, `founded_to` | `YYYY-MM-DD` |
| `limit`, `offset` | `limit` is 1–20 (default 10); `offset` is 0–200 |

Give a query, at least one filter, or both. With filters only, the tool lists the matching
companies, active first, then newest first.

It returns the envelope `{summary, results[], caveats[], coverage_gaps[], page, as_of_date}`.
Each result is the contract's `company_get` item, with these additions:

- `legal_form_label`
- `municipality_code`
- `main_activity.classification` (KD2025/KD2010)
- `match` (`exact`, `all_words`, `partial`, `filter`)

APR open data doesn't carry `pib`, `short_name`, `registered_address.address_id` or
`location`, so they are always null. `name` follows the query's script: a Cyrillic query
returns a Cyrillic name if the company registered one, and `text_latin` is always filled.

### `company_get`

| Argument | |
| --- | --- |
| `mb` | 8 digits (schema pattern) |
| `include` | `officers`, `activities`, `history` |

APR open data has none of the `include` sections, so asking for them adds a caveat. They are
not listed in `redacted`, because nothing is being withheld. An unknown MB returns `not_found`,
with a hint that the company may be deleted, an entrepreneur or newer than the snapshot. If the
MB's check digit is wrong, the hint says that too.

### `company_lookup_batch`

Takes `queries` (1–1,000 names or MBs) and an optional `municipality`. It returns
`{summary, items[{index, query, result|null, candidates, caveats}], matched, unmatched,
by_status, caveats, coverage_gaps, as_of_date}`.

- **Task.** The tool is declared with `task=True`. FastMCP runs it as a background task with
  progress notifications whenever the client supports MCP tasks.
- **Clients without tasks.** The batch runs inline, at most 20 queries; above that it returns
  `invalid_argument`. `SERBIA_COMPANY_SYNC_BATCH_LIMIT` raises the limit (up to 1,000) for
  stateless deployments, which have no session to hold a task. The Cloudflare Container sets
  it to 1,000.
- **Task backend.** In memory, unless `FASTMCP_DOCKET_URL` points at Redis. Set Redis before
  running more than one instance.

### `about`

Returns the profile, the contract version, and the `company` domain:

- Source `apr-opendata`, mode `indexed`.
- `record_date`, which is the APR snapshot date.
- `stale`, true after 45 days.
- Counts by status, and the gaps.

## Tool errors

Tool errors come back with `isError: true`, and `structuredContent.error = {code, message, hint}`
follows the contract's error table:

| Code | When |
| --- | --- |
| `invalid_argument` | Unknown municipality, status or legal form; a bad activity code or date; an MB that isn't 8 digits; no query and no filter; a batch above 20 queries without tasks |
| `not_found` | `company_get` with an MB that is not in the register |

## Results view (MCP App)

`ui://srbija/company/results.html` is served as `text/html;profile=mcp-app`. All three company
tools link to it through `_meta.ui = {resourceUri, visibility: ["model", "app"]}`.

- **Self-contained.** No scripts, styles or fonts load from elsewhere, and the CSP's
  `resourceDomains` and `connectDomains` are both empty.
- **Bridge.** It uses JSON-RPC over `postMessage`, as in serbia-address-mcp's map: `ui/initialize`,
  `ui/notifications/tool-result`, `host-context-changed` (theme), `size-changed`.
- **Table.** Columns are name (both scripts), MB, status badge, seat and founding date, and each
  one can be sorted.
- **Detail panel.** Clicking a row opens it. **Koristi ovaj subjekt** sends a `ui/message`,
  and **Osveži iz registra** calls `company_get` through the host.
- **Batch view.** Batch results show a stacked status bar with a legend, and lists the queries
  with no match.
- **Fallback.** Clients without MCP Apps still get the text summary and `structuredContent`.

## Resources, prompt, completions

- `company://{mb}`: the `company_get` envelope as JSON.
- `about://company`: freshness and coverage as JSON.
- Prompt `company_check(mb_or_name, municipality?)`: lookup or get, then disambiguate, report the
  status, and state the gaps.
- Completions for `municipality` (largest first), `legal_form`, `activity` (code or name prefix)
  and `status`.

## Logging

Query text can be confidential (a lawyer's client), so it is never logged. Each call logs only
`tool=<name> results=<n> ms=<latency>`, or `error=<code>`.

## Mounting in a hub

```python
from fastmcp import FastMCP
from fastmcp_tasks import TasksExtension
from serbia_company_mcp.server import create_server

hub = FastMCP("mcp-srbija")
hub.add_extension(TasksExtension())  # required for company_lookup_batch
hub.mount(create_server())  # no prefix: names already carry company_
# or, for the hosted server: hub.mount(create_proxy("https://<service>/mcp"))
```
