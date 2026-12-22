"""Thresholds that decide when evidence becomes an event.

Kept as a value object rather than read from settings at each comparison, so a
cycle evaluates every target against one consistent snapshot and tests can pass
explicit thresholds without touching the environment.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.core.config import Settings


@dataclass(frozen=True, slots=True)
class MonitoringThresholds:
    """When to report a condition, and when to consider it cleared."""

    latency_warning_ms: float = 150.0
    packet_loss_warning_pct: float = 20.0
    failure_threshold: int = 3
    recovery_threshold: int = 1

    def __post_init__(self) -> None:
        if self.failure_threshold < 1:
            raise ValueError("failure_threshold must be at least 1")
        if self.recovery_threshold < 1:
            raise ValueError("recovery_threshold must be at least 1")
        if self.latency_warning_ms <= 0:
            raise ValueError("latency_warning_ms must be positive")
        if not 0 <= self.packet_loss_warning_pct <= 100:
            raise ValueError("packet_loss_warning_pct must be between 0 and 100")

    @classmethod
    def from_settings(cls, settings: Settings) -> MonitoringThresholds:
        return cls(
            latency_warning_ms=settings.monitor_latency_warning_ms,
            packet_loss_warning_pct=settings.monitor_packet_loss_warning_pct,
            failure_threshold=settings.monitor_failure_threshold,
            recovery_threshold=settings.monitor_recovery_threshold,
        )


__all__ = ["MonitoringThresholds"]
