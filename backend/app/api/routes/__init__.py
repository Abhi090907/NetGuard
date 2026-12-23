"""Versioned API router assembly."""

from __future__ import annotations

from fastapi import APIRouter

from app.api.routes import (
    approvals,
    audit,
    automations,
    devices,
    diagnostics,
    discovery,
    health,
    incidents,
    monitoring,
    notifications,
)

api_router = APIRouter()
api_router.include_router(health.router)
api_router.include_router(devices.router)
api_router.include_router(discovery.router)
api_router.include_router(monitoring.router)
# Device-scoped monitoring reads live under /devices/{id}/... so the inventory
# and its measurements share one path space.
api_router.include_router(monitoring.device_router)
api_router.include_router(incidents.router)
api_router.include_router(diagnostics.router)
# Phase 6: automation, approvals, notifications, audit trail.
api_router.include_router(automations.router)
api_router.include_router(approvals.router)
api_router.include_router(approvals.execution_router)
api_router.include_router(notifications.router)
api_router.include_router(audit.router)

__all__ = ["api_router"]
