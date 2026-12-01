# serbia-company-mcp, HTTP transport, with the company database baked in.
#
# The database is not built here: CI pulls the newest `data-*` release into
# build/companies.sqlite first (see .github/workflows/deploy.yml), so the image tag pins
# both the code version and the data. .dockerignore is an allowlist: nothing else from the
# working tree (no .env, .git, raw downloads or caches) can reach the image.
#
#   uv run serbia-company-mcp data pull && mkdir -p build \
#     && cp -L ~/.local/share/serbia-company-mcp/current.sqlite build/companies.sqlite
#   docker build -t serbia-company-mcp .
#   docker run -p 8080:8080 serbia-company-mcp

FROM python:3.14-slim-bookworm AS build
COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev --no-install-project
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev --no-editable

FROM python:3.14-slim-bookworm
RUN useradd --system --uid 10001 --home-dir /app app
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
COPY build/companies.sqlite /data/companies.sqlite
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    SERBIA_COMPANY_DB=/data/companies.sqlite \
    SERBIA_COMPANY_RELEASE_REPO= \
    PORT=8080
USER app
EXPOSE 8080
CMD ["serbia-company-mcp", "serve", "--transport", "http", "--host", "0.0.0.0"]
