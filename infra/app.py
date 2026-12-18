"""CDK app entry point, run by the `app` command in cdk.json."""

import os
from pathlib import Path
from typing import Any

import aws_cdk as cdk

from api_stack import ApiStack
from foundation_stack import FoundationStack
from frontend_stack import FrontendStack
from monitoring_stack import MonitoringStack
from pipeline_stack import PipelineStack
from stage_config import load_stage_config
from websocket_api_stack import WebSocketApiStack

__all__ = ["build_app"]

# Set to "1" for AwsSolutions policy validation. Infra CI runs this
# separately from the required synth because findings can fail the CLI.
CDK_NAG_VARIABLE = "CDK_NAG"

# The folder `npm run build` writes; it must exist at synth time.
FRONTEND_DIST_DIR = Path(__file__).resolve().parents[1] / "frontend" / "dist"


def build_app(
    context: dict[str, Any] | None = None,
    frontend_dist_path: Path = FRONTEND_DIST_DIR,
) -> cdk.App:
    """Create the CDK app with the stacks of the configured stage.

    The stage is read from the CDK context (cdk.json or `-c stage=`).
    `context` and `frontend_dist_path` are only for tests; the CDK CLI
    supplies the context and the default folder is the real build.
    With `CDK_NAG=1` in the environment the cdk-nag checks also run.
    """
    app = cdk.App(context=context)
    config = load_stage_config(app.node.try_get_context("stage"))
    name_prefix = f"miniature-ai-{config.stage}"
    env = cdk.Environment(account=config.account, region=config.region)
    foundation = FoundationStack(
        app,
        f"{name_prefix}-foundation",
        name_prefix=name_prefix,
        env=env,
    )
    api = ApiStack(
        app,
        f"{name_prefix}-api",
        name_prefix=name_prefix,
        stage_name=config.stage,
        distribution_origin=(
            f"https://{foundation.distribution.distribution_domain_name}"
        ),
        cognito_user_pool_id=config.cognito_user_pool_id,
        cognito_client_id=config.cognito_client_id,
        jobs_table=foundation.jobs_table,
        uploads_bucket=foundation.uploads_bucket,
        paint_queue=foundation.paint_queue,
        log_group=foundation.log_group,
        log_level=config.log_level,
        env=env,
    )
    api.add_stack_dependency(foundation)
    websocket_api = WebSocketApiStack(
        app,
        f"{name_prefix}-websocket-api",
        name_prefix=name_prefix,
        stage_name=config.stage,
        cognito_user_pool_id=config.cognito_user_pool_id,
        cognito_client_id=config.cognito_client_id,
        jobs_table=foundation.jobs_table,
        log_group=foundation.log_group,
        log_level=config.log_level,
        env=env,
    )
    websocket_api.add_stack_dependency(foundation)
    pipeline = PipelineStack(
        app,
        f"{name_prefix}-pipeline",
        name_prefix=name_prefix,
        openai_secret_name=config.openai_secret_name,
        jobs_table=foundation.jobs_table,
        uploads_bucket=foundation.uploads_bucket,
        paint_bucket=foundation.paint_bucket,
        static_bucket=foundation.static_bucket,
        paint_queue=foundation.paint_queue,
        guide_creation_queue=foundation.guide_creation_queue,
        result_queue=foundation.result_queue,
        web_socket_stage=websocket_api.stage,
        log_group=foundation.log_group,
        log_level=config.log_level,
        env=env,
    )
    pipeline.add_stack_dependency(foundation)
    pipeline.add_stack_dependency(websocket_api)
    frontend = FrontendStack(
        app,
        f"{name_prefix}-frontend",
        frontend_bucket=foundation.frontend_bucket,
        distribution=foundation.distribution,
        frontend_dist_path=str(frontend_dist_path),
        env=env,
    )
    frontend.add_stack_dependency(foundation)
    if os.environ.get(CDK_NAG_VARIABLE) == "1":
        _add_cdk_nag(app)
    monitoring = MonitoringStack(
        app,
        f"{name_prefix}-monitoring",
        name_prefix=name_prefix,
        paint_queue=foundation.paint_queue,
        log_group=foundation.log_group,
        dead_letter_queues={
            "paint": foundation.paint_queue.dead_letter_queue.queue,
            "guide_creation": (
                foundation.guide_creation_queue.dead_letter_queue.queue
            ),
            "result": foundation.result_queue.dead_letter_queue.queue,
        },
        lambda_functions={
            "paint": pipeline.paint.function,
            "bedrock": pipeline.bedrock.function,
            "result": pipeline.result.function,
        },
        env=env,
    )
    monitoring.add_stack_dependency(foundation)
    monitoring.add_stack_dependency(pipeline)
    return app


def _add_cdk_nag(app: cdk.App) -> None:
    """Register the AwsSolutions validation plugin for the app's stacks.

    Import locally so ordinary synth and deploy use runtime dependencies.
    """
    from cdk_nag import AwsSolutionsChecks

    cdk.Validations.of(app).add_plugins(AwsSolutionsChecks(app, verbose=True))


if __name__ == "__main__":
    build_app().synth()
