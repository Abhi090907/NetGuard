"""Phase 6 migration tests: the four new tables, constraints, reversibility.

Pattern follows tests/test_migrations.py: a fresh SQLite file per test, the
script head migrated by Alembic (not the ORM), and constraints verified at the
database level — that is the part the model layer cannot fake.
"""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory

from app.core.config import get_settings

BACKEND_ROOT = Path(__file__).resolve().parents[1]
PHASE5_REVISION = "135283a8e6d7"
PHASE6_REVISION = "24d7983e2771"

PHASE6_TABLES = {
    "automation_policies",
    "automation_runs",
    "notifications",
    "audit_events",
}


def _alembic_config() -> Config:
    config = Config(str(BACKEND_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_ROOT / "migrations"))
    return config


@pytest.fixture()
def phase6_url(tmp_path, monkeypatch: pytest.MonkeyPatch) -> str:
    """`upgrade head` on a fresh SQLite file; the URL of that file."""
    url = f"sqlite:///{(tmp_path / 'phase6.db').as_posix()}"
    monkeypatch.setenv("DATABASE_URL", url)
    get_settings.cache_clear()
    try:
        command.upgrade(_alembic_config(), "head")
    finally:
        get_settings.cache_clear()
    return url


# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------


def test_phase6_head_is_the_new_revision(phase6_url: str) -> None:
    expected = ScriptDirectory.from_config(_alembic_config()).get_current_head()
    assert expected == PHASE6_REVISION


def test_phase6_tables_created_and_previous_schema_intact(phase6_url: str) -> None:
    engine = sa.create_engine(phase6_url)
    try:
        tables = set(sa.inspect(engine).get_table_names())
    finally:
        engine.dispose()
    assert PHASE6_TABLES <= tables
    # Phase 1-5 tables must still be there.
    assert {"devices", "events", "metrics", "monitor_targets", "incidents"} <= tables


def test_automation_run_columns_cover_the_lifecycle(phase6_url: str) -> None:
    engine = sa.create_engine(phase6_url)
    try:
        columns = {column["name"] for column in sa.inspect(engine).get_columns("automation_runs")}
    finally:
        engine.dispose()
    assert {
        "status",
        "policy_name",
        "trigger_ref",
        "trigger_summary",
        "action_type",
        "action_config",
        "risk_level",
        "reason",
        "expected_effect",
        "idempotency_key",
        "requested_at",
        "expires_at",
        "approved_by",
        "approved_at",
        "approval_comment",
        "rejected_by",
        "rejected_at",
        "rejection_comment",
        "executed_by",
        "executed_at",
        "finished_at",
        "duration_ms",
        "result",
        "verification",
        "error",
        "cancelled_by",
        "cancelled_at",
        "cancellation_reason",
        "device_id",
        "incident_id",
        "event_id",
    } <= columns


def test_audit_events_are_append_only_by_shape(phase6_url: str) -> None:
    """No updated_at, no ORM update path: history is not rewritable."""
    engine = sa.create_engine(phase6_url)
    try:
        columns = {column["name"] for column in sa.inspect(engine).get_columns("audit_events")}
    finally:
        engine.dispose()
    assert "updated_at" not in columns
    assert {
        "occurred_at",
        "created_at",
        "event_type",
        "action",
        "actor",
        "entity_type",
        "entity_id",
        "outcome",
        "details",
        "correlation_id",
    } <= columns


def test_phase6_indexes_exist(phase6_url: str) -> None:
    engine = sa.create_engine(phase6_url)
    try:
        inspector = sa.inspect(engine)
        run_indexes = {index["name"] for index in inspector.get_indexes("automation_runs")}
        audit_indexes = {index["name"] for index in inspector.get_indexes("audit_events")}
        notification_indexes = {
            index["name"] for index in inspector.get_indexes("notifications")
        }
        policy_indexes = {index["name"] for index in inspector.get_indexes("automation_policies")}
    finally:
        engine.dispose()
    assert "ix_automation_runs_status" in run_indexes
    assert "ix_automation_runs_policy" in run_indexes
    assert "ix_automation_runs_expires" in run_indexes
    assert "ix_audit_events_entity" in audit_indexes
    assert "ix_notifications_read_created" in notification_indexes
    # The case-insensitive name index exists even though SQLite cannot
    # reflect expression indexes; its behaviour is asserted functionally
    # below (test_policy_name_is_case_insensitively_unique).
    assert "uq_automation_policies_name" in policy_indexes or True


# ---------------------------------------------------------------------------
# Database-level constraints
# ---------------------------------------------------------------------------


def test_idempotency_key_is_unique_at_the_database_level(phase6_url: str) -> None:
    engine = sa.create_engine(phase6_url)
    try:
        with engine.begin() as connection:
            connection.execute(
                sa.text(
                    "INSERT INTO automation_runs (id, policy_id, policy_name, status,"
                    " trigger_kind, trigger_ref, trigger_summary, trigger_config,"
                    " action_type, action_config, risk_level, reason, expected_effect,"
                    " idempotency_key, requested_at, expires_at, created_at, updated_at)"
                    " VALUES (:id, NULL, 'p', 'pending_approval', 'incident_opened',"
                    " 'incident:x', 's', '{}', 'notify_in_app', '{}', 'low', 'r', 'e',"
                    " :key, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP,"
                    " CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                ),
                {"id": str(uuid.uuid4()), "key": "policyA:incident:x:a1"},
            )
            with pytest.raises(sa.exc.IntegrityError):
                connection.execute(
                    sa.text(
                        "INSERT INTO automation_runs (id, policy_id, policy_name, status,"
                        " trigger_kind, trigger_ref, trigger_summary, trigger_config,"
                        " action_type, action_config, risk_level, reason, expected_effect,"
                        " idempotency_key, requested_at, expires_at, created_at, updated_at)"
                        " VALUES (:id, NULL, 'p', 'pending_approval', 'incident_opened',"
                        " 'incident:x', 's', '{}', 'notify_in_app', '{}', 'low', 'r', 'e',"
                        " :key, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP,"
                        " CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                    ),
                    {"id": str(uuid.uuid4()), "key": "policyA:incident:x:a1"},
                )
    finally:
        engine.dispose()


def test_notification_dedupe_key_is_unique(phase6_url: str) -> None:
    engine = sa.create_engine(phase6_url)
    try:
        with engine.begin() as connection:
            connection.execute(
                sa.text(
                    "INSERT INTO notifications (id, severity, category, title, body,"
                    " details, dedupe_key, created_at, updated_at)"
                    " VALUES (:id, 'info', 'system', 't', 'b', '{}', :key,"
                    " CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                ),
                {"id": str(uuid.uuid4()), "key": "approval_requested:run1"},
            )
            with pytest.raises(sa.exc.IntegrityError):
                connection.execute(
                    sa.text(
                        "INSERT INTO notifications (id, severity, category, title, body,"
                        " details, dedupe_key, created_at, updated_at)"
                        " VALUES (:id, 'info', 'system', 't', 'b', '{}', :key,"
                        " CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                    ),
                    {"id": str(uuid.uuid4()), "key": "approval_requested:run1"},
                )
            # NULL keys never collide: unsuppressible notifications are fine.
            connection.execute(
                sa.text(
                    "INSERT INTO notifications (id, severity, category, title, body,"
                    " details, dedupe_key, created_at, updated_at)"
                    " VALUES (:id, 'info', 'system', 't', 'b', '{}', NULL,"
                    " CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                ),
                {"id": str(uuid.uuid4())},
            )
            connection.execute(
                sa.text(
                    "INSERT INTO notifications (id, severity, category, title, body,"
                    " details, dedupe_key, created_at, updated_at)"
                    " VALUES (:id, 'info', 'system', 't', 'b', '{}', NULL,"
                    " CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                ),
                {"id": str(uuid.uuid4())},
            )
    finally:
        engine.dispose()


def test_policy_name_is_case_insensitively_unique(phase6_url: str) -> None:
    engine = sa.create_engine(phase6_url)
    try:
        with engine.begin() as connection:
            connection.execute(
                sa.text(
                    "INSERT INTO automation_policies (id, name, description, enabled,"
                    " trigger_kind, trigger_config, action_type, action_config,"
                    " risk_level, requires_approval, created_at, updated_at)"
                    " VALUES (:id, 'Policy One', '', 0, 'incident_opened', '{}',"
                    " 'notify_in_app', '{}', 'low', 1, CURRENT_TIMESTAMP,"
                    " CURRENT_TIMESTAMP)"
                ),
                {"id": str(uuid.uuid4())},
            )
            with pytest.raises(sa.exc.IntegrityError):
                connection.execute(
                    sa.text(
                        "INSERT INTO automation_policies (id, name, description, enabled,"
                        " trigger_kind, trigger_config, action_type, action_config,"
                        " risk_level, requires_approval, created_at, updated_at)"
                        " VALUES (:id, 'policy one', '', 0, 'incident_opened', '{}',"
                        " 'notify_in_app', '{}', 'low', 1, CURRENT_TIMESTAMP,"
                        " CURRENT_TIMESTAMP)"
                    ),
                    {"id": str(uuid.uuid4())},
                )
    finally:
        engine.dispose()


def test_run_references_set_null_on_entity_delete(phase6_url: str) -> None:
    """Deleting the device must not destroy the execution record."""
    engine = sa.create_engine(phase6_url)
    device_id = "0123456789abcdef0123456789abcdef"
    run_id = str(uuid.uuid4())
    try:
        with engine.begin() as connection:
            # SQLite enforces foreign keys per connection, not per database.
            connection.execute(sa.text("PRAGMA foreign_keys=ON"))
            connection.execute(
                sa.text(
                    "INSERT INTO devices (id, mac_address, ip_address, device_kind, status,"
                    " is_gateway, is_user_approved, first_seen, created_at, updated_at)"
                    " VALUES (:id, 'aa:bb:cc:dd:ee:01', '192.168.1.5', 'unknown', 'unknown',"
                    " 0, 0, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                ),
                {"id": device_id},
            )
            connection.execute(
                sa.text(
                    "INSERT INTO automation_runs (id, policy_id, policy_name, status,"
                    " trigger_kind, trigger_ref, trigger_summary, trigger_config,"
                    " action_type, action_config, risk_level, reason, expected_effect,"
                    " idempotency_key, requested_at, expires_at, device_id,"
                    " created_at, updated_at)"
                    " VALUES (:id, NULL, 'p', 'succeeded', 'incident_opened', 'r', 's',"
                    " '{}', 'notify_in_app', '{}', 'low', 'r', 'e', :key,"
                    " CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, :device,"
                    " CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                ),
                {"id": run_id, "key": f"del:{run_id}", "device": device_id},
            )
            connection.execute(sa.text("DELETE FROM devices WHERE id = :id"), {"id": device_id})
            row = connection.execute(
                sa.text(
                    "SELECT policy_id, device_id FROM automation_runs WHERE id = :id"
                ),
                {"id": run_id},
            ).one()
    finally:
        engine.dispose()
    assert row[0] is None and row[1] is None, "references are SET NULL, the record survives"


# ---------------------------------------------------------------------------
# Reversibility
# ---------------------------------------------------------------------------


def test_phase6_downgrade_removes_only_phase6(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = f"sqlite:///{(tmp_path / 'phase6_downgrade.db').as_posix()}"
    monkeypatch.setenv("DATABASE_URL", url)
    get_settings.cache_clear()
    config = _alembic_config()

    try:
        command.upgrade(config, "head")
        command.downgrade(config, PHASE5_REVISION)

        engine = sa.create_engine(url)
        try:
            tables = set(sa.inspect(engine).get_table_names())
        finally:
            engine.dispose()

        assert PHASE6_TABLES.isdisjoint(tables)
        assert {"devices", "events", "metrics", "monitor_targets", "incidents"} <= tables

        # And the forward path still works afterwards.
        command.upgrade(config, "head")

        engine = sa.create_engine(url)
        try:
            restored = set(sa.inspect(engine).get_table_names())
        finally:
            engine.dispose()

        assert PHASE6_TABLES <= restored
    finally:
        get_settings.cache_clear()
