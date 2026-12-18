"""Stage configuration for the CDK app."""

import os
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

__all__ = ["ALLOWED_STAGES", "StageConfig", "load_stage_config"]

ALLOWED_STAGES = ("dev",)
ALLOWED_ORIGIN_SCHEMES = ("http", "https")
# A Cognito user pool ID is the pool's region, "_", then letters and digits.
USER_POOL_ID_PATTERN = re.compile(r"[a-z]{2}(?:-[a-z]+)+-\d+_[A-Za-z0-9]+")
# A Cognito app client ID is letters and digits only.
CLIENT_ID_PATTERN = re.compile(r"[A-Za-z0-9]+")
# Strict upper case, the names the Python logging module uses.
ALLOWED_LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
DEFAULT_LOG_LEVEL = "INFO"


@dataclass(frozen=True)
class StageConfig:
    """Deployment target and settings of one stage.

    The frontend_origin is the CloudFront origin (scheme and host) that
    the browser app is served from, used for the bucket CORS rules.
    The Cognito user pool ID and app client ID identify the pool the
    API authorizer trusts; the pool ID starts with the pool's region.
    The openai_secret_name is the Secrets Manager name of the OpenAI API
    key secret (a name, never the key itself).
    The log_level is the level the Lambdas log at; it is one of
    ALLOWED_LOG_LEVELS and defaults to INFO.
    """

    stage: str
    account: str
    region: str
    frontend_origin: str
    cognito_user_pool_id: str
    cognito_client_id: str
    openai_secret_name: str
    log_level: str = DEFAULT_LOG_LEVEL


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


def _read_non_empty_variable(name: str) -> str:
    """Return the environment variable or raise if it is unset or blank."""
    value = _read_required_variable(name)
    if not value.strip():
        raise RuntimeError(f"Environment variable {name} must not be empty")
    return value


def _read_user_pool_id() -> str:
    """Return COGNITO_USER_POOL_ID or raise if it is not `<region>_<id>`."""
    pool_id = _read_non_empty_variable("COGNITO_USER_POOL_ID")
    if not USER_POOL_ID_PATTERN.fullmatch(pool_id):
        raise RuntimeError(
            "Environment variable COGNITO_USER_POOL_ID must have the form "
            "<region>_<id>, for example eu-west-1_AbCdEfGhI"
        )
    return pool_id


def _read_client_id() -> str:
    """Return COGNITO_CLIENT_ID or raise if it is not letters and digits."""
    client_id = _read_non_empty_variable("COGNITO_CLIENT_ID")
    if not CLIENT_ID_PATTERN.fullmatch(client_id):
        raise RuntimeError(
            "Environment variable COGNITO_CLIENT_ID must contain only "
            "letters and digits (no spaces, line breaks or hyphens)"
        )
    return client_id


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


def _read_log_level() -> str:
    """Return LOG_LEVEL, INFO if unset or blank, or raise if invalid."""
    level = os.environ.get("LOG_LEVEL", "")
    if not level.strip():
        return DEFAULT_LOG_LEVEL
    if level not in ALLOWED_LOG_LEVELS:
        raise RuntimeError(
            "Environment variable LOG_LEVEL must be one of "
            f"{', '.join(ALLOWED_LOG_LEVELS)} (upper case), "
            f"got {level!r}"
        )
    return level


def load_stage_config(stage: str | None) -> StageConfig:
    """Build the config for a stage from the process environment.

    The stage comes from the CDK context. The account, region and
    frontend origin, the Cognito IDs and the OpenAI secret name are read
    from AWS_ACCOUNT_ID, AWS_REGION, FRONTEND_ORIGIN,
    COGNITO_USER_POOL_ID, COGNITO_CLIENT_ID and OPENAI_SECRET_NAME at
    call time. The optional LOG_LEVEL is read too (INFO if unset or
    blank).

    Raises:
        ValueError: The stage is not one of ALLOWED_STAGES.
        RuntimeError: A variable above is not set, FRONTEND_ORIGIN is
            not a bare origin (an http or https scheme and a host,
            nothing else), COGNITO_CLIENT_ID is empty or not only
            letters and digits, or COGNITO_USER_POOL_ID is not in the
            `<region>_<id>` form, OPENAI_SECRET_NAME is empty, or
            LOG_LEVEL is set but not one of ALLOWED_LOG_LEVELS.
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
        cognito_user_pool_id=_read_user_pool_id(),
        cognito_client_id=_read_client_id(),
        openai_secret_name=_read_non_empty_variable("OPENAI_SECRET_NAME"),
        log_level=_read_log_level(),
    )
