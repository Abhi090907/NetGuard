"""Response models for health and readiness."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class HealthResponse(BaseModel):
    """Liveness contract. Kept intentionally minimal and stable."""

    status: Literal["healthy"] = "healthy"
    service: str = "netguard"


class ComponentStatus(BaseModel):
    status: Literal["up", "down"]
    detail: str | None = None


class ReadinessResponse(BaseModel):
    """Readiness proof: the process is up *and* its dependencies respond."""

    status: Literal["ready", "degraded"]
    service: str
    version: str
    environment: str
    database: ComponentStatus
    discovered_partitions: int = Field(
        default=0, description="Configured domains of monitoring (collectors) known to the API."
    )
