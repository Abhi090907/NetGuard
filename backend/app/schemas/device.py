"""Device inventory response models."""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.models.enums import DeviceKind, DeviceStatus


class DeviceRead(BaseModel):
    """A device as the API exposes it.

    `display_name` is the server's fallback chain (hostname → MAC → IP) so every
    client shows the same label rather than each re-implementing the logic.
    """

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    display_name: str
    mac_address: str | None = None
    ip_address: str | None = None
    hostname: str | None = None
    vendor: str | None = None
    device_kind: DeviceKind
    status: DeviceStatus
    is_gateway: bool
    is_user_approved: bool
    first_seen: datetime
    last_seen: datetime | None = None


class DeviceListResponse(BaseModel):
    total: int = Field(description="Total matching devices, ignoring pagination")
    count: int = Field(description="Number of devices in this response")
    limit: int
    offset: int
    items: list[DeviceRead]
