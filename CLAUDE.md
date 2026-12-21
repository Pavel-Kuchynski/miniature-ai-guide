# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project overview

AI-powered tool that helps painters colour miniature models.
Users upload one reference image; OpenAI generates a painted version of it, Amazon Bedrock extracts the colours used, the colours are matched to the nearest Vallejo paints, and the painted image plus the colour list is pushed back to the browser over a WebSocket. Built on AWS serverless architecture. A PDF painting guide (and a periodic S3 cleanup Lambda) was part of the original plan but is not implemented.

Architecture as built (see `README.md`, `docs/Architecture design.drawio` for the wider original plan, and the GitHub wiki for per-module detail):

```
Frontend (S3 static hosting, Cognito login)
  │
  ├─ POST /upload-urls               → lambda_upload        presigned S3 PUT URL (uploads/<jobId>/)
  ├─ PUT  /jobs                      → upload-confirmation  checks exactly 1 image, creates job (UPLOADED)
  ├─ WebSocket $connect              → open_connection      validates Cognito JWT, stores connectionId
  └─ POST /jobs/{jobId}/instruction  → start_job            UPLOADED → IN_PROGRESS, sends SQS message
                                           │ paint queue
                                           ▼
                                         paint              OpenAI paints the image → PAINTED
                                           │ guide-creation queue (+ "image ready" message to the result queue)
                                           ▼
                                         bedrock            Bedrock extracts colours → COMPLETED
                                           │ result queue
                                           ▼
                                         result             PAINTED: presigned image URL → WebSocket (image first);
                                                            COMPLETED: Vallejo matching, presigned URLs → WebSocket
  WebSocket $disconnect              → close_connection     removes connection metadata
```

## Repository map
| Path                        |What it is|
|-----------------------------|-----------|
| `backend/lambda_upload/`    |Lambda function that generates one presigned S3 PUT URL for the reference image under a UUID-based `uploads/<uuid>/` prefix (the UUID is the job ID).|
| `backend/upload-confirmation/` | Lambda that confirms exactly one uploaded image in S3 and records the job in DynamoDB with status "UPLOADED".|
| `backend/open_connection/`  | Lambda for the WebSocket `$connect` route: validates the Cognito JWT and the job, stores connection metadata in DynamoDB.|
| `backend/close_connection/` | Lambda for the WebSocket `$disconnect` route: cleans up connection metadata in DynamoDB.|
| `backend/start_job/`        | Lambda function that initiates guide creation: validates job exists and is in "UPLOADED" status, verifies exactly 1 image uploaded to S3, updates job status to "IN_PROGRESS" (optionally storing the user's instruction), and triggers the paint step via SQS message.|
| `backend/paint/`            | SQS-triggered Lambda: generates the painted image with OpenAI, stores it in S3 (`painted_images/<jobId>/image_0.png`), sets status "PAINTED", notifies the guide-creation queue and then sends a best-effort `{jobId, status: "PAINTED"}` "image ready" message to the result queue; on failure sets "FAILED" and sends a message to the result queue.|
| `backend/bedrock/`          | SQS-triggered Lambda: sends the painted image to Amazon Bedrock for the colour list, stores `result.json`, notifies the result queue and sets status "COMPLETED".|
| `backend/result/`           | SQS-triggered Lambda: on "PAINTED" presigns only the painted image and pushes it to the client's WebSocket; on "COMPLETED" enriches the colour list with the nearest Vallejo paints (`result_vallejo.json`), creates presigned URLs and pushes the result; on "FAILED" forwards the failure.|
| `backend/_shared/`          | Shared JSON logging package `miniature_logging` (`configure_logger(service)`, `JSONFormatter`, `StructuredLoggerAdapter`): one JSON line per record with `timestamp`, `level`, `service`, `jobId`, `message`; `LOG_LEVEL` read per call, `propagate=False`. Bundled into every Lambda asset; `paint`, `bedrock`, `result` and `start_job` use it; the other three handlers follow in #145.|
| `frontend/`                 | S3-hosted static web app (vanilla JavaScript + Vite) for user interaction: Cognito sign-in, upload one image, start generation, and view the painted image and Vallejo colour list. Includes auth, API client, S3 upload, WebSocket updates, and validation modules.|
| `infra/`                    | Python AWS CDK app (`dev` stage; `FoundationStack` holds the jobs table, four S3 buckets, three SQS queues with DLQs, the one shared CloudWatch log group (30 days, retained) that all eight Lambdas write to and the CloudFront distribution (OAC) in front of the frontend bucket; `ApiStack` holds the upload, upload-confirmation and start-job Lambdas behind an HTTP API with a Cognito JWT authorizer; `WebSocketApiStack` holds the open_connection/close_connection Lambdas behind a WebSocket API with `$connect`/`$disconnect` routes, no authorizer; `PipelineStack` holds the paint, bedrock and result Lambdas, each fed by one SQS queue, with the OpenAI secret read by name from `OPENAI_SECRET_NAME`; `FrontendStack` uploads `frontend/dist` to the CDK frontend bucket and invalidates the distribution; `MonitoringStack` holds ten CloudWatch alarms (three DLQ, Errors and Throttles of the paint/bedrock/result Lambdas, paint queue age; no SNS, no actions); both API stages write JSON access logs (30 days) to their own log groups, separate from the Lambda log group, which needs the API Gateway account CloudWatch role set by hand; `CDK_NAG=1` adds the cdk-nag checks to synth (report only); all Lambdas bundled with pip, no Docker) with its own `requirements*.txt`, `tests/` and `README.md`. The AWS account side (bootstrap, deploy and diff roles) is set up by hand; see `infra/README.md`.|
| `.github/workflows/`        | `run_unit_tests.yml` (PR test matrix over `backend/*/tests` plus frontend tests), `deploy.yml` (the single CDK deploy: tests, then all CDK stacks, on merge to `main` and manual dispatch, gated by the `dev` environment), `infra_ci.yml` (PR gate for `infra/`, `frontend/` (built with placeholder `VITE_*` values before tests and synth) and for the eight backend modules it packages (`lambda_upload`, `upload-confirmation`, `start_job`, `open_connection`, `close_connection`, `paint`, `bedrock`, `result`): tests, `cdk synth`, a non-blocking cdk-nag report step, `cdk diff`), and `lint.yml` (PR gate: `ruff check` and `actionlint`).|
| `docs/`                     | Architecture diagram (`Architecture design.drawio`), IAM roles/permissions, and the OpenAI/Bedrock prompt files.|

## Repository layout
- `backend/lambda_upload/` — Lambda function that issues one pre-signed S3 PUT URL for image upload, under a UUID-based `uploads/<uuid>/` prefix.
  - `handler.py` — the Lambda entry point (`lambda_handler`).
  - `event_parser.py` — event-parsing and sanitizing helpers.
  - `tests/` — unittest suites, mock `boto3` S3 client.
  - `requirements.txt` — Lambda dependencies (`boto3`, `boto3-stubs[s3]`).

## CDK-first rule

Define all new infrastructure in the Python CDK app under `infra/`. Never create resources in the AWS console.
This applies to architecture plans, DevOps work and implementation, including triggers, permissions and alarms.
The existing [account setup](infra/README.md#account-side-setup) is a prerequisite for deploying CDK.

Store environment-specific settings in GitHub Actions repository variables. Use only variable names and
placeholders in code, documentation and issues. Keep credentials in GitHub Actions secrets and runtime
secrets in AWS Secrets Manager. Pass only the secret name to the Lambda.

### New Lambda checklist

- [ ] **Create the module.** In `backend/<module>/`, implement `lambda_handler(event, context)` in
  `handler.py`. Put runtime dependencies in `requirements.txt` (required even if empty) and pytest
  and other test tools in `requirements-dev.txt`. CDK packages this directory for Python 3.12.
- [ ] **Test the handler.** Cover success, invalid input and downstream failures in `tests/` with fake
  configuration and mocked AWS calls. From the module directory run
  `python -m pip install -r requirements.txt -r requirements-dev.txt` then `python -m pytest tests/ -v`.
- [ ] **Register the function and trigger.** Instantiate [PythonLambda](infra/constructs/python_lambda.py)
  in the owning stack with a unique ID. For an HTTP module named `preview`, add this line in
  [ApiStack.__init__](infra/api_stack.py) before `self._create_api(...)`.

  ```python
  self.preview = PythonLambda(
      self,
      "Preview",
      source_dir=BACKEND_DIR / "preview",
      log_group=self._log_group,
      log_level=self._log_level,
  )
  ```

  `log_group` and `log_level` are required; the owning stack receives them from `FoundationStack` and
  `stage_config` through `infra/app.py`.

  - **HTTP** — Add `("/preview", apigatewayv2.HttpMethod.POST, self.preview),` to the `routes` list
    in `_create_api` to reuse the JWT authorizer. Check CORS if adding a method or header.
  - **WebSocket** — Wire `.function` to a route with `WebSocketLambdaIntegration` in
    [websocket_api_stack.py](infra/websocket_api_stack.py).
  - **SQS** — Call `_add_queue_trigger` in [pipeline_stack.py](infra/pipeline_stack.py), check the queue
    visibility timeout against `timeout_seconds` and register the function and DLQ with `MonitoringStack`
    in `infra/app.py`.
- [ ] **Wire resources and settings.** Define new shared resources in `infra/foundation_stack.py`
  and pass them through `infra/app.py`. Supply resource references in `PythonLambda(environment=...)`
  and grant only the required actions on the relevant resources via `.role.add_to_policy(...)`.
  Read required settings with `os.environ["NAME"]` in the handler.
- [ ] **Configure deployment.** Validate any new external settings in `infra/stage_config.py` and
  pass them through the app.
  Update `.github/workflows/infra_ci.yml` and `deploy.yml` with placeholders for tests and synth
  and GitHub variables for diff and both deploy phases. Add the names to `infra/README.md`.
  If creating a stack, register it in `infra/app.py` and the backend stack list in `deploy.yml`.
- [ ] **Verify CDK and CI.** Add `backend/<module>/**` to the pull request paths in
  `.github/workflows/infra_ci.yml`. The unit test and deploy workflows discover `tests/` automatically.
  In `infra/tests/test_*_stack.py`, check the function, trigger, environment and IAM permissions
  and update resource counts. From the root run `python -m pip install -r infra/requirements-dev.txt`,
  `python -m pytest infra/tests` and `ruff check backend infra`. Confirm Infra CI packages the module
  during `cdk synth`. Use the existing CDK deploy workflow for rollout.
- [ ] **Document the contract.** Write `backend/<module>/README.md` with the trigger, example input,
  output or side effects, failure behaviour, variable names and test commands. Update the root README,
  this repository map and the affected stack description in `infra/README.md`. In the separate
  [GitHub wiki](https://github.com/Pavel-Kuchynski/miniature-ai-guide/wiki/Lambdas), add or update
  `Lambda---<Name>.md`, link it from `Lambdas.md` with `[[Lambda - <Name>]]` and update affected contracts.

## Development commands

### Backend Lambdas
#### `backend/<lambda_name>/`

Test framework depends on the module. Newer modules (`upload-confirmation`, `start_job`, `paint`, `bedrock`, `result`) use `pytest` (with `moto` where AWS is faked);
older ones (`lambda_upload`, `open_connection`, `close_connection`) use `unittest`. Use the command in the module's `README.md`.
New modules use `pytest` (see the [new Lambda checklist](#new-lambda-checklist)).

```bash
# Install dependencies (add requirements-dev.txt for pytest-based modules)
pip install -r requirements.txt

# unittest-based modules (e.g. lambda_upload)
python -m unittest discover -s tests
python -m unittest tests.test_handler
python -m unittest tests.test_handler.TestLambdaUploadHandler.test_generates_one_url_in_uuid_folder

# pytest-based modules (e.g. paint)
pip install -r requirements-dev.txt
pytest
pytest tests/test_handler.py
pytest tests/test_handler.py::TestLambdaHandler::test_happy_path_paints_job
```

#### Python lint

Run from the repository root; the config is `ruff.toml` (CI: `lint.yml`, ruff version pinned there):
```bash
pip install ruff==0.17.6
ruff check backend infra
```

### Frontend

Run from `frontend/`:
```bash
# Install dependencies
npm install

# Development server (hot reload)
npm run dev

# Build production bundle
npm run build

# Preview production build locally
npm run preview

# Run tests once
npm test

# Run tests with coverage
npm test -- --coverage

# Lint code
npm run lint

# Format code
npm run format
```

### Infrastructure (CDK)

Run from the repository root with a Python 3.12 virtual environment and Node 24 (see `infra/README.md`):
```bash
# Install dependencies
pip install -r infra/requirements-dev.txt

# Run the tests
pytest infra/tests

# Synthesise the template (from infra/; needs the CDK CLI pinned in infra_ci.yml and fake values)
cd infra
AWS_ACCOUNT_ID=<account-id> AWS_REGION=<region> FRONTEND_ORIGIN=<frontend-origin> \
COGNITO_USER_POOL_ID=<user-pool-id> COGNITO_CLIENT_ID=<app-client-id> \
OPENAI_SECRET_NAME=<openai-secret-name> cdk synth
```
`cdk synth` also builds the eight Lambda assets with `pip` (needs network, no Docker).
`FrontendStack` reads `frontend/dist`, so that folder must exist before `cdk synth` (and before `build_app()`): run `npm ci` and `npm run build` in `frontend/` first (placeholder `VITE_*` values are enough for synth; a real deploy needs the real values). `pytest infra/tests` does not need it, the tests use a temporary folder.
Do not run `cdk bootstrap`, `cdk deploy` or `cdk diff` without explicit approval: they touch the shared AWS account.

### General Notes

- The project's Python interpreter is `.venv/Scripts/python.exe` (already configured in `.vscode/settings.json`).
- Each backend Lambda module is self-contained with its own `requirements.txt` and `tests/` directory.
- Frontend uses Node.js 24 and npm; environment config goes in `.env.local` (git-ignored).