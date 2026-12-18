"""Tests for the shared JSONFormatter."""

import json
import logging
import sys
from datetime import UTC, datetime

from miniature_logging.json_formatter import JSONFormatter


def _make_record(
    message: str = "job started",
    exc_info=None,
    **extra: str,
) -> logging.LogRecord:
    record = logging.LogRecord(
        name="paint",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg=message,
        args=(),
        exc_info=exc_info,
    )
    for key, value in extra.items():
        setattr(record, key, value)
    return record


def test_format_returns_expected_keys_when_record_has_context():
    record = _make_record(service="paint", jobId="job-1")

    parsed = json.loads(JSONFormatter().format(record))

    assert set(parsed) == {
        "timestamp",
        "level",
        "service",
        "jobId",
        "message",
    }
    assert parsed["level"] == "INFO"
    assert parsed["service"] == "paint"
    assert parsed["jobId"] == "job-1"
    assert parsed["message"] == "job started"


def test_format_omits_stage_when_record_has_stage_extra():
    record = _make_record(service="paint", jobId="job-1", stage="upload")

    parsed = json.loads(JSONFormatter().format(record))

    assert "stage" not in parsed


def test_format_uses_unknown_when_service_and_job_id_missing():
    parsed = json.loads(JSONFormatter().format(_make_record()))

    assert parsed["service"] == "unknown"
    assert parsed["jobId"] == "unknown"


def test_format_returns_utc_iso_timestamp_from_record_created():
    record = _make_record(service="paint")
    record.created = 1_700_000_000.0

    parsed = json.loads(JSONFormatter().format(record))

    timestamp = datetime.fromisoformat(parsed["timestamp"])
    assert timestamp.utcoffset().total_seconds() == 0
    assert timestamp == datetime.fromtimestamp(1_700_000_000.0, tz=UTC)


def test_format_includes_traceback_when_exc_info_set():
    try:
        raise ValueError("boom")
    except ValueError:
        record = _make_record(service="paint", exc_info=sys.exc_info())

    parsed = json.loads(JSONFormatter().format(record))

    assert "Traceback" in parsed["exception"]
    assert "ValueError: boom" in parsed["exception"]


def test_format_omits_exception_when_exc_info_not_set():
    parsed = json.loads(JSONFormatter().format(_make_record()))

    assert "exception" not in parsed


def test_format_renders_non_serializable_value_with_str():
    record = _make_record(service="paint", jobId=object)

    parsed = json.loads(JSONFormatter().format(record))

    assert parsed["jobId"] == str(object)
