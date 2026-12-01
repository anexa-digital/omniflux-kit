# Copyright (c) 2026 Anexa Digital. Proprietary and confidential; see LICENSE.
"""Waits, giving up and what a failed attempt makes of a delivery (ADR-005)."""

from datetime import UTC, datetime, timedelta

import pytest
from omniflux_kit.outbox.rules import (
    DISCARDABLE,
    FINAL,
    NEEDS_ATTENTION,
    UNFINISHED,
    DeliveryPolicy,
    Status,
    after_failure,
)
from omniflux_kit.outcomes import Next

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
POLICY = DeliveryPolicy()


def test_the_backoff_grows_and_moves_at_most_twenty_percent() -> None:
    assert [POLICY.backoff(n, draw=0.5) for n in (1, 2, 3, 6, 9)] == [
        timedelta(minutes=1), timedelta(minutes=5), timedelta(minutes=15), timedelta(hours=12), timedelta(hours=12),
    ]  # fmt: skip
    assert POLICY.backoff(1, draw=0.0) == timedelta(seconds=48)
    assert POLICY.backoff(1, draw=0.999) <= timedelta(seconds=72)


@pytest.mark.parametrize(
    ("header", "wait"), [(None, 60), ("", 60), ("soon", 60), ("0", 1), ("30", 30), ("99999", 3600)]
)
def test_the_wait_a_429_asks_for(header: str | None, wait: int) -> None:
    assert POLICY.retry_after(header) == timedelta(seconds=wait)


def test_giving_up() -> None:
    assert not POLICY.gives_up(7, NOW - timedelta(hours=23), NOW)
    assert POLICY.gives_up(8, NOW, NOW)
    assert POLICY.gives_up(1, NOW - timedelta(hours=24), NOW)


def test_what_a_failure_makes_of_a_delivery() -> None:
    def after(step: Next, attempts: int = 1, throttled: int = 0, first: datetime | None = NOW) -> tuple[Status, bool]:
        decision = after_failure(POLICY, step, attempts=attempts, throttled=throttled, first_attempt_at=first,
                                 now=NOW, draw=0.5)  # fmt: skip
        return decision.status, decision.refund_attempt

    assert after(Next.RETRY) == (Status.QUEUED, False)
    assert after(Next.RETRY, attempts=8) == (Status.DEAD, False)
    assert after(Next.REJECTED) == (Status.REJECTED, False)
    assert after(Next.UNCONFIRMED) == (Status.UNCONFIRMED, False)
    assert after(Next.DEAD) == (Status.DEAD, False)
    assert after(Next.WAIT, attempts=8, throttled=0) == (Status.QUEUED, True)  # free: does not count
    assert after(Next.WAIT, attempts=8, throttled=3) == (Status.DEAD, False)
    with pytest.raises(ValueError, match="not a failure"):
        after(Next.DONE)


def test_the_groups_of_states() -> None:
    assert set(UNFINISHED) | set(FINAL) == set(Status)
    assert not set(UNFINISHED) & set(FINAL)
    assert set(NEEDS_ATTENTION) <= set(DISCARDABLE) and Status.SENDING.value not in DISCARDABLE
