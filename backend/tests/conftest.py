"""Shared pytest fixtures.

Every fixture here is hermetic: a throwaway SQLite database in pytest's tmp
directory, no network access, no dependence on Docker or PostgreSQL. Tests must
never touch a real network device, and must never depend on a shared database
that another test could mutate.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.database import session as db_session
from app.database.session import build_engine
from app.main import create_app
from app.models import Base


@pytest.fixture()
def settings(tmp_path) -> Settings:
    """Test settings bound to a private, temporary SQLite file."""
    db_file = (tmp_path / "netguard_test.db").as_posix()
    return Settings(
        _env_file=None,
        app_env="test",
        app_secret="test-secret-not-used-outside-tests",
        database_url=f"sqlite:///{db_file}",
        log_level="WARNING",
        log_format="console",
        network_cidr="",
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
def client(
    engine: Engine, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> Iterator[TestClient]:
    """API client with the application wired to the test database."""
    monkeypatch.setattr("app.api.routes.health.get_settings", lambda: settings)
    app = create_app(settings)
    with TestClient(app) as test_client:
        yield test_client
