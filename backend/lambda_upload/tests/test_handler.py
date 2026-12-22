"""Unit tests for the lambda_upload handler."""

import io
import json
import logging
import sys
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from botocore.exceptions import ClientError

# Ensure imports work when running tests from repository root.
PROJECT_ROOT = Path(__file__).resolve().parents[1]
SHARED_ROOT = PROJECT_ROOT.parent / "_shared"
for path in (PROJECT_ROOT, SHARED_ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import handler
from miniature_logging import JSONFormatter


class TestLambdaUploadHandler(unittest.TestCase):
    def test_missing_bucket_env_returns_500(self) -> None:
        with patch.dict("os.environ", {}, clear=True):
            response = handler.lambda_handler({}, None)

        self.assertEqual(response["statusCode"], 500)
        payload = json.loads(response["body"])
        self.assertIn("UPLOAD_BUCKET_NAME", payload["error"])

    def test_generates_one_url_in_uuid_folder(self) -> None:
        fixed_uuid = uuid.UUID("11111111-1111-1111-1111-111111111111")

        event = {
            "body": json.dumps(
                {
                    "fileNames": ["a.png"],
                    "contentTypes": ["image/png"],
                }
            )
        }

        with patch.dict(
            "os.environ",
            {
                "UPLOAD_BUCKET_NAME": "test-bucket",
                "UPLOAD_URL_EXPIRES_SECONDS": "600",
            },
            clear=True,
        ), patch("handler.uuid.uuid4", return_value=fixed_uuid), patch.object(
            handler.s3_client,
            "generate_presigned_url",
            side_effect=["url1"],
        ) as mocked_presign:
            response = handler.lambda_handler(event, None)

        self.assertEqual(response["statusCode"], 200)
        payload = json.loads(response["body"])

        self.assertEqual(payload["bucket"], "test-bucket")
        self.assertEqual(payload["folder"], str(fixed_uuid))
        self.assertEqual(payload["prefix"], f"uploads/{fixed_uuid}")
        self.assertEqual(payload["expiresIn"], 600)
        self.assertEqual(len(payload["uploadItems"]), 1)
        self.assertEqual(mocked_presign.call_count, 1)

        expected_keys = [f"uploads/{fixed_uuid}/a.png"]
        actual_keys = [item["key"] for item in payload["uploadItems"]]
        self.assertEqual(actual_keys, expected_keys)

    def test_defaults_and_client_error_returns_500(self) -> None:
        event = {
            "queryStringParameters": {
                "fileName": "fallback.bin",
                "contentType": "application/octet-stream",
            }
        }

        with patch.dict("os.environ", {"UPLOAD_BUCKET_NAME": "test-bucket"}, clear=True), patch.object(
            handler.s3_client,
            "generate_presigned_url",
            side_effect=ClientError(
                error_response={"Error": {"Code": "500", "Message": "boom"}},
                operation_name="PutObject",
            ),
        ):
            response = handler.lambda_handler(event, None)

        self.assertEqual(response["statusCode"], 500)
        payload = json.loads(response["body"])
        self.assertIn("Failed to create upload URL", payload["error"])

    def test_body_overrides_query_string_values(self) -> None:
        event = {
            "queryStringParameters": {"fileName": "query.png"},
            "body": json.dumps({"fileNames": ["body.png"]}),
        }

        with patch.dict("os.environ", {"UPLOAD_BUCKET_NAME": "test-bucket"}, clear=True), patch.object(
            handler.s3_client,
            "generate_presigned_url",
            side_effect=["url1"],
        ):
            response = handler.lambda_handler(event, None)

        payload = json.loads(response["body"])
        self.assertEqual(payload["uploadItems"][0]["fileName"], "body.png")

    def test_missing_file_name_falls_back_to_default(self) -> None:
        event = {"body": json.dumps({"contentTypes": ["image/png"]})}

        with patch.dict("os.environ", {"UPLOAD_BUCKET_NAME": "test-bucket"}, clear=True), patch.object(
            handler.s3_client,
            "generate_presigned_url",
            side_effect=["url1"],
        ):
            response = handler.lambda_handler(event, None)

        payload = json.loads(response["body"])
        file_names = [item["fileName"] for item in payload["uploadItems"]]
        self.assertEqual(file_names, ["file_1.bin"])

    def test_more_than_one_file_name_uses_only_first(self) -> None:
        event = {
            "body": json.dumps(
                {"fileNames": ["a.png", "b.png", "c.png", "d.png", "e.png", "f.png"]}
            )
        }

        with patch.dict("os.environ", {"UPLOAD_BUCKET_NAME": "test-bucket"}, clear=True), patch.object(
            handler.s3_client,
            "generate_presigned_url",
            side_effect=["url1"],
        ) as mocked_presign:
            response = handler.lambda_handler(event, None)

        self.assertEqual(response["statusCode"], 200)
        payload = json.loads(response["body"])
        file_names = [item["fileName"] for item in payload["uploadItems"]]
        self.assertEqual(file_names, ["a.png"])
        self.assertEqual(mocked_presign.call_count, 1)

    def test_default_expires_in_applies_when_env_var_absent(self) -> None:
        event = {"body": json.dumps({"fileNames": ["a.png"]})}

        with patch.dict("os.environ", {"UPLOAD_BUCKET_NAME": "test-bucket"}, clear=True), patch.object(
            handler.s3_client,
            "generate_presigned_url",
            side_effect=["url1"],
        ):
            response = handler.lambda_handler(event, None)

        payload = json.loads(response["body"])
        self.assertEqual(payload["expiresIn"], 900)

    def test_malformed_json_body_falls_back_to_query_params(self) -> None:
        event = {
            "queryStringParameters": {"fileName": "fallback.png"},
            "body": "{not valid json",
        }

        with patch.dict("os.environ", {"UPLOAD_BUCKET_NAME": "test-bucket"}, clear=True), patch.object(
            handler.s3_client,
            "generate_presigned_url",
            side_effect=["url1"],
        ):
            response = handler.lambda_handler(event, None)

        self.assertEqual(response["statusCode"], 200)
        payload = json.loads(response["body"])
        self.assertEqual(payload["uploadItems"][0]["fileName"], "fallback.png")

    def test_invalid_expires_in_returns_500(self) -> None:
        with patch.dict(
            "os.environ",
            {"UPLOAD_BUCKET_NAME": "test-bucket", "UPLOAD_URL_EXPIRES_SECONDS": "not-a-number"},
            clear=True,
        ):
            response = handler.lambda_handler({}, None)

        self.assertEqual(response["statusCode"], 500)
        payload = json.loads(response["body"])
        self.assertIn("UPLOAD_URL_EXPIRES_SECONDS", payload["error"])


class TestStructuredLogging(unittest.TestCase):
    """Tests for structured JSON logging functionality."""

    def _capture_logs(self, test_func) -> str:
        """Run test_func and return what the "upload" logger wrote."""
        log_stream = io.StringIO()
        test_handler = logging.StreamHandler(log_stream)
        test_handler.setFormatter(JSONFormatter())

        upload_logger = logging.getLogger("upload")
        original_handlers = upload_logger.handlers[:]
        upload_logger.handlers = [test_handler]
        upload_logger.setLevel(logging.INFO)

        try:
            test_func()
        finally:
            upload_logger.handlers = original_handlers

        return log_stream.getvalue()

    def _parse_json_logs(self, log_output: str) -> list:
        """Parse JSON log lines from raw log output."""
        logs = []
        for line in log_output.strip().split("\n"):
            if line:
                try:
                    logs.append(json.loads(line))
                except json.JSONDecodeError:
                    self.fail(f"Invalid JSON in log line: {line}")
        return logs

    def _run_handler(self, event, side_effect=("url1",)):
        """Run the handler with a bucket set; return (response, logs)."""
        responses = []

        def test_func():
            with patch.dict(
                "os.environ",
                {"UPLOAD_BUCKET_NAME": "test-bucket"},
                clear=True,
            ), patch.object(
                handler.s3_client,
                "generate_presigned_url",
                side_effect=side_effect,
            ):
                responses.append(handler.lambda_handler(event, None))

        logs = self._parse_json_logs(self._capture_logs(test_func))
        return responses[0], logs

    def test_logger_is_named_upload(self) -> None:
        """The module logger is the shared logger named "upload"."""
        self.assertIs(handler.logger.logger, logging.getLogger("upload"))

    def test_first_record_uses_generated_job_id(self) -> None:
        """The first record already carries the folder id as jobId."""
        event = {"body": json.dumps({"fileNames": ["a.png"]})}

        response, logs = self._run_handler(event)

        folder = json.loads(response["body"])["folder"]
        self.assertEqual(logs[0]["message"], "Starting upload handler")
        self.assertEqual(logs[0]["jobId"], folder)
        for log in logs:
            self.assertEqual(log["jobId"], folder)

    def test_records_have_shared_json_contract(self) -> None:
        """Each line has the five shared keys and no stage key."""
        event = {"body": json.dumps({"fileNames": ["a.png"]})}

        _, logs = self._run_handler(event)

        self.assertGreaterEqual(len(logs), 2)
        for log in logs:
            self.assertEqual(
                {"timestamp", "level", "service", "jobId", "message"},
                set(log),
            )
            self.assertEqual(log["service"], "upload")

    def test_client_job_id_is_not_used_for_logging(self) -> None:
        """A jobId sent by the client does not replace the folder id."""
        event = {
            "queryStringParameters": {"jobId": "client-job"},
            "body": json.dumps({"fileNames": ["a.png"]}),
        }

        response, logs = self._run_handler(event)

        folder = json.loads(response["body"])["folder"]
        for log in logs:
            self.assertEqual(log["jobId"], folder)

    def test_parse_event_warning_logs_unknown_job_id(self) -> None:
        """A parse warning has no job id and logs "unknown"."""
        event = {"body": "{not json", "isBase64Encoded": False}

        _, logs = self._run_handler(event)

        warnings = [log for log in logs if log["level"] == "WARNING"]
        self.assertEqual(len(warnings), 1)
        self.assertEqual(warnings[0]["jobId"], "unknown")
        self.assertEqual(warnings[0]["service"], "upload")

    def test_error_case_logs_error_with_job_id(self) -> None:
        """A failed presign logs an ERROR with the folder id."""
        event = {"body": json.dumps({"fileNames": ["test.png"]})}
        error = ClientError(
            error_response={
                "Error": {"Code": "NoSuchBucket", "Message": "bucket not found"}
            },
            operation_name="PutObject",
        )

        response, logs = self._run_handler(event, side_effect=error)

        self.assertEqual(response["statusCode"], 500)
        error_logs = [log for log in logs if log["level"] == "ERROR"]
        self.assertEqual(len(error_logs), 1)
        self.assertEqual(error_logs[0]["jobId"], logs[0]["jobId"])
        self.assertIn("NoSuchBucket", error_logs[0]["message"])

    def test_log_contains_count_not_full_urls(self) -> None:
        """The success log has the count, not the presigned URL."""
        event = {"body": json.dumps({"fileNames": ["a.png"]})}

        _, logs = self._run_handler(event)

        success_logs = [
            log for log in logs if "generated" in log["message"].lower()
        ]
        self.assertEqual(len(success_logs), 1)
        self.assertIn("1", success_logs[0]["message"])
        for log in logs:
            self.assertNotIn("url1", log["message"])
            self.assertNotIn("http", log["message"].lower())

    def test_env_var_error_logs_error_with_generated_job_id(self) -> None:
        """A missing bucket variable logs an ERROR with a uuid jobId."""

        def test_func():
            with patch.dict("os.environ", {}, clear=True):
                handler.lambda_handler({}, None)

        logs = self._parse_json_logs(self._capture_logs(test_func))

        error_logs = [log for log in logs if log["level"] == "ERROR"]
        self.assertEqual(len(error_logs), 1)
        self.assertEqual(
            str(uuid.UUID(error_logs[0]["jobId"])), error_logs[0]["jobId"]
        )


if __name__ == "__main__":
    unittest.main()
