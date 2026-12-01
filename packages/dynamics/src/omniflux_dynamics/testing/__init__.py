# Copyright (c) 2026 Anexa Digital. Proprietary and confidential; see LICENSE.
"""A Dynamics 365 F&O in memory, for tests and for the stand-in of test servers."""

from omniflux_dynamics.testing.stub import DynamicsStub, Fault, matches

__all__ = ["DynamicsStub", "Fault", "matches"]
