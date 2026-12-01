# Copyright (c) 2026 Anexa Digital. Proprietary and confidential; see LICENSE.
"""The matrix of ADR-005, case by case: above all, a call that is not idempotent and left without an answer is never
sent again by itself."""

import itertools

import pytest
from omniflux_kit.outcomes import Next, Outcome, Reach, classify, next_step


@pytest.mark.parametrize(
    ("status", "outcome"),
    [
        (None, Outcome.TRANSIENT), (200, Outcome.OK), (201, Outcome.OK), (204, Outcome.OK),
        (400, Outcome.BUSINESS), (401, Outcome.TOKEN), (403, Outcome.PERMISSION), (404, Outcome.BUSINESS),
        (408, Outcome.TRANSIENT), (409, Outcome.BUSINESS), (412, Outcome.BUSINESS), (422, Outcome.BUSINESS),
        (429, Outcome.THROTTLED), (500, Outcome.TRANSIENT), (502, Outcome.TRANSIENT), (503, Outcome.TRANSIENT),
    ],
)  # fmt: skip
def test_classify(status: int | None, outcome: Outcome) -> None:
    assert classify(status) is outcome


@pytest.mark.parametrize(
    ("outcome", "reach", "idempotent", "expected"),
    [
        (Outcome.OK, Reach.ANSWERED, False, Next.DONE),
        (Outcome.TRANSIENT, Reach.NOT_SENT, False, Next.RETRY),
        (Outcome.TRANSIENT, Reach.NO_ANSWER, False, Next.UNCONFIRMED),
        (Outcome.TRANSIENT, Reach.NO_ANSWER, True, Next.RETRY),
        (Outcome.TRANSIENT, Reach.ANSWERED, False, Next.UNCONFIRMED),  # a 5xx after half of the work
        (Outcome.TRANSIENT, Reach.ANSWERED, True, Next.RETRY),
        (Outcome.THROTTLED, Reach.ANSWERED, False, Next.WAIT),
        (Outcome.THROTTLED, Reach.NOT_SENT, False, Next.WAIT),
        (Outcome.TOKEN, Reach.ANSWERED, False, Next.RENEW_TOKEN),
        (Outcome.TOKEN, Reach.NOT_SENT, False, Next.RETRY),
        (Outcome.BUSINESS, Reach.ANSWERED, False, Next.REJECTED),
        (Outcome.BUSINESS, Reach.ANSWERED, True, Next.REJECTED),
        (Outcome.PERMISSION, Reach.ANSWERED, True, Next.DEAD),
        (Outcome.PERMISSION, Reach.NOT_SENT, True, Next.DEAD),  # the guard stopped it: never by itself
    ],
)
def test_next_step(outcome: Outcome, reach: Reach, idempotent: bool, expected: Next) -> None:
    assert next_step(outcome, reach, idempotent=idempotent) is expected


def test_a_call_that_is_not_idempotent_and_may_have_arrived_is_never_retried_blindly() -> None:
    for outcome, reach in itertools.product(Outcome, Reach):
        step = next_step(outcome, reach, idempotent=False)
        may_have_arrived = reach is Reach.NO_ANSWER or (reach is Reach.ANSWERED and outcome is Outcome.TRANSIENT)
        if may_have_arrived:
            assert step is not Next.RETRY, (outcome, reach)
