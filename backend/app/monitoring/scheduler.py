"""Monitoring scheduler.

One daemon thread, one cycle at a time, one stop event. That is the whole
concurrency model, and it is deliberate: a home network needs a heartbeat, not a
distributed job queue. Redis and Celery would add two moving parts and a new
failure mode in exchange for parallelism this workload does not need.

Guarantees:

* **No overlap.** A cycle holds a non-blocking lock; if the previous one is still
  running the tick is counted as skipped instead of queueing a second cycle. A
  target that hangs therefore delays monitoring rather than multiplying it.
* **No uncontrolled threads.** The thread is created in `start()`, named, and
  joined in `stop()`. Nothing starts at import time.
* **Bounded shutdown.** `stop()` waits for the in-flight cycle up to a timeout and
  reports whether it finished.
"""

from __future__ import annotations

import contextlib
import threading
from datetime import datetime
from typing import Any

from app.core.config import Settings
from app.core.logging import get_logger
from app.core.timeutil import as_aware_utc, utcnow
from app.database.session import get_session_factory
from app.models.enums import ProbeType
from app.monitoring.factory import build_probes
from app.monitoring.models import Probe
from app.monitoring.thresholds import MonitoringThresholds
from app.services.monitoring import CycleResult, run_cycle

logger = get_logger(__name__)

THREAD_NAME = "netguard-monitoring"


class MonitoringScheduler:
    """Periodic monitoring driven by a single background thread."""

    def __init__(
        self,
        settings: Settings,
        *,
        probes: dict[ProbeType, Probe] | None = None,
        thresholds: MonitoringThresholds | None = None,
        session_factory: Any | None = None,
    ) -> None:
        self._settings = settings
        self._thresholds = thresholds or MonitoringThresholds.from_settings(settings)
        self._session_factory = session_factory or get_session_factory
        self._lock = threading.Lock()
        self._cycle_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

        # Probes are built once so a simulated script keeps its cursor across
        # cycles; rebuilding per cycle would restart every scenario at step 0.
        self._probes = probes

        self._cycles_completed = 0
        self._cycles_skipped = 0
        self._cycles_failed = 0
        self._last_cycle_at: datetime | None = None
        self._last_error: str | None = None

    # -- lifecycle ---------------------------------------------------------

    @property
    def is_running(self) -> bool:
        thread = self._thread
        return thread is not None and thread.is_alive()

    def start(self, *, run_immediately: bool = False) -> None:
        """Start the scheduler thread. Idempotent while already running."""
        with self._lock:
            if self.is_running:
                logger.debug("monitoring scheduler already running")
                return

            if self._settings.monitoring_blocker is not None:
                raise RuntimeError(self._settings.monitoring_blocker)

            if self._probes is None:
                self._probes = build_probes(self._settings)

            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._run,
                name=THREAD_NAME,
                daemon=True,
            )
            self._thread.start()

        logger.info(
            "monitoring scheduler started",
            extra={
                "interval_seconds": self._settings.monitor_interval_seconds,
                "mode": self._settings.monitoring_mode,
            },
        )

        if run_immediately:
            # Off the caller's thread: start() must not block on probes.
            threading.Thread(
                target=self.run_once, name=f"{THREAD_NAME}-first", daemon=True
            ).start()

    def stop(self, timeout: float = 10.0) -> bool:
        """Signal shutdown and wait for the thread. Returns True if it exited."""
        self._stop_event.set()
        thread = self._thread

        if thread is None:
            return True

        thread.join(timeout)
        stopped = not thread.is_alive()
        if stopped:
            self._thread = None
            logger.info("monitoring scheduler stopped", extra={"cycles": self._cycles_completed})
        else:
            logger.warning(
                "monitoring scheduler did not stop within timeout",
                extra={"timeout_seconds": timeout},
            )
        return stopped

    # -- work --------------------------------------------------------------

    def _run(self) -> None:
        interval = self._settings.monitor_interval_seconds
        logger.debug("monitoring loop entered", extra={"interval_seconds": interval})

        while not self._stop_event.is_set():
            # Waiting on the event (not sleep) makes shutdown immediate.
            if self._stop_event.wait(interval):
                break
            try:
                self.run_once()
            except Exception:  # noqa: BLE001 - the loop must survive a bad cycle
                logger.exception("monitoring cycle raised; scheduler continues")

        logger.debug("monitoring loop exited")

    def run_once(self) -> CycleResult | None:
        """Run one cycle. Returns None when a previous cycle is still running."""
        if not self._cycle_lock.acquire(blocking=False):
            with self._lock:
                self._cycles_skipped += 1
            logger.warning(
                "monitoring cycle skipped: previous cycle still running",
                extra={"skipped_total": self._cycles_skipped},
            )
            return None

        try:
            session = self._open_session()
            try:
                result = run_cycle(
                    session,
                    self._settings,
                    probes=self._probes,
                    thresholds=self._thresholds,
                    respect_intervals=True,
                )
                session.commit()
            except Exception as exc:
                with contextlib.suppress(Exception):
                    session.rollback()
                self._record_failure(exc)
                raise
            finally:
                with contextlib.suppress(Exception):
                    session.close()
        finally:
            self._cycle_lock.release()

        with self._lock:
            self._cycles_completed += 1
            self._last_cycle_at = utcnow()
            self._last_error = None

        return result

    def _open_session(self):  # noqa: ANN202
        """Open a session, counting the failure if the database is unavailable.

        Session creation happens outside the cycle's own error handling, so it
        needs its own accounting; otherwise a broken database would leave the
        scheduler's state claiming everything is fine.
        """
        try:
            return self._session_factory()
        except Exception as exc:
            self._record_failure(exc)
            raise

    def _record_failure(self, exc: Exception) -> None:
        with self._lock:
            self._cycles_failed += 1
            self._last_error = f"{type(exc).__name__}: {exc}"
        logger.exception("monitoring cycle failed", exc_info=exc)

    def state(self) -> dict[str, Any]:
        """Snapshot for the status endpoint."""
        with self._lock:
            return {
                "enabled": self._settings.monitoring_scheduler_enabled,
                "running": self.is_running,
                "interval_seconds": self._settings.monitor_interval_seconds,
                "cycles_completed": self._cycles_completed,
                "cycles_skipped": self._cycles_skipped,
                "cycles_failed": self._cycles_failed,
                "last_cycle_at": (
                    as_aware_utc(self._last_cycle_at).isoformat()
                    if self._last_cycle_at is not None
                    else None
                ),
                "last_error": self._last_error,
            }


__all__ = ["MonitoringScheduler"]
