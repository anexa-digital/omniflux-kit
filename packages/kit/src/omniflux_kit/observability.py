# Copyright (c) 2026 Anexa Digital. Proprietary and confidential; see LICENSE.
"""Logfire, compact and by levels (docs/adr/ADR-002).

By default a process shows the business, not the plumbing: one span per business fact, and warnings. More detail is
asked for a scope (a connection, a flow, a system, an agent) and for a while, never for the whole service.

- `Level`: off < business < calls < debug.
- `business_span` / `business_event`: the only way to write a business fact; the attributes are a closed list.
- `call_span`: one span per external call, kept from `calls` up (the kit's `HttpClient` opens it).
- Everything else (FastAPI, httpx2 and SQLAlchemy instrumentation, info and debug logs) is kept only at `debug`.
- `LevelSampler` decides each span when it starts, from the level of the scope it runs in (`scope()`), so changing
  a level never reconfigures Logfire. `BOOK` holds the base level and the overrides; the hub refreshes it from its
  table, the agent from its heartbeat.
"""

from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Literal

import logfire
from opentelemetry.context import Context
from opentelemetry.sdk.trace.sampling import Decision, Sampler, SamplingResult
from opentelemetry.trace import Link, SpanKind
from opentelemetry.trace.span import TraceState
from opentelemetry.util.types import Attributes
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

if TYPE_CHECKING:
    from fastapi import FastAPI
    from sqlalchemy.ext.asyncio import AsyncEngine


class Level(StrEnum):
    OFF = "off"
    BUSINESS = "business"
    CALLS = "calls"
    DEBUG = "debug"

    @property
    def rank(self) -> int:
        return _RANK[self]

    def at_least(self, other: Level) -> bool:
        return self.rank >= other.rank


_RANK = {Level.OFF: 0, Level.BUSINESS: 1, Level.CALLS: 2, Level.DEBUG: 3}

TIER = "omniflux.tier"  # the mark the sampler reads: business | call
LEVEL_NUM = "logfire.level_num"
WARN = 13  # Logfire's number for warning; anything at or above it is kept from `business` up
SCRUB_PATTERNS: tuple[str, ...] = ("secret", "token", "password", "api_key", "dsn", "signature", "authorization")
EXCLUDED_URLS = r"/health.*"
MAX_OVERRIDE = timedelta(hours=24)

# What a business span may say: low cardinality, never a body, a name or a personal datum.
BUSINESS_ATTRIBUTES = frozenset(
    {
        "system", "tenant", "company", "type", "version", "aggregate_type", "aggregate_id", "flow", "step",
        "outcome", "status", "external_key", "attempts", "connection", "mode", "agent", "entity", "count",
        "duration_ms", "reason",
    }
)  # fmt: skip

type ScopeKind = Literal["connection", "flow", "system", "agent"]
SCOPE_KINDS: tuple[str, ...] = ("connection", "flow", "system", "agent")


class Override(BaseModel):
    """A level raised (or lowered) for one scope until `expires_at`."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: ScopeKind
    value: str = Field(min_length=1, max_length=200)
    level: Level
    expires_at: AwareDatetime

    @classmethod
    def for_hours(cls, kind: ScopeKind, value: str, level: Level, hours: float, *, now: datetime) -> Override:
        """An override that lasts `hours` (more than 0, at most 24) from `now`."""
        span = timedelta(hours=hours)
        if not timedelta(0) < span <= MAX_OVERRIDE:
            raise ValueError("an override lasts more than 0 and at most 24 hours")
        return cls(kind=kind, value=value, level=level, expires_at=now + span)


def _now() -> datetime:
    return datetime.now(UTC)


class LevelBook:
    """The base level of the process and the overrides in force. An override that expired is ignored."""

    def __init__(self, base: Level = Level.BUSINESS, overrides: Sequence[Override] = ()) -> None:
        self.base = base
        self._overrides = tuple(overrides)

    def replace(self, overrides: Sequence[Override], *, base: Level | None = None) -> None:
        """Swap the overrides (and the base) at once: one assignment, safe for every task reading it."""
        if base is not None:
            self.base = base
        self._overrides = tuple(overrides)

    @property
    def overrides(self) -> tuple[Override, ...]:
        return self._overrides

    def level_for(self, scopes: Mapping[str, str], *, now: datetime | None = None) -> Level:
        """The highest override in force among these scopes (it may also lower a chatty scope below the base), or
        the base level. With the base `off` nothing is emitted, whatever the overrides say."""
        if self.base is Level.OFF:
            return Level.OFF
        moment = now or _now()
        found = [o.level for o in self._overrides if o.expires_at > moment and scopes.get(o.kind) == o.value]
        return max(found, key=_rank) if found else self.base


def _rank(level: Level) -> int:
    return level.rank


BOOK = LevelBook()
_scopes: ContextVar[Mapping[str, str] | None] = ContextVar("omniflux_scopes", default=None)


def current_level() -> Level:
    return BOOK.level_for(_scopes.get() or {})


@contextmanager
def scope(**scopes: str | None) -> Iterator[Level]:
    """Run a block under these scopes (added to the outer ones); yields the level in force for it."""
    merged = {**(_scopes.get() or {}), **{key: value for key, value in scopes.items() if value}}
    unknown = set(merged) - set(SCOPE_KINDS)
    if unknown:
        raise ValueError(f"unknown scope kinds: {sorted(unknown)}")
    token = _scopes.set(merged)
    try:
        yield current_level()
    finally:
        _scopes.reset(token)


def keeps(level: Level, attributes: Mapping[str, Any]) -> bool:
    """Whether a span with these attributes is kept at this level."""
    if level is Level.OFF:
        return False
    tier = attributes.get(TIER)
    if tier == "business":
        return True
    if tier == "call":
        return level.at_least(Level.CALLS)
    level_num = attributes.get(LEVEL_NUM)
    if isinstance(level_num, int) and level_num >= WARN:
        return True
    return level.at_least(Level.DEBUG)


class LevelSampler(Sampler):
    """Keeps or drops each span when it starts, from the level of its scope (ADR-002)."""

    def should_sample(
        self,
        parent_context: Context | None,
        trace_id: int,
        name: str,
        kind: SpanKind | None = None,
        attributes: Attributes = None,
        links: Sequence[Link] | None = None,
        trace_state: TraceState | None = None,
    ) -> SamplingResult:
        decision = Decision.RECORD_AND_SAMPLE if keeps(current_level(), attributes or {}) else Decision.DROP
        return SamplingResult(decision, attributes if decision is Decision.RECORD_AND_SAMPLE else None, trace_state)

    def get_description(self) -> str:
        return "OmnifluxLevelSampler"


def _check(attributes: Mapping[str, Any]) -> None:
    unknown = set(attributes) - BUSINESS_ATTRIBUTES
    if unknown:
        raise ValueError(f"not a business attribute: {sorted(unknown)}")


@contextmanager
def business_span(name: str, **attributes: Any) -> Iterator[logfire.LogfireSpan]:
    """A business fact that takes time (a delivery). `name` is a fixed text, never formatted with data."""
    _check(attributes)
    marked: dict[str, Any] = {TIER: "business", **attributes}
    with logfire.span(name, _span_name=name, **marked) as span:
        yield span


def business_event(name: str, **attributes: Any) -> None:
    """A business fact that is a moment (an event received, a callback delivered)."""
    _check(attributes)
    marked: dict[str, Any] = {TIER: "business", **attributes}
    logfire.info(name, **marked)


def target_of(path: str) -> str:
    """What a call addresses, without its query nor its keys: `/data/SalesOrderLines`."""
    return path.split("?", 1)[0].split("(", 1)[0]


@contextmanager
def call_span(destination: str, method: str, path: str) -> Iterator[logfire.LogfireSpan]:
    marked: dict[str, Any] = {"method": method, "destination": destination, "target": target_of(path), TIER: "call"}
    with logfire.span("call {method} {destination}{target}", _span_name="call", **marked) as span:
        yield span


class ObservabilitySettings(BaseSettings):
    """The level of the process and where its traces go. Without a token nothing leaves the machine."""

    model_config = SettingsConfigDict(env_prefix="OBSERVABILITY_", extra="forbid")

    level: Level = Level.BUSINESS
    environment: str = "dev"
    console: bool = False
    logfire_token: SecretStr | None = Field(default=None, validation_alias="LOGFIRE_TOKEN")


def configure(settings: ObservabilitySettings, *, service_name: str, service_version: str | None = None) -> None:
    """Configure Logfire once per process with the level sampler."""
    BOOK.replace(BOOK.overrides, base=settings.level)
    token = settings.logfire_token.get_secret_value() if settings.logfire_token else None
    logfire.configure(
        service_name=service_name,
        service_version=service_version,
        environment=settings.environment,
        token=token,
        send_to_logfire=token is not None and settings.level is not Level.OFF,
        console=logfire.ConsoleOptions(min_log_level="info", show_project_link=False) if settings.console else False,
        scrubbing=logfire.ScrubbingOptions(extra_patterns=list(SCRUB_PATTERNS)),
        sampling=logfire.SamplingOptions(head=LevelSampler()),
        inspect_arguments=False,
        distributed_tracing=True,
    )


def instrument(*, app: FastAPI | None = None, engine: AsyncEngine | None = None, http: bool = True) -> None:
    """The automatic instrumentation, always installed; the sampler keeps it only at `debug`."""
    if app is not None:
        logfire.instrument_fastapi(app, excluded_urls=EXCLUDED_URLS, capture_headers=False)
    if http:
        logfire.instrument_httpx()
    if engine is not None:
        logfire.instrument_sqlalchemy(engine=engine, enable_commenter=False)
