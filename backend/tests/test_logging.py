"""Logging output tests: the JSON format is what makes logs queryable."""

from __future__ import annotations

import json
import logging

from app.core.logging import ConsoleFormatter, JsonFormatter


def _record(**extra: object) -> logging.LogRecord:
    record = logging.LogRecord(
        name="app.test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="device went unreachable",
        args=(),
        exc_info=None,
    )
    for key, value in extra.items():
        setattr(record, key, value)
    return record


def test_json_formatter_emits_parseable_json_with_extras() -> None:
    payload = json.loads(JsonFormatter().format(_record(device_id="abc", packets_lost=3)))

    assert payload["level"] == "INFO"
    assert payload["logger"] == "app.test"
    assert payload["message"] == "device went unreachable"
    assert payload["device_id"] == "abc"
    assert payload["packets_lost"] == 3
    assert payload["ts"].endswith("+00:00")


def test_json_formatter_does_not_leak_internal_record_fields() -> None:
    payload = json.loads(JsonFormatter().format(_record()))

    for internal in ("args", "msg", "levelno", "pathname", "thread"):
        assert internal not in payload


def test_json_formatter_includes_exception_text() -> None:
    try:
        raise ValueError("probe failed")
    except ValueError:
        import sys

        record = _record()
        record.exc_info = sys.exc_info()

    payload = json.loads(JsonFormatter().format(record))
    assert "ValueError: probe failed" in payload["exception"]


def test_console_formatter_is_single_line_and_shows_extras() -> None:
    output = ConsoleFormatter().format(_record(device_id="abc"))

    assert "device went unreachable" in output
    assert "device_id=abc" in output
    assert "\n" not in output
