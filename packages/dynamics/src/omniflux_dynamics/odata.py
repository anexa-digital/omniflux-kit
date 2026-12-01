# Copyright (c) 2026 Anexa Digital. Proprietary and confidential; see LICENSE.
"""Writing OData addresses and bodies for Dynamics 365 F&O, and reading its errors. Pure."""

import json
from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any
from urllib.parse import quote as url_quote

SAFE = "'(),"


def quoted(value: str) -> str:
    """A value inside an OData string literal."""
    return value.replace("'", "''")


def key_of(**parts: str) -> str:
    """The key of a record: `dataAreaId='emp',SalesOrderNumber='PV-1'`."""
    return ",".join(f"{name}='{quoted(value)}'" for name, value in parts.items())


def query_path(
    entity: str,
    *,
    where: str | None = None,
    select: Sequence[str] = (),
    top: int | None = None,
    key: str | None = None,
    expand: str | None = None,
    orderby: str | None = None,
    cross_company: bool = True,
) -> str:
    """`/data/Entity(key)?cross-company=true&$filter=…&$select=…&$top=…` with the filter percent-encoded."""
    parts = ["cross-company=true"] if cross_company else []
    if where:
        parts.append("$filter=" + url_quote(where, safe=SAFE))
    if select:
        parts.append("$select=" + ",".join(select))
    if expand:
        parts.append("$expand=" + url_quote(expand, safe=SAFE))
    if orderby:
        parts.append("$orderby=" + url_quote(orderby, safe=SAFE))
    if top is not None:
        parts.append(f"$top={top}")
    return f"/data/{entity}{f'({key})' if key else ''}" + ("?" + "&".join(parts) if parts else "")


def dumps(value: Any) -> str:
    """JSON text with decimals written as plain numbers (2214.5), exactly as they are: never through a float."""
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, Mapping):
        return "{" + ",".join(f"{json.dumps(str(key))}:{dumps(item)}" for key, item in value.items()) + "}"
    if isinstance(value, list | tuple):
        return "[" + ",".join(dumps(item) for item in value) + "]"
    return json.dumps(value, ensure_ascii=False)


def loads(text: str) -> Any:
    """JSON text with every number with a fraction read as a Decimal."""
    return json.loads(text, parse_float=Decimal)


def error_text(body: str) -> str:
    """The message of an OData error (or of a custom service's), as Dynamics wrote it, on one line."""
    try:
        document = json.loads(body)
    except ValueError:
        return " ".join(body.split())[:1000]
    if not isinstance(document, dict):
        return " ".join(body.split())[:1000]
    error = document.get("error")
    if isinstance(error, dict):
        parts = [str(error.get("message") or "").strip()]
        inner = error.get("innererror")
        if isinstance(inner, dict) and inner.get("message") and inner["message"] not in parts[0]:
            parts.append(str(inner["message"]).strip())
        return " | ".join(part for part in parts if part)[:1000]
    for name in ("Message", "ExceptionMessage", "message"):  # what a custom service writes when it fails
        value = document.get(name)
        if isinstance(value, str) and value.strip():
            return " ".join(value.split())[:1000]
    return " ".join(body.split())[:1000]
