# Copyright (c) 2026 Anexa Digital. Proprietary and confidential; see LICENSE.
"""Which Dynamics host a server may call (docs/adr/ADR-004). Pure.

A server that is not production only ever talks to a host named as a sandbox or a test instance, whatever the
configuration says; production never talks to a sandbox. A stand-in (stub) counts as a sandbox only on a dev or test
server, and its address comes from the process, never from a tenant's configuration.
"""

import re
from urllib.parse import urlsplit

SAFE_HOST = re.compile(r"test|sandbox", re.IGNORECASE)
STUB_ENVS: tuple[str, ...] = ("dev", "test")  # the only servers a stand-in is ever accepted on
PRODUCTION_ENV = "prod"


def address_of(url: str | None) -> str | None:
    """`host:port` of an address as it is compared (`127.0.0.1:8099`), or None."""
    return (urlsplit(url).netloc or "").lower() or None if url else None


def stub_in_force(resource_url: str | None, *, app_env: str, stub_url: str | None) -> bool:
    """Whether the resource is the stand-in this process was started with, on a server that accepts one."""
    stub = address_of(stub_url)
    return app_env in STUB_ENVS and stub is not None and address_of(resource_url) == stub


def instance_problem(host: str, *, environment: str, app_env: str, stub: bool = False) -> str | None:
    """Why this host must not be called from this server, or None. `environment`: what the configuration says the
    instance is (`sandbox` or `production`); `app_env`: the server this process runs on."""
    looks_safe = bool(SAFE_HOST.search(host or "")) or (stub and app_env in STUB_ENVS)
    if not host:
        return "erp_host_missing"
    if app_env != PRODUCTION_ENV and not looks_safe:
        return "erp_host_not_a_sandbox"
    if environment == "sandbox" and not looks_safe:
        return "erp_host_not_a_sandbox"
    if environment == "production" and looks_safe:
        return "erp_host_is_a_sandbox"
    if environment == "production" and app_env != PRODUCTION_ENV:
        return "erp_production_from_another_server"
    return None
