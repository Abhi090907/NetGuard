"""Shared schema primitives.

`UTCDateTime` exists because SQLite returns naive datetimes while PostgreSQL
returns aware ones. Serialising whatever came back would produce timestamps that
are correct in one deployment and ambiguous in the other. Every timestamp this
API emits is UTC, and it says so.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from pydantic import BeforeValidator

from app.core.timeutil import as_aware_utc


def _to_utc(value: object) -> object:
    if isinstance(value, datetime):
        return as_aware_utc(value)
    return value


#: A datetime that is always serialised with an explicit UTC offset.
UTCDateTime = Annotated[datetime, BeforeValidator(_to_utc)]


__all__ = ["UTCDateTime"]
