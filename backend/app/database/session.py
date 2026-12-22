"""Database engine, session factory and FastAPI dependency.

One engine per process, created lazily so that importing the application does
not open sockets. PostgreSQL is the target; SQLite is supported because the test
suite uses it and because it lets a developer run the API before containers are
up. Both paths run the same SQLAlchemy models and the same Alembic migrations.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache

import sqlalchemy as sa
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import Settings, get_settings
from app.core.logging import get_logger

logger = get_logger(__name__)

_MEMORY_SQLITE_MARKERS = ("sqlite:///:memory:", "sqlite://")


def _is_sqlite(url: str) -> bool:
    return url.startswith("sqlite")


def build_engine(settings: Settings) -> Engine:
    """Create an engine appropriate for the configured backend."""
    url = settings.database_url

    if _is_sqlite(url):
        connect_args: dict[str, object] = {}
        engine_kwargs: dict[str, object] = {"pool_pre_ping": False, "future": True}

        if url in _MEMORY_SQLITE_MARKERS or ":memory:" in url:
            # A memory database lives inside one connection; every session must
            # share it or tests would each see an empty database.
            engine_kwargs["poolclass"] = StaticPool
            engine_kwargs["connect_args"] = {"check_same_thread": False}
        else:
            connect_args["check_same_thread"] = False
            engine_kwargs["connect_args"] = connect_args

        engine = sa.create_engine(url, echo=settings.db_echo, **engine_kwargs)

        # Enforce foreign keys, which SQLite disables by default.
        @sa.event.listens_for(engine, "connect")
        def _enable_sqlite_fks(dbapi_connection, _record) -> None:  # noqa: ANN001
            if isinstance(dbapi_connection, sqlite3.Connection):
                cursor = dbapi_connection.cursor()
                cursor.execute("PRAGMA foreign_keys=ON")
                cursor.close()

        return engine

    return sa.create_engine(
        url,
        echo=settings.db_echo,
        pool_pre_ping=settings.db_pool_pre_ping,
        pool_size=settings.db_pool_size,
        pool_recycle=1800,
        future=True,
    )


@lru_cache(maxsize=1)
def get_engine() -> Engine:
    settings = get_settings()
    logger.info("database engine created", extra={"url": settings.database_url_safe})
    return build_engine(settings)


@lru_cache(maxsize=1)
def get_session_factory() -> sessionmaker[Session]:
    return sessionmaker(
        bind=get_engine(),
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
        future=True,
    )


def get_db() -> Iterator[Session]:
    """FastAPI dependency yielding a request-scoped session.

    The session is rolled back and closed on the way out; a failure inside a
    request must never leave a transaction half-applied.
    """
    session = get_session_factory()()
    try:
        yield session
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


@contextmanager
def session_scope() -> Iterator[Session]:
    """Session for background workers, which have no request to hang off."""
    session = get_session_factory()()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def check_database() -> tuple[bool, str | None]:
    """Ping the database. Returns (ok, error_message)."""
    try:
        with get_engine().connect() as connection:
            connection.execute(sa.text("SELECT 1"))
        return True, None
    except Exception as exc:  # noqa: BLE001 - reported, not swallowed
        return False, f"{type(exc).__name__}: {exc}"


def reset_engine_cache() -> None:
    """Drop cached engine/factory. Used by tests when swapping the database."""
    get_engine.cache_clear()
    get_session_factory.cache_clear()
