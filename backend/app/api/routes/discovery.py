"""Discovery endpoints.

`POST /discovery/scan` runs the scan inline and returns the result. There is no
background worker yet, so returning `202 Accepted` with a scan id would promise
asynchronous behaviour the system does not have. See docs/api.md.

The scan is refused with 409 when the configuration does not authorise one. It
never returns an empty 200 for a scan that did not happen: "no devices" and "we
did not look" are different answers.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.logging import get_logger
from app.core.timeutil import as_aware_utc
from app.database.session import get_db
from app.discovery.errors import DiscoveryDisabledError, DiscoveryError
from app.schemas.discovery import DiscoveryStatusResponse, ObservedHost, ScanResponse
from app.services.discovery import ScanOutcome, discovery_status, run_scan

router = APIRouter(prefix="/discovery", tags=["discovery"])
logger = get_logger(__name__)


def _to_response(outcome: ScanOutcome) -> ScanResponse:
    report = outcome.report
    inventory = outcome.inventory

    return ScanResponse(
        mode=report.mode,
        simulated=report.is_simulated,
        started_at=as_aware_utc(report.started_at),
        finished_at=as_aware_utc(report.finished_at),
        duration_ms=round(report.duration_ms, 1),
        hosts_found=len(report.hosts),
        source_summary=report.source_summary,
        created=[device.id for device in inventory.created],
        updated=[device.id for device in inventory.updated],
        disappeared=[device.id for device in inventory.disappeared],
        hosts=[
            ObservedHost(
                ip_address=host.ip_address,
                mac_address=host.mac_address,
                hostname=host.hostname,
                vendor=host.vendor,
                is_gateway=host.is_gateway,
                source=host.source,
                open_ports=list(host.open_ports),
            )
            for host in report.hosts
        ],
        warnings=list(report.warnings),
    )


@router.get(
    "/status",
    response_model=DiscoveryStatusResponse,
    summary="Discovery posture: mode, authorisation and last scan",
)
def get_discovery_status(session: Session = Depends(get_db)) -> DiscoveryStatusResponse:
    return DiscoveryStatusResponse(**discovery_status(session, get_settings()))


@router.post(
    "/scan",
    response_model=ScanResponse,
    summary="Run one scan and reconcile the inventory",
    responses={
        409: {"description": "Discovery is disabled or not authorised for any network"},
        502: {"description": "The scanner failed (missing binary, timeout, unparsable output)"},
    },
)
def start_scan(session: Session = Depends(get_db)) -> ScanResponse:
    settings = get_settings()

    try:
        outcome = run_scan(session, settings)
    except DiscoveryDisabledError as exc:
        logger.warning("scan refused", extra={"reason": exc.reason})
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=exc.reason,
        ) from exc
    except DiscoveryError as exc:
        # Persist the SCAN_FAILED event before surfacing the error: a failed
        # scan is itself audit-worthy information.
        session.commit()
        logger.error("scan failed", extra={"error": str(exc)})
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc

    session.commit()
    return _to_response(outcome)
