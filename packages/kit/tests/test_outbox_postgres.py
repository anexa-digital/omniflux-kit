# Copyright (c) 2026 Anexa Digital. Proprietary and confidential; see LICENSE.
"""The outbox on a real PostgreSQL: FIFO per aggregate, concurrent claims, a lock that expires, what failures and
people do, and the relay to a fake hub that checks the signature. Needs OMNIFLUX_TEST_DATABASE_URL (a disposable
database: the schema `kit_test` is dropped)."""

import asyncio
import json
import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid7

import httpx2
import pytest
from omniflux_kit import pgmq, webhooks
from omniflux_kit.http import HttpClient
from omniflux_kit.observability import Level
from omniflux_kit.outbox.relay import HubSender, Relay
from omniflux_kit.outbox.rules import Status
from omniflux_kit.outbox.store import DuplicateEvent, LockLost, NotAllowed, OutboxMixin, OutboxStore, outbox_table_args
from omniflux_kit.outcomes import Next
from omniflux_kit.testing import RecordingTransport, respond, spans
from sqlalchemy import Uuid, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

URL = os.environ.get("OMNIFLUX_TEST_DATABASE_URL")
pytestmark = [
    pytest.mark.anyio,
    pytest.mark.postgres,
    pytest.mark.skipif(URL is None, reason="OMNIFLUX_TEST_DATABASE_URL is not set"),
]
TENANT = UUID("0193a5f0-0000-7000-8000-00000000000a")
NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
SECRET = webhooks.new_secret()


class Base(DeclarativeBase):
    pass


class Event(OutboxMixin, Base):
    __tablename__ = "outbox_event"
    __table_args__ = (*outbox_table_args("outbox_event", partition=("tenant_id",)), {"schema": "kit_test"})

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid7)
    tenant_id: Mapped[UUID] = mapped_column(Uuid)


STORE = OutboxStore(Event, partition=("tenant_id",))


@pytest.fixture
async def engine() -> AsyncIterator[AsyncEngine]:
    assert URL is not None
    engine = create_async_engine(URL)
    async with engine.begin() as connection:
        await connection.execute(text("DROP SCHEMA IF EXISTS kit_test CASCADE"))
        await connection.execute(text("CREATE SCHEMA kit_test"))
        await connection.execute(text("CREATE EXTENSION IF NOT EXISTS pgmq"))
        await connection.run_sync(Base.metadata.create_all)
    yield engine
    await engine.dispose()


@pytest.fixture
def sessions(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


async def enqueue(sessions: async_sessionmaker[AsyncSession], aggregate: str, revision: int, **changes: object) -> UUID:
    async with sessions() as session, session.begin():
        row = await STORE.enqueue(
            session, destination="hub", type="sales_order.create", version=1, aggregate_type="sales_order",
            aggregate_id=aggregate, idempotency_key=f"sales_order:{aggregate}:rev:{revision}:create",
            payload={"revision": revision, "amount": "10.50"}, partition={"tenant_id": TENANT}, now=NOW,
            **changes,  # type: ignore[arg-type]
        )  # fmt: skip
        return row.id


async def claim(sessions: async_sessionmaker[AsyncSession], now: datetime = NOW):  # type: ignore[no-untyped-def]
    async with sessions() as session, session.begin():
        return await STORE.claim(session, now=now)


async def status_of(sessions: async_sessionmaker[AsyncSession], event_id: UUID) -> str:
    async with sessions() as session:
        row = await session.get(Event, event_id)
        assert row is not None
        return row.status


async def test_the_same_fact_twice_is_one_event_and_sequences_grow(sessions: async_sessionmaker[AsyncSession]) -> None:
    first = await enqueue(sessions, "a", 1)
    await enqueue(sessions, "a", 2)
    with pytest.raises(DuplicateEvent) as duplicate:
        await enqueue(sessions, "a", 1)
    assert duplicate.value.existing_id == first
    async with sessions() as session:
        rows = (await session.execute(text("SELECT sequence FROM kit_test.outbox_event ORDER BY sequence"))).all()
    assert [row.sequence for row in rows] == [1, 2]


async def test_fifo_per_aggregate(sessions: async_sessionmaker[AsyncSession]) -> None:
    a1, a2 = await enqueue(sessions, "a", 1), await enqueue(sessions, "a", 2)
    b1 = await enqueue(sessions, "b", 1)
    first = await claim(sessions)
    second = await claim(sessions)
    assert first is not None and second is not None
    assert {first.id, second.id} == {a1, b1}  # a2 waits behind a1
    assert await claim(sessions) is None
    async with sessions() as session, session.begin():
        await STORE.complete(session, first if first.id == a1 else second, now=NOW)
    third = await claim(sessions)
    assert third is not None and third.id == a2


async def test_concurrent_claims_never_take_the_same_aggregate(sessions: async_sessionmaker[AsyncSession]) -> None:
    for aggregate in ("a", "b", "c"):
        for revision in (1, 2):
            await enqueue(sessions, aggregate, revision)
    taken = await asyncio.gather(*(claim(sessions) for _ in range(6)))
    found = [item for item in taken if item is not None]
    assert sorted(item.aggregate_id for item in found) == ["a", "b", "c"]
    assert all(item.sequence == 1 for item in found)


async def test_a_lock_that_expired_is_taken_again(sessions: async_sessionmaker[AsyncSession]) -> None:
    await enqueue(sessions, "a", 1)
    first = await claim(sessions)
    assert first is not None and await claim(sessions, NOW + timedelta(minutes=4)) is None
    again = await claim(sessions, NOW + timedelta(minutes=6))
    assert again is not None and again.id == first.id and again.attempt == 2
    async with sessions() as session, session.begin():
        with pytest.raises(LockLost):
            await STORE.complete(session, first)


async def test_failures_and_what_people_do(sessions: async_sessionmaker[AsyncSession]) -> None:
    a1, a2 = await enqueue(sessions, "a", 1), await enqueue(sessions, "a", 2)
    claimed = await claim(sessions)
    assert claimed is not None
    async with sessions() as session, session.begin():
        decision = await STORE.fail(session, claimed, Next.RETRY, error="hub answered 503", now=NOW, draw=0.5)
    assert decision.status is Status.QUEUED and decision.next_attempt_at == NOW + timedelta(minutes=1)
    claimed = await claim(sessions, NOW + timedelta(minutes=2))
    assert claimed is not None and claimed.id == a1
    async with sessions() as session, session.begin():
        await STORE.fail(session, claimed, Next.REJECTED, error="hub answered 422", now=NOW)
    assert await status_of(sessions, a1) == Status.REJECTED
    assert await claim(sessions, NOW + timedelta(hours=1)) is None  # a rejected head stops its aggregate
    async with sessions() as session, session.begin():
        with pytest.raises(NotAllowed):
            await STORE.discard(session, a1, reason="  ", partition={"tenant_id": TENANT})
        await STORE.discard(session, a1, reason="sent by hand", partition={"tenant_id": TENANT})
    claimed = await claim(sessions, NOW + timedelta(hours=1))
    assert claimed is not None and claimed.id == a2
    async with sessions() as session, session.begin():
        await STORE.fail(session, claimed, Next.UNCONFIRMED, error="no answer", now=NOW)
        await STORE.retry(session, a2, partition={"tenant_id": TENANT}, now=NOW)
    assert await status_of(sessions, a2) == Status.QUEUED


def hub(answers: list[int]) -> RecordingTransport:
    def answer(request: httpx2.Request) -> httpx2.Response:
        webhooks.verify([SECRET], dict(request.headers), request.content)
        assert request.headers["omniflux-key-id"] == "edge-a-1"
        return respond(answers.pop(0), json={"status": "accepted"})

    return RecordingTransport(answer)


async def test_the_relay_hands_signed_events_to_the_hub(sessions: async_sessionmaker[AsyncSession]) -> None:
    a1 = await enqueue(sessions, "a", 1)
    b1 = await enqueue(sessions, "b", 1)
    c1 = await enqueue(sessions, "c", 1)
    transport = hub([202, 422, 503])
    async with HttpClient("https://hub.example", destination="hub", transport=transport) as client:
        relay = Relay(STORE, HubSender(client, key_id="edge-a-1", secret=SECRET), sessions, source="edge-a",
                      tenant_of=lambda _: "acme")  # fmt: skip
        assert await relay.drain(now=NOW) == 3
        assert await relay.drain(now=NOW) == 0
    assert [await status_of(sessions, item) for item in (a1, b1, c1)] == ["delivered", "rejected", "queued"]
    sent = json.loads(transport.requests[0].content)
    assert sent["source"] == "edge-a" and sent["tenant"] == "acme" and sent["payload"]["amount"] == "10.50"
    assert sent["id"] == str(a1)


async def test_an_idle_relay_emits_nothing(sessions: async_sessionmaker[AsyncSession]) -> None:
    async with HttpClient("https://hub.example", destination="hub", transport=hub([])) as client:
        relay = Relay(STORE, HubSender(client, key_id="edge-a-1", secret=SECRET), sessions, source="edge-a",
                      tenant_of=lambda _: "acme")  # fmt: skip
        with spans(Level.CALLS) as captured:
            assert await relay.drain(now=NOW) == 0
            assert len(captured) == 0


async def test_pgmq_sends_in_the_callers_transaction(sessions: async_sessionmaker[AsyncSession]) -> None:
    async with sessions() as session, session.begin():
        await pgmq.create(session, "kit_test_wake")
        await pgmq.purge(session, "kit_test_wake")
    async with sessions() as session:
        await pgmq.send(session, "kit_test_wake", {"delivery_id": "x"})
        await session.rollback()
    async with sessions() as session, session.begin():
        assert await pgmq.read(session, "kit_test_wake", vt=30) == []
        sent = await pgmq.send(session, "kit_test_wake", {"delivery_id": "y"})
    async with sessions() as session, session.begin():
        (message,) = await pgmq.read_with_poll(session, "kit_test_wake", vt=30, max_poll_seconds=1)
        assert message.msg_id == sent and message.message == {"delivery_id": "y"}
        assert await pgmq.delete(session, "kit_test_wake", sent)
        assert (await pgmq.metrics(session, "kit_test_wake")).queue_length == 0
    with pytest.raises(ValueError, match="queue name"):
        pgmq.checked("bad; drop")
