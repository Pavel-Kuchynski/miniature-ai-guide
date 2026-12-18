"""Logger adapter that carries service and jobId context."""

import logging
from typing import Any


class StructuredLoggerAdapter(logging.LoggerAdapter):
    """Inject the adapter's context (service, jobId) into every record.

    A per-call ``extra`` overrides the adapter's value for the same key.
    """

    def process(
        self, msg: str, kwargs: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Merge the adapter's context into the record's extra fields.

        Args:
            msg: The log message.
            kwargs: Keyword arguments passed to the logger. A per-call
                ``extra`` mapping wins over the adapter's values.

        Returns:
            Tuple of (msg, kwargs) where ``kwargs["extra"]`` holds the
            merged fields.
        """
        kwargs["extra"] = {**(self.extra or {}), **kwargs.get("extra", {})}
        return msg, kwargs
