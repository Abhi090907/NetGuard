"""Monitoring-specific exceptions."""

from __future__ import annotations


class MonitoringError(Exception):
    """Base class for anything that stops monitoring from producing evidence."""


class MonitoringDisabledError(MonitoringError):
    """Monitoring is switched off, or not authorised for any network."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class UnauthorisedTargetError(MonitoringError):
    """A probe was aimed outside the authorised network.

    Raised at the probe boundary as a second line of defence: configuration is
    validated when targets are created, but a target could still be pointed
    somewhere unexpected by a direct database edit.
    """


class InvalidTargetError(MonitoringError):
    """A target configuration is not usable (missing port, bad URL, unknown probe)."""
