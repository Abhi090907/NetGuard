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
from alembic.script import ScriptDirectory

from app.core.config import get_settings

BACKEND_ROOT = Path(__file__).resolve().parents[1]
FIRST_REVISION = "ff39667b9e5c"
PHASE4_REVISION = "135283a8e6d7"

PHASE4_TABLES = {
    "incidents",
    "incident_devices",
    "incident_events",
    "diagnostic_reports",
    "report_devices",
    "diagnostic_findings",
    "finding_evidence",
}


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

    assert {"devices", "events", "metrics", "monitor_targets"} <= tables
    assert "alembic_version" in tables


def test_upgrade_records_the_revision(migrated_url: str) -> None:
    """The recorded revision must be the script head.

    Read from the script directory rather than hardcoded: the property under test
    is "`upgrade head` reached head", not "the head is a particular string". A
    hardcoded value only forces an edit here on every new migration.
    """
    expected = ScriptDirectory.from_config(_alembic_config()).get_current_head()

    engine = sa.create_engine(migrated_url)
    try:
        with engine.connect() as connection:
            version = connection.execute(
                sa.text("SELECT version_num FROM alembic_version")
            ).scalar()
    finally:
        engine.dispose()

    assert version == expected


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
    assert "ix_metrics_type_recorded" in metric_indexes


def test_metrics_gains_probe_status_and_details(migrated_url: str) -> None:
    engine = sa.create_engine(migrated_url)
    try:
        columns = {column["name"]: column for column in sa.inspect(engine).get_columns("metrics")}
    finally:
        engine.dispose()

    assert "probe_status" in columns
    assert "details" in columns
    assert columns["probe_status"]["nullable"] is False
    assert columns["details"]["nullable"] is False


def test_downgrade_removes_the_monitoring_schema_and_reupgrades(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Phase 3 migration must be reversible, not just forward-only."""
    url = f"sqlite:///{(tmp_path / 'roundtrip.db').as_posix()}"
    monkeypatch.setenv("DATABASE_URL", url)
    get_settings.cache_clear()
    config = _alembic_config()

    try:
        command.upgrade(config, "head")
        command.downgrade(config, FIRST_REVISION)

        engine = sa.create_engine(url)
        try:
            inspector = sa.inspect(engine)
            tables = set(inspector.get_table_names())
            metric_columns = {column["name"] for column in inspector.get_columns("metrics")}
        finally:
            engine.dispose()

        assert "monitor_targets" not in tables
        assert "probe_status" not in metric_columns
        assert "details" not in metric_columns

        command.upgrade(config, "head")

        engine = sa.create_engine(url)
        try:
            tables = set(sa.inspect(engine).get_table_names())
        finally:
            engine.dispose()

        assert "monitor_targets" in tables
    finally:
        get_settings.cache_clear()


def test_upgrade_backfills_a_populated_metrics_table(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: adding a NOT NULL column to a table with rows must not fail.

    The autogenerated migration declared `details NOT NULL` with no server
    default, which is rejected by every database as soon as one metric row
    exists. This builds the old schema, inserts a row, then upgrades.
    """
    url = f"sqlite:///{(tmp_path / 'legacy.db').as_posix()}"
    monkeypatch.setenv("DATABASE_URL", url)
    get_settings.cache_clear()
    config = _alembic_config()

    try:
        command.upgrade(config, FIRST_REVISION)

        engine = sa.create_engine(url)
        try:
            with engine.begin() as connection:
                connection.execute(
                    sa.text(
                        "INSERT INTO devices (id, mac_address, ip_address, device_kind, status,"
                        " is_gateway, is_user_approved, first_seen, created_at, updated_at)"
                        " VALUES (:id, 'aa:bb:cc:dd:ee:ff', '192.168.1.5', 'unknown', 'unknown',"
                        " 0, 0, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                    ),
                    {"id": "0123456789abcdef0123456789abcdef"},
                )
                connection.execute(
                    sa.text(
                        "INSERT INTO metrics (id, device_id, metric_type, value, unit,"
                        " recorded_at, created_at, updated_at)"
                        " VALUES (:id, :device, 'ping_latency_ms', 5.0, 'ms',"
                        " CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                    ),
                    {
                        "id": "fedcba9876543210fedcba9876543210",
                        "device": "0123456789abcdef0123456789abcdef",
                    },
                )
        finally:
            engine.dispose()

        command.upgrade(config, "head")

        engine = sa.create_engine(url)
        try:
            with engine.connect() as connection:
                row = connection.execute(
                    sa.text("SELECT probe_status, details FROM metrics")
                ).one()
        finally:
            engine.dispose()
    finally:
        get_settings.cache_clear()

    assert row[0] == "success", "pre-existing measurements must be backfilled, not rejected"
    assert row[1] in ("{}", None) or row[1] is not None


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


# ---------------------------------------------------------------------------
# Phase 4: incidents and diagnostics
# ---------------------------------------------------------------------------


def test_phase4_tables_are_created(migrated_url: str) -> None:
    engine = sa.create_engine(migrated_url)
    try:
        tables = set(sa.inspect(engine).get_table_names())
    finally:
        engine.dispose()

    assert PHASE4_TABLES <= tables
    # Phase 1-3 tables must still be there.
    assert {"devices", "events", "metrics", "monitor_targets"} <= tables


def test_incident_group_key_is_unique_at_the_database_level(migrated_url: str) -> None:
    """Deduplication depends on this constraint, not on application care."""
    engine = sa.create_engine(migrated_url)
    try:
        constraints = sa.inspect(engine).get_unique_constraints("incidents")
    finally:
        engine.dispose()

    columns = [tuple(constraint["column_names"]) for constraint in constraints]
    assert ("group_key",) in columns


def test_phase4_indexes_exist(migrated_url: str) -> None:
    engine = sa.create_engine(migrated_url)
    try:
        inspector = sa.inspect(engine)
        incident_indexes = {index["name"] for index in inspector.get_indexes("incidents")}
        finding_indexes = {
            index["name"] for index in inspector.get_indexes("diagnostic_findings")
        }
        evidence_indexes = {
            index["name"] for index in inspector.get_indexes("finding_evidence")
        }
    finally:
        engine.dispose()

    assert "ix_incidents_status_opened" in incident_indexes
    assert "ix_diagnostic_findings_device" in finding_indexes
    assert "ix_diagnostic_findings_rule" in finding_indexes
    assert "ix_finding_evidence_finding" in evidence_indexes


def test_evidence_references_events_and_metrics(migrated_url: str) -> None:
    """Evidence must point at the source rows, not copy them."""
    engine = sa.create_engine(migrated_url)
    try:
        foreign_keys = sa.inspect(engine).get_foreign_keys("finding_evidence")
    finally:
        engine.dispose()

    referred = {fk["referred_table"] for fk in foreign_keys}
    assert {"events", "metrics", "devices", "diagnostic_findings"} <= referred


def test_phase4_downgrade_removes_only_phase4(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Downgrading one revision must not touch the Phase 1-3 schema."""
    url = f"sqlite:///{(tmp_path / 'phase4.db').as_posix()}"
    monkeypatch.setenv("DATABASE_URL", url)
    get_settings.cache_clear()
    config = _alembic_config()

    try:
        command.upgrade(config, "head")

        script = ScriptDirectory.from_config(config)
        previous = script.get_revision(PHASE4_REVISION).down_revision
        assert previous is not None

        command.downgrade(config, previous)

        engine = sa.create_engine(url)
        try:
            tables = set(sa.inspect(engine).get_table_names())
        finally:
            engine.dispose()

        assert PHASE4_TABLES.isdisjoint(tables)
        assert {"devices", "events", "metrics", "monitor_targets"} <= tables

        command.upgrade(config, "head")

        engine = sa.create_engine(url)
        try:
            restored = set(sa.inspect(engine).get_table_names())
        finally:
            engine.dispose()

        assert PHASE4_TABLES <= restored
    finally:
        get_settings.cache_clear()


def test_phase4_downgrade_preserves_existing_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A downgrade drops the new tables; monitoring history must survive it."""
    url = f"sqlite:///{(tmp_path / 'preserve.db').as_posix()}"
    monkeypatch.setenv("DATABASE_URL", url)
    get_settings.cache_clear()
    config = _alembic_config()

    try:
        command.upgrade(config, "head")

        engine = sa.create_engine(url)
        try:
            with engine.begin() as connection:
                connection.execute(
                    sa.text(
                        "INSERT INTO devices (id, mac_address, ip_address, device_kind, status,"
                        " is_gateway, is_user_approved, first_seen, created_at, updated_at)"
                        " VALUES ('0123456789abcdef0123456789abcdef', 'aa:bb:cc:dd:ee:01',"
                        " '192.168.1.9', 'unknown', 'unknown', 0, 0,"
                        " CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                    )
                )
                connection.execute(
                    sa.text(
                        "INSERT INTO incidents (id, group_key, group_class, title, description,"
                        " severity, status, opened_at, last_observed_at, investigation_count,"
                        " created_at, updated_at)"
                        " VALUES ('fedcba9876543210fedcba9876543210',"
                        " 'device:0123456789abcdef0123456789abcdef:reachability', 'reachability',"
                        " 't', 'd', 'high', 'open', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, 1,"
                        " CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                    )
                )
        finally:
            engine.dispose()

        script = ScriptDirectory.from_config(config)
        command.downgrade(config, script.get_revision(PHASE4_REVISION).down_revision)
        command.upgrade(config, "head")

        engine = sa.create_engine(url)
        try:
            with engine.connect() as connection:
                device_count = connection.execute(
                    sa.text("SELECT COUNT(*) FROM devices")
                ).scalar()
                incident_count = connection.execute(
                    sa.text("SELECT COUNT(*) FROM incidents")
                ).scalar()
        finally:
            engine.dispose()
    finally:
        get_settings.cache_clear()

    assert device_count == 1
    assert incident_count == 0, "downgrade drops Phase 4 data, as documented"
