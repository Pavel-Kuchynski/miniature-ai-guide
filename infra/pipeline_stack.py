"""Pipeline stack: the paint, bedrock and result Lambdas and their queues."""

from pathlib import Path
from typing import Any

import aws_cdk as cdk
from aws_cdk import aws_apigatewayv2 as apigatewayv2
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda_event_sources as event_sources
from aws_cdk import aws_logs as logs
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_sqs as sqs

from constructs import Construct
from constructs.python_lambda import PythonLambda

__all__ = ["BEDROCK_MODEL_ID", "OPENAI_MODEL", "PipelineStack"]

BACKEND_DIR = Path(__file__).resolve().parent.parent / "backend"

# Both equal the defaults of the handlers, so the stack and the code
# agree on the model in use.
BEDROCK_MODEL_ID = "global.anthropic.claude-sonnet-4-6"
OPENAI_MODEL = "gpt-image-2.5-flare"

# The prefix of an inference profile ID is not part of the ID of the
# foundation model it routes to.
INFERENCE_PROFILE_PREFIXES = ("global", "us", "eu", "apac")

# Key prefixes of the buckets, as the handlers use them.
UPLOADS_PREFIX = "uploads/"
PAINTED_PREFIX = "painted_images/"
PROMPTS_PREFIX = "prompts/"
VALLEJO_PREFIX = "vallejo/"

# Each timeout stays below the queue visibility timeout of the
# foundation stack, so a running invocation never sees its message
# delivered a second time.
PAINT_TIMEOUT_SECONDS = 900
BEDROCK_TIMEOUT_SECONDS = 900
RESULT_TIMEOUT_SECONDS = 60

# One message per invocation: no handler reports partial batch failures,
# so a raise must affect one message only.
SQS_BATCH_SIZE = 1


class PipelineStack(cdk.Stack):
    """The three Lambdas of the generate flow, each fed by one queue.

    The functions run the code of `backend/paint`, `backend/bedrock` and
    `backend/result`.

    Attributes:
        paint: The function that paints the image with OpenAI.
        bedrock: The function that extracts the colours with Bedrock.
        result: The function that pushes the result to the WebSocket.
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        name_prefix: str,
        openai_secret_name: str,
        jobs_table: dynamodb.ITable,
        uploads_bucket: s3.IBucket,
        paint_bucket: s3.IBucket,
        static_bucket: s3.IBucket,
        paint_queue: sqs.IQueue,
        guide_creation_queue: sqs.IQueue,
        result_queue: sqs.IQueue,
        web_socket_stage: apigatewayv2.WebSocketStage,
        log_group: logs.ILogGroup,
        log_level: str,
        **kwargs: Any,
    ) -> None:
        """Create the stack.

        Args:
            scope: The parent construct.
            construct_id: The stack id.
            name_prefix: Prefix of the resource names (stage included).
            openai_secret_name: Secrets Manager name of the OpenAI API
                key; only the name is used, never the value.
            jobs_table: The jobs table of the foundation stack.
            uploads_bucket: The uploads bucket of the foundation stack.
            paint_bucket: The paint bucket of the foundation stack.
            static_bucket: The static bucket of the foundation stack.
            paint_queue: The queue that triggers `paint`.
            guide_creation_queue: The queue that triggers `bedrock`.
            result_queue: The queue that triggers `result`.
            web_socket_stage: The stage of the WebSocket API that
                `result` posts to.
            log_group: The shared log group of the foundation stack
                that all functions write to.
            log_level: Value of `LOG_LEVEL` for every function.
            **kwargs: Passed on to `cdk.Stack`.
        """
        super().__init__(scope, construct_id, **kwargs)
        self._name_prefix = name_prefix
        self._openai_secret_name = openai_secret_name
        self._jobs_table = jobs_table
        self._uploads_bucket = uploads_bucket
        self._paint_bucket = paint_bucket
        self._static_bucket = static_bucket
        self._paint_queue = paint_queue
        self._guide_creation_queue = guide_creation_queue
        self._result_queue = result_queue
        self._web_socket_stage = web_socket_stage
        self._log_group = log_group
        self._log_level = log_level
        self.paint = self._create_paint()
        self.bedrock = self._create_bedrock()
        self.result = self._create_result()

    def _create_paint(self) -> PythonLambda:
        """Create the function that paints, fed by the paint queue."""
        function = PythonLambda(
            self,
            "Paint",
            log_group=self._log_group,
            log_level=self._log_level,
            source_dir=BACKEND_DIR / "paint",
            timeout_seconds=PAINT_TIMEOUT_SECONDS,
            environment={
                "UPLOAD_BUCKET_NAME": self._uploads_bucket.bucket_name,
                "STATIC_BUCKET_NAME": self._static_bucket.bucket_name,
                "PAINT_BUCKET_NAME": self._paint_bucket.bucket_name,
                "JOBS_TABLE_NAME": self._jobs_table.table_name,
                "GUIDE_CREATION_QUEUE_URL": (
                    self._guide_creation_queue.queue_url
                ),
                "RESULT_QUEUE_URL": self._result_queue.queue_url,
                "OPENAI_MODEL": OPENAI_MODEL,
                "OPENAI_API_KEY_SECRET_NAME": self._openai_secret_name,
            },
        )
        self._add_paint_grants(function)
        self._add_queue_trigger(function, self._paint_queue)
        return function

    def _create_bedrock(self) -> PythonLambda:
        """Create the function that extracts colours, fed by its queue."""
        function = PythonLambda(
            self,
            "Bedrock",
            log_group=self._log_group,
            log_level=self._log_level,
            source_dir=BACKEND_DIR / "bedrock",
            timeout_seconds=BEDROCK_TIMEOUT_SECONDS,
            environment={
                "PAINT_BUCKET_NAME": self._paint_bucket.bucket_name,
                "STATIC_BUCKET_NAME": self._static_bucket.bucket_name,
                "JOBS_TABLE_NAME": self._jobs_table.table_name,
                "RESULT_QUEUE_URL": self._result_queue.queue_url,
                "BEDROCK_MODEL_ID": BEDROCK_MODEL_ID,
            },
        )
        self._add_bedrock_grants(function)
        self._add_queue_trigger(function, self._guide_creation_queue)
        return function

    def _create_result(self) -> PythonLambda:
        """Create the function that pushes the result to the browser."""
        function = PythonLambda(
            self,
            "Result",
            log_group=self._log_group,
            log_level=self._log_level,
            source_dir=BACKEND_DIR / "result",
            timeout_seconds=RESULT_TIMEOUT_SECONDS,
            environment={
                "PAINT_BUCKET_NAME": self._paint_bucket.bucket_name,
                "STATIC_BUCKET_NAME": self._static_bucket.bucket_name,
                "JOBS_TABLE_NAME": self._jobs_table.table_name,
                "VITE_WS_BASE_URL": self._web_socket_stage.url,
            },
        )
        self._add_result_grants(function)
        self._add_queue_trigger(function, self._result_queue)
        return function

    def _add_paint_grants(self, function: PythonLambda) -> None:
        """Grant what `backend/paint` calls, on exact resources."""
        role = function.role
        role.add_to_policy(
            iam.PolicyStatement(
                actions=["s3:GetObject"],
                resources=[
                    self._uploads_bucket.arn_for_objects(
                        f"{UPLOADS_PREFIX}*"
                    )
                ],
            )
        )
        role.add_to_policy(
            self._list_statement(self._uploads_bucket, UPLOADS_PREFIX)
        )
        role.add_to_policy(self._read_prompts_statement())
        role.add_to_policy(self._read_write_painted_statement())
        role.add_to_policy(
            self._list_statement(self._paint_bucket, PAINTED_PREFIX)
        )
        role.add_to_policy(self._job_read_update_statement())
        role.add_to_policy(self._send_statement(self._guide_creation_queue))
        role.add_to_policy(self._send_statement(self._result_queue))
        # The name is given by the config; the suffix of a secret ARN is
        # random, so the `-*` is the only wildcard allowed here.
        role.add_to_policy(
            iam.PolicyStatement(
                actions=["secretsmanager:GetSecretValue"],
                resources=[
                    self.format_arn(
                        service="secretsmanager",
                        resource="secret",
                        resource_name=f"{self._openai_secret_name}-*",
                        arn_format=cdk.ArnFormat.COLON_RESOURCE_NAME,
                    )
                ],
            )
        )

    def _add_bedrock_grants(self, function: PythonLambda) -> None:
        """Grant what `backend/bedrock` calls, on exact resources."""
        role = function.role
        role.add_to_policy(
            self._list_statement(self._paint_bucket, PAINTED_PREFIX)
        )
        role.add_to_policy(self._read_write_painted_statement())
        role.add_to_policy(self._read_prompts_statement())
        role.add_to_policy(self._job_read_update_statement())
        role.add_to_policy(self._send_statement(self._result_queue))
        # `converse` is authorised by `bedrock:InvokeModel`, on the
        # inference profile and on the model it routes to.
        role.add_to_policy(
            iam.PolicyStatement(
                actions=["bedrock:InvokeModel"],
                resources=self._bedrock_model_arns(),
            )
        )

    def _add_result_grants(self, function: PythonLambda) -> None:
        """Grant what `backend/result` calls, on exact resources."""
        role = function.role
        role.add_to_policy(self._read_write_painted_statement())
        role.add_to_policy(
            self._list_statement(self._paint_bucket, PAINTED_PREFIX)
        )
        role.add_to_policy(
            iam.PolicyStatement(
                actions=["s3:GetObject"],
                resources=[
                    self._static_bucket.arn_for_objects(
                        f"{VALLEJO_PREFIX}*"
                    )
                ],
            )
        )
        role.add_to_policy(
            iam.PolicyStatement(
                actions=["dynamodb:GetItem"],
                resources=[self._jobs_table.table_arn],
            )
        )
        # The management API call `post_to_connection` is a POST on
        # `@connections/<id>` of the stage.
        stage = self._web_socket_stage
        role.add_to_policy(
            iam.PolicyStatement(
                actions=["execute-api:ManageConnections"],
                resources=[
                    self.format_arn(
                        service="execute-api",
                        resource=stage.api.api_id,
                        resource_name=(
                            f"{stage.stage_name}/POST/@connections/*"
                        ),
                    )
                ],
            )
        )

    def _bedrock_model_arns(self) -> list[str]:
        """The inference profile and foundation model ARNs of the model."""
        model_id = BEDROCK_MODEL_ID
        prefix, _, rest = model_id.partition(".")
        foundation_model_id = (
            rest if prefix in INFERENCE_PROFILE_PREFIXES else model_id
        )
        return [
            self.format_arn(
                service="bedrock",
                resource="inference-profile",
                resource_name=model_id,
            ),
            # The profile routes to other regions and the model ARN has
            # no account.
            cdk.Arn.format(
                cdk.ArnComponents(
                    service="bedrock",
                    region="*",
                    account="",
                    resource="foundation-model",
                    resource_name=foundation_model_id,
                ),
                self,
            ),
        ]

    def _read_prompts_statement(self) -> iam.PolicyStatement:
        """Allow reading the prompt files of the static bucket."""
        return iam.PolicyStatement(
            actions=["s3:GetObject"],
            resources=[
                self._static_bucket.arn_for_objects(f"{PROMPTS_PREFIX}*")
            ],
        )

    def _read_write_painted_statement(self) -> iam.PolicyStatement:
        """Allow reading and writing the painted images and results."""
        return iam.PolicyStatement(
            actions=["s3:GetObject", "s3:PutObject"],
            resources=[
                self._paint_bucket.arn_for_objects(f"{PAINTED_PREFIX}*")
            ],
        )

    @staticmethod
    def _list_statement(
        bucket: s3.IBucket, prefix: str
    ) -> iam.PolicyStatement:
        """Allow listing the bucket, and only under the prefix."""
        return iam.PolicyStatement(
            actions=["s3:ListBucket"],
            resources=[bucket.bucket_arn],
            conditions={"StringLike": {"s3:prefix": [f"{prefix}*"]}},
        )

    def _job_read_update_statement(self) -> iam.PolicyStatement:
        """Allow reading and updating a job (no index access)."""
        return iam.PolicyStatement(
            actions=["dynamodb:GetItem", "dynamodb:UpdateItem"],
            resources=[self._jobs_table.table_arn],
        )

    @staticmethod
    def _send_statement(queue: sqs.IQueue) -> iam.PolicyStatement:
        """Allow sending a message to the queue."""
        return iam.PolicyStatement(
            actions=["sqs:SendMessage"], resources=[queue.queue_arn]
        )

    @staticmethod
    def _add_queue_trigger(
        function: PythonLambda, queue: sqs.IQueue
    ) -> None:
        """Invoke the function for each message of the queue."""
        function.function.add_event_source(
            event_sources.SqsEventSource(queue, batch_size=SQS_BATCH_SIZE)
        )
