# Copyright (c) 2026 Anexa Digital. Proprietary and confidential; see LICENSE.
"""Dynamics 365 Finance & Operations over OData and custom services, on the kit's HTTP client."""

from omniflux_dynamics.client import (
    Connection,
    DynamicsClient,
    DynamicsError,
    ServiceAnswer,
    TokenCache,
)
from omniflux_dynamics.guard import instance_problem, stub_in_force
from omniflux_dynamics.odata import dumps, error_text, key_of, loads, query_path, quoted

__version__ = "0.1.1"
__all__ = [
    "Connection",
    "DynamicsClient",
    "DynamicsError",
    "ServiceAnswer",
    "TokenCache",
    "dumps",
    "error_text",
    "instance_problem",
    "key_of",
    "loads",
    "query_path",
    "quoted",
    "stub_in_force",
]
