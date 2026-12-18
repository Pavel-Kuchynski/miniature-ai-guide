"""API stack: the upload, confirm and start-job Lambdas behind an HTTP API."""

from pathlib import Path
from typing import Any

import aws_cdk as cdk
from aws_cdk import aws_apigatewayv2 as apigatewayv2
from aws_cdk import aws_apigatewayv2_authorizers as authorizers
from aws_cdk import aws_apigatewayv2_integrations as integrations
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_iam as iam
from aws_cdk import aws_logs as logs
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_sqs as sqs

from access_logs import enable_access_logs
from constants import CORS_MAX_AGE_SECONDS, LOCAL_FRONTEND_ORIGIN
from constructs import Construct
from constructs.python_lambda import PythonLambda

__all__ = ["ApiStack"]

BACKEND_DIR = Path(__file__).resolve().parent.parent / "backend"

# The key prefix of the uploaded images; the handlers list and sign here.
UPLOADS_PREFIX = "uploads/"


class ApiStack(cdk.Stack):
    """The three Lambdas of the upload flow and the API in front of them.

    The functions run the code of `backend/lambda_upload`,
    `backend/upload-confirmation` and `backend/start_job`. Each role holds
    only the actions its handler calls. The API accepts a request only
    with a JWT of the configured Cognito user pool and app client.
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        name_prefix: str,
        stage_name: str,
        distribution_origin: str,
        cognito_user_pool_id: str,
        cognito_client_id: str,
        jobs_table: dynamodb.ITable,
        uploads_bucket: s3.IBucket,
        paint_queue: sqs.IQueue,
        log_group: logs.ILogGroup,
        log_level: str,
        **kwargs: Any,
    ) -> None:
        """Create the stack.

        Args:
            scope: The parent construct.
            construct_id: The stack id.
            name_prefix: Prefix of the API name (stage included).
            stage_name: Name of the one API stage, the last part of the
                API URL.
            distribution_origin: Origin of the CDK CloudFront
                distribution, allowed by the API CORS configuration
                next to the local development origin.
            cognito_user_pool_id: ID of the user pool whose tokens the
                authorizer accepts, in the `<region>_<id>` form.
            cognito_client_id: App client ID, the `aud` of the ID token.
            jobs_table: The jobs table of the foundation stack.
            uploads_bucket: The uploads bucket of the foundation stack.
            paint_queue: The paint queue of the foundation stack.
            log_group: The shared log group of the foundation stack
                that all functions write to.
            log_level: Value of `LOG_LEVEL` for every function.
            **kwargs: Passed on to `cdk.Stack`.
        """
        super().__init__(scope, construct_id, **kwargs)
        self._jobs_table = jobs_table
        self._uploads_bucket = uploads_bucket
        self._paint_queue = paint_queue
        self._log_group = log_group
        self._log_level = log_level
        self.lambda_upload = self._create_lambda_upload()
        self.upload_confirmation = self._create_upload_confirmation()
        self.start_job = self._create_start_job()
        self._create_api(
            name_prefix=name_prefix,
            stage_name=stage_name,
            allowed_origins=[LOCAL_FRONTEND_ORIGIN, distribution_origin],
            cognito_user_pool_id=cognito_user_pool_id,
            cognito_client_id=cognito_client_id,
        )

    def _create_lambda_upload(self) -> PythonLambda:
        """Create the function that signs the upload URL."""
        function = PythonLambda(
            self,
            "LambdaUpload",
            log_group=self._log_group,
            log_level=self._log_level,
            source_dir=BACKEND_DIR / "lambda_upload",
            environment={
                "UPLOAD_BUCKET_NAME": self._uploads_bucket.bucket_name
            },
        )
        # The presigned PUT is signed with this role, so the role needs
        # the permission although the handler makes no S3 call.
        function.role.add_to_policy(
            iam.PolicyStatement(
                actions=["s3:PutObject"],
                resources=[
                    self._uploads_bucket.arn_for_objects(
                        f"{UPLOADS_PREFIX}*"
                    )
                ],
            )
        )
        return function

    def _create_upload_confirmation(self) -> PythonLambda:
        """Create the function that confirms the upload and adds the job."""
        function = PythonLambda(
            self,
            "UploadConfirmation",
            log_group=self._log_group,
            log_level=self._log_level,
            source_dir=BACKEND_DIR / "upload-confirmation",
            environment={
                "UPLOAD_BUCKET_NAME": self._uploads_bucket.bucket_name,
                "JOBS_TABLE_NAME": self._jobs_table.table_name,
            },
        )
        function.role.add_to_policy(self._list_uploads_statement())
        function.role.add_to_policy(
            iam.PolicyStatement(
                actions=["dynamodb:PutItem", "dynamodb:GetItem"],
                resources=[self._jobs_table.table_arn],
            )
        )
        return function

    def _create_start_job(self) -> PythonLambda:
        """Create the function that starts a job and queues the painting."""
        function = PythonLambda(
            self,
            "StartJob",
            log_group=self._log_group,
            log_level=self._log_level,
            source_dir=BACKEND_DIR / "start_job",
            environment={
                "UPLOAD_BUCKET_NAME": self._uploads_bucket.bucket_name,
                "JOBS_TABLE_NAME": self._jobs_table.table_name,
                "PAINT_QUEUE_URL": self._paint_queue.queue_url,
            },
        )
        function.role.add_to_policy(self._list_uploads_statement())
        function.role.add_to_policy(
            iam.PolicyStatement(
                actions=["dynamodb:GetItem", "dynamodb:UpdateItem"],
                resources=[self._jobs_table.table_arn],
            )
        )
        function.role.add_to_policy(
            iam.PolicyStatement(
                actions=["sqs:SendMessage"],
                resources=[self._paint_queue.queue_arn],
            )
        )
        return function

    def _list_uploads_statement(self) -> iam.PolicyStatement:
        """Allow listing the uploaded images, and only under `uploads/`."""
        return iam.PolicyStatement(
            actions=["s3:ListBucket"],
            resources=[self._uploads_bucket.bucket_arn],
            conditions={
                "StringLike": {"s3:prefix": [f"{UPLOADS_PREFIX}*"]}
            },
        )

    def _create_api(
        self,
        *,
        name_prefix: str,
        stage_name: str,
        allowed_origins: list[str],
        cognito_user_pool_id: str,
        cognito_client_id: str,
    ) -> None:
        """Create the HTTP API, its one stage, the routes and the output."""
        # Without a default stage and a `$default` route, the automatic
        # answer to a browser preflight needs no JWT.
        http_api = apigatewayv2.HttpApi(
            self,
            "HttpApi",
            api_name=f"{name_prefix}-api",
            create_default_stage=False,
            cors_preflight=apigatewayv2.CorsPreflightOptions(
                allow_origins=allowed_origins,
                allow_methods=[
                    apigatewayv2.CorsHttpMethod.POST,
                    apigatewayv2.CorsHttpMethod.PUT,
                    apigatewayv2.CorsHttpMethod.OPTIONS,
                ],
                allow_headers=["Authorization", "Content-Type"],
                max_age=cdk.Duration.seconds(CORS_MAX_AGE_SECONDS),
            ),
        )
        stage = apigatewayv2.HttpStage(
            self,
            "Stage",
            http_api=http_api,
            stage_name=stage_name,
            auto_deploy=True,
        )
        enable_access_logs(self, stage)
        # The pool ID starts with the region of the pool, which need not
        # be the region of this stack.
        pool_region = cognito_user_pool_id.split("_", 1)[0]
        authorizer = authorizers.HttpJwtAuthorizer(
            "JwtAuthorizer",
            jwt_issuer=(
                f"https://cognito-idp.{pool_region}.amazonaws.com/"
                f"{cognito_user_pool_id}"
            ),
            jwt_audience=[cognito_client_id],
        )
        routes = [
            ("/upload-urls", apigatewayv2.HttpMethod.POST, self.lambda_upload),
            ("/jobs", apigatewayv2.HttpMethod.PUT, self.upload_confirmation),
            (
                "/jobs/{jobId}/instruction",
                apigatewayv2.HttpMethod.POST,
                self.start_job,
            ),
        ]
        for path, method, function in routes:
            http_api.add_routes(
                path=path,
                methods=[method],
                integration=integrations.HttpLambdaIntegration(
                    f"{function.node.id}Integration",
                    function.function,
                    # The handlers read the claims of payload format 2.0.
                    payload_format_version=(
                        apigatewayv2.PayloadFormatVersion.VERSION_2_0
                    ),
                ),
                authorizer=authorizer,
            )
        cdk.CfnOutput(self, "ApiUrl", value=stage.url)
