"""CDK app entry point, run by the `app` command in cdk.json."""

from typing import Any

import aws_cdk as cdk

from api_stack import ApiStack
from foundation_stack import FoundationStack
from stage_config import load_stage_config
from websocket_api_stack import WebSocketApiStack

__all__ = ["build_app"]


def build_app(context: dict[str, Any] | None = None) -> cdk.App:
    """Create the CDK app with the stacks of the configured stage.

    The stage is read from the CDK context (cdk.json or `-c stage=`).
    `context` is only for tests; the CDK CLI supplies it otherwise.
    """
    app = cdk.App(context=context)
    config = load_stage_config(app.node.try_get_context("stage"))
    name_prefix = f"miniature-ai-{config.stage}"
    env = cdk.Environment(account=config.account, region=config.region)
    foundation = FoundationStack(
        app,
        f"{name_prefix}-foundation",
        name_prefix=name_prefix,
        frontend_origin=config.frontend_origin,
        env=env,
    )
    api = ApiStack(
        app,
        f"{name_prefix}-api",
        name_prefix=name_prefix,
        stage_name=config.stage,
        frontend_origin=config.frontend_origin,
        cognito_user_pool_id=config.cognito_user_pool_id,
        cognito_client_id=config.cognito_client_id,
        jobs_table=foundation.jobs_table,
        uploads_bucket=foundation.uploads_bucket,
        paint_queue=foundation.paint_queue,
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
        env=env,
    )
    websocket_api.add_stack_dependency(foundation)
    return app


if __name__ == "__main__":
    build_app().synth()
