import json
from dataclasses import dataclass
from typing import Any

import aws_cdk as cdk
import pytest
from aws_cdk.assertions import Template

import pipeline_stack
from foundation_stack import QUEUE_VISIBILITY_TIMEOUT_SECONDS, FoundationStack
from pipeline_stack import BEDROCK_MODEL_ID, OPENAI_MODEL, PipelineStack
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
SECRET_SENTINEL = "sentinel-secret-name-for-tests"
HANDLER_DEFAULT_MODEL_ID = "global.anthropic.claude-sonnet-4-6"

LOG_ACTIONS = ["logs:CreateLogStream", "logs:PutLogEvents"]
FUNCTION_NAMES = ["paint", "bedrock", "result"]
TIMEOUT_SECONDS = {"paint": 900, "bedrock": 900, "result": 60}
QUEUE_OF_FUNCTION = {
    "paint": "paint_queue",
    "bedrock": "guide_creation_queue",
    "result": "result_queue",
}


@dataclass(frozen=True)
class Deployed:
    """The stacks of the test app and their synthesised templates."""

    foundation: FoundationStack
    websocket: WebSocketApiStack
    pipeline: PipelineStack
    foundation_template: Template
    websocket_template: Template
    pipeline_template: Template


def _build_deployed() -> Deployed:
    app = cdk.App(context=NO_BUNDLING_CONTEXT)
    env = cdk.Environment(account=FAKE_ACCOUNT, region=FAKE_REGION)
    foundation = FoundationStack(
        app,
        "test-foundation",
        name_prefix=NAME_PREFIX,
        env=env,
    )
    websocket = WebSocketApiStack(
        app,
        "test-websocket",
        name_prefix=NAME_PREFIX,
        stage_name=STAGE_NAME,
        cognito_user_pool_id=USER_POOL_ID,
        cognito_client_id=CLIENT_ID,
        jobs_table=foundation.jobs_table,
        log_group=foundation.log_group,
        log_level="INFO",
        env=env,
    )
    pipeline = PipelineStack(
        app,
        "test-pipeline",
        name_prefix=NAME_PREFIX,
        openai_secret_name=SECRET_SENTINEL,
        jobs_table=foundation.jobs_table,
        uploads_bucket=foundation.uploads_bucket,
        paint_bucket=foundation.paint_bucket,
        static_bucket=foundation.static_bucket,
        paint_queue=foundation.paint_queue,
        guide_creation_queue=foundation.guide_creation_queue,
        result_queue=foundation.result_queue,
        web_socket_stage=websocket.stage,
        log_group=foundation.log_group,
        log_level="INFO",
        env=env,
    )
    return Deployed(
        foundation=foundation,
        websocket=websocket,
        pipeline=pipeline,
        foundation_template=Template.from_stack(foundation),
        websocket_template=Template.from_stack(websocket),
        pipeline_template=Template.from_stack(pipeline),
    )


@pytest.fixture(scope="module")
def deployed() -> Deployed:
    return _build_deployed()


def _import_of(template: Template, value: Any) -> dict[str, Any]:
    """The import in the pipeline stack of a value another stack exports."""
    outputs = template.to_json()["Outputs"]
    names = [
        output["Export"]["Name"]
        for output in outputs.values()
        if "Export" in output and output["Value"] == value
    ]
    assert len(names) == 1
    return {"Fn::ImportValue": names[0]}


def _foundation_import(
    deployed: Deployed, construct: Any, attribute: str | None = None
) -> dict[str, Any]:
    logical_id = deployed.foundation.get_logical_id(
        construct.node.default_child
    )
    value = (
        {"Ref": logical_id}
        if attribute is None
        else {"Fn::GetAtt": [logical_id, attribute]}
    )
    return _import_of(deployed.foundation_template, value)


def _function_id(deployed: Deployed, name: str) -> str:
    function = getattr(deployed.pipeline, name).function
    return deployed.pipeline.get_logical_id(function.node.default_child)


def _function_properties(deployed: Deployed, name: str) -> dict[str, Any]:
    resources = deployed.pipeline_template.to_json()["Resources"]
    return resources[_function_id(deployed, name)]["Properties"]


def _variables(deployed: Deployed, name: str) -> dict[str, Any]:
    return _function_properties(deployed, name)["Environment"]["Variables"]


def test_stack_has_exactly_the_three_functions(deployed):
    functions = deployed.pipeline_template.find_resources(
        "AWS::Lambda::Function"
    )

    assert len(functions) == 3


def test_stack_has_exactly_three_event_source_mappings(deployed):
    mappings = deployed.pipeline_template.find_resources(
        "AWS::Lambda::EventSourceMapping"
    )

    assert len(mappings) == 3


@pytest.mark.parametrize("name", FUNCTION_NAMES)
def test_event_source_has_batch_size_one_on_the_right_queue(deployed, name):
    mappings = deployed.pipeline_template.find_resources(
        "AWS::Lambda::EventSourceMapping"
    )
    queue = getattr(deployed.foundation, QUEUE_OF_FUNCTION[name])

    matching = [
        mapping["Properties"]
        for mapping in mappings.values()
        if mapping["Properties"]["FunctionName"]
        == {"Ref": _function_id(deployed, name)}
    ]

    assert len(matching) == 1
    assert matching[0]["BatchSize"] == 1
    assert matching[0]["EventSourceArn"] == _foundation_import(
        deployed, queue, "Arn"
    )
    assert "FunctionResponseTypes" not in matching[0]
    assert "ScalingConfig" not in matching[0]


@pytest.mark.parametrize("name", FUNCTION_NAMES)
def test_function_timeout_is_set_and_below_the_queue_visibility(
    deployed, name
):
    properties = _function_properties(deployed, name)

    assert properties["Timeout"] == TIMEOUT_SECONDS[name]
    assert properties["Timeout"] < QUEUE_VISIBILITY_TIMEOUT_SECONDS


def test_paint_function_keeps_the_default_memory_and_storage(deployed):
    properties = _function_properties(deployed, "paint")

    assert properties["MemorySize"] == 256
    assert properties.get("EphemeralStorage", {"Size": 512}) == {"Size": 512}


def test_paint_environment_holds_the_listed_variables(deployed):
    foundation = deployed.foundation

    assert _variables(deployed, "paint") == {
        "UPLOAD_BUCKET_NAME": _foundation_import(
            deployed, foundation.uploads_bucket
        ),
        "STATIC_BUCKET_NAME": _foundation_import(
            deployed, foundation.static_bucket
        ),
        "PAINT_BUCKET_NAME": _foundation_import(
            deployed, foundation.paint_bucket
        ),
        "JOBS_TABLE_NAME": _foundation_import(
            deployed, foundation.jobs_table
        ),
        "GUIDE_CREATION_QUEUE_URL": _foundation_import(
            deployed, foundation.guide_creation_queue
        ),
        "RESULT_QUEUE_URL": _foundation_import(
            deployed, foundation.result_queue
        ),
        "OPENAI_MODEL": OPENAI_MODEL,
        "OPENAI_API_KEY_SECRET_NAME": SECRET_SENTINEL,
        "LOG_LEVEL": "INFO",
    }


def test_bedrock_environment_holds_the_listed_variables(deployed):
    foundation = deployed.foundation

    assert _variables(deployed, "bedrock") == {
        "PAINT_BUCKET_NAME": _foundation_import(
            deployed, foundation.paint_bucket
        ),
        "STATIC_BUCKET_NAME": _foundation_import(
            deployed, foundation.static_bucket
        ),
        "JOBS_TABLE_NAME": _foundation_import(
            deployed, foundation.jobs_table
        ),
        "RESULT_QUEUE_URL": _foundation_import(
            deployed, foundation.result_queue
        ),
        "BEDROCK_MODEL_ID": BEDROCK_MODEL_ID,
        "LOG_LEVEL": "INFO",
    }


def test_stack_creates_no_log_group(deployed):
    groups = deployed.pipeline_template.find_resources("AWS::Logs::LogGroup")

    assert groups == {}


@pytest.mark.parametrize("name", ["paint", "bedrock", "result"])
def test_function_writes_to_the_shared_log_group(deployed, name):
    logging_config = _function_properties(deployed, name)["LoggingConfig"]

    assert logging_config["LogGroup"] == _foundation_import(
        deployed, deployed.foundation.log_group
    )


def test_bedrock_model_id_equals_the_handler_default():
    assert BEDROCK_MODEL_ID == HANDLER_DEFAULT_MODEL_ID


def test_result_environment_holds_the_listed_variables(deployed):
    foundation = deployed.foundation
    api_logical_id = deployed.websocket.get_logical_id(
        deployed.websocket.web_socket_api.node.default_child
    )

    variables = _variables(deployed, "result")

    assert variables == {
        "PAINT_BUCKET_NAME": _foundation_import(
            deployed, foundation.paint_bucket
        ),
        "STATIC_BUCKET_NAME": _foundation_import(
            deployed, foundation.static_bucket
        ),
        "JOBS_TABLE_NAME": _foundation_import(
            deployed, foundation.jobs_table
        ),
        "VITE_WS_BASE_URL": {
            "Fn::Join": [
                "",
                [
                    "wss://",
                    _import_of(
                        deployed.websocket_template,
                        {"Ref": api_logical_id},
                    ),
                    f".execute-api.{FAKE_REGION}.",
                    {"Ref": "AWS::URLSuffix"},
                    f"/{STAGE_NAME}",
                ],
            ]
        },
        "LOG_LEVEL": "INFO",
    }


def test_template_holds_no_secret_value_and_the_name_only_in_env_and_grant(
    deployed,
):
    text = json.dumps(deployed.pipeline_template.to_json())
    grant = _secret_statement(deployed)

    assert "{{resolve:" not in text
    assert "SecretString" not in text
    assert text.count(SECRET_SENTINEL) == 2
    assert _variables(deployed, "paint")["OPENAI_API_KEY_SECRET_NAME"] == (
        SECRET_SENTINEL
    )
    assert json.dumps(grant["Resource"]).count(SECRET_SENTINEL) == 1


def _arn(service: str, region: str, account: str, resource: Any) -> Any:
    """The ARN with the CDK partition prefix; resource is a list."""
    parts: list[Any] = [
        "arn:",
        {"Ref": "AWS::Partition"},
        f":{service}:{region}:{account}:",
        *resource,
    ]
    # CDK renders neighbouring literals as one string.
    merged: list[Any] = []
    for part in parts:
        if merged and isinstance(part, str) and isinstance(merged[-1], str):
            merged[-1] += part
        else:
            merged.append(part)
    return {"Fn::Join": ["", merged]}


def _secret_arn() -> Any:
    return _arn(
        "secretsmanager",
        FAKE_REGION,
        FAKE_ACCOUNT,
        [f"secret:{SECRET_SENTINEL}-*"],
    )


def _bedrock_arns(model_id: str, foundation_id: str) -> list[Any]:
    return [
        _arn(
            "bedrock",
            FAKE_REGION,
            FAKE_ACCOUNT,
            [f"inference-profile/{model_id}"],
        ),
        _arn("bedrock", "*", "", [f"foundation-model/{foundation_id}"]),
    ]


def _manage_connections_arn(deployed: Deployed) -> Any:
    api_logical_id = deployed.websocket.get_logical_id(
        deployed.websocket.web_socket_api.node.default_child
    )
    api_id = _import_of(
        deployed.websocket_template, {"Ref": api_logical_id}
    )
    return _arn(
        "execute-api",
        FAKE_REGION,
        FAKE_ACCOUNT,
        [api_id, f"/{STAGE_NAME}/POST/@connections/*"],
    )


def _normalize(statement: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(statement)
    normalized["Action"] = sorted(_as_list(statement["Action"]))
    normalized["Resource"] = _as_list(statement["Resource"])
    return normalized


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else [value]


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


def _prefix_condition(prefix: str) -> dict[str, Any]:
    return {"StringLike": {"s3:prefix": [f"{prefix}*"]}}


def _objects(deployed: Deployed, bucket: Any, prefix: str) -> Any:
    return {
        "Fn::Join": [
            "",
            [_foundation_import(deployed, bucket, "Arn"), f"/{prefix}*"],
        ]
    }


def _queue_consumer_statement(deployed: Deployed, name: str) -> Any:
    queue = getattr(deployed.foundation, QUEUE_OF_FUNCTION[name])
    return _allow(
        [
            "sqs:ReceiveMessage",
            "sqs:ChangeMessageVisibility",
            "sqs:GetQueueUrl",
            "sqs:DeleteMessage",
            "sqs:GetQueueAttributes",
        ],
        _foundation_import(deployed, queue, "Arn"),
    )


def _expected_statements(
    deployed: Deployed, name: str
) -> list[dict[str, Any]]:
    foundation = deployed.foundation
    logs_statement = _allow(
        LOG_ACTIONS,
        _foundation_import(deployed, foundation.log_group, "Arn"),
    )
    table_arn = _foundation_import(deployed, foundation.jobs_table, "Arn")
    paint_bucket_arn = _foundation_import(
        deployed, foundation.paint_bucket, "Arn"
    )
    painted = _objects(deployed, foundation.paint_bucket, "painted_images/")
    list_painted = _allow(
        ["s3:ListBucket"],
        paint_bucket_arn,
        _prefix_condition("painted_images/"),
    )
    prompts = _allow(
        ["s3:GetObject"],
        _objects(deployed, foundation.static_bucket, "prompts/"),
    )
    send_result = _allow(
        ["sqs:SendMessage"],
        _foundation_import(deployed, foundation.result_queue, "Arn"),
    )
    expected = {
        "paint": [
            _allow(
                ["s3:GetObject"],
                _objects(deployed, foundation.uploads_bucket, "uploads/"),
            ),
            _allow(
                ["s3:ListBucket"],
                _foundation_import(
                    deployed, foundation.uploads_bucket, "Arn"
                ),
                _prefix_condition("uploads/"),
            ),
            prompts,
            _allow(["s3:GetObject", "s3:PutObject"], painted),
            list_painted,
            _allow(["dynamodb:GetItem", "dynamodb:UpdateItem"], table_arn),
            _allow(
                ["sqs:SendMessage"],
                _foundation_import(
                    deployed, foundation.guide_creation_queue, "Arn"
                ),
            ),
            send_result,
            _allow(["secretsmanager:GetSecretValue"], _secret_arn()),
        ],
        "bedrock": [
            list_painted,
            _allow(["s3:GetObject", "s3:PutObject"], painted),
            prompts,
            _allow(["dynamodb:GetItem", "dynamodb:UpdateItem"], table_arn),
            send_result,
            {
                "Effect": "Allow",
                "Action": ["bedrock:InvokeModel"],
                "Resource": _bedrock_arns(
                    BEDROCK_MODEL_ID, "anthropic.claude-sonnet-4-6"
                ),
            },
        ],
        "result": [
            _allow(["s3:GetObject", "s3:PutObject"], painted),
            list_painted,
            _allow(
                ["s3:GetObject"],
                _objects(deployed, foundation.static_bucket, "vallejo/"),
            ),
            _allow(["dynamodb:GetItem"], table_arn),
            _allow(
                ["execute-api:ManageConnections"],
                _manage_connections_arn(deployed),
            ),
        ],
    }
    return [
        logs_statement,
        _queue_consumer_statement(deployed, name),
        *expected[name],
    ]


def _role_id(deployed: Deployed, name: str) -> str:
    role = getattr(deployed.pipeline, name).role
    return deployed.pipeline.get_logical_id(role.node.default_child)


def _inline_statements(
    template: Template, role_id: str
) -> list[dict[str, Any]]:
    policies = template.find_resources(
        "AWS::IAM::Policy",
        {"Properties": {"Roles": [{"Ref": role_id}]}},
    )
    assert len(policies) == 1
    policy = next(iter(policies.values()))
    return policy["Properties"]["PolicyDocument"]["Statement"]


def _secret_statement(deployed: Deployed) -> dict[str, Any]:
    statements = _inline_statements(
        deployed.pipeline_template, _role_id(deployed, "paint")
    )
    matching = [
        statement
        for statement in statements
        if "secretsmanager:GetSecretValue" in _as_list(statement["Action"])
    ]
    assert len(matching) == 1
    return matching[0]


@pytest.mark.parametrize("name", FUNCTION_NAMES)
def test_role_statements_are_exactly_what_the_handler_needs(
    deployed, name
):
    statements = _inline_statements(
        deployed.pipeline_template, _role_id(deployed, name)
    )

    assert _sorted_statements(statements) == _sorted_statements(
        _expected_statements(deployed, name)
    )


@pytest.mark.parametrize("name", FUNCTION_NAMES)
def test_role_has_no_managed_policy(deployed, name):
    resources = deployed.pipeline_template.to_json()["Resources"]

    role = resources[_role_id(deployed, name)]

    assert "ManagedPolicyArns" not in role["Properties"]


def test_stack_has_only_the_three_function_roles_and_inline_policies(
    deployed,
):
    template = deployed.pipeline_template

    assert len(template.find_resources("AWS::IAM::Role")) == 3
    assert len(template.find_resources("AWS::IAM::Policy")) == 3
    assert template.find_resources("AWS::IAM::ManagedPolicy") == {}


def test_bedrock_arns_are_derived_from_the_one_model_id_constant(
    monkeypatch,
):
    monkeypatch.setattr(
        pipeline_stack, "BEDROCK_MODEL_ID", "eu.anthropic.claude-test-1"
    )

    changed = _build_deployed()

    statements = _inline_statements(
        changed.pipeline_template, _role_id(changed, "bedrock")
    )
    invoke = [
        statement
        for statement in statements
        if statement["Action"] == "bedrock:InvokeModel"
    ]
    assert len(invoke) == 1
    assert invoke[0]["Resource"] == _bedrock_arns(
        "eu.anthropic.claude-test-1", "anthropic.claude-test-1"
    )
    assert _variables(changed, "bedrock")["BEDROCK_MODEL_ID"] == (
        "eu.anthropic.claude-test-1"
    )


def test_manage_connections_is_the_post_connections_path_of_the_stage(
    deployed,
):
    statements = _inline_statements(
        deployed.pipeline_template, _role_id(deployed, "result")
    )

    manage = [
        statement
        for statement in statements
        if statement["Action"] == "execute-api:ManageConnections"
    ]

    assert len(manage) == 1
    assert manage[0]["Resource"] == _manage_connections_arn(deployed)
    assert json.dumps(manage[0]["Resource"]).endswith(
        f'"/{STAGE_NAME}/POST/@connections/*"]]}}'
    )
