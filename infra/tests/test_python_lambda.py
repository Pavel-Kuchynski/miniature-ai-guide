import inspect
import subprocess
import sys
from pathlib import Path
from typing import Any

import aws_cdk as cdk
import pytest
from aws_cdk import aws_iam as iam
from aws_cdk import aws_logs as logs
from aws_cdk.assertions import Template

from constructs.python_lambda import (
    LocalPipBundling,
    PythonLambda,
    compute_asset_hash,
)

# An empty list skips bundling in every stack, so no test runs pip.
NO_BUNDLING_CONTEXT = {"aws:cdk:bundling-stacks": []}
FAKE_ENVIRONMENT = {"JOBS_TABLE_NAME": "fake-jobs", "FAKE_FLAG": "on"}
LOG_ACTIONS = ["logs:CreateLogStream", "logs:PutLogEvents"]


def _shared_group(stack: cdk.Stack) -> logs.LogGroup:
    """Stand-in for the one log group of the foundation stack."""
    return logs.LogGroup(stack, "SharedLogs")


def _lambda(
    stack: cdk.Stack, source_dir: Path, **kwargs: Any
) -> PythonLambda:
    """Build a PythonLambda with the shared group and a log level."""
    if "log_group" not in kwargs:
        kwargs["log_group"] = _shared_group(stack)
    kwargs.setdefault("log_level", "INFO")
    return PythonLambda(stack, "Fn", source_dir=source_dir, **kwargs)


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
def shared_dir(tmp_path: Path) -> Path:
    """A shared package folder with files that must and must not ship."""
    package = tmp_path / "_shared" / "miniature_logging"
    (package / "tests").mkdir(parents=True)
    (package / "tests" / "test_logging.py").write_text("")
    (package / "__pycache__").mkdir()
    (package / "__pycache__" / "configure.cpython-312.pyc").write_bytes(b"")
    (package / "__init__.py").write_text("")
    (package / "configure.py").write_text("LEVEL = 1\n")
    (package / "README.md").write_text("# Shared\n")
    return package


@pytest.fixture
def template(module_dir: Path) -> Template:
    app = cdk.App(context=NO_BUNDLING_CONTEXT)
    stack = cdk.Stack(
        app,
        "TestStack",
        env=cdk.Environment(account="123456789012", region="eu-west-1"),
    )
    _lambda(stack, module_dir, environment=FAKE_ENVIRONMENT)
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
    _lambda(stack, module_dir, timeout_seconds=900)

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

    assert variables == {**FAKE_ENVIRONMENT, "LOG_LEVEL": "INFO"}


def test_function_defaults_to_only_the_log_level_variable(module_dir):
    app = cdk.App(context=NO_BUNDLING_CONTEXT)
    stack = cdk.Stack(app, "TestStack")
    _lambda(stack, module_dir, log_level="DEBUG")

    template = Template.from_stack(stack)

    _, function = _only(template, "AWS::Lambda::Function")
    variables = function["Properties"]["Environment"]["Variables"]
    assert variables == {"LOG_LEVEL": "DEBUG"}


def test_log_level_of_the_construct_wins_over_the_caller_environment(
    module_dir,
):
    app = cdk.App(context=NO_BUNDLING_CONTEXT)
    stack = cdk.Stack(app, "TestStack")
    _lambda(
        stack,
        module_dir,
        environment={"LOG_LEVEL": "DEBUG", "FAKE_FLAG": "on"},
        log_level="ERROR",
    )

    template = Template.from_stack(stack)

    _, function = _only(template, "AWS::Lambda::Function")
    variables = function["Properties"]["Environment"]["Variables"]
    assert variables == {"LOG_LEVEL": "ERROR", "FAKE_FLAG": "on"}


def test_log_group_and_log_level_are_required_keywords():
    parameters = inspect.signature(PythonLambda.__init__).parameters

    for name in ("log_group", "log_level"):
        assert parameters[name].kind is inspect.Parameter.KEYWORD_ONLY
        assert parameters[name].default is inspect.Parameter.empty
    assert (
        parameters["shared_package_dir"].kind
        is inspect.Parameter.KEYWORD_ONLY
    )


def test_construct_creates_no_log_group_of_its_own(template):
    # The only group is the one the test passed in.
    log_group_id, _ = _only(template, "AWS::Logs::LogGroup")

    assert log_group_id.startswith("SharedLogs")


def test_function_writes_to_the_log_group_passed_in(template):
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


def test_role_may_only_write_to_the_log_group_passed_in(template):
    log_group_id, _ = _only(template, "AWS::Logs::LogGroup")
    _, policy = _only(template, "AWS::IAM::Policy")

    statements = policy["Properties"]["PolicyDocument"]["Statement"]

    assert len(statements) == 1
    assert statements[0]["Effect"] == "Allow"
    assert sorted(statements[0]["Action"]) == LOG_ACTIONS
    assert statements[0]["Resource"] == {
        "Fn::GetAtt": [log_group_id, "Arn"]
    }


def test_role_has_no_logs_write_on_any_other_log_group(module_dir):
    # Out of scope: an access-log group next to the shared one.
    app = cdk.App(context=NO_BUNDLING_CONTEXT)
    stack = cdk.Stack(app, "TestStack")
    logs.LogGroup(stack, "AccessLogs")
    _lambda(stack, module_dir)

    template = Template.from_stack(stack)

    groups = template.find_resources("AWS::Logs::LogGroup")
    shared_id = next(i for i in groups if i.startswith("SharedLogs"))
    _, policy = _only(template, "AWS::IAM::Policy")
    resources = [
        statement["Resource"]
        for statement in policy["Properties"]["PolicyDocument"]["Statement"]
        if any(a.startswith("logs:") for a in _as_list(statement["Action"]))
    ]
    assert resources == [{"Fn::GetAtt": [shared_id, "Arn"]}]


def test_construct_exposes_the_function_and_the_role(module_dir):
    app = cdk.App(context=NO_BUNDLING_CONTEXT)
    stack = cdk.Stack(app, "TestStack")

    group = _shared_group(stack)

    construct = _lambda(stack, module_dir, log_group=group)

    assert construct.function.runtime.name == "python3.12"
    assert construct.function.role == construct.role
    assert construct.log_group is group


def _as_list(value: Any) -> list[Any]:
    """CloudFormation renders a single action as a string."""
    return value if isinstance(value, list) else [value]


def test_caller_can_add_a_statement_to_the_role(module_dir):
    app = cdk.App(context=NO_BUNDLING_CONTEXT)
    stack = cdk.Stack(app, "TestStack")
    construct = _lambda(stack, module_dir)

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
    module_dir, shared_dir, tmp_path, fake_run
):
    output_dir = tmp_path / "out"
    output_dir.mkdir()

    bundled = LocalPipBundling(module_dir, shared_dir).try_bundle(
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
    module_dir, shared_dir, tmp_path, fake_run
):
    output_dir = tmp_path / "out"
    output_dir.mkdir()

    LocalPipBundling(module_dir, shared_dir).try_bundle(
        str(output_dir), _bundling_options()
    )

    assert _copied(output_dir) == [
        "handler.py",
        "miniature_logging",
        "miniature_logging/__init__.py",
        "miniature_logging/configure.py",
        "pkg",
        "pkg/helper.py",
    ]


def test_bundling_puts_miniature_logging_in_the_asset_root(
    module_dir, shared_dir, tmp_path, fake_run
):
    output_dir = tmp_path / "out"
    output_dir.mkdir()

    LocalPipBundling(module_dir, shared_dir).try_bundle(
        str(output_dir), _bundling_options()
    )

    assert (
        output_dir / "miniature_logging" / "configure.py"
    ).read_text() == "LEVEL = 1\n"


def test_bundling_uses_the_repository_shared_package_by_default():
    bundling = LocalPipBundling(Path("fake_module"))

    default_dir = bundling._shared_package_dir

    assert default_dir == (
        Path(__file__).resolve().parents[2]
        / "backend"
        / "_shared"
        / "miniature_logging"
    )
    assert (default_dir / "__init__.py").is_file()


def _copied(root: Path) -> list[str]:
    return sorted(
        str(path.relative_to(root)).replace("\\", "/")
        for path in root.rglob("*")
    )


def test_bundling_raises_when_pip_fails(
    module_dir, shared_dir, tmp_path, monkeypatch
):
    def failing_run(args, **kwargs):
        raise subprocess.CalledProcessError(1, args)

    monkeypatch.setattr(
        "constructs.python_lambda.subprocess.run", failing_run
    )

    with pytest.raises(subprocess.CalledProcessError):
        LocalPipBundling(module_dir, shared_dir).try_bundle(
            str(tmp_path), _bundling_options()
        )


def test_asset_hash_is_stable_for_the_same_inputs(module_dir, shared_dir):
    first = compute_asset_hash(module_dir, shared_dir)
    second = compute_asset_hash(module_dir, shared_dir)

    assert first == second
    assert len(first) == 64


def test_asset_hash_changes_when_a_shared_file_changes(
    module_dir, shared_dir
):
    before = compute_asset_hash(module_dir, shared_dir)

    (shared_dir / "configure.py").write_text("LEVEL = 2\n")

    assert compute_asset_hash(module_dir, shared_dir) != before


def test_asset_hash_changes_when_a_module_file_changes(
    module_dir, shared_dir
):
    before = compute_asset_hash(module_dir, shared_dir)

    (module_dir / "handler.py").write_text("CHANGED = 1\n")

    assert compute_asset_hash(module_dir, shared_dir) != before


@pytest.mark.parametrize("folder", ["module", "shared"])
@pytest.mark.parametrize("excluded", ["tests", "__pycache__"])
def test_asset_hash_ignores_edits_in_excluded_folders(
    module_dir, shared_dir, folder, excluded
):
    root = module_dir if folder == "module" else shared_dir
    before = compute_asset_hash(module_dir, shared_dir)

    (root / excluded / "extra.txt").write_text("edited")
    (root / excluded / "extra.txt").write_text("edited again")

    assert compute_asset_hash(module_dir, shared_dir) == before


def test_hash_changes_when_requirements_txt_changes(
    module_dir, shared_dir
):
    before = compute_asset_hash(module_dir, shared_dir)

    (module_dir / "requirements.txt").write_text("boto3>=1.35.0\n")

    assert compute_asset_hash(module_dir, shared_dir) != before


def test_hash_ignores_requirements_dev_txt(module_dir, shared_dir):
    before = compute_asset_hash(module_dir, shared_dir)

    (module_dir / "requirements-dev.txt").write_text("pytest\nmoto\n")

    assert compute_asset_hash(module_dir, shared_dir) == before


def test_asset_hash_changes_when_a_file_is_renamed(module_dir, shared_dir):
    before = compute_asset_hash(module_dir, shared_dir)

    (shared_dir / "configure.py").rename(shared_dir / "setup_log.py")

    assert compute_asset_hash(module_dir, shared_dir) != before


def test_function_asset_gets_the_hash_of_module_and_shared_package(
    module_dir, shared_dir, monkeypatch
):
    # With bundling skipped the CDK ignores a custom hash, so check
    # what the construct hands to Code.from_asset.
    from aws_cdk import aws_lambda as lambda_

    original = lambda_.Code.from_asset
    seen: list[str] = []

    def recording_from_asset(path, **kwargs):
        seen.append(kwargs["asset_hash"])
        return original(path, **kwargs)

    monkeypatch.setattr(lambda_.Code, "from_asset", recording_from_asset)
    app = cdk.App(context=NO_BUNDLING_CONTEXT)
    stack = cdk.Stack(app, "TestStack")

    _lambda(stack, module_dir, shared_package_dir=shared_dir)

    assert seen == [compute_asset_hash(module_dir, shared_dir)]
