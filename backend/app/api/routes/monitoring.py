"""Monitoring endpoints.

`POST /monitoring/cycle` runs the cycle inside the request and returns the
result: it is synchronous, it says so in the response body (`execution`), and it
returns `200 OK`. Returning `202 Accepted` would imply a background job and a
status endpoint that do not exist.

The scheduler, by contrast, is genuinely background work — its state is reported
through `GET /monitoring/status`.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.logging import get_logger
from app.core.timeutil import as_aware_utc
from app.database.session import get_db
from app.models import MONITORING_EVENT_TYPES, Device, EventType, MetricType
from app.monitoring.errors import InvalidTargetError, MonitoringDisabledError
from app.monitoring.simulated import (
    SimulatedResponse,
    healthy,
    http_error,
    lossy,
    refused,
    slow,
    unreachable,
)
from app.monitoring.thresholds import MonitoringThresholds
from app.schemas.monitoring import (
    CycleRequest,
    CycleResponse,
    DeviceMonitoringSummary,
    EventListResponse,
    EventRead,
    MetricListResponse,
    MetricRead,
    MonitoringConfigResponse,
    MonitoringConfigUpdate,
    MonitoringStatusResponse,
    SimulationOutcome,
    ThresholdsRead,
)
from app.services.monitoring import (
    device_monitoring_summary,
    list_metrics,
    list_monitoring_events,
    monitoring_status,
    run_cycle,
    target_configs,
    upsert_targets,
)

router = APIRouter(prefix="/monitoring", tags=["monitoring"])
device_router = APIRouter(prefix="/devices", tags=["monitoring"])
logger = get_logger(__name__)

_SIMULATION: dict[str, SimulatedResponse] = {
    "ok": healthy(),
    "slow": slow(),
    "lossy": lossy(),
    "unreachable": unreachable(),
    "refused": refused(),
    "http_error": http_error(),
}


def _require_device(session: Session, device_id: uuid.UUID) -> Device:
    device = session.get(Device, device_id)
    if device is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"device {device_id} not found",
        )
    return device


# ---------------------------------------------------------------------------
# Status and configuration
# ---------------------------------------------------------------------------


@router.get(
    "/status",
    response_model=MonitoringStatusResponse,
    summary="Monitoring posture: mode, scheduler and open conditions",
)
def get_monitoring_status(
    request: Request, session: Session = Depends(get_db)
) -> MonitoringStatusResponse:
    settings = get_settings()
    scheduler = getattr(request.app.state, "monitoring_scheduler", None)
    payload = monitoring_status(
        session,
        settings,
        scheduler=scheduler.state() if scheduler is not None else None,
        thresholds=MonitoringThresholds.from_settings(settings),
    )
    return MonitoringStatusResponse(**payload)


@router.get(
    "/config",
    response_model=MonitoringConfigResponse,
    summary="Effective monitoring configuration, per device",
)
def get_monitoring_config(session: Session = Depends(get_db)) -> MonitoringConfigResponse:
    settings = get_settings()
    thresholds = MonitoringThresholds.from_settings(settings)

    return MonitoringConfigResponse(
        mode=settings.monitoring_mode,
        simulated=settings.is_simulated_monitoring,
        enabled=settings.monitoring_allowed,
        blocker=settings.monitoring_blocker,
        interval_seconds=settings.monitor_interval_seconds,
        timeout_ms=settings.monitor_timeout_ms,
        ping_count=settings.monitor_ping_count,
        implicit_icmp=settings.monitor_implicit_icmp,
        thresholds=ThresholdsRead.from_thresholds(thresholds),
        targets=target_configs(session, settings),
    )


@router.patch(
    "/config",
    response_model=MonitoringConfigResponse,
    summary="Create or update per-device monitoring targets",
    responses={
        404: {"description": "Referenced device does not exist"},
        422: {"description": "Invalid target configuration"},
    },
)
def update_monitoring_config(
    payload: MonitoringConfigUpdate, session: Session = Depends(get_db)
) -> MonitoringConfigResponse:
    settings = get_settings()

    try:
        upsert_targets(session, [target.model_dump() for target in payload.targets], settings)
    except InvalidTargetError as exc:
        session.rollback()
        logger.warning("monitoring config rejected", extra={"reason": str(exc)})
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc

    session.commit()
    return get_monitoring_config(session)


# ---------------------------------------------------------------------------
# Manual cycle
# ---------------------------------------------------------------------------


@router.post(
    "/cycle",
    response_model=CycleResponse,
    summary="Run one monitoring cycle synchronously",
    responses={
        409: {"description": "Monitoring is disabled, or simulation overrides were used live"},
        502: {"description": "The cycle could not be persisted"},
    },
)
def trigger_cycle(
    session: Session = Depends(get_db), payload: CycleRequest | None = None
) -> CycleResponse:
    settings = get_settings()
    blocker = settings.monitoring_blocker

    if blocker is not None:
        logger.warning("monitoring cycle refused", extra={"reason": blocker})
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=blocker)

    overrides: dict[str, SimulatedResponse] | None = None
    if payload is not None and payload.simulate:
        if not settings.is_simulated_monitoring:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    "simulate overrides are only accepted while MONITORING_MODE=simulated; "
                    "live monitoring must not report fabricated results"
                ),
            )
        overrides = {
            ip: _SIMULATION[outcome]
            for ip, outcome in payload.simulate.items()
            if outcome in _SIMULATION
        }

    try:
        result = run_cycle(session, settings, overrides=overrides)
    except MonitoringDisabledError as exc:
        session.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=exc.reason) from exc
    except Exception as exc:  # noqa: BLE001 - surfaced as a 502, logged with context
        session.rollback()
        logger.exception("monitoring cycle failed")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"monitoring cycle failed: {type(exc).__name__}: {exc}",
        ) from exc

    session.commit()

    return CycleResponse(
        mode=result.mode,
        simulated=result.simulated,
        started_at=as_aware_utc(result.started_at),
        finished_at=as_aware_utc(result.finished_at),
        duration_ms=round(result.duration_ms, 1),
        targets_total=result.targets_total,
        targets_probed=result.targets_probed,
        targets_skipped=result.targets_skipped,
        probes_succeeded=result.probes_succeeded,
        probes_failed=result.probes_failed,
        probes_errored=result.probes_errored,
        metrics_written=result.metrics_written,
        events=[EventRead.model_validate(event) for event in result.events],
        errors=result.errors,
    )


# ---------------------------------------------------------------------------
# Events
# ---------------------------------------------------------------------------


@router.get(
    "/events",
    response_model=EventListResponse,
    summary="Monitoring events (unreachable, recovered, high latency, ...)",
)
def get_monitoring_events(
    device_id: uuid.UUID | None = Query(default=None),
    event_type: EventType | None = Query(
        default=None, description="Restrict to one monitoring event type"
    ),
    since: datetime | None = Query(default=None),
    until: datetime | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    session: Session = Depends(get_db),
) -> EventListResponse:
    if event_type is not None and event_type not in MONITORING_EVENT_TYPES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                f"{event_type.value} is not a monitoring event type; use "
                "/api/v1/monitoring/events without event_type for all of them"
            ),
        )

    events, total = list_monitoring_events(
        session,
        device_id=device_id,
        event_type=event_type,
        since=since,
        until=until,
        limit=limit,
        offset=offset,
    )

    return EventListResponse(
        total=total,
        count=len(events),
        limit=limit,
        offset=offset,
        items=[EventRead.model_validate(event) for event in events],
    )


# ---------------------------------------------------------------------------
# Device-scoped reads
# ---------------------------------------------------------------------------


@device_router.get(
    "/{device_id}/metrics",
    response_model=MetricListResponse,
    summary="Stored measurements for a device, newest first",
    responses={404: {"description": "No device with that id"}},
)
def get_device_metrics(
    device_id: uuid.UUID,
    metric_type: MetricType | None = Query(default=None),
    since: datetime | None = Query(default=None, description="Inclusive lower bound"),
    until: datetime | None = Query(default=None, description="Inclusive upper bound"),
    limit: int = Query(default=200, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    session: Session = Depends(get_db),
) -> MetricListResponse:
    _require_device(session, device_id)

    if since is not None and until is not None and since > until:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="since must not be later than until",
        )

    metrics, total = list_metrics(
        session,
        device_id,
        metric_type=metric_type,
        since=since,
        until=until,
        limit=limit,
        offset=offset,
    )

    return MetricListResponse(
        device_id=device_id,
        total=total,
        count=len(metrics),
        limit=limit,
        offset=offset,
        items=[MetricRead.model_validate(metric) for metric in metrics],
    )


@device_router.get(
    "/{device_id}/monitoring",
    response_model=DeviceMonitoringSummary,
    summary="Availability, latency and loss statistics for a device",
    responses={404: {"description": "No device with that id"}},
)
def get_device_monitoring(
    device_id: uuid.UUID,
    window_seconds: int = Query(default=3600, ge=60, le=604_800),
    session: Session = Depends(get_db),
) -> DeviceMonitoringSummary:
    device = _require_device(session, device_id)
    settings = get_settings()

    summary = device_monitoring_summary(
        session,
        device,
        window_seconds=window_seconds,
        thresholds=MonitoringThresholds.from_settings(settings),
    )
    return DeviceMonitoringSummary(**summary)


__all__ = ["SimulationOutcome", "device_router", "router"]
