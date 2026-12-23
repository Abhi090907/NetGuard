"""Notification and provider-status API models."""

from __future__ import annotations

import uuid
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.models.enums import NotificationCategory, Severity
from app.schemas.common import UTCDateTime


class NotificationRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    severity: Severity
    category: NotificationCategory
    title: str
    body: str
    read_at: UTCDateTime | None = None
    details: dict[str, Any]
    device_id: uuid.UUID | None = None
    incident_id: uuid.UUID | None = None
    event_id: uuid.UUID | None = None
    automation_run_id: uuid.UUID | None = None
    created_at: UTCDateTime

    @property
    def is_read(self) -> bool:
        return self.read_at is not None


class NotificationListResponse(BaseModel):
    total: int
    count: int
    limit: int
    offset: int
    unread: int = Field(
        default=0,
        description="Unread count across the whole notification center, for the bell badge.",
    )
    items: list[NotificationRead]


class MarkAllReadResponse(BaseModel):
    marked: int
    remaining_unread: int = 0


class NotificationSummaryResponse(BaseModel):
    """Cheap read for the topbar bell: how many are unread, and by severity."""

    unread: int
    by_severity: dict[str, int]


class ProviderStatusRead(BaseModel):
    provider: str
    kind: str
    configured: bool
    enabled: bool
    status: str
    detail: str


class ProviderStatusResponse(BaseModel):
    """Honest inventory of notification channels.

    Phase 6: only `in_app` is enabled. The others show their configuration
    state without ever claiming a live connection.
    """

    providers: list[ProviderStatusRead]
    phase_note: str = (
        "External channels are declared as interfaces but unconfigured and "
        "disabled in Phase 6: no email, message or webhook leaves this machine."
    )
