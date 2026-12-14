# IAM Configuration roles and permissions.

Note: the execution roles of the paint, bedrock and result Lambdas are defined by `PipelineStack` (`infra/pipeline_stack.py`).

## Deployment Role.

**Description:** The following IAM roles are required for the deployment of the Lambda function and its associated resources.

**RoleName:** `<github-deploy-role>`\
**Purpose:** This role is assumed by the GitHub Actions workflow to deploy the Lambda function and related resources.\
**Permissions:** The role must have the following permissions:\
- `Lambda_deployment`
```json
{
	"Version": "2012-10-17",
	"Statement": [
		{
			"Effect": "Allow",
			"Action": [
				"lambda:GetFunctionConfiguration",
				"lambda:GetFunction",
				"lambda:UpdateFunctionCode",
				"lambda:UpdateFunctionConfiguration",
				"lambda:PublishVersion",
				"lambda:CreateAlias",
				"lambda:UpdateAlias"
			],
			"Resource": [
                "<lambda-function-arn>"
            ]
		}
	]
}
```
- `Frontend_deployment`
```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "SyncFrontendToS3",
      "Effect": "Allow",
      "Action": [
        "s3:PutObject",
        "s3:GetObject",
        "s3:DeleteObject",
        "s3:ListBucket"
      ],
      "Resource": [
        "<s3-frontend-bucket-arn>",
        "<s3-frontend-bucket-arn>/*"
      ]
    },
    {
      "Sid": "InvalidateCloudFrontCache",
      "Effect": "Allow",
      "Action": [
        "cloudfront:CreateInvalidation",
        "cloudfront:GetInvalidation"
      ],
      "Resource": "<cloudfront-distribution-arn>"
    }
  ]
}
```

## CDK Roles.

**Description:** The `infra/` CDK app (see `infra/README.md`) needs two IAM roles besides the bootstrap roles that `cdk bootstrap` creates (default qualifier, `cdk-*` names). Both are created by hand, not by CDK, and both are assumed by GitHub Actions through the OIDC provider that already exists in the account. The step-by-step instructions are in issue #109. They are separate from `<github-deploy-role>`, which is not changed.

**RoleName:** `<github-cdk-deploy-role>`\
**Purpose:** Assumed by the `deploy` job of `deploy.yml` to run `cdk deploy` on merge to `main` or manual dispatch. Its ARN is stored in the repository secret `CDK_DEPLOY_ROLE_ARN`.\
**Trust:** OIDC, limited to this repository and to the `dev` environment: the required subject is `repo:<owner>/<repo>:environment:dev`. The deploy job runs in the `dev` environment, so its token carries only that environment subject (not the `main` ref subject), and the trust must allow exactly that subject. The job is guarded by `if: github.ref == 'refs/heads/main'`, and the `dev` environment is restricted to the `main` deployment branch (a manual GitHub setting), so a run from another branch cannot reach this role.\
**Permissions:** `sts:AssumeRole` on the `cdk-*` bootstrap roles only (`<cdk-bootstrap-roles-arn>`). The bootstrap roles hold the real deployment permissions.

**RoleName:** `<github-cdk-diff-role>`\
**Purpose:** Assumed by the `diff` job of `infra_ci.yml` to run `cdk diff` on pull requests. Its ARN is stored in the repository secret `CDK_DIFF_ROLE_ARN`. Fork pull requests get no OIDC token and do not use it.\
**Trust:** OIDC, limited to pull requests of this repository.\
**Permissions:** `sts:AssumeRole` on the bootstrap lookup role only (`<cdk-lookup-role-arn>`). It cannot assume the deploy role of the bootstrap or write anything. A pull request run cannot satisfy the `main`-only trust of `<github-cdk-deploy-role>`, so the diff needs this separate role.

---
## S3 Bucket for Frontend Hosting
**Description:** The S3 bucket `<s3-frontend-hosting>` is used to host the frontend assets of the application. It must be configured to allow public read access for the hosted website.\
```json
{
    "Version": "2008-10-17",
    "Id": "PolicyForCloudFrontPrivateContent",
    "Statement": [
        {
            "Sid": "AllowCloudFrontServicePrincipal",
            "Effect": "Allow",
            "Principal": {
                "Service": "cloudfront.amazonaws.com"
            },
            "Action": "s3:GetObject",
            "Resource": "<s3-frontend-bucket-arn>/*",
            "Condition": {
                "StringEquals": {
                    "AWS:SourceArn": "<cloudfront-distribution-arn>"
                }
            }
        }
    ]
}
```
---
## Lambda Upload
**Description:** The Lambda function is responsible for generating pre-signed URLs for file uploads to the S3 bucket `<s3-uploads-bucket>`. It requires specific IAM permissions to perform its tasks.\
```json
{
    "Version": "2012-10-17",
    "Statement": [
        {
            "Effect": "Allow",
            "Action": [
                "logs:CreateLogGroup",
                "logs:CreateLogStream",
                "logs:PutLogEvents"
            ],
            "Resource": "*"
        }
    ]
}
```
---
## Lambda Confirmation Uploading
**Description:** The Lambda function responsible for confirming the upload of files to the S3 bucket `<s3-uploads-bucket>`. It requires specific IAM permissions to perform its tasks.\
```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": "logs:CreateLogGroup",
      "Resource": "<log-group-arn>"
    },
    {
      "Effect": "Allow",
      "Action": [
        "logs:CreateLogStream",
        "logs:PutLogEvents"
      ],
      "Resource": [
        "<log-group-arn>"
      ]
    },
    {
      "Effect": "Allow",
      "Action": [
        "s3:ListBucket"
      ],
      "Resource": [
        "<s3-uploads-bucket-arn>"
      ]
    },
    {
      "Effect": "Allow",
      "Action": [
        "dynamodb:PutItem",
        "dynamodb:GetItem"
      ],
      "Resource": "<dynamodb-table-arn>"
    }
  ]
}
```
---

## Lambda Open Connection
**Description:** The Lambda function responsible for opening a connection to the database and performing operations on the `MiniatureGuideJobs` DynamoDB table. It requires specific IAM permissions to perform its tasks.\
```json
{
	"Version": "2012-10-17",
	"Statement": [
		{
			"Effect": "Allow",
			"Action": "logs:CreateLogGroup",
			"Resource": "<log-group-arn>"
		},
		{
			"Effect": "Allow",
			"Action": [
				"logs:CreateLogStream",
				"logs:PutLogEvents"
			],
			"Resource": [
				"<log-group-arn>"
			]
		},
		{
			"Effect": "Allow",
			"Action": [
				"dynamodb:UpdateItem",
				"dynamodb:GetItem"
			],
			"Resource": "<dynamodb-table-arn>"
		}
	]
}
```

## Lambda Close Connection
**Description:** The Lambda function responsible for closing the connection to the database and performing operations on the `MiniatureGuideJobs` DynamoDB table. It requires specific IAM permissions to perform its tasks.\
```json
{
	"Version": "2012-10-17",
	"Statement": [
		{
			"Effect": "Allow",
			"Action": "logs:CreateLogGroup",
			"Resource": "<log-group-arn>"
		},
		{
			"Effect": "Allow",
			"Action": [
				"logs:CreateLogStream",
				"logs:PutLogEvents"
			],
			"Resource": [
				"<log-group-arn>"
			]
		},
		{
			"Effect": "Allow",
			"Action": [
				"dynamodb:GetItem",
				"dynamodb:UpdateItem",
				"dynamodb:Query"
			],
			"Resource": [
				"<dynamodb-table-arn>",
				"<dynamodb-table-arn>/index/*"
			]
		}
	]
}
```

## lambda Start Job
**Description:** The Lambda function responsible for starting a job. It requires specific IAM permissions to perform its tasks.\
```json
{
	"Version": "2012-10-17",
	"Statement": [
		{
			"Effect": "Allow",
			"Action": "logs:CreateLogGroup",
			"Resource": "<log-group-arn>"
		},
		{
			"Effect": "Allow",
			"Action": [
				"logs:CreateLogStream",
				"logs:PutLogEvents"
			],
			"Resource": [
				"<log-group-arn>"
			]
		},
		{
			"Effect": "Allow",
			"Action": [
				"s3:ListBucket"
			],
			"Resource": [
				"<s3-uploads-bucket-arn>"
			]
		},
		{
			"Effect": "Allow",
			"Action": [
				"dynamodb:PutItem",
				"dynamodb:GetItem",
				"dynamodb:UpdateItem"
			],
			"Resource": "<dynamodb-table-arn>"
		},
		{
			"Effect": "Allow",
			"Action": "sqs:SendMessage",
			"Resource": "<sqs-bedrock-generate-queue-arn>"
		}
	]
}
```
