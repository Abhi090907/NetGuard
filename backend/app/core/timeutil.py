"""Time helpers.

SQLite stores `DateTime(timezone=True)` as a naive string and returns naive
`datetime` objects, while PostgreSQL returns aware ones. Any comparison between a
value that came from the database and a value produced in Python must therefore
normalise first, or it raises `TypeError: can't compare offset-naive and
offset-aware datetimes`.

Everything in NetGuard is UTC; these helpers make that explicit rather than
relying on the host's local timezone.
"""

from __future__ import annotations

from datetime import UTC, datetime


def utcnow() -> datetime:
    """Current time as a timezone-aware UTC datetime."""
    return datetime.now(UTC)


def as_naive_utc(value: datetime) -> datetime:
    """Normalise to naive UTC for cross-dialect comparison.

    Aware values are converted to UTC and stripped; naive values are assumed to
    already be UTC (which is what both dialects store).
    """
    if value.tzinfo is None:
        return value
    return value.astimezone(UTC).replace(tzinfo=None)


def as_aware_utc(value: datetime) -> datetime:
    """Attach UTC to a naive value so it can be serialised unambiguously."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)
