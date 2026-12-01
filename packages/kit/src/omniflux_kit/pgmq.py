# Copyright (c) 2026 Anexa Digital. Proprietary and confidential; see LICENSE.
"""pgmq queues in plain SQL (pgmq 1.10). In the kit a message only wakes a worker; the truth lives in tables
(docs/adr/ADR-004).

Every call takes the caller's session, so a message is sent in the same transaction as the rows that explain it: a
rollback leaves no message. Columns are read by name (pgmq added columns between versions) and arguments are typed
with CAST (pgmq 1.10 has overloads; `::` would also clash with SQLAlchemy's bind parameters). A message carries ids
only: the queue tables have no row-level security.
"""

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

QUEUE_NAME = re.compile(r"^[a-z][a-z0-9_]{0,46}$")


def checked(queue: str) -> str:
    """A queue name as pgmq takes it (it becomes part of a table name)."""
    if not QUEUE_NAME.match(queue):
        raise ValueError(f"not a queue name: {queue!r}")
    return queue


@dataclass(frozen=True, slots=True)
class Message:
    msg_id: int
    read_ct: int
    enqueued_at: datetime
    vt: datetime
    message: dict[str, Any]


@dataclass(frozen=True, slots=True)
class Metrics:
    queue_length: int
    total_messages: int
    oldest_msg_age_sec: int | None


CREATE = text("SELECT pgmq.create(CAST(:queue AS text))")
SEND = text("SELECT pgmq.send(CAST(:queue AS text), CAST(:payload AS jsonb), CAST(:delay AS integer)) AS msg_id")
_COLUMNS = "msg_id, read_ct, enqueued_at, vt, message"
READ = text(
    f"SELECT {_COLUMNS} FROM pgmq.read(CAST(:queue AS text), CAST(:vt AS integer), CAST(:qty AS integer))"  # noqa: S608
)
READ_WITH_POLL = text(
    f"SELECT {_COLUMNS} FROM pgmq.read_with_poll(CAST(:queue AS text), CAST(:vt AS integer), "  # noqa: S608
    "CAST(:qty AS integer), CAST(:max_poll AS integer), CAST(:interval_ms AS integer))"
)
SET_VT = text("SELECT msg_id FROM pgmq.set_vt(CAST(:queue AS text), CAST(:msg_id AS bigint), CAST(:vt AS integer))")
DELETE = text("SELECT pgmq.delete(CAST(:queue AS text), CAST(:msg_id AS bigint)) AS deleted")
ARCHIVE = text("SELECT pgmq.archive(CAST(:queue AS text), CAST(:msg_id AS bigint)) AS archived")
ARCHIVE_MANY = text("SELECT pgmq.archive(CAST(:queue AS text), CAST(:msg_ids AS bigint[])) AS archived")
METRICS = text("SELECT queue_length, total_messages, oldest_msg_age_sec FROM pgmq.metrics(CAST(:queue AS text))")
PURGE = text("SELECT pgmq.purge_queue(CAST(:queue AS text)) AS purged")


def _messages(rows: Any) -> list[Message]:
    return [
        Message(
            int(row.msg_id),
            int(row.read_ct),
            row.enqueued_at,
            row.vt,
            row.message if isinstance(row.message, dict) else json.loads(row.message),
        )
        for row in rows
    ]


async def create(session: AsyncSession, queue: str) -> None:
    """Creates the queue if it does not exist (pgmq.create is idempotent). Migrations call it."""
    await session.execute(CREATE, {"queue": checked(queue)})


async def send(session: AsyncSession, queue: str, payload: Mapping[str, Any], *, delay: int = 0) -> int:
    found = await session.execute(SEND, {"queue": checked(queue), "payload": json.dumps(dict(payload)), "delay": delay})
    return int(found.scalar_one())


async def read(session: AsyncSession, queue: str, *, vt: int, qty: int = 1) -> list[Message]:
    """Up to `qty` messages, invisible to everyone else for `vt` seconds (they come back if nobody deletes them)."""
    return _messages(await session.execute(READ, {"queue": checked(queue), "vt": vt, "qty": qty}))


async def read_with_poll(
    session: AsyncSession, queue: str, *, vt: int, qty: int = 1, max_poll_seconds: int = 5, interval_ms: int = 100
) -> list[Message]:
    """Like `read`, waiting up to `max_poll_seconds` for a message. Holds the connection while it waits."""
    params = {"queue": checked(queue), "vt": vt, "qty": qty, "max_poll": max_poll_seconds, "interval_ms": interval_ms}
    return _messages(await session.execute(READ_WITH_POLL, params))


async def set_vt(session: AsyncSession, queue: str, msg_id: int, vt: int) -> bool:
    """Keep a message invisible `vt` more seconds from now; 0 releases it at once."""
    rows = await session.execute(SET_VT, {"queue": checked(queue), "msg_id": msg_id, "vt": vt})
    return rows.first() is not None


async def delete(session: AsyncSession, queue: str, msg_id: int) -> bool:
    return bool((await session.execute(DELETE, {"queue": checked(queue), "msg_id": msg_id})).scalar_one())


async def archive(session: AsyncSession, queue: str, msg_id: int) -> bool:
    return bool((await session.execute(ARCHIVE, {"queue": checked(queue), "msg_id": msg_id})).scalar_one())


async def archive_many(session: AsyncSession, queue: str, msg_ids: Sequence[int]) -> None:
    if msg_ids:
        await session.execute(ARCHIVE_MANY, {"queue": checked(queue), "msg_ids": list(msg_ids)})


async def metrics(session: AsyncSession, queue: str) -> Metrics:
    row = (await session.execute(METRICS, {"queue": checked(queue)})).one()
    return Metrics(int(row.queue_length), int(row.total_messages), row.oldest_msg_age_sec)


async def purge(session: AsyncSession, queue: str) -> int:
    """Every message of the queue deleted (tests only)."""
    return int((await session.execute(PURGE, {"queue": checked(queue)})).scalar_one())
