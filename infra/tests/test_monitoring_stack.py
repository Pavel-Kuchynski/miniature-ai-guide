from dataclasses import dataclass
from typing import Any

import aws_cdk as cdk
import pytest
from aws_cdk.assertions import Template

from foundation_stack import QUEUE_VISIBILITY_TIMEOUT_SECONDS, FoundationStack
from monitoring_stack import MonitoringStack
from pipeline_stack import PipelineStack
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

QUEUE_ATTRIBUTES = ["paint_queue", "guide_creation_queue", "result_queue"]
FUNCTION_NAMES = ["paint", "bedrock", "result"]
LAMBDA_METRICS = ["Errors", "Throttles"]
GREATER_OR_EQUAL = "GreaterThanOrEqualToThreshold"


@dataclass(frozen=True)
class Deployed:
    """The stacks of the test app and the monitoring template."""

    foundation: FoundationStack
    pipeline: PipelineStack
    monitoring: MonitoringStack
    foundation_template: Template
    pipeline_template: Template
    monitoring_template: Template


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
    monitoring = MonitoringStack(
        app,
        "test-monitoring",
        name_prefix=NAME_PREFIX,
        paint_queue=foundation.paint_queue,
        log_group=foundation.log_group,
        dead_letter_queues={
            attribute.removesuffix("_queue"): getattr(
                foundation, attribute
            ).dead_letter_queue.queue
            for attribute in QUEUE_ATTRIBUTES
        },
        lambda_functions={
            name: getattr(pipeline, name).function for name in FUNCTION_NAMES
        },
        env=env,
    )
    return Deployed(
        foundation=foundation,
        pipeline=pipeline,
        monitoring=monitoring,
        foundation_template=Template.from_stack(foundation),
        pipeline_template=Template.from_stack(pipeline),
        monitoring_template=Template.from_stack(monitoring),
    )


@pytest.fixture(scope="module")
def deployed() -> Deployed:
    return _build_deployed()


def _import_of(template: Template, value: Any) -> dict[str, Any]:
    """The import of a value that the stack of `template` exports."""
    outputs = template.to_json()["Outputs"]
    names = [
        output["Export"]["Name"]
        for output in outputs.values()
        if "Export" in output and output["Value"] == value
    ]
    assert len(names) == 1
    return {"Fn::ImportValue": names[0]}


def _alarm(deployed: Deployed, alarm_name: str) -> dict[str, Any]:
    alarms = deployed.monitoring_template.find_resources(
        "AWS::CloudWatch::Alarm", {"Properties": {"AlarmName": alarm_name}}
    )
    assert len(alarms) == 1
    return next(iter(alarms.values()))["Properties"]


def _queue_name_import(
    deployed: Deployed, stack: cdk.Stack, template: Template, queue: Any
) -> dict[str, Any]:
    logical_id = stack.get_logical_id(queue.node.default_child)
    return _import_of(
        template, {"Fn::GetAtt": [logical_id, "QueueName"]}
    )


def test_monitoring_stack_has_exactly_ten_alarms(deployed):
    deployed.monitoring_template.resource_count_is(
        "AWS::CloudWatch::Alarm", 10
    )


def test_monitoring_stack_keeps_the_shared_log_group_unused(deployed):
    # Reserved for later log-based alarms: nothing but alarms is created.
    template = deployed.monitoring_template.to_json()

    assert deployed.monitoring.log_group is deployed.foundation.log_group
    assert {
        resource["Type"] for resource in template["Resources"].values()
    } == {"AWS::CloudWatch::Alarm"}


@pytest.mark.parametrize("attribute", QUEUE_ATTRIBUTES)
def test_dead_letter_queue_alarm_fires_on_one_visible_message(
    deployed, attribute
):
    queue = getattr(deployed.foundation, attribute)
    dlq = queue.dead_letter_queue.queue
    queue_name = attribute.removesuffix("_queue").replace("_", "-")

    properties = _alarm(deployed, f"{NAME_PREFIX}-{queue_name}-dlq-messages")

    assert properties["MetricName"] == "ApproximateNumberOfMessagesVisible"
    assert properties["Namespace"] == "AWS/SQS"
    assert properties["Threshold"] == 1
    assert properties["ComparisonOperator"] == GREATER_OR_EQUAL
    assert properties["Statistic"] == "Maximum"
    assert properties["Period"] == 60
    assert properties["EvaluationPeriods"] == 1
    assert properties["TreatMissingData"] == "notBreaching"
    assert properties["Dimensions"] == [
        {
            "Name": "QueueName",
            "Value": _queue_name_import(
                deployed,
                deployed.foundation,
                deployed.foundation_template,
                dlq,
            ),
        }
    ]


@pytest.mark.parametrize("function_name", FUNCTION_NAMES)
@pytest.mark.parametrize("metric", LAMBDA_METRICS)
def test_lambda_alarm_fires_on_one_error_or_throttle_in_five_minutes(
    deployed, function_name, metric
):
    function = getattr(deployed.pipeline, function_name).function
    function_id = deployed.pipeline.get_logical_id(
        function.node.default_child
    )

    properties = _alarm(
        deployed, f"{NAME_PREFIX}-{function_name}-{metric.lower()}"
    )

    assert properties["MetricName"] == metric
    assert properties["Namespace"] == "AWS/Lambda"
    assert properties["Threshold"] == 1
    assert properties["ComparisonOperator"] == GREATER_OR_EQUAL
    assert properties["Statistic"] == "Sum"
    assert properties["Period"] == 300
    assert properties["EvaluationPeriods"] == 1
    assert properties["TreatMissingData"] == "notBreaching"
    assert properties["Dimensions"] == [
        {
            "Name": "FunctionName",
            "Value": _import_of(
                deployed.pipeline_template, {"Ref": function_id}
            ),
        }
    ]


def test_paint_queue_age_alarm_fires_above_the_visibility_timeout(deployed):
    queue = deployed.foundation.paint_queue

    properties = _alarm(deployed, f"{NAME_PREFIX}-paint-queue-age")

    assert properties["MetricName"] == "ApproximateAgeOfOldestMessage"
    assert properties["Namespace"] == "AWS/SQS"
    assert properties["Threshold"] == QUEUE_VISIBILITY_TIMEOUT_SECONDS == 1800
    assert properties["ComparisonOperator"] == "GreaterThanThreshold"
    assert properties["Statistic"] == "Maximum"
    assert properties["Period"] == 300
    assert properties["EvaluationPeriods"] == 1
    assert properties["Dimensions"] == [
        {
            "Name": "QueueName",
            "Value": _queue_name_import(
                deployed,
                deployed.foundation,
                deployed.foundation_template,
                queue,
            ),
        }
    ]


def test_only_the_paint_queue_has_an_age_alarm(deployed):
    alarms = deployed.monitoring_template.find_resources(
        "AWS::CloudWatch::Alarm",
        {"Properties": {"MetricName": "ApproximateAgeOfOldestMessage"}},
    )

    assert len(alarms) == 1


def test_alarms_have_no_actions_and_there_is_no_sns_topic(deployed):
    template = deployed.monitoring_template.to_json()

    for alarm in deployed.monitoring_template.find_resources(
        "AWS::CloudWatch::Alarm"
    ).values():
        assert "AlarmActions" not in alarm["Properties"]
        assert "OKActions" not in alarm["Properties"]
    assert not any(
        resource["Type"].startswith("AWS::SNS::")
        for resource in template["Resources"].values()
    )
