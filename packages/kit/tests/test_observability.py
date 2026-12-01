# Copyright (c) 2026 Anexa Digital. Proprietary and confidential; see LICENSE.
"""What each level keeps (ADR-002), overrides by scope that expire, and the budget of a delivery."""

from datetime import UTC, datetime, timedelta

import httpx2
import logfire
import pytest
from omniflux_kit import observability
from omniflux_kit.http import HttpClient
from omniflux_kit.observability import Level, Override, business_event, business_span, call_span, scope
from omniflux_kit.testing import respond, spans

NOW = datetime.now(UTC)


def emit_everything() -> None:
    with business_span("delivery finished", flow="sales_order.create", outcome="delivered"):
        with logfire.span("plumbing"):
            logfire.debug("details")
            logfire.info("chatter")
        with call_span("dynamics", "POST", "/data/Lines(dataAreaId='x')?cross-company=true"):
            pass
        logfire.warn("careful")
    business_event("event received", type="sales_order.create", version=1)


@pytest.mark.parametrize(
    ("level", "kept"),
    [
        (Level.OFF, set()),
        (Level.BUSINESS, {"delivery finished", "event received", "careful"}),
        (Level.CALLS, {"delivery finished", "event received", "careful", "call"}),
        (Level.DEBUG, {"delivery finished", "event received", "careful", "call", "plumbing", "details", "chatter"}),
    ],
)
def test_what_each_level_keeps(level: Level, kept: set[str]) -> None:
    with spans(level) as captured:
        emit_everything()
        assert set(captured.names()) == kept


def test_a_call_span_names_its_target_without_keys_nor_query() -> None:
    with spans(Level.CALLS) as captured:
        with call_span("dynamics", "GET", "/data/SalesOrderLines(dataAreaId='x',Id='1')?$filter=a"):
            pass
        (span,) = captured.all()
    assert dict(span.attributes or {})["target"] == "/data/SalesOrderLines"


def test_an_override_raises_one_scope_until_it_expires() -> None:
    raised = Override.for_hours("connection", "erp-sandbox", Level.CALLS, 1, now=NOW)
    expired = Override(kind="flow", value="old", level=Level.DEBUG, expires_at=NOW - timedelta(seconds=1))
    with spans(Level.BUSINESS) as captured:
        observability.BOOK.replace([raised, expired])
        with call_span("dynamics", "GET", "/data/A"):
            pass
        with scope(connection="erp-sandbox") as level:
            assert level is Level.CALLS
            with call_span("dynamics", "GET", "/data/B"):
                pass
        with scope(flow="old") as level:
            assert level is Level.BUSINESS
        observability.BOOK.replace([])
        targets = [dict(span.attributes or {})["target"] for span in captured.all()]
    assert targets == ["/data/B"]


def test_scopes_nest_and_off_wins() -> None:
    book = observability.LevelBook(Level.BUSINESS, [Override.for_hours("flow", "f", Level.DEBUG, 2, now=NOW)])
    assert book.level_for({"connection": "c", "flow": "f"}) is Level.DEBUG
    assert book.level_for({"connection": "c"}) is Level.BUSINESS
    book.replace(book.overrides, base=Level.OFF)
    assert book.level_for({"flow": "f"}) is Level.OFF


def test_overrides_last_at_most_a_day_and_attributes_are_a_closed_list() -> None:
    with pytest.raises(ValueError, match="24 hours"):
        Override.for_hours("agent", "plant-1", Level.DEBUG, 25, now=NOW)
    with pytest.raises(ValueError, match="business attribute"):
        business_event("event received", customer_name="someone")
    with pytest.raises(ValueError, match="unknown scope"), scope(tenant="acme"):
        pass


@pytest.mark.anyio
@pytest.mark.parametrize(("level", "budget"), [(Level.BUSINESS, 1), (Level.CALLS, 5)])
async def test_the_budget_of_a_delivery_of_four_steps(level: Level, budget: int) -> None:
    """At `business` a whole delivery is at most two spans and no log (here, one); `calls` adds one per call. (The
    httpx2 instrumentation patches the real transports, not `MockTransport`: what it adds at `debug` is the plain
    spans of `test_what_each_level_keeps`.)"""
    with spans(level) as captured:
        transport = httpx2.MockTransport(lambda _: respond(200, json={}))
        async with HttpClient("https://dest.example", destination="dest", transport=transport) as client:
            with business_span("delivery finished", flow="f", outcome="delivered", attempts=1):
                for step in ("resolve", "header", "lines", "verify"):
                    await client.request("GET", f"/{step}")
        assert len(captured) == budget, captured.names()
        if level is Level.BUSINESS:
            assert captured.tiers() == ["business"]


def test_instrument_installs_the_httpx2_instrumentation() -> None:
    from opentelemetry.instrumentation.httpx import HTTPX2ClientInstrumentor

    with spans(Level.BUSINESS):
        observability.instrument(http=True)
    assert HTTPX2ClientInstrumentor().is_instrumented_by_opentelemetry
