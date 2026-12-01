# Copyright (c) 2026 Anexa Digital. Proprietary and confidential; see LICENSE.
"""The outbox table of a system and the operations on it (docs/adr/ADR-004).

A system declares its own model with `OutboxMixin` (its base gives the `id` and, if it has one, the tenant column)
and `outbox_table_args`, and works through an `OutboxStore`:

- `enqueue` writes the event in the caller's transaction, the one of the business fact; nothing is sent there.
- `claim` takes, in a short transaction, the oldest event whose time has come and that has no earlier unfinished
  event of its aggregate (FIFO per aggregate), and marks it `sending` with a lock that expires: an event whose worker
  died is taken again. `FOR UPDATE SKIP LOCKED` lets several workers claim at once.
- The delivery runs with no transaction open; `complete` and `fail` then check that this run still holds the lock.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID, uuid7

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    and_,
    exists,
    func,
    or_,
    select,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute, Mapped, aliased, mapped_column

from omniflux_kit.contracts import Envelope, Mode
from omniflux_kit.outbox.rules import (
    DISCARDABLE,
    RETRYABLE,
    STATUSES,
    UNFINISHED,
    Decision,
    DeliveryPolicy,
    Status,
    after_failure,
)
from omniflux_kit.outcomes import Next

TIMESTAMPTZ = DateTime(timezone=True)


class OutboxMixin:
    """The columns of an outbox event. The content never changes; only its delivery does."""

    destination: Mapped[str] = mapped_column(String(40))
    type: Mapped[str] = mapped_column(String(80))
    version: Mapped[int] = mapped_column(Integer)
    aggregate_type: Mapped[str] = mapped_column(String(80))
    aggregate_id: Mapped[str] = mapped_column(String(80))
    sequence: Mapped[int] = mapped_column(Integer)
    idempotency_key: Mapped[str] = mapped_column(String(200))
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)  # never a secret
    company: Mapped[str | None] = mapped_column(String(80))
    mode: Mapped[str] = mapped_column(String(10), server_default=text("'live'"))
    traceparent: Mapped[str | None] = mapped_column(String(55))
    occurred_at: Mapped[datetime] = mapped_column(TIMESTAMPTZ)
    status: Mapped[str] = mapped_column(String(20))
    attempts: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    throttled: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    first_attempt_at: Mapped[datetime | None] = mapped_column(TIMESTAMPTZ)
    next_attempt_at: Mapped[datetime] = mapped_column(TIMESTAMPTZ)
    last_error: Mapped[str | None] = mapped_column(Text)
    locked_until: Mapped[datetime | None] = mapped_column(TIMESTAMPTZ)
    lock_token: Mapped[UUID | None] = mapped_column(Uuid)
    finished_at: Mapped[datetime | None] = mapped_column(TIMESTAMPTZ)


def outbox_table_args(table: str, *, partition: Sequence[str] = ()) -> tuple[Any, ...]:
    """The constraints and indexes every outbox table needs; `partition` are the columns that separate tenants."""
    return (
        Index(f"uq_{table}_idempotency_key", *partition, "idempotency_key", unique=True),
        UniqueConstraint(*partition, "aggregate_type", "aggregate_id", "sequence", name=f"uq_{table}_aggregate"),
        Index(f"ix_{table}_queue", "next_attempt_at", postgresql_where=text("status IN ('queued', 'sending')")),
        CheckConstraint(f"status IN {STATUSES}", name=f"ck_{table}_status"),
        CheckConstraint("attempts >= 0 AND throttled >= 0 AND sequence > 0", name=f"ck_{table}_counts"),
    )


class DuplicateEvent(Exception):
    """The same fact was already enqueued (same idempotency key)."""

    def __init__(self, existing_id: UUID) -> None:
        self.existing_id = existing_id
        super().__init__(str(existing_id))


class LockLost(Exception):
    """Another run took the event (this one was too slow, or a person discarded it): stop without writing."""


class NotAllowed(Exception):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class Claimed:
    """An event taken by a run, as plain data: no row stays attached while the HTTP calls happen."""

    id: UUID
    token: UUID
    attempt: int
    throttled: int
    first_attempt_at: datetime | None
    partition: Mapping[str, Any]
    destination: str
    type: str
    version: int
    aggregate_type: str
    aggregate_id: str
    sequence: int
    idempotency_key: str
    payload: Mapping[str, Any]
    company: str | None
    mode: Mode
    traceparent: str | None
    occurred_at: datetime

    def envelope(self, *, source: str, tenant: str) -> Envelope:
        return Envelope(
            id=self.id, source=source, tenant=tenant, company=self.company, type=self.type, version=self.version,
            aggregate_type=self.aggregate_type, aggregate_id=self.aggregate_id, sequence=self.sequence,
            idempotency_key=self.idempotency_key, occurred_at=self.occurred_at, mode=self.mode,
            traceparent=self.traceparent, payload=dict(self.payload),
        )  # fmt: skip


def utc_now() -> datetime:
    return datetime.now(UTC)


class OutboxStore[M: OutboxMixin]:
    def __init__(self, model: type[M], *, partition: Sequence[str] = (), policy: DeliveryPolicy | None = None) -> None:
        self.model = model
        self.partition = tuple(partition)
        self.policy = policy or DeliveryPolicy()

    def _col(self, name: str) -> InstrumentedAttribute[Any]:
        column: InstrumentedAttribute[Any] = getattr(self.model, name)
        return column

    def _where_partition(self, values: Mapping[str, Any]) -> list[Any]:
        missing = set(self.partition) - set(values)
        if missing:
            raise ValueError(f"missing partition values: {sorted(missing)}")
        return [self._col(name) == values[name] for name in self.partition]

    async def enqueue(
        self,
        session: AsyncSession,
        *,
        destination: str,
        type: str,
        version: int,
        aggregate_type: str,
        aggregate_id: str,
        idempotency_key: str,
        payload: Mapping[str, Any],
        company: str | None = None,
        mode: Mode = "live",
        traceparent: str | None = None,
        occurred_at: datetime | None = None,
        partition: Mapping[str, Any] | None = None,
        now: datetime | None = None,
    ) -> M:
        """One event, queued behind the earlier ones of its aggregate. The same fact twice raises `DuplicateEvent`."""
        values = dict(partition or {})
        scope = self._where_partition(values)
        model = self.model
        taken = await session.scalar(select(self._col("id")).where(*scope, model.idempotency_key == idempotency_key))
        if taken is not None:
            raise DuplicateEvent(taken)
        last = await session.scalar(
            select(func.max(model.sequence)).where(
                *scope, model.aggregate_type == aggregate_type, model.aggregate_id == aggregate_id
            )
        )
        moment = now or utc_now()
        row = cast(Any, model)(
            **values,
            destination=destination, type=type, version=version, aggregate_type=aggregate_type,
            aggregate_id=aggregate_id, sequence=(last or 0) + 1, idempotency_key=idempotency_key,
            payload=dict(payload), company=company, mode=mode, traceparent=traceparent,
            occurred_at=occurred_at or moment, status=Status.QUEUED.value, attempts=0, throttled=0,
            next_attempt_at=moment,
        )  # fmt: skip
        session.add(row)
        await session.flush()
        return cast(M, row)

    def _due(self, now: datetime) -> list[Any]:
        model = self.model
        earlier = aliased(model)
        blocked = exists().where(
            *[getattr(earlier, name) == self._col(name) for name in self.partition],
            earlier.aggregate_type == model.aggregate_type,
            earlier.aggregate_id == model.aggregate_id,
            earlier.sequence < model.sequence,
            earlier.status.in_(UNFINISHED),
        )
        due = or_(
            and_(model.status == Status.QUEUED.value, model.next_attempt_at <= now),
            and_(model.status == Status.SENDING.value, model.locked_until < now),
        )
        return [due, ~blocked]

    async def claim(
        self,
        session: AsyncSession,
        *,
        now: datetime | None = None,
        destination: str | None = None,
        partition: Mapping[str, Any] | None = None,
    ) -> Claimed | None:
        """The next event to deliver, marked `sending` for this run, or None."""
        moment = now or utc_now()
        model = self.model
        only = [model.destination == destination] if destination else []
        if partition:
            only += [self._col(name) == value for name, value in partition.items()]
        row = await session.scalar(
            select(model)
            .where(*self._due(moment), *only)
            .order_by(model.next_attempt_at, self._col("id"))
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if row is None:
            return None
        token = uuid7()
        row.status = Status.SENDING.value
        row.locked_until = moment + self.policy.lock
        row.lock_token = token
        row.attempts += 1
        row.first_attempt_at = row.first_attempt_at or moment
        await session.flush()
        return Claimed(
            id=getattr(row, "id"),  # noqa: B009  (the column comes from the system's base)
            token=token, attempt=row.attempts, throttled=row.throttled, first_attempt_at=row.first_attempt_at,
            partition={name: getattr(row, name) for name in self.partition},
            destination=row.destination, type=row.type, version=row.version, aggregate_type=row.aggregate_type,
            aggregate_id=row.aggregate_id, sequence=row.sequence, idempotency_key=row.idempotency_key,
            payload=dict(row.payload), company=row.company, mode=row.mode,  # type: ignore[arg-type]
            traceparent=row.traceparent, occurred_at=row.occurred_at,
        )  # fmt: skip

    async def held(self, session: AsyncSession, claimed: Claimed) -> M:
        """The claimed event, locked for writing, if this run still holds it."""
        row = await session.scalar(select(self.model).where(self._col("id") == claimed.id).with_for_update())
        if row is None or row.status != Status.SENDING.value or row.lock_token != claimed.token:
            raise LockLost(str(claimed.id))
        return row

    async def complete(
        self, session: AsyncSession, claimed: Claimed, *, simulated: bool = False, now: datetime | None = None
    ) -> M:
        row = await self.held(session, claimed)
        row.status = (Status.SIMULATED if simulated else Status.DELIVERED).value
        row.finished_at = now or utc_now()
        row.locked_until = row.lock_token = None
        row.last_error = None
        await session.flush()
        return row

    async def fail(
        self,
        session: AsyncSession,
        claimed: Claimed,
        step: Next,
        *,
        error: str,
        retry_after: str | None = None,
        now: datetime | None = None,
        draw: float | None = None,
    ) -> Decision:
        """Writes what a failed attempt makes of the event (ADR-005) and returns it."""
        row = await self.held(session, claimed)
        moment = now or utc_now()
        decision = after_failure(
            self.policy, step, attempts=row.attempts, throttled=row.throttled,
            first_attempt_at=row.first_attempt_at, now=moment, retry_after=retry_after, draw=draw,
        )  # fmt: skip
        if step is Next.WAIT:
            row.throttled += 1
        if decision.refund_attempt:
            row.attempts = max(row.attempts - 1, 0)
        row.status = decision.status.value
        row.last_error = error[:2000]
        row.locked_until = row.lock_token = None
        if decision.next_attempt_at is not None:
            row.next_attempt_at = decision.next_attempt_at
        else:
            row.finished_at = moment if decision.status is Status.DEAD else None
        await session.flush()
        return decision

    async def _one(self, session: AsyncSession, event_id: UUID, partition: Mapping[str, Any] | None) -> M:
        scope = [self._col(name) == value for name, value in (partition or {}).items()]
        row = await session.scalar(select(self.model).where(self._col("id") == event_id, *scope).with_for_update())
        if row is None:
            raise NotAllowed("outbox_event_not_found")
        return row

    async def retry(
        self,
        session: AsyncSession,
        event_id: UUID,
        *,
        partition: Mapping[str, Any] | None = None,
        now: datetime | None = None,
    ) -> M:
        """A person sends an unconfirmed, rejected or dead event again: it starts counting afresh."""
        row = await self._one(session, event_id, partition)
        if row.status not in RETRYABLE:
            raise NotAllowed("outbox_event_not_retryable")
        moment = now or utc_now()
        row.status = Status.QUEUED.value
        row.attempts = row.throttled = 0
        row.first_attempt_at = row.finished_at = None
        row.next_attempt_at = moment
        await session.flush()
        return row

    async def discard(
        self,
        session: AsyncSession,
        event_id: UUID,
        *,
        reason: str,
        partition: Mapping[str, Any] | None = None,
        now: datetime | None = None,
    ) -> M:
        """A person gives an event up, with a reason; the next one of its aggregate may go."""
        if not reason.strip():
            raise NotAllowed("outbox_discard_needs_reason")
        row = await self._one(session, event_id, partition)
        if row.status not in DISCARDABLE:
            raise NotAllowed("outbox_event_not_discardable")
        row.status = Status.DISCARDED.value
        row.last_error = reason.strip()[:2000]
        row.finished_at = now or utc_now()
        row.locked_until = row.lock_token = None
        await session.flush()
        return row
