"""Job status values carried by result-queue messages."""

from enum import StrEnum


class JobStatus(StrEnum):
    """`status` values that the paint and bedrock Lambdas send to the result queue.

    `PAINTED` (paint: the painted image is ready), `COMPLETED` (bedrock: the colour list is
    ready) and `FAILED` (paint or bedrock: the job failed).
    """

    PAINTED = "PAINTED"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
