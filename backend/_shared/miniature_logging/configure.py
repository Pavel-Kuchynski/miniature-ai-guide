"""Logger setup shared by the Lambda handlers."""

import logging
import os

from miniature_logging.json_formatter import UNKNOWN, JSONFormatter
from miniature_logging.structured_logger_adapter import (
    StructuredLoggerAdapter,
)

ALLOWED_SERVICES = (
    "upload",
    "upload_confirmation",
    "start_job",
    "open_connection",
    "close_connection",
    "paint",
    "bedrock",
    "result",
)
DEFAULT_LOG_LEVEL = logging.INFO


def _resolve_service(service: str | None) -> str:
    """Pick the service name: argument, Lambda function name, "unknown"."""
    if service is not None and service.strip():
        return service
    function_name = os.environ.get("AWS_LAMBDA_FUNCTION_NAME", "")
    if function_name.strip():
        return function_name
    return UNKNOWN


def _resolve_log_level() -> int:
    """Read LOG_LEVEL at call time; fall back to INFO when invalid.

    NOTSET (0) counts as invalid: with propagate off the logger would
    take the root level (WARNING) and drop INFO records.
    """
    name = os.environ.get("LOG_LEVEL", "").strip().upper()
    level = logging.getLevelName(name)
    if isinstance(level, int) and level > 0:
        return level
    return DEFAULT_LOG_LEVEL


def configure_logger(service: str | None = None) -> StructuredLoggerAdapter:
    """Configure the JSON logger of a service and return its adapter.

    Safe to call repeatedly: the logger gets one JSON stream handler,
    and handlers added by others are left in place. Records do not
    propagate to the root logger, so the Lambda runtime does not print
    them twice.

    Args:
        service: Service name. Any value is accepted. A missing or
            blank value falls back to ``AWS_LAMBDA_FUNCTION_NAME``, then
            to ``"unknown"``.

    Returns:
        An adapter that adds ``service`` to every record. Pass ``jobId``
        through ``extra`` or a new adapter.
    """
    service_name = _resolve_service(service)
    logger = logging.getLogger(service_name)
    logger.setLevel(_resolve_log_level())
    logger.propagate = False
    has_own_handler = any(
        isinstance(handler.formatter, JSONFormatter)
        for handler in logger.handlers
    )
    if not has_own_handler:
        handler = logging.StreamHandler()
        handler.setFormatter(JSONFormatter())
        logger.addHandler(handler)
    return StructuredLoggerAdapter(logger, {"service": service_name})
