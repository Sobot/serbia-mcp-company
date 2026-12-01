#!/usr/bin/env bash
# Put the newest compatible data release at ../build/companies.sqlite, where the root Dockerfile expects it
# (the same step as .github/workflows/deploy.yml). Needs uv and network; GH_TOKEN avoids GitHub's rate limit.
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
cd "$repo"
export SERBIA_COMPANY_DATA_DIR="$repo/.data"
export SERBIA_COMPANY_RELEASE_REPO="${SERBIA_COMPANY_RELEASE_REPO:-Sobot/serbia-mcp-company}"
uv run serbia-company-mcp data pull
mkdir -p build
cp -L .data/current.sqlite build/companies.sqlite
echo "build/companies.sqlite <- $(basename "$(readlink .data/current.sqlite)")"
