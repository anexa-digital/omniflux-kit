# Copyright (c) 2026 Anexa Digital. Proprietary and confidential; see LICENSE.
"""The states of a delivery and when a failed one is tried again (docs/adr/ADR-005). Pure.

queued --claim--> sending --done--> delivered                     (simulated, in a dry run)
                    |--refused (4xx)--> rejected                  (a person fixes it, then retries or discards)
                    |--no answer to a call that is not idempotent--> unconfirmed   (search before anything else)
                    |--no answer / 5xx / 429--> queued (later)  --too many times or too old--> dead
                    |--403 / bad signature--> dead                (configuration)
                    |--destination or agent away--> waiting      |--something another document brings--> blocked
unconfirmed / rejected / dead --retry--> queued     anything not finished --discard--> discarded
"""

import random
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from omniflux_kit.outcomes import Next


class Status(StrEnum):
    QUEUED = "queued"
    SENDING = "sending"
    DELIVERED = "delivered"
    SIMULATED = "simulated"
    WAITING = "waiting"
    BLOCKED = "blocked"
    UNCONFIRMED = "unconfirmed"
    REJECTED = "rejected"
    DEAD = "dead"
    DISCARDED = "discarded"


STATUSES: tuple[str, ...] = tuple(item.value for item in Status)
FINAL: tuple[str, ...] = (Status.DELIVERED.value, Status.SIMULATED.value, Status.DISCARDED.value)
# A delivery in one of these still stands in the way of the next one of its aggregate.
UNFINISHED: tuple[str, ...] = tuple(status for status in STATUSES if status not in FINAL)
PENDING: tuple[str, ...] = (Status.QUEUED.value, Status.SENDING.value, Status.WAITING.value, Status.BLOCKED.value)
NEEDS_ATTENTION: tuple[str, ...] = (Status.UNCONFIRMED.value, Status.REJECTED.value, Status.DEAD.value)
RETRYABLE: tuple[str, ...] = NEEDS_ATTENTION
DISCARDABLE: tuple[str, ...] = tuple(status for status in UNFINISHED if status != Status.SENDING.value)


class DeliveryPolicy(BaseModel):
    """How long to wait and when to give up. The defaults are those of ADR-005."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    backoff_minutes: tuple[int, ...] = (1, 5, 15, 60, 240, 720)
    max_attempts: int = Field(default=8, ge=1)
    max_age: timedelta = timedelta(hours=24)
    free_throttles: int = Field(default=3, ge=0)  # the first waits a 429 asks for do not count as attempts
    default_retry_after: timedelta = timedelta(seconds=60)
    max_retry_after: timedelta = timedelta(hours=1)
    jitter: float = Field(default=0.2, ge=0, lt=1)  # a wait moves up to this fraction either way
    lock: timedelta = timedelta(minutes=5)  # a `sending` delivery nobody touched for this long is taken again

    def backoff(self, attempts: int, *, draw: float | None = None) -> timedelta:
        """The wait after the n-th failed attempt (1-based). `draw` in [0, 1) is the random part."""
        minutes = self.backoff_minutes[min(max(attempts, 1), len(self.backoff_minutes)) - 1]
        draw = random.random() if draw is None else draw  # noqa: S311  (spreading retries, not security)
        return timedelta(seconds=round(minutes * 60 * (1 + self.jitter * (2 * draw - 1))))

    def retry_after(self, header: str | None) -> timedelta:
        """The wait a 429 asks for (seconds); a missing or unreadable header waits the default."""
        text = (header or "").strip()
        wanted = timedelta(seconds=int(text)) if text.isdigit() else self.default_retry_after
        return min(max(wanted, timedelta(seconds=1)), self.max_retry_after)

    def gives_up(self, attempts: int, first_attempt_at: datetime | None, now: datetime) -> bool:
        if attempts >= self.max_attempts:
            return True
        return first_attempt_at is not None and now - first_attempt_at >= self.max_age


@dataclass(frozen=True, slots=True)
class Decision:
    """What a delivery becomes after a failed attempt."""

    status: Status
    next_attempt_at: datetime | None
    refund_attempt: bool = False  # a free throttle: the attempt does not count


def after_failure(
    policy: DeliveryPolicy,
    step: Next,
    *,
    attempts: int,
    throttled: int,
    first_attempt_at: datetime | None,
    now: datetime,
    retry_after: str | None = None,
    draw: float | None = None,
) -> Decision:
    """The state after an attempt whose next step is not `done`. `attempts` counts this one; `throttled` the
    earlier waits a 429 asked for."""
    match step:
        case Next.DONE:
            raise ValueError("a done step is not a failure")
        case Next.REJECTED:
            return Decision(Status.REJECTED, None)
        case Next.DEAD:
            return Decision(Status.DEAD, None)
        case Next.UNCONFIRMED:
            return Decision(Status.UNCONFIRMED, None)
        case Next.WAIT:
            free = throttled < policy.free_throttles
            if not free and policy.gives_up(attempts, first_attempt_at, now):
                return Decision(Status.DEAD, None)
            return Decision(Status.QUEUED, now + policy.retry_after(retry_after), refund_attempt=free)
        case Next.RETRY | Next.RENEW_TOKEN:
            if policy.gives_up(attempts, first_attempt_at, now):
                return Decision(Status.DEAD, None)
            return Decision(Status.QUEUED, now + policy.backoff(attempts, draw=draw))
