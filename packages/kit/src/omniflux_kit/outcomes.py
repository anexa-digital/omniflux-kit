# Copyright (c) 2026 Anexa Digital. Proprietary and confidential; see LICENSE.
"""What an answer means for a delivery, and what to do next (docs/adr/ADR-005). Pure.

Two questions decide everything: what the destination answered (`Outcome`) and whether the request left at all
(`Reach`). A call that is not idempotent and left without an answer is never sent again blindly: it is `unconfirmed`
until a search in the destination says whether it arrived.
"""

from enum import StrEnum


class Outcome(StrEnum):
    OK = "ok"
    TRANSIENT = "transient"  # no answer, 408, 5xx: maybe later
    THROTTLED = "throttled"  # 429: wait what Retry-After says
    TOKEN = "token"  # noqa: S105  (401: renew the token and repeat once)
    BUSINESS = "business"  # any other 4xx: the destination refused it; trying again changes nothing
    PERMISSION = "permission"  # 403: configuration, not the document


class Reach(StrEnum):
    NOT_SENT = "not_sent"  # it never left (no connection): sending it again cannot duplicate anything
    NO_ANSWER = "no_answer"  # it left and nothing says how it ended (timeout, dropped connection)
    ANSWERED = "answered"


class Next(StrEnum):
    DONE = "done"
    RETRY = "retry"  # later, with the backoff of the policy
    WAIT = "wait"  # what a 429 asked for
    RENEW_TOKEN = "renew_token"  # noqa: S105
    UNCONFIRMED = "unconfirmed"  # search the destination before anything else
    REJECTED = "rejected"  # a person fixes the cause, then retries or discards
    DEAD = "dead"  # configuration: a person must act


def classify(status_code: int | None) -> Outcome:
    """What an answer means. None: there was no answer at all."""
    if status_code is None or status_code >= 500 or status_code == 408:
        return Outcome.TRANSIENT
    if status_code == 429:
        return Outcome.THROTTLED
    if status_code == 401:
        return Outcome.TOKEN
    if status_code == 403:
        return Outcome.PERMISSION
    if status_code >= 400:
        return Outcome.BUSINESS
    return Outcome.OK


def next_step(outcome: Outcome, reach: Reach, *, idempotent: bool) -> Next:
    """The matrix of ADR-005. `idempotent`: repeating the call cannot create a second record (a read, or a write the
    destination deduplicates by a key). Configuration and throttles decide before the reach: a call the guard stopped
    was not sent and still must not be tried again by itself, and a 429 was not taken but asks for its wait."""
    if outcome is Outcome.PERMISSION:
        return Next.DEAD
    if outcome is Outcome.THROTTLED:
        return Next.WAIT
    if reach is Reach.NOT_SENT:
        return Next.RETRY
    if reach is Reach.NO_ANSWER:
        return Next.RETRY if idempotent else Next.UNCONFIRMED
    match outcome:
        case Outcome.OK:
            return Next.DONE
        case Outcome.THROTTLED:
            return Next.WAIT
        case Outcome.TOKEN:
            return Next.RENEW_TOKEN
        case Outcome.TRANSIENT:
            # A 5xx may come after the destination did half of the work.
            return Next.RETRY if idempotent else Next.UNCONFIRMED
        case Outcome.BUSINESS:
            return Next.REJECTED
        case Outcome.PERMISSION:
            return Next.DEAD
