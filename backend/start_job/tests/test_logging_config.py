"""Tests for the shared logger wiring of the start-job Lambda."""

import json
import logging

import handler


def test_logger_is_named_start_job_and_emits_json() -> None:
    """The handler logger is `start_job` with a JSON formatter attached."""
    logger = logging.getLogger("start_job")
    stream_handlers = [h for h in logger.handlers if h.formatter is not None]
    record = logging.LogRecord(
        "start_job", logging.INFO, __file__, 1, "hello", None, None
    )
    record.service = "start_job"
    record.jobId = "job-1"

    payload = json.loads(stream_handlers[0].formatter.format(record))

    assert handler.logger.logger is logger
    assert payload["service"] == "start_job"
    assert payload["jobId"] == "job-1"
    assert payload["message"] == "hello"
