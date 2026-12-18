import json
from dataclasses import dataclass
from typing import Any

import aws_cdk as cdk
import pytest
from aws_cdk.assertions import Template

from foundation_stack import FoundationStack
from websocket_api_stack import WebSocketApiStack

# An empty list skips bundling in every stack, so no test runs pip.
NO_BUNDLING_CONTEXT = {"aws:cdk:bundling-stacks": []}
FAKE_ACCOUNT = "123456789012"
FAKE_REGION = "eu-west-1"
NAME_PREFIX = "miniature-ai-dev"
STAGE_NAME = "dev"
FRONTEND_ORIGIN = "https://example.cloudfront.net"
USER_POOL_ID = "eu-west-1_Placeholder"
CLIENT_ID = "placeholderclientid"

# The route key and the backend folder of each function.
ROUTE_OF_FUNCTION = {
    "open_connection": "$connect",
    "close_connection": "$disconnect",
}
FUNCTION_NAMES = list(ROUTE_OF_FUNCTION)
LOG_ACTIONS = ["logs:CreateLogStream", "logs:PutLogEvents"]
CONNECTION_ID_INDEX_SUFFIX = "/index/connectionId-index"


@dataclass(frozen=True)
class Deployed:
    """Both stacks of the test app and their synthesised templates."""

    foundation: FoundationStack
    websocket_api: WebSocketApiStack
    foundation_template: Template
    websocket_api_template: Template


def _build(
    cognito_user_pool_id: str = USER_POOL_ID,
) -> Deployed:
    app = cdk.App(context=NO_BUNDLING_CONTEXT)
    env = cdk.Environment(account=FAKE_ACCOUNT, region=FAKE_REGION)
    foundation = FoundationStack(
        app,
        "test-foundation",
        name_prefix=NAME_PREFIX,
        env=env,
    )
    websocket_api = WebSocketApiStack(
        app,
        "test-websocket-api",
        name_prefix=NAME_PREFIX,
        stage_name=STAGE_NAME,
        cognito_user_pool_id=cognito_user_pool_id,
        cognito_client_id=CLIENT_ID,
        jobs_table=foundation.jobs_table,
        log_group=foundation.log_group,
        log_level="INFO",
        env=env,
    )
    return Deployed(
        foundation=foundation,
        websocket_api=websocket_api,
        foundation_template=Template.from_stack(foundation),
        websocket_api_template=Template.from_stack(websocket_api),
    )


@pytest.fixture(scope="module")
def deployed() -> Deployed:
    return _build()


@pytest.fixture(scope="module")
def websocket_api_template(deployed: Deployed) -> Template:
    return deployed.websocket_api_template


def _as_list(value: Any) -> list[Any]:
    """CloudFormation renders a single action or resource as a scalar."""
    return value if isinstance(value, list) else [value]


def _only(template: Template, resource_type: str) -> tuple[str, Any]:
    found = template.find_resources(resource_type)
    assert len(found) == 1
    return next(iter(found.items()))


def _function_resource(deployed: Deployed, name: str) -> Any:
    """The CDK function construct of the backend module `name`."""
    return getattr(deployed.websocket_api, name)


def _function_id(deployed: Deployed, name: str) -> str:
    function = _function_resource(deployed, name).function
    return deployed.websocket_api.get_logical_id(
        function.node.default_child
    )


def _foundation_id(deployed: Deployed, construct: Any) -> str:
    return deployed.foundation.get_logical_id(construct.node.default_child)


def _import_of(deployed: Deployed, value: Any) -> dict[str, Any]:
    """The websocket stack's import of a foundation value (cross-stack export)."""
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


def test_websocket_api_has_exactly_the_connect_and_disconnect_routes(
    websocket_api_template,
):
    routes = _routes(websocket_api_template)

    assert sorted(routes) == sorted(["$connect", "$disconnect"])


def test_routes_have_no_authorizer(websocket_api_template):
    routes = _routes(websocket_api_template)

    for route_key, properties in routes.items():
        assert properties["AuthorizationType"] == "NONE", route_key

    authorizers = websocket_api_template.find_resources(
        "AWS::ApiGatewayV2::Authorizer"
    )
    assert authorizers == {}


def test_integrations_are_lambda_proxy_one_per_function(
    websocket_api_template,
):
    found = websocket_api_template.find_resources(
        "AWS::ApiGatewayV2::Integration"
    )

    assert len(found) == 2
    for integration in found.values():
        properties = integration["Properties"]
        assert properties["IntegrationType"] == "AWS_PROXY"
        # WebSocket has only one payload format, unlike the HTTP API.
        assert "PayloadFormatVersion" not in properties


@pytest.mark.parametrize("name", FUNCTION_NAMES)
def test_route_invokes_the_function_of_its_module(
    deployed, websocket_api_template, name
):
    routes = _routes(websocket_api_template)
    target = routes[ROUTE_OF_FUNCTION[name]]["Target"]
    integration_id = target["Fn::Join"][1][1]["Ref"]

    integration = websocket_api_template.to_json()["Resources"][
        integration_id
    ]
    integration_uri_parts = integration["Properties"]["IntegrationUri"][
        "Fn::Join"
    ][1]

    assert target["Fn::Join"][1][0] == "integrations/"
    # Unlike the HTTP API's IntegrationUri, the WebSocket one is the
    # Lambda invoke ARN built from the full ARN string, not a plain
    # `Fn::GetAtt` of the function.
    assert integration_uri_parts[-2] == {
        "Fn::GetAtt": [_function_id(deployed, name), "Arn"]
    }


def test_websocket_api_has_one_stage_named_dev_and_auto_deploy(
    websocket_api_template,
):
    _, stage = _only(websocket_api_template, "AWS::ApiGatewayV2::Stage")

    properties = stage["Properties"]
    assert properties["StageName"] == STAGE_NAME
    assert properties["AutoDeploy"] is True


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


def test_websocket_stage_writes_access_logs_to_a_30_day_log_group(
    websocket_api_template,
):
    _, stage = _only(websocket_api_template, "AWS::ApiGatewayV2::Stage")

    _assert_access_logs_go_to_a_30_day_log_group(
        websocket_api_template, stage
    )


def test_websocket_api_url_output_matches_the_stage_url(
    websocket_api_template,
):
    outputs = websocket_api_template.to_json()["Outputs"]

    value = outputs["WebSocketApiUrl"]["Value"]

    parts = value["Fn::Join"][1]
    assert parts[0] == "wss://"
    assert parts[2] == f".execute-api.{FAKE_REGION}."
    assert parts[3] == {"Ref": "AWS::URLSuffix"}
    assert parts[-1] == f"/{STAGE_NAME}"


def _expected_environment(deployed: Deployed) -> dict[str, dict[str, Any]]:
    table_name = _table_name(deployed)
    expected = {
        "open_connection": {
            "COGNITO_REGION": "eu-west-1",
            "COGNITO_USER_POOL_ID": USER_POOL_ID,
            "COGNITO_CLIENT_ID": CLIENT_ID,
            "JOBS_TABLE_NAME": table_name,
        },
        "close_connection": {"JOBS_TABLE_NAME": table_name},
    }
    return {
        name: {**variables, "LOG_LEVEL": "INFO"}
        for name, variables in expected.items()
    }


def _function_variables(
    deployed: Deployed, websocket_api_template: Template, name: str
) -> dict[str, Any]:
    resources = websocket_api_template.to_json()["Resources"]
    function = resources[_function_id(deployed, name)]
    return function["Properties"]["Environment"]["Variables"]


@pytest.mark.parametrize("name", FUNCTION_NAMES)
def test_function_environment_comes_from_the_foundation_resources(
    deployed, websocket_api_template, name
):
    variables = _function_variables(deployed, websocket_api_template, name)

    assert variables == _expected_environment(deployed)[name]


def test_open_connection_cognito_region_uses_the_region_of_the_pool_id():
    deployed = _build(cognito_user_pool_id="eu-central-1_Elsewhere")

    variables = _function_variables(
        deployed, deployed.websocket_api_template, "open_connection"
    )

    assert variables["COGNITO_REGION"] == "eu-central-1"
    assert variables["COGNITO_USER_POOL_ID"] == "eu-central-1_Elsewhere"


def _normalize(statement: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(statement)
    normalized["Action"] = sorted(_as_list(statement["Action"]))
    normalized["Resource"] = _as_list(statement["Resource"])
    return normalized


def _sorted_statements(statements: list[dict[str, Any]]) -> list[Any]:
    normalized = [_normalize(statement) for statement in statements]
    return sorted(normalized, key=lambda s: json.dumps(s, sort_keys=True))


def _allow(actions: list[str], resource: Any) -> dict[str, Any]:
    return {"Effect": "Allow", "Action": actions, "Resource": [resource]}


def _expected_statements(
    deployed: Deployed, name: str
) -> list[dict[str, Any]]:
    logs_statement = _allow(LOG_ACTIONS, _log_group_arn(deployed))
    table_arn = _table_arn(deployed)
    gsi_arn = {"Fn::Join": ["", [table_arn, CONNECTION_ID_INDEX_SUFFIX]]}
    expected = {
        "open_connection": [
            _allow(["dynamodb:UpdateItem"], table_arn),
        ],
        "close_connection": [
            _allow(["dynamodb:Query"], gsi_arn),
            _allow(["dynamodb:UpdateItem"], table_arn),
        ],
    }
    return [logs_statement, *expected[name]]


def _role_resource(deployed: Deployed, name: str) -> tuple[str, Any]:
    role = _function_resource(deployed, name).role
    role_id = deployed.websocket_api.get_logical_id(
        role.node.default_child
    )
    return role_id, deployed.websocket_api_template.to_json()["Resources"][
        role_id
    ]


def _inline_statements(
    websocket_api_template: Template, role_id: str
) -> list[dict[str, Any]]:
    policies = websocket_api_template.find_resources(
        "AWS::IAM::Policy",
        {"Properties": {"Roles": [{"Ref": role_id}]}},
    )
    assert len(policies) == 1
    policy = next(iter(policies.values()))
    return policy["Properties"]["PolicyDocument"]["Statement"]


@pytest.mark.parametrize("name", FUNCTION_NAMES)
def test_role_statements_are_exactly_what_the_handler_needs(
    deployed, websocket_api_template, name
):
    role_id, _ = _role_resource(deployed, name)

    statements = _inline_statements(websocket_api_template, role_id)

    assert _sorted_statements(statements) == _sorted_statements(
        _expected_statements(deployed, name)
    )


@pytest.mark.parametrize("name", FUNCTION_NAMES)
def test_role_has_no_managed_policy(deployed, name):
    _, role = _role_resource(deployed, name)

    assert "ManagedPolicyArns" not in role["Properties"]


def test_stack_has_only_the_two_function_roles_and_inline_policies(
    websocket_api_template,
):
    roles = websocket_api_template.find_resources("AWS::IAM::Role")
    policies = websocket_api_template.find_resources("AWS::IAM::Policy")
    managed = websocket_api_template.find_resources(
        "AWS::IAM::ManagedPolicy"
    )

    assert len(roles) == 2
    assert len(policies) == 2
    assert managed == {}


def test_stack_creates_no_log_group_for_its_functions(
    websocket_api_template,
):
    # Only the access-log group of the stage remains.
    groups = websocket_api_template.find_resources("AWS::Logs::LogGroup")

    assert len(groups) == 1


@pytest.mark.parametrize("name", FUNCTION_NAMES)
def test_function_writes_to_the_shared_log_group(deployed, name):
    resources = deployed.websocket_api_template.to_json()["Resources"]
    function = resources[_function_id(deployed, name)]

    logging_config = function["Properties"]["LoggingConfig"]

    assert logging_config["LogGroup"] == _log_group_name(deployed)


def test_stack_has_exactly_the_two_functions(websocket_api_template):
    functions = websocket_api_template.find_resources(
        "AWS::Lambda::Function"
    )

    assert len(functions) == 2


def test_stack_exposes_the_websocket_api_and_its_stage(deployed):
    stack = deployed.websocket_api

    assert stack.stage.stage_name == STAGE_NAME
    assert cdk.Token.is_unresolved(stack.web_socket_api.api_id)
