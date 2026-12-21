"""Tests for the result Lambda handler.

Covers SQS message parsing and status validation, presigned URL generation (result files and
the image alone), Vallejo colour matching and grouping, the missing-result-file (`NoSuchKey`)
data failure, connectionId lookup (including the strongly consistent read), WebSocket
delivery, and the orchestration flow including failure paths and the image-only `PAINTED`
message.
"""

import copy
import json
import logging
import sys
from typing import ClassVar
from unittest.mock import MagicMock, patch

import boto3
import pytest
from botocore.exceptions import ClientError, EndpointConnectionError
from moto import mock_aws

import handler
from handler import (
    find_vallejo_colors,
    generate_image_url,
    generate_result_urls,
    get_connection_id,
    lambda_handler,
    parse_message,
    send_to_connection,
    store_vallejo_result,
)
from job_not_found_error import JobNotFoundError
from job_status import JobStatus
from result_message import ResultMessage

PAINT_BUCKET = "test-paint-bucket"
STATIC_BUCKET = "test-static-bucket"
TABLE_NAME = "test-jobs-table"
WS_BASE_URL = "wss://abc123.execute-api.us-east-1.amazonaws.com/prod/"
WS_ENDPOINT = "https://abc123.execute-api.us-east-1.amazonaws.com/prod"
JOB_ID = "123e4567-e89b-12d3-a456-426614174000"
CONNECTION_ID = "conn-1"


def _event(body) -> dict:
    """Build an SQS event; non-string bodies are JSON-encoded."""
    return {"Records": [{"body": body if isinstance(body, str) else json.dumps(body)}]}


def _client_error(code: str) -> ClientError:
    """Build a botocore ClientError with the given error code."""
    return ClientError({"Error": {"Code": code, "Message": "x"}}, "Op")


@pytest.fixture(autouse=True)
def env(monkeypatch):
    """Set required environment variables."""
    monkeypatch.setenv("PAINT_BUCKET_NAME", PAINT_BUCKET)
    monkeypatch.setenv("STATIC_BUCKET_NAME", STATIC_BUCKET)
    monkeypatch.setenv("JOBS_TABLE_NAME", TABLE_NAME)
    monkeypatch.setenv("VITE_WS_BASE_URL", WS_BASE_URL)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    handler._get_client.cache_clear()
    handler._get_management_client.cache_clear()
    handler._load_vallejo_palette.cache_clear()


@pytest.fixture
def jobs_table(env):
    """Create a mocked DynamoDB jobs table."""
    with mock_aws():
        client = boto3.client("dynamodb", region_name="us-east-1")
        client.create_table(
            TableName=TABLE_NAME,
            KeySchema=[{"AttributeName": "jobId", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "jobId", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST",
        )
        yield client


class TestParseMessage:
    def test_returns_job_id_and_status(self):
        assert parse_message(_event({"jobId": f" {JOB_ID} ", "status": "COMPLETED"})) == (
            ResultMessage(job_id=JOB_ID, status=JobStatus.COMPLETED)
        )

    @pytest.mark.parametrize("status", ["COMPLETED", "FAILED", "PAINTED"])
    def test_status_is_a_job_status_member(self, status):
        """A known status is returned as a `JobStatus` member, not a raw string."""
        assert parse_message(_event({"jobId": JOB_ID, "status": status})).status is (
            JobStatus(status)
        )

    @pytest.mark.parametrize(("raw", "expected"), [(" COMPLETED ", JobStatus.COMPLETED)])
    def test_status_is_trimmed_before_validation(self, raw, expected):
        assert parse_message(_event({"jobId": JOB_ID, "status": raw})).status is expected

    def test_returns_trimmed_failure_message(self):
        event = _event({"jobId": JOB_ID, "status": "FAILED", "message": "  boom "})
        assert parse_message(event).failure_message == "boom"

    @pytest.mark.parametrize("message", [None, "", "  ", 5])
    def test_ignores_missing_or_invalid_failure_message(self, message):
        body = {"jobId": JOB_ID, "status": "FAILED", "message": message}
        assert parse_message(_event(body)).failure_message is None

    @pytest.mark.parametrize(
        "event",
        [
            {},
            {"Records": []},
            {"Records": {"0": {}}},
            {"Records": ["not a record"]},
            {"Records": [{"body": 5}]},
            _event("not json"),
            _event("[1]"),
            _event({"status": "COMPLETED"}),
            _event({"jobId": "  ", "status": "COMPLETED"}),
            _event({"jobId": JOB_ID}),
            _event({"jobId": JOB_ID, "status": ""}),
            _event({"jobId": JOB_ID, "status": 5}),
            _event({"jobId": 5, "status": "COMPLETED"}),
        ],
    )
    def test_returns_none_for_invalid_message(self, event):
        assert parse_message(event) is None

    @pytest.mark.parametrize(
        "status", ["UPLOADED", "IN_PROGRESS", "completed", "UNKNOWN", "COMPLETED FAILED"]
    )
    def test_rejects_status_that_is_not_a_job_status(self, status):
        """Unknown statuses are rejected so they never reach the WebSocket push."""
        assert parse_message(_event({"jobId": JOB_ID, "status": status})) is None


class TestGenerateResultUrls:
    @mock_aws
    def test_returns_presigned_urls_for_both_files(self):
        urls = generate_result_urls(JOB_ID)
        assert f"painted_images/{JOB_ID}/result_vallejo.json" in urls["resultUrl"]
        assert f"painted_images/{JOB_ID}/image_0.png" in urls["imageUrl"]
        assert PAINT_BUCKET in urls["resultUrl"]

    def test_raises_key_error_when_bucket_not_configured(self, monkeypatch):
        monkeypatch.delenv("PAINT_BUCKET_NAME")
        with pytest.raises(KeyError):
            generate_result_urls(JOB_ID)


class TestGenerateImageUrl:
    @mock_aws
    def test_returns_presigned_url_for_the_image_only(self):
        url = generate_image_url(JOB_ID)
        assert f"painted_images/{JOB_ID}/image_0.png" in url
        assert PAINT_BUCKET in url
        assert "result_vallejo.json" not in url

    def test_presigns_get_object_with_the_shared_expiry(self):
        s3 = MagicMock()
        s3.generate_presigned_url.return_value = "i"
        with patch("handler._get_client", return_value=s3):
            assert generate_image_url(JOB_ID) == "i"
        s3.generate_presigned_url.assert_called_once_with(
            "get_object",
            Params={"Bucket": PAINT_BUCKET, "Key": f"painted_images/{JOB_ID}/image_0.png"},
            ExpiresIn=handler.PRESIGNED_URL_TTL_SECONDS,
        )

    def test_missing_paint_bucket_name_env_var_raises_key_error(self, monkeypatch):
        monkeypatch.delenv("PAINT_BUCKET_NAME")
        with pytest.raises(KeyError):
            generate_image_url(JOB_ID)


PALETTE_CSV = (
    "reference,Color,name,r,g,b,hex\n"
    "70.740,70.740,Cam. Middle Brown,72,59,33,#483B21\n"
    "70.741,70.741,Cam. Black Green,42,45,40,#2A2D28\n"
    "70.745,70.745,Dark Rose,120,83,84,#785354\n"
)
BLACK_GREEN = {
    "reference": "70.741",
    "Color": "70.741",
    "name": "Cam. Black Green",
    "r": 42,
    "g": 45,
    "b": 40,
    "hex": "#2A2D28",
}


@pytest.fixture
def buckets(env):
    """Create mocked paint/static buckets with the Vallejo CSV uploaded."""
    with mock_aws():
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket=PAINT_BUCKET)
        client.create_bucket(Bucket=STATIC_BUCKET)
        client.put_object(Bucket=STATIC_BUCKET, Key="vallejo/vallejo_colors.csv", Body=PALETTE_CSV)
        yield client


class TestFindVallejoColors:
    def test_adds_nearest_vallejo_color(self, buckets):
        result = find_vallejo_colors({"colors": [{"detail": "armor", "paint": "#2E4A6B"}]})
        assert result["colors"][0]["detail"] == "armor"
        assert result["colors"][0]["quantity"] == 1
        assert result["colors"][0]["vallejo_color"] == BLACK_GREEN

    def test_accepts_hex_without_hash_and_exact_match(self, buckets):
        result = find_vallejo_colors({"colors": [{"detail": "d", "paint": "785354"}]})
        assert result["colors"][0]["vallejo_color"]["name"] == "Dark Rose"

    def test_does_not_modify_input(self, buckets):
        source = {"colors": [{"detail": "d", "paint": "2A2D28"}]}
        find_vallejo_colors(source)
        assert "vallejo_color" not in source["colors"][0]

    def test_does_not_modify_input_when_grouping(self, buckets):
        """Merging entries must build new dicts instead of changing the caller's list."""
        source = {
            "colors": [
                {"detail": "helmet trim", "paint": "2E4A6B"},
                {"detail": "chest armor", "paint": "2A2D28"},
            ]
        }
        snapshot = copy.deepcopy(source)
        result = find_vallejo_colors(source)
        assert source == snapshot
        assert len(result["colors"]) == 1

    def test_merges_details_that_resolve_to_same_paint(self, buckets):
        """Details mapping to one Vallejo paint become one row: joined detail, summed quantity."""
        result = find_vallejo_colors(
            {
                "colors": [
                    {"detail": "helmet trim", "paint": "2E4A6B"},
                    {"detail": "chest armor", "paint": "2A2D28"},
                    {"detail": "shoulder armor", "paint": "2C2F2A"},
                ]
            }
        )
        assert result["colors"] == [
            {
                "detail": "helmet trim, chest armor, shoulder armor",
                "quantity": 3,
                "paint": "2E4A6B",
                "vallejo_color": BLACK_GREEN,
            }
        ]

    def test_groups_keep_order_of_first_appearance(self, buckets):
        """Unique and merged colours are emitted in the order their paint first appears."""
        result = find_vallejo_colors(
            {
                "colors": [
                    {"detail": "cheek guard", "paint": "785354"},
                    {"detail": "helmet trim", "paint": "2E4A6B"},
                    {"detail": "chest armor", "paint": "785354"},
                    {"detail": "base", "paint": "483B21"},
                ]
            }
        )
        summary = [
            (color["detail"], color["quantity"], color["vallejo_color"]["reference"])
            for color in result["colors"]
        ]
        assert summary == [
            ("cheek guard, chest armor", 2, "70.745"),
            ("helmet trim", 1, "70.741"),
            ("base", 1, "70.740"),
        ]

    def test_returns_empty_colors_and_keeps_other_keys(self, buckets):
        result = find_vallejo_colors({"colors": [], "name": "Knight"})
        assert result == {"colors": [], "name": "Knight"}

    @pytest.mark.parametrize(
        "bad_entry",
        [
            {"paint": "2A2D28"},
            {"detail": None, "paint": "2A2D28"},
            {"detail": 5, "paint": "2A2D28"},
        ],
    )
    def test_raises_value_error_for_non_string_detail(self, buckets, bad_entry):
        """A non-string detail is rejected even when it shares a paint with a valid entry."""
        colors = [{"detail": "helmet trim", "paint": "2A2D28"}, bad_entry]
        with pytest.raises(ValueError):
            find_vallejo_colors({"colors": colors})

    def test_reads_csv_only_once(self, buckets):
        find_vallejo_colors({"colors": []})
        buckets.delete_object(Bucket=STATIC_BUCKET, Key="vallejo/vallejo_colors.csv")
        find_vallejo_colors({"colors": []})

    @pytest.mark.parametrize(
        "payload",
        [{}, {"colors": "x"}, {"colors": ["x"]}, {"colors": [{"paint": "xyz"}]}, {"colors": [{}]}],
    )
    def test_raises_value_error_for_invalid_result(self, buckets, payload):
        with pytest.raises(ValueError):
            find_vallejo_colors(payload)

    def test_raises_value_error_for_malformed_csv(self, buckets):
        buckets.put_object(
            Bucket=STATIC_BUCKET,
            Key="vallejo/vallejo_colors.csv",
            Body="reference,Color,name,r,g,b,hex\n1,1,x,a,b,c,#000000\n",
        )
        with pytest.raises(ValueError):
            find_vallejo_colors({"colors": []})

    def test_raises_client_error_when_csv_missing(self, buckets):
        buckets.delete_object(Bucket=STATIC_BUCKET, Key="vallejo/vallejo_colors.csv")
        with pytest.raises(ClientError):
            find_vallejo_colors({"colors": []})

    def test_raises_key_error_when_static_bucket_not_configured(self, monkeypatch):
        monkeypatch.delenv("STATIC_BUCKET_NAME")
        with pytest.raises(KeyError):
            find_vallejo_colors({"colors": []})


class TestStoreVallejoResult:
    KEY = f"painted_images/{JOB_ID}/result.json"

    def test_writes_enriched_json_and_keeps_original(self, buckets):
        original = json.dumps({"colors": [{"detail": "armor", "paint": "2E4A6B"}]})
        buckets.put_object(Bucket=PAINT_BUCKET, Key=self.KEY, Body=original)

        store_vallejo_result(JOB_ID)

        stored = buckets.get_object(
            Bucket=PAINT_BUCKET, Key=f"painted_images/{JOB_ID}/result_vallejo.json"
        )["Body"].read()
        assert json.loads(stored)["colors"][0]["quantity"] == 1
        assert json.loads(stored)["colors"][0]["vallejo_color"] == BLACK_GREEN
        assert buckets.get_object(Bucket=PAINT_BUCKET, Key=self.KEY)["Body"].read() == (
            original.encode()
        )

    def test_writes_one_row_per_vallejo_paint(self, buckets):
        """The persisted file, which the frontend reads, must not repeat a paint."""
        original = json.dumps(
            {
                "colors": [
                    {"detail": "helmet trim", "paint": "2E4A6B"},
                    {"detail": "chest armor", "paint": "2A2D28"},
                ]
            }
        )
        buckets.put_object(Bucket=PAINT_BUCKET, Key=self.KEY, Body=original)

        store_vallejo_result(JOB_ID)

        stored = buckets.get_object(
            Bucket=PAINT_BUCKET, Key=f"painted_images/{JOB_ID}/result_vallejo.json"
        )["Body"].read()
        colors = json.loads(stored)["colors"]
        assert [(color["detail"], color["quantity"]) for color in colors] == [
            ("helmet trim, chest armor", 2)
        ]

    @pytest.mark.parametrize("body", ["not json", "[1]"])
    def test_raises_value_error_for_invalid_result_file(self, buckets, body):
        buckets.put_object(Bucket=PAINT_BUCKET, Key=self.KEY, Body=body)
        with pytest.raises(ValueError):
            store_vallejo_result(JOB_ID)

    def test_raises_value_error_when_result_missing(self, buckets):
        """A missing result.json (NoSuchKey) is a permanent data failure, not an S3 outage."""
        with pytest.raises(ValueError, match="result.json not found"):
            store_vallejo_result(JOB_ID)

    def test_raises_client_error_for_other_s3_errors(self, buckets):
        """Only NoSuchKey is converted; other S3 errors stay transient and propagate."""
        with patch("handler._get_client") as get_client:
            get_client.return_value.get_object.side_effect = _client_error("SlowDown")
            with pytest.raises(ClientError):
                store_vallejo_result(JOB_ID)


class TestGetConnectionId:
    def test_returns_connection_id(self, jobs_table):
        jobs_table.put_item(
            TableName=TABLE_NAME,
            Item={"jobId": {"S": JOB_ID}, "connectionId": {"S": CONNECTION_ID}},
        )
        assert get_connection_id(JOB_ID) == CONNECTION_ID

    def test_returns_none_when_no_connection_attached(self, jobs_table):
        jobs_table.put_item(TableName=TABLE_NAME, Item={"jobId": {"S": JOB_ID}})
        assert get_connection_id(JOB_ID) is None

    def test_raises_job_not_found_error_when_job_missing(self, jobs_table):
        with pytest.raises(JobNotFoundError):
            get_connection_id(JOB_ID)

    def test_raises_key_error_when_table_not_configured(self, monkeypatch):
        monkeypatch.delenv("JOBS_TABLE_NAME")
        with pytest.raises(KeyError):
            get_connection_id(JOB_ID)

    def test_reads_job_with_strongly_consistent_read(self, monkeypatch):
        """The connectionId lookup must request ConsistentRead so replica lag cannot drop a result."""
        monkeypatch.setenv("JOBS_TABLE_NAME", TABLE_NAME)
        dynamodb = MagicMock()
        dynamodb.get_item.return_value = {"Item": {"connectionId": {"S": CONNECTION_ID}}}
        with patch("handler._get_client", return_value=dynamodb):
            assert get_connection_id(JOB_ID) == CONNECTION_ID

        dynamodb.get_item.assert_called_once_with(
            TableName=TABLE_NAME,
            Key={"jobId": {"S": JOB_ID}},
            ConsistentRead=True,
        )


class TestSendToConnection:
    def test_posts_json_payload(self):
        client = MagicMock()
        with patch("handler.boto3.client", return_value=client) as factory:
            assert send_to_connection(CONNECTION_ID, {"a": 1}) is True
        factory.assert_called_once_with("apigatewaymanagementapi", endpoint_url=WS_ENDPOINT)
        client.post_to_connection.assert_called_once_with(
            ConnectionId=CONNECTION_ID, Data=b'{"a": 1}'
        )

    def test_returns_false_when_connection_is_gone(self):
        client = MagicMock()
        client.post_to_connection.side_effect = _client_error("GoneException")
        with patch("handler.boto3.client", return_value=client):
            assert send_to_connection(CONNECTION_ID, {}) is False

    def test_reraises_other_client_errors(self):
        client = MagicMock()
        client.post_to_connection.side_effect = _client_error("ForbiddenException")
        with patch("handler.boto3.client", return_value=client), pytest.raises(ClientError):
            send_to_connection(CONNECTION_ID, {})

    def test_raises_key_error_when_endpoint_not_configured(self, monkeypatch):
        monkeypatch.delenv("VITE_WS_BASE_URL")
        with pytest.raises(KeyError):
            send_to_connection(CONNECTION_ID, {})


class TestLambdaHandler:
    COMPLETED: ClassVar[dict[str, str]] = {"jobId": JOB_ID, "status": "COMPLETED"}
    PAINTED: ClassVar[dict[str, str]] = {"jobId": JOB_ID, "status": "PAINTED"}

    def test_sends_urls_for_completed_job(self):
        with patch("handler.get_connection_id", return_value=CONNECTION_ID), patch(
            "handler.store_vallejo_result"
        ) as store, patch(
            "handler.generate_result_urls",
            return_value={"resultUrl": "r", "imageUrl": "i"},
        ), patch("handler.send_to_connection", return_value=True) as send:
            lambda_handler(_event(self.COMPLETED), None)
        store.assert_called_once_with(JOB_ID)
        send.assert_called_once_with(
            CONNECTION_ID,
            {"jobId": JOB_ID, "status": "COMPLETED", "resultUrl": "r", "imageUrl": "i"},
        )

    def test_sends_status_only_for_non_completed_job(self):
        with patch("handler.get_connection_id", return_value=CONNECTION_ID), patch(
            "handler.generate_result_urls"
        ) as presign, patch("handler.send_to_connection", return_value=True) as send:
            lambda_handler(_event({"jobId": JOB_ID, "status": "FAILED"}), None)
        presign.assert_not_called()
        send.assert_called_once_with(CONNECTION_ID, {"jobId": JOB_ID, "status": "FAILED"})

    def test_sends_only_image_url_for_painted_job(self):
        """PAINTED carries just the image URL: no result URL, no Vallejo step, no extra keys."""
        with patch("handler.get_connection_id", return_value=CONNECTION_ID), patch(
            "handler.store_vallejo_result"
        ) as store, patch("handler.generate_result_urls") as result_urls, patch(
            "handler.generate_image_url", return_value="i"
        ) as image_url, patch("handler.send_to_connection", return_value=True) as send:
            lambda_handler(_event(self.PAINTED), None)
        store.assert_not_called()
        result_urls.assert_not_called()
        image_url.assert_called_once_with(JOB_ID)
        send.assert_called_once_with(
            CONNECTION_ID, {"jobId": JOB_ID, "status": "PAINTED", "imageUrl": "i"}
        )

    def test_painted_job_does_not_read_or_write_result_files(self, env):
        """With real S3 and no result.json, PAINTED still succeeds and leaves the bucket empty."""
        with mock_aws():
            s3 = boto3.client("s3", region_name="us-east-1")
            s3.create_bucket(Bucket=PAINT_BUCKET)
            dynamodb = boto3.client("dynamodb", region_name="us-east-1")
            dynamodb.create_table(
                TableName=TABLE_NAME,
                KeySchema=[{"AttributeName": "jobId", "KeyType": "HASH"}],
                AttributeDefinitions=[{"AttributeName": "jobId", "AttributeType": "S"}],
                BillingMode="PAY_PER_REQUEST",
            )
            dynamodb.put_item(
                TableName=TABLE_NAME,
                Item={"jobId": {"S": JOB_ID}, "connectionId": {"S": CONNECTION_ID}},
            )
            with patch("handler.send_to_connection", return_value=True) as send:
                lambda_handler(_event(self.PAINTED), None)
            stored_keys = s3.list_objects_v2(Bucket=PAINT_BUCKET).get("Contents", [])

        (connection_id, message), _ = send.call_args
        assert connection_id == CONNECTION_ID
        assert set(message) == {"jobId", "status", "imageUrl"}
        assert (message["jobId"], message["status"]) == (JOB_ID, "PAINTED")
        assert f"painted_images/{JOB_ID}/image_0.png" in message["imageUrl"]
        assert stored_keys == []

    def test_skips_sending_painted_job_when_it_has_no_connection(self):
        with patch("handler.get_connection_id", return_value=None), patch(
            "handler.generate_image_url"
        ) as image_url, patch("handler.send_to_connection") as send:
            lambda_handler(_event(self.PAINTED), None)
        image_url.assert_not_called()
        send.assert_not_called()

    def test_acknowledges_painted_job_when_connection_is_gone(self, log_records):
        with patch("handler.get_connection_id", return_value=CONNECTION_ID), patch(
            "handler.generate_image_url", return_value="i"
        ), patch("handler.send_to_connection", return_value=False):
            lambda_handler(_event(self.PAINTED), None)
        warning_stages = [
            record.stage for record in log_records if record.levelname == "WARNING"
        ]
        assert warning_stages == ["send"]

    def test_reraises_image_presign_errors_for_painted_job(self, log_records):
        with (
            patch("handler.get_connection_id", return_value=CONNECTION_ID),
            patch(
                "handler.generate_image_url", side_effect=_client_error("AccessDenied")
            ),
            patch("handler.send_to_connection") as send,
            pytest.raises(ClientError),
        ):
            lambda_handler(_event(self.PAINTED), None)
        send.assert_not_called()
        errors = [record for record in log_records if record.levelname == "ERROR"]
        assert errors
        failure = errors[0]
        assert (failure.stage, failure.jobId) == ("presign", JOB_ID)
        assert failure.exc_info is not None

    def test_logs_shared_json_line_with_service_and_job_id(self, capsys):
        logging.getLogger("result").handlers[0].stream = sys.stdout
        with patch("handler.get_connection_id", return_value=None):
            lambda_handler(_event(self.PAINTED), None)
        lines = capsys.readouterr().out.strip().splitlines()
        assert lines
        record = json.loads(lines[0])
        assert {"timestamp", "level", "service", "jobId", "message"} <= set(record)
        assert (record["service"], record["jobId"]) == ("result", JOB_ID)

    def test_reraises_send_errors_for_painted_job(self):
        with (
            patch("handler.get_connection_id", return_value=CONNECTION_ID),
            patch("handler.generate_image_url", return_value="i"),
            patch("handler.send_to_connection", side_effect=_client_error("Forbidden")),
            pytest.raises(ClientError),
        ):
            lambda_handler(_event(self.PAINTED), None)

    def test_forwards_failure_message_for_failed_job(self):
        event = _event({"jobId": JOB_ID, "status": "FAILED", "message": "Painting failed: X"})
        with patch("handler.get_connection_id", return_value=CONNECTION_ID), patch(
            "handler.send_to_connection", return_value=True
        ) as send:
            lambda_handler(event, None)
        send.assert_called_once_with(
            CONNECTION_ID,
            {"jobId": JOB_ID, "status": "FAILED", "message": "Painting failed: X"},
        )

    def test_raises_value_error_for_invalid_message(self):
        with pytest.raises(ValueError):
            lambda_handler(_event("garbage"), None)

    def test_raises_value_error_for_unknown_status_without_lookup(self):
        """An unknown status is rejected before any DynamoDB or WebSocket call."""
        with patch("handler.get_connection_id") as lookup, patch(
            "handler.send_to_connection"
        ) as send, pytest.raises(ValueError):
            lambda_handler(_event({"jobId": JOB_ID, "status": "IN_PROGRESS"}), None)
        lookup.assert_not_called()
        send.assert_not_called()

    def test_missing_result_json_sends_failed_message_and_acknowledges(self, env):
        """A COMPLETED job whose result.json is missing tells the client FAILED instead of retrying."""
        with mock_aws():
            s3 = boto3.client("s3", region_name="us-east-1")
            s3.create_bucket(Bucket=PAINT_BUCKET)
            s3.create_bucket(Bucket=STATIC_BUCKET)
            s3.put_object(Bucket=STATIC_BUCKET, Key="vallejo/vallejo_colors.csv", Body=PALETTE_CSV)
            dynamodb = boto3.client("dynamodb", region_name="us-east-1")
            dynamodb.create_table(
                TableName=TABLE_NAME,
                KeySchema=[{"AttributeName": "jobId", "KeyType": "HASH"}],
                AttributeDefinitions=[{"AttributeName": "jobId", "AttributeType": "S"}],
                BillingMode="PAY_PER_REQUEST",
            )
            dynamodb.put_item(
                TableName=TABLE_NAME,
                Item={"jobId": {"S": JOB_ID}, "connectionId": {"S": CONNECTION_ID}},
            )
            with patch("handler.send_to_connection", return_value=True) as send:
                lambda_handler(_event(self.COMPLETED), None)

        send.assert_called_once_with(
            CONNECTION_ID,
            {"jobId": JOB_ID, "status": "FAILED", "message": "Result failed: ValueError"},
        )

    def test_raises_value_error_when_job_not_found(self):
        with (
            patch("handler.get_connection_id", side_effect=JobNotFoundError("missing")),
            pytest.raises(ValueError),
        ):
            lambda_handler(_event(self.COMPLETED), None)

    def test_propagates_missing_configuration(self, monkeypatch):
        monkeypatch.delenv("JOBS_TABLE_NAME")
        with pytest.raises(KeyError):
            lambda_handler(_event(self.COMPLETED), None)

    def test_skips_sending_when_job_has_no_connection(self):
        with patch("handler.get_connection_id", return_value=None), patch(
            "handler.send_to_connection"
        ) as send:
            lambda_handler(_event(self.COMPLETED), None)
        send.assert_not_called()

    def test_acknowledges_message_when_connection_is_gone(self):
        with patch("handler.get_connection_id", return_value=CONNECTION_ID), patch(
            "handler.store_vallejo_result"
        ), patch("handler.generate_result_urls", return_value={}), patch(
            "handler.send_to_connection", return_value=False
        ):
            lambda_handler(_event(self.COMPLETED), None)

    def test_reraises_dynamodb_errors(self):
        with (
            patch("handler.get_connection_id", side_effect=_client_error("Throttling")),
            pytest.raises(ClientError),
        ):
            lambda_handler(_event(self.COMPLETED), None)

    def test_reraises_presign_errors(self):
        with (
            patch("handler.get_connection_id", return_value=CONNECTION_ID),
            patch("handler.store_vallejo_result"),
            patch("handler.generate_result_urls", side_effect=_client_error("AccessDenied")),
            pytest.raises(ClientError),
        ):
            lambda_handler(_event(self.COMPLETED), None)

    def test_reraises_send_errors(self):
        with (
            patch("handler.get_connection_id", return_value=CONNECTION_ID),
            patch("handler.store_vallejo_result"),
            patch("handler.generate_result_urls", return_value={}),
            patch(
                "handler.send_to_connection", side_effect=_client_error("Forbidden")
            ),
            pytest.raises(ClientError),
        ):
            lambda_handler(_event(self.COMPLETED), None)

    def test_reraises_vallejo_client_errors_without_sending(self):
        with (
            patch("handler.get_connection_id", return_value=CONNECTION_ID),
            patch(
                "handler.store_vallejo_result", side_effect=_client_error("AccessDenied")
            ),
            patch("handler.send_to_connection") as send,
            pytest.raises(ClientError),
        ):
            lambda_handler(_event(self.COMPLETED), None)
        send.assert_not_called()

    def test_reports_failure_for_invalid_result_data(self):
        with patch("handler.get_connection_id", return_value=CONNECTION_ID), patch(
            "handler.store_vallejo_result", side_effect=ValueError("secret detail")
        ), patch("handler.generate_result_urls") as presign, patch(
            "handler.send_to_connection", return_value=True
        ) as send:
            lambda_handler(_event(self.COMPLETED), None)
        presign.assert_not_called()
        send.assert_called_once_with(
            CONNECTION_ID,
            {"jobId": JOB_ID, "status": "FAILED", "message": "Result failed: ValueError"},
        )

    @pytest.mark.parametrize(
        "send_outcome",
        [
            _client_error("Forbidden"),
            EndpointConnectionError(endpoint_url="https://example.invalid"),
            False,
        ],
    )
    def test_acknowledges_message_when_failure_report_not_delivered(self, send_outcome):
        """A failed failure-report send is logged and must not mask the data failure."""
        side_effect = send_outcome if isinstance(send_outcome, Exception) else None
        with patch("handler.get_connection_id", return_value=CONNECTION_ID), patch(
            "handler.store_vallejo_result", side_effect=ValueError("bad")
        ), patch(
            "handler.send_to_connection", side_effect=side_effect, return_value=send_outcome
        ):
            lambda_handler(_event(self.COMPLETED), None)
