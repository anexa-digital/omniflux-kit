# Copyright (c) 2026 Anexa Digital. Proprietary and confidential; see LICENSE.
"""The one way the kit calls another system over HTTP (docs/adr/ADR-001, ADR-005), on httpx2.

- One `HttpClient` per destination, with one connection pool, spaced by the destination's requests per minute.
- It never retries by itself: what to do after a failure is `outcomes.next_step`, decided by whoever owns the
  delivery. A network error says whether the request left (`Reach`).
- Every call is handed to `on_call` as a `Call` (method, path, bodies bounded, status, duration): the caller keeps it
  in its own tables. Headers are never kept; bodies never go to Logfire.
- At the `calls` observability level each call is one span (ADR-002).
"""

import asyncio
import time
from collections.abc import Awaitable, Callable, Mapping
from types import TracebackType
from typing import Self

import httpx2
from pydantic import BaseModel, ConfigDict

from omniflux_kit import observability
from omniflux_kit.outcomes import Outcome, Reach, classify

TIMEOUT_SECONDS = 60.0
MAX_BODY = 8000  # of a body as it is kept with its call; the answer is read whole

# Errors raised before a single byte of the request could reach the destination.
_NOT_SENT: tuple[type[Exception], ...] = (httpx2.ConnectError, httpx2.ConnectTimeout, httpx2.PoolTimeout)


def bounded(text: str | None, limit: int = MAX_BODY) -> str | None:
    return text if text is None or len(text) <= limit else text[:limit] + "…"


def reach_of(error: Exception) -> Reach:
    return Reach.NOT_SENT if isinstance(error, _NOT_SENT) else Reach.NO_ANSWER


class Call(BaseModel):
    """One HTTP call as it happened (or, in a dry run, as it would have happened: `sent` false)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    destination: str  # the name of the client (`dynamics`, `hub`, a connection code), never a host with credentials
    method: str
    path: str
    request_body: str | None = None
    status_code: int | None = None
    response_body: str | None = None
    duration_ms: int = 0
    retry_after: str | None = None
    error: str | None = None  # the class of the network error, when there was no answer
    reach: Reach = Reach.ANSWERED
    sent: bool = True

    @property
    def outcome(self) -> Outcome:
        return classify(self.status_code)


class Answer(BaseModel):
    """What came back: the whole text (what is kept with the call is bounded)."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    status_code: int
    text: str
    headers: Mapping[str, str]
    call: Call

    @property
    def outcome(self) -> Outcome:
        return classify(self.status_code)


class NoResponse(Exception):
    """The call got no HTTP answer. `call.reach` says whether it left."""

    def __init__(self, call: Call) -> None:
        self.call = call
        super().__init__(f"{call.destination} {call.method} {call.path}: {call.error} ({call.reach})")


class HttpClient:
    def __init__(
        self,
        base_url: str,
        *,
        destination: str,
        requests_per_minute: int | None = None,
        timeout: float = TIMEOUT_SECONDS,
        transport: httpx2.AsyncBaseTransport | None = None,
        on_call: Callable[[Call], None] | None = None,
        headers: Mapping[str, str] | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.destination = destination
        self._gap = 60.0 / requests_per_minute if requests_per_minute else 0.0
        self._on_call = on_call
        self._clock = clock
        self._sleep = sleep
        self._last: float | None = None
        self._pace_lock = asyncio.Lock()
        self._http = httpx2.AsyncClient(
            transport=transport, timeout=timeout, headers=dict(headers or {}), follow_redirects=False
        )
        self.calls = 0

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._http.aclose()

    def record(self, call: Call) -> None:
        """Hands a call to the caller's recorder (also for calls a dry run only describes)."""
        if self._on_call is not None:
            self._on_call(call)

    async def _pace(self) -> None:
        if not self._gap:
            return
        async with self._pace_lock:
            if self._last is not None:
                wait = self._last + self._gap - self._clock()
                if wait > 0:
                    await self._sleep(wait)
            self._last = self._clock()

    def _elapsed(self, started: float) -> int:
        return max(0, round((self._clock() - started) * 1000))

    async def request(
        self,
        method: str,
        path: str,
        *,
        body: str | None = None,
        form: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        timeout: float | None = None,
        keep_bodies: bool = True,
        url: str | None = None,
    ) -> Answer:
        """One call. `body` is sent exactly as given (JSON text keeps its decimals); `form` is a form body that is
        never kept (it carries credentials); `keep_bodies` false keeps no body of either side. `url` replaces
        `base_url + path` (a sign-in on another host), and `path` is then only the name the call is kept under."""
        await self._pace()
        kept_request = bounded(body) if keep_bodies and form is None else None
        started = self._clock()
        self.calls += 1
        with observability.call_span(self.destination, method, path) as span:
            try:
                response = await self._http.request(
                    method,
                    url or self.base_url + path,
                    content=body.encode("utf-8") if body is not None else None,
                    data=dict(form) if form is not None else None,
                    headers=dict(headers or {}),
                    timeout=timeout if timeout is not None else httpx2.USE_CLIENT_DEFAULT,
                )
            except httpx2.HTTPError as error:
                call = Call(
                    destination=self.destination, method=method, path=path, request_body=kept_request,
                    duration_ms=self._elapsed(started), error=type(error).__name__, reach=reach_of(error),
                )  # fmt: skip
                span.set_attribute("reach", call.reach.value)
                self.record(call)
                raise NoResponse(call) from error
            text = response.text
            call = Call(
                destination=self.destination, method=method, path=path, request_body=kept_request,
                status_code=response.status_code, response_body=bounded(text) if keep_bodies else None,
                duration_ms=self._elapsed(started), retry_after=response.headers.get("Retry-After"),
            )  # fmt: skip
            span.set_attribute("status_code", response.status_code)
            self.record(call)
            return Answer(status_code=response.status_code, text=text, headers=dict(response.headers), call=call)
