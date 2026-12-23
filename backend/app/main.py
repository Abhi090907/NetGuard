"""NetGuard API application factory.

Startup deliberately does **not** fail when the database is unreachable: the
process should come up and report its own degradation through
`/api/v1/health/ready`, which is what a container health check and a human both
need. Silently dying at import time hides the real cause.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse

from app.api.routes import api_router
from app.core.config import Settings, get_settings
from app.core.logging import configure_logging, get_logger
from app.database.session import check_database
from app.monitoring.scheduler import MonitoringScheduler

API_VERSION = "0.1.0"
logger = get_logger("app.main")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings: Settings = app.state.settings

    logger.info(
        "netguard api starting",
        extra={
            "version": API_VERSION,
            "environment": settings.app_env,
            "database": settings.database_url_safe,
            "discovery_ready": settings.discovery_ready,
        },
    )

    blocker = settings.discovery_blocker
    if blocker is not None:
        logger.warning("discovery unavailable", extra={"reason": blocker})
    elif settings.is_simulated_discovery:
        logger.info(
            "discovery running in SIMULATED mode: fixture data only, no network access",
            extra={"fixture": settings.discovery_fixture or "bundled"},
        )
    else:
        logger.info("discovery enabled", extra={"network_cidr": settings.network_cidr})

    ok, error = check_database()
    if ok:
        logger.info("database reachable")
    else:
        logger.warning("database not reachable at startup", extra={"error": error})

    _log_monitoring_posture(settings)
    _log_automation_posture(settings)

    scheduler: MonitoringScheduler | None = None
    if settings.monitoring_scheduler_enabled and settings.monitoring_allowed:
        scheduler = MonitoringScheduler(settings)
        try:
            scheduler.start()
        except RuntimeError as exc:  # configuration refused the scheduler
            logger.warning("monitoring scheduler not started", extra={"reason": str(exc)})
            scheduler = None
    elif settings.monitoring_scheduler_enabled:
        logger.warning(
            "monitoring scheduler requested but monitoring is unavailable",
            extra={"reason": settings.monitoring_blocker},
        )

    app.state.monitoring_scheduler = scheduler

    yield

    if scheduler is not None:
        # Graceful shutdown: the in-flight cycle finishes (probes are bounded by
        # their timeouts) and the thread is joined.
        if not scheduler.stop(timeout=10.0):
            logger.warning("monitoring scheduler did not stop cleanly")

    logger.info("netguard api stopped")


def _log_monitoring_posture(settings: Settings) -> None:
    blocker = settings.monitoring_blocker
    if blocker is not None:
        logger.warning("monitoring unavailable", extra={"reason": blocker})
        return

    if settings.is_simulated_monitoring:
        logger.info(
            "monitoring running in SIMULATED mode: scripted results only, no network access",
            extra={"interval_seconds": settings.monitor_interval_seconds},
        )
    else:
        logger.info(
            "monitoring enabled in LIVE mode",
            extra={
                "network_cidr": settings.network_cidr,
                "interval_seconds": settings.monitor_interval_seconds,
            },
        )

    if not settings.monitoring_scheduler_enabled:
        logger.info("monitoring scheduler disabled; cycles run only when triggered")


def _log_automation_posture(settings: Settings) -> None:
    if not settings.automation_engine_enabled:
        logger.info(
            "automation engine disabled; enabled policies propose nothing until "
            "AUTOMATION_ENGINE_ENABLED=true, and every action still requires "
            "approval plus an explicit execution call"
        )
    else:
        logger.info(
            "automation engine enabled",
            extra={
                "approval_ttl_seconds": settings.automation_approval_ttl_seconds,
            },
        )


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level, settings.log_format)

    app = FastAPI(
        title="NetGuard API",
        summary="Network reliability, diagnostics and automation platform",
        version=API_VERSION,
        lifespan=lifespan,
        docs_url="/docs",
        redoc_url="/redoc",
        openapi_url=f"{settings.api_prefix}/openapi.json",
    )
    app.state.settings = settings

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["*"],
        expose_headers=["X-Request-ID", "X-Process-Time-ms"],
    )

    @app.middleware("http")
    async def request_context(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        """Attach a request id and log one line per request with its duration."""
        request_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex[:12]
        request.state.request_id = request_id
        started = time.perf_counter()

        try:
            response = await call_next(request)
        except Exception:
            elapsed_ms = (time.perf_counter() - started) * 1000
            logger.exception(
                "unhandled exception",
                extra={
                    "request_id": request_id,
                    "method": request.method,
                    "path": request.url.path,
                    "duration_ms": round(elapsed_ms, 1),
                },
            )
            raise

        elapsed_ms = (time.perf_counter() - started) * 1000
        response.headers["X-Request-ID"] = request_id
        response.headers["X-Process-Time-ms"] = f"{elapsed_ms:.1f}"
        logger.info(
            "request",
            extra={
                "request_id": request_id,
                "method": request.method,
                "path": request.url.path,
                "status": response.status_code,
                "duration_ms": round(elapsed_ms, 1),
            },
        )
        return response

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        """Last-resort handler: log with context, return a shape the UI can parse."""
        logger.exception("unhandled error", extra={"path": request.url.path})
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={
                "detail": "internal server error",
                "error_type": type(exc).__name__,
                "request_id": getattr(request.state, "request_id", None),
            },
        )

    app.include_router(api_router, prefix=settings.api_prefix)

    @app.get("/", include_in_schema=False)
    def root() -> RedirectResponse:
        return RedirectResponse(url="/docs")

    return app


app = create_app()
