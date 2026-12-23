"""Shared pytest fixtures.

Every fixture here is hermetic: a throwaway SQLite database in pytest's tmp
directory, no network access, no dependence on Docker or PostgreSQL. Tests must
never touch a real network device, and must never depend on a shared database
that another test could mutate.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.database import session as db_session
from app.database.session import build_engine
from app.main import create_app
from app.models import Base, Device

FIXTURES_DIR = Path(__file__).parent / "fixtures"


@pytest.fixture()
def settings(tmp_path: Path) -> Settings:
    """Test settings bound to a private, temporary SQLite file.

    Discovery is disabled by default here, mirroring the shipped default. Tests
    that need it opt in explicitly.
    """
    db_file = (tmp_path / "netguard_test.db").as_posix()
    return Settings(
        _env_file=None,
        app_env="test",
        app_secret="test-secret-not-used-outside-tests",
        database_url=f"sqlite:///{db_file}",
        log_level="WARNING",
        log_format="console",
        network_cidr="",
        discovery_mode="disabled",
    )


@pytest.fixture()
def engine(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Iterator[Engine]:
    """Point the app's engine factory at the test database, then build it.

    `get_settings` is patched inside the session module so that the FastAPI
    readiness probe and any service code resolve to the same temporary database
    the test is using.
    """
    monkeypatch.setattr(db_session, "get_settings", lambda: settings)
    db_session.reset_engine_cache()

    test_engine = build_engine(settings)
    Base.metadata.create_all(test_engine)

    yield test_engine

    test_engine.dispose()
    db_session.reset_engine_cache()


@pytest.fixture()
def db(engine: Engine) -> Iterator[Session]:
    """A session for direct model-level assertions."""
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)
    session = factory()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture()
def make_client(
    engine: Engine, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> Iterator[object]:
    """Factory building API clients with per-test settings.

    Routes resolve settings through their own module-level `get_settings`, so the
    patch has to happen there. Each client is entered as a context manager so the
    application lifespan (startup checks) actually runs.
    """
    stack = contextlib.ExitStack()

    def _make(**overrides: object) -> TestClient:
        merged = settings.model_copy(update=overrides)
        monkeypatch.setattr("app.api.routes.discovery.get_settings", lambda: merged)
        monkeypatch.setattr("app.api.routes.health.get_settings", lambda: merged)
        monkeypatch.setattr("app.api.routes.monitoring.get_settings", lambda: merged)
        monkeypatch.setattr("app.api.routes.diagnostics.get_settings", lambda: merged)
        # Phase 6 route modules resolve settings through the same pattern.
        monkeypatch.setattr("app.api.routes.automations.get_settings", lambda: merged)
        monkeypatch.setattr("app.api.routes.approvals.get_settings", lambda: merged)
        monkeypatch.setattr("app.api.routes.notifications.get_settings", lambda: merged)
        app = create_app(merged)
        return stack.enter_context(TestClient(app))

    try:
        yield _make
    finally:
        stack.close()


@pytest.fixture()
def client(make_client) -> TestClient:  # noqa: ANN001
    """API client with discovery disabled (the shipped default)."""
    return make_client()


@pytest.fixture()
def simulated_client(make_client) -> TestClient:  # noqa: ANN001
    """API client with discovery in simulated mode (fixture data, no network)."""
    return make_client(discovery_mode="simulated", discovery_fixture="")


@pytest.fixture()
def monitoring_client(make_client) -> TestClient:  # noqa: ANN001
    """API client with SIMULATED monitoring: scripted results, zero network I/O.

    `monitor_implicit_icmp` stays at its shipped default so tests exercise the
    path a real deployment takes.
    """
    return make_client(monitoring_mode="simulated", monitoring_scheduler_enabled=False)


@pytest.fixture()
def make_device(db: Session):  # noqa: ANN001, ANN201
    """Create an inventory device with a deterministic MAC derived from its IP.

    Monitoring never creates devices, so tests have to seed the inventory the way
    discovery would.
    """

    def _make(
        ip: str = "192.168.1.10",
        *,
        hostname: str | None = None,
        is_gateway: bool = False,
        mac: str | None = None,
    ) -> Device:
        octets = [int(part) for part in ip.split(".")]
        derived_mac = mac or "aa:bb:cc:{:02x}:{:02x}:{:02x}".format(*octets[-3:])
        device = Device(
            mac_address=derived_mac,
            ip_address=ip,
            hostname=hostname,
            is_gateway=is_gateway,
        )
        db.add(device)
        db.commit()
        return device

    return _make
