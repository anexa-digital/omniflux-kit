#!/bin/sh
# Lint, types and tests of the whole workspace in the uv container (this host has Docker only).
#   scripts/check.sh            # unit tests; the PostgreSQL ones skip
#   OMNIFLUX_TEST_DATABASE_URL=postgresql+asyncpg://postgres:kit_dev@127.0.0.1:54331/omniflux_test scripts/check.sh
set -eu
cd "$(dirname "$0")/.."
docker run --rm --network host -v "$PWD":/src -w /src -v omniflux_kit_dev_venv:/venv \
  -v omnipax_dev_uvcache:/root/.cache/uv -e UV_PROJECT_ENVIRONMENT=/venv \
  -e OMNIFLUX_TEST_DATABASE_URL="${OMNIFLUX_TEST_DATABASE_URL:-}" -e OWNER="$(id -u):$(id -g)" \
  ghcr.io/astral-sh/uv:0.12.22-python3.14-trixie-slim sh -c '
    uv sync --locked --all-groups --all-extras -q &&
    uv run --no-sync ruff format --check . && uv run --no-sync ruff check . && uv run --no-sync mypy &&
    uv run --no-sync pytest -q "$@"; status=$?; chown -R "$OWNER" /src; exit $status' -- "$@"
