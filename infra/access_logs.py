"""JSON access logs for the stages of the HTTP and WebSocket APIs."""

import json

import aws_cdk as cdk
from aws_cdk import aws_apigatewayv2 as apigatewayv2
from aws_cdk import aws_logs as logs

from constructs import Construct

__all__ = ["ACCESS_LOG_FORMAT", "enable_access_logs"]

# One JSON line per request; the values are API Gateway `$context`
# variables.
ACCESS_LOG_FORMAT = json.dumps(
    {
        "requestId": "$context.requestId",
        "ip": "$context.identity.sourceIp",
        "requestTime": "$context.requestTime",
        "routeKey": "$context.routeKey",
        "status": "$context.status",
        "errorMessage": "$context.error.message",
    }
)


def enable_access_logs(
    scope: Construct,
    stage: apigatewayv2.HttpStage | apigatewayv2.WebSocketStage,
) -> logs.LogGroup:
    """Send the access logs of `stage` to a new 30-day log group.

    The L2 stages take no log format, so the L1 stage is set directly.
    The account-wide CloudWatch role of API Gateway is not created here.

    Args:
        scope: The construct that owns the log group (the stack).
        stage: The stage to log.

    Returns:
        The log group that receives the access logs.
    """
    log_group = logs.LogGroup(
        scope,
        "AccessLogGroup",
        retention=logs.RetentionDays.ONE_MONTH,
        # Same as the Lambda log groups of PythonLambda (the CDK default).
        removal_policy=cdk.RemovalPolicy.RETAIN,
    )
    cfn_stage = stage.node.default_child
    cfn_stage.access_log_settings = (
        apigatewayv2.CfnStage.AccessLogSettingsProperty(
            destination_arn=log_group.log_group_arn,
            format=ACCESS_LOG_FORMAT,
        )
    )
    return log_group
