# Result Lambda

AWS Lambda that delivers the job result to the client in two steps. Triggered by an SQS
message on the result queue sent by the paint Lambda when the painted image is ready
(`PAINTED`), by the bedrock Lambda on completion (`COMPLETED`), and by the paint or bedrock
Lambda on failure. Looks up the job's WebSocket `connectionId` in DynamoDB. For `PAINTED` it
pushes a presigned URL of the painted image only, so the client can show the image while the
colours are still being extracted. For `COMPLETED` it enriches the bedrock result JSON with
the nearest Vallejo paints, generates presigned download URLs for the result files and
pushes the result to that connection via the API Gateway WebSocket management API.

## Module layout

| File | Contents |
|---|---|
| `handler.py` | `lambda_handler` and the S3 / DynamoDB / WebSocket helpers |
| `result_message.py` | `ResultMessage`, frozen dataclass for a parsed queue message |
| `job_status.py` | `JobStatus` `StrEnum` (`PAINTED`, `COMPLETED`, `FAILED`) |
| `job_not_found_error.py` | `JobNotFoundError`, raised when the job item does not exist |

Logging uses the shared `miniature_logging` package from `backend/_shared` (`configure_logger("result")`), not a local copy.

boto3 clients are cached per execution context (`_get_client`, `_get_management_client`),
and so is the parsed Vallejo palette (`_load_vallejo_palette`). Tests reset them with
`.cache_clear()`.

## Environment variables

[PipelineStack](../../infra/pipeline_stack.py) subscribes this Lambda to the result queue.
Only the senders (paint and Bedrock) need `RESULT_QUEUE_URL`.

| Variable | Description |
|---|---|
| `PAINT_BUCKET_NAME` | S3 bucket holding `painted_images/<jobId>/result.json` and `image_0.png`; the Lambda also writes `result_vallejo.json` there |
| `STATIC_BUCKET_NAME` | S3 bucket holding the Vallejo palette `vallejo/vallejo_colors.csv` |
| `JOBS_TABLE_NAME` | DynamoDB jobs table (item has `connectionId`) |
| `VITE_WS_BASE_URL` | WebSocket base URL, set by `PipelineStack` (`infra/pipeline_stack.py`) from the WebSocket API stage URL; the frontend uses the same value. Format `wss://<api-id>.execute-api.<region>.amazonaws.com/<stage>`; the Lambda converts it to the `https://` management endpoint |

## IAM policy example

Example permissions policy for the Lambda execution role. Replace the `<...>` placeholders
(`<paint-bucket>` = `PAINT_BUCKET_NAME`, `<static-bucket>` = `STATIC_BUCKET_NAME`,
`<jobs-table>` = `JOBS_TABLE_NAME`, `<ws-api-id>` and `<stage>` come from `VITE_WS_BASE_URL`, e.g.
`wss://<ws-api-id>.execute-api.<region>.amazonaws.com/<stage>`).

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "ReadResultQueue",
      "Effect": "Allow",
      "Action": [
        "sqs:ReceiveMessage",
        "sqs:DeleteMessage",
        "sqs:GetQueueAttributes"
      ],
      "Resource": "arn:aws:sqs:<region>:<account-id>:<result-queue-name>"
    },
    {
      "Sid": "ReadJobConnection",
      "Effect": "Allow",
      "Action": "dynamodb:GetItem",
      "Resource": "arn:aws:dynamodb:<region>:<account-id>:table/<jobs-table>"
    },
    {
      "Sid": "ReadVallejoPalette",
      "Effect": "Allow",
      "Action": "s3:GetObject",
      "Resource": "arn:aws:s3:::<static-bucket>/vallejo/*"
    },
    {
      "Sid": "ListResultsPrefix",
      "Effect": "Allow",
      "Action": "s3:ListBucket",
      "Resource": "arn:aws:s3:::<paint-bucket>",
      "Condition": {"StringLike": {"s3:prefix": "painted_images/*"}}
    },
    {
      "Sid": "ReadWriteResults",
      "Effect": "Allow",
      "Action": ["s3:GetObject", "s3:PutObject"],
      "Resource": "arn:aws:s3:::<paint-bucket>/painted_images/*"
    },
    {
      "Sid": "PostToWebSocketConnections",
      "Effect": "Allow",
      "Action": "execute-api:ManageConnections",
      "Resource": "arn:aws:execute-api:<region>:<account-id>:<ws-api-id>/<stage>/POST/@connections/*"
    },
    {
      "Sid": "WriteLogs",
      "Effect": "Allow",
      "Action": [
        "logs:CreateLogGroup",
        "logs:CreateLogStream",
        "logs:PutLogEvents"
      ],
      "Resource": "arn:aws:logs:<region>:<account-id>:log-group:/aws/lambda/<function-name>:*"
    }
  ]
}
```

The `s3:GetObject` permission on `painted_images/*` is what the presigned URLs inherit:
without it the URLs are generated successfully but return `403` when the browser downloads
the files.

The `s3:ListBucket` grant on `painted_images/*` is required for the missing-result mapping.
Without it S3 answers a missing `result.json` with `403 AccessDenied` instead of `NoSuchKey`.
That error is treated as transient and retried, so the client is never told the result is
missing. This is the reason for the `ListResultsPrefix` statement.

## `lambda_handler(event, context) -> None`

Each invocation processes one message. If the handler raises, SQS retries the message.
After three unsuccessful receives, [SQS moves it to the result queue's DLQ](../../infra/README.md#pipeline-stack).

1. `parse_message(event)` returns a `ResultMessage` (`job_id`, `status`, optional
   `failure_message`) from `Records[0].body`, or `None` for any malformed shape. `status`
   must be a `JobStatus` value (`PAINTED`, `COMPLETED` or `FAILED`); any other value, such as
   `IN_PROGRESS`, is rejected the same way. The handler raises `ValueError` for `None`.
2. `get_connection_id(job_id)` reads `connectionId` from the jobs table with a strongly
   consistent read (`ConsistentRead=True`), so a connection written just before the result
   is not missed on a lagging replica. Unknown job (`JobNotFoundError`) → `ValueError`. No
   `connectionId` (client disconnected) → warning, message acknowledged.
3. For `PAINTED`, `generate_image_url(job_id)` creates a presigned GET URL (1 hour) for
   `image_0.png` only (returned as `imageUrl`). `result.json` and `result_vallejo.json` are
   neither read nor written, because the colours do not exist yet. A presign error is logged
   ("Failed to presign image URL") and re-raised. Continue with step 7.
4. For `COMPLETED`, `store_vallejo_result(job_id)` reads `result.json`, runs
   `find_vallejo_colors` and writes `result_vallejo.json` next to it (the original is kept).
   Three kinds of data failure cannot be fixed by a retry, so the client is sent
   `{"jobId", "status": "FAILED", "message": "Result failed: ValueError"}` and the SQS
   message is acknowledged:
   - `result.json` is missing (`NoSuchKey`). The bedrock Lambda stores it before it marks a
     job `COMPLETED`, so a missing file means bad data, not a timing issue.
   - `result.json` is not valid JSON, or the palette or colour data is invalid (`ValueError`).

   Other S3 errors (for example throttling or `403`) are re-raised for retry.
5. For `COMPLETED`, `generate_result_urls(job_id)` creates presigned GET URLs (1 hour) for
   `result_vallejo.json` (returned as `resultUrl`) and `image_0.png` (`imageUrl`).
6. For `FAILED`, the optional failure `message` from the queue body is added to
   the WebSocket message unchanged.
7. `send_to_connection(connection_id, message)` posts the message. A gone connection
   (HTTP 410) is logged and acknowledged; other AWS errors are re-raised so SQS retries.

A missing environment variable raises `KeyError`, which propagates unchanged so the
deployment problem is visible instead of being reported as a bad message.

## Vallejo colour matching

`find_vallejo_colors(result_json)` loads `vallejo/vallejo_colors.csv` from
`STATIC_BUCKET_NAME` (columns `reference,Color,name,r,g,b,hex`; parsed once per warm
Lambda) and, for each entry of `colors`, picks the palette row with the smallest squared
Euclidean RGB distance to the entry's `paint` hex (`RRGGBB` or `#RRGGBB`). The row is added
as `vallejo_color`.

Entries that resolve to the same Vallejo paint (same `vallejo_color.reference`, not the same
input hex) are then merged by `_group_by_vallejo_color`, so `result_vallejo.json` has one
row per paint:

- Groups appear in order of first appearance.
- `detail` is the members' details joined with `", "`, in input order.
- `quantity` is the number of input entries in the group (a unique colour gets `1`).
- `paint`, `vallejo_color` and any other keys are taken from the group's first member.
- Other top-level keys of `result.json` are preserved. The input is not modified.

A `detail` that is not a string raises `ValueError`, because the join would otherwise fail.
A missing `detail` is treated the same way.

```json
{
  "colors": [
    {
      "detail": "helmet trim, chest armor",
      "quantity": 2,
      "paint": "2E4A6B",
      "vallejo_color": {
        "reference": "70.741", "Color": "70.741", "name": "Cam. Black Green",
        "r": 42, "g": 45, "b": 40, "hex": "#2A2D28"
      }
    }
  ]
}
```

## Messages

**Input** (result queue). `status` must be `PAINTED`, `COMPLETED` or `FAILED`. The
paint Lambda sends `PAINTED` once the painted image is stored and the guide-creation message
is sent; the bedrock Lambda sends `COMPLETED` once the colour list is stored. The queue is a
standard queue, so `PAINTED` can arrive twice or after `COMPLETED`; the client must tolerate
that.
```json
{"jobId": "<uuid>", "status": "PAINTED"}
```
```json
{"jobId": "<uuid>", "status": "COMPLETED"}
```
A failure sent by the paint Lambda (`Painting failed: <ExceptionClassName>`) or the bedrock
Lambda (`Guide generation failed: <ExceptionClassName>`) also carries the reason:
```json
{"jobId": "<uuid>", "status": "FAILED", "message": "Guide generation failed: <ExceptionClassName>"}
```

**WebSocket output.** `PAINTED` sends only the image URL, so the client can show the image
before the colours are ready:
```json
{
  "jobId": "<uuid>",
  "status": "PAINTED",
  "imageUrl": "<presigned_url_to_image_0.png>"
}
```
`COMPLETED` sends both URLs (for `FAILED` only `jobId`, `status` and the optional `message`
are sent):
```json
{
  "jobId": "<uuid>",
  "status": "COMPLETED",
  "resultUrl": "<presigned_url_to_result_vallejo.json>",
  "imageUrl": "<presigned_url_to_image_0.png>"
}
```
If the result data for a `COMPLETED` job is invalid, the client gets this instead:
```json
{"jobId": "<uuid>", "status": "FAILED", "message": "Result failed: ValueError"}
```

## Development

```bash
# from backend/result/
pip install -r requirements.txt -r requirements-dev.txt
python -m pytest tests/ -v
```
