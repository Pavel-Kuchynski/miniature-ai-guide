"""Monitoring stack: CloudWatch alarms for the queues and the pipeline."""

from collections.abc import Mapping
from typing import Any

import aws_cdk as cdk
from aws_cdk import aws_cloudwatch as cloudwatch
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from aws_cdk import aws_sqs as sqs

from constructs import Construct
from foundation_stack import QUEUE_VISIBILITY_TIMEOUT_SECONDS

__all__ = ["MonitoringStack"]

# A dead-letter queue should stay empty: one message is already a lost job.
DLQ_PERIOD = cdk.Duration.minutes(1)
LAMBDA_PERIOD = cdk.Duration.minutes(5)
QUEUE_AGE_PERIOD = cdk.Duration.minutes(5)

# A message older than one visibility timeout was received and not
# deleted at least once, so the paint step is stuck or failing.
QUEUE_AGE_THRESHOLD_SECONDS = QUEUE_VISIBILITY_TIMEOUT_SECONDS


class MonitoringStack(cdk.Stack):
    """CloudWatch alarms only: no topic, no alarm or OK actions.

    The alarms show in the console. Notifications are a later story.
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        name_prefix: str,
        paint_queue: sqs.IQueue,
        dead_letter_queues: Mapping[str, sqs.IQueue],
        lambda_functions: Mapping[str, lambda_.IFunction],
        log_group: logs.ILogGroup,
        **kwargs: Any,
    ) -> None:
        """Create the stack.

        Args:
            scope: The parent construct.
            construct_id: The stack id.
            name_prefix: Prefix of the alarm names (stage included).
            paint_queue: The queue whose oldest message age is watched.
            dead_letter_queues: The dead-letter queues by short name;
                the name goes into the alarm name.
            lambda_functions: The functions to watch for errors and
                throttles, by short name.
            log_group: The shared Lambda log group. Nothing uses it
                yet; it is reserved for later log-based alarms.
            **kwargs: Passed on to `cdk.Stack`.
        """
        super().__init__(scope, construct_id, **kwargs)
        self._name_prefix = name_prefix
        # Reserved for later log-based alarms (metric filters); no
        # resource refers to it today.
        self.log_group = log_group
        for name, queue in dead_letter_queues.items():
            self._create_dlq_alarm(name, queue)
        for name, function in lambda_functions.items():
            self._create_lambda_alarm(name, "Errors", function)
            self._create_lambda_alarm(name, "Throttles", function)
        self._create_queue_age_alarm(paint_queue)

    def _create_dlq_alarm(self, name: str, queue: sqs.IQueue) -> None:
        """Alarm when the dead-letter queue holds a visible message."""
        cloudwatch.Alarm(
            self,
            f"{_pascal(name)}DlqAlarm",
            alarm_name=f"{self._name_prefix}-{_kebab(name)}-dlq-messages",
            metric=queue.metric_approximate_number_of_messages_visible(
                period=DLQ_PERIOD, statistic="Maximum"
            ),
            threshold=1,
            evaluation_periods=1,
            comparison_operator=(
                cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD
            ),
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        )

    def _create_lambda_alarm(
        self, name: str, metric_name: str, function: lambda_.IFunction
    ) -> None:
        """Alarm when the function reports one error or throttle."""
        cloudwatch.Alarm(
            self,
            f"{_pascal(name)}{metric_name}Alarm",
            alarm_name=(
                f"{self._name_prefix}-{_kebab(name)}-{metric_name.lower()}"
            ),
            metric=function.metric(
                metric_name, period=LAMBDA_PERIOD, statistic="Sum"
            ),
            threshold=1,
            evaluation_periods=1,
            comparison_operator=(
                cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD
            ),
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        )

    def _create_queue_age_alarm(self, queue: sqs.IQueue) -> None:
        """Alarm when the oldest paint message waits too long."""
        cloudwatch.Alarm(
            self,
            "PaintQueueAgeAlarm",
            alarm_name=f"{self._name_prefix}-paint-queue-age",
            metric=queue.metric_approximate_age_of_oldest_message(
                period=QUEUE_AGE_PERIOD, statistic="Maximum"
            ),
            threshold=QUEUE_AGE_THRESHOLD_SECONDS,
            evaluation_periods=1,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        )


def _kebab(name: str) -> str:
    """`guide_creation` -> `guide-creation`."""
    return name.replace("_", "-")


def _pascal(name: str) -> str:
    """`guide_creation` -> `GuideCreation`."""
    return "".join(part.title() for part in _kebab(name).split("-"))
