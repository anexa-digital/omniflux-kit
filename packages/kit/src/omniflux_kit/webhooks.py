# Copyright (c) 2026 Anexa Digital. Proprietary and confidential; see LICENSE.
"""Signed webhooks in both directions, the Standard Webhooks way (docs/adr/ADR-003).

HMAC-SHA256 of ``{id}.{timestamp}.{body}`` with a ``whsec_`` + base64 secret; headers ``webhook-id``,
``webhook-timestamp`` and ``webhook-signature`` (``v1,<base64>`` items separated by spaces). The receiver accepts any
of its active secrets (two during a rotation) and refuses a timestamp more than five minutes away.
"""

import base64
import hashlib
import hmac
import secrets
import time
from collections.abc import Mapping, Sequence
from enum import StrEnum
from uuid import uuid7

ID = "webhook-id"
TIMESTAMP = "webhook-timestamp"
SIGNATURE = "webhook-signature"
TOLERANCE_SECONDS = 300
PREFIX = "whsec_"


class Refusal(StrEnum):
    MISSING_HEADERS = "webhook_missing_headers"
    BAD_TIMESTAMP = "webhook_bad_timestamp"
    TOO_OLD = "webhook_too_old"
    TOO_NEW = "webhook_too_new"
    BAD_SIGNATURE = "webhook_bad_signature"
    NO_SECRET = "webhook_no_secret"  # noqa: S105


class WebhookRefused(Exception):
    def __init__(self, code: Refusal) -> None:
        self.code = code
        super().__init__(code.value)


def new_secret() -> str:
    """A fresh secret, 32 random bytes."""
    return PREFIX + base64.b64encode(secrets.token_bytes(32)).decode()


def _key(secret: str) -> bytes:
    return base64.b64decode(secret.removeprefix(PREFIX), validate=True)


def signature(secret: str, message_id: str, timestamp: int | str, body: bytes) -> str:
    """The ``v1,<base64>`` signature of one message."""
    signed = f"{message_id}.{timestamp}.".encode() + body
    return "v1," + base64.b64encode(hmac.new(_key(secret), signed, hashlib.sha256).digest()).decode()


def sign(secret: str, body: bytes, *, message_id: str | None = None, now: float | None = None) -> dict[str, str]:
    """The three headers that sign `body`."""
    message_id = message_id or f"msg_{uuid7().hex}"
    timestamp = int(now if now is not None else time.time())
    return {ID: message_id, TIMESTAMP: str(timestamp), SIGNATURE: signature(secret, message_id, timestamp, body)}


def verify(
    secrets_in_force: Sequence[str],
    headers: Mapping[str, str],
    body: bytes,
    *,
    now: float | None = None,
    tolerance: int = TOLERANCE_SECONDS,
) -> str:
    """The message id when one of the secrets signed `body` within the tolerance; raises `WebhookRefused` otherwise.
    Header names are matched without regard to case. Comparison in constant time."""
    if not secrets_in_force:
        raise WebhookRefused(Refusal.NO_SECRET)
    lower = {name.lower(): value for name, value in headers.items()}
    message_id, timestamp, signatures = lower.get(ID), lower.get(TIMESTAMP), lower.get(SIGNATURE)
    if not message_id or not timestamp or not signatures:
        raise WebhookRefused(Refusal.MISSING_HEADERS)
    if not timestamp.isdigit():
        raise WebhookRefused(Refusal.BAD_TIMESTAMP)
    moment = int(now if now is not None else time.time())
    if int(timestamp) < moment - tolerance:
        raise WebhookRefused(Refusal.TOO_OLD)
    if int(timestamp) > moment + tolerance:
        raise WebhookRefused(Refusal.TOO_NEW)
    offered = [item for item in signatures.split() if item.startswith("v1,")]
    for secret in secrets_in_force:
        try:
            expected = signature(secret, message_id, timestamp, body)
        except ValueError:
            continue  # a malformed secret in force signs nothing
        if any(hmac.compare_digest(item, expected) for item in offered):
            return message_id
    raise WebhookRefused(Refusal.BAD_SIGNATURE)
