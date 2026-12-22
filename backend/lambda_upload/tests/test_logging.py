"""Tests for the shared logger wiring of the upload Lambda.

Covers the logger name, the JSON contract of a captured line and that no
presigned URL reaches the logs.
"""

import io
import json
import logging
from typing import Any
from unittest.mock import patch

import event_parser
import handler
from miniature_logging import JSONFormatter

PRESIGNED_URL = "https://example.invalid/put?X-Amz-Signature=secret"


def _capture(run: Any) -> list[dict[str, Any]]:
    """Run a callable and return the JSON records of the "upload" logger."""
    stream = io.StringIO()
    stream_handler = logging.StreamHandler(stream)
    stream_handler.setFormatter(JSONFormatter())
    upload_logger = logging.getLogger("upload")
    original_handlers = upload_logger.handlers[:]
    upload_logger.handlers = [stream_handler]
    try:
        run()
    finally:
        upload_logger.handlers = original_handlers
    return [json.loads(line) for line in stream.getvalue().splitlines() if line]


def _invoke(event: dict[str, Any]) -> list[dict[str, Any]]:
    """Run the handler with a fake bucket and presigner; return records."""
    def run() -> None:
        with patch.dict(
            "os.environ", {"UPLOAD_BUCKET_NAME": "test-bucket"}, clear=True
        ), patch.object(
            handler.s3_client, "generate_presigned_url",
            return_value=PRESIGNED_URL,
        ):
            handler.lambda_handler(event, None)

    return _capture(run)


def test_handler_and_parser_use_the_upload_logger() -> None:
    """Both modules log through the logger named "upload"."""
    upload_logger = logging.getLogger("upload")
    assert handler.logger.logger is upload_logger
    assert event_parser.logger.logger is upload_logger
    assert upload_logger.propagate is False


def test_record_has_the_shared_json_fields() -> None:
    """A captured line is JSON with the five keys and no stage."""
    records = _invoke({"body": json.dumps({"fileNames": ["a.png"]})})

    assert records
    record = records[0]
    assert set(record) == {"timestamp", "level", "service", "jobId", "message"}
    assert record["service"] == "upload"
    assert "T" in record["timestamp"]
    assert "stage" not in record


def test_parse_warning_uses_unknown_job_id() -> None:
    """A parse_event warning logs jobId "unknown" and service "upload"."""
    records = _invoke({"body": "{not json"})

    warnings = [r for r in records if r["level"] == "WARNING"]
    assert len(warnings) == 1
    assert warnings[0]["jobId"] == "unknown"
    assert warnings[0]["service"] == "upload"


def test_presigned_url_is_not_logged() -> None:
    """No log line contains the presigned URL or its signature."""
    records = _invoke({"body": json.dumps({"fileNames": ["a.png"]})})

    for record in records:
        assert PRESIGNED_URL not in json.dumps(record)
        assert "X-Amz-Signature" not in json.dumps(record)
