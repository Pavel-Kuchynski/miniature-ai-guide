"""Tests for the shared StructuredLoggerAdapter."""

import io
import json
import logging

import pytest

from miniature_logging.json_formatter import JSONFormatter
from miniature_logging.structured_logger_adapter import (
    StructuredLoggerAdapter,
)


@pytest.fixture
def stream() -> io.StringIO:
    return io.StringIO()


@pytest.fixture
def base_logger(stream: io.StringIO):
    logger = logging.getLogger("test_structured_logger_adapter")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JSONFormatter())
    logger.addHandler(handler)
    yield logger
    logger.removeHandler(handler)


def _last_record(stream: io.StringIO) -> dict:
    return json.loads(stream.getvalue().strip().splitlines()[-1])


def test_log_includes_job_id_when_set_in_constructor(base_logger, stream):
    adapter = StructuredLoggerAdapter(
        base_logger, {"service": "paint", "jobId": "job-1"}
    )

    adapter.info("started")

    record = _last_record(stream)
    assert record["jobId"] == "job-1"
    assert record["service"] == "paint"


def test_log_prefers_per_call_job_id_when_adapter_has_one(
    base_logger, stream
):
    adapter = StructuredLoggerAdapter(
        base_logger, {"service": "paint", "jobId": "job-1"}
    )

    adapter.info("started", extra={"jobId": "job-2"})

    assert _last_record(stream)["jobId"] == "job-2"


def test_log_uses_per_call_job_id_when_adapter_has_none(
    base_logger, stream
):
    adapter = StructuredLoggerAdapter(base_logger, {"service": "paint"})

    adapter.info("started", extra={"jobId": "job-3"})

    assert _last_record(stream)["jobId"] == "job-3"


def test_log_uses_unknown_job_id_when_none_given(base_logger, stream):
    adapter = StructuredLoggerAdapter(base_logger, {"service": "paint"})

    adapter.info("started")

    assert _last_record(stream)["jobId"] == "unknown"
