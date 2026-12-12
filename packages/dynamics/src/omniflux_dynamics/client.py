# Copyright (c) 2026 Anexa Digital. Proprietary and confidential; see LICENSE.
"""Dynamics 365 Finance & Operations with an Entra ID application (client credentials), on the kit's `HttpClient`.

- **Token.** Asked with the application's credentials, kept in the memory of the process per application and
  instance, renewed five minutes before it expires and on the first 401. Never stored, logged nor recorded.
- **Guard.** Before every call the host is checked against the declared environment and the server
  (`guard.instance_problem`).
- **Calls.** Spaced by the connection's requests per minute, each recorded as a `Call` for the caller. Amounts are
  written and read as decimals. A failure raises `DynamicsError` with its `outcome` and `reach`: whoever delivers
  asks `outcomes.next_step` what to do. This client never retries by itself, except to renew a token once.
- **Reads.** `rows` (one page of a filter), `find` (the first match), `one` (by key; None when absent), `every` (all
  pages up to a limit) and `pages` (an iterator over long reads). An answer without its rows is a failure.
- **Writes.** `create` (an OData entity) and `service` (a custom service under `/api/services`, which takes a whole
  document and may take minutes).
"""

import asyncio
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import quote, urlsplit

import httpx2
from omniflux_kit.http import Answer, Call, HttpClient, NoResponse
from omniflux_kit.outcomes import Next, Outcome, Reach, next_step
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from omniflux_dynamics.guard import instance_problem, stub_in_force
from omniflux_dynamics.odata import dumps, error_text, loads, query_path

TIMEOUT_SECONDS = 60.0
SERVICE_TIMEOUT_SECONDS = 180.0  # a custom service posts a whole document before it answers
TOKEN_MARGIN_SECONDS = 300.0
MAX_PAGES = 20
PAGE_SIZE = 1000
LOGIN = "https://login.microsoftonline.com"
TOKEN_PATH = "/oauth2/v2.0/token"  # noqa: S105
DESTINATION = "dynamics"
type Json = dict[str, Any]


class Connection(BaseModel):
    """How a system reaches one Dynamics instance. `app_env` is the server the process runs on, never a setting."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    directory_id: str = Field(min_length=1)  # the Entra tenant
    client_id: str = Field(min_length=1)
    client_secret: SecretStr
    resource_url: str = Field(min_length=1)
    environment: Literal["sandbox", "production"]
    app_env: str
    requests_per_minute: int = Field(default=60, ge=1, le=6000)
    stub_url: str | None = None  # of the process, never of a tenant

    @property
    def resource(self) -> str:
        return self.resource_url.strip().rstrip("/")

    @property
    def host(self) -> str:
        return (urlsplit(self.resource_url).hostname or "").lower()

    @property
    def stub(self) -> bool:
        return stub_in_force(self.resource_url, app_env=self.app_env, stub_url=self.stub_url)

    @property
    def login(self) -> str:
        """Where the application signs in: Entra, or the stand-in itself when that is what the resource is."""
        return (self.stub_url or "").rstrip("/") if self.stub else LOGIN

    @property
    def problem(self) -> str | None:
        return instance_problem(self.host, environment=self.environment, app_env=self.app_env, stub=self.stub)


class DynamicsError(Exception):
    """Dynamics refused, did not answer or must not be called. `code` is stable (a translation key)."""

    def __init__(
        self,
        code: str,
        outcome: Outcome,
        *,
        reach: Reach = Reach.ANSWERED,
        detail: str | None = None,
        call: Call | None = None,
    ) -> None:
        self.code = code
        self.outcome = outcome
        self.reach = reach
        self.detail = detail
        self.call = call
        super().__init__(f"{code}: {detail}" if detail else code)

    def next(self, *, idempotent: bool) -> Next:
        return next_step(self.outcome, self.reach, idempotent=idempotent)


@dataclass(frozen=True, slots=True)
class ServiceAnswer:
    """What a custom service answered (a 2xx, or a refusal written by Dynamics): status, text and, if JSON, parsed."""

    status_code: int
    text: str
    payload: Any
    call: Call

    @property
    def outcome(self) -> Outcome:
        return self.call.outcome


class TokenCache:
    """Tokens of the process, by application and instance."""

    def __init__(self) -> None:
        self._tokens: dict[tuple[str, str, str], tuple[str, float]] = {}

    @staticmethod
    def _key(connection: Connection) -> tuple[str, str, str]:
        return (connection.directory_id, connection.client_id, connection.resource)

    def get(self, connection: Connection, now: float) -> str | None:
        found = self._tokens.get(self._key(connection))
        if found is None or found[1] - TOKEN_MARGIN_SECONDS <= now:
            return None
        return found[0]

    def put(self, connection: Connection, token: str, expires_at: float) -> None:
        self._tokens[self._key(connection)] = (token, expires_at)

    def forget(self, connection: Connection) -> None:
        self._tokens.pop(self._key(connection), None)

    def clear(self) -> None:
        self._tokens.clear()


SHARED_TOKENS = TokenCache()
_CODES = {
    Outcome.TRANSIENT: "erp_unavailable",
    Outcome.THROTTLED: "erp_throttled",
    Outcome.PERMISSION: "erp_forbidden",
    Outcome.BUSINESS: "erp_rejected",
    Outcome.TOKEN: "erp_unauthorized",
}


def _rows(document: Json | None) -> list[Json]:
    """The rows of a read. An answer without its list of rows is a failure: read as empty, a caller that compares
    what it has with what Dynamics has would take every record for gone."""
    found = (document or {}).get("value")
    if not isinstance(found, list):
        raise DynamicsError("erp_answer_not_rows", Outcome.TRANSIENT)
    return [row for row in found if isinstance(row, dict)]


class DynamicsClient:
    def __init__(
        self,
        connection: Connection,
        *,
        transport: httpx2.AsyncBaseTransport | None = None,
        on_call: Callable[[Call], None] | None = None,
        tokens: TokenCache | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
        timeout: float = TIMEOUT_SECONDS,
    ) -> None:
        self.connection = connection
        self._tokens = tokens if tokens is not None else SHARED_TOKENS
        self._clock = clock
        self._http = HttpClient(
            connection.resource, destination=DESTINATION, requests_per_minute=connection.requests_per_minute,
            timeout=timeout, transport=transport, on_call=on_call, clock=clock, sleep=sleep,
        )  # fmt: skip

    async def aclose(self) -> None:
        await self._http.aclose()

    async def __aenter__(self) -> DynamicsClient:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()

    @property
    def calls(self) -> int:
        return self._http.calls

    def _guard(self) -> None:
        problem = self.connection.problem
        if problem is not None:
            raise DynamicsError(problem, Outcome.PERMISSION, reach=Reach.NOT_SENT, detail=self.connection.host)

    async def token(self, *, renew: bool = False) -> str:
        self._guard()
        connection = self.connection
        if renew:
            self._tokens.forget(connection)
        cached = self._tokens.get(connection, self._clock())
        if cached is not None:
            return cached
        try:
            answer = await self._http.request(
                "POST", "token", url=f"{connection.login}/{quote(connection.directory_id, safe='.-')}{TOKEN_PATH}",
                form={
                    "grant_type": "client_credentials", "client_id": connection.client_id,
                    "client_secret": connection.client_secret.get_secret_value(),
                    "scope": f"{connection.resource}/.default",
                },
                keep_bodies=False,
            )  # fmt: skip
        except NoResponse as error:
            # The token request changes nothing in Dynamics: whatever happened, nothing was sent.
            raise DynamicsError(
                "erp_token_unreachable", Outcome.TRANSIENT, reach=Reach.NOT_SENT, detail=error.call.error,
                call=error.call,
            ) from error  # fmt: skip
        status = answer.status_code
        if status >= 500 or status == 429:
            raise DynamicsError(
                "erp_token_unavailable", Outcome.TRANSIENT, reach=Reach.NOT_SENT, detail=str(status), call=answer.call
            )
        if status != 200:
            # The provider's error code (invalid_client…), never its description: it may quote what was sent.
            try:
                reason = str(loads(answer.text).get("error") or status)
            except ValueError, AttributeError:
                reason = str(status)
            raise DynamicsError("erp_token_refused", Outcome.PERMISSION, reach=Reach.NOT_SENT, detail=reason,
                                call=answer.call)  # fmt: skip
        body = loads(answer.text)
        token = str(body["access_token"])
        self._tokens.put(connection, token, self._clock() + float(body.get("expires_in") or 3600))
        return token

    async def _send(
        self, method: str, path: str, body: str | None, *, timeout: float | None = None, prefer: str | None = None
    ) -> Answer:
        """One call, with the token renewed and the call repeated once on a 401 (a 401 means it was not taken)."""
        self._guard()
        token = await self.token()
        for second_try in (False, True):
            headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
            if body is not None:
                headers["Content-Type"] = "application/json; charset=utf-8"
            if prefer:
                headers["Prefer"] = prefer
            try:
                answer = await self._http.request(method, path, body=body, headers=headers, timeout=timeout)
            except NoResponse as error:
                raise DynamicsError(
                    "erp_unreachable", Outcome.TRANSIENT, reach=error.call.reach, detail=error.call.error,
                    call=error.call,
                ) from error  # fmt: skip
            if answer.outcome is Outcome.TOKEN and not second_try:
                token = await self.token(renew=True)
                continue
            return answer
        raise AssertionError("unreachable")  # pragma: no cover

    @staticmethod
    def _refusal(answer: Answer) -> DynamicsError:
        outcome = answer.outcome
        detail = error_text(answer.text or "") or str(answer.status_code)
        # A second 401 with a fresh token: the call was not taken; later, not now.
        reach = Reach.NOT_SENT if outcome in (Outcome.TOKEN, Outcome.THROTTLED) else Reach.ANSWERED
        return DynamicsError(_CODES[outcome], outcome, reach=reach, detail=detail, call=answer.call)

    async def _json(
        self, method: str, path: str, body: str | None = None, *, absent: bool = False, prefer: str | None = None
    ) -> Json | None:
        """`absent`: a 404 is an answer (None: Dynamics has no such record), not a refusal."""
        answer = await self._send(method, path, body, prefer=prefer)
        if absent and answer.status_code == 404:
            return None
        if answer.outcome is not Outcome.OK:
            raise self._refusal(answer)
        if not answer.text.strip():
            return {}
        try:
            document = loads(answer.text)
        except ValueError as error:
            raise DynamicsError("erp_answer_not_json", Outcome.TRANSIENT, call=answer.call) from error
        if not isinstance(document, dict):
            raise DynamicsError("erp_answer_not_json", Outcome.TRANSIENT, call=answer.call)
        return document

    async def rows(self, entity: str, *, where: str, select: Sequence[str] = (), top: int = 50) -> list[Json]:
        """The rows that match a filter: one page (a selective read)."""
        return _rows(await self._json("GET", query_path(entity, where=where, select=select, top=top)))

    async def find(self, entity: str, *, where: str, select: Sequence[str] = ()) -> Json | None:
        """The first row that matches a filter, or None: the search before every write."""
        found = await self.rows(entity, where=where, select=select, top=1)
        return found[0] if found else None

    async def one(self, entity: str, *, key: str, select: Sequence[str] = ()) -> Json | None:
        """A record by its key; None when Dynamics answers that it does not exist."""
        return await self._json("GET", query_path(entity, key=key, select=select), absent=True)

    def _next(self, document: Json | None) -> str | None:
        """The address of the next page, only when it is one of this instance's own data addresses."""
        link = (document or {}).get("@odata.nextLink")
        resource = self.connection.resource
        if not isinstance(link, str) or not link.startswith(resource + "/data/"):
            return None
        return link.removeprefix(resource)

    async def pages(
        self,
        entity: str,
        *,
        where: str | None = None,
        select: Sequence[str] = (),
        expand: str | None = None,
        orderby: str | None = None,
        top: int | None = None,
        page_size: int = PAGE_SIZE,
    ) -> AsyncIterator[list[Json]]:
        """The rows of a long read, a page at a time, following `@odata.nextLink`. With `top`, only that many rows
        (a sample of a read that needs `expand` or `orderby`)."""
        path: str | None = query_path(entity, where=where, select=select, expand=expand, orderby=orderby, top=top)
        while path is not None:
            document = await self._json("GET", path, prefer=f"odata.maxpagesize={page_size}")
            yield _rows(document)
            path = self._next(document)

    async def every(
        self, entity: str, *, where: str, select: Sequence[str] = (), max_pages: int = MAX_PAGES
    ) -> tuple[list[Json], bool]:
        """Every row of a filter, up to `max_pages` pages. Returns the rows and whether more pages were left."""
        found: list[Json] = []
        path: str | None = query_path(entity, where=where, select=select)
        for _ in range(max_pages):
            if path is None:
                return found, False
            document = await self._json("GET", path)
            found.extend(_rows(document))
            path = self._next(document)
        return found, path is not None

    async def create(self, entity: str, body: Mapping[str, Any]) -> Json:
        """Creates a record. Not idempotent: a failure without an answer is `unconfirmed` (search before resending)."""
        created = await self._json("POST", query_path(entity), dumps(body))
        assert created is not None  # only a read by key takes a 404 for an answer
        return created

    async def service(self, path: str, body: str | Mapping[str, Any], *, timeout: float = SERVICE_TIMEOUT_SECONDS
                      ) -> ServiceAnswer:  # fmt: skip
        """Posts a document to a custom service (`/api/services/<path>`). A 2xx or a refusal written by Dynamics comes
        back as an answer; no answer, 401, 403, 408, 429 and 5xx raise `DynamicsError` (its `reach` and `outcome` say
        whether sending it again is safe)."""
        text = body if isinstance(body, str) else dumps(body)
        answer = await self._send("POST", f"/api/services/{path.lstrip('/')}", text, timeout=timeout)
        if answer.outcome not in (Outcome.OK, Outcome.BUSINESS):
            raise self._refusal(answer)
        try:
            payload = loads(answer.text) if answer.text.strip() else None
        except ValueError:
            payload = None
        return ServiceAnswer(status_code=answer.status_code, text=answer.text, payload=payload, call=answer.call)
