"""AWS Lambda handler for the paint Lambda.

Handles painting of previously uploaded reference images. Triggered by SQS.
Downloads the single reference image from S3, reads the painting prompt from a static S3
bucket (prefixed with the job's optional user instruction from DynamoDB), calls OpenAI to
generate a painted image, uploads the result to S3 via a presigned PUT URL, moves the job to
PAINTED in DynamoDB, sends the guide-creation message and then an image-ready message
(`{"jobId", "status": "PAINTED"}`) to the result queue, so the client can show the painted
image before the colours are ready.

The handler is idempotent under SQS redelivery. A job already PAINTED only re-sends the
guide-creation and image-ready messages. A job still IN_PROGRESS whose painted image is
already stored skips the OpenAI call. A painting failure marks the job FAILED and reports it
to the result queue. A transient failure after painting is re-raised so SQS retries. A
permanent guide-creation failure marks the job FAILED and reports it. The image-ready send
is best-effort: it is logged and never raised, and it is skipped when painting or the
guide-creation send fails.
"""
import base64
import datetime
import functools
import io
import json
import os
import time
import urllib.error
import urllib.request
from typing import TYPE_CHECKING, Any

import boto3
from botocore.exceptions import BotoCoreError, ClientError
from openai import AuthenticationError, OpenAI, PermissionDeniedError
from PIL import Image, ImageOps

from job_not_found_error import JobNotFoundError
from job_record import JobRecord
from job_status import JobStatus
from miniature_logging import UNKNOWN, StructuredLoggerAdapter, configure_logger

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

logger = configure_logger("paint")

PAINTED_IMAGE_KEY_TEMPLATE = "painted_images/{job_id}/image_{index}.png"
# SQS error codes that a retry cannot fix: the guide-creation queue is gone or this Lambda
# lacks permission to send to it. Every other ClientError or BotoCoreError is treated as
# transient and re-raised so SQS retries the message.
PERMANENT_SQS_ERROR_CODES = frozenset({"AWS.SimpleQueueService.NonExistentQueue", "AccessDenied"})
# Reference images uploaded per job, and images requested from / expected back from OpenAI.
# They are separate because they describe different contracts (input cardinality, the
# OpenAI `n` parameter, and the output count the handler accepts).
REFERENCE_IMAGE_COUNT = 1
REQUESTED_OUTPUT_COUNT = 1
MAX_IMAGE_SIDE_PX = 1024
OPENAI_OUTPUT_FORMAT = "png"
OPENAI_OUTPUT_QUALITY = "medium"
DEFAULT_OPENAI_MODEL = "gpt-image-2.5-flare"
DEFAULT_OPENAI_API_KEY_SECRET_NAME = "miniature-guide/openai/api-key"
# Explicit timeouts stop a hung upstream call from silently consuming the Lambda timeout.
# Worst case for one OpenAI call is (OPENAI_MAX_RETRIES + 1) * OPENAI_TIMEOUT_SECONDS plus
# backoff. The Lambda timeout must exceed that, otherwise the job stays IN_PROGRESS.
OPENAI_TIMEOUT_SECONDS = 120.0
OPENAI_MAX_RETRIES = 2
# How long a fetched OpenAI API key is reused before Secrets Manager is read again. Bounds how
# long a rotated or revoked key can keep being used by a warm Lambda container.
OPENAI_API_KEY_CACHE_TTL_SECONDS = 300
UPLOAD_TIMEOUT_SECONDS = 60.0


@functools.cache
def _get_client(service_name: str) -> Any:
    """Return a boto3 client for a service, creating it at most once per execution context.

    Clients are cached by service name so warm invocations reuse the client instead of
    building a new one for every AWS call. Tests reset the cache with `cache_clear()`.

    Args:
        service_name: boto3 service name, e.g. "s3", "dynamodb", "sqs" or "secretsmanager".

    Returns:
        A boto3 client for the requested service.
    """
    return boto3.client(service_name)


def parse_job_id(event: dict[str, Any]) -> str | None:
    """Parse and validate `jobId` from the first SQS record.

    Args:
        event: Lambda event dict from an SQS trigger. Expected to contain a `Records`
            list with at least one entry whose `body` is a JSON string containing a
            `jobId` field.

    Returns:
        The trimmed, non-empty job id string on success, or `None` on any failure:
        missing or non-list `Records`, a first record that is not an object, invalid
        JSON, a JSON body that is not an object (e.g. a number, list, string or null),
        or a missing, non-string or blank `jobId`.
    """
    records = event.get("Records") or []
    if not isinstance(records, list) or not records or not isinstance(records[0], dict):
        return None

    body_raw = records[0].get("body", "")
    try:
        body = json.loads(body_raw)
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(body, dict):
        return None

    job_id = body.get("jobId")
    if isinstance(job_id, str) and job_id.strip():
        return job_id.strip()

    return None


def download_reference_image(job_id: str) -> bytes:
    """Download the reference image for a job from the upload S3 bucket.

    Lists non-empty objects under `uploads/<job_id>/` in the `UPLOAD_BUCKET_NAME`
    bucket (zero-byte folder markers are excluded) and downloads only the first key in
    lexicographic order. Only one image is ever sent to the model, to keep processing
    cost down; any extra objects are ignored with a warning.

    Args:
        job_id: The job id whose upload prefix should be listed and downloaded.

    Returns:
        The raw bytes of the reference image.

    Raises:
        ValueError: If the upload prefix contains no non-empty object.
        botocore.exceptions.ClientError: Propagated on any S3 error.
        KeyError: If `UPLOAD_BUCKET_NAME` environment variable is not set.
    """
    bucket_name = os.environ["UPLOAD_BUCKET_NAME"]
    prefix = f"uploads/{job_id}/"
    s3_client: S3Client = _get_client("s3")

    paginator = s3_client.get_paginator("list_objects_v2")
    keys: list[str] = []
    for page in paginator.paginate(Bucket=bucket_name, Prefix=prefix):
        for obj in page.get("Contents", []):
            key = obj["Key"]
            if key == prefix or obj["Size"] == 0:
                continue
            keys.append(key)

    keys = sorted(keys)
    if not keys:
        raise ValueError(f"No reference image found under s3://{bucket_name}/{prefix}")
    if len(keys) > 1:
        logger.warning(
            "Found %d objects under prefix=%r; using only %r",
            len(keys),
            prefix,
            keys[0],
            extra={"jobId": job_id, "stage": "download_images"},
        )
    key = keys[0]
    logger.info(
        "Downloading reference image from bucket=%r key=%r",
        bucket_name,
        key,
        extra={"jobId": job_id, "stage": "download_images"},
    )

    response = s3_client.get_object(Bucket=bucket_name, Key=key)
    return response["Body"].read()


def fetch_prompt_from_s3(*, job_id: str = UNKNOWN) -> str:
    """Read the painting prompt text from the static S3 bucket.

    Reads the file `prompts/paint_images_prompt.txt` from `STATIC_BUCKET_NAME`.

    Args:
        job_id: Job identifier for log correlation.

    Returns:
        Prompt text decoded as UTF-8.

    Raises:
        botocore.exceptions.ClientError: Propagated on any S3 error.
        KeyError: If `STATIC_BUCKET_NAME` environment variable is not set.
    """
    bucket_name = os.environ["STATIC_BUCKET_NAME"]
    key = "prompts/paint_images_prompt.txt"
    s3_client: S3Client = _get_client("s3")

    logger.info(
        "Fetching painting prompt from bucket=%r key=%r", bucket_name, key,
        extra={"jobId": job_id, "stage": "fetch_prompt"},
    )
    response = s3_client.get_object(Bucket=bucket_name, Key=key)
    return response["Body"].read().decode("utf-8")


# Maps secret name -> (api_key, time.monotonic() at fetch). An explicit TTL cache is used
# instead of `lru_cache` so a rotated or revoked key is picked up without a cold start.
_openai_api_key_cache: dict[str, tuple[str, float]] = {}


def _fetch_openai_api_key_from_secrets_manager(secret_name: str, *, job_id: str = UNKNOWN) -> str:
    """Read the OpenAI API key from Secrets Manager, bypassing any cache.

    Args:
        job_id: Job identifier for log correlation.
        secret_name: Secrets Manager secret id whose JSON value contains an
            `OPENAI_API_KEY` field.

    Returns:
        The OpenAI API key string.

    Raises:
        botocore.exceptions.ClientError: Propagated on any Secrets Manager error.
        KeyError: If the secret has no 'SecretString' field or its JSON has no
            'OPENAI_API_KEY' field.
        json.JSONDecodeError: If the secret is not valid JSON.
    """
    logger.info("Fetching OpenAI API key from Secrets Manager", extra={"jobId": job_id, "stage": "fetch_secret"})
    secrets_client = _get_client("secretsmanager")

    response = secrets_client.get_secret_value(SecretId=secret_name)
    secret = json.loads(response["SecretString"])
    return secret["OPENAI_API_KEY"]


def _get_openai_api_key(
    secret_name: str, *, force_refresh: bool = False, job_id: str = UNKNOWN
) -> str:
    """Return the OpenAI API key for a secret, reusing a cached value while it is fresh.

    A cached key is returned while it is younger than `OPENAI_API_KEY_CACHE_TTL_SECONDS`
    and `force_refresh` is False. Otherwise the key is re-read from Secrets Manager and the
    cache entry for `secret_name` is replaced. A failed fetch raises before anything is
    stored, so errors are never cached.

    Args:
        job_id: Job identifier for log correlation.
        secret_name: Secrets Manager secret id whose JSON value contains an
            `OPENAI_API_KEY` field.
        force_refresh: If True, ignore the cached value and re-read the secret, e.g. after
            OpenAI rejected the cached key.

    Returns:
        The OpenAI API key string.

    Raises:
        botocore.exceptions.ClientError: Propagated on any Secrets Manager error.
        KeyError: If the secret has no 'SecretString' field or its JSON has no
            'OPENAI_API_KEY' field.
        json.JSONDecodeError: If the secret is not valid JSON.
    """
    cached = _openai_api_key_cache.get(secret_name)
    if cached is not None and not force_refresh:
        api_key, fetched_at = cached
        if time.monotonic() - fetched_at < OPENAI_API_KEY_CACHE_TTL_SECONDS:
            return api_key

    api_key = _fetch_openai_api_key_from_secrets_manager(secret_name, job_id=job_id)
    _openai_api_key_cache[secret_name] = (api_key, time.monotonic())
    return api_key


def _clear_openai_api_key_cache() -> None:
    """Empty the OpenAI API key cache so the next lookup re-reads Secrets Manager.

    Intended for tests. Production code relies on the TTL and `force_refresh`.
    """
    _openai_api_key_cache.clear()


def _resize_reference_image(image_data: bytes) -> bytes:
    """Downscale a reference image so its longer side is at most `MAX_IMAGE_SIDE_PX`.

    Aspect ratio is preserved and smaller images are never upscaled. The result is
    re-encoded as lossless PNG, and EXIF orientation is applied before resizing so the
    model sees the image upright. Smaller inputs reduce image-token cost.

    Args:
        image_data: Raw bytes of the original reference image (any Pillow-readable format).

    Returns:
        PNG-encoded bytes of the resized image.

    Raises:
        PIL.UnidentifiedImageError: If the bytes are not a readable image.
    """
    with Image.open(io.BytesIO(image_data)) as source:
        image = ImageOps.exif_transpose(source)
        if image.mode not in ("RGB", "RGBA", "L", "LA"):
            image = image.convert("RGBA" if "transparency" in image.info else "RGB")
        image.thumbnail((MAX_IMAGE_SIDE_PX, MAX_IMAGE_SIDE_PX), Image.LANCZOS)
        output = io.BytesIO()
        image.save(output, format="PNG")
    return output.getvalue()


def _build_openai_client(api_key: str) -> OpenAI:
    """Create an OpenAI client with the module's explicit timeout and retry settings.

    Args:
        api_key: OpenAI API key used to authenticate requests.

    Returns:
        A configured `OpenAI` client.
    """
    return OpenAI(
        api_key=api_key,
        timeout=OPENAI_TIMEOUT_SECONDS,
        max_retries=OPENAI_MAX_RETRIES,
    )


def _request_painted_images(
    client: OpenAI, model: str, png_images: list[bytes], prompt: str
) -> list[bytes]:
    """Send one `images.edit` request and return the decoded generated images.

    The reference images are wrapped in fresh `BytesIO` objects on every call. The SDK reads
    them, so reusing a previous attempt's objects would send an empty body on a retry.

    Args:
        client: Configured OpenAI client.
        model: Image model name.
        png_images: PNG-encoded reference images, already resized.
        prompt: Text prompt describing the desired painting style.

    Returns:
        Image bytes decoded from the base64 payload of each response item.

    Raises:
        openai.OpenAIError: Propagated from the SDK, including `AuthenticationError` and
            `PermissionDeniedError`.
    """
    image_files = [
        (f"image_{i}.png", io.BytesIO(png_data), "image/png")
        for i, png_data in enumerate(png_images)
    ]

    response = client.images.edit(
        model=model,
        image=image_files,
        prompt=prompt,
        n=REQUESTED_OUTPUT_COUNT,
        output_format=OPENAI_OUTPUT_FORMAT,
        quality=OPENAI_OUTPUT_QUALITY,
    )

    return [base64.b64decode(item.b64_json) for item in response.data]


def generate_painted_images(
    images: list[bytes], prompt: str, *, job_id: str = UNKNOWN
) -> list[bytes]:
    """Call OpenAI to generate painted images from reference images and a text prompt.

    Calls the OpenAI images edit endpoint with the model named by the `OPENAI_MODEL`
    environment variable (default `gpt-image-2.5-flare`). The API key is read from the secret
    named by `OPENAI_API_KEY_SECRET_NAME` (default `miniature-guide/openai/api-key`),
    through `_get_openai_api_key`, which may reuse a recently fetched key. Both variables
    are read at call time. Each reference image is first downscaled to `MAX_IMAGE_SIDE_PX`
    on its longer side and sent as PNG. Requests exactly `REQUESTED_OUTPUT_COUNT` generated
    images in PNG format at `medium` quality. The client waits at most
    `OPENAI_TIMEOUT_SECONDS` per request and retries up to `OPENAI_MAX_RETRIES` times.
    Returns raw PNG bytes decoded from the base64 response.

    If OpenAI rejects the key with `AuthenticationError` or `PermissionDeniedError`, the
    key is re-read from Secrets Manager (bypassing the cache), the client is rebuilt, and
    the request is sent once more. No other error is retried here. If the retry also fails,
    its error propagates.

    Args:
        images: Reference image bytes to use as context for generation.
        prompt: Text prompt describing the desired painting style.
        job_id: Job identifier for log correlation.

    Returns:
        List of generated image bytes.

    Raises:
        openai.OpenAIError: Propagated on any API error, including timeouts that persist
            after all retries, and on an auth error that persists after the one key refresh.
        botocore.exceptions.ClientError: Propagated on Secrets Manager errors.
        json.JSONDecodeError: If the secret is not valid JSON.
        KeyError: If the secret does not contain an 'OPENAI_API_KEY' field.
        PIL.UnidentifiedImageError: If a reference image cannot be decoded.
    """
    secret_name = os.environ.get("OPENAI_API_KEY_SECRET_NAME", DEFAULT_OPENAI_API_KEY_SECRET_NAME)
    model = os.environ.get("OPENAI_MODEL", DEFAULT_OPENAI_MODEL)
    client = _build_openai_client(_get_openai_api_key(secret_name, job_id=job_id))
    png_images = [_resize_reference_image(img_data) for img_data in images]

    logger.info(
        "Calling OpenAI images.edit with %d reference image(s), model=%s, n=%d, format=%s, quality=%s",
        len(png_images),
        model,
        REQUESTED_OUTPUT_COUNT,
        OPENAI_OUTPUT_FORMAT,
        OPENAI_OUTPUT_QUALITY,
        extra={"jobId": job_id, "stage": "generate_images"},
    )

    try:
        return _request_painted_images(client, model, png_images, prompt)
    except (AuthenticationError, PermissionDeniedError) as exc:
        # Log the exception type only: the message can echo part of the rejected key.
        logger.warning(
            "OpenAI rejected the API key (%s); re-reading secret and retrying once",
            type(exc).__name__,
            extra={"jobId": job_id, "stage": "refresh_api_key"},
        )

    refreshed_client = _build_openai_client(
        _get_openai_api_key(secret_name, force_refresh=True, job_id=job_id)
    )
    return _request_painted_images(refreshed_client, model, png_images, prompt)


def _request_presigned_url(s3_client: "S3Client", bucket_name: str, key: str) -> str:
    """Generate a presigned S3 PUT URL for the given object.

    Args:
        s3_client: Boto3 S3 client.
        bucket_name: Target S3 bucket.
        key: Object key to generate the URL for.

    Returns:
        Presigned URL string valid for 5 minutes.
    """
    return s3_client.generate_presigned_url(
        "put_object",
        Params={"Bucket": bucket_name, "Key": key},
        ExpiresIn=300,
    )


def _upload_image_via_presigned_url(presigned_url: str, image_data: bytes) -> None:
    """PUT image bytes to a presigned S3 URL.

    Args:
        presigned_url: Presigned PUT URL for the target S3 object.
        image_data: Raw image bytes to upload.

    The request is bounded by `UPLOAD_TIMEOUT_SECONDS`.

    Raises:
        urllib.error.HTTPError: On non-2xx HTTP responses.
        urllib.error.URLError: On network-level errors, including connect or send timeouts.
        TimeoutError: If waiting for the response exceeds `UPLOAD_TIMEOUT_SECONDS`.
    """
    req = urllib.request.Request(
        presigned_url,
        data=image_data,
        method="PUT",
        headers={"Content-Type": "image/png"},
    )
    with urllib.request.urlopen(req, timeout=UPLOAD_TIMEOUT_SECONDS) as _:
        pass


def upload_painted_images(job_id: str, images: list[bytes]) -> None:
    """Upload generated painted images to the paint S3 bucket via presigned PUT URLs.

    For each image, generates a presigned PUT URL and uploads the image bytes.
    Images are stored under `painted_images/<job_id>/image_<n>.png`.

    Args:
        job_id: The job id used as the S3 key prefix.
        images: List of generated image bytes to upload.

    Raises:
        botocore.exceptions.ClientError: Propagated on presigned URL generation failure.
        urllib.error.HTTPError: Propagated on any upload failure.
        KeyError: If `PAINT_BUCKET_NAME` environment variable is not set.
    """
    bucket_name = os.environ["PAINT_BUCKET_NAME"]
    s3_client: S3Client = _get_client("s3")

    for index, image_data in enumerate(images):
        key = PAINTED_IMAGE_KEY_TEMPLATE.format(job_id=job_id, index=index)
        presigned_url = _request_presigned_url(s3_client, bucket_name, key)
        logger.info(
            "Uploading painted image %d/%d to key=%r",
            index + 1,
            len(images),
            key,
            extra={"jobId": job_id, "stage": "upload_images"},
        )
        _upload_image_via_presigned_url(presigned_url, image_data)


def _painted_image_exists(job_id: str) -> bool:
    """Return whether the painted image for a job is already stored in the paint bucket.

    Checks `image_0.png`, the only object the upload step writes. A stored image means an
    earlier invocation paid for OpenAI and crashed or failed before the PAINTED write, so
    painting must not run again. HeadObject needs `s3:GetObject` and `s3:ListBucket` on the
    `painted_images/*` prefix. Without `ListBucket` S3 answers a missing key with 403, which
    is raised here.

    Args:
        job_id: The job id whose image key is checked.

    Returns:
        True if the image exists, False if S3 reports it missing.

    Raises:
        botocore.exceptions.ClientError: Propagated on any S3 error other than a missing key.
        KeyError: If `PAINT_BUCKET_NAME` environment variable is not set.
    """
    bucket_name = os.environ["PAINT_BUCKET_NAME"]
    key = PAINTED_IMAGE_KEY_TEMPLATE.format(job_id=job_id, index=0)
    s3_client: S3Client = _get_client("s3")

    try:
        s3_client.head_object(Bucket=bucket_name, Key=key)
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") in ("404", "NoSuchKey"):
            return False
        raise
    return True


def update_job_status(
    job_id: str, status: JobStatus, expected_status: JobStatus = JobStatus.IN_PROGRESS
) -> None:
    """Move a job from `expected_status` to `status` in DynamoDB.

    The write is conditional on the current status being `expected_status`. The default covers
    the normal paint path (IN_PROGRESS to PAINTED or FAILED). `expected_status=PAINTED` is
    used when a permanent guide-creation failure fails a job that is already PAINTED.

    Args:
        job_id: The job id to update.
        status: New status value (`JobStatus.PAINTED` or `JobStatus.FAILED`).
        expected_status: Status the job must currently have for the write to succeed.

    Raises:
        botocore.exceptions.ClientError: Propagated on any DynamoDB error, including
            ConditionalCheckFailedException if the job is not in `expected_status`.
        KeyError: If `JOBS_TABLE_NAME` environment variable is not set.
    """
    table_name = os.environ["JOBS_TABLE_NAME"]
    dynamodb_client = _get_client("dynamodb")

    dynamodb_client.update_item(
        TableName=table_name,
        Key={"jobId": {"S": job_id}},
        UpdateExpression="SET jobStatus = :status, updatedAt = :now",
        ConditionExpression="jobStatus = :expected",
        ExpressionAttributeValues={
            ":status": {"S": status.value},
            ":now": {"S": datetime.datetime.now(datetime.UTC).isoformat()},
            ":expected": {"S": expected_status.value},
        },
    )


def get_job(job_id: str) -> JobRecord:
    """Read a job's status and optional instruction with one strongly consistent DynamoDB read.

    Status and instruction come from the same GetItem call with `ConsistentRead=True`, so
    they describe the same snapshot and the handler performs a single read per invocation.

    Args:
        job_id: The job id to look up.

    Returns:
        A `JobRecord` with the job's status and its trimmed instruction (`None` when the
        instruction is missing or blank).

    Raises:
        botocore.exceptions.ClientError: Propagated on any DynamoDB error.
        JobNotFoundError: If no item exists for `job_id`.
        ValueError: If the stored `jobStatus` is not a known `JobStatus` value.
        KeyError: If `JOBS_TABLE_NAME` environment variable is not set, or the item has no
            `jobStatus` attribute.
    """
    table_name = os.environ["JOBS_TABLE_NAME"]
    dynamodb_client = _get_client("dynamodb")

    response = dynamodb_client.get_item(
        TableName=table_name,
        Key={"jobId": {"S": job_id}},
        ConsistentRead=True,
    )

    if "Item" not in response:
        raise JobNotFoundError(f"Job {job_id} not found in DynamoDB")

    item = response["Item"]
    status = JobStatus(item["jobStatus"]["S"])
    instruction = item.get("instruction", {}).get("S", "").strip() or None
    return JobRecord(status=status, instruction=instruction)


def build_prompt(prompt: str, instruction: str | None) -> str:
    """Prepend the user instruction to the base prompt, if there is one.

    Args:
        prompt: Base prompt text read from S3.
        instruction: Optional user instruction.

    Returns:
        `"Instruction: <instruction> + Prompt: <prompt>"` when an instruction is given,
        otherwise the base prompt unchanged.
    """
    if not instruction:
        return prompt
    return f"Instruction: {instruction} + Prompt: {prompt}"


def notify_guide_creation(job_id: str) -> None:
    """Send a job-painted notification to the guide creation SQS queue.

    Args:
        job_id: The job id to include in the SQS message.

    Raises:
        botocore.exceptions.ClientError: Propagated on any SQS error.
        KeyError: If `GUIDE_CREATION_QUEUE_URL` environment variable is not set.
    """
    queue_url = os.environ["GUIDE_CREATION_QUEUE_URL"]
    sqs_client = _get_client("sqs")

    sqs_client.send_message(
        QueueUrl=queue_url,
        MessageBody=json.dumps({"jobId": job_id}),
    )


def notify_result_failure(job_id: str, reason: str) -> None:
    """Send a FAILED notification to the result SQS queue.

    Args:
        job_id: The job id to include in the SQS message.
        reason: Short, client-safe description of why painting failed.

    Raises:
        botocore.exceptions.ClientError: Propagated on any SQS error.
        KeyError: If `RESULT_QUEUE_URL` environment variable is not set.
    """
    queue_url = os.environ["RESULT_QUEUE_URL"]
    sqs_client = _get_client("sqs")

    sqs_client.send_message(
        QueueUrl=queue_url,
        MessageBody=json.dumps(
            {"jobId": job_id, "status": JobStatus.FAILED.value, "message": reason}
        ),
    )


def notify_result_image_ready(job_id: str) -> None:
    """Send an image-ready (PAINTED) notification to the result SQS queue.

    Args:
        job_id: The job id to include in the SQS message.

    Raises:
        botocore.exceptions.ClientError: Propagated on any SQS error.
        KeyError: If `RESULT_QUEUE_URL` environment variable is not set.
    """
    queue_url = os.environ["RESULT_QUEUE_URL"]
    sqs_client = _get_client("sqs")

    sqs_client.send_message(
        QueueUrl=queue_url,
        MessageBody=json.dumps({"jobId": job_id, "status": JobStatus.PAINTED.value}),
    )


def _report_failure(job_id: str, exc: Exception) -> None:
    """Notify the result queue that painting failed, logging instead of raising on error.

    The reason contains only the exception class name. Raw exception messages are kept out
    of the queue because they can echo secrets (for example part of a rejected API key). A
    failed send is logged and swallowed so it never masks the original failure.

    Args:
        job_id: The job that failed.
        exc: The exception that caused the failure.
    """
    reason = f"Painting failed: {type(exc).__name__}"
    try:
        notify_result_failure(job_id, reason)
    except (ClientError, BotoCoreError, KeyError):
        logger.exception(
            "Failed to send failure notification to result queue",
            extra={"jobId": job_id, "stage": "notify_result_error"},
        )


def _report_image_ready(job_id: str, log: StructuredLoggerAdapter) -> None:
    """Notify the result queue that the painted image is ready, logging instead of raising.

    The message is best-effort: the final result message carries the image too, so a lost
    image-ready message only delays the preview. A failed send is logged at
    `notify_image_ready_error` and swallowed, because re-raising would make SQS redeliver the
    paint message and re-send the guide-creation message, which could start a second Bedrock
    call.

    Args:
        job_id: The job whose painted image is ready.
        log: Adapter carrying the job's logging context.
    """
    try:
        notify_result_image_ready(job_id)
    except (ClientError, BotoCoreError, KeyError):
        log.exception(
            "Failed to send image-ready notification to result queue",
            extra={"stage": "notify_image_ready_error"},
        )


def _is_permanent_sqs_error(exc: Exception) -> bool:
    """Return whether an SQS send error will fail again on retry.

    Args:
        exc: The error raised by the SQS send.

    Returns:
        True for a `ClientError` whose code is in `PERMANENT_SQS_ERROR_CODES`. False for every
        other error, including `BotoCoreError`, which is a connection-level failure.
    """
    return (
        isinstance(exc, ClientError)
        and exc.response.get("Error", {}).get("Code") in PERMANENT_SQS_ERROR_CODES
    )


def _paint_reference_image(job_id: str, instruction: str | None) -> list[bytes]:
    """Download the reference image, build its prompt, and generate painted images.

    Args:
        job_id: The job whose reference image should be painted.
        instruction: Optional user instruction from the job item, prepended to the prompt.

    Returns:
        Exactly `REQUESTED_OUTPUT_COUNT` generated image byte strings, as a list because
        `upload_painted_images` takes a list.

    Raises:
        ValueError: If OpenAI does not return exactly `REQUESTED_OUTPUT_COUNT` images.
        botocore.exceptions.ClientError, KeyError, json.JSONDecodeError, openai.OpenAIError,
            PIL.UnidentifiedImageError: Propagated from the download, prompt, secret and
            generation steps. The caller maps them to a FAILED job status.
    """
    reference_image = download_reference_image(job_id)

    prompt = fetch_prompt_from_s3(job_id=job_id)
    prompt = build_prompt(prompt, instruction)

    generated_images = generate_painted_images([reference_image], prompt, job_id=job_id)
    if len(generated_images) != REQUESTED_OUTPUT_COUNT:
        raise ValueError(
            f"OpenAI returned {len(generated_images)} images; "
            f"expected {REQUESTED_OUTPUT_COUNT}"
        )
    return generated_images


def _mark_failed(job_id: str, expected_status: JobStatus = JobStatus.IN_PROGRESS) -> None:
    """Set the job status to FAILED, logging instead of raising if the update fails.

    A failed write is logged at `update_status_failed_error` and the job keeps its current
    status. The write is not retried here: the caller still reports the failure to the client,
    so a failed status write never hides the outcome.

    Args:
        job_id: The job to mark as failed.
        expected_status: Status the job must currently have. IN_PROGRESS for a painting
            failure, PAINTED for a permanent guide-creation failure.
    """
    try:
        update_job_status(job_id, JobStatus.FAILED, expected_status)
    except ClientError:
        logger.exception(
            "Failed to update job status to FAILED",
            extra={"jobId": job_id, "stage": "update_status_failed_error"},
        )


def _send_guide_creation(job_id: str, log: StructuredLoggerAdapter) -> bool:
    """Send the guide-creation message, retrying transient errors and failing permanent ones.

    A transient error (throttling, 5xx, connection failure) is logged and re-raised. The job
    stays PAINTED and SQS redelivers the message, which only re-sends this message. A
    permanent error (`PERMANENT_SQS_ERROR_CODES`) cannot be fixed by a retry, so the job is
    marked FAILED from PAINTED and the client is told through the result queue.

    Args:
        job_id: The job to notify about.
        log: Adapter carrying the job's logging context.

    Returns:
        True when the message was sent. False after a permanent error, when the job was
        marked FAILED and reported, so the caller must not send the image-ready message.

    Raises:
        botocore.exceptions.ClientError: A transient SQS error, re-raised so SQS retries.
        botocore.exceptions.BotoCoreError: A connection-level SQS error, re-raised so SQS retries.
        KeyError: If `GUIDE_CREATION_QUEUE_URL` is not set. Not reported as a job failure.
    """
    try:
        notify_guide_creation(job_id)
    except (ClientError, BotoCoreError) as exc:
        log.exception(
            "Failed to send guide creation notification",
            extra={"stage": "notify_error"},
        )
        if not _is_permanent_sqs_error(exc):
            raise
        _mark_failed(job_id, expected_status=JobStatus.PAINTED)
        _report_failure(job_id, exc)
        return False
    return True


def lambda_handler(event: dict[str, Any], context: Any) -> None:
    """Orchestrate paint job: paint, upload, mark PAINTED, notify guide creation and result.

    Triggered by SQS. Parses jobId from the SQS message body and reads the job with `get_job`.
    The job's status decides the path:

    - `PAINTED` (redelivery after the PAINTED write): skip painting and only re-send the
      guide-creation message (see `_send_guide_creation`) and the image-ready message.
    - `IN_PROGRESS`: if the painted image is already stored (`_painted_image_exists`), skip
      the OpenAI call, otherwise paint the reference image (see `_paint_reference_image`) and
      upload it. Then write PAINTED, send the guide-creation message and the image-ready
      message.
    - Any other status raises `ValueError`. SQS retries before moving the message to the DLQ.

    The image-ready message (`jobId`, `status` PAINTED) goes to the result queue after the
    guide-creation message, so Bedrock is never delayed by it. It is sent only when the
    guide-creation message was sent, and a failed send is logged and swallowed (see
    `_report_image_ready`).

    A painting or upload failure marks the job FAILED and sends a FAILED message
    (`jobId`, `status`, `message`) to the result queue, then returns without raising. A
    transient failure of the PAINTED write or of the guide-creation send is re-raised so SQS
    retries, and the retry does not repeat the OpenAI call. A permanent guide-creation
    failure marks the job FAILED from PAINTED and reports it, without an image-ready message.
    `KeyError` for missing configuration is re-raised before the broad painting handler, so
    it is never reported as a job failure.

    Args:
        event: SQS Lambda event with `Records[0].body` containing `{"jobId": "<uuid>"}`.
        context: Lambda context object (unused).

    Raises:
        ValueError: If the jobId is missing or invalid, the job item does not exist,
            or the job is neither IN_PROGRESS nor PAINTED.
        botocore.exceptions.ClientError: Transient DynamoDB, S3 or SQS errors, re-raised so
            SQS retries. A DynamoDB error on the PAINTED write is one example.
        botocore.exceptions.BotoCoreError: Connection-level SQS errors, re-raised so SQS retries.
        KeyError: If a required environment variable is not set, or the OpenAI secret has no
            `OPENAI_API_KEY`. The job is left as is.
    """
    del context

    job_id = parse_job_id(event)
    if job_id is None:
        logger.error(
            "Failed to parse jobId from SQS event",
            extra={"jobId": UNKNOWN, "stage": "parse_input"},
        )
        raise ValueError("Missing or invalid jobId in SQS message")

    log = StructuredLoggerAdapter(logger, {"jobId": job_id, "stage": "orchestrate"})
    log.info("Starting paint job")

    try:
        job = get_job(job_id)
    except JobNotFoundError as exc:
        log.exception("Job not found", extra={"stage": "get_job_status"})
        raise ValueError(f"Job {job_id} not found") from exc

    if job.status == JobStatus.PAINTED:
        log.info(
            "Job already PAINTED; re-sending guide creation message",
            extra={"stage": "redelivery"},
        )
        if _send_guide_creation(job_id, log):
            _report_image_ready(job_id, log)
        log.info("Successfully completed paint job", extra={"stage": "complete"})
        return

    if job.status != JobStatus.IN_PROGRESS:
        log.error(
            "Job is not in IN_PROGRESS status; current status=%r",
            job.status.value,
            extra={"stage": "validate_status"},
        )
        raise ValueError(
            f"Job {job_id} is not in IN_PROGRESS status (current: {job.status.value})"
        )

    if _painted_image_exists(job_id):
        log.info(
            "Painted image already stored; skipping OpenAI call",
            extra={"stage": "skip_paint"},
        )
    else:
        try:
            generated_images = _paint_reference_image(job_id, job.instruction)
            upload_painted_images(job_id, generated_images)
        except KeyError:
            raise
        except Exception as exc:
            log.exception("Failed to paint images", extra={"stage": "paint_error"})
            _mark_failed(job_id)
            _report_failure(job_id, exc)
            return

    try:
        update_job_status(job_id, JobStatus.PAINTED)
    except ClientError:
        log.exception(
            "Failed to update job status to PAINTED; SQS will redeliver",
            extra={"stage": "update_status_painted_error"},
        )
        raise

    if _send_guide_creation(job_id, log):
        _report_image_ready(job_id, log)
    log.info("Successfully completed paint job", extra={"stage": "complete"})
