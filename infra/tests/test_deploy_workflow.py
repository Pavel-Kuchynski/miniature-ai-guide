from pathlib import Path

import pytest

from app import build_app

DEPLOY_WORKFLOW = (
    Path(__file__).resolve().parents[2]
    / ".github"
    / "workflows"
    / "deploy.yml"
)


@pytest.fixture
def stack_names(tmp_path, monkeypatch):
    monkeypatch.setenv("AWS_ACCOUNT_ID", "123456789012")
    monkeypatch.setenv("AWS_REGION", "eu-west-1")
    monkeypatch.setenv("FRONTEND_ORIGIN", "https://example.cloudfront.net")
    monkeypatch.setenv("COGNITO_USER_POOL_ID", "eu-west-1_Placeholder")
    monkeypatch.setenv("COGNITO_CLIENT_ID", "placeholderclientid")
    monkeypatch.setenv("OPENAI_SECRET_NAME", "placeholder-secret-name")
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<html></html>", encoding="utf-8")
    app = build_app({"stage": "dev", "aws:cdk:bundling-stacks": []}, dist)
    return [stack.stack_name for stack in app.synth().stacks]


def test_deploy_workflow_names_every_stack_of_the_app(stack_names):
    # deploy.yml lists the stacks by name (no --all), so a new stack
    # must be added there or it is never deployed.
    workflow = DEPLOY_WORKFLOW.read_text(encoding="utf-8")

    missing = [name for name in stack_names if name not in workflow]

    assert missing == []
