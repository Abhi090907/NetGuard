"""Diagnostic thresholds and the parameters a report is reproducible from.

Reuses the monitoring thresholds (`monitor_latency_warning_ms`,
`monitor_packet_loss_warning_pct`, `monitor_failure_threshold`) instead of
introducing a second definition of "slow" and "lossy". Two independent
definitions would drift, and an operator would then be told that a device is
unhealthy by monitoring and healthy by diagnostics at the same moment.

`as_parameters()` is what makes a report reproducible: it is frozen into
`DiagnosticReport.parameters`, so re-running with those values over the same
stored evidence yields the same findings.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, fields

from app.core.config import Settings


@dataclass(frozen=True, slots=True)
class DiagnosticThresholds:
    """Every knob the rules read, in one immutable snapshot."""

    window_seconds: int = 3600
    min_observations: int = 3
    flap_threshold: int = 3
    correlation_window_seconds: int = 120
    correlation_min_devices: int = 2

    latency_warning_ms: float = 150.0
    packet_loss_warning_pct: float = 20.0
    failure_threshold: int = 3

    def __post_init__(self) -> None:
        if self.window_seconds < 60:
            raise ValueError("window_seconds must be at least 60")
        if self.min_observations < 1:
            raise ValueError("min_observations must be at least 1")
        if self.flap_threshold < 2:
            raise ValueError("flap_threshold must be at least 2")
        if self.correlation_min_devices < 2:
            raise ValueError("correlation_min_devices must be at least 2")
        if self.correlation_window_seconds < 1:
            raise ValueError("correlation_window_seconds must be positive")
        if self.latency_warning_ms <= 0:
            raise ValueError("latency_warning_ms must be positive")
        if not 0 <= self.packet_loss_warning_pct <= 100:
            raise ValueError("packet_loss_warning_pct must be between 0 and 100")
        if self.failure_threshold < 1:
            raise ValueError("failure_threshold must be at least 1")

    @classmethod
    def from_settings(
        cls, settings: Settings, *, window_seconds: int | None = None
    ) -> DiagnosticThresholds:
        return cls(
            window_seconds=window_seconds or settings.diagnostics_window_seconds,
            min_observations=settings.diagnostics_min_observations,
            flap_threshold=settings.diagnostics_flap_threshold,
            correlation_window_seconds=settings.diagnostics_correlation_window_seconds,
            correlation_min_devices=settings.diagnostics_correlation_min_devices,
            latency_warning_ms=settings.monitor_latency_warning_ms,
            packet_loss_warning_pct=settings.monitor_packet_loss_warning_pct,
            failure_threshold=settings.monitor_failure_threshold,
        )

    def as_parameters(self) -> dict[str, object]:
        """JSON-safe snapshot, stable-ordered so reports diff cleanly."""
        return {key: value for key, value in sorted(asdict(self).items())}

    @classmethod
    def from_parameters(cls, parameters: dict[str, object]) -> DiagnosticThresholds:
        """Rebuild thresholds from a stored report, for reproduction.

        Unknown keys are ignored so a report written by a newer version can still
        be replayed by an older one, and missing keys fall back to the dataclass
        defaults rather than failing the whole reproduction.
        """
        allowed = {field.name for field in fields(cls)}
        values = {
            key: value for key, value in parameters.items() if key in allowed
        }
        return cls(**values)  # type: ignore[arg-type]
