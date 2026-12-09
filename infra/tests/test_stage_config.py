import pytest

from stage_config import StageConfig, load_stage_config

FAKE_ACCOUNT = "123456789012"
FAKE_REGION = "eu-west-1"
FAKE_FRONTEND_ORIGIN = "https://example.cloudfront.net"


@pytest.fixture(autouse=True)
def fake_environment(monkeypatch):
    monkeypatch.setenv("AWS_ACCOUNT_ID", FAKE_ACCOUNT)
    monkeypatch.setenv("AWS_REGION", FAKE_REGION)
    monkeypatch.setenv("FRONTEND_ORIGIN", FAKE_FRONTEND_ORIGIN)


def test_load_stage_config_returns_config_when_stage_is_dev():
    config = load_stage_config("dev")

    assert config == StageConfig(
        stage="dev",
        account=FAKE_ACCOUNT,
        region=FAKE_REGION,
        frontend_origin=FAKE_FRONTEND_ORIGIN,
    )


def test_load_stage_config_reads_frontend_origin_from_environment(
    monkeypatch,
):
    monkeypatch.setenv("FRONTEND_ORIGIN", "https://other.cloudfront.net")

    config = load_stage_config("dev")

    assert config.frontend_origin == "https://other.cloudfront.net"


def test_load_stage_config_raises_when_frontend_origin_is_missing(
    monkeypatch,
):
    monkeypatch.delenv("FRONTEND_ORIGIN")

    with pytest.raises(RuntimeError, match="FRONTEND_ORIGIN"):
        load_stage_config("dev")


@pytest.mark.parametrize(
    "origin",
    [
        "",
        "   ",
        "example.cloudfront.net",
        "ftp://example.cloudfront.net",
        "https://example.cloudfront.net/",
        "https://example.cloudfront.net/app",
        "https://example.cloudfront.net?x=1",
        " https://example.cloudfront.net",
    ],
)
def test_load_stage_config_rejects_frontend_origin_that_is_not_a_bare_origin(
    monkeypatch, origin
):
    monkeypatch.setenv("FRONTEND_ORIGIN", origin)

    with pytest.raises(RuntimeError, match="FRONTEND_ORIGIN"):
        load_stage_config("dev")


@pytest.mark.parametrize(
    "origin",
    ["https://example.cloudfront.net", "http://localhost:5173"],
)
def test_load_stage_config_accepts_http_and_https_origins(
    monkeypatch, origin
):
    monkeypatch.setenv("FRONTEND_ORIGIN", origin)

    config = load_stage_config("dev")

    assert config.frontend_origin == origin


@pytest.mark.parametrize("variable", ["AWS_ACCOUNT_ID", "AWS_REGION"])
def test_load_stage_config_raises_naming_variable_when_it_is_missing(
    monkeypatch, variable
):
    monkeypatch.delenv(variable)

    with pytest.raises(RuntimeError, match=variable):
        load_stage_config("dev")


@pytest.mark.parametrize("stage", ["prod", "", "DEV"])
def test_load_stage_config_raises_naming_allowed_stages_when_stage_unknown(
    stage,
):
    with pytest.raises(ValueError, match="dev"):
        load_stage_config(stage)


def test_load_stage_config_raises_when_stage_is_none():
    with pytest.raises(ValueError, match="dev"):
        load_stage_config(None)
