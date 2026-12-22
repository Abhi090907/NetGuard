"""Device inventory endpoints."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.database.session import get_db
from app.models import Device, DeviceKind, DeviceStatus
from app.schemas.device import DeviceListResponse, DeviceRead
from app.services.discovery import list_devices

router = APIRouter(prefix="/devices", tags=["devices"])
logger = get_logger(__name__)


@router.get(
    "",
    response_model=DeviceListResponse,
    summary="List devices in the inventory",
)
def list_devices_endpoint(
    status_filter: DeviceStatus | None = Query(
        default=None, alias="status", description="Filter by observed status"
    ),
    kind: DeviceKind | None = Query(default=None, description="Filter by inferred kind"),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    session: Session = Depends(get_db),
) -> DeviceListResponse:
    devices, total = list_devices(
        session,
        status=status_filter,
        kind=kind,
        limit=limit,
        offset=offset,
    )

    return DeviceListResponse(
        total=total,
        count=len(devices),
        limit=limit,
        offset=offset,
        items=[DeviceRead.model_validate(device) for device in devices],
    )


@router.get(
    "/{device_id}",
    response_model=DeviceRead,
    summary="Device detail",
    responses={404: {"description": "No device with that id"}},
)
def get_device(device_id: uuid.UUID, session: Session = Depends(get_db)) -> DeviceRead:
    device = session.get(Device, device_id)
    if device is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"device {device_id} not found",
        )
    return DeviceRead.model_validate(device)
