# omniflux-kit — rules for working in this repo

- **What this is**: Anexa Digital's integration kit (public repo, proprietary license), one uv workspace and one tag `vX.Y.Z` for every
  distribution: `omniflux-kit` (`packages/kit`), `omniflux-dynamics` (`packages/dynamics`); the hub engine `omniflux`
  and the agent `omniflux-agent` arrive in 0.2. `docs/DISENO.md` is the design; `docs/adr` the decisions (accepted
  ADRs are superseded, never edited).
- **Generic only**: no customer, product or customer entity names in `packages/*/src` (`tests/test_boundary.py`
  fails on them). What belongs to one customer lives in its `omniflux-<customer>` repo; what belongs to a product,
  in the product. A second customer is what promotes more code here.
- **Stack** (ADR-001): Python 3.14 only, uv for everything, FastAPI, **httpx2** as the only HTTP client (never
  `httpx`, `requests`, `aiohttp`; tests with `httpx2.MockTransport` and the kit's stubs, never `respx` or
  `pytest-httpx`), Pydantic v2 with `extra="forbid"` on everything that crosses a border, SQLAlchemy async, pgmq,
  Logfire. Every external call goes through `omniflux_kit.http.HttpClient`.
- **Observability** (ADR-002): business facts only through `observability.business_span`/`business_event` with the
  closed attribute list; calls through `call_span` (the `HttpClient` does it); never bodies, headers, secrets or
  personal data; a loop that finds no work emits nothing. The budget tests in `test_observability.py` must hold.
- **Delivery rules** (ADR-005): a call that is not idempotent and may have arrived is never retried blindly
  (`outcomes.next_step`); the client never retries by itself.
- **Header**: every `.py` starts with `# Copyright (c) 2026 Anexa Digital. Proprietary and confidential; see LICENSE.`
- **Comments** say why, in English, terse; code and names in English; docs and ADRs in Spanish.
- **Checks**: `scripts/check.sh` (format, lint, mypy strict, tests in the uv container; this host has Docker only).
  The PostgreSQL tests need a disposable database: `docker start omniflux-kit-devtest-postgres` (pgmq 1.10 on
  127.0.0.1:54331) and `OMNIFLUX_TEST_DATABASE_URL=postgresql+asyncpg://postgres:kit_dev@127.0.0.1:54331/omniflux_test`.
  Never point them at a live database: they drop the schema `kit_test`.
- **Publishing**: bump `version` in every `packages/*/pyproject.toml` (and the pins between them) and in each
  `__init__.py`, write `CHANGELOG.md` (what changed for a consumer), update `docs/ADOPCION.md` when adoption steps
  change, `uv lock`, commit, `git tag vX.Y.Z && git push origin master --tags`. Consumers move with their
  `scripts/use-kit.sh vX.Y.Z` (copy of `scripts/use-kit.sh`).
