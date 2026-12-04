"""Tests for the upload-confirmation Lambda.

Covers caller identity extraction (`get_caller_user_id`), the `parse_job_id` input
validation (canonical UUID), the `list_uploaded_images` S3 presence check, the owner-aware
`put_job_item` DynamoDB write, and the full `lambda_handler` orchestration.
"""

import base64
import datetime
import json
from collections.abc import Iterator
from typing import Any, ClassVar
from unittest.mock import patch

import boto3
import pytest
from botocore.exceptions import ClientError, ReadTimeoutError
from moto import mock_aws

from handler import (
    get_caller_user_id,
    lambda_handler,
    list_uploaded_images,
    parse_job_id,
    put_job_item,
)

BUCKET_NAME = "test-upload-bucket"
TABLE_NAME = "test-jobs-table"
JOB_ID = "123e4567-e89b-12d3-a456-426614174000"
OTHER_JOB_ID = "6f1c2d3e-4a5b-4c6d-8e7f-900112233445"
USER_ID = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
OTHER_USER_ID = "ffffffff-1111-4222-8333-444444444444"


def with_rest_claims(event: dict[str, Any], user_id: str = USER_ID) -> dict[str, Any]:
    """Return a copy of `event` as a REST API Cognito authorizer would deliver it.

    Args:
        event: The base event; it is not mutated.
        user_id: The Cognito `sub` placed in `requestContext.authorizer.claims`.

    Returns:
        A new event dict carrying `requestContext.authorizer.claims.sub`.
    """
    return {**event, "requestContext": {"authorizer": {"claims": {"sub": user_id}}}}


def with_jwt_claims(event: dict[str, Any], user_id: str = USER_ID) -> dict[str, Any]:
    """Return a copy of `event` as an HTTP API JWT authorizer would deliver it.

    Args:
        event: The base event; it is not mutated.
        user_id: The Cognito `sub` placed in `requestContext.authorizer.jwt.claims`.

    Returns:
        A new event dict carrying `requestContext.authorizer.jwt.claims.sub`.
    """
    return {
        **event,
        "requestContext": {"authorizer": {"jwt": {"claims": {"sub": user_id}}}},
    }


class TestGetCallerUserId:
    """Tests for the `get_caller_user_id` authorizer-claims helper."""

    def test_reads_sub_from_rest_authorizer_claims(self) -> None:
        """The REST API Cognito authorizer shape should yield the `sub` claim."""
        event = {"requestContext": {"authorizer": {"claims": {"sub": USER_ID}}}}

        assert get_caller_user_id(event) == USER_ID

    def test_reads_sub_from_http_api_jwt_claims(self) -> None:
        """The HTTP API JWT authorizer shape should yield the `sub` claim."""
        event = {"requestContext": {"authorizer": {"jwt": {"claims": {"sub": USER_ID}}}}}

        assert get_caller_user_id(event) == USER_ID

    def test_rest_claims_take_precedence_over_jwt_claims(self) -> None:
        """When both shapes are present, the REST `claims` are the source of truth."""
        event = {
            "requestContext": {
                "authorizer": {
                    "claims": {"sub": USER_ID},
                    "jwt": {"claims": {"sub": OTHER_USER_ID}},
                }
            }
        }

        assert get_caller_user_id(event) == USER_ID

    def test_strips_surrounding_whitespace_from_sub(self) -> None:
        """A `sub` padded with whitespace should be returned trimmed."""
        event = with_rest_claims({}, user_id=f"  {USER_ID}  ")

        assert get_caller_user_id(event) == USER_ID

    @pytest.mark.parametrize(
        "event",
        [
            {},
            {"requestContext": None},
            {"requestContext": {}},
            {"requestContext": {"authorizer": None}},
            {"requestContext": {"authorizer": {}}},
            {"requestContext": {"authorizer": {"claims": {}}}},
            {"requestContext": {"authorizer": {"jwt": {}}}},
            {"requestContext": {"authorizer": {"claims": "not-a-dict"}}},
            {"requestContext": {"authorizer": {"claims": {"sub": None}}}},
            {"requestContext": {"authorizer": {"claims": {"sub": 12345}}}},
            {"requestContext": {"authorizer": {"claims": {"sub": ""}}}},
            {"requestContext": {"authorizer": {"claims": {"sub": "   "}}}},
            {"requestContext": {"authorizer": {"jwt": {"claims": {"sub": " "}}}}},
        ],
    )
    def test_returns_none_when_caller_identity_is_unavailable(self, event: dict) -> None:
        """Missing, malformed, or blank claims must yield `None`, never a guessed identity."""
        assert get_caller_user_id(event) is None


class TestParseJobId:
    """Tests for the `parse_job_id` request-validation helper."""

    def test_missing_job_id_returns_400(self) -> None:
        """No `jobId` key at all should be rejected as an invalid request."""
        job_id, error_response = parse_job_id({})

        assert job_id is None
        assert error_response["statusCode"] == 400
        body = json.loads(error_response["body"])
        assert body == {"error": "InvalidRequest", "message": "jobId is required"}

    def test_empty_string_job_id_returns_400(self) -> None:
        """An empty string `jobId` should be rejected as an invalid request."""
        job_id, error_response = parse_job_id({"jobId": ""})

        assert job_id is None
        assert error_response["statusCode"] == 400

    def test_non_string_job_id_returns_400(self) -> None:
        """A non-string `jobId` (e.g. a number) should be rejected."""
        job_id, error_response = parse_job_id({"jobId": 123})

        assert job_id is None
        assert error_response["statusCode"] == 400
        body = json.loads(error_response["body"])
        assert body["error"] == "InvalidRequest"

    def test_whitespace_only_job_id_returns_400(self) -> None:
        """A whitespace-only `jobId` should be rejected."""
        job_id, error_response = parse_job_id({"jobId": "   "})

        assert job_id is None
        assert error_response["statusCode"] == 400

    def test_valid_job_id_returns_job_id_and_no_error(self) -> None:
        """A present, non-empty `jobId` should be returned trimmed with no error."""
        job_id, error_response = parse_job_id(
            {"jobId": "123e4567-e89b-12d3-a456-426614174000"}
        )

        assert job_id == "123e4567-e89b-12d3-a456-426614174000"
        assert error_response is None

    def test_valid_job_id_is_trimmed(self) -> None:
        """Leading/trailing whitespace around a valid `jobId` should be trimmed."""
        job_id, error_response = parse_job_id({"jobId": f"  {JOB_ID}  "})

        assert job_id == JOB_ID
        assert error_response is None

    def test_query_string_parameter_job_id(self) -> None:
        """A valid `jobId` in queryStringParameters should be returned when top-level is missing."""
        job_id, error_response = parse_job_id(
            {"queryStringParameters": {"jobId": JOB_ID}}
        )

        assert job_id == JOB_ID
        assert error_response is None

    def test_query_string_parameter_job_id_with_whitespace(self) -> None:
        """A `jobId` in queryStringParameters should be trimmed just like top-level."""
        job_id, error_response = parse_job_id(
            {"queryStringParameters": {"jobId": f"  {JOB_ID}  "}}
        )

        assert job_id == JOB_ID
        assert error_response is None

    @pytest.mark.parametrize(
        "job_id",
        [
            "not-a-uuid",
            "abc123",
            JOB_ID.upper(),
            JOB_ID.replace("-", ""),
            f"{{{JOB_ID}}}",
            f"urn:uuid:{JOB_ID}",
            f"{JOB_ID}/../other-job",
            f"../{JOB_ID}",
            f"{JOB_ID}/extra",
            "123e4567-e89b-12d3-a456-42661417400",
        ],
    )
    def test_non_canonical_uuid_returns_400(self, job_id: str) -> None:
        """Anything other than a canonical lowercase UUID must be rejected before S3 is touched."""
        parsed_job_id, error_response = parse_job_id({"jobId": job_id})

        assert parsed_job_id is None
        assert error_response is not None
        assert error_response["statusCode"] == 400
        body = json.loads(error_response["body"])
        assert body == {"error": "InvalidRequest", "message": "jobId must be a canonical UUID"}

    def test_non_canonical_uuid_in_query_string_returns_400(self) -> None:
        """The UUID rule applies to the query-string fallback as well."""
        job_id, error_response = parse_job_id(
            {"queryStringParameters": {"jobId": "not-a-uuid"}}
        )

        assert job_id is None
        assert error_response["statusCode"] == 400

    def test_non_canonical_uuid_in_base64_body_returns_400(self) -> None:
        """The UUID rule applies to a base64-encoded JSON body as well."""
        encoded_body = base64.b64encode(json.dumps({"jobId": "base64-job-id"}).encode()).decode()

        job_id, error_response = parse_job_id(
            {"body": encoded_body, "isBase64Encoded": True}
        )

        assert job_id is None
        assert error_response["statusCode"] == 400

    def test_query_string_parameter_empty_string_returns_400(self) -> None:
        """An empty string `jobId` in queryStringParameters should be rejected."""
        job_id, error_response = parse_job_id(
            {"queryStringParameters": {"jobId": ""}}
        )

        assert job_id is None
        assert error_response["statusCode"] == 400

    def test_base64_encoded_body_with_valid_job_id(self) -> None:
        """A valid `jobId` in a base64-encoded JSON body should be decoded and returned."""
        body_json = json.dumps({"jobId": JOB_ID})
        encoded_body = base64.b64encode(body_json.encode("utf-8")).decode("utf-8")

        job_id, error_response = parse_job_id(
            {
                "body": encoded_body,
                "isBase64Encoded": True,
            }
        )

        assert job_id == JOB_ID
        assert error_response is None

    def test_base64_decoding_error_falls_back_gracefully(self) -> None:
        """Invalid base64 in body should fall back to query params and return 400 if no fallback."""
        job_id, error_response = parse_job_id(
            {
                "body": "not-valid-base64!!!",
                "isBase64Encoded": True,
            }
        )

        assert job_id is None
        assert error_response["statusCode"] == 400

    def test_unicode_decode_error_in_base64_falls_back_gracefully(self) -> None:
        """Invalid UTF-8 in decoded base64 should fall back and return 400 if no fallback."""
        import base64

        # Create invalid UTF-8 bytes by encoding an invalid sequence
        invalid_utf8 = b"\xff\xfe"
        encoded_body = base64.b64encode(invalid_utf8).decode("utf-8")

        job_id, error_response = parse_job_id(
            {
                "body": encoded_body,
                "isBase64Encoded": True,
            }
        )

        assert job_id is None
        assert error_response["statusCode"] == 400

    def test_json_parsing_error_in_base64_body_falls_back_gracefully(self) -> None:
        """Invalid JSON in decoded base64 body should fall back and return 400 if no fallback."""
        import base64

        invalid_json = '{"jobId": unclosed-string'
        encoded_body = base64.b64encode(invalid_json.encode("utf-8")).decode("utf-8")

        job_id, error_response = parse_job_id(
            {
                "body": encoded_body,
                "isBase64Encoded": True,
            }
        )

        assert job_id is None
        assert error_response["statusCode"] == 400

    def test_base64_body_with_missing_job_id_returns_400(self) -> None:
        """A valid JSON body without `jobId` should fall back and return 400 if no other source."""
        import base64

        body_json = json.dumps({"otherField": "value"})
        encoded_body = base64.b64encode(body_json.encode("utf-8")).decode("utf-8")

        job_id, error_response = parse_job_id(
            {
                "body": encoded_body,
                "isBase64Encoded": True,
            }
        )

        assert job_id is None
        assert error_response["statusCode"] == 400

    def test_base64_body_with_non_string_job_id_returns_400(self) -> None:
        """A JSON body with non-string `jobId` should fall back and return 400."""
        import base64

        body_json = json.dumps({"jobId": 12345})
        encoded_body = base64.b64encode(body_json.encode("utf-8")).decode("utf-8")

        job_id, error_response = parse_job_id(
            {
                "body": encoded_body,
                "isBase64Encoded": True,
            }
        )

        assert job_id is None
        assert error_response["statusCode"] == 400

    def test_base64_body_with_non_dict_json_returns_400(self) -> None:
        """A base64-encoded JSON body that's not a dict (e.g. array) should fall back."""
        import base64

        body_json = json.dumps(["item1", "item2"])
        encoded_body = base64.b64encode(body_json.encode("utf-8")).decode("utf-8")

        job_id, error_response = parse_job_id(
            {
                "body": encoded_body,
                "isBase64Encoded": True,
            }
        )

        assert job_id is None
        assert error_response["statusCode"] == 400


class TestListUploadedImages:
    """Tests for the `list_uploaded_images` S3 presence-check helper."""

    @pytest.fixture(autouse=True)
    def _mocked_bucket(self, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
        """Create a mocked S3 bucket and point `UPLOAD_BUCKET_NAME` at it."""
        monkeypatch.setenv("UPLOAD_BUCKET_NAME", BUCKET_NAME)
        with mock_aws():
            s3_client = boto3.client("s3", region_name="us-east-1")
            s3_client.create_bucket(Bucket=BUCKET_NAME)
            self.s3_client = s3_client
            yield

    def _put_object(self, key: str, body: bytes = b"fake-image-bytes") -> None:
        """Upload a test object under the bucket used by these tests."""
        self.s3_client.put_object(Bucket=BUCKET_NAME, Key=key, Body=body)

    def test_returns_all_urls_for_exactly_four_objects(self) -> None:
        """Exactly 4 uploaded objects should yield 4 sorted `s3://` URLs."""
        for name in ["b.png", "a.png", "d.png", "c.png"]:
            self._put_object(f"uploads/{JOB_ID}/{name}")

        urls = list_uploaded_images(JOB_ID)

        assert urls == [
            f"s3://{BUCKET_NAME}/uploads/{JOB_ID}/a.png",
            f"s3://{BUCKET_NAME}/uploads/{JOB_ID}/b.png",
            f"s3://{BUCKET_NAME}/uploads/{JOB_ID}/c.png",
            f"s3://{BUCKET_NAME}/uploads/{JOB_ID}/d.png",
        ]

    def test_ignores_zero_byte_marker_objects(self) -> None:
        """Zero-byte "folder marker" objects should be excluded from the result."""
        self._put_object(f"uploads/{JOB_ID}/", body=b"")
        for name in ["a.png", "b.png", "c.png", "d.png"]:
            self._put_object(f"uploads/{JOB_ID}/{name}")

        urls = list_uploaded_images(JOB_ID)

        assert len(urls) == 4
        assert f"s3://{BUCKET_NAME}/uploads/{JOB_ID}/" not in urls

    def test_returns_fewer_than_four_without_padding(self) -> None:
        """Fewer than 4 uploaded objects should be returned as-is, with no padding."""
        for name in ["a.png", "b.png"]:
            self._put_object(f"uploads/{JOB_ID}/{name}")

        urls = list_uploaded_images(JOB_ID)

        assert len(urls) == 2

    def test_returns_more_than_four_without_truncation(self) -> None:
        """More than 4 uploaded objects should be returned in full, with no truncation."""
        for name in ["a.png", "b.png", "c.png", "d.png", "e.png"]:
            self._put_object(f"uploads/{JOB_ID}/{name}")

        urls = list_uploaded_images(JOB_ID)

        assert len(urls) == 5

    def test_returns_empty_list_for_empty_prefix(self) -> None:
        """A job id with no uploaded objects should yield an empty list."""
        urls = list_uploaded_images(JOB_ID)

        assert urls == []

    def test_only_lists_objects_under_the_given_job_prefix(self) -> None:
        """Objects under a different job id's prefix should not be included."""
        self._put_object(f"uploads/{JOB_ID}/a.png")
        self._put_object("uploads/some-other-job/b.png")

        urls = list_uploaded_images(JOB_ID)

        assert urls == [f"s3://{BUCKET_NAME}/uploads/{JOB_ID}/a.png"]

    def test_handles_pagination_beyond_default_page_size(self) -> None:
        """More than 1000 objects under a prefix should all be returned (paginated)."""
        object_count = 1001
        for index in range(object_count):
            self._put_object(f"uploads/{JOB_ID}/img_{index:04d}.png")

        urls = list_uploaded_images(JOB_ID)

        assert len(urls) == object_count

    def test_propagates_client_error(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """A `ClientError` from S3 (e.g. missing bucket) should propagate unchanged."""
        monkeypatch.setenv("UPLOAD_BUCKET_NAME", "bucket-that-does-not-exist")

        with pytest.raises(ClientError):
            list_uploaded_images(JOB_ID)


class TestPutJobItem:
    """Tests for the `put_job_item` DynamoDB write helper."""

    IMAGE_URLS: ClassVar[list[str]] = [f"s3://{BUCKET_NAME}/uploads/{JOB_ID}/a.png"]

    @pytest.fixture(autouse=True)
    def _mocked_table(self, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
        """Create a mocked DynamoDB table and point `JOBS_TABLE_NAME` at it."""
        monkeypatch.setenv("JOBS_TABLE_NAME", TABLE_NAME)
        monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
        with mock_aws():
            dynamodb_client = boto3.client("dynamodb", region_name="us-east-1")
            dynamodb_client.create_table(
                TableName=TABLE_NAME,
                KeySchema=[{"AttributeName": "jobId", "KeyType": "HASH"}],
                AttributeDefinitions=[{"AttributeName": "jobId", "AttributeType": "S"}],
                BillingMode="PAY_PER_REQUEST",
            )
            self.dynamodb_client = dynamodb_client
            yield

    def _get_raw_item(self, job_id: str) -> dict[str, Any]:
        """Fetch the raw (low-level, typed-attribute) item for a job id."""
        response = self.dynamodb_client.get_item(
            TableName=TABLE_NAME, Key={"jobId": {"S": job_id}}
        )
        return response["Item"]

    def test_first_call_creates_item_with_required_fields(self) -> None:
        """The first call for a new `jobId` should create the item with all required fields."""
        created, item = put_job_item(JOB_ID, self.IMAGE_URLS, USER_ID)

        assert created is True
        assert item["jobId"]["S"] == JOB_ID
        assert item["imageUrls"]["L"] == [{"S": url} for url in self.IMAGE_URLS]
        assert item["jobStatus"]["S"] == "UPLOADED"
        assert item["createdAt"]["S"] == item["updatedAt"]["S"]

        stored_item = self._get_raw_item(JOB_ID)
        assert stored_item == item

    def test_ttl_is_seven_days_from_created_at(self) -> None:
        """`ttl` should be `createdAt` plus 7 days, expressed as epoch seconds."""
        _, item = put_job_item(JOB_ID, self.IMAGE_URLS, USER_ID)

        created_at = datetime.datetime.fromisoformat(item["createdAt"]["S"])
        expected_ttl = int(created_at.timestamp()) + 7 * 24 * 60 * 60
        assert int(item["ttl"]["N"]) == pytest.approx(expected_ttl, abs=2)

    def test_optional_fields_are_absent_not_null(self) -> None:
        """`connectionId`, `pdfUrl`, and `errorMessage` must be absent from the written item."""
        _, item = put_job_item(JOB_ID, self.IMAGE_URLS, USER_ID)

        assert "connectionId" not in item
        assert "pdfUrl" not in item
        assert "errorMessage" not in item

        stored_item = self._get_raw_item(JOB_ID)
        assert "connectionId" not in stored_item
        assert "pdfUrl" not in stored_item
        assert "errorMessage" not in stored_item

    def test_second_call_does_not_overwrite_and_returns_created_false(self) -> None:
        """A duplicate call for the same `jobId` should return the original item unchanged."""
        _, first_item = put_job_item(JOB_ID, self.IMAGE_URLS, USER_ID)

        created, second_item = put_job_item(JOB_ID, ["s3://different/url.png"], OTHER_USER_ID)

        assert created is False
        assert second_item == first_item

        stored_item = self._get_raw_item(JOB_ID)
        assert stored_item == first_item

    def test_new_item_records_owner_user_id(self) -> None:
        """The created item must carry the caller's `sub` as its `userId` owner attribute."""
        _, item = put_job_item(JOB_ID, self.IMAGE_URLS, USER_ID)

        assert item["userId"] == {"S": USER_ID}
        assert self._get_raw_item(JOB_ID)["userId"] == {"S": USER_ID}

    def test_duplicate_call_returns_original_owner_not_new_caller(self) -> None:
        """A second caller must see the original owner, never overwrite it."""
        put_job_item(JOB_ID, self.IMAGE_URLS, USER_ID)

        created, existing = put_job_item(JOB_ID, self.IMAGE_URLS, OTHER_USER_ID)

        assert created is False
        assert existing["userId"] == {"S": USER_ID}
        assert self._get_raw_item(JOB_ID)["userId"] == {"S": USER_ID}

    def test_client_error_other_than_conditional_check_propagates(self) -> None:
        """A non-conditional `ClientError` (e.g. throttling) must propagate, not be misread as a duplicate."""
        throttling_error = ClientError(
            error_response={
                "Error": {"Code": "ProvisionedThroughputExceededException", "Message": "Throttled"}
            },
            operation_name="PutItem",
        )

        with patch("handler.boto3.client") as mock_client:
            mock_client.return_value.put_item.side_effect = throttling_error

            with pytest.raises(ClientError) as exc_info:
                put_job_item(JOB_ID, self.IMAGE_URLS, USER_ID)

        assert exc_info.value.response["Error"]["Code"] == "ProvisionedThroughputExceededException"

    def test_conditional_check_failure_with_no_existing_item_raises(self) -> None:
        """If `GetItem` unexpectedly finds nothing after a collision, raise rather than fabricate."""
        conditional_error = ClientError(
            error_response={
                "Error": {"Code": "ConditionalCheckFailedException", "Message": "collision"}
            },
            operation_name="PutItem",
        )

        with patch("handler.boto3.client") as mock_client:
            mock_dynamodb = mock_client.return_value
            mock_dynamodb.put_item.side_effect = conditional_error
            mock_dynamodb.get_item.return_value = {}

            with pytest.raises(RuntimeError):
                put_job_item(JOB_ID, self.IMAGE_URLS, USER_ID)


class TestLambdaHandler:
    """Tests for the full lambda_handler orchestration."""

    @pytest.fixture(autouse=True)
    def _setup_mocks(self, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
        """Create mocked S3 bucket and DynamoDB table, set up env vars."""
        monkeypatch.setenv("UPLOAD_BUCKET_NAME", BUCKET_NAME)
        monkeypatch.setenv("JOBS_TABLE_NAME", TABLE_NAME)
        monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
        with mock_aws():
            # Set up S3 bucket
            s3_client = boto3.client("s3", region_name="us-east-1")
            s3_client.create_bucket(Bucket=BUCKET_NAME)

            # Set up DynamoDB table
            dynamodb_client = boto3.client("dynamodb", region_name="us-east-1")
            dynamodb_client.create_table(
                TableName=TABLE_NAME,
                KeySchema=[{"AttributeName": "jobId", "KeyType": "HASH"}],
                AttributeDefinitions=[{"AttributeName": "jobId", "AttributeType": "S"}],
                BillingMode="PAY_PER_REQUEST",
            )

            # Upload the single test image
            for name in ["a.png"]:
                s3_client.put_object(
                    Bucket=BUCKET_NAME,
                    Key=f"uploads/{JOB_ID}/{name}",
                    Body=b"fake-image-bytes",
                )

            yield

    def test_handler_returns_201_for_new_job(self) -> None:
        """A new job with exactly 1 image should return 201 Created."""
        response = lambda_handler(with_rest_claims({"jobId": JOB_ID}), context=None)

        assert response["statusCode"] == 201
        body = json.loads(response["body"])
        assert body["jobId"] == JOB_ID
        assert body["jobStatus"] == "UPLOADED"

    def test_handler_returns_200_for_duplicate_job(self) -> None:
        """A second confirmation of the same jobId should return 200 OK."""
        # First call
        response1 = lambda_handler(with_rest_claims({"jobId": JOB_ID}), context=None)
        assert response1["statusCode"] == 201

        # Second call with same jobId
        response2 = lambda_handler(with_rest_claims({"jobId": JOB_ID}), context=None)

        assert response2["statusCode"] == 200
        body = json.loads(response2["body"])
        assert body["jobId"] == JOB_ID

    def test_handler_returns_400_for_missing_job_id(self) -> None:
        """Missing jobId should return 400 Invalid Request."""
        response = lambda_handler(with_rest_claims({}), context=None)

        assert response["statusCode"] == 400
        body = json.loads(response["body"])
        assert body["error"] == "InvalidRequest"

    def test_handler_returns_422_for_wrong_image_count(self) -> None:
        """A job with a wrong image count should return 422 Unprocessable Entity."""
        # Existing bucket has 1 image for JOB_ID, but create a new job with 2 images
        s3_client = boto3.client("s3", region_name="us-east-1")
        for name in ["a.png", "b.png"]:
            s3_client.put_object(
                Bucket=BUCKET_NAME,
                Key=f"uploads/{OTHER_JOB_ID}/{name}",
                Body=b"fake-image-bytes",
            )

        response = lambda_handler(with_rest_claims({"jobId": OTHER_JOB_ID}), context=None)

        assert response["statusCode"] == 422
        body = json.loads(response["body"])
        assert body["error"] == "MissingImages"
        assert body["imageCount"] == 2

    def test_handler_missing_upload_bucket_env_var_returns_500(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Missing UPLOAD_BUCKET_NAME environment variable should return 500 InternalError."""
        monkeypatch.delenv("UPLOAD_BUCKET_NAME")

        response = lambda_handler(with_rest_claims({"jobId": JOB_ID}), context=None)

        assert response["statusCode"] == 500
        body = json.loads(response["body"])
        assert body["error"] == "InternalError"
        assert "S3 bucket name" in body["message"]

    def test_handler_missing_jobs_table_env_var_returns_500(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Missing JOBS_TABLE_NAME environment variable should return 500 InternalError."""
        monkeypatch.delenv("JOBS_TABLE_NAME")

        response = lambda_handler(with_rest_claims({"jobId": JOB_ID}), context=None)

        assert response["statusCode"] == 500
        body = json.loads(response["body"])
        assert body["error"] == "InternalError"
        assert "DynamoDB table name" in body["message"]

    def test_handler_s3_client_error_returns_500(self) -> None:
        """An S3 ClientError (e.g. throttling) should return 500 InternalError."""
        with patch("handler.list_uploaded_images") as mock_list:
            mock_list.side_effect = ClientError(
                error_response={
                    "Error": {"Code": "ThrottlingException", "Message": "Rate exceeded"}
                },
                operation_name="ListObjectsV2",
            )

            response = lambda_handler(with_rest_claims({"jobId": JOB_ID}), context=None)

            assert response["statusCode"] == 500
            body = json.loads(response["body"])
            assert body["error"] == "InternalError"
            assert "Failed to list uploaded images" in body["message"]

    def test_handler_dynamodb_client_error_returns_500(self) -> None:
        """A DynamoDB ClientError (e.g. throttling) should return 500 InternalError."""
        with patch("handler.put_job_item") as mock_put:
            mock_put.side_effect = ClientError(
                error_response={
                    "Error": {"Code": "ProvisionedThroughputExceededException"}
                },
                operation_name="PutItem",
            )

            response = lambda_handler(with_rest_claims({"jobId": JOB_ID}), context=None)

            assert response["statusCode"] == 500
            body = json.loads(response["body"])
            assert body["error"] == "InternalError"
            assert "Failed to record job" in body["message"]

    def test_handler_dynamodb_race_condition_returns_500(self) -> None:
        """A RuntimeError from the race condition should return 500 InternalError."""
        with patch("handler.put_job_item") as mock_put:
            mock_put.side_effect = RuntimeError("Race condition detected")

            response = lambda_handler(with_rest_claims({"jobId": JOB_ID}), context=None)

            assert response["statusCode"] == 500
            body = json.loads(response["body"])
            assert body["error"] == "InternalError"
            assert "race condition" in body["message"]

    @staticmethod
    def _get_job_item(job_id: str = JOB_ID) -> dict[str, Any]:
        """Return the raw stored job item, or an empty dict when none exists."""
        dynamodb_client = boto3.client("dynamodb", region_name="us-east-1")
        response = dynamodb_client.get_item(TableName=TABLE_NAME, Key={"jobId": {"S": job_id}})
        return response.get("Item", {})

    @staticmethod
    def _set_job_status(job_id: str, job_status: str) -> None:
        """Overwrite a stored job's `jobStatus` to simulate progress made by another writer."""
        dynamodb_client = boto3.client("dynamodb", region_name="us-east-1")
        dynamodb_client.update_item(
            TableName=TABLE_NAME,
            Key={"jobId": {"S": job_id}},
            UpdateExpression="SET jobStatus = :status",
            ExpressionAttributeValues={":status": {"S": job_status}},
        )

    def test_new_job_is_owned_by_caller(self) -> None:
        """A first confirmation must record the caller's `sub` as the job's owner."""
        response = lambda_handler(with_rest_claims({"jobId": JOB_ID}), context=None)

        assert response["statusCode"] == 201
        assert self._get_job_item()["userId"] == {"S": USER_ID}

    def test_jwt_authorizer_shape_creates_job_for_caller(self) -> None:
        """The HTTP API JWT authorizer shape must authenticate the same way as REST."""
        response = lambda_handler(with_jwt_claims({"jobId": JOB_ID}), context=None)

        assert response["statusCode"] == 201
        assert self._get_job_item()["userId"] == {"S": USER_ID}

    @pytest.mark.parametrize(
        "event",
        [
            {"jobId": JOB_ID},
            {"jobId": JOB_ID, "requestContext": {}},
            {"jobId": JOB_ID, "requestContext": {"authorizer": {}}},
            {"jobId": JOB_ID, "requestContext": {"authorizer": {"claims": {}}}},
            {"jobId": JOB_ID, "requestContext": {"authorizer": {"claims": {"sub": "  "}}}},
        ],
    )
    def test_missing_caller_identity_returns_401_without_side_effects(
        self, event: dict
    ) -> None:
        """Without an authenticated caller there must be no S3 listing and no DynamoDB write."""
        with patch("handler.list_uploaded_images") as mock_list:
            response = lambda_handler(event, context=None)

        assert response["statusCode"] == 401
        body = json.loads(response["body"])
        assert body == {"error": "Unauthorized", "message": "Authentication is required."}
        mock_list.assert_not_called()
        assert self._get_job_item() == {}

    def test_authentication_is_checked_before_jobid_validation(self) -> None:
        """An unauthenticated caller with a malformed jobId gets 401, not a jobId hint."""
        response = lambda_handler({"jobId": "not-a-uuid"}, context=None)

        assert response["statusCode"] == 401

    def test_non_canonical_job_id_returns_400_before_s3_is_listed(self) -> None:
        """A jobId containing path characters must be rejected before it reaches S3."""
        with patch("handler.list_uploaded_images") as mock_list:
            response = lambda_handler(
                with_rest_claims({"jobId": f"{JOB_ID}/../other"}), context=None
            )

        assert response["statusCode"] == 400
        mock_list.assert_not_called()

    def test_duplicate_confirmation_by_other_user_returns_404_and_keeps_owner(self) -> None:
        """Another user's confirmation of an existing job must look like a missing job."""
        first = lambda_handler(with_rest_claims({"jobId": JOB_ID}, USER_ID), context=None)
        assert first["statusCode"] == 201

        response = lambda_handler(with_rest_claims({"jobId": JOB_ID}, OTHER_USER_ID), context=None)

        assert response["statusCode"] == 404
        assert json.loads(response["body"]) == {
            "error": "NotFound",
            "message": "jobId does not exist",
        }
        assert self._get_job_item()["userId"] == {"S": USER_ID}

    def test_duplicate_confirmation_of_legacy_item_without_owner_returns_404(self) -> None:
        """A job item without a `userId` (created before ownership) is never revealed."""
        dynamodb_client = boto3.client("dynamodb", region_name="us-east-1")
        dynamodb_client.put_item(
            TableName=TABLE_NAME,
            Item={"jobId": {"S": JOB_ID}, "jobStatus": {"S": "UPLOADED"}},
        )

        response = lambda_handler(with_rest_claims({"jobId": JOB_ID}), context=None)

        assert response["statusCode"] == 404

    @pytest.mark.parametrize("job_status", ["UPLOADED", "IN_PROGRESS", "PAINTED"])
    def test_duplicate_confirmation_by_owner_returns_real_job_status(
        self, job_status: str
    ) -> None:
        """The owner's duplicate confirmation must report the stored status, not a fixed one."""
        lambda_handler(with_rest_claims({"jobId": JOB_ID}), context=None)
        self._set_job_status(JOB_ID, job_status)

        response = lambda_handler(with_rest_claims({"jobId": JOB_ID}), context=None)

        assert response["statusCode"] == 200
        assert json.loads(response["body"]) == {"jobId": JOB_ID, "jobStatus": job_status}

    def test_s3_transport_error_returns_500(self) -> None:
        """A transport failure (e.g. read timeout) on S3 must become a 500, not an escape."""
        timeout = ReadTimeoutError(endpoint_url="https://s3.eu-central-1.amazonaws.com")
        with patch("handler.list_uploaded_images", side_effect=timeout):
            response = lambda_handler(with_rest_claims({"jobId": JOB_ID}), context=None)

        assert response["statusCode"] == 500
        body = json.loads(response["body"])
        assert body == {"error": "InternalError", "message": "Failed to list uploaded images."}

    def test_dynamodb_transport_error_returns_500(self) -> None:
        """A transport failure (e.g. read timeout) on DynamoDB must become a 500."""
        timeout = ReadTimeoutError(endpoint_url="https://dynamodb.eu-central-1.amazonaws.com")
        with patch("handler.put_job_item", side_effect=timeout):
            response = lambda_handler(with_rest_claims({"jobId": JOB_ID}), context=None)

        assert response["statusCode"] == 500
        body = json.loads(response["body"])
        assert body == {"error": "InternalError", "message": "Failed to record job."}
