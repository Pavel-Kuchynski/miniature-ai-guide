import pytest

from stage_config import StageConfig, load_stage_config

FAKE_ACCOUNT = "123456789012"
FAKE_REGION = "eu-west-1"


@pytest.fixture(autouse=True)
def fake_environment(monkeypatch):
    monkeypatch.setenv("AWS_ACCOUNT_ID", FAKE_ACCOUNT)
    monkeypatch.setenv("AWS_REGION", FAKE_REGION)


def test_load_stage_config_returns_config_when_stage_is_dev():
    config = load_stage_config("dev")

    assert config == StageConfig(
        stage="dev", account=FAKE_ACCOUNT, region=FAKE_REGION
    )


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
