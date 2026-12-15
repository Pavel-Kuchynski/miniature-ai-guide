# CDK deploy and CI workflows

Rules for the files in `.github/workflows/`. Read the closest existing workflow first and adapt it.

## Context

- The infrastructure is the CDK app in `infra/`. Every Lambda, bucket, table, queue, API, the CloudFront distribution and the frontend upload are CDK stacks. There are no per-Lambda or frontend deploy workflows; do not add one. A new backend module is added to the CDK app (`infra/`) and, if it has a `tests/` folder, the workflows below pick it up through their discovery step.
- Workflows in `.github/workflows/`:

| File | Purpose |
|---|---|
| `deploy.yml` | The single CDK deploy: `discover-modules`, `test`, `deploy` (environment `dev`, OIDC, two-phase `cdk deploy`). Triggers: push to `main` touching `backend/**`, `frontend/**`, `infra/**` (not `*.md`), and `workflow_dispatch`. |
| `infra_ci.yml` | PR gate for `infra/`, `frontend/` and the backend modules the CDK app packages: tests, `cdk synth`, cdk-nag report, `cdk diff`. |
| `run_unit_tests.yml` | PR test matrix over `backend/*/tests` plus frontend tests. |
| `lint.yml` | PR gate: `ruff check` and `actionlint`. |

## File layout

- `name:` is human readable. Top-to-bottom order: `name`, header comment, `on`, `permissions`, `concurrency`, `env`, `jobs`.
- Header comment (required) states what the workflow does, the order of its jobs, and the prerequisites: environment, secrets and variables it reads, and the manual account setup. Keep it in sync with `infra/README.md`.

## Triggers, permissions, concurrency

- Deploy: push to `main` with a `paths:` filter that includes the workflow file itself, plus `workflow_dispatch`. PR checks run on `pull_request` to `main`.
- Least privilege: `contents: read` at workflow level, `id-token: write` only on the job that assumes the AWS role.
- A deploy workflow has a `concurrency` group with `cancel-in-progress: false`, so two runs never race on the same stacks.

## Deploy job

- Runs in the `dev` GitHub environment; the required reviewers are the approval gate, hence `cdk deploy --require-approval never`.
- Assumes the CDK deploy role via `aws-actions/configure-aws-credentials@v4` using `secrets.CDK_DEPLOY_ROLE_ARN`; the region and the application values come from `vars.*`. Nothing account-specific is written into the repo.
- `cdk` synthesises the whole app and `FrontendStack` needs `frontend/dist`, so a placeholder frontend build comes first, then phase 1 (backend stacks), then the real frontend build with the stack outputs, then phase 2 (`FrontendStack`).
- Use `npm ci`, Python 3.12 and Node 24. The CDK CLI version is pinned and kept equal in `deploy.yml` and `infra_ci.yml`.

## Packaging

Lambda code is bundled by `infra/constructs/python_lambda.py` during `cdk synth`; see `packaging.md`. Workflows only run `cdk`.

## Tests in workflows

- Pytest modules (`requirements-dev.txt`): `pytest`. Unittest modules (`lambda_upload`, `open_connection`, `close_connection`): `python -m unittest discover -s tests`. Check the module's README.
- Infra: `pytest infra/tests`. Lint: `ruff check backend infra`.
