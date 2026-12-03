import aws_cdk as cdk
from aws_cdk.assertions import Template

from foundation_stack import FoundationStack


def test_foundation_stack_has_no_resources_when_created():
    app = cdk.App()

    stack = FoundationStack(app, "test-foundation")

    assert Template.from_stack(stack).to_json().get("Resources") is None
