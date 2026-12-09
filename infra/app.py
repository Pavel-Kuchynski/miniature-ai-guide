"""CDK app entry point, run by the `app` command in cdk.json."""

from typing import Any

import aws_cdk as cdk

from foundation_stack import FoundationStack
from stage_config import load_stage_config

__all__ = ["build_app"]


def build_app(context: dict[str, Any] | None = None) -> cdk.App:
    """Create the CDK app with the stack of the configured stage.

    The stage is read from the CDK context (cdk.json or `-c stage=`).
    `context` is only for tests; the CDK CLI supplies it otherwise.
    """
    app = cdk.App(context=context)
    config = load_stage_config(app.node.try_get_context("stage"))
    FoundationStack(
        app,
        f"miniature-ai-{config.stage}-foundation",
        name_prefix=f"miniature-ai-{config.stage}",
        frontend_origin=config.frontend_origin,
        env=cdk.Environment(account=config.account, region=config.region),
    )
    return app


if __name__ == "__main__":
    build_app().synth()
