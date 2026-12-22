"""Health and readiness endpoints.

`/health` answers "is the process alive" and must never touch the database.
`/health/ready` answers "can this instance actually do its job", and returns 503
when the database is unreachable so a load balancer can drain it.
"""

from __future__ import annotations

from fastapi import APIRouter, Response, status

from app.core.config import get_settings
from app.core.logging import get_logger
from app.database.session import check_database
from app.schemas.health import ComponentStatus, HealthResponse, ReadinessResponse

router = APIRouter(tags=["health"])
logger = get_logger(__name__)


@router.get("/health", response_model=HealthResponse, summary="Liveness probe")
def health() -> HealthResponse:
    return HealthResponse(status="healthy", service="netguard")


@router.get(
    "/health/ready",
    response_model=ReadinessResponse,
    summary="Readiness probe (checks the database)",
    responses={503: {"description": "A dependency is unavailable"}},
)
def readiness(response: Response) -> ReadinessResponse:
    settings = get_settings()
    ok, error = check_database()

    if not ok:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        logger.warning("readiness degraded", extra={"component": "database", "error": error})

    return ReadinessResponse(
        status="ready" if ok else "degraded",
        service=settings.app_name,
        version="0.1.0",
        environment=settings.app_env,
        database=ComponentStatus(status="up" if ok else "down", detail=error),
    )
