"""Versioned API router assembly."""

from __future__ import annotations

from fastapi import APIRouter

from app.api.routes import devices, diagnostics, discovery, health, incidents, monitoring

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

__all__ = ["api_router"]
