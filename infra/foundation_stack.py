"""Foundation stack of the miniature-ai-guide infrastructure."""

from pathlib import Path
from typing import Any

import aws_cdk as cdk
from aws_cdk import aws_cloudfront as cloudfront
from aws_cdk import aws_cloudfront_origins as origins
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_logs as logs
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_s3_deployment as s3_deployment
from aws_cdk import aws_sqs as sqs

from constants import CORS_MAX_AGE_SECONDS, LOCAL_FRONTEND_ORIGIN
from constructs import Construct

__all__ = ["FoundationStack"]

# The files copied into the static bucket; the keys are the paths below it.
SEED_ASSETS_DIR = Path(__file__).resolve().parent / "assets"

# The consumer Lambdas time out at 900 s (paint, bedrock) and 60 s
# (result); the queue must hide a message for longer, or a slow
# invocation would see it delivered a second time.
QUEUE_VISIBILITY_TIMEOUT_SECONDS = 1800
# Failed deliveries before a message moves to the dead-letter queue.
MAX_RECEIVE_COUNT = 3
# A dead-letter queue must keep messages at least as long as its source
# queue (4 days); the longer window leaves time to inspect failures.
DLQ_RETENTION_DAYS = 14

UPLOADS_EXPIRATION_DAYS = 1
PAINT_EXPIRATION_DAYS = 3


class FoundationStack(cdk.Stack):
    """Shared jobs table, buckets, queues, log group and distribution.

    The resource names are built from `name_prefix`, for example
    `miniature-ai-dev`, so they never clash with the resources that
    were created by hand. Nothing here is wired to a Lambda yet.

    The CloudFront distribution in front of the private frontend
    bucket (`self.distribution`) lives here so that the CORS rules of
    the uploads and paint buckets can allow its origin in the same
    stack; the distribution refers only to the frontend bucket, so
    there is no circular reference.
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        name_prefix: str,
        **kwargs: Any,
    ) -> None:
        """Create the stack.

        Args:
            scope: The parent construct.
            construct_id: The stack id.
            name_prefix: Prefix of every resource name (stage included).
            **kwargs: Passed on to `cdk.Stack`.
        """
        super().__init__(scope, construct_id, **kwargs)
        self._name_prefix = name_prefix
        self._allowed_origins = [LOCAL_FRONTEND_ORIGIN]
        self.jobs_table = self._create_jobs_table()
        self._create_buckets()
        self._create_queues()
        self.log_group = self._create_log_group()
        self._seed_static_bucket()
        self._add_outputs()

    def _create_jobs_table(self) -> dynamodb.Table:
        """Create the jobs table and the connection lookup index."""
        table = dynamodb.Table(
            self,
            "JobsTable",
            table_name=f"{self._name_prefix}-jobs",
            partition_key=dynamodb.Attribute(
                name="jobId", type=dynamodb.AttributeType.STRING
            ),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
            time_to_live_attribute="ttl",
            point_in_time_recovery_specification=(
                dynamodb.PointInTimeRecoverySpecification(
                    point_in_time_recovery_enabled=True
                )
            ),
            removal_policy=cdk.RemovalPolicy.RETAIN,
        )
        # The name is fixed by backend/close_connection/handler.py.
        table.add_global_secondary_index(
            index_name="connectionId-index",
            partition_key=dynamodb.Attribute(
                name="connectionId", type=dynamodb.AttributeType.STRING
            ),
            projection_type=dynamodb.ProjectionType.KEYS_ONLY,
        )
        return table

    def _create_log_group(self) -> logs.LogGroup:
        """Create the one log group that all Lambdas write to.

        No name is set, so CloudFormation generates one and a later
        replacement cannot clash with it. The group outlives the stack.
        """
        return logs.LogGroup(
            self,
            "LambdaLogGroup",
            retention=logs.RetentionDays.ONE_MONTH,
            removal_policy=cdk.RemovalPolicy.RETAIN,
        )

    def _create_buckets(self) -> None:
        """Create the frontend, uploads, paint and static buckets.

        The frontend bucket and its distribution come first: the CORS
        rules of the uploads and paint buckets are built from the
        allowed origins, which include the distribution origin, and
        CDK copies the list when the rule is created.
        """
        self.frontend_bucket = self._create_bucket(
            "FrontendBucket", "frontend"
        )
        self._create_frontend_distribution()
        self.uploads_bucket = self._create_bucket(
            "UploadsBucket",
            "uploads",
            expiration_days=UPLOADS_EXPIRATION_DAYS,
            # The browser PUTs to a presigned URL and reads the ETag.
            cors_rule=s3.CorsRule(
                allowed_methods=[s3.HttpMethods.PUT],
                allowed_origins=self._allowed_origins,
                allowed_headers=["Content-Type"],
                exposed_headers=["ETag"],
                max_age=CORS_MAX_AGE_SECONDS,
            ),
        )
        self.paint_bucket = self._create_bucket(
            "PaintBucket",
            "paint",
            expiration_days=PAINT_EXPIRATION_DAYS,
            # The browser downloads the image and result.json by
            # presigned URL.
            cors_rule=s3.CorsRule(
                allowed_methods=[s3.HttpMethods.GET],
                allowed_origins=self._allowed_origins,
                allowed_headers=["*"],
                exposed_headers=["Content-Type", "Content-Length"],
                max_age=CORS_MAX_AGE_SECONDS,
            ),
        )
        self.static_bucket = self._create_bucket("StaticBucket", "static")

    def _create_frontend_distribution(self) -> None:
        """Serve the frontend bucket through CloudFront with OAC.

        The bucket stays private: the origin access control adds a
        bucket policy that lets only this distribution read objects.
        A missing object (403 or 404 from S3) returns `/index.html`
        with status 200. The origin of the distribution is added to
        the allowed origins of the uploads and paint bucket CORS rules.
        """
        self.distribution = cloudfront.Distribution(
            self,
            "FrontendDistribution",
            default_root_object="index.html",
            default_behavior=cloudfront.BehaviorOptions(
                origin=origins.S3BucketOrigin.with_origin_access_control(
                    self.frontend_bucket
                ),
                viewer_protocol_policy=(
                    cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS
                ),
            ),
            error_responses=[
                cloudfront.ErrorResponse(
                    http_status=status,
                    response_http_status=200,
                    response_page_path="/index.html",
                )
                for status in (403, 404)
            ],
            price_class=cloudfront.PriceClass.PRICE_CLASS_100,
        )
        self._allowed_origins.append(
            f"https://{self.distribution.distribution_domain_name}"
        )

    def _create_bucket(
        self,
        construct_id: str,
        purpose: str,
        *,
        expiration_days: int | None = None,
        cors_rule: s3.CorsRule | None = None,
    ) -> s3.Bucket:
        """Create a private, encrypted, SSL-only, retained bucket."""
        lifecycle_rules = []
        if expiration_days is not None:
            lifecycle_rules.append(
                s3.LifecycleRule(expiration=cdk.Duration.days(expiration_days))
            )
        return s3.Bucket(
            self,
            construct_id,
            bucket_name=f"{self._name_prefix}-{purpose}",
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            encryption=s3.BucketEncryption.S3_MANAGED,
            enforce_ssl=True,
            removal_policy=cdk.RemovalPolicy.RETAIN,
            lifecycle_rules=lifecycle_rules,
            cors=[cors_rule] if cors_rule is not None else None,
        )

    def _create_queues(self) -> None:
        """Create the three work queues, each with a dead-letter queue."""
        self.paint_queue = self._create_queue("PaintQueue", "paint")
        self.guide_creation_queue = self._create_queue(
            "GuideCreationQueue", "guide-creation"
        )
        self.result_queue = self._create_queue("ResultQueue", "result")

    def _create_queue(self, construct_id: str, purpose: str) -> sqs.Queue:
        """Create a work queue and its dead-letter queue `<name>-dlq`."""
        queue_name = f"{self._name_prefix}-{purpose}"
        dead_letter_queue = sqs.Queue(
            self,
            f"{construct_id}Dlq",
            queue_name=f"{queue_name}-dlq",
            retention_period=cdk.Duration.days(DLQ_RETENTION_DAYS),
            encryption=sqs.QueueEncryption.SQS_MANAGED,
        )
        return sqs.Queue(
            self,
            construct_id,
            queue_name=queue_name,
            visibility_timeout=cdk.Duration.seconds(
                QUEUE_VISIBILITY_TIMEOUT_SECONDS
            ),
            encryption=sqs.QueueEncryption.SQS_MANAGED,
            dead_letter_queue=sqs.DeadLetterQueue(
                max_receive_count=MAX_RECEIVE_COUNT,
                queue=dead_letter_queue,
            ),
        )

    def _seed_static_bucket(self) -> None:
        """Copy the prompts and the Vallejo colours into the static bucket.

        The files land at the bucket root, so the keys are
        `prompts/...` and `vallejo/...`. Pruning is off: the deployment
        never deletes an object it did not upload, but it overwrites
        the seeded keys when their content changes.
        """
        s3_deployment.BucketDeployment(
            self,
            "StaticSeed",
            sources=[s3_deployment.Source.asset(str(SEED_ASSETS_DIR))],
            destination_bucket=self.static_bucket,
            prune=False,
            log_group=self._create_helper_log_group(),
        )

    def _create_helper_log_group(self) -> logs.LogGroup:
        """Create the log group of the static seed deployment helper.

        Without it CDK creates a managed group that keeps logs for 731
        days. No name is set and the group outlives the stack, like the
        shared Lambda log group.
        """
        return logs.LogGroup(
            self,
            "StaticSeedLogGroup",
            retention=logs.RetentionDays.ONE_MONTH,
            removal_policy=cdk.RemovalPolicy.RETAIN,
        )

    def _add_outputs(self) -> None:
        """Output the names and ids the later stories wire up.

        Besides the resource names, the distribution domain name and id
        are output for the frontend configuration and deployment.
        """
        names = {
            "JobsTableName": self.jobs_table.table_name,
            "UploadsBucketName": self.uploads_bucket.bucket_name,
            "PaintBucketName": self.paint_bucket.bucket_name,
            "StaticBucketName": self.static_bucket.bucket_name,
            "FrontendBucketName": self.frontend_bucket.bucket_name,
            "FrontendDistributionDomainName": (
                self.distribution.distribution_domain_name
            ),
            "FrontendDistributionId": self.distribution.distribution_id,
            "PaintQueueName": self.paint_queue.queue_name,
            "GuideCreationQueueName": self.guide_creation_queue.queue_name,
            "ResultQueueName": self.result_queue.queue_name,
        }
        for output_id, name in names.items():
            cdk.CfnOutput(self, output_id, value=name)
