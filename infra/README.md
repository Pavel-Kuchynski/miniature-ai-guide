# Infrastructure (AWS CDK)

Python AWS CDK app for the miniature-ai-guide infrastructure. It has one `dev` stage and six
stacks. `FoundationStack` defines the jobs table, four S3 buckets, three SQS queues with
dead-letter queues, all under new names, the one log group that all Lambdas write to, and the
CloudFront distribution in front of the frontend bucket. `ApiStack` adds three Lambdas (upload URL, upload
confirmation, start job) behind an HTTP API with a JWT authorizer on the existing Cognito user
pool; the start-job Lambda sends to the new paint queue.
`WebSocketApiStack` adds the open_connection/close_connection Lambdas behind a WebSocket API with
`$connect` and `$disconnect` routes; `open_connection` validates the Cognito JWT itself, so the
routes have no authorizer. `PipelineStack` adds the paint, bedrock and result Lambdas, each fed by
one of the three queues. `FrontendStack` uploads the built frontend to the frontend bucket and
invalidates the distribution. `MonitoringStack` adds ten CloudWatch alarms for the dead-letter
queues, the pipeline Lambdas and the paint queue (no notifications yet). Every
infrastructure change is reviewed as a `cdk diff` on its pull request.

Nothing in this folder creates or changes AWS resources on its own. The account-side setup
(bootstrap and two IAM roles) is done by hand, see "Account-side setup".

## Module layout

Each class lives in its own module.

| Path | Contents |
|---|---|
| `app.py` | `build_app()`: reads the stage from the CDK context and creates the six stacks `miniature-ai-<stage>-foundation`, `miniature-ai-<stage>-api`, `miniature-ai-<stage>-websocket-api`, `miniature-ai-<stage>-pipeline`, `miniature-ai-<stage>-frontend` and `miniature-ai-<stage>-monitoring` (the others each depend on the first, the pipeline stack also on the WebSocket API stack and the monitoring stack also on the pipeline stack; the API stack takes the jobs table, uploads bucket and paint queue from it, the WebSocket API stack takes the jobs table, the pipeline stack takes the table, three buckets, three queues and the WebSocket stage, the frontend stack takes the frontend bucket and the distribution), passing them the name prefix `miniature-ai-<stage>`, the frontend origin, the distribution origin and the Cognito IDs. The frontend build folder is `frontend/dist` (a missing folder raises, see "Frontend hosting and deploy"). Runs `build_app().synth()` only when executed as the `app` command of `cdk.json` |
| `stage_config.py` | `StageConfig` (frozen dataclass: `stage`, `account`, `region`, `frontend_origin`, `cognito_user_pool_id`, `cognito_client_id`, `openai_secret_name`) and `load_stage_config(stage)` |
| `constants.py` | Values both stacks use: the local development origin `http://localhost:5173` and the CORS preflight cache time (3000 s), so the bucket and API CORS lists cannot drift |
| `constructs/python_lambda.py` | `PythonLambda(scope, id, *, source_dir, log_group, log_level, environment=None, timeout_seconds=15, shared_package_dir=...)`: a Python 3.12 function (256 MB, 15 s timeout unless `timeout_seconds` says otherwise) that writes to the shared log group passed in as `log_group` (the construct creates no log group) and has its own role (no managed policy, only log writes to that shared group). `log_level` becomes the `LOG_LEVEL` variable and wins over a `LOG_LEVEL` in `environment`. The asset is built by local pip bundling, see "Lambda packaging without Docker". The folder has no `__init__.py` on purpose (it would shadow the PyPI `constructs` package) |
| `api_stack.py` | `ApiStack(scope, id, *, name_prefix, stage_name, distribution_origin, cognito_user_pool_id, cognito_client_id, jobs_table, uploads_bucket, paint_queue)`: the three Lambdas with their roles, the HTTP API `<prefix>-api` with one stage named after the stage (`dev`), the JWT authorizer, the three routes and the output `ApiUrl`. See "API stack" |
| `websocket_api_stack.py` | `WebSocketApiStack(scope, id, *, name_prefix, stage_name, cognito_user_pool_id, cognito_client_id, jobs_table)`: the open_connection/close_connection Lambdas with their roles, the WebSocket API `<prefix>-websocket-api` with one stage named after the stage (`dev`), the `$connect`/`$disconnect` routes (no authorizer) and the output `WebSocketApiUrl`. See "WebSocket API stack" |
| `pipeline_stack.py` | `PipelineStack(scope, id, *, name_prefix, openai_secret_name, jobs_table, uploads_bucket, paint_bucket, static_bucket, paint_queue, guide_creation_queue, result_queue, web_socket_stage)`: the paint, bedrock and result Lambdas with their roles and SQS event sources. See "Pipeline stack" |
| `foundation_stack.py` | `FoundationStack(scope, id, *, name_prefix)`: the jobs table `<prefix>-jobs` (key `jobId`, index `connectionId-index`, TTL `ttl`, point-in-time recovery, retained), the buckets `<prefix>-uploads`, `-paint`, `-static` and `-frontend` (private, encrypted, SSL-only, retained; uploads expire after 1 day, paint after 3; CORS on uploads and paint with localhost and the distribution origin), the CloudFront distribution (OAC) in front of the frontend bucket (`self.distribution`), the queues `<prefix>-paint`, `-guide-creation` and `-result`, each with a `-dlq` queue, the one shared Lambda log group (`self.log_group`, one month retention, retained, no fixed name; see "Shared Lambda log group"), an explicit log group for the static seed deployment helper (one month retention, retained, no fixed name), and one output per table, bucket and main queue name plus the distribution domain name and ID |
| `monitoring_stack.py` | `MonitoringStack(scope, id, *, name_prefix, paint_queue, dead_letter_queues, lambda_functions, log_group)`: ten CloudWatch alarms and nothing else (no SNS topic, no alarm or OK actions). See "Monitoring stack" |
| `access_logs.py` | `enable_access_logs(scope, stage)`: gives an HTTP or WebSocket stage JSON access logs (request ID, IP, time, route key, status, error message) in a new log group with 30-day retention. Used by `ApiStack` and `WebSocketApiStack`. See "Access logs" |
| `frontend_stack.py` | `FrontendStack(scope, id, *, frontend_bucket, distribution, frontend_dist_path)`: one `BucketDeployment` of the built frontend (`frontend/dist`) into the frontend bucket with a `/*` invalidation of the distribution; the deployment helper writes to its own log group (one month retention, retained, no fixed name). See "Frontend hosting and deploy" |
| `assets/` | The seed files of the static bucket: `prompts/paint_images_prompt.txt`, `prompts/miniature-photo-to-rgb-prompt.md` and `vallejo/vallejo_colors.csv`. Copied byte for byte, see "Seed of the static bucket" |
| `cdk.json` | `"app": "python app.py"`, the context value `"stage": "dev"` and the default feature flags written by `cdk init` |
| `requirements.txt` | Exact pins of `aws-cdk-lib` and `constructs` |
| `requirements-dev.txt` | `-r requirements.txt`, `pytest` and `cdk-nag==3.1.0`. Reverify the CDK Nag validation plugin when changing the CDK library or CLI pin |
| `pytest.ini` | `pythonpath = .` so `pytest infra/tests` works from the repository root |
| `tests/` | `test_stage_config.py`; `test_foundation_stack.py` (assertions on the synthesised template: table, buckets, queues, distribution, helper log group, outputs, names); `test_frontend_stack.py` (the deployment, its target and invalidation, the helper log group, a missing build folder); `test_python_lambda.py` (the construct, the bundling helper with `subprocess.run` faked, and the asset hash); `test_api_stack.py` (routes, authorizer, CORS, stage and its access logs, environment and role statements of the three functions); `test_websocket_api_stack.py` (routes, no authorizer, stage and its access logs, environment and role statements of the two functions); `test_pipeline_stack.py` (event sources, timeouts, environment, role statements, Bedrock ARNs, secret handling); `test_monitoring_stack.py` (the ten alarms, their names, dimensions and thresholds, no actions); `test_app.py` |

### Seed of the static bucket

`FoundationStack` fills the static bucket (`<prefix>-static`) from `infra/assets/` with a
`BucketDeployment`. The folder is copied to the bucket root with no key prefix, so the keys are
`prompts/paint_images_prompt.txt`, `prompts/miniature-photo-to-rgb-prompt.md` and
`vallejo/vallejo_colors.csv`, the ones the backend reads. The deployment adds a helper Lambda, role
and layer to the stack. The helper has an explicit log group (one month, retained, no fixed name),
so no CDK-managed 731-day group is created for it.

- `.gitattributes` marks `infra/assets/** -text`. Without it Git would turn the CRLF line endings
  of the CSV into LF on commit, and the bucket copy would no longer match the original. Do not
  open and re-save these files in an editor. `git check-attr text <file>` must report `unset`.
- A test compares the CSV's size and MD5 with the original bucket object.
- `prune` is off: the deployment never deletes an object it did not upload. It overwrites the three
  seeded keys when their content changes, so an edit made to them in the console is lost at the next
  deploy.

## API stack

`ApiStack` (`miniature-ai-<stage>-api`) runs the code of `backend/lambda_upload`,
`backend/upload-confirmation` and `backend/start_job` as CDK-managed functions. The frontend
deployed by `deploy.yml` is built with the `ApiUrl` output. To try the API from a local dev server,
put its URL into a local, git-ignored `frontend/.env.local` (see `frontend/README.md`).

- **API.** An HTTP API `<prefix>-api` with no default stage and one stage named after the stage
  (`dev`), so the URL is `https://<api-id>.execute-api.<region>.amazonaws.com/dev`. The stack
  output `ApiUrl` holds it, without a trailing slash.
- **Routes.** `POST /upload-urls` (upload URL), `PUT /jobs` (upload confirmation) and
  `POST /jobs/{jobId}/instruction` (start job). Each uses payload format 2.0 (the handlers read the
  claims from `requestContext.authorizer.jwt.claims`) and the one JWT authorizer. There is no
  `$default` route.
- **Authorizer.** Issuer `https://cognito-idp.<pool-region>.amazonaws.com/<user-pool-id>`, audience
  the app client ID. The pool region is the part of the pool ID before `_`, so it need not equal
  the stack region. The authorizer only proves who the caller is; the handlers still check that the
  job belongs to the caller.
- **CORS.** Allowed origins are the frontend origin, `http://localhost:5173` and the origin of the
  CloudFront distribution of `FoundationStack` (`distribution_origin`); methods `POST`,
  `PUT` and `OPTIONS`; headers `Authorization` and `Content-Type`; max age 3000 s. With CORS
  configured, API Gateway answers the browser preflight itself, without a JWT, and ignores the CORS
  headers the Lambdas return.
- **Wiring.** The stack takes the jobs table, the uploads bucket and the paint queue from
  `FoundationStack` as arguments. CDK therefore adds export outputs to `FoundationStack` (they
  show up in its `cdk diff`), and the foundation stack cannot be deleted or have those three
  resources replaced while the API stack uses them.
- **Roles.** Each function has its own role with no managed policy. Every role may write to the
  shared Lambda log group of `FoundationStack` (`logs:CreateLogStream`, `logs:PutLogEvents`),
  plus:

| Function | Environment variables | Role statements |
|---|---|---|
| `lambda_upload` | `UPLOAD_BUCKET_NAME` | `s3:PutObject` on `<uploads-bucket>/uploads/*` (the presigned PUT is signed with this role) |
| `upload-confirmation` | `UPLOAD_BUCKET_NAME`, `JOBS_TABLE_NAME` | `s3:ListBucket` on the uploads bucket, only for the prefix `uploads/*`; `dynamodb:PutItem` and `dynamodb:GetItem` on the jobs table |
| `start_job` | `UPLOAD_BUCKET_NAME`, `JOBS_TABLE_NAME`, `PAINT_QUEUE_URL` | `s3:ListBucket` as above; `dynamodb:GetItem` and `dynamodb:UpdateItem` on the jobs table; `sqs:SendMessage` on the paint queue |

The buckets and queues use S3 and SQS managed encryption, so the roles need no KMS permission. The
tests compare each statement list exactly, so a new action has to be added on purpose.

## WebSocket API stack

`WebSocketApiStack` (`miniature-ai-<stage>-websocket-api`) runs the code of
`backend/open_connection` and `backend/close_connection` as CDK-managed functions. The frontend
deployed by `deploy.yml` is built with the `WebSocketApiUrl` output.

- **API.** A WebSocket API `<prefix>-websocket-api` with one stage named after the stage (`dev`),
  so the URL is `wss://<api-id>.execute-api.<region>.amazonaws.com/dev`. The stack output
  `WebSocketApiUrl` holds it.
- **Routes.** `$connect` (open connection) and `$disconnect` (close connection), each an
  `AWS_PROXY` integration to the matching Lambda. There is no default route.
- **Authorizer.** None. `open_connection` validates the Cognito ID token itself (issuer
  `https://cognito-idp.<pool-region>.amazonaws.com/<user-pool-id>`, audience the app client ID),
  the same way `ApiStack`'s JWT authorizer does for the HTTP routes; a route authorizer would be
  redundant. The pool region is derived the same way as `ApiStack`'s authorizer issuer: the part
  of the pool ID before `_`.
- **Wiring.** The stack takes the jobs table from `FoundationStack` as an argument, the same way
  `ApiStack` does.
- **Roles.** Each function has its own role with no managed policy. Every role may write to the
  shared Lambda log group of `FoundationStack` (`logs:CreateLogStream`, `logs:PutLogEvents`),
  plus:

| Function | Environment variables | Role statements |
|---|---|---|
| `open_connection` | `COGNITO_REGION`, `COGNITO_USER_POOL_ID`, `COGNITO_CLIENT_ID`, `JOBS_TABLE_NAME` | `dynamodb:UpdateItem` on the jobs table |
| `close_connection` | `JOBS_TABLE_NAME` | `dynamodb:Query` on the `connectionId-index` GSI ARN; `dynamodb:UpdateItem` on the jobs table |

The tests compare each statement list exactly, so a new action has to be added on purpose. Unlike
`ApiStack`'s functions, these roles get no S3 or SQS grant: neither handler touches a bucket or a
queue.

## Pipeline stack

`PipelineStack` (`miniature-ai-<stage>-pipeline`) runs the code of `backend/paint`,
`backend/bedrock` and `backend/result` as CDK-managed functions, each triggered by one queue of
`FoundationStack`.

- **Wiring.** The stack takes the jobs table, the uploads, paint and static buckets, the three
  queues and the WebSocket stage as arguments, and depends on `FoundationStack` and
  `WebSocketApiStack`.
- **Event sources.** `paint` reads the paint queue, `bedrock` the guide-creation queue and `result`
  the result queue. Each mapping has batch size 1, because no handler reports partial batch
  failures. Only senders need queue URLs in their environment.
- **Redelivery.** If an invocation fails, SQS makes the message available again after the
  visibility timeout. [FoundationStack](foundation_stack.py) sets `maxReceiveCount` to 3
  on each source queue. After three unsuccessful receives, SQS moves the message to that
  queue's own dead-letter queue (DLQ). A normal return acknowledges the message, even if
  the handler recorded a `FAILED` job.
- **Timeouts.** `paint` 900 s, `bedrock` 900 s, `result` 60 s, all below the 1800 s queue
  visibility timeout of `FoundationStack`. Memory is the 256 MB default of `PythonLambda` for all
  three, and `paint` keeps the default 512 MB ephemeral storage.
- **OpenAI secret.** Only the secret name is used, never the value. It comes from
  `OPENAI_SECRET_NAME` (see "Configuration"), goes to `paint` as `OPENAI_API_KEY_SECRET_NAME`, and
  the role may call `secretsmanager:GetSecretValue` on that name with a `-*` suffix (the suffix of
  a secret ARN is random). The secret must exist in the target region as a JSON secret with the key
  `OPENAI_API_KEY`; the stack does not create it.
- **Bedrock.** `BEDROCK_MODEL_ID` is one constant in `pipeline_stack.py`, equal to the handler
  default. `bedrock:InvokeModel` is allowed on the inference profile and on the foundation model
  it routes to, both derived from that constant. The account must have access to the model.
- **WebSocket.** `result` gets `VITE_WS_BASE_URL` from the WebSocket stage URL, and
  `execute-api:ManageConnections` only on `POST /@connections/*` of that API and stage.
- **Roles.** Each function has its own role with no managed policy, with log writes to the shared
  Lambda log group and exact grants on the jobs table, buckets and queues named in `pipeline_stack.py`
  (prefix-limited S3 object and list grants, `sqs:SendMessage` on the target queues; the SQS
  consume statements come from the event source). The tests compare each statement list exactly.

| Function | Environment variables |
|---|---|
| `paint` | `UPLOAD_BUCKET_NAME`, `STATIC_BUCKET_NAME`, `PAINT_BUCKET_NAME`, `JOBS_TABLE_NAME`, `GUIDE_CREATION_QUEUE_URL`, `RESULT_QUEUE_URL`, `OPENAI_MODEL`, `OPENAI_API_KEY_SECRET_NAME` |
| `bedrock` | `PAINT_BUCKET_NAME`, `STATIC_BUCKET_NAME`, `JOBS_TABLE_NAME`, `RESULT_QUEUE_URL`, `BEDROCK_MODEL_ID` |
| `result` | `PAINT_BUCKET_NAME`, `STATIC_BUCKET_NAME`, `JOBS_TABLE_NAME`, `VITE_WS_BASE_URL` |

## Shared Lambda log group

`FoundationStack` creates one CloudWatch log group (`self.log_group`, construct `LambdaLogGroup`)
that all eight Lambdas write to. It keeps logs for one month (`ONE_MONTH`), is retained when the
stack is deleted or the group is replaced (`RETAIN`) and has no fixed name, so CloudFormation
generates it. `PythonLambda` creates no group of its own: `ApiStack`, `WebSocketApiStack` and
`PipelineStack` take `log_group` and `log_level` as arguments and pass them to every function.
Each function sets `LoggingConfig.LogGroup` to the shared group and has `LOG_LEVEL` in its
environment (the value of the optional `LOG_LEVEL` variable, `INFO` by default). Every role may
write only to this group; the access-log groups of the two API stages are separate.
`MonitoringStack` also receives the group but does not use it yet: it is reserved for later
log-based alarms, so it still holds ten alarms.

The old per-function groups (`/aws/lambda/<function name>`, created by Lambda on first invoke) are
no longer managed by the stack once the functions log to the shared group. They stay in the
account until story #149 cleans them up (see below for the two helper groups). The `paint`, `bedrock`, `result` and `start_job`
handlers use the shared `miniature_logging` package (bundled into every asset) and read `LOG_LEVEL`
through `configure_logger`; the other handlers follow in #145.

The two `BucketDeployment` helper Lambdas (`FoundationStack`, `FrontendStack`) do not belong to
`PythonLambda`. They used CDK-managed log groups that kept logs for 731 days. Each now has an
explicit log group of its own (one month, `RETAIN`, no fixed name). The two old 731-day groups are
expected to stay in the account after the deploy: they are no longer in the template, and the
`RETAIN` policy keeps them. They need manual cleanup like the per-function groups (#149). This stays
"expected" until the post-deploy check confirms it.

## Access logs

The stage of the HTTP API and the stage of the WebSocket API each write one JSON line per request
(`requestId`, `ip`, `requestTime`, `routeKey`, `status`, `errorMessage`) to their own CloudWatch
log group, kept for 30 days (`access_logs.py`). These two groups are separate from the shared
Lambda log group (see "Shared Lambda log group"). The L2 stages take no log format, so the L1 stage of each is
set.

**Prerequisite (by hand, once per account and region).** API Gateway writes access logs with the
account-wide CloudWatch Logs role. The stacks do not create it (no `CfnAccount`): set the role ARN
under API Gateway settings (`aws apigateway update-account`) before deploying these stacks, or the
stage deployment fails.

## Monitoring stack

`MonitoringStack` (`miniature-ai-<stage>-monitoring`) holds ten CloudWatch alarms and no other
resource. It takes the paint queue, the three dead-letter queues (read from the main queues as
`queue.dead_letter_queue.queue`) and the `paint`, `bedrock` and `result` functions of
`PipelineStack` as arguments, and depends on `FoundationStack` and `PipelineStack`. Every alarm has
an explicit name starting with `<prefix>-` and treats missing data as not breaching.

| Alarms | Metric | Condition |
|---|---|---|
| `<prefix>-paint-dlq-messages`, `-guide-creation-dlq-messages`, `-result-dlq-messages` | `ApproximateNumberOfMessagesVisible` of the dead-letter queue | Maximum over 1 minute >= 1 |
| `<prefix>-paint-errors`, `-bedrock-errors`, `-result-errors` | Lambda `Errors` | Sum over 5 minutes >= 1 |
| `<prefix>-paint-throttles`, `-bedrock-throttles`, `-result-throttles` | Lambda `Throttles` | Sum over 5 minutes >= 1 |
| `<prefix>-paint-queue-age` | `ApproximateAgeOfOldestMessage` of the paint queue | Maximum over 5 minutes > 1800 seconds (the queue visibility timeout) |

The alarms only change state in the CloudWatch console. There is no SNS topic, no email and no
alarm or OK action: notifications are a later story, which is why `ALARM_EMAIL` is still not read
by the app. The API and WebSocket Lambdas have no alarms yet.

## Frontend hosting and deploy

The CDK-owned site is a CloudFront distribution in front of the private frontend bucket
`<prefix>-frontend`, both in `FoundationStack`, and `FrontendStack`
(`miniature-ai-<stage>-frontend`) that uploads the built app.

- **Distribution.** Created inside `_create_buckets` of `FoundationStack`, right after the frontend
  bucket and before the uploads and paint buckets, because their CORS rules need its origin and CDK
  copies the origin list when a rule is built. Origin access control (OAC) to the bucket,
  `index.html` as default object, 403 and 404 answered with `/index.html` and status 200, viewers
  redirected to HTTPS, price class `PriceClass_100` (Europe and North America). The bucket policy
  allows only `s3:GetObject` for the CloudFront service principal on this distribution. The
  distribution refers only to the frontend bucket, so there is no circular dependency (a test
  synthesises the app to prove it).
- **CORS.** The CORS rules of the uploads and
  paint buckets (`foundation_stack.py`) and the CORS of the CDK-owned HTTP API (`api_stack.py`)
  are set in code and allow `http://localhost:5173` and the distribution
  origin, so do not edit them by hand in the console. The frontend and static buckets have no
  CORS.
- **Outputs of `FoundationStack`.** `FrontendDistributionDomainName` and `FrontendDistributionId`,
  next to the existing name outputs.
- **`FrontendStack(scope, id, *, frontend_bucket, distribution, frontend_dist_path)`.** One
  `BucketDeployment` of `frontend/dist` into the frontend bucket that invalidates `/*` on the
  distribution. It has no `name_prefix` (it names no resource) and exports nothing, and
  `FoundationStack` does not depend on it. It adds the deployment's helper Lambda and role to its
  stack, and an explicit log group for the helper (one month, retained, no fixed name).
- **`frontend/dist` must exist.** `build_app()` raises `Cannot find asset` when it is missing, there
  is no silent skip. `build_app(context, frontend_dist_path)` takes the folder as a test hook.
- **Frontend configuration.** The pool ID, client ID, Hosted UI domain and redirect URLs are no longer
  in `frontend/src/auth.js`; they are build-time `VITE_*` values, see "GitHub repository secret and
  variables" and `frontend/README.md`.

### Deploy procedure (developer, needs approval)

Deploys run from `.github/workflows/deploy.yml` ("Deploy CDK"): on every push to `main` that
touches `backend/`, `frontend/`, `infra/` or the workflow file (changes to `*.md` files alone do
not), or by manual dispatch. The `test` jobs run first. The `deploy` job runs only on `main`
(`if: github.ref == 'refs/heads/main'`): a manual run from another branch runs only the tests and
skips `deploy`. The `dev` environment must also be restricted to `main` (manual setting:
GitHub Settings > Environments > `dev` > Deployment branches). The `deploy` job runs in the
`dev` GitHub environment, so its required reviewers approve the run, and that approval is the only gate
(`cdk deploy --require-approval never`). It assumes the CDK deploy role from the secret
`CDK_DEPLOY_ROLE_ARN` through OIDC and deploys in two phases: the stacks
`miniature-ai-dev-foundation`, `-api`, `-websocket-api`, `-pipeline` and `-monitoring` first, then,
after the frontend is built with the `ApiUrl` and `WebSocketApiUrl` stack outputs and the Cognito
variables, `miniature-ai-dev-frontend`. Runs are queued one at a time (concurrency group `deploy-cdk`). It
reads the repository variables `AWS_REGION`, `FRONTEND_ORIGIN`, `COGNITO_USER_POOL_ID`,
`COGNITO_CLIENT_ID`, `COGNITO_HOSTED_UI_DOMAIN`, `FRONTEND_REDIRECT_URLS` and `OPENAI_SECRET_NAME`,
and the run fails at the start if one is empty. It also passes the optional `LOG_LEVEL` (`INFO` when unset) to both deploy phases.

The steps below are the manual fallback. The commands touch the shared AWS account, so each AWS
step needs the developer's explicit approval.

1. **Prerequisites.** The earlier CDK stacks (`PipelineStack` included) are deployed, and the CDK
   deploy role and the bootstrap roles it assumes allow what `BucketDeployment` and the
   distribution need: creating the CloudFront distribution and OAC, a Lambda function and role for
   the custom resource, writes to the frontend bucket, and `cloudfront:CreateInvalidation` on the
   distribution. The static-bucket seed already uses a `BucketDeployment`, but check the rights
   for the new distribution and extend them by hand if they are missing (the roles are not managed
   by CDK, see "Account-side setup"). This was not checked when this was written.
2. **Deploy the foundation stack first.** `cdk diff`, then `cdk deploy` of
   `miniature-ai-dev-foundation` by name, as in "Deploy locally against the shared account". The
   distribution domain does not exist before this deploy, so the real build cannot be made earlier.
   `build_app()` needs a `frontend/dist` folder even to synthesise this stack, so if none exists
   run a build with placeholder values for this step only. `FrontendStack` is not deployed here.
3. **Copy the outputs by hand** (`aws cloudformation describe-stacks`, see above):
   `FrontendDistributionDomainName` from `miniature-ai-dev-foundation`. It is the CloudFront origin
   the build and the Cognito URLs below need.
4. **Cognito and the redirect variable.** Add `https://<distribution domain>` to the callback and
   sign-out URLs of the app client in the console, in addition to the existing ones (a manual step,
   no stack does it; until it is done, sign-in on the new domain fails with a redirect mismatch).
   Add the same value to `FRONTEND_REDIRECT_URLS` (next to the existing entries) and set
   `COGNITO_HOSTED_UI_DOMAIN` if they do not exist yet, in the repository variables and in your
   local build environment.
5. **Build the frontend with the real values**, from `frontend/`, with `VITE_API_BASE_URL`,
   `VITE_WS_BASE_URL`, `VITE_COGNITO_USER_POOL_ID`, `VITE_COGNITO_CLIENT_ID`,
   `VITE_COGNITO_HOSTED_UI_DOMAIN` and `VITE_FRONTEND_REDIRECT_URLS` set (in `frontend/.env.local`
   or in the shell; the redirect URLs include the distribution origin from step 4): `npm ci` and
   `npm run build`. Rebuild each time: a stale `dist` ships stale assets, and a build made before
   steps 3 and 4 has no CloudFront origin in it. The CI build uses placeholders and must not be
   deployed.
6. **Deploy the frontend stack.** `cdk diff`, then `cdk deploy` of `miniature-ai-dev-frontend` by
   name. It uploads the `frontend/dist` from step 5 and invalidates the distribution.
7. **Check in a browser.** The distribution URL renders the upload page, assets load, a refresh
   returns the app, and sign-in works end to end.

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
- The Cognito user pool ID and app client ID come from the required environment variables
  `COGNITO_USER_POOL_ID` and `COGNITO_CLIENT_ID`, read into `StageConfig` when `load_stage_config`
  is called, like the others. A missing or empty value raises `RuntimeError` that names the
  variable, and so does a pool ID that is not in the `<region>_<id>` form. The IDs are not secrets
  (the frontend ships them), but they stay out of the code and the docs: CI uses placeholders in
  the test and synth steps, and the `diff` job reads the repository variables.
- The OpenAI secret name comes from the required environment variable `OPENAI_SECRET_NAME`, read
  into `StageConfig.openai_secret_name` like the others. A missing or blank value raises
  `RuntimeError` that names the variable. It is a name, not the key, but it stays out of the code
  and the docs: CI uses a placeholder in the test and synth steps, and the `diff` job reads the
  repository variable.
- The stack ids are `miniature-ai-<stage>-foundation`, `miniature-ai-<stage>-api`,
  `miniature-ai-<stage>-websocket-api`, `miniature-ai-<stage>-pipeline`,
  `miniature-ai-<stage>-monitoring` and `miniature-ai-<stage>-frontend`, so
  `miniature-ai-dev-foundation`, `miniature-ai-dev-api`, `miniature-ai-dev-websocket-api`,
  `miniature-ai-dev-pipeline`, `miniature-ai-dev-monitoring` and `miniature-ai-dev-frontend` today.
- `FRONTEND_ORIGIN` is the origin of the CDK distribution (`https://<distribution domain>`). The
  stacks no longer use it: the uploads and paint bucket CORS and the HTTP API CORS allow only
  `http://localhost:5173` and the distribution origin, built from the distribution itself (a
  duplicate in a CORS list makes CloudFormation reject the change set). The variable is still
  required by `StageConfig` and the workflows until a follow-up removes it.

### GitHub repository secret and variables

Set under Settings > Secrets and variables > Actions. The repository is public, so account IDs,
ARNs and names live only there and never in files. This page lists names and purpose only.

| Secret | Status | Purpose |
|---|---|---|
| `CDK_DIFF_ROLE_ARN` | used now | ARN of the read-only role the `diff` job assumes through OIDC. The first `diff` step also derives the account ID from it and masks both. While it is unset, and for fork pull requests, the `diff` job skips its work |
| `CDK_DEPLOY_ROLE_ARN` | used by `deploy.yml` | ARN of the CDK deploy role the `deploy` job assumes through OIDC (the trust must include the `dev` environment). The job derives the account ID from it and masks both. The run fails at "Verify required configuration" while it is unset |

It is a secret, not a variable, because GitHub prints a step's `env` and `with` values in the step
header before an `::add-mask::` command can take effect. A variable value would therefore show in
plain text in the public job log, while a secret shows as `***`.

`AWS_ACCOUNT_ID` is no longer a repository variable used by the workflow. It stays an environment
variable of the app (read by `load_stage_config`) and is set for local runs. In the `diff` job it is
derived from the secret and passed on through `GITHUB_ENV`.

| Variable | Status | Purpose |
|---|---|---|
| `AWS_REGION` | used now | Target region. Read by `deploy.yml` and `infra_ci.yml` |
| `FRONTEND_ORIGIN` | used now | CloudFront origin of the CDK distribution (a public URL, not sensitive). Read by `deploy.yml` and the `diff` job; tests and synth use a placeholder. Must be created before the `diff` job can pass |
| `COGNITO_USER_POOL_ID` | used now | Cognito user pool (created by hand) the API authorizer trusts, in the `<region>_<id>` form. Read only by the `diff` job; tests and synth use a placeholder. Must be created before the `diff` job can pass |
| `COGNITO_CLIENT_ID` | used now | Cognito app client (created by hand; the token audience), letters and digits only: a space, line break or hyphen fails the config check, and the error does not print the value. Read only by the `diff` job; tests and synth use a placeholder. Must be created before the `diff` job can pass |
| `OPENAI_SECRET_NAME` | used now | Name of the Secrets Manager secret with the OpenAI key (a JSON secret with the key `OPENAI_API_KEY`). Read only by the `diff` job; tests and synth use a placeholder. Must be created before the `diff` job can pass |
| `LOG_LEVEL` | optional | Log level of the Lambdas: `DEBUG`, `INFO`, `WARNING`, `ERROR` or `CRITICAL`, strict upper case (`info` fails the config check). Unset or blank means `INFO`, which is also the default. Read by the CDK app at synth time: `deploy.yml` (both phases) and the `diff` job pass it from the variable, tests and synth use the placeholder `INFO` |
| `COGNITO_HOSTED_UI_DOMAIN` | used by `deploy.yml` | Cognito Hosted UI domain (host name, no scheme), built into the frontend as `VITE_COGNITO_HOSTED_UI_DOMAIN`. Not read by the CDK app. Set once by hand |
| `FRONTEND_REDIRECT_URLS` | used by `deploy.yml` | Comma-separated sign-in and sign-out redirect URLs registered on the Cognito app client, built into the frontend as `VITE_FRONTEND_REDIRECT_URLS`. Not read by the CDK app. Set once by hand; it must include the CDK distribution origin before the first `deploy.yml` run, or sign-in on that site fails |
| `ALARM_EMAIL` | later stories | Address for alarm notifications. Not read by the app yet |

`COGNITO_USER_POOL_ID` and `COGNITO_CLIENT_ID` are also built into the frontend
(`VITE_COGNITO_USER_POOL_ID`, `VITE_COGNITO_CLIENT_ID`) by `deploy.yml`. No workflow
writes the stack outputs into variables (the default `GITHUB_TOKEN` cannot), so the developer
copies them by hand after the first deploy, see "Frontend hosting and deploy".

The values of both Cognito variables show in the public `cdk diff` log (the authorizer issuer URL
holds the pool ID). That is accepted: they are already public in the frontend source.

The stacks need no "later stories" variable, so `ALARM_EMAIL` is not created as a variable yet.

## Development

Python 3.12 and Node.js 24 are what CI uses. Node is needed even for the Python tests, because
`aws-cdk-lib` runs through jsii.

### Run the tests

```bash
# from the repository root, inside a virtual environment
pip install -r infra/requirements-dev.txt
pytest infra/tests
```

The tests set their own fake account, region, frontend origin, Cognito IDs and secret name, so no AWS variables
are needed. They deploy a temporary folder as the frontend build, so they do not need
`frontend/dist`. They also pass the CDK context `aws:cdk:bundling-stacks: []`, so no test runs pip: only
the bundling helper is tested, with `subprocess.run` faked. The real bundling runs in `cdk synth`.

### Synthesise the template

The CLI version is pinned in `CDK_CLI_VERSION` in `.github/workflows/infra_ci.yml`. The CLI must be
at least as new as the `aws-cdk-lib` pin, so bump both together. Use that value for
`<pinned-version>` below.

```bash
# from infra/, with the same virtual environment active (cdk.json runs `python app.py`)
export AWS_ACCOUNT_ID=<account-id> AWS_REGION=<region> FRONTEND_ORIGIN=<frontend-origin>
export COGNITO_USER_POOL_ID=<user-pool-id> COGNITO_CLIENT_ID=<app-client-id>
export OPENAI_SECRET_NAME=<openai-secret-name>
npm install -g aws-cdk@<pinned-version>
cdk synth
```

`cdk synth` needs no AWS credentials and no real account, but it needs the built frontend: build
`frontend/dist` first (`npm ci` and `npm run build` in `frontend/`; placeholder `VITE_*` values are
enough for a synth, see `frontend/README.md`). `build_app()` stages that folder when it creates
`FrontendStack`, so a missing `frontend/dist` fails with `Cannot find asset` before any template is
written; this is on purpose. Any dummy values for the six variables
work (for the origin, `https://example.cloudfront.net`; for the pool ID, any
`<region>_<letters>` value; for the secret name, any non-empty text), which is what CI does. Synth also builds the eight Lambda assets: it
runs `pip install` for each module's `requirements.txt`, so it needs `pip` and network access, and
takes longer than the tests. It needs no Docker. The output goes to `infra/cdk.out/`, which is
git-ignored. Do not run `cdk bootstrap`, `cdk deploy` or `cdk diff`
against the shared account without the approval step described below.

### Run the optional CDK Nag report

With exact `CDK_NAG=1`, `build_app()` imports `cdk_nag` and registers the app-level
`AwsSolutionsChecks` validation plugin. The unset variable and all other values skip registration.
CDK Nag 3.1.0 was verified with `aws-cdk-lib` 2.278.0 and CLI 2.1149.0. Ordinary synth with runtime
requirements matches the pre-migration templates. The opt-in templates add only
`0.0.0!policyValidation.AwsSolutions` to the decoded `Resources.CDKMetadata.Properties.Analytics`
field of each stack. [CDK Nag 3.1.0 migration guide](https://github.com/cdklabs/cdk-nag/blob/v3.1.0/MIGRATION.md)

Use a scratch checkout of a revision that includes the CDK Nag 3.1.0 migration. The placeholder
build writes `frontend/dist`, which local deployment packages from its checkout. Run the following
from the scratch checkout's root in a shell without AWS credentials, using the pinned CLI and a
virtual environment as described in the synth instructions above.

```bash
python -m pip install -r infra/requirements-dev.txt
(
  cd frontend
  npm ci
  VITE_API_BASE_URL=https://api.example.com \
  VITE_WS_BASE_URL=wss://ws.example.com \
  VITE_COGNITO_USER_POOL_ID=eu-west-1_Placeholder \
  VITE_COGNITO_CLIENT_ID=placeholderclientid \
  VITE_COGNITO_HOSTED_UI_DOMAIN=placeholder.auth.eu-west-1.amazoncognito.com \
  VITE_FRONTEND_REDIRECT_URLS=https://example.cloudfront.net/ npm run build
)
cd infra
export AWS_ACCOUNT_ID=123456789012 AWS_REGION=eu-west-1
export FRONTEND_ORIGIN=https://example.cloudfront.net
export COGNITO_USER_POOL_ID=eu-west-1_Placeholder COGNITO_CLIENT_ID=placeholderclientid
export OPENAI_SECRET_NAME=placeholder-secret-name
nag_out=$(mktemp -d)
if CDK_NAG=1 cdk synth --quiet --no-lookups --output "$nag_out"; then
  nag_status=0
else
  nag_status=$?
fi
printf 'CDK exit %s. Report directory %s\n' "$nag_status" "$nag_out"
```

The pinned CLI prints findings and exits 1 for this baseline. The output directory still contains
the six stack templates, `manifest.json` and `validation-report.json`. In the JSON, the
`pluginReports` entry named `AwsSolutions` has conclusion `failure` and a `violations` list with
rule names, severities and construct paths. Check the log as well as the assembly. A synth error
can also exit 1 and leave no usable assembly or report. A plugin execution error can appear in
the report as `metadata.error` instead of rule violations.

#### Findings from the placeholder synth

The 2.38.2 and 3.1.0 runs produced the same 54 findings across ten rules (52 errors and two
warnings). Ten IAM5 entries render cross-stack references differently in the new report.
Resolving those references yields the same resources and no findings were added or removed.
Paths below omit the `miniature-ai-dev-` stack prefix. Each `BucketDeployment helper` is the
`Custom::CDKBucketDeployment8693BB64968944B69AAFB0CC9EB8756C` construct in the indicated stack.

| Rule and severity | Paths and count | Disposition |
|---|---|---|
| APIG4 · error | `websocket-api/WebSocketApi/$connect-Route/Resource`, `websocket-api/WebSocketApi/$disconnect-Route/Resource` (2) | Eligible for a route-level `AwsSolutions-APIG4` acknowledgment on each route. The connect Lambda validates the Cognito JWT and enforces job ownership before storing the connection. The disconnect Lambda handles API Gateway cleanup and only clears the matching connection. |
| CFR1 · warning | `foundation/FrontendDistribution/Resource` (1) | Defer until the frontend has documented audience and geographic access requirements that justify allowlisting, blocklisting or unrestricted delivery. |
| CFR2 · warning | `foundation/FrontendDistribution/Resource` (1) | Defer pending viewer-traffic and abuse data, a WAF rule and logging plan, and approval of its ongoing cost. |
| CFR3 · error | `foundation/FrontendDistribution/Resource` (1) | Fix by enabling distribution access logging. Define the destination, access policy and retention for viewer-request records. |
| CFR4 · error | `foundation/FrontendDistribution/Resource` (1) | Fix the viewer TLS policy. Confirm the domain, certificate and client support needed to move from the default CloudFront certificate to an explicit modern minimum. |
| IAM4 · error | `foundation` and `frontend` `BucketDeployment helper/ServiceRole/Resource` (2) | Defer until the generated role can be compared to a custom role with the log-write permissions the helper needs. Verify log creation and a full deployment with the custom role before replacing the managed execution policy. |
| IAM5 · error | `foundation` and `frontend` `BucketDeployment helper/ServiceRole/DefaultPolicy/Resource` (15) | Fix the frontend helper's unscoped CloudFront invalidation statement by checking support for the single distribution ARN. For the other 14 findings, review helper operations on the bootstrap asset bucket and each destination. Obtain the operations used by asset reads, uploads, cleanup and rollback before narrowing the action patterns or acknowledging individual bucket-object suffixes. |
| IAM5 · error | `api/LambdaUpload/Role/DefaultPolicy/Resource` and `pipeline/Paint/Role/DefaultPolicy/Resource` (`uploads/` on both), `pipeline/{Paint,Bedrock,Result}/Role/DefaultPolicy/Resource` (`painted_images/` on each) (5) | Eligible for individual `AwsSolutions-IAM5[Resource::…]` acknowledgments for these bucket and prefix combinations. Upload folders and output keys include job IDs assigned at runtime. Keep the acknowledgments limited to the specific resources listed in the report. |
| IAM5 · error | `pipeline/{Paint,Bedrock}/Role/DefaultPolicy/Resource` (`prompts/` on both), `pipeline/Result/Role/DefaultPolicy/Resource` (`vallejo/`) (3) | Fix by scoping the object grants to the three keys the handlers read. Paint and Bedrock each use a fixed prompt path. Result reads `vallejo/vallejo_colors.csv`. |
| IAM5 · error | `pipeline/Paint/Role/DefaultPolicy/Resource` (1 Secrets Manager finding) | Follow up by narrowing `secretsmanager:GetSecretValue` to the complete secret ARN or matching its six generated suffix characters with `-??????`. The current `-*` also covers other secrets whose names begin with the configured name and a hyphen. Reassess the finding after narrowing the grant. [AWS Secrets Manager wildcard guidance](https://docs.aws.amazon.com/secretsmanager/latest/userguide/auth-and-access_iam-policies.html#auth-and-access_examples_wildcards) |
| IAM5 · error | `pipeline/Result/Role/DefaultPolicy/Resource` (1 API Gateway finding) | Eligible for an acknowledgment of the exact `POST/@connections/*` finding on this policy. Result delivery uses connection IDs assigned at runtime. The grant is already limited to the configured WebSocket API, stage and POST operation. |
| IAM5 · error | `pipeline/Bedrock/Role/DefaultPolicy/Resource` (1 Bedrock finding) | Defer the model region wildcard decision until the inference profile's supported routing destinations are inventoried. Then test explicit regional model ARNs against the profile. |
| L1 · error | `api/{LambdaUpload,StartJob,UploadConfirmation}/Function/Resource`, `pipeline/{Paint,Bedrock,Result}/Function/Resource`, `websocket-api/{OpenConnection,CloseConnection}/Function/Resource` (8) | Defer until Lambda runtime support and dependency packaging compatibility are checked for the target runtime. Bundle and exercise all eight handlers before changing the shared Python runtime. |
| L1 · error | `foundation` and `frontend` `BucketDeployment helper/Resource` (2) | Defer until the pinned CDK's generated helper runtime is compared with a supported newer helper release, including asset upload and invalidation compatibility. |
| S1 · error | `foundation/{FrontendBucket,PaintBucket,StaticBucket,UploadsBucket}/Resource` (4) | Fix by configuring server access logging for all four buckets. Define the log destination, delivery permissions and retention before enabling it. |
| SQS4 · error | `foundation/{GuideCreationQueue,GuideCreationQueueDlq,PaintQueue,PaintQueueDlq,ResultQueue,ResultQueueDlq}/Resource` (6) | Fix by enforcing TLS on the work queues and dead-letter queues. Verify producer, event-source and redrive behavior with the resulting queue policies. |

The report currently includes all findings. Before proposing an acknowledgment, use the exact
rule or granular finding ID from the report and scope it to the affected construct.

### Deploy locally against the shared account

Only after the approval step in "Account-side setup" below, and with the developer's own AWS
credentials already configured (`aws sts get-caller-identity` must resolve to the shared account).

```bash
# from the repository root, inside the project's virtual environment
pip install -r infra/requirements-dev.txt
npm install -g aws-cdk@<pinned-version>   # same version as CI, see "Synthesise the template"

# from infra/, with the same virtual environment active
export AWS_ACCOUNT_ID=<account-id> AWS_REGION=<region> FRONTEND_ORIGIN=<frontend-origin>
export COGNITO_USER_POOL_ID=<user-pool-id> COGNITO_CLIENT_ID=<app-client-id>
export OPENAI_SECRET_NAME=<openai-secret-name>
cdk diff
```

Read the diff before deploying: an already-deployed stack with no code change must show
"There were no differences"; a new or changed stack must show only the resources the ticket
actually adds or changes (compare against the PR's own `Changes`/`Resources` list). Then deploy one
stack at a time, by name, not every stack at once:

```bash
cdk deploy <stack-name>   # e.g. miniature-ai-dev-websocket-api
```

`cdk deploy` prints the same IAM/security-sensitive changes `cdk diff` showed and asks for a `y`
confirmation. Read the stack's outputs afterwards:

```bash
aws cloudformation describe-stacks --stack-name <stack-name> --query "Stacks[0].Outputs"
```

**Windows, `cmd.exe`.** `pip`, `cdk` and `python` resolve correctly only once the project's own
virtual environment is active (`.venv\Scripts\activate.bat`, or prefix commands with
`.venv\Scripts\python.exe -m`). Setting the six environment variables needs `set "VAR=value"`
(the whole `VAR=value` in one pair of quotes), not bare `set VAR=value`: `cmd.exe` includes any
trailing whitespace after the value — including a trailing space introduced by copying a wrapped
line from a chat or an email — as part of the variable's value. That trailing whitespace passes
silently into Python (`os.environ` keeps it) and fails later, confusingly: `COGNITO_USER_POOL_ID`
fails `stage_config.py`'s `<region>_<id>` pattern check, and a padded `AWS_ACCOUNT_ID` produces an
invalid S3 bucket name deep inside a `BucketDeployment` asset-publishing error. Verify a variable is
clean before running `cdk diff`/`cdk deploy` with `echo [%VAR%]`: the value must be followed
immediately by `]`, with nothing in between. A `for /f` loop that captures another command's output
into a variable (for example the account ID from `aws sts get-caller-identity`) is also prone to
this; prefer reading the value once and setting it literally. A `jsii-kernel-*` temp-folder
`ENOTEMPTY` error printed right after a Python traceback is CDK's own cleanup failing because the
process already died from that earlier error; fix the real error above it and rerun, rather than
troubleshooting the cleanup error itself.

## CI: `infra_ci.yml`

`.github/workflows/infra_ci.yml` ("Infra CI") runs on pull requests to `main` that touch `infra/**`,
the eight backend modules the stacks package (`backend/lambda_upload/**`,
`backend/upload-confirmation/**`, `backend/start_job/**`, `backend/open_connection/**`,
`backend/close_connection/**`, `backend/paint/**`, `backend/bedrock/**`, `backend/result/**`), the shared logging package (`backend/_shared/**`, bundled into every asset), the
frontend (`frontend/**`, because `FrontendStack` deploys its build) or the workflow file, and on
`workflow_dispatch`. Runs for the same ref cancel each other.

| Job | What it does |
|---|---|
| `test-and-synth` | No AWS access or OIDC token. Python 3.12, Node 24, installs `infra/requirements.txt` and `infra/requirements-dev.txt` and the pinned CLI, builds the frontend with placeholder `VITE_*` values, runs `pytest infra/tests` from the repository root and then runs the required `cdk synth` in `infra/`. A separate step runs `cdk synth` with `CDK_NAG=1` afterward. Both synths use placeholders, including the secret name and `LOG_LEVEL`, and run real pip bundling for all eight Lambda assets |
| `diff` | Runs after `test-and-synth`. Builds the frontend the same way (the diff also synthesises, and synth fails without `frontend/dist`), assumes the read-only role through OIDC and runs `cdk diff`, which bundles the assets the same way (it needs `pip` and network access on the runner) |

The CI build uses placeholder `VITE_*` values and is never deployed. The build that is deployed is
made by the developer with the real values, see "Frontend hosting and deploy".

The CDK Nag step prints findings in the job log and writes the assembly and
`validation-report.json` to `${RUNNER_TEMP}/cdk-nag.out`. `continue-on-error: true` keeps both
validation findings and report execution errors non-blocking. Reconsider gating after the baseline
findings are fixed or explicitly acknowledged and CI can distinguish a successful report with
findings from an execution failure. Verify clean, findings and execution-error runs before
changing the step's failure policy.

The first step of the `diff` job decides whether the later steps run, and prints a distinct notice
when it skips them. The job is green in these three skip cases:

- The event is not a pull request (for example `workflow_dispatch`).
- The pull request comes from a fork. Fork pull requests get no OIDC token.
- The secret `CDK_DIFF_ROLE_ARN` is not set, which means the account is not bootstrapped yet (it is
  also empty for fork pull requests, which get no secrets).

This keeps the gate green before the account side exists. Once the gate is open, the job can fail:
a "Verify required configuration" step fails it with an error if `AWS_REGION`, `FRONTEND_ORIGIN`,
`COGNITO_USER_POOL_ID`, `COGNITO_CLIENT_ID` or `OPENAI_SECRET_NAME` is unset or if the account ID cannot be read from the
role ARN (a malformed secret), and it fails if `cdk diff` itself fails. When the gate opens, the same first step takes the account ID from the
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

## Account-side setup

These steps change the shared AWS account. They are manual and approval-gated, and are never part
of a pull request or of any workflow. The step-by-step instructions are in issue #109. The roles
are created by hand, not by CDK, because CDK needs them before it can deploy anything.

1. Set the repository secret `CDK_DIFF_ROLE_ARN` (`AWS_REGION` exists). Optionally delete the
   repository variable `AWS_ACCOUNT_ID`, which no workflow reads any more.
2. Bootstrap the target account and region with the defaults (default qualifier, bootstrap bucket,
   ECR repository and `cdk-*` roles), using the developer's own admin identity.
3. Create the deploy role `<github-cdk-deploy-role>`. Its trust is limited to this repository
   (OIDC): the required subject is `environment:dev` of this repository (the `deploy` job of
   `deploy.yml` runs in that environment, so its token carries only that environment subject), and it may only assume
   the `cdk-*` bootstrap roles. Set its ARN as the repository secret `CDK_DEPLOY_ROLE_ARN`.
4. Create the read-only role `<github-cdk-diff-role>`. Its trust is limited to pull requests of this
   repository (OIDC), and it may only assume the bootstrap lookup role. A pull request run cannot
   satisfy the `environment:dev` trust of the deploy role, so the diff needs a separate role.

See `docs/IAM-PERMISSIONS-AND-ROLES.md` for
the role summary.

## Design checks

Checks behind the plan, recorded with what was observed.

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
  `lambda_.Code.from_asset` with local bundling and the recipe of the former per-Lambda deploy
  workflows: `pip install -r requirements.txt -t . --platform manylinux2014_x86_64
  --implementation cp --python-version 3.12 --only-binary=:all: --upgrade` (the CDK build adds `--no-compile`, so the asset holds
  no `.pyc` files of the interpreter that runs the synth). The Lambdas may depend on compiled wheels, which
  this recipe fetches for Linux. `PythonLambda` does this: a local bundling step copies the module
  source and the shared `backend/_shared/miniature_logging` package (both without `tests/`,
  `README.md`, `requirements*.txt` and caches; the package lands in the asset root) and runs the pip
  command above into the asset folder. The asset hash is a custom sha256 over the sorted relative
  paths and contents of the module and of `miniature_logging` (same exclusions), so a change in
  `_shared` changes every asset. The `image` that the CDK bundling options require is never pulled,
  because the local step always succeeds or raises. Only the CI `cdk synth` proves this path,
  since the unit tests do not run pip.
  Note that every module's own `requirements.txt` is installed as it is, so `lambda_upload` also
  ships `boto3-stubs`.
