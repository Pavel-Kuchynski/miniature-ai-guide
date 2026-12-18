import pytest

from stage_config import StageConfig, load_stage_config

FAKE_ACCOUNT = "123456789012"
FAKE_REGION = "eu-west-1"
FAKE_FRONTEND_ORIGIN = "https://example.cloudfront.net"
FAKE_USER_POOL_ID = "eu-west-1_Placeholder"
FAKE_CLIENT_ID = "placeholderclientid"
FAKE_SECRET_NAME = "placeholder-secret-name"


@pytest.fixture(autouse=True)
def fake_environment(monkeypatch):
    monkeypatch.setenv("AWS_ACCOUNT_ID", FAKE_ACCOUNT)
    monkeypatch.setenv("AWS_REGION", FAKE_REGION)
    monkeypatch.setenv("FRONTEND_ORIGIN", FAKE_FRONTEND_ORIGIN)
    monkeypatch.setenv("COGNITO_USER_POOL_ID", FAKE_USER_POOL_ID)
    monkeypatch.setenv("COGNITO_CLIENT_ID", FAKE_CLIENT_ID)
    monkeypatch.setenv("OPENAI_SECRET_NAME", FAKE_SECRET_NAME)


def test_load_stage_config_returns_config_when_stage_is_dev():
    config = load_stage_config("dev")

    assert config == StageConfig(
        stage="dev",
        account=FAKE_ACCOUNT,
        region=FAKE_REGION,
        frontend_origin=FAKE_FRONTEND_ORIGIN,
        cognito_user_pool_id=FAKE_USER_POOL_ID,
        cognito_client_id=FAKE_CLIENT_ID,
        openai_secret_name=FAKE_SECRET_NAME,
    )


def test_load_stage_config_reads_cognito_ids_from_environment(monkeypatch):
    monkeypatch.setenv("COGNITO_USER_POOL_ID", "us-east-1_OtherPool9")
    monkeypatch.setenv("COGNITO_CLIENT_ID", "otherclientid")

    config = load_stage_config("dev")

    assert config.cognito_user_pool_id == "us-east-1_OtherPool9"
    assert config.cognito_client_id == "otherclientid"


@pytest.mark.parametrize(
    "variable", ["COGNITO_USER_POOL_ID", "COGNITO_CLIENT_ID"]
)
def test_load_stage_config_raises_naming_cognito_variable_when_missing(
    monkeypatch, variable
):
    monkeypatch.delenv(variable)

    with pytest.raises(RuntimeError, match=variable):
        load_stage_config("dev")


@pytest.mark.parametrize(
    "variable", ["COGNITO_USER_POOL_ID", "COGNITO_CLIENT_ID"]
)
@pytest.mark.parametrize("value", ["", "   "])
def test_load_stage_config_raises_naming_cognito_variable_when_empty(
    monkeypatch, variable, value
):
    monkeypatch.setenv(variable, value)

    with pytest.raises(RuntimeError, match=variable):
        load_stage_config("dev")


@pytest.mark.parametrize(
    "pool_id",
    [
        "Placeholder",
        "eu-west-1Placeholder",
        "eu-west-1_",
        "_Placeholder",
        "europe_Placeholder",
        "eu-west-1_Place_holder",
        "eu-west-1_Place holder",
        " eu-west-1_Placeholder",
        "eu-west-1_Placeholder\n",
        "https://cognito-idp.eu-west-1.amazonaws.com/eu-west-1_Placeholder",
    ],
)
def test_load_stage_config_rejects_pool_id_not_in_region_id_form(
    monkeypatch, pool_id
):
    monkeypatch.setenv("COGNITO_USER_POOL_ID", pool_id)

    with pytest.raises(RuntimeError, match="COGNITO_USER_POOL_ID"):
        load_stage_config("dev")


@pytest.mark.parametrize(
    "client_id",
    [
        "placeholderclientid\n",
        "placeholder clientid",
        " placeholderclientid",
        "placeholder-clientid",
        "placeholder_clientid",
    ],
)
def test_load_stage_config_rejects_client_id_that_is_not_alphanumeric(
    monkeypatch, client_id
):
    monkeypatch.setenv("COGNITO_CLIENT_ID", client_id)

    with pytest.raises(RuntimeError, match="COGNITO_CLIENT_ID") as error:
        load_stage_config("dev")

    assert client_id.strip() not in str(error.value)


@pytest.mark.parametrize("client_id", ["abc123", "A1b2C3d4E5f6", "7"])
def test_load_stage_config_accepts_alphanumeric_client_id(
    monkeypatch, client_id
):
    monkeypatch.setenv("COGNITO_CLIENT_ID", client_id)

    config = load_stage_config("dev")

    assert config.cognito_client_id == client_id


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


def test_load_stage_config_reads_openai_secret_name_from_environment(
    monkeypatch,
):
    monkeypatch.setenv("OPENAI_SECRET_NAME", "other-secret-name")

    config = load_stage_config("dev")

    assert config.openai_secret_name == "other-secret-name"


def test_load_stage_config_raises_when_openai_secret_name_is_missing(
    monkeypatch,
):
    monkeypatch.delenv("OPENAI_SECRET_NAME")

    with pytest.raises(RuntimeError, match="OPENAI_SECRET_NAME"):
        load_stage_config("dev")


@pytest.mark.parametrize("value", ["", "   "])
def test_load_stage_config_raises_when_openai_secret_name_is_blank(
    monkeypatch, value
):
    monkeypatch.setenv("OPENAI_SECRET_NAME", value)

    with pytest.raises(RuntimeError, match="OPENAI_SECRET_NAME"):
        load_stage_config("dev")


def test_load_stage_config_defaults_log_level_to_info_when_unset(
    monkeypatch,
):
    monkeypatch.delenv("LOG_LEVEL", raising=False)

    config = load_stage_config("dev")

    assert config.log_level == "INFO"


@pytest.mark.parametrize("value", ["", "   ", "\t\n"])
def test_load_stage_config_defaults_log_level_to_info_when_blank(
    monkeypatch, value
):
    monkeypatch.setenv("LOG_LEVEL", value)

    config = load_stage_config("dev")

    assert config.log_level == "INFO"


@pytest.mark.parametrize(
    "level", ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
)
def test_load_stage_config_accepts_log_level(monkeypatch, level):
    monkeypatch.setenv("LOG_LEVEL", level)

    config = load_stage_config("dev")

    assert config.log_level == level


@pytest.mark.parametrize(
    "level", ["TRACE", "info", "Info", "WARN", " INFO", "INFO\n"]
)
def test_load_stage_config_rejects_invalid_log_level_naming_variable(
    monkeypatch, level
):
    monkeypatch.setenv("LOG_LEVEL", level)

    with pytest.raises(RuntimeError, match="LOG_LEVEL"):
        load_stage_config("dev")
