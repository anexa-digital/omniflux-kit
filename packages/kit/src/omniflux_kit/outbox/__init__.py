# Copyright (c) 2026 Anexa Digital. Proprietary and confidential; see LICENSE.
"""The generic transactional outbox (docs/adr/ADR-004, ADR-005): `rules` is pure; `store` and `relay` need the
`[sql]` extra."""

from omniflux_kit.outbox.rules import (
    DISCARDABLE,
    FINAL,
    NEEDS_ATTENTION,
    PENDING,
    RETRYABLE,
    STATUSES,
    UNFINISHED,
    Decision,
    DeliveryPolicy,
    Status,
    after_failure,
)

__all__ = [
    "DISCARDABLE",
    "FINAL",
    "NEEDS_ATTENTION",
    "PENDING",
    "RETRYABLE",
    "STATUSES",
    "UNFINISHED",
    "Decision",
    "DeliveryPolicy",
    "Status",
    "after_failure",
]
