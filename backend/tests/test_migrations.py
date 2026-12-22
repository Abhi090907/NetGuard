"""Migration tests.

These prove the Alembic revision is not decorative: it must create the schema on
a database that starts empty, and it must be reversible.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config

from app.core.config import get_settings

BACKEND_ROOT = Path(__file__).resolve().parents[1]


def _alembic_config() -> Config:
    config = Config(str(BACKEND_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_ROOT / "migrations"))
    return config


@pytest.fixture()
def migrated_url(tmp_path, monkeypatch: pytest.MonkeyPatch) -> str:
    """Run `upgrade head` against a fresh SQLite file and yield its URL."""
    db_path = (tmp_path / "migrated.db").as_posix()
    url = f"sqlite:///{db_path}"

    monkeypatch.setenv("DATABASE_URL", url)
    # env.py reads the URL through application settings, which is cached.
    get_settings.cache_clear()
    try:
        command.upgrade(_alembic_config(), "head")
    finally:
        get_settings.cache_clear()

    return url


def test_upgrade_creates_the_full_schema(migrated_url: str) -> None:
    engine = sa.create_engine(migrated_url)
    try:
        tables = set(sa.inspect(engine).get_table_names())
    finally:
        engine.dispose()

    assert {"devices", "events", "metrics"} <= tables
    assert "alembic_version" in tables


def test_upgrade_records_the_revision(migrated_url: str) -> None:
    engine = sa.create_engine(migrated_url)
    try:
        with engine.connect() as connection:
            version = connection.execute(
                sa.text("SELECT version_num FROM alembic_version")
            ).scalar()
    finally:
        engine.dispose()

    assert version == "ff39667b9e5c"


def test_expected_indexes_exist(migrated_url: str) -> None:
    """Query paths the diagnostic engine depends on must be indexed."""
    engine = sa.create_engine(migrated_url)
    try:
        inspector = sa.inspect(engine)
        event_indexes = {index["name"] for index in inspector.get_indexes("events")}
        metric_indexes = {index["name"] for index in inspector.get_indexes("metrics")}
    finally:
        engine.dispose()

    assert "ix_events_device_occurred" in event_indexes
    assert "ix_events_occurred_at" in event_indexes
    assert "ix_metrics_device_type_time" in metric_indexes


def test_downgrade_removes_the_schema(migrated_url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", migrated_url)
    get_settings.cache_clear()
    try:
        command.downgrade(_alembic_config(), "base")
    finally:
        get_settings.cache_clear()

    engine = sa.create_engine(migrated_url)
    try:
        tables = set(sa.inspect(engine).get_table_names())
    finally:
        engine.dispose()

    assert "devices" not in tables
    assert "events" not in tables
    assert "metrics" not in tables
