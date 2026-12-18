import json
from pathlib import Path
from typing import Any

import aws_cdk as cdk
import pytest
from aws_cdk.assertions import Template

from foundation_stack import FoundationStack
from frontend_stack import FrontendStack

FAKE_ACCOUNT = "123456789012"
FAKE_REGION = "eu-west-1"
NAME_PREFIX = "miniature-ai-dev"
FRONTEND_ORIGIN = "https://example.cloudfront.net"
DEPLOYMENT_TYPE = "Custom::CDKBucketDeployment"


def _build(dist_path: Path) -> tuple[FoundationStack, FrontendStack]:
    """Build the foundation stack and a frontend stack on its outputs."""
    app = cdk.App()
    env = cdk.Environment(account=FAKE_ACCOUNT, region=FAKE_REGION)
    foundation = FoundationStack(
        app,
        "test-foundation",
        name_prefix=NAME_PREFIX,
        env=env,
    )
    frontend = FrontendStack(
        app,
        "test-frontend",
        frontend_bucket=foundation.frontend_bucket,
        distribution=foundation.distribution,
        frontend_dist_path=str(dist_path),
        env=env,
    )
    return foundation, frontend


@pytest.fixture(scope="module")
def dist_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("dist")
    (path / "index.html").write_text("<html></html>", encoding="utf-8")
    return path


@pytest.fixture(scope="module")
def stacks(dist_path: Path) -> tuple[FoundationStack, FrontendStack]:
    return _build(dist_path)


@pytest.fixture(scope="module")
def deployment(
    stacks: tuple[FoundationStack, FrontendStack],
) -> dict[str, Any]:
    template = Template.from_stack(stacks[1])
    found = template.find_resources(DEPLOYMENT_TYPE)
    assert len(found) == 1, list(found)
    return next(iter(found.values()))["Properties"]


def _references(value: Any, logical_id_part: str) -> bool:
    """Tell whether a template value mentions a foundation resource."""
    return logical_id_part in json.dumps(value)


def test_deploys_to_the_frontend_bucket(
    deployment: dict[str, Any],
) -> None:
    assert _references(deployment["DestinationBucketName"], "FrontendBucket")


def test_invalidates_the_distribution_with_all_paths(
    deployment: dict[str, Any],
) -> None:
    assert _references(deployment["DistributionId"], "FrontendDistribution")
    assert deployment["DistributionPaths"] == ["/*"]


@pytest.mark.parametrize("other_bucket", ["UploadsBucket", "PaintBucket"])
def test_does_not_deploy_to_other_buckets(
    deployment: dict[str, Any], other_bucket: str
) -> None:
    assert not _references(deployment["DestinationBucketName"], other_bucket)


@pytest.fixture(scope="module")
def frontend_template(
    stacks: tuple[FoundationStack, FrontendStack],
) -> Template:
    return Template.from_stack(stacks[1])


def test_creates_one_unnamed_retained_log_group_for_thirty_days(
    frontend_template: Template,
) -> None:
    groups = frontend_template.find_resources("AWS::Logs::LogGroup")

    assert len(groups) == 1
    group = next(iter(groups.values()))
    assert group["Properties"]["RetentionInDays"] == 30
    assert "LogGroupName" not in group["Properties"]
    assert group["DeletionPolicy"] == "Retain"
    assert group["UpdateReplacePolicy"] == "Retain"


def test_helper_function_logs_to_the_log_group(
    frontend_template: Template,
) -> None:
    (group_id,) = frontend_template.find_resources("AWS::Logs::LogGroup")
    functions = frontend_template.find_resources("AWS::Lambda::Function")

    assert len(functions) == 1
    function = next(iter(functions.values()))
    assert function["Properties"]["LoggingConfig"]["LogGroup"] == {
        "Ref": group_id
    }


def test_has_no_log_group_that_keeps_logs_for_731_days(
    frontend_template: Template,
) -> None:
    groups = frontend_template.find_resources(
        "AWS::Logs::LogGroup", {"Properties": {"RetentionInDays": 731}}
    )

    assert groups == {}


def test_missing_dist_path_fails_synth(tmp_path: Path) -> None:
    with pytest.raises(Exception, match="Cannot find asset"):
        _build(tmp_path / "no-such-dist")


def test_foundation_does_not_depend_on_frontend(
    stacks: tuple[FoundationStack, FrontendStack],
) -> None:
    foundation, frontend = stacks
    assert frontend not in foundation.dependencies
