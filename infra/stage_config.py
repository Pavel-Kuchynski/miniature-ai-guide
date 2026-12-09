"""Stage configuration for the CDK app."""

import os
from dataclasses import dataclass
from urllib.parse import urlsplit

__all__ = ["ALLOWED_STAGES", "StageConfig", "load_stage_config"]

ALLOWED_STAGES = ("dev",)
ALLOWED_ORIGIN_SCHEMES = ("http", "https")


@dataclass(frozen=True)
class StageConfig:
    """Deployment target and settings of one stage.

    The frontend_origin is the CloudFront origin (scheme and host) that
    the browser app is served from, used for the bucket CORS rules.
    """

    stage: str
    account: str
    region: str
    frontend_origin: str


def _read_required_variable(name: str) -> str:
    """Return the environment variable or raise an error naming it."""
    try:
        return os.environ[name]
    except KeyError as err:
        raise RuntimeError(
            f"Required environment variable {name} is not set"
        ) from err


def _is_bare_origin(value: str) -> bool:
    """Tell whether the value is only an http(s) scheme and a host."""
    try:
        parts = urlsplit(value)
        host = parts.hostname
    except ValueError:
        return False
    return (
        parts.scheme in ALLOWED_ORIGIN_SCHEMES
        and bool(host)
        and value == f"{parts.scheme}://{parts.netloc}"
    )


def _read_frontend_origin() -> str:
    """Return FRONTEND_ORIGIN or raise if it is not a bare origin."""
    origin = _read_required_variable("FRONTEND_ORIGIN")
    if not _is_bare_origin(origin):
        raise RuntimeError(
            "Environment variable FRONTEND_ORIGIN must be a bare origin "
            "(http or https scheme and host, no path, trailing slash, "
            f"query or spaces), got {origin!r}"
        )
    return origin


def load_stage_config(stage: str | None) -> StageConfig:
    """Build the config for a stage from the process environment.

    The stage comes from the CDK context. The account, region and
    frontend origin are read from AWS_ACCOUNT_ID, AWS_REGION and
    FRONTEND_ORIGIN at call time.

    Raises:
        ValueError: The stage is not one of ALLOWED_STAGES.
        RuntimeError: AWS_ACCOUNT_ID, AWS_REGION or FRONTEND_ORIGIN is
            not set, or FRONTEND_ORIGIN is not a bare origin (an http
            or https scheme and a host, nothing else).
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
        frontend_origin=_read_frontend_origin(),
    )
