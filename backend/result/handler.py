"""AWS Lambda handler for the result Lambda.

Triggered by SQS when the paint Lambda has painted the image (`PAINTED`), when the bedrock
Lambda finishes a job (`COMPLETED`), or when either reports a failure. Looks up the job's
WebSocket connectionId in DynamoDB. For painted jobs it presigns the image URL only; for
completed jobs it enriches the bedrock result JSON with the nearest Vallejo paints and
presigns download URLs for the result files. Pushes the outcome to the client through the
API Gateway WebSocket management API.
"""
import csv
import functools
import io
import json
import os
from typing import Any

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from job_not_found_error import JobNotFoundError
from job_status import JobStatus
from miniature_logging import UNKNOWN, StructuredLoggerAdapter, configure_logger
from result_message import ResultMessage

logger = configure_logger("result")

RESULT_JSON_NAME = "result.json"
RESULT_IMAGE_NAME = "image_0.png"
VALLEJO_RESULT_JSON_NAME = "result_vallejo.json"
VALLEJO_CSV_KEY = "vallejo/vallejo_colors.csv"
# One hour is long enough for the browser to fetch both files after the WebSocket message
# arrives, and short enough that a leaked URL stops working soon.
PRESIGNED_URL_TTL_SECONDS = 3600


@functools.cache
def _get_client(service_name: str) -> Any:
    """Return a boto3 client, created at most once per execution context."""
    return boto3.client(service_name)


@functools.cache
def _get_management_client(endpoint_url: str) -> Any:
    """Return an API Gateway management API client for one endpoint, created at most once."""
    return boto3.client("apigatewaymanagementapi", endpoint_url=endpoint_url)


def parse_message(event: dict[str, Any]) -> ResultMessage | None:
    """Parse and validate the first SQS record of a result-queue event.

    Never raises: every malformed shape returns `None`. A `status` that is not a `JobStatus`
    value (`PAINTED`, `COMPLETED` or `FAILED`) is rejected here, so an unknown status never
    reaches the WebSocket push.

    Args:
        event: Lambda event dict from an SQS trigger.

    Returns:
        A `ResultMessage` with trimmed `job_id`, a `JobStatus` `status`, plus the optional
        trimmed failure `message`. `None` if `Records` is missing or not a non-empty list, the
        record is not an object, the body is not a JSON object, or `jobId` is missing, not a
        string or blank, or `status` is missing, not a string, blank or not a `JobStatus`.
    """
    records = event.get("Records") if isinstance(event, dict) else None
    if not isinstance(records, list) or not records:
        return None
    record = records[0]
    if not isinstance(record, dict):
        return None

    try:
        body = json.loads(record.get("body", ""))
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(body, dict):
        return None

    job_id = body.get("jobId")
    status = body.get("status")
    if not (isinstance(job_id, str) and job_id.strip()):
        return None
    if not (isinstance(status, str) and status.strip()):
        return None
    try:
        job_status = JobStatus(status.strip())
    except ValueError:
        return None

    failure_message = body.get("message")
    if not (isinstance(failure_message, str) and failure_message.strip()):
        failure_message = None

    return ResultMessage(
        job_id=job_id.strip(),
        status=job_status,
        failure_message=failure_message.strip() if failure_message else None,
    )


def _parse_hex(value: Any) -> tuple[int, int, int]:
    """Convert a `RRGGBB` / `#RRGGBB` hex string to an `(r, g, b)` tuple.

    Raises:
        ValueError: If the value is not a 6-digit hex colour.
    """
    if not isinstance(value, str):
        raise ValueError(  # noqa: TRY004 - ValueError is the contract
            f"Invalid hex colour: {value!r}"
        )
    digits = value.strip().lstrip("#")
    if len(digits) != 6:
        raise ValueError(f"Invalid hex colour: {value!r}")
    return int(digits[0:2], 16), int(digits[2:4], 16), int(digits[4:6], 16)


@functools.lru_cache(maxsize=1)
def _load_vallejo_palette() -> tuple[dict[str, Any], ...]:
    """Read and parse `vallejo/vallejo_colors.csv` from `STATIC_BUCKET_NAME`.

    The CSV is static, so the parsed palette is cached for the life of the execution
    context. Failures raise before anything is cached. Tests reset it with
    `_load_vallejo_palette.cache_clear()`.

    Returns:
        Rows with the CSV columns, where `r`, `g` and `b` are converted to `int`.

    Raises:
        botocore.exceptions.ClientError: Propagated on S3 read failure.
        KeyError: If `STATIC_BUCKET_NAME` is not set.
        ValueError: If the CSV is malformed or contains no colours.
    """
    bucket_name = os.environ["STATIC_BUCKET_NAME"]
    response = _get_client("s3").get_object(Bucket=bucket_name, Key=VALLEJO_CSV_KEY)
    body = response["Body"].read()

    palette = []
    for row in csv.DictReader(io.StringIO(body.decode("utf-8-sig"))):
        try:
            palette.append({**row, "r": int(row["r"]), "g": int(row["g"]), "b": int(row["b"])})
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"Malformed row in {VALLEJO_CSV_KEY}: {row}") from exc
    if not palette:
        raise ValueError(f"{VALLEJO_CSV_KEY} contains no colours")

    return tuple(palette)


def _group_by_vallejo_color(colors: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge colour entries that resolve to the same Vallejo paint into one entry.

    Entries are keyed by `vallejo_color["reference"]`, so a paint that several details
    resolve to is listed once (the key is the palette row, not the input hex, so near-equal
    input colours that match the same paint also merge). Groups keep the order of first
    appearance. The first member supplies `paint`, `vallejo_color` and any other keys;
    `detail` is the members' details joined with `", "`; `quantity` is the number of
    members. Inputs are not modified.

    Args:
        colors: Entries that each already carry a `vallejo_color` dict and a `detail`.

    Returns:
        One entry per distinct Vallejo `reference`, in order of first appearance.

    Raises:
        ValueError: If an entry's `detail` is not a string (the join would fail).
    """
    groups: dict[str, list[dict[str, Any]]] = {}
    for color in colors:
        detail = color.get("detail")
        if not isinstance(detail, str):
            raise ValueError(  # noqa: TRY004 - ValueError is the contract
                f"Invalid detail in color entry: {detail!r}"
            )
        groups.setdefault(color["vallejo_color"]["reference"], []).append(color)

    return [
        {
            **members[0],
            "detail": ", ".join(member["detail"] for member in members),
            "quantity": len(members),
        }
        for members in groups.values()
    ]


def find_vallejo_colors(result_json: dict[str, Any]) -> dict[str, Any]:
    """Map every colour of the bedrock result JSON to a Vallejo paint, one row per paint.

    The nearest paint is the one with the smallest squared Euclidean distance in RGB
    space to the colour's `paint` hex value. Colours that resolve to the same paint are
    merged by `_group_by_vallejo_color`, so each output entry has `quantity` (how many
    input colours it covers) and a joined `detail`. The input is not modified.

    Args:
        result_json: Parsed `result.json` with a `colors` list of `{detail, paint}`.

    Returns:
        A copy of `result_json` whose `colors` list has one entry per Vallejo paint, each
        with `quantity` and a `vallejo_color` dict holding the palette row (`reference`,
        `Color`, `name`, `r`, `g`, `b`, `hex`). Other top-level keys are preserved.

    Raises:
        botocore.exceptions.ClientError: Propagated on S3 read failure.
        KeyError: If `STATIC_BUCKET_NAME` is not set.
        ValueError: If `colors` is missing, an entry has an invalid `paint` value, or an
            entry's `detail` is not a string.
    """
    colors = result_json.get("colors")
    if not isinstance(colors, list):
        raise ValueError(  # noqa: TRY004 - ValueError is the contract
            "Result JSON has no 'colors' list"
        )

    palette = _load_vallejo_palette()
    enriched_colors = []
    for color in colors:
        if not isinstance(color, dict):
            raise ValueError(  # noqa: TRY004 - ValueError is the contract
                f"Invalid color entry: {color!r}"
            )
        r, g, b = _parse_hex(color.get("paint"))
        nearest = min(
            palette,
            key=lambda row: (row["r"] - r) ** 2 + (row["g"] - g) ** 2 + (row["b"] - b) ** 2,
        )
        enriched_colors.append({**color, "vallejo_color": dict(nearest)})

    return {**result_json, "colors": _group_by_vallejo_color(enriched_colors)}


def store_vallejo_result(job_id: str) -> None:
    """Enrich the job's `result.json` with Vallejo colours and store it beside the original.

    Reads `painted_images/<job_id>/result.json` and writes the enriched JSON to
    `painted_images/<job_id>/result_vallejo.json`. The original file is left untouched, so
    the operation is safe to repeat when SQS redelivers the message.

    A missing `result.json` is a data failure, not a transient one: the bedrock Lambda only
    marks a job COMPLETED after storing it, so retrying cannot help. It is reported as
    `ValueError` so the caller can send the client a FAILED message. Other S3 errors are
    transient and propagate.

    Raises:
        botocore.exceptions.ClientError: Propagated on any S3 error other than `NoSuchKey`.
        KeyError: If `PAINT_BUCKET_NAME` or `STATIC_BUCKET_NAME` is not set.
        ValueError: If `result.json` is missing (`NoSuchKey`), is not valid JSON, or cannot be
            matched against the palette.
    """
    bucket_name = os.environ["PAINT_BUCKET_NAME"]
    s3_client = _get_client("s3")
    prefix = f"painted_images/{job_id}"

    try:
        response = s3_client.get_object(
            Bucket=bucket_name, Key=f"{prefix}/{RESULT_JSON_NAME}"
        )
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "NoSuchKey":
            raise ValueError(f"{RESULT_JSON_NAME} not found for job {job_id}") from exc
        raise
    body = response["Body"]
    try:
        result_json = json.loads(body.read())
    except json.JSONDecodeError as exc:
        raise ValueError(f"{RESULT_JSON_NAME} is not valid JSON") from exc
    if not isinstance(result_json, dict):
        raise ValueError(  # noqa: TRY004 - ValueError is the contract
            f"{RESULT_JSON_NAME} must contain a JSON object"
        )

    s3_client.put_object(
        Bucket=bucket_name,
        Key=f"{prefix}/{VALLEJO_RESULT_JSON_NAME}",
        Body=json.dumps(find_vallejo_colors(result_json)).encode("utf-8"),
        ContentType="application/json",
    )


def _presign_job_file(job_id: str, file_name: str) -> str:
    """Return a presigned GET URL for one file under the job's `painted_images/` prefix.

    Presigning does not check that the object exists.

    Raises:
        botocore.exceptions.ClientError: Propagated on presigned URL generation failure.
        KeyError: If `PAINT_BUCKET_NAME` environment variable is not set.
    """
    bucket_name = os.environ["PAINT_BUCKET_NAME"]
    return _get_client("s3").generate_presigned_url(
        "get_object",
        Params={"Bucket": bucket_name, "Key": f"painted_images/{job_id}/{file_name}"},
        ExpiresIn=PRESIGNED_URL_TTL_SECONDS,
    )


def generate_result_urls(job_id: str) -> dict[str, str]:
    """Generate presigned GET URLs for the result files of a job.

    Files are expected under `painted_images/<job_id>/` in `PAINT_BUCKET_NAME`.

    Args:
        job_id: The job id used as the S3 key prefix.

    Returns:
        Dict with `resultUrl` (result_vallejo.json) and `imageUrl` (image_0.png).

    Raises:
        botocore.exceptions.ClientError: Propagated on presigned URL generation failure.
        KeyError: If `PAINT_BUCKET_NAME` environment variable is not set.
    """
    return {
        "resultUrl": _presign_job_file(job_id, VALLEJO_RESULT_JSON_NAME),
        "imageUrl": _presign_job_file(job_id, RESULT_IMAGE_NAME),
    }


def generate_image_url(job_id: str) -> str:
    """Generate a presigned GET URL for the painted image of a job only.

    Used for the `PAINTED` message, when `result_vallejo.json` does not exist yet. The image
    is expected at `painted_images/<job_id>/image_0.png` in `PAINT_BUCKET_NAME`.

    Args:
        job_id: The job id used as the S3 key prefix.

    Returns:
        The presigned URL for `image_0.png`, valid for `PRESIGNED_URL_TTL_SECONDS`.

    Raises:
        botocore.exceptions.ClientError: Propagated on presigned URL generation failure.
        KeyError: If `PAINT_BUCKET_NAME` environment variable is not set.
    """
    return _presign_job_file(job_id, RESULT_IMAGE_NAME)


def get_connection_id(job_id: str) -> str | None:
    """Look up the WebSocket connectionId stored on the job record.

    Args:
        job_id: The job id to look up.

    The read is strongly consistent so a connectionId written moments before the result
    arrives is not missed on a lagging replica, which would drop the result for the client.

    Returns:
        The connectionId, or `None` if the job has no connection attached
        (e.g. the client already disconnected and close_connection removed it).

    Raises:
        JobNotFoundError: If the job does not exist.
        botocore.exceptions.ClientError: Propagated on any DynamoDB error.
        KeyError: If `JOBS_TABLE_NAME` is not set.
    """
    table_name = os.environ["JOBS_TABLE_NAME"]

    response = _get_client("dynamodb").get_item(
        TableName=table_name,
        Key={"jobId": {"S": job_id}},
        ConsistentRead=True,
    )
    item = response.get("Item")
    if item is None:
        raise JobNotFoundError(f"Job {job_id} not found in DynamoDB")

    connection_id = item.get("connectionId", {}).get("S")
    return connection_id or None


def _to_management_endpoint(ws_base_url: str) -> str:
    """Convert a client-facing `wss://` base URL to the `https://` management endpoint.

    `VITE_WS_BASE_URL` is shared with the frontend, which connects over `wss://`, while
    the API Gateway management API is called over HTTPS on the same host and stage.
    """
    base = ws_base_url.strip().rstrip("/")
    if base.startswith("wss://"):
        return "https://" + base[len("wss://"):]
    if base.startswith("ws://"):
        return "http://" + base[len("ws://"):]
    return base


def send_to_connection(connection_id: str, message: dict[str, Any]) -> bool:
    """Post a JSON message to a WebSocket connection.

    Args:
        connection_id: Target API Gateway WebSocket connection id.
        message: JSON-serializable payload.

    Returns:
        `True` if delivered, `False` if the connection no longer exists (HTTP 410).

    Raises:
        botocore.exceptions.ClientError: Propagated on any other API error.
        KeyError: If `VITE_WS_BASE_URL` environment variable is not set.
    """
    endpoint_url = _to_management_endpoint(os.environ["VITE_WS_BASE_URL"])
    client = _get_management_client(endpoint_url)

    try:
        client.post_to_connection(
            ConnectionId=connection_id,
            Data=json.dumps(message).encode("utf-8"),
        )
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "GoneException":
            return False
        raise
    return True


def _report_failure(
    connection_id: str, job_id: str, exc: Exception, log: StructuredLoggerAdapter
) -> None:
    """Tell the client that building the result failed, logging instead of raising on error.

    The reason contains only the exception class name. Raw exception messages are kept out
    of the WebSocket message because they can expose internal details. Failures to send the
    report are logged and swallowed, so they never hide the original data failure.

    Args:
        connection_id: Target API Gateway WebSocket connection id.
        job_id: The job whose result could not be built.
        exc: The exception that stopped the result from being built.
        log: Adapter carrying the job's logging context.
    """
    message = {
        "jobId": job_id,
        "status": JobStatus.FAILED.value,
        "message": f"Result failed: {type(exc).__name__}",
    }
    try:
        delivered = send_to_connection(connection_id, message)
    except (ClientError, BotoCoreError, KeyError):
        log.exception("Failed to report failure to connection", extra={"stage": "report_failure"})
        return
    if not delivered:
        log.warning(
            "WebSocket connection is gone; failure not delivered",
            extra={"stage": "report_failure"},
        )


def lambda_handler(event: dict[str, Any], context: Any) -> None:
    """Deliver a finished job's result to the client over WebSocket.

    Triggered by SQS. For `PAINTED` jobs (the painted image is ready, the colours are not)
    the message contains only a presigned URL for `image_0.png`; no result file is read or
    written. For `COMPLETED` jobs the result JSON is first enriched with the nearest Vallejo
    paints (`result_vallejo.json`), then the message contains presigned URLs for it and for
    `image_0.png`. For any other status (`FAILED`) only `jobId`, `status` and the optional
    failure `message` from the queue are sent. If the job has no live connection, the
    message is dropped with a warning and acknowledged.

    Raises `ValueError` for an unparseable message (including an unknown `status`) or an
    unknown job, and re-raises AWS errors, so SQS retries or routes the message to the
    dead-letter queue. Invalid or missing result data (`ValueError` from the Vallejo step,
    including a `NoSuchKey` for `result.json`) cannot be fixed by a retry: the client gets a
    `FAILED` message instead and the SQS message is acknowledged. Missing configuration
    (`KeyError`) propagates unchanged.

    Args:
        event: SQS Lambda event with `Records[0].body` containing
            `{"jobId": "<uuid>", "status": "PAINTED" | "COMPLETED" | "FAILED"}`.
        context: Lambda context object (unused).

    Raises:
        ValueError: If the message is invalid or its status is unknown, or the job does not
            exist.
        botocore.exceptions.ClientError: Propagated on transient AWS errors (DynamoDB, S3,
            API Gateway) so SQS retries.
        KeyError: If a required environment variable is not set.
    """
    del context

    parsed = parse_message(event)
    if parsed is None:
        logger.error(
            "Failed to parse jobId/status from SQS event",
            extra={"jobId": UNKNOWN, "stage": "parse_input"},
        )
        raise ValueError("Missing or invalid jobId/status in SQS message")
    job_id = parsed.job_id

    log = StructuredLoggerAdapter(logger, {"jobId": job_id, "stage": "orchestrate"})
    log.info("Delivering job result, status=%s", parsed.status)

    try:
        connection_id = get_connection_id(job_id)
    except JobNotFoundError as exc:
        log.error("Job not found", extra={"stage": "get_connection"})
        raise ValueError(f"Job {job_id} not found") from exc
    except ClientError:
        log.exception("DynamoDB error", extra={"stage": "get_connection"})
        raise

    if connection_id is None:
        log.warning("No WebSocket connection for job; skipping", extra={"stage": "get_connection"})
        return

    message: dict[str, Any] = {"jobId": job_id, "status": parsed.status}
    if parsed.status == JobStatus.PAINTED:
        try:
            message["imageUrl"] = generate_image_url(job_id)
        except ClientError:
            log.exception("Failed to presign image URL", extra={"stage": "presign"})
            raise
    elif parsed.status == JobStatus.COMPLETED:
        try:
            store_vallejo_result(job_id)
        except ValueError as exc:
            log.exception("Invalid result data for Vallejo colors", extra={"stage": "vallejo"})
            _report_failure(connection_id, job_id, exc, log)
            return
        except ClientError:
            log.exception("Failed to add Vallejo colors", extra={"stage": "vallejo"})
            raise
        try:
            message.update(generate_result_urls(job_id))
        except ClientError:
            log.exception("Failed to presign result URLs", extra={"stage": "presign"})
            raise
    elif parsed.failure_message is not None:
        message["message"] = parsed.failure_message

    try:
        delivered = send_to_connection(connection_id, message)
    except ClientError:
        log.exception("Failed to post to connection", extra={"stage": "send"})
        raise

    if not delivered:
        log.warning("WebSocket connection is gone; result not delivered", extra={"stage": "send"})
        return

    log.info("Result delivered to WebSocket connection", extra={"stage": "complete"})
