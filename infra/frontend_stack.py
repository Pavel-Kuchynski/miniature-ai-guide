"""Frontend stack: uploads the built web app to the frontend bucket."""

from typing import Any

import aws_cdk as cdk
from aws_cdk import aws_cloudfront as cloudfront
from aws_cdk import aws_logs as logs
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_s3_deployment as s3_deployment

from constructs import Construct

__all__ = ["FrontendStack"]


class FrontendStack(cdk.Stack):
    """Deploys the built frontend and invalidates the CloudFront cache.

    The stack only receives the bucket and the distribution of the
    foundation stack and never exports anything back, so the foundation
    stack does not depend on it. The folder with the build must exist
    at synth time; a missing folder fails the synth on purpose, so a
    broken deploy is never silent.
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        frontend_bucket: s3.IBucket,
        distribution: cloudfront.IDistribution,
        frontend_dist_path: str,
        **kwargs: Any,
    ) -> None:
        """Create the stack.

        Args:
            scope: The parent construct.
            construct_id: The stack id.
            frontend_bucket: The private bucket behind the distribution.
            distribution: The distribution to invalidate after the
                upload.
            frontend_dist_path: Folder with the built frontend
                (`frontend/dist`).
            **kwargs: Passed on to `cdk.Stack`.
        """
        super().__init__(scope, construct_id, **kwargs)
        self.deployment = self._create_deployment(
            frontend_bucket=frontend_bucket,
            distribution=distribution,
            frontend_dist_path=frontend_dist_path,
        )

    def _create_deployment(
        self,
        *,
        frontend_bucket: s3.IBucket,
        distribution: cloudfront.IDistribution,
        frontend_dist_path: str,
    ) -> s3_deployment.BucketDeployment:
        """Upload the build and invalidate every cached path.

        The helper function gets its own log group. Without it CDK
        leaves a managed group that keeps logs for 731 days. No name is
        set and the group outlives the stack, like the shared Lambda
        log group.
        """
        helper_log_group = logs.LogGroup(
            self,
            "FrontendDeploymentLogGroup",
            retention=logs.RetentionDays.ONE_MONTH,
            removal_policy=cdk.RemovalPolicy.RETAIN,
        )
        return s3_deployment.BucketDeployment(
            self,
            "FrontendDeployment",
            sources=[s3_deployment.Source.asset(frontend_dist_path)],
            destination_bucket=frontend_bucket,
            distribution=distribution,
            distribution_paths=["/*"],
            log_group=helper_log_group,
        )
