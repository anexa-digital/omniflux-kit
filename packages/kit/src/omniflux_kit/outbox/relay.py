# Copyright (c) 2026 Anexa Digital. Proprietary and confidential; see LICENSE.
"""The relay of a system's outbox to the hub (docs/adr/ADR-003): each event, signed, to `POST /v1/events`.

The hub's ingest is idempotent by the event's key, so sending an event again is always safe: a network error or a
5xx is retried with the policy's backoff. 409 (same key, other content) and 422 (invalid contract) leave the event
`rejected` for a person; 401 and 403 (signature, key) leave it `dead`: configuration.
"""

from collections.abc import Callable
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from omniflux_kit import observability, webhooks
from omniflux_kit.contracts import Envelope
from omniflux_kit.http import Call, HttpClient, NoResponse
from omniflux_kit.outbox.rules import Status
from omniflux_kit.outbox.store import Claimed, LockLost, OutboxMixin, OutboxStore
from omniflux_kit.outcomes import Next

INGEST_PATH = "/v1/events"
KEY_ID = "omniflux-key-id"


def hub_reply(status_code: int) -> Next:
    """What an answer of the hub's ingest means for the event."""
    if status_code in (200, 202):  # accepted, or the same event already there
        return Next.DONE
    if status_code == 429:
        return Next.WAIT
    if status_code in (401, 403):
        return Next.DEAD
    if status_code == 408 or status_code >= 500:
        return Next.RETRY
    return Next.REJECTED  # 409, 422 and any other refusal


class HubSender:
    def __init__(self, client: HttpClient, *, key_id: str, secret: str) -> None:
        self._client = client
        self._key_id = key_id
        self._secret = secret

    async def send(self, envelope: Envelope) -> tuple[Next, Call]:
        body = envelope.model_dump_json()
        headers = {
            **webhooks.sign(self._secret, body.encode(), message_id=f"msg_{envelope.id.hex}"),
            KEY_ID: self._key_id,
            "Content-Type": "application/json",
        }
        if envelope.traceparent:
            headers["traceparent"] = envelope.traceparent
        try:
            answer = await self._client.request("POST", INGEST_PATH, body=body, headers=headers)
        except NoResponse as error:
            return Next.RETRY, error.call  # the ingest is idempotent: sending it again is safe
        return hub_reply(answer.status_code), answer.call


class Relay[M: OutboxMixin]:
    def __init__(
        self,
        store: OutboxStore[M],
        sender: HubSender,
        sessions: async_sessionmaker[AsyncSession],
        *,
        source: str,
        tenant_of: Callable[[Claimed], str],
        destination: str = "hub",
    ) -> None:
        self._store = store
        self._sender = sender
        self._sessions = sessions
        self._source = source
        self._tenant_of = tenant_of
        self._destination = destination

    async def run_once(self, *, now: datetime | None = None) -> bool:
        """Hands one event to the hub. False when there was nothing to send (and nothing is emitted)."""
        async with self._sessions() as session, session.begin():
            claimed = await self._store.claim(session, now=now, destination=self._destination)
        if claimed is None:
            return False
        tenant = self._tenant_of(claimed)
        with observability.scope(system=self._source):
            step, call = await self._sender.send(claimed.envelope(source=self._source, tenant=tenant))
            try:
                async with self._sessions() as session, session.begin():
                    if step is Next.DONE:
                        await self._store.complete(session, claimed, now=now)
                        status = Status.DELIVERED
                    else:
                        error = call.error or f"hub answered {call.status_code}: {call.response_body or ''}"
                        decision = await self._store.fail(
                            session, claimed, step, error=error, retry_after=call.retry_after, now=now
                        )
                        status = decision.status
            except LockLost:
                return True
            if status is not Status.QUEUED:  # a retry later is not a business fact; its call span says enough
                observability.business_event(
                    "event handed to the hub" if status is Status.DELIVERED else "event not taken by the hub",
                    system=self._source, tenant=tenant, type=claimed.type, version=claimed.version,
                    aggregate_type=claimed.aggregate_type, aggregate_id=claimed.aggregate_id,
                    status=status.value, attempts=claimed.attempt,
                )  # fmt: skip
        return True

    async def drain(self, *, limit: int = 50, now: datetime | None = None) -> int:
        """Up to `limit` events, one after the other; how many were handled."""
        handled = 0
        while handled < limit and await self.run_once(now=now):
            handled += 1
        return handled
