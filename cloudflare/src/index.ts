import { Container, getContainer } from "@cloudflare/containers";

/**
 * serbia-company-mcp over HTTP (the repository's Dockerfile, database baked in). Stateless with JSON responses:
 * callers send one POST per call, no MCP session, so any instance can answer and a restart loses nothing.
 * Background tasks need a session, so company_lookup_batch runs inline here, up to its full 1,000 queries
 * (SERBIA_COMPANY_SYNC_BATCH_LIMIT), as serbia-address-mcp's batch does on Cloudflare.
 */
export class CompanyContainer extends Container {
  defaultPort = 8080;
  sleepAfter = "30m";
  envVars = {
    FASTMCP_STATELESS_HTTP: "true",
    FASTMCP_JSON_RESPONSE: "true",
    SERBIA_COMPANY_SYNC_BATCH_LIMIT: "1000",
  };
}

interface Env {
  COMPANY: DurableObjectNamespace<CompanyContainer>;
}

const PATHS = new Set(["/mcp", "/health"]);

export default {
  // Reached only through service bindings (workers_dev and preview URLs are off), so no rate limit here.
  async fetch(request: Request, env: Env): Promise<Response> {
    const url = new URL(request.url);
    if (!PATHS.has(url.pathname)) return Response.json({ error: "Not found" }, { status: 404 });
    return getContainer(env.COMPANY, "primary").fetch(request);
  },
};
