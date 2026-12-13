import inspect
import subprocess
import sys
from pathlib import Path
from typing import Any

import aws_cdk as cdk
import pytest
from aws_cdk import aws_iam as iam
from aws_cdk.assertions import Template

from constructs.python_lambda import LocalPipBundling, PythonLambda

# An empty list skips bundling in every stack, so no test runs pip.
NO_BUNDLING_CONTEXT = {"aws:cdk:bundling-stacks": []}
FAKE_ENVIRONMENT = {"JOBS_TABLE_NAME": "fake-jobs", "FAKE_FLAG": "on"}


@pytest.fixture
def module_dir(tmp_path: Path) -> Path:
    """A Lambda module folder with files that must and must not ship."""
    source = tmp_path / "fake_module"
    (source / "tests").mkdir(parents=True)
    (source / "tests" / "test_handler.py").write_text("")
    (source / "__pycache__").mkdir()
    (source / "__pycache__" / "handler.cpython-312.pyc").write_bytes(b"")
    (source / ".pytest_cache").mkdir()
    (source / ".pytest_cache" / "README.md").write_text("")
    (source / "pkg").mkdir()
    (source / "pkg" / "helper.py").write_text("HELPER = 1\n")
    (source / "pkg" / "stale.pyc").write_bytes(b"")
    (source / "handler.py").write_text("def lambda_handler(e, c): ...\n")
    (source / "README.md").write_text("# Fake module\n")
    (source / "requirements.txt").write_text("boto3>=1.34.0\n")
    (source / "requirements-dev.txt").write_text("pytest\n")
    return source


@pytest.fixture
def template(module_dir: Path) -> Template:
    app = cdk.App(context=NO_BUNDLING_CONTEXT)
    stack = cdk.Stack(
        app,
        "TestStack",
        env=cdk.Environment(account="123456789012", region="eu-west-1"),
    )
    PythonLambda(
        stack,
        "Fn",
        source_dir=module_dir,
        environment=FAKE_ENVIRONMENT,
    )
    return Template.from_stack(stack)


def _only(template: Template, resource_type: str) -> tuple[str, Any]:
    found = template.find_resources(resource_type)
    assert len(found) == 1
    return next(iter(found.items()))


def test_function_runs_python_312_with_the_module_handler(template):
    _, function = _only(template, "AWS::Lambda::Function")

    properties = function["Properties"]

    assert properties["Runtime"] == "python3.12"
    assert properties["Handler"] == "handler.lambda_handler"


def test_function_has_fixed_timeout_and_memory(template):
    _, function = _only(template, "AWS::Lambda::Function")

    properties = function["Properties"]

    assert properties["Timeout"] == 15
    assert properties["MemorySize"] == 256


def test_function_timeout_follows_the_timeout_seconds_argument(
    module_dir,
):
    app = cdk.App(context=NO_BUNDLING_CONTEXT)
    stack = cdk.Stack(app, "TestStack")
    PythonLambda(
        stack, "Fn", source_dir=module_dir, timeout_seconds=900
    )

    template = Template.from_stack(stack)

    _, function = _only(template, "AWS::Lambda::Function")
    assert function["Properties"]["Timeout"] == 900
    assert function["Properties"]["MemorySize"] == 256


def test_timeout_seconds_is_keyword_only_and_defaults_to_15():
    parameter = inspect.signature(PythonLambda.__init__).parameters[
        "timeout_seconds"
    ]

    assert parameter.kind is inspect.Parameter.KEYWORD_ONLY
    assert parameter.default == 15


def test_function_gets_the_environment_of_the_caller(template):
    _, function = _only(template, "AWS::Lambda::Function")

    variables = function["Properties"]["Environment"]["Variables"]

    assert variables == FAKE_ENVIRONMENT


def test_function_defaults_to_no_environment_variables(module_dir):
    app = cdk.App(context=NO_BUNDLING_CONTEXT)
    stack = cdk.Stack(app, "TestStack")
    PythonLambda(stack, "Fn", source_dir=module_dir)

    template = Template.from_stack(stack)

    _, function = _only(template, "AWS::Lambda::Function")
    assert "Environment" not in function["Properties"]


def test_log_group_keeps_logs_for_one_month(template):
    _, log_group = _only(template, "AWS::Logs::LogGroup")

    assert log_group["Properties"]["RetentionInDays"] == 30


def test_function_writes_to_the_log_group_of_the_construct(template):
    log_group_id, _ = _only(template, "AWS::Logs::LogGroup")
    _, function = _only(template, "AWS::Lambda::Function")

    logging_config = function["Properties"]["LoggingConfig"]

    assert logging_config["LogGroup"] == {"Ref": log_group_id}


def test_function_uses_the_role_of_the_construct(template):
    role_id, _ = _only(template, "AWS::IAM::Role")
    _, function = _only(template, "AWS::Lambda::Function")

    assert function["Properties"]["Role"] == {"Fn::GetAtt": [role_id, "Arn"]}


def test_role_has_no_managed_policy(template):
    _, role = _only(template, "AWS::IAM::Role")

    assert "ManagedPolicyArns" not in role["Properties"]


def test_role_is_assumed_by_lambda_only(template):
    _, role = _only(template, "AWS::IAM::Role")

    statements = role["Properties"]["AssumeRolePolicyDocument"]["Statement"]

    assert statements == [
        {
            "Action": "sts:AssumeRole",
            "Effect": "Allow",
            "Principal": {"Service": "lambda.amazonaws.com"},
        }
    ]


def test_role_may_only_write_to_its_own_log_group(template):
    log_group_id, _ = _only(template, "AWS::Logs::LogGroup")
    _, policy = _only(template, "AWS::IAM::Policy")

    statements = policy["Properties"]["PolicyDocument"]["Statement"]

    assert len(statements) == 1
    assert statements[0]["Effect"] == "Allow"
    assert sorted(statements[0]["Action"]) == [
        "logs:CreateLogStream",
        "logs:PutLogEvents",
    ]
    assert statements[0]["Resource"] == {
        "Fn::GetAtt": [log_group_id, "Arn"]
    }


def test_construct_exposes_the_function_and_the_role(module_dir):
    app = cdk.App(context=NO_BUNDLING_CONTEXT)
    stack = cdk.Stack(app, "TestStack")

    construct = PythonLambda(stack, "Fn", source_dir=module_dir)

    assert construct.function.runtime.name == "python3.12"
    assert construct.function.role == construct.role


def _as_list(value: Any) -> list[Any]:
    """CloudFormation renders a single action as a string."""
    return value if isinstance(value, list) else [value]


def test_caller_can_add_a_statement_to_the_role(module_dir):
    app = cdk.App(context=NO_BUNDLING_CONTEXT)
    stack = cdk.Stack(app, "TestStack")
    construct = PythonLambda(stack, "Fn", source_dir=module_dir)

    construct.role.add_to_policy(
        iam.PolicyStatement(
            actions=["sqs:SendMessage"], resources=["arn:aws:sqs:::fake"]
        )
    )

    template = Template.from_stack(stack)
    _, policy = _only(template, "AWS::IAM::Policy")
    actions = [
        action
        for statement in policy["Properties"]["PolicyDocument"]["Statement"]
        for action in _as_list(statement["Action"])
    ]
    assert sorted(actions) == [
        "logs:CreateLogStream",
        "logs:PutLogEvents",
        "sqs:SendMessage",
    ]


class FakeRun:
    """Stands in for subprocess.run and records the calls."""

    def __init__(self) -> None:
        self.calls: list[tuple[list[str], dict[str, Any]]] = []

    def __call__(self, args: list[str], **kwargs: Any) -> None:
        self.calls.append((args, kwargs))


@pytest.fixture
def fake_run(monkeypatch) -> FakeRun:
    fake = FakeRun()
    monkeypatch.setattr("constructs.python_lambda.subprocess.run", fake)
    return fake


def _bundling_options() -> cdk.BundlingOptions:
    return cdk.BundlingOptions(
        image=cdk.DockerImage.from_registry("example.invalid/unused")
    )


def test_bundling_installs_requirements_for_the_lambda_platform(
    module_dir, tmp_path, fake_run
):
    output_dir = tmp_path / "out"
    output_dir.mkdir()

    bundled = LocalPipBundling(module_dir).try_bundle(
        str(output_dir), _bundling_options()
    )

    assert bundled is True
    assert fake_run.calls == [
        (
            [
                sys.executable,
                "-m",
                "pip",
                "install",
                "-r",
                str(module_dir / "requirements.txt"),
                "-t",
                str(output_dir),
                "--platform",
                "manylinux2014_x86_64",
                "--implementation",
                "cp",
                "--python-version",
                "3.12",
                "--only-binary=:all:",
                "--upgrade",
                "--no-compile",
            ],
            {"check": True},
        )
    ]


def test_bundling_copies_the_module_without_tests_docs_and_caches(
    module_dir, tmp_path, fake_run
):
    output_dir = tmp_path / "out"
    output_dir.mkdir()

    LocalPipBundling(module_dir).try_bundle(
        str(output_dir), _bundling_options()
    )

    copied = sorted(
        str(path.relative_to(output_dir)).replace("\\", "/")
        for path in output_dir.rglob("*")
    )
    assert copied == ["handler.py", "pkg", "pkg/helper.py"]


def test_bundling_raises_when_pip_fails(module_dir, tmp_path, monkeypatch):
    def failing_run(args, **kwargs):
        raise subprocess.CalledProcessError(1, args)

    monkeypatch.setattr(
        "constructs.python_lambda.subprocess.run", failing_run
    )

    with pytest.raises(subprocess.CalledProcessError):
        LocalPipBundling(module_dir).try_bundle(
            str(tmp_path), _bundling_options()
        )


def test_constructs_folder_does_not_shadow_the_constructs_package():
    from constructs import Construct
    from constructs.python_lambda import PythonLambda as Imported

    assert issubclass(Imported, Construct)
    assert Imported is PythonLambda
    assert not (
        Path(__file__).resolve().parents[1] / "constructs" / "__init__.py"
    ).exists()
