"""JSON log formatter shared by the Lambda handlers."""

import json
import logging
from datetime import UTC, datetime
from typing import Any

UNKNOWN = "unknown"


class JSONFormatter(logging.Formatter):
    """Format each log record as a single-line JSON object.

    Keys: timestamp (ISO-8601, UTC), level, service, jobId, message,
    and exception (formatted traceback, only when the record has
    exc_info).
    """

    def format(self, record: logging.LogRecord) -> str:
        """Format a log record as JSON.

        Args:
            record: The record to format. ``service`` and ``jobId`` are
                read from its extra attributes and default to
                ``"unknown"`` when absent.

        Returns:
            A JSON line. Values that are not JSON-serializable are
            rendered with ``str()``.
        """
        created = datetime.fromtimestamp(record.created, tz=UTC)
        log_object: dict[str, Any] = {
            "timestamp": created.isoformat(),
            "level": record.levelname,
            "service": record.__dict__.get("service", UNKNOWN),
            "jobId": record.__dict__.get("jobId", UNKNOWN),
            "message": record.getMessage(),
        }
        if record.exc_info:
            log_object["exception"] = self.formatException(record.exc_info)
        return json.dumps(log_object, default=str)
