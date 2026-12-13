import pytest

from app import build_app

FAKE_ACCOUNT = "123456789012"
FAKE_REGION = "eu-west-1"
# The empty list skips bundling, so no test runs pip.
DEV_CONTEXT = {"stage": "dev", "aws:cdk:bundling-stacks": []}


@pytest.fixture(autouse=True)
def fake_environment(monkeypatch):
    monkeypatch.setenv("AWS_ACCOUNT_ID", FAKE_ACCOUNT)
    monkeypatch.setenv("AWS_REGION", FAKE_REGION)
    monkeypatch.setenv("FRONTEND_ORIGIN", "https://example.cloudfront.net")
    monkeypatch.setenv("COGNITO_USER_POOL_ID", "eu-west-1_Placeholder")
    monkeypatch.setenv("COGNITO_CLIENT_ID", "placeholderclientid")
    monkeypatch.setenv("OPENAI_SECRET_NAME", "placeholder-secret-name")


def test_build_app_creates_foundation_and_api_stacks_when_stage_is_dev():
    app = build_app(DEV_CONTEXT)

    stacks = app.synth().stacks

    assert [stack.stack_name for stack in stacks] == [
        "miniature-ai-dev-foundation",
        "miniature-ai-dev-api",
        "miniature-ai-dev-websocket-api",
        "miniature-ai-dev-pipeline",
    ]
    for stack in stacks:
        assert stack.environment.account == FAKE_ACCOUNT
        assert stack.environment.region == FAKE_REGION


def test_build_app_makes_the_api_stack_depend_on_the_foundation_stack():
    app = build_app(DEV_CONTEXT)

    api_stack = app.synth().get_stack_by_name("miniature-ai-dev-api")

    dependency_ids = [d.id for d in api_stack.dependencies]
    assert "miniature-ai-dev-foundation" in dependency_ids


def test_build_app_makes_the_websocket_api_stack_depend_on_the_foundation_stack():
    app = build_app(DEV_CONTEXT)

    websocket_api_stack = app.synth().get_stack_by_name(
        "miniature-ai-dev-websocket-api"
    )

    dependency_ids = [d.id for d in websocket_api_stack.dependencies]
    assert "miniature-ai-dev-foundation" in dependency_ids


def test_build_app_makes_the_pipeline_stack_depend_on_the_foundation_and_websocket_stacks():
    app = build_app(DEV_CONTEXT)

    pipeline_stack = app.synth().get_stack_by_name(
        "miniature-ai-dev-pipeline"
    )

    dependency_ids = [d.id for d in pipeline_stack.dependencies]
    assert "miniature-ai-dev-foundation" in dependency_ids
    assert "miniature-ai-dev-websocket-api" in dependency_ids


def test_build_app_passes_the_cognito_ids_to_the_authorizer():
    app = build_app(DEV_CONTEXT)

    resources = (
        app.synth()
        .get_stack_by_name("miniature-ai-dev-api")
        .template["Resources"]
        .values()
    )

    configurations = [
        r["Properties"]["JwtConfiguration"]
        for r in resources
        if r["Type"] == "AWS::ApiGatewayV2::Authorizer"
    ]
    assert configurations == [
        {
            "Audience": ["placeholderclientid"],
            "Issuer": (
                "https://cognito-idp.eu-west-1.amazonaws.com/"
                "eu-west-1_Placeholder"
            ),
        }
    ]


def test_build_app_names_resources_from_stage_and_uses_frontend_origin():
    app = build_app(DEV_CONTEXT)

    resources = (
        app.synth()
        .get_stack_by_name("miniature-ai-dev-foundation")
        .template["Resources"]
        .values()
    )

    table_names = [
        r["Properties"]["TableName"]
        for r in resources
        if r["Type"] == "AWS::DynamoDB::Table"
    ]
    uploads_origins = [
        rule["AllowedOrigins"]
        for r in resources
        if r["Type"] == "AWS::S3::Bucket"
        and r["Properties"]["BucketName"] == "miniature-ai-dev-uploads"
        for rule in r["Properties"]["CorsConfiguration"]["CorsRules"]
    ]
    assert table_names == ["miniature-ai-dev-jobs"]
    assert uploads_origins == [
        ["https://example.cloudfront.net", "http://localhost:5173"]
    ]


def test_build_app_raises_when_stage_is_not_set():
    with pytest.raises(ValueError, match="dev"):
        build_app({})
