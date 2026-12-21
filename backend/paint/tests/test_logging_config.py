"""Tests for the shared logger wiring of the paint Lambda."""

import json
import logging
import os
from unittest.mock import patch

import boto3
from moto import mock_aws

import handler

JOB_ID = "11111111-2222-3333-4444-555555555555"


def _format(record: logging.LogRecord) -> dict:
    """Format a record with the JSON formatter attached to the paint logger."""
    formatters = [h.formatter for h in logging.getLogger("paint").handlers if h.formatter]
    assert formatters, "paint logger has no JSON formatter"
    return json.loads(formatters[0].format(record))


def test_logger_is_named_paint_and_emits_shared_json_fields(
    log_records: list[logging.LogRecord],
) -> None:
    """A handler log line is one JSON object with service `paint` and the real jobId."""
    assert handler.logger.logger is logging.getLogger("paint")

    handler.logger.info("hello", extra={"jobId": JOB_ID, "stage": "x"})

    assert log_records
    payload = _format(log_records[-1])
    assert payload["service"] == "paint"
    assert payload["jobId"] == JOB_ID
    assert payload["message"] == "hello"
    assert {"timestamp", "level", "service", "jobId", "message"} <= set(payload)


@mock_aws
def test_helper_call_records_real_job_id(log_records: list[logging.LogRecord]) -> None:
    """A module-level helper (upload_painted_images) logs the job's id, not `unknown`."""
    boto3.client("s3").create_bucket(Bucket="paint-bucket")
    env = {"PAINT_BUCKET_NAME": "paint-bucket"}
    with (
        patch.dict(os.environ, env),
        patch("handler._request_presigned_url", return_value="https://example.invalid/u"),
        patch("handler._upload_image_via_presigned_url"),
    ):
        handler.upload_painted_images(JOB_ID, [b"img"])

    assert log_records
    payload = _format(log_records[-1])
    assert payload["service"] == "paint"
    assert payload["jobId"] == JOB_ID
