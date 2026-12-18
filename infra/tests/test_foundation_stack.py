import hashlib
import re
from pathlib import Path
from typing import Any

import aws_cdk as cdk
import pytest
from aws_cdk.assertions import Template

from foundation_stack import FoundationStack

FAKE_ACCOUNT = "123456789012"
FAKE_REGION = "eu-west-1"
NAME_PREFIX = "miniature-ai-dev"
FRONTEND_ORIGIN = "https://example.cloudfront.net"
LOCAL_ORIGIN = "http://localhost:5173"
CLOUDFRONT_PRINCIPAL = "cloudfront.amazonaws.com"

TABLE_NAME = f"{NAME_PREFIX}-jobs"
UPLOADS_BUCKET = f"{NAME_PREFIX}-uploads"
PAINT_BUCKET = f"{NAME_PREFIX}-paint"
STATIC_BUCKET = f"{NAME_PREFIX}-static"
FRONTEND_BUCKET = f"{NAME_PREFIX}-frontend"
BUCKET_NAMES = [UPLOADS_BUCKET, PAINT_BUCKET, STATIC_BUCKET, FRONTEND_BUCKET]
MAIN_QUEUE_NAMES = [
    f"{NAME_PREFIX}-paint",
    f"{NAME_PREFIX}-guide-creation",
    f"{NAME_PREFIX}-result",
]
DLQ_NAMES = [f"{name}-dlq" for name in MAIN_QUEUE_NAMES]

CONSUMER_TIMEOUT_SECONDS = 600
FOURTEEN_DAYS_SECONDS = 14 * 24 * 60 * 60

# Names of the resources that already exist in the account.
EXISTING_NAMES = {"MiniatureGuideJobs"}
EXISTING_NAME_PREFIXES = ("miniature_guide_", "miniature-ai-guide-")

ASSETS_DIR = Path(__file__).resolve().parent.parent / "assets"
# The keys the backend reads from the static bucket.
SEED_KEYS = [
    "prompts/paint_images_prompt.txt",
    "prompts/miniature-photo-to-rgb-prompt.md",
    "vallejo/vallejo_colors.csv",
]
# Size and MD5 of the CSV in the original bucket (CRLF line endings).
VALLEJO_CSV_KEY = "vallejo/vallejo_colors.csv"
VALLEJO_CSV_SIZE_BYTES = 9296
VALLEJO_CSV_MD5 = "cb3ab0830fdcf85f933c12a62f3bc035"


@pytest.fixture(scope="module")
def template() -> Template:
    app = cdk.App()
    stack = FoundationStack(
        app,
        "test-foundation",
        name_prefix=NAME_PREFIX,
        env=cdk.Environment(account=FAKE_ACCOUNT, region=FAKE_REGION),
    )
    return Template.from_stack(stack)


def _find_by_name(
    template: Template, resource_type: str, name_property: str, name: str
) -> tuple[str, dict[str, Any]]:
    """Return the logical id and definition of the resource with a name."""
    found = template.find_resources(
        resource_type, {"Properties": {name_property: name}}
    )
    assert len(found) == 1, f"{resource_type} named {name!r}: {list(found)}"
    return next(iter(found.items()))


def _bucket(template: Template, name: str) -> tuple[str, dict[str, Any]]:
    return _find_by_name(template, "AWS::S3::Bucket", "BucketName", name)


def _queue(template: Template, name: str) -> tuple[str, dict[str, Any]]:
    return _find_by_name(template, "AWS::SQS::Queue", "QueueName", name)


def _distribution(template: Template) -> tuple[str, dict[str, Any]]:
    found = template.find_resources("AWS::CloudFront::Distribution")
    assert len(found) == 1, list(found)
    return next(iter(found.items()))


def _distribution_origin(template: Template) -> dict[str, Any]:
    """Return the CloudFormation form of `https://<distribution domain>`."""
    distribution_id, _ = _distribution(template)
    return {
        "Fn::Join": [
            "",
            ["https://", {"Fn::GetAtt": [distribution_id, "DomainName"]}],
        ]
    }


def _frontend_policy_statements(template: Template) -> list[dict[str, Any]]:
    bucket_id, _ = _bucket(template, FRONTEND_BUCKET)
    policies = template.find_resources(
        "AWS::S3::BucketPolicy",
        {"Properties": {"Bucket": {"Ref": bucket_id}}},
    )
    assert len(policies) == 1
    policy = next(iter(policies.values()))
    return policy["Properties"]["PolicyDocument"]["Statement"]


def _table(template: Template) -> dict[str, Any]:
    tables = template.find_resources("AWS::DynamoDB::Table")
    assert len(tables) == 1
    return next(iter(tables.values()))


def _all_resource_names(template: Template) -> list[str]:
    tables = template.find_resources("AWS::DynamoDB::Table").values()
    buckets = template.find_resources("AWS::S3::Bucket").values()
    queues = template.find_resources("AWS::SQS::Queue").values()
    return (
        [r["Properties"]["TableName"] for r in tables]
        + [r["Properties"]["BucketName"] for r in buckets]
        + [r["Properties"]["QueueName"] for r in queues]
    )


def test_table_has_job_id_as_only_key(template):
    properties = _table(template)["Properties"]

    assert properties["KeySchema"] == [
        {"AttributeName": "jobId", "KeyType": "HASH"}
    ]


def test_table_is_named_from_the_prefix(template):
    assert _table(template)["Properties"]["TableName"] == TABLE_NAME


def test_table_has_keys_only_connection_id_index(template):
    properties = _table(template)["Properties"]

    assert properties["GlobalSecondaryIndexes"] == [
        {
            "IndexName": "connectionId-index",
            "KeySchema": [
                {"AttributeName": "connectionId", "KeyType": "HASH"}
            ],
            "Projection": {"ProjectionType": "KEYS_ONLY"},
        }
    ]


def test_table_declares_string_attributes_for_all_keys(template):
    properties = _table(template)["Properties"]

    assert sorted(properties["AttributeDefinitions"], key=str) == [
        {"AttributeName": "connectionId", "AttributeType": "S"},
        {"AttributeName": "jobId", "AttributeType": "S"},
    ]


def test_table_expires_items_by_the_ttl_attribute(template):
    properties = _table(template)["Properties"]

    assert properties["TimeToLiveSpecification"] == {
        "AttributeName": "ttl",
        "Enabled": True,
    }


def test_table_is_billed_per_request(template):
    properties = _table(template)["Properties"]

    assert properties["BillingMode"] == "PAY_PER_REQUEST"


def test_table_has_point_in_time_recovery_enabled(template):
    properties = _table(template)["Properties"]

    assert properties["PointInTimeRecoverySpecification"] == {
        "PointInTimeRecoveryEnabled": True
    }


def test_table_is_retained_on_delete_and_replace(template):
    table = _table(template)

    assert table["DeletionPolicy"] == "Retain"
    assert table["UpdateReplacePolicy"] == "Retain"


def test_stack_has_exactly_the_four_buckets(template):
    buckets = template.find_resources("AWS::S3::Bucket")

    names = [b["Properties"]["BucketName"] for b in buckets.values()]

    assert sorted(names) == sorted(BUCKET_NAMES)


@pytest.mark.parametrize("name", BUCKET_NAMES)
def test_bucket_blocks_all_public_access(template, name):
    _, bucket = _bucket(template, name)

    assert bucket["Properties"]["PublicAccessBlockConfiguration"] == {
        "BlockPublicAcls": True,
        "BlockPublicPolicy": True,
        "IgnorePublicAcls": True,
        "RestrictPublicBuckets": True,
    }


@pytest.mark.parametrize("name", BUCKET_NAMES)
def test_bucket_is_encrypted_with_s3_managed_keys(template, name):
    _, bucket = _bucket(template, name)

    encryption = bucket["Properties"]["BucketEncryption"]
    rules = encryption["ServerSideEncryptionConfiguration"]
    assert [
        rule["ServerSideEncryptionByDefault"]["SSEAlgorithm"] for rule in rules
    ] == ["AES256"]


@pytest.mark.parametrize("name", BUCKET_NAMES)
def test_bucket_is_retained_on_delete_and_replace(template, name):
    _, bucket = _bucket(template, name)

    assert bucket["DeletionPolicy"] == "Retain"
    assert bucket["UpdateReplacePolicy"] == "Retain"


@pytest.mark.parametrize("name", BUCKET_NAMES)
def test_bucket_denies_requests_without_tls(template, name):
    bucket_id, _ = _bucket(template, name)
    policies = template.find_resources(
        "AWS::S3::BucketPolicy",
        {"Properties": {"Bucket": {"Ref": bucket_id}}},
    )

    assert len(policies) == 1
    statements = next(iter(policies.values()))["Properties"]["PolicyDocument"][
        "Statement"
    ]
    assert [
        statement
        for statement in statements
        if statement["Effect"] == "Deny"
        and statement.get("Condition")
        == {"Bool": {"aws:SecureTransport": "false"}}
    ]


def test_bucket_policies_exist_only_for_the_four_buckets(template):
    template.resource_count_is("AWS::S3::BucketPolicy", 4)


@pytest.mark.parametrize(
    ("name", "expected_rules"),
    [
        (UPLOADS_BUCKET, [{"ExpirationInDays": 1, "Status": "Enabled"}]),
        (PAINT_BUCKET, [{"ExpirationInDays": 3, "Status": "Enabled"}]),
        (STATIC_BUCKET, None),
        (FRONTEND_BUCKET, None),
    ],
)
def test_bucket_lifecycle_expires_only_uploads_and_paint(
    template, name, expected_rules
):
    _, bucket = _bucket(template, name)

    configuration = bucket["Properties"].get("LifecycleConfiguration")

    if expected_rules is None:
        assert configuration is None
    else:
        assert configuration == {"Rules": expected_rules}


def test_uploads_bucket_allows_put_from_the_local_and_distribution_origins(
    template,
):
    _, bucket = _bucket(template, UPLOADS_BUCKET)

    rules = bucket["Properties"]["CorsConfiguration"]["CorsRules"]

    distribution_origin = _distribution_origin(template)
    assert rules == [
        {
            "AllowedMethods": ["PUT"],
            "AllowedOrigins": [LOCAL_ORIGIN, distribution_origin],
            "AllowedHeaders": ["Content-Type"],
            "ExposedHeaders": ["ETag"],
            "MaxAge": 3000,
        }
    ]


def test_paint_bucket_allows_get_from_the_local_and_distribution_origins(
    template,
):
    _, bucket = _bucket(template, PAINT_BUCKET)

    rules = bucket["Properties"]["CorsConfiguration"]["CorsRules"]

    distribution_origin = _distribution_origin(template)
    assert rules == [
        {
            "AllowedMethods": ["GET"],
            "AllowedOrigins": [LOCAL_ORIGIN, distribution_origin],
            "AllowedHeaders": ["*"],
            "ExposedHeaders": ["Content-Type", "Content-Length"],
            "MaxAge": 3000,
        }
    ]


@pytest.mark.parametrize("name", [STATIC_BUCKET, FRONTEND_BUCKET])
def test_static_and_frontend_buckets_have_no_cors(template, name):
    _, bucket = _bucket(template, name)

    assert "CorsConfiguration" not in bucket["Properties"]


def _shared_log_group(template):
    groups = template.find_resources("AWS::Logs::LogGroup")
    (group,) = [
        group
        for logical_id, group in groups.items()
        if logical_id.startswith("LambdaLogGroup")
    ]
    return group


def test_stack_has_the_shared_log_group_and_the_helper_log_group(template):
    groups = template.find_resources("AWS::Logs::LogGroup")

    assert len(groups) == 2


def test_log_group_keeps_logs_for_one_month_and_is_retained(template):
    group = _shared_log_group(template)

    assert group["Properties"]["RetentionInDays"] == 30
    assert group["DeletionPolicy"] == "Retain"
    assert group["UpdateReplacePolicy"] == "Retain"


def test_log_group_has_no_fixed_name(template):
    group = _shared_log_group(template)

    assert "LogGroupName" not in group["Properties"]


def test_stack_has_exactly_the_six_queues(template):
    queues = template.find_resources("AWS::SQS::Queue")

    names = [q["Properties"]["QueueName"] for q in queues.values()]

    assert sorted(names) == sorted(MAIN_QUEUE_NAMES + DLQ_NAMES)


@pytest.mark.parametrize("name", MAIN_QUEUE_NAMES)
def test_main_queue_redrives_to_its_own_dlq_after_three_receives(
    template, name
):
    _, queue = _queue(template, name)
    dlq_id, _ = _queue(template, f"{name}-dlq")

    assert queue["Properties"]["RedrivePolicy"] == {
        "deadLetterTargetArn": {"Fn::GetAtt": [dlq_id, "Arn"]},
        "maxReceiveCount": 3,
    }


@pytest.mark.parametrize("name", DLQ_NAMES)
def test_dlq_has_no_redrive_policy(template, name):
    _, queue = _queue(template, name)

    assert "RedrivePolicy" not in queue["Properties"]


@pytest.mark.parametrize("name", MAIN_QUEUE_NAMES)
def test_main_queue_visibility_timeout_exceeds_consumer_timeout(
    template, name
):
    _, queue = _queue(template, name)

    timeout = queue["Properties"]["VisibilityTimeout"]

    assert timeout == 1800
    assert timeout > CONSUMER_TIMEOUT_SECONDS


@pytest.mark.parametrize("name", DLQ_NAMES)
def test_dlq_retains_messages_for_fourteen_days(template, name):
    _, queue = _queue(template, name)

    retention = queue["Properties"]["MessageRetentionPeriod"]

    assert retention == FOURTEEN_DAYS_SECONDS


@pytest.mark.parametrize("name", MAIN_QUEUE_NAMES + DLQ_NAMES)
def test_queue_is_encrypted_with_sqs_managed_keys(template, name):
    _, queue = _queue(template, name)

    assert queue["Properties"]["SqsManagedSseEnabled"] is True


def test_stack_has_no_pdf_queue(template):
    queues = template.find_resources("AWS::SQS::Queue")

    names = [q["Properties"]["QueueName"] for q in queues.values()]

    assert [name for name in names if "pdf" in name.lower()] == []


def test_seeds_static_bucket_without_pruning(template):
    deployments = template.find_resources("Custom::CDKBucketDeployment")
    static_bucket_id, _ = _bucket(template, STATIC_BUCKET)

    assert len(deployments) == 1
    properties = next(iter(deployments.values()))["Properties"]
    assert properties["Prune"] is False
    assert properties["DestinationBucketName"] == {"Ref": static_bucket_id}
    assert "DestinationBucketKeyPrefix" not in properties


def test_seed_helper_writes_to_a_one_month_retained_unnamed_group(template):
    functions = template.find_resources("AWS::Lambda::Function")
    (helper,) = functions.values()
    group_ref = helper["Properties"]["LoggingConfig"]["LogGroup"]
    groups = template.find_resources("AWS::Logs::LogGroup")

    group = groups[group_ref["Ref"]]
    assert not group_ref["Ref"].startswith("LambdaLogGroup")
    assert group["Properties"]["RetentionInDays"] == 30
    assert group["DeletionPolicy"] == "Retain"
    assert group["UpdateReplacePolicy"] == "Retain"
    assert "LogGroupName" not in group["Properties"]


def test_stack_has_no_log_group_with_the_731_day_default(template):
    groups = template.find_resources("AWS::Logs::LogGroup")

    retentions = [
        group["Properties"].get("RetentionInDays") for group in groups.values()
    ]
    assert 731 not in retentions


@pytest.mark.parametrize("key", SEED_KEYS)
def test_seed_assets_exist_under_the_keys_the_backend_reads(key):
    asset = ASSETS_DIR / key

    assert asset.is_file()
    assert asset.stat().st_size > 0


def test_vallejo_csv_matches_the_original_md5():
    content = (ASSETS_DIR / VALLEJO_CSV_KEY).read_bytes()

    assert len(content) == VALLEJO_CSV_SIZE_BYTES
    assert hashlib.md5(content).hexdigest() == VALLEJO_CSV_MD5


def test_stack_outputs_the_table_buckets_and_main_queues(template):
    outputs = template.to_json()["Outputs"]

    table_id = next(iter(template.find_resources("AWS::DynamoDB::Table")))
    distribution_id, _ = _distribution(template)
    expected_values = (
        [{"Ref": table_id}]
        + [{"Ref": _bucket(template, name)[0]} for name in BUCKET_NAMES]
        + [
            {"Fn::GetAtt": [_queue(template, name)[0], "QueueName"]}
            for name in MAIN_QUEUE_NAMES
        ]
        + [
            {"Fn::GetAtt": [distribution_id, "DomainName"]},
            {"Ref": distribution_id},
        ]
    )
    actual_values = [output["Value"] for output in outputs.values()]
    assert len(outputs) == 10
    assert sorted(actual_values, key=str) == sorted(expected_values, key=str)


def test_stack_outputs_the_distribution_domain_name_and_id(template):
    outputs = template.to_json()["Outputs"]
    distribution_id, _ = _distribution(template)

    assert outputs["FrontendDistributionDomainName"]["Value"] == {
        "Fn::GetAtt": [distribution_id, "DomainName"]
    }
    assert outputs["FrontendDistributionId"]["Value"] == {
        "Ref": distribution_id
    }


def test_stack_outputs_have_no_export_names(template):
    outputs = template.to_json()["Outputs"]

    assert [o for o in outputs.values() if "Export" in o] == []


def test_resource_names_do_not_clash_with_existing_resources(template):
    names = _all_resource_names(template)

    assert len(names) == 1 + len(BUCKET_NAMES) + len(DLQ_NAMES) * 2
    assert [name for name in names if name in EXISTING_NAMES] == []
    assert [
        name for name in names if name.startswith(EXISTING_NAME_PREFIXES)
    ] == []


def test_resource_names_contain_no_account_id(template):
    names = _all_resource_names(template)

    assert [name for name in names if re.search(r"\d{12}", name)] == []


def test_frontend_distribution_uses_origin_access_control(template):
    _, distribution = _distribution(template)
    bucket_id, _ = _bucket(template, FRONTEND_BUCKET)
    controls = template.find_resources("AWS::CloudFront::OriginAccessControl")

    assert len(controls) == 1
    control_id, control = next(iter(controls.items()))
    config = control["Properties"]["OriginAccessControlConfig"]
    assert config["OriginAccessControlOriginType"] == "s3"
    assert config["SigningBehavior"] == "always"
    assert config["SigningProtocol"] == "sigv4"
    origins = distribution["Properties"]["DistributionConfig"]["Origins"]
    assert len(origins) == 1
    assert origins[0]["OriginAccessControlId"] == {
        "Fn::GetAtt": [control_id, "Id"]
    }
    assert origins[0]["DomainName"] == {
        "Fn::GetAtt": [bucket_id, "RegionalDomainName"]
    }
    assert origins[0]["S3OriginConfig"] == {"OriginAccessIdentity": ""}


def test_frontend_distribution_uses_the_cheapest_deliberate_price_class(
    template,
):
    _, distribution = _distribution(template)

    config = distribution["Properties"]["DistributionConfig"]

    assert config["PriceClass"] == "PriceClass_100"


def test_frontend_distribution_serves_index_html_at_the_root(template):
    _, distribution = _distribution(template)

    config = distribution["Properties"]["DistributionConfig"]

    assert config["DefaultRootObject"] == "index.html"


def test_frontend_distribution_maps_403_and_404_to_index_html(template):
    _, distribution = _distribution(template)

    config = distribution["Properties"]["DistributionConfig"]

    assert sorted(config["CustomErrorResponses"], key=str) == [
        {
            "ErrorCode": 403,
            "ResponseCode": 200,
            "ResponsePagePath": "/index.html",
        },
        {
            "ErrorCode": 404,
            "ResponseCode": 200,
            "ResponsePagePath": "/index.html",
        },
    ]


def test_frontend_distribution_redirects_http_to_https(template):
    _, distribution = _distribution(template)

    config = distribution["Properties"]["DistributionConfig"]

    behavior = config["DefaultCacheBehavior"]
    assert behavior["ViewerProtocolPolicy"] == "redirect-to-https"


def test_frontend_bucket_policy_lets_only_this_distribution_read(template):
    distribution_id, _ = _distribution(template)
    bucket_id, _ = _bucket(template, FRONTEND_BUCKET)

    statements = _frontend_policy_statements(template)

    allows = [s for s in statements if s["Effect"] == "Allow"]
    assert len(allows) == 1
    allow = allows[0]
    assert allow["Principal"] == {"Service": CLOUDFRONT_PRINCIPAL}
    assert allow["Action"] == "s3:GetObject"
    assert allow["Resource"] == {
        "Fn::Join": [
            "",
            [{"Fn::GetAtt": [bucket_id, "Arn"]}, "/*"],
        ]
    }
    source_arn = allow["Condition"]["StringEquals"]["AWS:SourceArn"]
    assert source_arn == {
        "Fn::Join": [
            "",
            [
                "arn:",
                {"Ref": "AWS::Partition"},
                ":cloudfront::",
                {"Ref": "AWS::AccountId"},
                ":distribution/",
                {"Ref": distribution_id},
            ],
        ]
    }


def test_frontend_bucket_policy_has_no_public_or_other_principal(template):
    statements = _frontend_policy_statements(template)

    allowed_principals = [
        s["Principal"] for s in statements if s["Effect"] == "Allow"
    ]

    assert allowed_principals == [{"Service": CLOUDFRONT_PRINCIPAL}]
    assert "*" not in allowed_principals
    assert {"AWS": "*"} not in allowed_principals


def test_frontend_bucket_policy_keeps_the_tls_only_deny(template):
    statements = _frontend_policy_statements(template)

    assert [
        s
        for s in statements
        if s["Effect"] == "Deny"
        and s.get("Condition") == {"Bool": {"aws:SecureTransport": "false"}}
    ]


def test_stack_synthesises_without_a_circular_reference():
    app = cdk.App()
    stack = FoundationStack(
        app,
        "cycle-check",
        name_prefix=NAME_PREFIX,
        env=cdk.Environment(account=FAKE_ACCOUNT, region=FAKE_REGION),
    )

    # A cycle between the CORS rule and the distribution makes this raise.
    assembly = app.synth()

    assert assembly.get_stack_by_name(stack.stack_name) is not None
