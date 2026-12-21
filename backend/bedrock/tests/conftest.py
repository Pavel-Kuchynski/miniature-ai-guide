"""Pytest configuration for bedrock tests.

Sets up sys.path to allow importing handler module from the parent directory
and the shared `miniature_logging` package from `backend/_shared`.
Also sets a default AWS region for boto3 clients used in moto-mocked tests.
"""

import logging
import os
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SHARED_ROOT = PROJECT_ROOT.parent / "_shared"
for path in (PROJECT_ROOT, SHARED_ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")


class _ListHandler(logging.Handler):
    """Collect every record it receives."""

    def __init__(self) -> None:
        super().__init__()
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


@pytest.fixture
def log_records() -> Iterator[list[logging.LogRecord]]:
    """Capture records of the `bedrock` logger.

    `caplog` cannot see them: the shared logger has `propagate=False`.
    """
    logger = logging.getLogger("bedrock")
    handler = _ListHandler()
    logger.addHandler(handler)
    yield handler.records
    logger.removeHandler(handler)
