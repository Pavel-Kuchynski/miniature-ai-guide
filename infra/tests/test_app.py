import base64
import gzip
import json
from pathlib import Path

import aws_cdk as cdk
import pytest
from aws_cdk import aws_s3

from app import build_app

FAKE_ACCOUNT = "123456789012"
FAKE_REGION = "eu-west-1"
# The empty list skips bundling, so no test runs pip.
DEV_CONTEXT = {"stage": "dev", "aws:cdk:bundling-stacks": []}
NAG_CONTEXT = {
    **DEV_CONTEXT,
    # Keep the assembly available for assertions when a finding is reported.
    "@aws-cdk/core:failSynthOnValidationErrors": False,
    "aws:cdk:version-reporting": True,
}
NAG_ANALYTICS_ENTRY = "0.0.0!policyValidation.AwsSolutions"


@pytest.fixture
def dist_path(tmp_path):
    path = tmp_path / "dist"
    path.mkdir()
    (path / "index.html").write_text("<html></html>", encoding="utf-8")
    return path


@pytest.fixture(autouse=True)
def fake_environment(monkeypatch):
    monkeypatch.delenv("CDK_NAG", raising=False)
    monkeypatch.setenv("AWS_ACCOUNT_ID", FAKE_ACCOUNT)
    monkeypatch.setenv("AWS_REGION", FAKE_REGION)
    monkeypatch.setenv("FRONTEND_ORIGIN", "https://example.cloudfront.net")
    monkeypatch.setenv("COGNITO_USER_POOL_ID", "eu-west-1_Placeholder")
    monkeypatch.setenv("COGNITO_CLIENT_ID", "placeholderclientid")
    monkeypatch.setenv("OPENAI_SECRET_NAME", "placeholder-secret-name")


def test_build_app_creates_all_stacks_when_stage_is_dev(dist_path):
    app = build_app(DEV_CONTEXT, dist_path)

    stacks = app.synth().stacks

    assert [stack.stack_name for stack in stacks] == [
        "miniature-ai-dev-foundation",
        "miniature-ai-dev-api",
        "miniature-ai-dev-frontend",
        "miniature-ai-dev-websocket-api",
        "miniature-ai-dev-pipeline",
        "miniature-ai-dev-monitoring",
    ]
    for stack in stacks:
        assert stack.environment.account == FAKE_ACCOUNT
        assert stack.environment.region == FAKE_REGION


def test_build_app_makes_the_api_stack_depend_on_the_foundation_stack(dist_path):
    app = build_app(DEV_CONTEXT, dist_path)

    api_stack = app.synth().get_stack_by_name("miniature-ai-dev-api")

    dependency_ids = [d.id for d in api_stack.dependencies]
    assert "miniature-ai-dev-foundation" in dependency_ids


def test_build_app_makes_the_websocket_api_stack_depend_on_the_foundation_stack(dist_path):
    app = build_app(DEV_CONTEXT, dist_path)

    websocket_api_stack = app.synth().get_stack_by_name(
        "miniature-ai-dev-websocket-api"
    )

    dependency_ids = [d.id for d in websocket_api_stack.dependencies]
    assert "miniature-ai-dev-foundation" in dependency_ids


def test_build_app_makes_the_pipeline_stack_depend_on_the_foundation_and_websocket_stacks(dist_path):
    app = build_app(DEV_CONTEXT, dist_path)

    pipeline_stack = app.synth().get_stack_by_name(
        "miniature-ai-dev-pipeline"
    )

    dependency_ids = [d.id for d in pipeline_stack.dependencies]
    assert "miniature-ai-dev-foundation" in dependency_ids
    assert "miniature-ai-dev-websocket-api" in dependency_ids


def test_build_app_makes_the_monitoring_stack_depend_on_the_foundation_and_pipeline_stacks(dist_path):
    app = build_app(DEV_CONTEXT, dist_path)

    monitoring_stack = app.synth().get_stack_by_name(
        "miniature-ai-dev-monitoring"
    )

    dependency_ids = [d.id for d in monitoring_stack.dependencies]
    assert "miniature-ai-dev-foundation" in dependency_ids
    assert "miniature-ai-dev-pipeline" in dependency_ids


def test_build_app_creates_ten_alarms_in_the_monitoring_stack(dist_path):
    app = build_app(DEV_CONTEXT, dist_path)

    template = app.synth().get_stack_by_name(
        "miniature-ai-dev-monitoring"
    ).template

    alarms = [
        resource
        for resource in template["Resources"].values()
        if resource["Type"] == "AWS::CloudWatch::Alarm"
    ]
    assert len(alarms) == 10


LAMBDA_STACKS = [
    "miniature-ai-dev-api",
    "miniature-ai-dev-websocket-api",
    "miniature-ai-dev-pipeline",
]


def _resources(stack, resource_type):
    return {
        logical_id: resource
        for logical_id, resource in stack.template["Resources"].items()
        if resource["Type"] == resource_type
    }


def _lambda_functions(assembly):
    return [
        function
        for name in LAMBDA_STACKS
        for function in _resources(
            assembly.get_stack_by_name(name), "AWS::Lambda::Function"
        ).values()
    ]


def test_build_app_has_no_log_group_that_keeps_logs_for_731_days(dist_path):
    assembly = build_app(DEV_CONTEXT, dist_path).synth()

    long_retention = {
        stack.stack_name: logical_id
        for stack in assembly.stacks
        for logical_id, resource in _resources(
            stack, "AWS::Logs::LogGroup"
        ).items()
        if resource["Properties"].get("RetentionInDays") == 731
    }

    assert long_retention == {}


def test_build_app_has_helper_log_groups_in_foundation_and_frontend_stacks(
    dist_path,
):
    assembly = build_app(DEV_CONTEXT, dist_path).synth()

    counts = {
        stack.stack_name: len(_resources(stack, "AWS::Logs::LogGroup"))
        for stack in assembly.stacks
    }

    assert counts == {
        "miniature-ai-dev-foundation": 2,
        "miniature-ai-dev-api": 1,
        "miniature-ai-dev-frontend": 1,
        "miniature-ai-dev-websocket-api": 1,
        "miniature-ai-dev-pipeline": 0,
        "miniature-ai-dev-monitoring": 0,
    }


def test_build_app_points_all_eight_functions_at_the_shared_log_group(
    dist_path,
):
    assembly = build_app(DEV_CONTEXT, dist_path).synth()
    foundation = assembly.get_stack_by_name("miniature-ai-dev-foundation")
    (group_id,) = [
        logical_id
        for logical_id in _resources(foundation, "AWS::Logs::LogGroup")
        if logical_id.startswith("LambdaLogGroup")
    ]
    exports = [
        output["Export"]["Name"]
        for output in foundation.template["Outputs"].values()
        if output["Value"] == {"Ref": group_id}
    ]
    assert len(exports) == 1

    functions = _lambda_functions(assembly)

    assert len(functions) == 8
    for function in functions:
        logging_config = function["Properties"]["LoggingConfig"]
        assert logging_config["LogGroup"] == {"Fn::ImportValue": exports[0]}


def test_build_app_gives_all_eight_functions_the_default_log_level(
    dist_path,
):
    assembly = build_app(DEV_CONTEXT, dist_path).synth()

    functions = _lambda_functions(assembly)

    assert len(functions) == 8
    for function in functions:
        variables = function["Properties"]["Environment"]["Variables"]
        assert variables["LOG_LEVEL"] == "INFO"


def test_build_app_passes_the_log_level_variable_to_all_functions(
    dist_path, monkeypatch
):
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")
    assembly = build_app(DEV_CONTEXT, dist_path).synth()

    functions = _lambda_functions(assembly)

    assert len(functions) == 8
    for function in functions:
        variables = function["Properties"]["Environment"]["Variables"]
        assert variables["LOG_LEVEL"] == "DEBUG"


def test_build_app_passes_the_cognito_ids_to_the_authorizer(dist_path):
    app = build_app(DEV_CONTEXT, dist_path)

    resources = (
        app.synth()
        .get_stack_by_name("miniature-ai-dev-api")
        .template["Resources"]
        .values()
    )

    configurations = [
        r["Properties"]["JwtConfiguration"]
        for r in resources
        if r["Type"] == "AWS::ApiGatewayV2::Authorizer"
    ]
    assert configurations == [
        {
            "Audience": ["placeholderclientid"],
            "Issuer": (
                "https://cognito-idp.eu-west-1.amazonaws.com/"
                "eu-west-1_Placeholder"
            ),
        }
    ]


def test_build_app_names_resources_from_stage_and_allows_the_distribution(
    dist_path,
):
    app = build_app(DEV_CONTEXT, dist_path)

    resources = (
        app.synth()
        .get_stack_by_name("miniature-ai-dev-foundation")
        .template["Resources"]
        .values()
    )

    table_names = [
        r["Properties"]["TableName"]
        for r in resources
        if r["Type"] == "AWS::DynamoDB::Table"
    ]
    uploads_origins = [
        rule["AllowedOrigins"]
        for r in resources
        if r["Type"] == "AWS::S3::Bucket"
        and r["Properties"]["BucketName"] == "miniature-ai-dev-uploads"
        for rule in r["Properties"]["CorsConfiguration"]["CorsRules"]
    ]
    assert table_names == ["miniature-ai-dev-jobs"]
    assert len(uploads_origins) == 1
    assert len(uploads_origins[0]) == 2
    assert uploads_origins[0][0] == "http://localhost:5173"
    # The second origin is the CloudFront distribution of the foundation
    # stack: "https://" plus its domain name.
    prefix, domain = uploads_origins[0][1]["Fn::Join"][1]
    assert prefix == "https://"
    assert domain["Fn::GetAtt"][1] == "DomainName"


def test_build_app_makes_the_frontend_stack_depend_on_the_foundation_stack(
    dist_path,
):
    app = build_app(DEV_CONTEXT, dist_path)

    frontend_stack = app.synth().get_stack_by_name(
        "miniature-ai-dev-frontend"
    )

    dependency_ids = [d.id for d in frontend_stack.dependencies]
    assert "miniature-ai-dev-foundation" in dependency_ids


def test_build_app_keeps_the_foundation_stack_free_of_dependencies(
    dist_path,
):
    app = build_app(DEV_CONTEXT, dist_path)

    foundation_stack = app.synth().get_stack_by_name(
        "miniature-ai-dev-foundation"
    )

    # The only dependency is the asset artifact of the stack itself.
    dependency_ids = [d.id for d in foundation_stack.dependencies]
    assert dependency_ids == ["miniature-ai-dev-foundation.assets"]


def test_build_app_allows_the_distribution_origin_in_the_api_cors(dist_path):
    app = build_app(DEV_CONTEXT, dist_path)
    synthesised = app.synth()

    api_resources = (
        synthesised.get_stack_by_name("miniature-ai-dev-api")
        .template["Resources"]
        .values()
    )
    foundation_resources = (
        synthesised.get_stack_by_name("miniature-ai-dev-foundation")
        .template["Resources"]
        .values()
    )

    api_origins = [
        r["Properties"]["CorsConfiguration"]["AllowOrigins"]
        for r in api_resources
        if r["Type"] == "AWS::ApiGatewayV2::Api"
    ]
    uploads_origins = [
        rule["AllowedOrigins"]
        for r in foundation_resources
        if r["Type"] == "AWS::S3::Bucket"
        and r["Properties"]["BucketName"] == "miniature-ai-dev-uploads"
        for rule in r["Properties"]["CorsConfiguration"]["CorsRules"]
    ]
    assert len(api_origins) == 1
    assert len(api_origins[0]) == 2
    assert api_origins[0][0] == "http://localhost:5173"
    # The full origin is "https://" plus the domain of the foundation
    # distribution, imported across stacks; the bucket CORS builds the
    # same string from the domain attribute of the distribution.
    prefix, domain = api_origins[0][1]["Fn::Join"][1]
    assert prefix == "https://"
    export_name = domain["Fn::ImportValue"]
    assert export_name.startswith("miniature-ai-dev-foundation:")
    assert "FrontendDistribution" in export_name
    assert "DomainName" in export_name
    assert uploads_origins[0][1]["Fn::Join"][1][0] == "https://"
    assert uploads_origins[0][1]["Fn::Join"][1][1]["Fn::GetAtt"][1] == (
        "DomainName"
    )


def test_build_app_keeps_the_origins_unique_when_frontend_origin_is_the_distribution(
    dist_path, monkeypatch
):
    # Regression: FRONTEND_ORIGIN used to be added next to the origin of
    # the distribution. Once the variable held the live CloudFront
    # origin, CloudFormation rejected the duplicate in the CORS rules.
    monkeypatch.setenv("FRONTEND_ORIGIN", "https://d111111abcdef8.cloudfront.net")
    app = build_app(DEV_CONTEXT, dist_path)
    synthesised = app.synth()

    origin_lists = []
    for stack_name in ("miniature-ai-dev-foundation", "miniature-ai-dev-api"):
        for resource in (
            synthesised.get_stack_by_name(stack_name)
            .template["Resources"]
            .values()
        ):
            if resource["Type"] == "AWS::S3::Bucket":
                for rule in resource["Properties"].get(
                    "CorsConfiguration", {}
                ).get("CorsRules", []):
                    origin_lists.append(rule["AllowedOrigins"])
            elif resource["Type"] == "AWS::ApiGatewayV2::Api":
                origin_lists.append(
                    resource["Properties"]["CorsConfiguration"]["AllowOrigins"]
                )

    assert len(origin_lists) == 3
    for origins in origin_lists:
        assert "https://d111111abcdef8.cloudfront.net" not in origins
        assert len(origins) == 2


def test_build_app_fails_the_synth_when_the_dist_folder_is_missing(tmp_path):
    with pytest.raises(RuntimeError, match="Cannot find asset"):
        build_app(DEV_CONTEXT, tmp_path / "no-such-dist").synth()


def test_build_app_raises_when_stage_is_not_set(dist_path):
    with pytest.raises(ValueError, match="dev"):
        build_app({}, dist_path)


def _aws_solutions_reports(assembly_dir):
    report_path = Path(assembly_dir) / "validation-report.json"
    if not report_path.exists():
        return []
    report = json.loads(report_path.read_text(encoding="utf-8"))
    return [
        plugin for plugin in report["pluginReports"]
        if plugin["pluginName"] == "AwsSolutions"
    ]


@pytest.mark.parametrize("switch", [None, "0", "true"])
def test_build_app_skips_cdk_nag_without_exact_opt_in(
    dist_path, monkeypatch, switch,
):
    if switch is not None:
        monkeypatch.setenv("CDK_NAG", switch)

    assembly = build_app(NAG_CONTEXT, dist_path).synth()

    assert _aws_solutions_reports(assembly.directory) == []


def test_build_app_reports_a_cdk_nag_finding_when_the_switch_is_one(
    dist_path, monkeypatch,
):
    monkeypatch.setenv("CDK_NAG", "1")
    app = build_app(NAG_CONTEXT, dist_path)
    probe_stack = cdk.Stack(app, "NagProbe")
    aws_s3.Bucket(
        probe_stack,
        "BucketWithoutAccessLogging",
        block_public_access=aws_s3.BlockPublicAccess.BLOCK_ALL,
        enforce_ssl=True,
    )

    assembly = app.synth()

    [plugin] = _aws_solutions_reports(assembly.directory)
    assert plugin["conclusion"] == "failure"
    assert any(
        violation["ruleName"] == "AwsSolutions-S1"
        and violation["severity"] == "error"
        and any(
            resource["constructPath"].lstrip("/")
            == "NagProbe/BucketWithoutAccessLogging/Resource"
            for resource in violation["violatingConstructs"]
        )
        for violation in plugin["violations"]
    )


def _pop_cdk_analytics(template):
    analytics = template["Resources"]["CDKMetadata"]["Properties"].pop(
        "Analytics",
    )
    version, encoding, payload = analytics.split(":")
    assert (version, encoding) == ("v2", "deflate64")
    return gzip.decompress(base64.b64decode(payload)).decode().split(",")


def test_cdk_nag_changes_only_the_template_analytics_entry(
    dist_path, monkeypatch,
):
    plain = build_app(NAG_CONTEXT, dist_path).synth()
    monkeypatch.setenv("CDK_NAG", "1")
    checked = build_app(NAG_CONTEXT, dist_path).synth()

    assert {stack.stack_name for stack in plain.stacks} == {
        stack.stack_name for stack in checked.stacks
    }
    for stack in plain.stacks:
        plain_template = stack.template
        checked_template = checked.get_stack_by_name(stack.stack_name).template
        plain_entries = _pop_cdk_analytics(plain_template)
        checked_entries = _pop_cdk_analytics(checked_template)

        assert NAG_ANALYTICS_ENTRY not in plain_entries
        assert checked_entries.count(NAG_ANALYTICS_ENTRY) == 1
        checked_entries.remove(NAG_ANALYTICS_ENTRY)
        assert checked_entries == plain_entries
        assert checked_template == plain_template
