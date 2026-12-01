# Copyright (c) 2026 Anexa Digital. Proprietary and confidential; see LICENSE.
"""The envelope is closed, a payload is validated by the model of its (type, version), and a golden envelope keeps
its exact shape."""

import json
from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import UUID

import pytest
from omniflux_kit.contracts import ContractRegistry, Envelope, UnknownContract, idempotency_key
from pydantic import BaseModel, ConfigDict, ValidationError

registry = ContractRegistry()


@registry.register("sales_order.create", 1)
class OrderV1(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    customer: str
    delivery_date: date
    amount: Decimal


@registry.register("sales_order.create", 2)
class OrderV2(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    customer: str
    delivery_date: date
    amount: Decimal
    currency: str


def envelope(**changes: object) -> Envelope:
    values: dict[str, object] = {
        "id": UUID("0193a5f0-0000-7000-8000-000000000001"), "source": "edge-a", "tenant": "acme", "company": "c01",
        "type": "sales_order.create", "version": 1, "aggregate_type": "sales_order",
        "aggregate_id": "0193a5f0-0000-7000-8000-0000000000aa", "sequence": 1,
        "idempotency_key": idempotency_key("sales_order", "0193a5f0-0000-7000-8000-0000000000aa", 3, "create"),
        "occurred_at": datetime(2026, 12, 1, 15, 0, tzinfo=UTC),
        "payload": registry.dump(OrderV1(customer="C-1", delivery_date=date(2026, 12, 9), amount=Decimal("2214.50"))),
    }  # fmt: skip
    return Envelope.model_validate(values | changes)


GOLDEN = {
    "id": "0193a5f0-0000-7000-8000-000000000001", "source": "edge-a", "tenant": "acme", "company": "c01",
    "type": "sales_order.create", "version": 1, "aggregate_type": "sales_order",
    "aggregate_id": "0193a5f0-0000-7000-8000-0000000000aa", "sequence": 1,
    "idempotency_key": "sales_order:0193a5f0-0000-7000-8000-0000000000aa:rev:3:create",
    "occurred_at": "2026-12-01T15:00:00Z", "mode": "live", "traceparent": None,
    "payload": {"customer": "C-1", "delivery_date": "2026-12-09", "amount": "2214.50"},
}  # fmt: skip


def test_the_golden_envelope() -> None:
    assert json.loads(envelope().model_dump_json()) == GOLDEN
    assert Envelope.model_validate_json(json.dumps(GOLDEN)) == envelope()


def test_the_payload_is_validated_by_its_version() -> None:
    assert registry.payload(envelope()) == OrderV1(customer="C-1", delivery_date=date(2026, 12, 9),
                                                   amount=Decimal("2214.50"))  # fmt: skip
    with pytest.raises(ValidationError):
        registry.payload(envelope(version=2))  # v2 needs the currency
    with pytest.raises(UnknownContract):
        registry.payload(envelope(version=3))
    with pytest.raises(ValidationError):
        registry.payload(envelope(payload={**GOLDEN["payload"], "extra": 1}))  # type: ignore[dict-item]


def test_the_envelope_is_closed() -> None:
    for broken in [{"unknown": 1}, {"type": "Sales Order"}, {"version": 0}, {"sequence": 0}, {"mode": "maybe"},
                   {"occurred_at": datetime(2026, 12, 1, 15, 0)}, {"traceparent": "not-a-traceparent"}]:  # fmt: skip
        with pytest.raises(ValidationError):
            envelope(**broken)


def test_the_registry_takes_only_closed_frozen_models() -> None:
    class Open(BaseModel):
        name: str

    with pytest.raises(TypeError):
        registry.register("thing.made", 1)(Open)
    with pytest.raises(ValueError, match="already registered"):
        registry.register("sales_order.create", 1)(OrderV1)
    with pytest.raises(ValueError, match="not an event type"):
        registry.register("NoDots", 1)
    assert registry.contracts() == [("sales_order.create", 1), ("sales_order.create", 2)]
