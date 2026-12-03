"""Stage configuration for the CDK app."""

import os
from dataclasses import dataclass

__all__ = ["ALLOWED_STAGES", "StageConfig", "load_stage_config"]

ALLOWED_STAGES = ("dev",)


@dataclass(frozen=True)
class StageConfig:
    """Deployment target of one stage."""

    stage: str
    account: str
    region: str


def _read_required_variable(name: str) -> str:
    """Return the environment variable or raise an error naming it."""
    try:
        return os.environ[name]
    except KeyError as err:
        raise RuntimeError(
            f"Required environment variable {name} is not set"
        ) from err


def load_stage_config(stage: str | None) -> StageConfig:
    """Build the config for a stage from the process environment.

    The stage comes from the CDK context. The account and region are
    read from AWS_ACCOUNT_ID and AWS_REGION at call time.

    Raises:
        ValueError: The stage is not one of ALLOWED_STAGES.
        RuntimeError: AWS_ACCOUNT_ID or AWS_REGION is not set.
    """
    if stage not in ALLOWED_STAGES:
        raise ValueError(
            f"Unknown stage {stage!r}; allowed stages: "
            f"{', '.join(ALLOWED_STAGES)}. Pass it with -c stage=<name>."
        )
    return StageConfig(
        stage=stage,
        account=_read_required_variable("AWS_ACCOUNT_ID"),
        region=_read_required_variable("AWS_REGION"),
    )
