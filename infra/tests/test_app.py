import pytest

from app import build_app

FAKE_ACCOUNT = "123456789012"
FAKE_REGION = "eu-west-1"


@pytest.fixture(autouse=True)
def fake_environment(monkeypatch):
    monkeypatch.setenv("AWS_ACCOUNT_ID", FAKE_ACCOUNT)
    monkeypatch.setenv("AWS_REGION", FAKE_REGION)


def test_build_app_creates_dev_foundation_stack_when_stage_is_dev():
    app = build_app({"stage": "dev"})

    stacks = app.synth().stacks

    assert [stack.stack_name for stack in stacks] == [
        "miniature-ai-dev-foundation"
    ]
    assert stacks[0].environment.account == FAKE_ACCOUNT
    assert stacks[0].environment.region == FAKE_REGION


def test_build_app_raises_when_stage_is_not_set():
    with pytest.raises(ValueError, match="dev"):
        build_app({})
