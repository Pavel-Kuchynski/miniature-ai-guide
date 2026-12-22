"""Logging tests for the upload-confirmation handler.

Covers: the "unknown" job id before an id exists, the job id as a `jobId`
field (not message text), and the JSON line contract.
"""

import json
import logging
from typing import Any
from unittest.mock import patch

import pytest
from botocore.exceptions import ClientError

from handler import lambda_handler

JOB_ID = "123e4567-e89b-12d3-a456-426614174000"
USER_ID = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"


def _authenticated_event() -> dict[str, Any]:
    """Build an event with a caller and a job id."""
    return {
        "jobId": JOB_ID,
        "requestContext": {"authorizer": {"claims": {"sub": USER_ID}}},
    }


def _format(record: logging.LogRecord) -> dict[str, Any]:
    """Render a record with the formatter of the shared logger."""
    logger = logging.getLogger("upload_confirmation")
    formatter = next(h.formatter for h in logger.handlers if h.formatter)
    return json.loads(formatter.format(record))


def _s3_failure() -> ClientError:
    """Build an S3 list failure."""
    error = {"Error": {"Code": "AccessDenied", "Message": "no"}}
    return ClientError(error, "ListObjectsV2")


def _misconfiguration_record(
    records: list[logging.LogRecord],
) -> logging.LogRecord:
    """Return the "Server misconfiguration" record."""
    return next(
        record
        for record in records
        if "Server misconfiguration" in record.getMessage()
    )


class TestLogging:
    """Tests for the shared JSON logger in the handler."""

    def test_warning_without_caller_uses_unknown_job_id(
        self, log_records: list[logging.LogRecord]
    ) -> None:
        """A rejected request has no job id yet, so it logs "unknown"."""
        response = lambda_handler({"jobId": JOB_ID}, None)

        assert response["statusCode"] == 401
        parsed = _format(log_records[0])
        assert parsed["service"] == "upload_confirmation"
        assert parsed["jobId"] == "unknown"
        assert parsed["level"] == "WARNING"

    def test_error_record_carries_job_id_field_not_message_text(
        self, log_records: list[logging.LogRecord]
    ) -> None:
        """After the id is known, `jobId` is a field, not message text."""
        with patch("handler.list_uploaded_images", side_effect=_s3_failure()):
            response = lambda_handler(_authenticated_event(), None)

        assert response["statusCode"] == 500
        parsed = _format(log_records[0])
        assert parsed["jobId"] == JOB_ID
        assert "jobId=" not in parsed["message"]

    def test_missing_bucket_name_log_carries_job_id(
        self,
        log_records: list[logging.LogRecord],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A missing S3 bucket variable logs the parsed job id."""
        monkeypatch.delenv("UPLOAD_BUCKET_NAME", raising=False)

        response = lambda_handler(_authenticated_event(), None)

        assert response["statusCode"] == 500
        message = json.loads(response["body"])["message"]
        assert message == "Server misconfiguration: missing S3 bucket name."
        parsed = _format(_misconfiguration_record(log_records))
        assert parsed["jobId"] == JOB_ID

    def test_missing_table_name_log_carries_job_id(
        self,
        log_records: list[logging.LogRecord],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A missing DynamoDB table variable logs the parsed job id."""
        monkeypatch.delenv("JOBS_TABLE_NAME", raising=False)
        image_urls = [f"s3://bucket/uploads/{JOB_ID}/image.png"]

        with patch("handler.list_uploaded_images", return_value=image_urls):
            response = lambda_handler(_authenticated_event(), None)

        assert response["statusCode"] == 500
        message = json.loads(response["body"])["message"]
        assert message == "Server misconfiguration: missing DynamoDB table name."
        parsed = _format(_misconfiguration_record(log_records))
        assert parsed["jobId"] == JOB_ID

    def test_line_has_the_contract_keys(
        self, log_records: list[logging.LogRecord]
    ) -> None:
        """One line holds timestamp, level, service, jobId and message."""
        with patch("handler.list_uploaded_images", side_effect=_s3_failure()):
            lambda_handler(_authenticated_event(), None)

        parsed = _format(log_records[0])
        assert set(parsed) == {
            "timestamp",
            "level",
            "service",
            "jobId",
            "message",
        }
