"""Tests for configure_logger and the public package API."""

import json
import logging

import pytest

import miniature_logging
from miniature_logging import (
    ALLOWED_SERVICES,
    UNKNOWN,
    JSONFormatter,
    StructuredLoggerAdapter,
    configure_logger,
)

TEST_LOGGER_NAMES = [*ALLOWED_SERVICES, "my-function", "custom", UNKNOWN]


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    monkeypatch.delenv("LOG_LEVEL", raising=False)
    monkeypatch.delenv("AWS_LAMBDA_FUNCTION_NAME", raising=False)


@pytest.fixture(autouse=True)
def reset_loggers():
    yield
    for name in TEST_LOGGER_NAMES:
        logger = logging.getLogger(name)
        logger.handlers.clear()
        logger.setLevel(logging.NOTSET)
        logger.propagate = True


class ListHandler(logging.Handler):
    def __init__(self):
        super().__init__()
        self.records = []

    def emit(self, record):
        self.records.append(record)


def _own_handlers(logger):
    return [
        handler
        for handler in logger.handlers
        if isinstance(handler.formatter, JSONFormatter)
    ]


def test_configure_logger_uses_argument_when_service_given():
    adapter = configure_logger("paint")

    assert isinstance(adapter, StructuredLoggerAdapter)
    assert adapter.logger.name == "paint"
    assert adapter.extra["service"] == "paint"


def test_configure_logger_uses_function_name_when_service_not_given(
    monkeypatch,
):
    monkeypatch.setenv("AWS_LAMBDA_FUNCTION_NAME", "my-function")

    adapter = configure_logger()

    assert adapter.extra["service"] == "my-function"
    assert adapter.logger.name == "my-function"


def test_configure_logger_returns_unknown_when_nothing_given():
    adapter = configure_logger()

    assert adapter.extra["service"] == "unknown"
    assert UNKNOWN == "unknown"


def test_configure_logger_accepts_service_outside_allowed_list():
    adapter = configure_logger("custom")

    assert adapter.extra["service"] == "custom"
    assert "custom" not in ALLOWED_SERVICES


@pytest.mark.parametrize("blank", ["", "   ", "\t\n"])
def test_configure_logger_falls_back_when_service_is_blank(
    monkeypatch, blank
):
    monkeypatch.setenv("AWS_LAMBDA_FUNCTION_NAME", "my-function")

    adapter = configure_logger(blank)

    assert adapter.extra["service"] == "my-function"


def test_configure_logger_returns_unknown_when_blank_and_no_env():
    adapter = configure_logger("  ")

    assert adapter.extra["service"] == "unknown"


def test_configure_logger_disables_propagation():
    adapter = configure_logger("paint")

    assert adapter.logger.propagate is False


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("DEBUG", logging.DEBUG),
        ("WARNING", logging.WARNING),
        ("debug", logging.DEBUG),
        ("warning", logging.WARNING),
        ("NOPE", logging.INFO),
        ("NOTSET", logging.INFO),
        ("", logging.INFO),
    ],
)
def test_configure_logger_applies_log_level_when_env_set(
    monkeypatch, value, expected
):
    monkeypatch.setenv("LOG_LEVEL", value)

    adapter = configure_logger("paint")

    assert adapter.logger.level == expected


def test_configure_logger_uses_info_when_log_level_unset():
    adapter = configure_logger("paint")

    assert adapter.logger.level == logging.INFO


def test_configure_logger_keeps_one_handler_when_called_twice():
    configure_logger("paint")
    adapter = configure_logger("paint")

    assert len(_own_handlers(adapter.logger)) == 1


def test_configure_logger_keeps_foreign_handler():
    logger = logging.getLogger("paint")
    foreign = ListHandler()
    logger.addHandler(foreign)

    adapter = configure_logger("paint")

    assert foreign in adapter.logger.handlers
    assert len(_own_handlers(adapter.logger)) == 1


def test_configure_logger_emits_one_json_line_per_record(capsys):
    configure_logger("paint")
    adapter = configure_logger("paint")

    adapter.info("hello")

    lines = capsys.readouterr().err.strip().splitlines()
    assert len(lines) == 1
    parsed = json.loads(lines[0])
    assert parsed["service"] == "paint"
    assert parsed["message"] == "hello"


def test_public_api_lists_exported_names():
    assert set(miniature_logging.__all__) == {
        "configure_logger",
        "JSONFormatter",
        "StructuredLoggerAdapter",
        "UNKNOWN",
        "ALLOWED_SERVICES",
    }
    assert len(ALLOWED_SERVICES) == 8
