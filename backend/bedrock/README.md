# Bedrock Lambda

AWS Lambda that runs after the paint Lambda. Triggered by an SQS message containing a
`jobId`, it sends the painted image and a prompt to Amazon Bedrock, validates the model's JSON
reply, stores it in S3 as `result.json`, notifies the result queue, and marks the job
`COMPLETED`.

## Module layout

| File | Contents |
|---|---|
| `handler.py` | `lambda_handler` entry point, the S3, Bedrock, SQS and DynamoDB helpers, the cached boto3 client factories, and the `_mark_*` / `_process_painted_image` helpers |
| `job_status.py` | `JobStatus` `StrEnum`: `PAINTED`, `COMPLETED`, `FAILED` |
| `requirements.txt` | Runtime dependency (`boto3`, pinned) |
| `requirements-dev.txt` | Test tools (`pytest`, `moto`) and S3 type stubs |
| `tests/` | `conftest.py` (sets `sys.path` for the module and `backend/_shared`, a default region, and the `log_records` fixture), `test_handler.py`, `test_job_status.py` |

Modules import each other by flat name (`from job_status import JobStatus`) because the
Lambda root directory is on `sys.path`.

## Environment variables

| Variable | Description |
|---|---|
| `PAINT_BUCKET_NAME` | S3 bucket with painted images (`painted_images/<jobId>/`) and where `result.json` is written |
| `STATIC_BUCKET_NAME` | S3 bucket containing `prompts/miniature-photo-to-rgb-prompt.md` |
| `JOBS_TABLE_NAME` | DynamoDB table for job status tracking |
| `BEDROCK_MODEL_ID` | Optional. Bedrock model or inference profile ID; must support image input via the Converse API (default `global.anthropic.claude-sonnet-4-6`) |
| `BEDROCK_MAX_TOKENS` | Optional. Max output tokens (default `4096`) |
| `BEDROCK_READ_TIMEOUT_SECONDS` | Optional. Bedrock client read timeout in seconds (default `300`) |
| `RESULT_QUEUE_URL` | SQS queue URL notified on completion |

Required variables are read with `os.environ[...]`; an unset one raises `KeyError` at the
point of use. Optional variables are read at call time. A blank value counts as unset. A
non-integer or non-positive numeric value raises `ValueError`.

The paint Lambda sends messages to `GUIDE_CREATION_QUEUE_URL`. [PipelineStack](../../infra/pipeline_stack.py)
subscribes Bedrock to that guide-creation queue. Bedrock only needs the result queue URL to send
notifications.

## `lambda_handler(event, context) -> None`

Orchestration only. Each numbered step is a helper in `handler.py`.

1. `parse_job_id(event)` reads `jobId` from `Records[0].body`. An invalid ID raises `ValueError`.
2. `get_job_status(job_id)` reads the job. For `COMPLETED`, resend the result notification
   and return. A missing job or any status other than `PAINTED` or `COMPLETED` raises `ValueError`.
3. For `PAINTED`, skip to step 4 if `result_exists(job_id)` finds `result.json`.
   Otherwise `_process_painted_image(job_id)` runs these steps:
   1. `download_painted_image_from_s3(job_id)`: exactly one non-empty `.png` under
      `painted_images/<jobId>/` (`result.json` is ignored).
   2. `fetch_prompt_from_s3(job_id=job_id)`: prompt from `STATIC_BUCKET_NAME`.
   3. `invoke_bedrock(image, prompt, job_id=job_id)`: Bedrock Converse call with the prompt text and the PNG.
      The raw reply is logged (message "Bedrock response: ...") before validation, for diagnostics.
   4. `parse_model_output(text)`: parses the reply as JSON (a markdown code fence is
      tolerated) and validates `{"colors": [{"detail": "<name>", "paint": "<RRGGBB>"}, ...]}`
      (non-empty list, uppercase 6-digit hex, no `#`).
   5. `upload_result_to_s3(job_id, result)`: writes the validated JSON as-is to
      `painted_images/<jobId>/result.json`.
4. `_notify_result_or_raise(job_id, log)` calls `notify_result(job_id)` to send the
   `COMPLETED` message to `RESULT_QUEUE_URL`.
5. `update_job_status(job_id, JobStatus.COMPLETED)` conditionally moves the job from
   `PAINTED` to `COMPLETED`.

The result notification is sent **before** the `COMPLETED` write so a failed send can be retried.

### Public functions

| Function | Raises |
|---|---|
| `parse_job_id(event) -> str \| None` | Never raises; returns `None` for any malformed event |
| `download_painted_image_from_s3(job_id) -> bytes` | `ValueError` (zero or several PNGs), `ClientError`, `KeyError` (`PAINT_BUCKET_NAME`) |
| `fetch_prompt_from_s3(job_id=job_id) -> str` | `ClientError`, `KeyError` (`STATIC_BUCKET_NAME`) |
| `invoke_bedrock(image, prompt, job_id=job_id) -> str` | `ValueError` (empty reply, invalid numeric setting), `ClientError` |
| `parse_model_output(text) -> dict` | `ValueError` (not JSON, or wrong shape) |
| `upload_result_to_s3(job_id, result) -> str` | `ClientError`, `KeyError` (`PAINT_BUCKET_NAME`) |
| `get_job_status(job_id) -> str \| None` | `ClientError`, `KeyError` (`JOBS_TABLE_NAME`) |
| `update_job_status(job_id, status: JobStatus) -> None` | `ClientError` (including `ConditionalCheckFailedException` when the job is not `PAINTED`), `KeyError` (`JOBS_TABLE_NAME`) |
| `notify_result(job_id) -> None` | `ClientError`, `KeyError` (`RESULT_QUEUE_URL`) |
| `lambda_handler(event, context) -> None` | `ValueError` (bad jobId, unknown job, wrong status), missing configuration (`KeyError`), AWS errors during status reads, result existence checks, result notification or the `COMPLETED` write |

## Failure handling

An exception that escapes the handler leaves the message on the guide-creation queue for
retry. After three unsuccessful receives, [SQS moves it to the guide-creation DLQ](../../infra/README.md#pipeline-stack).

| Situation | Behavior |
|---|---|
| `jobId` missing or invalid | Logs `parse_input` with `jobId=unknown` and raises `ValueError`. |
| Job missing or status neither `PAINTED` nor `COMPLETED` | Logs `validate_job` and raises `ValueError`. |
| Error reading the job or checking for `result.json` | Propagates before processing starts. |
| Error inside `_process_painted_image` other than `KeyError` | Logs `bedrock_error` with traceback. `_mark_failed` writes `FAILED` (conditional on `PAINTED`). `_report_failure` sends a `FAILED` message with a client-safe reason (`Guide generation failed: <exception class name>`) to the result queue. A failed send is logged at `report_failure_error` and swallowed. The handler returns normally. |
| `FAILED` write fails | Logs `update_status_failed_error` with traceback and still attempts to send the failure notification. |
| AWS error sending the `COMPLETED` notification | Logs `notify_error` with traceback and re-raises. The job status stays unchanged. |
| `COMPLETED` write fails | Logged at `update_status_completed_error` with traceback; re-raised so SQS redelivers (a redelivery skips Bedrock when `result.json` exists), no success log |
| Missing configuration (`KeyError`) during processing or completion | Propagates without marking the job `FAILED`. |

Swallowed failures log the exception text in `message` and the traceback in `exception`. The
Lambda returns no response body, so nothing is returned to a client.

## AWS clients

Clients are created by two cached factories in `handler.py`, so warm invocations reuse them.

- `_get_client(service_name)` is a `functools.cache` (an unbounded `lru_cache`) keyed by service
  name (`s3`, `dynamodb`, `sqs`). Helpers call it instead of `boto3.client(...)`.
- `_get_bedrock_client(read_timeout_seconds)` is a separate `lru_cache`, because the
  Bedrock client needs `Config(read_timeout=..., retries=...)`. The timeout comes from
  `BEDROCK_READ_TIMEOUT_SECONDS`, which is read at call time, so it cannot be fixed in the
  shared cache. Keying the cache on the resolved value keeps a warm container on one client
  and builds a new one only if the configured timeout changes. The key is one integer, so
  the cache holds at most a few entries (`maxsize=4`).

Tests call `cache_clear()` on both factories in an autouse fixture.

## Logging

Logging comes from the shared `miniature_logging` package in `backend/_shared` (bundled into the
Lambda asset): `configure_logger("bedrock")` returns the adapter used as `logger`.
Every log line is one JSON object: `timestamp` (UTC ISO-8601), `level`, `service` (`bedrock`),
`jobId`, `message`, plus `exception` (formatted traceback) when the record has exception info.
Missing `service` or `jobId` is rendered as `unknown`.

The `stage` values below are passed as `extra={"stage": ...}` for readers of the code, but the
shared formatter does not emit a `stage` field. `lambda_handler` wraps the logger in a
`StructuredLoggerAdapter` carrying `jobId` for the whole invocation; helpers that know the job
pass `extra={"jobId": job_id}` per call, including prompt retrieval and model invocation.

Tests capture records with the `log_records` fixture in `tests/conftest.py`, because the shared
logger has `propagate=False` and `caplog` cannot see it.

| Stage | Meaning |
|---|---|
| `parse_input` | Unusable SQS message |
| `orchestrate` | Invocation context (the adapter default) |
| `validate_job` | Job missing or status neither `PAINTED` nor `COMPLETED` |
| `redelivery` | Job already `COMPLETED`, resending the result notification |
| `skip_bedrock` | Job still `PAINTED` with `result.json` already stored |
| `download_image`, `fetch_prompt`, `invoke_bedrock`, `upload_result` | Step start |
| `bedrock_response` | Raw model reply, logged before validation |
| `bedrock_error` | Processing failed; job marked `FAILED` |
| `update_status_failed_error` | Failed `FAILED` status write; logged and swallowed |
| `report_failure_error` | Failed send of the `FAILED` message to the result queue; logged and swallowed |
| `notify_error`, `update_status_completed_error` | Failed result notification or `COMPLETED` write; logged and re-raised so SQS redelivers |
| `complete` | Job completed successfully |

## Message formats

Input (SQS message body on the guide-creation queue):

```json
{"jobId": "<uuid>"}
```

Output (result queue message on success):

```json
{"jobId": "<uuid>", "status": "COMPLETED"}
```

Output on a processing failure:

```json
{"jobId": "<uuid>", "status": "FAILED", "message": "Guide generation failed: <exception class name>"}
```

Stored object `painted_images/<jobId>/result.json` (the validated model document):

```json
{"colors": [{"detail": "armor", "paint": "A9A9A9"}]}
```

## Timeouts and retries

- Each Bedrock call makes at most `BEDROCK_MAX_ATTEMPTS` = 2 total attempts (standard
  retry mode, one retry). Each attempt has a read timeout of
  `BEDROCK_READ_TIMEOUT_SECONDS` (default 300 s).
- [PipelineStack](../../infra/pipeline_stack.py) sets `BEDROCK_TIMEOUT_SECONDS` to 900 s.
  Two 300 s reads use 600 s of that budget, leaving 300 s for connections, retry backoff,
  S3, SQS and DynamoDB. Increasing the read timeout reduces this margin.
- [FoundationStack](../../infra/foundation_stack.py) sets the guide-creation queue's
  visibility timeout to 1800 s, longer than the Lambda timeout.

## Development

Run from `backend/bedrock/`:

```bash
pip install -r requirements.txt -r requirements-dev.txt
pytest
```

Single file: `pytest tests/test_handler.py`. Single test:
`pytest tests/test_handler.py::TestLambdaHandler::test_happy_path`.

The tests use `moto` for S3 and DynamoDB and `MagicMock` for Bedrock, so they need no AWS
credentials or network access. Use `pytest -p no:cacheprovider` to skip writing `.pytest_cache`.

## Deployment

- **Runtime**: Python 3.12
- **Trigger**: SQS guide-creation queue, one message per invocation
- **Timeout**: 900 s, set in `infra/pipeline_stack.py`. See [Timeouts and retries](#timeouts-and-retries).

### Example IAM execution role

Replace the `<...>` placeholders. The trust policy lets Lambda assume the role; the
permissions policy grants only what the handler calls.

Trust policy:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Principal": {"Service": "lambda.amazonaws.com"},
      "Action": "sts:AssumeRole"
    }
  ]
}
```

Permissions policy:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "Logs",
      "Effect": "Allow",
      "Action": ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents"],
      "Resource": "arn:aws:logs:<region>:<account-id>:log-group:/aws/lambda/<function-name>:*"
    },
    {
      "Sid": "ListPaintedImages",
      "Effect": "Allow",
      "Action": "s3:ListBucket",
      "Resource": "arn:aws:s3:::<paint-bucket>",
      "Condition": {"StringLike": {"s3:prefix": "painted_images/*"}}
    },
    {
      "Sid": "ReadPaintedImagesWriteResult",
      "Effect": "Allow",
      "Action": ["s3:GetObject", "s3:PutObject"],
      "Resource": "arn:aws:s3:::<paint-bucket>/painted_images/*"
    },
    {
      "Sid": "ReadPrompt",
      "Effect": "Allow",
      "Action": "s3:GetObject",
      "Resource": "arn:aws:s3:::<static-bucket>/prompts/miniature-photo-to-rgb-prompt.md"
    },
    {
      "Sid": "JobsTable",
      "Effect": "Allow",
      "Action": ["dynamodb:GetItem", "dynamodb:UpdateItem"],
      "Resource": "arn:aws:dynamodb:<region>:<account-id>:table/<jobs-table>"
    },
    {
      "Sid": "ConsumeGuideCreationQueue",
      "Effect": "Allow",
      "Action": ["sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:GetQueueAttributes"],
      "Resource": "arn:aws:sqs:<region>:<account-id>:<guide-creation-queue>"
    },
    {
      "Sid": "SendResult",
      "Effect": "Allow",
      "Action": "sqs:SendMessage",
      "Resource": "arn:aws:sqs:<region>:<account-id>:<result-queue>"
    },
    {
      "Sid": "InvokeBedrock",
      "Effect": "Allow",
      "Action": "bedrock:InvokeModel",
      "Resource": [
        "arn:aws:bedrock:<region>:<account-id>:inference-profile/global.anthropic.claude-sonnet-4-6",
        "arn:aws:bedrock:::foundation-model/anthropic.claude-sonnet-4-6",
        "arn:aws:bedrock:*::foundation-model/anthropic.claude-sonnet-4-6"
      ]
    }
  ]
}
```

Notes:

- The Converse API is authorized by `bedrock:InvokeModel`. A `global.` inference profile
  also needs access to the underlying foundation model in every region it routes to,
  hence the wildcard-region foundation-model ARN. Update both ARNs if you override
  `BEDROCK_MODEL_ID`.
- Add `kms:Decrypt` / `kms:GenerateDataKey` on the key if the buckets, table or queues use a
  customer-managed KMS key.
