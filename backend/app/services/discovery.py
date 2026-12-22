"""Discovery orchestration.

The API routes stay thin: they translate HTTP into a call here and translate
domain exceptions back into status codes. Everything that decides *whether* a
scan may run lives in this module, in one place.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.logging import get_logger
from app.discovery.errors import DiscoveryDisabledError, DiscoveryError
from app.discovery.models import ScanReport
from app.discovery.scanners import Scanner, build_scanner
from app.models import Device, DeviceKind, DeviceStatus, Event, EventType, Severity
from app.services.inventory import InventoryOutcome, apply_scan

logger = get_logger(__name__)


@dataclass(slots=True)
class ScanOutcome:
    report: ScanReport
    inventory: InventoryOutcome


def discovery_status(session: Session, settings: Settings) -> dict[str, Any]:
    """Describe the current discovery posture, including why it is blocked."""
    last_scan = session.scalars(
        select(Event)
        .where(Event.event_type == EventType.SCAN_COMPLETED)
        .order_by(Event.occurred_at.desc())
        .limit(1)
    ).first()

    return {
        "mode": settings.discovery_mode,
        "enabled": settings.discovery_allowed,
        "blocker": settings.discovery_blocker,
        "network_cidr": settings.network_cidr or None,
        "simulated": settings.is_simulated_discovery,
        "fixture": settings.discovery_fixture or None,
        "last_scan_at": last_scan.occurred_at if last_scan is not None else None,
        "last_scan_details": last_scan.details if last_scan is not None else None,
    }


def run_scan(
    session: Session,
    settings: Settings,
    scanner: Scanner | None = None,
) -> ScanOutcome:
    """Execute one scan and reconcile the inventory.

    Raises `DiscoveryDisabledError` when the configuration does not authorise a
    scan — that maps to HTTP 409, never to an empty successful result.
    """
    active_scanner = scanner or build_scanner(settings)

    session.add(
        Event(
            event_type=EventType.SCAN_STARTED,
            severity=Severity.INFO,
            source=None,
            message=f"Scan started (mode={active_scanner.mode})",
            details={"mode": active_scanner.mode},
        )
    )
    session.flush()

    try:
        report = active_scanner.scan()
    except DiscoveryDisabledError:
        raise
    except DiscoveryError as exc:
        session.add(
            Event(
                event_type=EventType.SCAN_FAILED,
                severity=Severity.CRITICAL,
                message=f"Scan failed: {exc}",
                details={"mode": active_scanner.mode, "error_type": type(exc).__name__},
            )
        )
        session.flush()
        raise

    inventory = apply_scan(session, report)

    session.add(
        Event(
            event_type=EventType.SCAN_COMPLETED,
            severity=Severity.INFO,
            source=None,
            message=(
                f"Scan completed: {len(report.hosts)} host(s) observed, "
                f"{len(inventory.created)} new, {len(inventory.disappeared)} gone"
            ),
            details={
                "mode": report.mode,
                "simulated": report.is_simulated,
                "hosts_found": len(report.hosts),
                "created": len(inventory.created),
                "updated": len(inventory.updated),
                "disappeared": len(inventory.disappeared),
                "duration_ms": round(report.duration_ms, 1),
                "source_summary": report.source_summary,
                "warnings": list(report.warnings),
            },
        )
    )
    session.flush()

    logger.info(
        "scan finished",
        extra={
            "mode": report.mode,
            "hosts": len(report.hosts),
            # Not "created"/"updated": those are reserved LogRecord attributes
            # and raising a KeyError inside logging would take down the request.
            "devices_created": len(inventory.created),
            "devices_updated": len(inventory.updated),
            "devices_disappeared": len(inventory.disappeared),
        },
    )

    return ScanOutcome(report=report, inventory=inventory)


def list_devices(
    session: Session,
    *,
    status: DeviceStatus | None = None,
    kind: DeviceKind | None = None,
    limit: int = 100,
    offset: int = 0,
) -> tuple[list[Device], int]:
    """Paginated inventory read, ordered by most recently seen.

    The total is counted in SQL rather than by materialising every row: the
    dashboard asks for this on every refresh.
    """
    filters = []
    if status is not None:
        filters.append(Device.status == status)
    if kind is not None:
        filters.append(Device.device_kind == kind)

    total = session.scalar(select(func.count()).select_from(Device).where(*filters)) or 0

    page = session.scalars(
        select(Device)
        .where(*filters)
        .order_by(Device.last_seen.desc().nullslast(), Device.first_seen.desc())
        .limit(limit)
        .offset(offset)
    ).all()

    return list(page), int(total)


__all__ = [
    "DiscoveryDisabledError",
    "ScanOutcome",
    "discovery_status",
    "list_devices",
    "run_scan",
]
