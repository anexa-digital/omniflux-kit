# Copyright (c) 2026 Anexa Digital. Proprietary and confidential; see LICENSE.
"""Shared by every test of the workspace: async tests run on asyncio through anyio's plugin."""

import pytest


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"
