"""Shared JSON logging for the Lambda handlers."""

from miniature_logging.configure import ALLOWED_SERVICES, configure_logger
from miniature_logging.json_formatter import UNKNOWN, JSONFormatter
from miniature_logging.structured_logger_adapter import (
    StructuredLoggerAdapter,
)

__all__ = [
    "ALLOWED_SERVICES",
    "UNKNOWN",
    "JSONFormatter",
    "StructuredLoggerAdapter",
    "configure_logger",
]
