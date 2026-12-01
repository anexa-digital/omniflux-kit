# Copyright (c) 2026 Anexa Digital. Proprietary and confidential; see LICENSE.
"""The envelope of every event and the registry of what each (type, version) carries (docs/adr/ADR-003).

An event is a business document with the destination's codes already resolved by the system that emits it. The
envelope is the same for every type; the payload is validated by the model registered for its type and version. A
breaking change registers a new version next to the old one; an additive change keeps the version.
"""

import re
from collections.abc import Callable
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, JsonValue, StringConstraints

type Mode = Literal["live", "dry_run", "shadow"]
TYPE_PATTERN = r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$"
Code = Annotated[str, StringConstraints(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_.:-]+$")]


def idempotency_key(aggregate_type: str, aggregate_id: str, revision: int, action: str) -> str:
    """One key per fact: the same fact sent twice is the same event."""
    return f"{aggregate_type}:{aggregate_id}:rev:{revision}:{action}"


class Envelope(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID
    source: Code  # the system that emits it
    tenant: Code
    company: Code | None = None
    type: Annotated[str, StringConstraints(pattern=TYPE_PATTERN, max_length=80)]
    version: int = Field(ge=1)
    aggregate_type: Code
    aggregate_id: Annotated[str, StringConstraints(min_length=1, max_length=80)]
    sequence: int = Field(ge=1)
    idempotency_key: Annotated[str, StringConstraints(min_length=1, max_length=200)]
    occurred_at: AwareDatetime
    mode: Mode = "live"
    traceparent: (
        Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{2}-[0-9a-f]{32}-[0-9a-f]{16}-[0-9a-f]{2}$")] | None
    ) = None
    payload: dict[str, JsonValue]


class UnknownContract(LookupError):
    def __init__(self, type_: str, version: int) -> None:
        self.type = type_
        self.version = version
        super().__init__(f"{type_} v{version}")


class ContractRegistry:
    """(type, version) → the Pydantic model of the payload. Models are closed (`extra="forbid"`) and frozen."""

    def __init__(self) -> None:
        self._models: dict[tuple[str, int], type[BaseModel]] = {}

    def register[M: type[BaseModel]](self, type_: str, version: int) -> Callable[[M], M]:
        if not re.match(TYPE_PATTERN, type_):
            raise ValueError(f"not an event type: {type_!r}")
        if version < 1:
            raise ValueError("versions start at 1")

        def add(model: M) -> M:
            config = model.model_config
            if config.get("extra") != "forbid" or not config.get("frozen"):
                raise TypeError(f"{model.__name__} must be frozen with extra='forbid'")
            if (type_, version) in self._models:
                raise ValueError(f"{type_} v{version} is already registered")
            self._models[(type_, version)] = model
            return model

        return add

    def model(self, type_: str, version: int) -> type[BaseModel]:
        try:
            return self._models[(type_, version)]
        except KeyError:
            raise UnknownContract(type_, version) from None

    def payload(self, envelope: Envelope) -> BaseModel:
        """The payload validated by its model (raises `pydantic.ValidationError` or `UnknownContract`)."""
        return self.model(envelope.type, envelope.version).model_validate(envelope.payload)

    def contracts(self) -> list[tuple[str, int]]:
        return sorted(self._models)

    @staticmethod
    def dump(payload: BaseModel) -> dict[str, Any]:
        """A payload as the envelope carries it: JSON values (decimals as text, dates as ISO)."""
        return payload.model_dump(mode="json")
