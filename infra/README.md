# Infrastructure (AWS CDK)

Python AWS CDK app for the miniature-ai-guide infrastructure. It has one `dev` stage and one
`FoundationStack`, which defines the jobs table, four S3 buckets and three SQS queues with
dead-letter queues, all under new names. Nothing is wired to them yet: the Lambdas keep using the
existing hand-made resources, which this app does not manage. Every infrastructure story is
reviewed as a `cdk diff` on its pull request.

Nothing in this folder creates or changes AWS resources on its own. The account-side setup
(bootstrap and two IAM roles) is done by hand, see "Account-side setup".

## Module layout

Each class lives in its own module.

| Path | Contents |
|---|---|
| `app.py` | `build_app()`: reads the stage from the CDK context and creates the stack, passing it the name prefix `miniature-ai-<stage>` and the frontend origin. Runs `build_app().synth()` only when executed as the `app` command of `cdk.json` |
| `stage_config.py` | `StageConfig` (frozen dataclass: `stage`, `account`, `region`, `frontend_origin`) and `load_stage_config(stage)` |
| `foundation_stack.py` | `FoundationStack(scope, id, *, name_prefix, frontend_origin)`: the jobs table `<prefix>-jobs` (key `jobId`, index `connectionId-index`, TTL `ttl`, point-in-time recovery, retained), the buckets `<prefix>-uploads`, `-paint`, `-static` and `-frontend` (private, encrypted, SSL-only, retained; uploads expire after 1 day, paint after 3; CORS on uploads and paint), the queues `<prefix>-paint`, `-guide-creation` and `-result`, each with a `-dlq` queue, and one output per table, bucket and main queue name |
| `assets/` | The seed files of the static bucket: `prompts/paint_images_prompt.txt`, `prompts/miniature-photo-to-rgb-prompt.md` and `vallejo/vallejo_colors.csv`. Copied byte for byte, see "Seed of the static bucket" |
| `cdk.json` | `"app": "python app.py"`, the context value `"stage": "dev"` and the default feature flags written by `cdk init` |
| `requirements.txt` | Exact pins of `aws-cdk-lib` and `constructs` |
| `requirements-dev.txt` | `-r requirements.txt` and `pytest` |
| `pytest.ini` | `pythonpath = .` so `pytest infra/tests` works from the repository root |
| `tests/` | `test_stage_config.py`; `test_foundation_stack.py` (assertions on the synthesised template: table, buckets, queues, outputs, names); `test_app.py` |

### Seed of the static bucket

`FoundationStack` fills the static bucket (`<prefix>-static`) from `infra/assets/` with a
`BucketDeployment`. The folder is copied to the bucket root with no key prefix, so the keys are
`prompts/paint_images_prompt.txt`, `prompts/miniature-photo-to-rgb-prompt.md` and
`vallejo/vallejo_colors.csv`, the ones the backend reads. The deployment adds a helper Lambda, role
and layer to the stack.

- `.gitattributes` marks `infra/assets/** -text`. Without it Git would turn the CRLF line endings
  of the CSV into LF on commit, and the bucket copy would no longer match the original. Do not
  open and re-save these files in an editor. `git check-attr text <file>` must report `unset`.
- A test compares the CSV's size and MD5 with the original bucket object.
- `prune` is off: the deployment never deletes an object it did not upload. It overwrites the three
  seeded keys when their content changes, so an edit made to them in the console is lost at the next
  deploy.

## Configuration

### Stage and environment

- The stage comes from the CDK context (`"stage": "dev"` in `cdk.json`, or `-c stage=<name>`).
  Only `dev` is accepted. Any other value, or none, raises `ValueError` that names the allowed
  stages.
- The account and region come from the environment variables `AWS_ACCOUNT_ID` and `AWS_REGION`,
  read when `load_stage_config` is called (not at import time). A missing variable raises
  `RuntimeError` that names it. There is no fallback.
- The frontend origin (the CloudFront URL the browser app is served from, for example
  `https://<distribution>.cloudfront.net`) comes from the required environment variable
  `FRONTEND_ORIGIN`, read into `StageConfig.frontend_origin` when `load_stage_config` is called
  (not at import time). A missing variable raises `RuntimeError` that names it. There is no
  fallback. The value must be a bare origin: an `http` or `https` scheme and a host, with no path,
  trailing slash, query or spaces, because S3 compares the origin as an exact string. Anything else
  raises `RuntimeError` that names the variable. It is not sensitive, but it stays out of the code:
  in CI the test and synth steps use the placeholder `https://example.cloudfront.net`, and the
  `diff` job reads the repository variable `FRONTEND_ORIGIN`.
- The stack id is `miniature-ai-<stage>-foundation`, so `miniature-ai-dev-foundation` today.

### GitHub repository secret and variables

Set under Settings > Secrets and variables > Actions. The repository is public, so account IDs,
ARNs and names live only there and never in files. This page lists names and purpose only.

| Secret | Status | Purpose |
|---|---|---|
| `CDK_DIFF_ROLE_ARN` | used now | ARN of the read-only role the `diff` job assumes through OIDC. The first `diff` step also derives the account ID from it and masks both. While it is unset, and for fork pull requests, the `diff` job skips its work |

It is a secret, not a variable, because GitHub prints a step's `env` and `with` values in the step
header before an `::add-mask::` command can take effect. A variable value would therefore show in
plain text in the public job log, while a secret shows as `***`.

`AWS_ACCOUNT_ID` is no longer a repository variable used by the workflow. It stays an environment
variable of the app (read by `load_stage_config`) and is set for local runs. In the `diff` job it is
derived from the secret and passed on through `GITHUB_ENV`.

| Variable | Status | Purpose |
|---|---|---|
| `AWS_REGION` | used now | Target region. It already exists and is shared with the deploy workflows |
| `FRONTEND_ORIGIN` | used now | CloudFront origin of the frontend (a public URL, not sensitive). Read only by the `diff` job; tests and synth use a placeholder. Must be created before the `diff` job can pass |
| `COGNITO_USER_POOL_ID` | later stories | Existing Cognito user pool. Not read by the app yet |
| `COGNITO_CLIENT_ID` | later stories | Existing Cognito app client. Not read by the app yet |
| `OPENAI_SECRET_NAME` | later stories | Name of the Secrets Manager secret with the OpenAI key. Not read by the app yet |
| `ALARM_EMAIL` | later stories | Address for alarm notifications. Not read by the app yet |

`AWS_DEPLOY_ROLE_ARN` belongs to the existing `deploy_*.yml` and `deploy-frontend.yml` workflows
and is unchanged by this work. The stack needs none of the "later stories" variables, so they are
not created as variables yet.

## Development

Python 3.12 and Node.js 24 are what CI uses. Node is needed even for the Python tests, because
`aws-cdk-lib` runs through jsii.

### Run the tests

```bash
# from the repository root, inside a virtual environment
pip install -r infra/requirements-dev.txt
pytest infra/tests
```

The tests set their own fake account, region and frontend origin, so no AWS variables are needed.

### Synthesise the template

The CLI version is pinned in `CDK_CLI_VERSION` in `.github/workflows/infra_ci.yml`. The CLI must be
at least as new as the `aws-cdk-lib` pin, so bump both together. Use that value for
`<pinned-version>` below.

```bash
# from infra/, with the same virtual environment active (cdk.json runs `python app.py`)
export AWS_ACCOUNT_ID=<account-id> AWS_REGION=<region> FRONTEND_ORIGIN=<frontend-origin>
npm install -g aws-cdk@<pinned-version>
cdk synth
```

`cdk synth` needs no AWS credentials and no real account. Any dummy values for the three variables
work (for the origin, `https://example.cloudfront.net`), which is what CI does. The output goes to
`infra/cdk.out/`, which is git-ignored. Do not run `cdk bootstrap`, `cdk deploy` or `cdk diff`
against the shared account without the approval step described below.

## CI: `infra_ci.yml`

`.github/workflows/infra_ci.yml` ("Infra CI") runs on pull requests to `main` that touch `infra/**`
or the workflow file, and on `workflow_dispatch`. Runs for the same ref cancel each other.

| Job | What it does |
|---|---|
| `test-and-synth` | No AWS access and no OIDC token. Python 3.12, Node 24, installs `infra/requirements.txt` and `infra/requirements-dev.txt`, installs the pinned CLI, runs `pytest infra/tests` from the repository root and `cdk synth` in `infra/`. Both use dummy account, region and frontend origin values and no repository variables |
| `diff` | Runs after `test-and-synth`. Assumes the read-only role through OIDC and runs `cdk diff` |

The first step of the `diff` job decides whether the later steps run, and prints a distinct notice
when it skips them. The job is green in these three skip cases:

- The event is not a pull request (for example `workflow_dispatch`).
- The pull request comes from a fork. Fork pull requests get no OIDC token.
- The secret `CDK_DIFF_ROLE_ARN` is not set, which means the account is not bootstrapped yet (it is
  also empty for fork pull requests, which get no secrets).

This keeps the gate green before the account side exists. Once the gate is open, the job can fail:
a "Verify required configuration" step fails it with an error if `AWS_REGION` or `FRONTEND_ORIGIN`
is unset or if the account ID cannot be read from the role ARN (a malformed secret), and it fails
if `cdk diff` itself fails. When the gate opens, the same first step takes the account ID from the
role ARN, masks both values and exports the account ID to the later steps through `GITHUB_ENV`,
before any other step runs. Then the job checks out the code, installs only `infra/requirements.txt`
(it runs no tests), installs the pinned CLI, assumes the role and runs `cdk diff`. Only the `diff`
job gets `id-token: write`; the token has `contents: read` otherwise.

Trust assumption. On a pull request from this repository, the `diff` job runs code from the pull
request (the dependency install, `python app.py` and the edited workflow file itself) while it
holds an OIDC token, and any step of the job can request that token. So the "read-only" property
rests entirely on the trust policy and permissions of the diff role: it must be allowed to assume
only the bootstrap lookup role and nothing else. Review its policy before the first real
`cdk diff`. Fork pull requests get no token. Issue #109 describes the role setup.

The diff is not posted to the pull request, as a comment or as a job summary. The repository is
public, so the job log is the only place it appears, with the account ID masked. A diff can still
show resource names, so review it before the story that adds them is merged.

The workflow can only be proven by a run on a pull request. It has not run yet.

## Account-side setup

These steps change the shared AWS account. They are manual and approval-gated, and are never part
of a pull request or of any workflow. The step-by-step instructions are in issue #109. The roles
are created by hand, not by CDK, because CDK needs them before it can deploy anything.

1. Set the repository secret `CDK_DIFF_ROLE_ARN` (`AWS_REGION` exists). Optionally delete the
   repository variables `AWS_ACCOUNT_ID` and `CDK_DIFF_ROLE_ARN`, which the workflow no longer uses.
2. Bootstrap the target account and region with the defaults (default qualifier, bootstrap bucket,
   ECR repository and `cdk-*` roles), using the developer's own admin identity.
3. Create the deploy role `<github-cdk-deploy-role>`. Its trust is limited to the `main` branch of
   this repository (OIDC), and it may only assume the `cdk-*` bootstrap roles. The `production`
   environment is left out of the trust for now: nothing deploys with this role until a later story
   adds a deploy workflow.
4. Create the read-only role `<github-cdk-diff-role>`. Its trust is limited to pull requests of this
   repository (OIDC), and it may only assume the bootstrap lookup role. A pull request run cannot
   satisfy the `main`-only trust of the deploy role, so the diff needs a separate role.

The existing deploy role is not reused and not changed. See `docs/IAM-PERMISSIONS-AND-ROLES.md` for
the role summary.

## Step 6 results

Checks behind the plan for later stories. They are recorded here with what was observed.

- **S1 skeleton: the empty stack synthesises without Docker.** `cdk synth` of the `dev` stack exits
  0 with the pinned CLI and `aws-cdk-lib`, and `pytest infra/tests` passes (10 tests). `docker` is not
  installed on the machine where this ran. The template holds only `CDKMetadata` and the
  `BootstrapVersion` parameter. The "Resources section must exist and be non-empty" warning seen
  when a bare stack was rendered with `Template.from_stack` did not appear on `cdk synth`, and
  `cdk synth` did not fail. The CLI printed an informational hint about feature flags that are not
  configured.
- **Versions.** This was run locally on Python 3.13 and Node 24 (Windows). CI uses Python 3.12 and
  Node 24. CI has not run this workflow yet, so the CI result is not proven until the first
  pull request run.
- **`cdk import` supports the resource types this project uses.** `cdk import` relies on
  CloudFormation resource import, so a type must be in the
  [supported resources list](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/resource-import-supported-resources.html).
  Checked on 2026-12-03: S3 buckets, DynamoDB tables, SQS queues, Lambda functions, event source
  mappings and permissions, IAM roles, CloudWatch log groups, Secrets Manager secrets, Cognito user
  pools and clients, API Gateway (REST and HTTP/WebSocket) resources and CloudFront distributions
  are all listed. Types the list omits were not searched for. Import only adds resources, has no
  property check and does not support nested stacks, so run drift detection afterwards. See the
  [`cdk import` reference](https://docs.aws.amazon.com/cdk/v2/guide/ref-cli-cmd-import.html).
- **Lambda packaging without Docker.** Do not use `PythonFunction` (the experimental
  `aws-lambda-python-alpha` module): it needs Docker to bundle dependencies. Use
  `lambda_.Code.from_asset` on a directory built beforehand with the recipe the existing deploy
  workflows already use: `pip install -r requirements.txt -t . --platform manylinux2014_x86_64
  --implementation cp --python-version 3.12 --only-binary=:all:` (see
  `.github/workflows/deploy_paint_lambda.yml`). The Lambdas depend on compiled wheels, which this
  recipe fetches for Linux. This is the recommended approach for S2 and later. It was not exercised
  in this story, because the stack is empty.
