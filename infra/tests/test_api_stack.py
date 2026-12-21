import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import aws_cdk as cdk
import pytest
from aws_cdk.assertions import Template

from api_stack import ApiStack
from foundation_stack import FoundationStack

# An empty list skips bundling in every stack, so no test runs pip.
NO_BUNDLING_CONTEXT = {"aws:cdk:bundling-stacks": []}
FAKE_ACCOUNT = "123456789012"
FAKE_REGION = "eu-west-1"
NAME_PREFIX = "miniature-ai-dev"
STAGE_NAME = "dev"
FRONTEND_ORIGIN = "https://example.cloudfront.net"
DISTRIBUTION_ORIGIN = "https://d1234example.cloudfront.net"
LOCAL_ORIGIN = "http://localhost:5173"
USER_POOL_ID = "eu-west-1_Placeholder"
CLIENT_ID = "placeholderclientid"
ISSUER = f"https://cognito-idp.eu-west-1.amazonaws.com/{USER_POOL_ID}"

BACKEND_DIR = Path(__file__).resolve().parents[2] / "backend"

ROUTE_KEYS = [
    "POST /upload-urls",
    "PUT /jobs",
    "POST /jobs/{jobId}/instruction",
]
# The route key and the backend folder of each function.
ROUTE_OF_FUNCTION = {
    "lambda_upload": "POST /upload-urls",
    "upload-confirmation": "PUT /jobs",
    "start_job": "POST /jobs/{jobId}/instruction",
}
FUNCTION_NAMES = list(ROUTE_OF_FUNCTION)
LOG_ACTIONS = ["logs:CreateLogStream", "logs:PutLogEvents"]
UPLOADS_PREFIX_CONDITION = {"StringLike": {"s3:prefix": ["uploads/*"]}}


@dataclass(frozen=True)
class Deployed:
    """Both stacks of the test app and their synthesised templates."""

    foundation: FoundationStack
    api: ApiStack
    foundation_template: Template
    api_template: Template


@pytest.fixture(scope="module")
def deployed() -> Deployed:
    app = cdk.App(context=NO_BUNDLING_CONTEXT)
    env = cdk.Environment(account=FAKE_ACCOUNT, region=FAKE_REGION)
    foundation = FoundationStack(
        app,
        "test-foundation",
        name_prefix=NAME_PREFIX,
        env=env,
    )
    api = ApiStack(
        app,
        "test-api",
        name_prefix=NAME_PREFIX,
        stage_name=STAGE_NAME,
        distribution_origin=DISTRIBUTION_ORIGIN,
        cognito_user_pool_id=USER_POOL_ID,
        cognito_client_id=CLIENT_ID,
        jobs_table=foundation.jobs_table,
        uploads_bucket=foundation.uploads_bucket,
        paint_queue=foundation.paint_queue,
        log_group=foundation.log_group,
        log_level="INFO",
        env=env,
    )
    return Deployed(
        foundation=foundation,
        api=api,
        foundation_template=Template.from_stack(foundation),
        api_template=Template.from_stack(api),
    )


@pytest.fixture(scope="module")
def api_template(deployed: Deployed) -> Template:
    return deployed.api_template


def _as_list(value: Any) -> list[Any]:
    """CloudFormation renders a single action or resource as a scalar."""
    return value if isinstance(value, list) else [value]


def _only(template: Template, resource_type: str) -> tuple[str, Any]:
    found = template.find_resources(resource_type)
    assert len(found) == 1
    return next(iter(found.items()))


def _function_resource(deployed: Deployed, name: str) -> Any:
    """The CDK function construct of the backend module `name`."""
    attribute = name.replace("-", "_")
    return getattr(deployed.api, attribute)


def _function_id(deployed: Deployed, name: str) -> str:
    function = _function_resource(deployed, name).function
    return deployed.api.get_logical_id(function.node.default_child)


def _foundation_id(deployed: Deployed, construct: Any) -> str:
    return deployed.foundation.get_logical_id(construct.node.default_child)


def _import_of(deployed: Deployed, value: Any) -> dict[str, Any]:
    """The API stack's import of a foundation value (cross-stack export)."""
    outputs = deployed.foundation_template.to_json()["Outputs"]
    names = [
        output["Export"]["Name"]
        for output in outputs.values()
        if "Export" in output and output["Value"] == value
    ]
    assert len(names) == 1
    return {"Fn::ImportValue": names[0]}


def _table_name(deployed: Deployed) -> dict[str, Any]:
    table_id = _foundation_id(deployed, deployed.foundation.jobs_table)
    return _import_of(deployed, {"Ref": table_id})


def _table_arn(deployed: Deployed) -> dict[str, Any]:
    table_id = _foundation_id(deployed, deployed.foundation.jobs_table)
    return _import_of(deployed, {"Fn::GetAtt": [table_id, "Arn"]})


def _uploads_bucket_name(deployed: Deployed) -> dict[str, Any]:
    bucket_id = _foundation_id(deployed, deployed.foundation.uploads_bucket)
    return _import_of(deployed, {"Ref": bucket_id})


def _uploads_bucket_arn(deployed: Deployed) -> dict[str, Any]:
    bucket_id = _foundation_id(deployed, deployed.foundation.uploads_bucket)
    return _import_of(deployed, {"Fn::GetAtt": [bucket_id, "Arn"]})


def _paint_queue_url(deployed: Deployed) -> dict[str, Any]:
    queue_id = _foundation_id(deployed, deployed.foundation.paint_queue)
    return _import_of(deployed, {"Ref": queue_id})


def _paint_queue_arn(deployed: Deployed) -> dict[str, Any]:
    queue_id = _foundation_id(deployed, deployed.foundation.paint_queue)
    return _import_of(deployed, {"Fn::GetAtt": [queue_id, "Arn"]})


def _log_group_name(deployed: Deployed) -> dict[str, Any]:
    group_id = _foundation_id(deployed, deployed.foundation.log_group)
    return _import_of(deployed, {"Ref": group_id})


def _log_group_arn(deployed: Deployed) -> dict[str, Any]:
    group_id = _foundation_id(deployed, deployed.foundation.log_group)
    return _import_of(deployed, {"Fn::GetAtt": [group_id, "Arn"]})


def _routes(template: Template) -> dict[str, Any]:
    """The route properties keyed by route key."""
    found = template.find_resources("AWS::ApiGatewayV2::Route")
    return {
        resource["Properties"]["RouteKey"]: resource["Properties"]
        for resource in found.values()
    }


def test_api_has_exactly_the_three_routes(api_template):
    routes = _routes(api_template)

    assert sorted(routes) == sorted(ROUTE_KEYS)


def test_every_route_uses_the_one_jwt_authorizer(api_template):
    authorizer_id, _ = _only(api_template, "AWS::ApiGatewayV2::Authorizer")

    routes = _routes(api_template)

    for route_key, properties in routes.items():
        assert properties["AuthorizationType"] == "JWT", route_key
        assert properties["AuthorizerId"] == {"Ref": authorizer_id}, route_key


def test_authorizer_trusts_the_configured_pool_and_client(api_template):
    _, authorizer = _only(api_template, "AWS::ApiGatewayV2::Authorizer")

    properties = authorizer["Properties"]

    assert properties["AuthorizerType"] == "JWT"
    assert properties["IdentitySource"] == ["$request.header.Authorization"]
    assert properties["JwtConfiguration"] == {
        "Audience": [CLIENT_ID],
        "Issuer": ISSUER,
    }


def test_authorizer_issuer_uses_the_region_of_the_pool_id():
    app = cdk.App(context=NO_BUNDLING_CONTEXT)
    foundation = FoundationStack(
        app,
        "test-foundation",
        name_prefix=NAME_PREFIX,
        env=cdk.Environment(account=FAKE_ACCOUNT, region=FAKE_REGION),
    )
    api = ApiStack(
        app,
        "test-api",
        name_prefix=NAME_PREFIX,
        stage_name=STAGE_NAME,
        distribution_origin=DISTRIBUTION_ORIGIN,
        cognito_user_pool_id="eu-central-1_Elsewhere",
        cognito_client_id=CLIENT_ID,
        jobs_table=foundation.jobs_table,
        uploads_bucket=foundation.uploads_bucket,
        paint_queue=foundation.paint_queue,
        log_group=foundation.log_group,
        log_level="INFO",
        env=cdk.Environment(account=FAKE_ACCOUNT, region=FAKE_REGION),
    )

    template = Template.from_stack(api)

    _, authorizer = _only(template, "AWS::ApiGatewayV2::Authorizer")
    assert authorizer["Properties"]["JwtConfiguration"]["Issuer"] == (
        "https://cognito-idp.eu-central-1.amazonaws.com/eu-central-1_Elsewhere"
    )


def test_integrations_are_lambda_proxy_with_payload_format_2(api_template):
    found = api_template.find_resources("AWS::ApiGatewayV2::Integration")

    assert len(found) == 3
    for integration in found.values():
        properties = integration["Properties"]
        assert properties["IntegrationType"] == "AWS_PROXY"
        assert properties["PayloadFormatVersion"] == "2.0"


@pytest.mark.parametrize("name", FUNCTION_NAMES)
def test_route_invokes_the_function_of_its_module(
    deployed, api_template, name
):
    routes = _routes(api_template)
    target = routes[ROUTE_OF_FUNCTION[name]]["Target"]
    integration_id = target["Fn::Join"][1][1]["Ref"]

    integration = api_template.to_json()["Resources"][integration_id]

    assert target["Fn::Join"][1][0] == "integrations/"
    assert integration["Properties"]["IntegrationUri"] == {
        "Fn::GetAtt": [_function_id(deployed, name), "Arn"]
    }


def test_cors_allows_the_local_and_distribution_origins_and_the_api_headers(
    api_template,
):
    _, api = _only(api_template, "AWS::ApiGatewayV2::Api")

    cors = api["Properties"]["CorsConfiguration"]

    assert cors["AllowOrigins"] == [LOCAL_ORIGIN, DISTRIBUTION_ORIGIN]
    assert sorted(cors["AllowMethods"]) == ["OPTIONS", "POST", "PUT"]
    assert sorted(cors["AllowHeaders"]) == ["Authorization", "Content-Type"]
    assert cors["MaxAge"] == 3000
    assert "AllowCredentials" not in cors


def test_api_has_one_named_stage_and_no_default_stage(api_template):
    stages = api_template.find_resources("AWS::ApiGatewayV2::Stage")

    names = [s["Properties"]["StageName"] for s in stages.values()]

    assert names == [STAGE_NAME]


ACCESS_LOG_FORMAT = {
    "requestId": "$context.requestId",
    "ip": "$context.identity.sourceIp",
    "requestTime": "$context.requestTime",
    "routeKey": "$context.routeKey",
    "status": "$context.status",
    "errorMessage": "$context.error.message",
}


def _assert_access_logs_go_to_a_30_day_log_group(template, stage):
    """Check the stage logs JSON access logs to a 30-day log group."""
    settings = stage["Properties"]["AccessLogSettings"]
    log_group_id = settings["DestinationArn"]["Fn::GetAtt"][0]
    log_group = template.to_json()["Resources"][log_group_id]
    assert log_group["Type"] == "AWS::Logs::LogGroup"
    assert log_group["Properties"]["RetentionInDays"] == 30
    assert json.loads(settings["Format"]) == ACCESS_LOG_FORMAT


def test_api_stage_writes_access_logs_to_a_30_day_log_group(api_template):
    _, stage = next(
        iter(api_template.find_resources("AWS::ApiGatewayV2::Stage").items())
    )

    _assert_access_logs_go_to_a_30_day_log_group(api_template, stage)


def test_api_has_no_default_route(api_template):
    route_keys = list(_routes(api_template))

    assert "$default" not in route_keys


def test_api_url_output_ends_with_the_stage_path(api_template):
    outputs = api_template.to_json()["Outputs"]

    value = outputs["ApiUrl"]["Value"]

    parts = value["Fn::Join"][1]
    assert parts[0] == "https://"
    assert parts[2] == f".execute-api.{FAKE_REGION}."
    assert parts[3] == {"Ref": "AWS::URLSuffix"}
    assert parts[-1] == f"/{STAGE_NAME}"


def _expected_environment(deployed: Deployed) -> dict[str, dict[str, Any]]:
    bucket_name = _uploads_bucket_name(deployed)
    table_name = _table_name(deployed)
    expected = {
        "lambda_upload": {"UPLOAD_BUCKET_NAME": bucket_name},
        "upload-confirmation": {
            "UPLOAD_BUCKET_NAME": bucket_name,
            "JOBS_TABLE_NAME": table_name,
        },
        "start_job": {
            "UPLOAD_BUCKET_NAME": bucket_name,
            "JOBS_TABLE_NAME": table_name,
            "PAINT_QUEUE_URL": _paint_queue_url(deployed),
        },
    }
    return {
        name: {**variables, "LOG_LEVEL": "INFO"}
        for name, variables in expected.items()
    }


def _function_variables(
    deployed: Deployed, api_template: Template, name: str
) -> dict[str, Any]:
    resources = api_template.to_json()["Resources"]
    function = resources[_function_id(deployed, name)]
    return function["Properties"]["Environment"]["Variables"]


@pytest.mark.parametrize("name", FUNCTION_NAMES)
def test_function_environment_comes_from_the_foundation_resources(
    deployed, api_template, name
):
    variables = _function_variables(deployed, api_template, name)

    assert variables == _expected_environment(deployed)[name]


def _handler_environment_names(name: str) -> tuple[set[str], set[str]]:
    """The (required, optional) variable names a handler reads."""
    source = (BACKEND_DIR / name / "handler.py").read_text(encoding="utf-8")
    required: set[str] = set()
    optional: set[str] = set()
    for match in re.finditer(r'os\.environ\[\s*"(\w+)"\s*\]', source):
        required.add(match.group(1))
    for match in re.finditer(r'os\.getenv\(\s*"(\w+)"\s*(,)?', source):
        (optional if match.group(2) else required).add(match.group(1))
    return required, optional


@pytest.mark.parametrize("name", FUNCTION_NAMES)
def test_function_environment_holds_the_variables_its_handler_needs(
    deployed, api_template, name
):
    required, optional = _handler_environment_names(name)

    variables = _function_variables(deployed, api_template, name)

    assert required
    # PythonLambda sets LOG_LEVEL for the shared logging package, so
    # the handlers' own settings do not list it.
    assert required <= set(variables)
    assert set(variables) - {"LOG_LEVEL"} <= required | optional


def _normalize(statement: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(statement)
    normalized["Action"] = sorted(_as_list(statement["Action"]))
    normalized["Resource"] = _as_list(statement["Resource"])
    return normalized


def _sorted_statements(statements: list[dict[str, Any]]) -> list[Any]:
    normalized = [_normalize(statement) for statement in statements]
    return sorted(normalized, key=lambda s: json.dumps(s, sort_keys=True))


def _allow(
    actions: list[str],
    resource: Any,
    condition: dict[str, Any] | None = None,
) -> dict[str, Any]:
    statement: dict[str, Any] = {
        "Effect": "Allow",
        "Action": actions,
        "Resource": [resource],
    }
    if condition is not None:
        statement["Condition"] = condition
    return statement


def _expected_statements(
    deployed: Deployed, name: str
) -> list[dict[str, Any]]:
    logs_statement = _allow(LOG_ACTIONS, _log_group_arn(deployed))
    bucket_arn = _uploads_bucket_arn(deployed)
    list_uploads = _allow(
        ["s3:ListBucket"], bucket_arn, UPLOADS_PREFIX_CONDITION
    )
    table_arn = _table_arn(deployed)
    expected = {
        "lambda_upload": [
            _allow(
                ["s3:PutObject"],
                {"Fn::Join": ["", [bucket_arn, "/uploads/*"]]},
            ),
        ],
        "upload-confirmation": [
            list_uploads,
            _allow(["dynamodb:PutItem", "dynamodb:GetItem"], table_arn),
        ],
        "start_job": [
            list_uploads,
            _allow(["dynamodb:GetItem", "dynamodb:UpdateItem"], table_arn),
            _allow(["sqs:SendMessage"], _paint_queue_arn(deployed)),
        ],
    }
    return [logs_statement, *expected[name]]


def _role_resource(deployed: Deployed, name: str) -> tuple[str, Any]:
    role = _function_resource(deployed, name).role
    role_id = deployed.api.get_logical_id(role.node.default_child)
    return role_id, deployed.api_template.to_json()["Resources"][role_id]


def _inline_statements(
    api_template: Template, role_id: str
) -> list[dict[str, Any]]:
    policies = api_template.find_resources(
        "AWS::IAM::Policy",
        {"Properties": {"Roles": [{"Ref": role_id}]}},
    )
    assert len(policies) == 1
    policy = next(iter(policies.values()))
    return policy["Properties"]["PolicyDocument"]["Statement"]


@pytest.mark.parametrize("name", FUNCTION_NAMES)
def test_role_statements_are_exactly_what_the_handler_needs(
    deployed, api_template, name
):
    role_id, _ = _role_resource(deployed, name)

    statements = _inline_statements(api_template, role_id)

    assert _sorted_statements(statements) == _sorted_statements(
        _expected_statements(deployed, name)
    )


@pytest.mark.parametrize("name", FUNCTION_NAMES)
def test_role_has_no_managed_policy(deployed, name):
    _, role = _role_resource(deployed, name)

    assert "ManagedPolicyArns" not in role["Properties"]


def test_stack_has_only_the_three_function_roles_and_inline_policies(
    api_template,
):
    roles = api_template.find_resources("AWS::IAM::Role")
    policies = api_template.find_resources("AWS::IAM::Policy")
    managed = api_template.find_resources("AWS::IAM::ManagedPolicy")

    assert len(roles) == 3
    assert len(policies) == 3
    assert managed == {}


def test_stack_creates_no_log_group_for_its_functions(api_template):
    # Only the access-log group of the stage remains.
    groups = api_template.find_resources("AWS::Logs::LogGroup")

    assert len(groups) == 1


@pytest.mark.parametrize("name", FUNCTION_NAMES)
def test_function_writes_to_the_shared_log_group(deployed, name):
    resources = deployed.api_template.to_json()["Resources"]
    function = resources[_function_id(deployed, name)]

    logging_config = function["Properties"]["LoggingConfig"]

    assert logging_config["LogGroup"] == _log_group_name(deployed)


@pytest.mark.parametrize("name", FUNCTION_NAMES)
def test_function_gets_the_log_level(deployed, name):
    resources = deployed.api_template.to_json()["Resources"]
    function = resources[_function_id(deployed, name)]

    variables = function["Properties"]["Environment"]["Variables"]

    assert variables["LOG_LEVEL"] == "INFO"


def test_stack_has_exactly_the_three_functions(api_template):
    functions = api_template.find_resources("AWS::Lambda::Function")

    assert len(functions) == 3
