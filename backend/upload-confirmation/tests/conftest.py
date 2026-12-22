"""Pytest configuration for upload-confirmation tests.

Puts the module root on sys.path and `backend/_shared` after it (that folder
holds a package named `tests` that must not shadow this module's own tests).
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
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
if str(SHARED_ROOT) not in sys.path:
    sys.path.append(str(SHARED_ROOT))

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
    """Capture records of the `upload_confirmation` logger.

    `caplog` cannot see them: the shared logger has `propagate=False`.
    """
    logger = logging.getLogger("upload_confirmation")
    handler = _ListHandler()
    logger.addHandler(handler)
    yield handler.records
    logger.removeHandler(handler)
