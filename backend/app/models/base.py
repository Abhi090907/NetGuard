"""Declarative base and shared column helpers."""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.core.timeutil import utcnow


class Base(DeclarativeBase):
    """Single declarative base for every NetGuard model."""

    type_annotation_map = {
        uuid.UUID: sa.Uuid(),
        str: sa.String(255),
        datetime: sa.DateTime(timezone=True),
        dict[str, Any]: sa.JSON(),
        list[str]: sa.JSON(),
    }


def enum_column(enum_cls: type[StrEnum], *, name: str) -> sa.Enum:
    """Portable enum column type.

    `native_enum=False` yields VARCHAR + CHECK on PostgreSQL and on SQLite, so a
    single migration serves both the real database and the test database.
    `values_callable` stores the enum *value* ("online") rather than its member
    name ("ONLINE"), keeping the database legible to anything that is not Python.
    """
    return sa.Enum(
        enum_cls,
        name=name,
        native_enum=False,
        length=32,
        validate_strings=True,
        values_callable=lambda members: [member.value for member in members],
    )


class UUIDPrimaryKeyMixin:
    """UUID surrogate key, generated application-side for portability."""

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(),
        primary_key=True,
        default=uuid.uuid4,
        doc="Surrogate identifier; stable across re-discovery.",
    )


class TimestampMixin:
    """Creation and modification bookkeeping in UTC.

    The Python-side `default` gives ORM writes microsecond precision (SQLite's
    `CURRENT_TIMESTAMP` server default is second-granular, which makes rows
    created in quick succession unorderable); the server default still covers
    raw-SQL inserts on every backend.
    """

    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        default=utcnow,
        server_default=sa.func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        default=utcnow,
        server_default=sa.func.now(),
        onupdate=sa.func.now(),
    )
