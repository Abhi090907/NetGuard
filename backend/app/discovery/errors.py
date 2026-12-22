"""Discovery-specific exceptions.

Kept separate from HTTP concerns so the discovery layer stays usable from a
background collector, where there is no request to translate an exception into
a status code.
"""

from __future__ import annotations


class DiscoveryError(Exception):
    """Base class for anything that stops a scan from producing a result."""


class DiscoveryDisabledError(DiscoveryError):
    """Discovery is switched off, or not authorised for any network.

    Carries a human-readable reason, because "409" on its own tells an operator
    nothing about which setting to change.
    """

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class DiscoveryParseError(DiscoveryError):
    """A scanner produced output that could not be parsed."""


class ScanFailedError(DiscoveryError):
    """A scanner ran but did not complete successfully."""
