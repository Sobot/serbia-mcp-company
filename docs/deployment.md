# Deployment: GitHub Actions → Cloud Run

```
data.yml (monthly)  fetch ─▶ key ─▶ [release exists? stop] ─▶ build ─▶ pytest -m full ─▶ release data-<key>
                                                                                      │
deploy.yml          data pull ─▶ docker build (DB baked in) ─▶ GHCR + Artifact Registry ─▶ Cloud Run ─▶ smoke test
                    (also on v* tags and manual dispatch)
ci.yml              lint ─▶ tests (fixture DB) ─▶ docker build + smoke test + image secret check
                    gitleaks over the whole history (every push and PR)
```

- **Image tag.** The tag pins both code and data: `<version>-<data sha12>`, e.g.
  `0.1.0-1c1e70a783da`. The revision also carries the label `data-key`.
- **Database.** It is baked into the image at `/data/companies.sqlite` and opened read-only, so
  no volume or bucket is needed.
- **Image.** About 300 MB, of which 64 MB is the database. A running instance uses about
  100 MiB.
- **Cloud Run.** gen2, 512 MiB, 1 CPU with startup boost, 0–4 instances, concurrency 80,
  unauthenticated, port 8080.

## One-time Google Cloud setup

This is the same pattern as serbia-mcp-address. If that project already exists, reuse its
Artifact Registry repository and deployer service account, and only add this repository to the
Workload Identity pool (below).

```bash
PROJECT=my-project
REGION=europe-west3
REPO=mcp
SA=gh-deployer
GH_REPO=Sobot/serbia-mcp-company
PROJECT_NUMBER=$(gcloud projects describe $PROJECT --format='value(projectNumber)')

gcloud services enable run.googleapis.com artifactregistry.googleapis.com \
  iamcredentials.googleapis.com --project $PROJECT
gcloud artifacts repositories create $REPO --repository-format=docker \
  --location=$REGION --project $PROJECT          # skip if it exists
gcloud iam service-accounts create $SA --project $PROJECT   # skip if it exists
for role in roles/run.admin roles/artifactregistry.writer roles/iam.serviceAccountUser; do
  gcloud projects add-iam-policy-binding $PROJECT \
    --member="serviceAccount:$SA@$PROJECT.iam.gserviceaccount.com" --role=$role
done
```

### Workload Identity Federation (no JSON keys)

Only jobs in this repository's `production` environment can get credentials, so pull request
and CI jobs (including fork PRs) cannot. The condition uses numeric IDs, so a renamed or
re-created repository with the same name cannot use it.

```bash
OWNER_ID=$(gh api "repos/$GH_REPO" --jq .owner.id)
REPO_ID=$(gh api "repos/$GH_REPO" --jq .id)
# The OIDC `sub` claim. With GitHub's immutable subjects it carries the IDs:
SUBJECT="repo:${GH_REPO%/*}@$OWNER_ID/${GH_REPO#*/}@$REPO_ID:environment:production"
# Without immutable subjects: SUBJECT="repo:$GH_REPO:environment:production"

# A provider of its own, so the address server's provider condition stays unchanged.
gcloud iam workload-identity-pools providers create-oidc github-company \
  --location=global --workload-identity-pool=github --project $PROJECT \
  --issuer-uri=https://token.actions.githubusercontent.com \
  --attribute-mapping=google.subject=assertion.sub,attribute.repository_id=assertion.repository_id,attribute.environment=assertion.environment \
  --attribute-condition="assertion.repository_id=='$REPO_ID' && assertion.repository_owner_id=='$OWNER_ID' && assertion.environment=='production'"
gcloud iam service-accounts add-iam-policy-binding $SA@$PROJECT.iam.gserviceaccount.com \
  --project $PROJECT --role=roles/iam.workloadIdentityUser \
  --member="principal://iam.googleapis.com/projects/$PROJECT_NUMBER/locations/global/workloadIdentityPools/github/subject/$SUBJECT"
```

## GitHub repository secrets, variables and environment

```bash
gh secret set GCP_PROJECT --body "$PROJECT"
gh secret set GCP_REGION --body "$REGION"
gh secret set GCP_SA --body "$SA@$PROJECT.iam.gserviceaccount.com"
gh secret set GCP_WIF_PROVIDER \
  --body "projects/$PROJECT_NUMBER/locations/global/workloadIdentityPools/github/providers/github-company"
gh variable set AR_REPO --body "$REPO"
gh variable set CLOUD_RUN_SERVICE --body "serbia-company-mcp"   # optional

gh api -X PUT repos/$GH_REPO/environments/production --input - <<'JSON'
{"deployment_branch_policy": {"protected_branches": false, "custom_branch_policies": true}}
JSON
gh api -X POST repos/$GH_REPO/environments/production/deployment-branch-policies -f name=main -f type=branch
gh api -X POST repos/$GH_REPO/environments/production/deployment-branch-policies -f name='v*' -f type=tag
```

## Not leaking anything

This repository and its Actions logs are public. These are the measures that keep identifiers
and credentials out of them:

- **No credentials anywhere.** Authentication to Google Cloud is keyless (WIF). The only token
  used is the job's own `github.token`, and only on the steps that call `gh` or log in to GHCR.
- **GCP identifiers are masked.** The project ID, region, service account and WIF provider are
  secrets only so that GitHub masks them. The project number, which appears in Cloud Run URLs,
  gets an explicit `::add-mask::`. `AR_REPO` stays a variable, because masking a short value
  such as `mcp` would mask it everywhere in the logs.
- **Secrets stay out of shell text.** Workflows pass secrets to shell steps through `env:`
  rather than inlining `${{ secrets.* }}` in scripts. They never `set -x` or print the
  environment.
- **Least privilege.**
  - Each workflow grants only the `permissions:` it needs; the data job gets
    `contents: write` alone.
  - Every checkout uses `persist-credentials: false`, so no token is left in `.git/config`.
  - The `production` environment only accepts `main` and `v*`.
- **The image holds only allowlisted files.** `.dockerignore` is an allowlist: `pyproject.toml`,
  `uv.lock`, `README.md`, `src/` and `build/companies.sqlite`. There is no `.env`, `.git`, raw
  download or cache. The image is built with `provenance: false`, so no build metadata is
  attached. CI checks the built image's environment and file system for secret-like names.
- **No paths or hosts in outputs.** `/health`, `about`, database `meta` and release manifests
  never contain local paths or host names. A seeded snapshot records `origin: local`, not its
  path.
- **No query text in logs.** Only the tool name, latency and result count are logged.
- **Scanning.** gitleaks scans the full git history on every push and PR. `.gitignore` keeps
  `.env*`, keys, `*.pem` (except the public APR intermediate CA), raw downloads and databases
  out of git.

## First run

1. Push to `main`. `ci.yml` should pass.
2. Run **Data** manually (Actions → Data → Run workflow). The first run downloads 58 MB, builds
   and tests the database, publishes `data-<key>` and calls **Deploy**.
3. Run **Data** again. It restores this month's cache, finds that `data-<key>` exists and stops
   within about a minute. This confirms the caching.
4. Code-only changes deploy with a `v*` tag or a manual **Deploy** run. They reuse the newest
   data release.

### When the runner can't download the data

Whether `openapi.apr.gov.rs` accepts connections from GitHub's runners is not yet confirmed (the
RGZ download server used by the address server refuses them). If **Fetch** fails, build where
the download works and publish the release by hand, using the names **Data** uses:

```bash
uv run serbia-company-mcp data fetch && uv run serbia-company-mcp data build
KEY=$(uv run serbia-company-mcp data key)
uv run pytest -m full
mkdir -p dist && cp -L ~/.local/share/serbia-company-mcp/current.sqlite "dist/$KEY.sqlite"
cp "$(ls -d ~/.cache/serbia-company-mcp/raw/*/ | sort | tail -1)manifest.json" "dist/$KEY.manifest.json"
zstd -19 -T0 --rm -q "dist/$KEY.sqlite"
(cd dist && sha256sum "$KEY.sqlite.zst" > "$KEY.sqlite.zst.sha256")
gh release create "data-$KEY" dist/* --title "Company data ($KEY)" --latest=false \
  --notes "APR company register (open data)."
gh workflow run deploy.yml
```

## Operations

- **Rollback.** `gcloud run services update-traffic serbia-company-mcp --to-revisions=<rev>=100`.
  Older images stay in Artifact Registry, and older `data-*` releases stay on GitHub.
- **Data health.** `GET /health` shows the snapshot date and counts. Use `/health`, not
  `/healthz`: Cloud Run reserves paths that end in `z`. `about` reports `stale: true` after
  45 days.
- **Rebuilding with new rules.** Bump `NORMALIZER_VERSION` or `SCHEMA_VERSION`, merge, and run
  **Data**. The key changes, so a new release is built from the cached download.
- **Several instances with batch tasks.** Set `FASTMCP_DOCKET_URL` to a Redis URL (Memorystore)
  with `--set-env-vars`.
- **APR certificate.** If APR changes its certificate chain, the fetch fails with a TLS
  error. Replace `src/serbia_company_mcp/certs/apr-intermediate.pem` with the issuer named by
  the new leaf certificate's AIA URL. Never turn verification off.

## Cloudflare Containers (for na-snazi)

`cloudflare/` deploys the same image as a Cloudflare Container, `serbia-company-production`. It works exactly like
`serbia-address-production` from serbia-mcp-address, on the same na-snazi account next to Konza.

- **No public URL.** `workers_dev` and preview URLs are off. `nasnazi-api-production` reaches the Worker through a
  `COMPANY` service binding, and the Worker forwards only `/mcp` and `/health` to the container.
- **Stateless, JSON responses.** `cloudflare/src/index.ts` sets `FASTMCP_STATELESS_HTTP` and `FASTMCP_JSON_RESPONSE`,
  so each call is one POST with no MCP session. Any instance can answer it, and a restart loses nothing.
- **Batches run inline.** Without a session there are no background tasks. The Worker sets
  `SERBIA_COMPANY_SYNC_BATCH_LIMIT=1000`, so `company_lookup_batch` takes its full 1,000 queries in one call, as the
  address batch does there. A 1,000-query batch takes about 0.5 s and 110 MiB. Elsewhere the inline limit stays at the
  contract's 20.
- **Instance.** `basic` (1/4 vCPU, 1 GiB, 4 GB disk), at most 2 instances, asleep after 30 minutes idle. The
  database is 64 MB and the server uses about 100 MiB.
- **Account.** `wrangler.jsonc` pins na-snazi's `account_id`, the same one serbia-mcp-address uses. It is an
  identifier, not a credential: deploying still needs `wrangler login` to that account.

```bash
cd cloudflare
npm ci
npm run prepare-release   # newest data release -> ../build/companies.sqlite (needs uv)
npx wrangler login        # na-snazi's Cloudflare account
npm run deploy:prod       # builds ../Dockerfile with Docker, pushes it, deploys the Worker
```

To check a change without deploying, run `npx wrangler deploy --env production --dry-run`. It builds the image and
lists the `COMPANY` binding. CI runs the Worker's typecheck on every push and PR.

Deploy this before adding the `COMPANY` binding to the na-snazi API: that deploy fails while the bound Worker
doesn't exist. In the na-snazi API's wrangler config, the binding is
`{ "binding": "COMPANY", "service": "serbia-company-production" }` beside the existing `ADDRESS` one. A new data
release reaches Cloudflare only on the next `prepare-release` + `deploy:prod`; the monthly Data workflow deploys
Cloud Run only.
