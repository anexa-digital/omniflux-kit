# Copyright (c) 2026 Anexa Digital. Proprietary and confidential; see LICENSE.
"""A Dynamics 365 Finance & Operations in memory, behind an `httpx2.MockTransport`.

It answers the token endpoint of Entra, OData reads of any entity (filters of `eq`/`ne` joined by `and`, with `or`
groups in parentheses; `$select`; `$top`; reads by key; pages with `@odata.nextLink`), OData creations, and custom
services a test registers. It follows a script of faults: a refusal, a throttle, an outage, an answer lost after the
write happened. What a record gets from the server when it is created (a number) comes from `on_create`.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, quote, urlsplit

import httpx2

from omniflux_dynamics.odata import dumps, loads

LOGIN_HOST = "login.microsoftonline.com"
_COMPARISON = re.compile(r"^(\w+) (eq|ne) (?:'((?:[^']|'')*)'|([\w.-]+))$")
_KEYED = re.compile(r"^(\w+)\((.*)\)$")
_KEY_PART = re.compile(r"(\w+)='((?:[^']|'')*)'")
_SAFE = "'(),"
type Row = dict[str, Any]
type Service = Callable[[Any], tuple[int, Any]]


def _split(text: str, word: str) -> list[str]:
    """Split on ` and ` / ` or ` outside quotes and parentheses."""
    parts, depth, quoted, start, index = [], 0, False, 0, 0
    while index < len(text):
        char = text[index]
        if char == "'":
            quoted = not quoted
        elif not quoted and char in "()":
            depth += 1 if char == "(" else -1
        elif not quoted and depth == 0 and text.startswith(f" {word} ", index):
            parts.append(text[start:index])
            start = index = index + len(word) + 2
            continue
        index += 1
    parts.append(text[start:])
    return [part.strip() for part in parts]


def matches(row: Row, where: str) -> bool:
    """Whether a row passes an OData filter the stub reads; anything else fails the test loudly."""
    for term in _split(where, "and"):
        if term.startswith("(") and term.endswith(")"):
            if not any(matches(row, option) for option in _split(term[1:-1], "or")):
                return False
            continue
        found = _COMPARISON.match(term)
        if found is None:
            raise AssertionError(f"a filter the stub does not read: {term}")
        name, operator = found.group(1), found.group(2)
        value = found.group(3).replace("''", "'") if found.group(3) is not None else found.group(4)
        same = str(row.get(name, "")).lower() == str(value).lower()
        if same != (operator == "eq"):
            return False
    return True


@dataclass(slots=True)
class Fault:
    method: str
    entity: str  # an entity set, `token`, or `services/<path>`
    status: int | None = None  # None: no answer at all (the connection breaks after sending)
    message: str = "fault"
    after_write: bool = False  # the write happens and then the answer is lost
    retry_after: str | None = None
    refused_connection: bool = False  # the connection never opens: nothing was sent
    times: int = 1
    skip: int = 0  # matching calls that pass before the fault starts


@dataclass(slots=True)
class DynamicsStub:
    host: str = "unit-test.sandbox.operations.dynamics.com"
    tables: dict[str, list[Row]] = field(default_factory=dict)
    services: dict[str, Service] = field(default_factory=dict)
    on_create: dict[str, Callable[[Row, list[Row]], Row]] = field(default_factory=dict)
    faults: list[Fault] = field(default_factory=list)
    requests: list[tuple[str, str]] = field(default_factory=list)  # (method, entity, `token` or `services/<path>`)
    paths: list[str] = field(default_factory=list)  # every data address asked for, with its query
    bodies: list[Any] = field(default_factory=list)  # every body written
    valid_tokens: set[str] = field(default_factory=set)
    tokens_issued: int = 0
    token_status: int = 200
    page_size: int | None = None  # rows per page of an answer without $top (None: all in one)

    @property
    def resource(self) -> str:
        return f"https://{self.host}"

    # --- what a test sets up ---------------------------------------------------------------------------------------

    def add(self, entity: str, **row: Any) -> Row:
        found = {"@odata.etag": 'W/"1"'} | row
        self.tables.setdefault(entity, []).append(found)
        return found

    def table(self, entity: str) -> list[Row]:
        return self.tables.setdefault(entity, [])

    def service(self, path: str, handler: Service) -> None:
        """A custom service: the handler takes the parsed body and returns (status, answer)."""
        self.services[path.strip("/")] = handler

    def fail(self, method: str, entity: str, **values: Any) -> None:
        self.faults.append(Fault(method, entity, **values))

    def expire_tokens(self) -> None:
        self.valid_tokens.clear()

    def count(self, method: str, entity: str) -> int:
        return self.requests.count((method, entity))

    def transport(self) -> httpx2.MockTransport:
        return httpx2.MockTransport(self.handle)

    # --- handlers --------------------------------------------------------------------------------------------------

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        if request.url.host == LOGIN_HOST or request.url.path.endswith("/oauth2/v2.0/token"):
            return self._token(request)
        assert request.url.host == self.host, f"the client called another host: {request.url.host}"
        split = urlsplit(str(request.url))
        if split.path.startswith("/api/services/"):
            return self._service(request, split.path.removeprefix("/api/services/"))
        entity, key = split.path.removeprefix("/data/"), None
        keyed = _KEYED.match(entity)
        if keyed is not None:
            entity, key = keyed.group(1), keyed.group(2)
        self.requests.append((request.method, entity))
        self.paths.append(f"{split.path}?{split.query}")
        if not self._authorized(request):
            return _json(401, {"error": {"message": "token expired"}})
        query = parse_qs(split.query)
        assert query.get("cross-company") == ["true"], "every call names cross-company=true"
        fault = self._fault(request, request.method, entity)
        if fault is not None and not fault.after_write:
            return self._faulty(request, fault)
        if request.method == "GET" and key is not None:
            response = self._by_key(entity, key, query)
        elif request.method == "GET":
            response = self._read(entity, query, request)
        else:
            response = self._write(entity, loads(request.content.decode() or "{}"))
        return self._faulty(request, fault) if fault is not None else response

    def _authorized(self, request: httpx2.Request) -> bool:
        return request.headers.get("authorization", "").removeprefix("Bearer ") in self.valid_tokens

    def _token(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(("POST", "token"))
        fault = self._fault(request, "POST", "token")
        if fault is not None:
            return self._faulty(request, fault)
        form = parse_qs(request.content.decode())
        assert form["grant_type"] == ["client_credentials"] and form["scope"] == [f"{self.resource}/.default"]
        if self.token_status != 200:
            return _json(self.token_status, {"error": "invalid_client", "error_description": "secret quoted here"})
        self.tokens_issued += 1
        token = f"token-{self.tokens_issued}"
        self.valid_tokens.add(token)
        return _json(200, {"access_token": token, "expires_in": 3599, "token_type": "Bearer"})

    def _service(self, request: httpx2.Request, path: str) -> httpx2.Response:
        name = f"services/{path}"
        self.requests.append(("POST", name))
        if not self._authorized(request):
            return _json(401, {"Message": "token expired"})
        fault = self._fault(request, "POST", name)
        if fault is not None and not fault.after_write:
            return self._faulty(request, fault)
        handler = self.services.get(path)
        assert handler is not None, f"a service the stub does not have: {path}"
        body = loads(request.content.decode() or "null")
        self.bodies.append(body)
        status, answer = handler(body)
        response = httpx2.Response(status, text=dumps(answer), headers={"Content-Type": "application/json"})
        return self._faulty(request, fault) if fault is not None else response

    def _fault(self, request: httpx2.Request, method: str, entity: str) -> Fault | None:
        for fault in self.faults:
            if fault.method == method and fault.entity == entity:
                if fault.skip > 0:
                    fault.skip -= 1
                    return None
                fault.times -= 1
                if fault.times <= 0:
                    self.faults.remove(fault)
                return fault
        return None

    @staticmethod
    def _faulty(request: httpx2.Request, fault: Fault) -> httpx2.Response:
        if fault.refused_connection:
            raise httpx2.ConnectError("connection refused", request=request)
        if fault.status is None:
            raise httpx2.ReadTimeout("no answer", request=request)
        headers = {"Retry-After": fault.retry_after} if fault.retry_after else {}
        return _json(fault.status, {"error": {"code": "", "message": fault.message}}, headers)

    @staticmethod
    def _chosen(row: Row, query: dict[str, list[str]]) -> Row:
        select = (query.get("$select") or [""])[0]
        names = [name for name in select.split(",") if name]
        return {"@odata.etag": row.get("@odata.etag", 'W/"1"')} | {name: row.get(name, "") for name in names or row}

    def _by_key(self, entity: str, key: str, query: dict[str, list[str]]) -> httpx2.Response:
        wanted = {name: value.replace("''", "'") for name, value in _KEY_PART.findall(key)}
        assert wanted, f"a key the stub does not read: {key}"
        for row in self.table(entity):
            if all(str(row.get(name, "")).lower() == value.lower() for name, value in wanted.items()):
                context = f"{self.resource}/data/$metadata#{entity}/$entity"
                return _json(200, {"@odata.context": context} | self._chosen(row, query))
        return _json(404, {"error": {"message": f"No HTTP resource was found for {entity}({key})."}})

    def _read(self, entity: str, query: dict[str, list[str]], request: httpx2.Request) -> httpx2.Response:
        where = (query.get("$filter") or [""])[0]
        rows = [row for row in self.table(entity) if not where or matches(row, where)]
        document: Row = {"@odata.context": f"{self.resource}/data/$metadata#{entity}"}
        prefer = request.headers.get("prefer", "")
        size = int(prefer.split("=", 1)[1]) if prefer.startswith("odata.maxpagesize=") else self.page_size
        if self.page_size is not None:
            size = min(size or self.page_size, self.page_size)
        if "$top" in query or size is None:
            rows = rows[: int((query.get("$top") or ["1000"])[0])]
        else:  # the server cuts the answer and says where it goes on
            start = int((query.get("$skiptoken") or ["0"])[0])
            more = len(rows) > start + size
            rows = rows[start : start + size]
            if more:
                kept = {name: value[0] for name, value in query.items() if name != "$skiptoken"}
                parts = [f"{name}={quote(value, safe=_SAFE)}" for name, value in kept.items()]
                parts.append(f"$skiptoken={start + size}")
                document["@odata.nextLink"] = f"{self.resource}/data/{entity}?" + "&".join(parts)
        return _json(200, document | {"value": [self._chosen(row, query) for row in rows]})

    def _write(self, entity: str, body: Row) -> httpx2.Response:
        self.bodies.append(body)
        table = self.table(entity)
        made = self.on_create.get(entity)
        row = {"@odata.etag": 'W/"1"'} | (made(body, table) if made is not None else body)
        table.append(row)
        return _json(201, {"@odata.context": f"{self.resource}/data/$metadata#{entity}/$entity"} | row)


def _json(status: int, document: Any, headers: dict[str, str] | None = None) -> httpx2.Response:
    return httpx2.Response(
        status, text=dumps(document), headers={"Content-Type": "application/json", **(headers or {})}
    )
