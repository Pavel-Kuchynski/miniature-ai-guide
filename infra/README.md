# Infrastructure (AWS CDK)

Python AWS CDK app for the miniature-ai-guide infrastructure. It has one `dev` stage and six
stacks. `FoundationStack` defines the jobs table, four S3 buckets, three SQS queues with
dead-letter queues, all under new names, and the CloudFront distribution in front of the frontend
bucket. `ApiStack` adds three Lambdas (upload URL, upload
confirmation, start job) behind an HTTP API with a JWT authorizer on the existing Cognito user
pool; the start-job Lambda sends to the new paint queue.
`WebSocketApiStack` adds the open_connection/close_connection Lambdas behind a WebSocket API with
`$connect` and `$disconnect` routes; `open_connection` validates the Cognito JWT itself, so the
routes have no authorizer. `PipelineStack` adds the paint, bedrock and result Lambdas, each fed by
one of the three queues. `FrontendStack` uploads the built frontend to the frontend bucket and
invalidates the distribution. `MonitoringStack` adds ten CloudWatch alarms for the dead-letter
queues, the pipeline Lambdas and the paint queue (no notifications yet). The live site keeps using
the existing hand-made resources, which this app does not manage, until a later cutover. Every
infrastructure story is reviewed as a `cdk diff` on its pull request.

Nothing in this folder creates or changes AWS resources on its own. The account-side setup
(bootstrap and two IAM roles) is done by hand, see "Account-side setup".

## Module layout

Each class lives in its own module.

| Path | Contents |
|---|---|
| `app.py` | `build_app()`: reads the stage from the CDK context and creates the six stacks `miniature-ai-<stage>-foundation`, `miniature-ai-<stage>-api`, `miniature-ai-<stage>-websocket-api`, `miniature-ai-<stage>-pipeline`, `miniature-ai-<stage>-frontend` and `miniature-ai-<stage>-monitoring` (the others each depend on the first, the pipeline stack also on the WebSocket API stack and the monitoring stack also on the pipeline stack; the API stack takes the jobs table, uploads bucket and paint queue from it, the WebSocket API stack takes the jobs table, the pipeline stack takes the table, three buckets, three queues and the WebSocket stage, the frontend stack takes the frontend bucket and the distribution), passing them the name prefix `miniature-ai-<stage>`, the frontend origin, the distribution origin and the Cognito IDs. The frontend build folder is `frontend/dist` (a missing folder raises, see "Frontend hosting and deploy"). Runs `build_app().synth()` only when executed as the `app` command of `cdk.json` |
| `stage_config.py` | `StageConfig` (frozen dataclass: `stage`, `account`, `region`, `frontend_origin`, `cognito_user_pool_id`, `cognito_client_id`, `openai_secret_name`) and `load_stage_config(stage)` |
| `constants.py` | Values both stacks use: the local development origin `http://localhost:5173` and the CORS preflight cache time (3000 s), so the bucket and API CORS lists cannot drift |
| `constructs/python_lambda.py` | `PythonLambda(scope, id, *, source_dir, environment, timeout_seconds=15)`: a Python 3.12 function (256 MB, 15 s timeout unless `timeout_seconds` says otherwise) with its own log group (one month retention) and its own role (no managed policy, only log writes to that group). The asset is built by local pip bundling, see "Lambda packaging without Docker". The folder has no `__init__.py` on purpose (it would shadow the PyPI `constructs` package) |
| `api_stack.py` | `ApiStack(scope, id, *, name_prefix, stage_name, frontend_origin, distribution_origin, cognito_user_pool_id, cognito_client_id, jobs_table, uploads_bucket, paint_queue)`: the three Lambdas with their roles, the HTTP API `<prefix>-api` with one stage named after the stage (`dev`), the JWT authorizer, the three routes and the output `ApiUrl`. See "API stack" |
| `websocket_api_stack.py` | `WebSocketApiStack(scope, id, *, name_prefix, stage_name, cognito_user_pool_id, cognito_client_id, jobs_table)`: the open_connection/close_connection Lambdas with their roles, the WebSocket API `<prefix>-websocket-api` with one stage named after the stage (`dev`), the `$connect`/`$disconnect` routes (no authorizer) and the output `WebSocketApiUrl`. See "WebSocket API stack" |
| `pipeline_stack.py` | `PipelineStack(scope, id, *, name_prefix, openai_secret_name, jobs_table, uploads_bucket, paint_bucket, static_bucket, paint_queue, guide_creation_queue, result_queue, web_socket_stage)`: the paint, bedrock and result Lambdas with their roles and SQS event sources. See "Pipeline stack" |
| `foundation_stack.py` | `FoundationStack(scope, id, *, name_prefix, frontend_origin)`: the jobs table `<prefix>-jobs` (key `jobId`, index `connectionId-index`, TTL `ttl`, point-in-time recovery, retained), the buckets `<prefix>-uploads`, `-paint`, `-static` and `-frontend` (private, encrypted, SSL-only, retained; uploads expire after 1 day, paint after 3; CORS on uploads and paint with `frontend_origin`, localhost and the distribution origin), the CloudFront distribution (OAC) in front of the frontend bucket (`self.distribution`), the queues `<prefix>-paint`, `-guide-creation` and `-result`, each with a `-dlq` queue, and one output per table, bucket and main queue name plus the distribution domain name and ID |
| `monitoring_stack.py` | `MonitoringStack(scope, id, *, name_prefix, paint_queue, dead_letter_queues, lambda_functions)`: ten CloudWatch alarms and nothing else (no SNS topic, no alarm or OK actions). See "Monitoring stack" |
| `access_logs.py` | `enable_access_logs(scope, stage)`: gives an HTTP or WebSocket stage JSON access logs (request ID, IP, time, route key, status, error message) in a new log group with 30-day retention. Used by `ApiStack` and `WebSocketApiStack`. See "Access logs" |
| `frontend_stack.py` | `FrontendStack(scope, id, *, frontend_bucket, distribution, frontend_dist_path)`: one `BucketDeployment` of the built frontend (`frontend/dist`) into the frontend bucket with a `/*` invalidation of the distribution. See "Frontend hosting and deploy" |
| `assets/` | The seed files of the static bucket: `prompts/paint_images_prompt.txt`, `prompts/miniature-photo-to-rgb-prompt.md` and `vallejo/vallejo_colors.csv`. Copied byte for byte, see "Seed of the static bucket" |
| `cdk.json` | `"app": "python app.py"`, the context value `"stage": "dev"` and the default feature flags written by `cdk init` |
| `requirements.txt` | Exact pins of `aws-cdk-lib` and `constructs` |
| `requirements-dev.txt` | `-r requirements.txt`, `pytest` and `cdk-nag` (exact pin; `cdk-nag` 3.x does not work with the pinned `aws-cdk-lib`, its aspect fails at synth) |
| `pytest.ini` | `pythonpath = .` so `pytest infra/tests` works from the repository root |
| `tests/` | `test_stage_config.py`; `test_foundation_stack.py` (assertions on the synthesised template: table, buckets, queues, distribution, outputs, names); `test_frontend_stack.py` (the deployment, its target and invalidation, a missing build folder); `test_python_lambda.py` (the construct and the bundling helper, with `subprocess.run` faked); `test_api_stack.py` (routes, authorizer, CORS, stage and its access logs, environment and role statements of the three functions); `test_websocket_api_stack.py` (routes, no authorizer, stage and its access logs, environment and role statements of the two functions); `test_pipeline_stack.py` (event sources, timeouts, environment, role statements, Bedrock ARNs, secret handling); `test_monitoring_stack.py` (the ten alarms, their names, dimensions and thresholds, no actions); `test_app.py` |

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

## API stack

`ApiStack` (`miniature-ai-<stage>-api`) runs the code of `backend/lambda_upload`,
`backend/upload-confirmation` and `backend/start_job` as CDK-managed functions. The hand-made API
and functions are untouched, and so is the frontend: it keeps pointing at the hand-made API until a
later story switches it over. To try the new API, put its URL into a local, git-ignored
`frontend/.env.local` (see `frontend/README.md`).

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
- **Roles.** Each function has its own role with no managed policy. Every role may write to the log
  group of its own function (`logs:CreateLogStream`, `logs:PutLogEvents`), plus:

| Function | Environment variables | Role statements |
|---|---|---|
| `lambda_upload` | `UPLOAD_BUCKET_NAME` | `s3:PutObject` on `<uploads-bucket>/uploads/*` (the presigned PUT is signed with this role) |
| `upload-confirmation` | `UPLOAD_BUCKET_NAME`, `JOBS_TABLE_NAME` | `s3:ListBucket` on the uploads bucket, only for the prefix `uploads/*`; `dynamodb:PutItem` and `dynamodb:GetItem` on the jobs table |
| `start_job` | `UPLOAD_BUCKET_NAME`, `JOBS_TABLE_NAME`, `PAINT_QUEUE_URL` | `s3:ListBucket` as above; `dynamodb:GetItem` and `dynamodb:UpdateItem` on the jobs table; `sqs:SendMessage` on the paint queue |

The buckets and queues use S3 and SQS managed encryption, so the roles need no KMS permission. The
tests compare each statement list exactly, so a new action has to be added on purpose.

## WebSocket API stack

`WebSocketApiStack` (`miniature-ai-<stage>-websocket-api`) runs the code of
`backend/open_connection` and `backend/close_connection` as CDK-managed functions. The hand-made
WebSocket API and functions are untouched, and so is the frontend: it keeps pointing at the
hand-made WebSocket API until a later story switches it over.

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
  log group of its own function (`logs:CreateLogStream`, `logs:PutLogEvents`), plus:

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
`FoundationStack`. The hand-made functions are untouched; until they are switched off, two
consumers on one queue are possible (the cutover is a separate change).

- **Wiring.** The stack takes the jobs table, the uploads, paint and static buckets, the three
  queues and the WebSocket stage as arguments, and depends on `FoundationStack` and
  `WebSocketApiStack`.
- **Event sources.** `paint` reads the paint queue, `bedrock` the guide-creation queue and `result`
  the result queue. Each mapping has batch size 1, because no handler reports partial batch
  failures. The queues keep their dead-letter queues (3 receives).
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
- **Roles.** Each function has its own role with no managed policy, with log writes to its own log
  group and exact grants on the jobs table, buckets and queues named in `pipeline_stack.py`
  (prefix-limited S3 object and list grants, `sqs:SendMessage` on the target queues; the SQS
  consume statements come from the event source). The tests compare each statement list exactly.

| Function | Environment variables |
|---|---|
| `paint` | `UPLOAD_BUCKET_NAME`, `STATIC_BUCKET_NAME`, `PAINT_BUCKET_NAME`, `JOBS_TABLE_NAME`, `GUIDE_CREATION_QUEUE_URL`, `RESULT_QUEUE_URL`, `OPENAI_MODEL`, `OPENAI_API_KEY_SECRET_NAME` |
| `bedrock` | `PAINT_BUCKET_NAME`, `STATIC_BUCKET_NAME`, `JOBS_TABLE_NAME`, `RESULT_QUEUE_URL`, `BEDROCK_MODEL_ID` |
| `result` | `PAINT_BUCKET_NAME`, `STATIC_BUCKET_NAME`, `JOBS_TABLE_NAME`, `VITE_WS_BASE_URL` |

## Access logs

The stage of the HTTP API and the stage of the WebSocket API each write one JSON line per request
(`requestId`, `ip`, `requestTime`, `routeKey`, `status`, `errorMessage`) to their own CloudWatch
log group, kept for 30 days (`access_logs.py`). The Lambda log groups were already kept for 30 days
(`PythonLambda`) and are unchanged. The L2 stages take no log format, so the L1 stage of each is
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
(`miniature-ai-<stage>-frontend`) that uploads the built app. The hand-made bucket, its
distribution and the `deploy-frontend.yml` sync stay in place until a later cutover, so two deploy
paths exist for now.

- **Distribution.** Created inside `_create_buckets` of `FoundationStack`, right after the frontend
  bucket and before the uploads and paint buckets, because their CORS rules need its origin and CDK
  copies the origin list when a rule is built. Origin access control (OAC) to the bucket,
  `index.html` as default object, 403 and 404 answered with `/index.html` and status 200, viewers
  redirected to HTTPS, price class `PriceClass_100` (Europe and North America). The bucket policy
  allows only `s3:GetObject` for the CloudFront service principal on this distribution. The
  distribution refers only to the frontend bucket, so there is no circular dependency (a test
  synthesises the app to prove it).
- **CORS: hand-made buckets vs CDK-owned buckets.** The CORS rules of the CDK-owned uploads and
  paint buckets (`foundation_stack.py`) and the CORS of the CDK-owned HTTP API (`api_stack.py`)
  are set in code and allow `FRONTEND_ORIGIN`, `http://localhost:5173` and the distribution
  origin, so do not edit them by hand in the console. The CDK frontend and static buckets have no
  CORS. The manual CORS steps for the hand-made buckets stay valid until the cutover, because the
  live site still uses those buckets.
- **Outputs of `FoundationStack`.** `FrontendDistributionDomainName` and `FrontendDistributionId`,
  next to the existing name outputs.
- **`FrontendStack(scope, id, *, frontend_bucket, distribution, frontend_dist_path)`.** One
  `BucketDeployment` of `frontend/dist` into the frontend bucket that invalidates `/*` on the
  distribution. It has no `name_prefix` (it names no resource) and exports nothing, and
  `FoundationStack` does not depend on it. It adds the deployment's helper Lambda and role to its
  stack.
- **`frontend/dist` must exist.** `build_app()` raises `Cannot find asset` when it is missing, there
  is no silent skip. `build_app(context, frontend_dist_path)` takes the folder as a test hook.
- **Frontend configuration.** The pool ID, client ID, Hosted UI domain and redirect URLs are no longer
  in `frontend/src/auth.js`; they are build-time `VITE_*` values, see "GitHub repository secret and
  variables" and `frontend/README.md`.

### Before merging to main (GitHub variables)

Create the repository (or environment) variables `COGNITO_HOSTED_UI_DOMAIN` and
`FRONTEND_REDIRECT_URLS` **before** this change is merged to `main`. This is separate from the
deploy procedure below, which happens after the merge. `deploy-frontend.yml` runs on every push to
`main` and now builds these values into the frontend. Without them it fails at "Verify required
configuration". It fails closed, so no wrong build is shipped, but the existing site is not
updated until the variables exist.

- `COGNITO_HOSTED_UI_DOMAIN`: the current Hosted UI domain, host name only, no scheme.
- `FRONTEND_REDIRECT_URLS`: comma-separated; the current frontend origin of the old site plus the
  local development origin (`localhost`). The distribution origin is added later, in step 4 below.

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
and the run fails at the start if one is empty. The old `deploy_*.yml` and `deploy-frontend.yml`
also run on the same merge and update the hand-made resources until the cutover.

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
   returns the app, and sign-in works end to end; the old site still signs in.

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
- `FRONTEND_ORIGIN` stays the origin of the existing site. The origin of the CDK distribution
  (`https://<distribution domain>`) is added to it, not substituted: the uploads and paint bucket
  CORS and the HTTP API CORS allow `FRONTEND_ORIGIN`, `http://localhost:5173` and the distribution
  origin, so the old site keeps working until the cutover.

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
| `AWS_REGION` | used now | Target region. It already exists and is shared with the deploy workflows |
| `FRONTEND_ORIGIN` | used now | CloudFront origin of the existing site (a public URL, not sensitive); it stays allowed next to the CDK distribution origin. Read only by the `diff` job; tests and synth use a placeholder. Must be created before the `diff` job can pass |
| `COGNITO_USER_POOL_ID` | used now | Existing Cognito user pool the API authorizer trusts, in the `<region>_<id>` form. Read only by the `diff` job; tests and synth use a placeholder. Must be created before the `diff` job can pass |
| `COGNITO_CLIENT_ID` | used now | Existing Cognito app client (the token audience), letters and digits only: a space, line break or hyphen fails the config check, and the error does not print the value. Read only by the `diff` job; tests and synth use a placeholder. Must be created before the `diff` job can pass |
| `OPENAI_SECRET_NAME` | used now | Name of the Secrets Manager secret with the OpenAI key (a JSON secret with the key `OPENAI_API_KEY`). Read only by the `diff` job; tests and synth use a placeholder. Must be created before the `diff` job can pass |
| `COGNITO_HOSTED_UI_DOMAIN` | used by `deploy-frontend.yml` and `deploy.yml` | Cognito Hosted UI domain (host name, no scheme), built into the frontend as `VITE_COGNITO_HOSTED_UI_DOMAIN`. Not read by the CDK app. Set once by hand |
| `FRONTEND_REDIRECT_URLS` | used by `deploy-frontend.yml` and `deploy.yml` | Comma-separated sign-in and sign-out redirect URLs registered on the Cognito app client, built into the frontend as `VITE_FRONTEND_REDIRECT_URLS`. Not read by the CDK app. Set once by hand; it must include the distribution origin before the first `deploy.yml` run, or sign-in on that site fails |
| `VITE_API_BASE_URL`, `VITE_WS_BASE_URL` | used by `deploy-frontend.yml` only | Not used by `deploy.yml` or the CDK path: `deploy.yml` reads `ApiUrl` and `WebSocketApiUrl` from the stack outputs of the same run. They stay for the old workflow until the cutover |
| `ALARM_EMAIL` | later stories | Address for alarm notifications. Not read by the app yet |

`COGNITO_USER_POOL_ID` and `COGNITO_CLIENT_ID` are also built into the frontend
(`VITE_COGNITO_USER_POOL_ID`, `VITE_COGNITO_CLIENT_ID`) by `deploy-frontend.yml`. No workflow
writes the stack outputs into variables (the default `GITHUB_TOKEN` cannot), so the developer
copies them by hand after the first deploy, see "Frontend hosting and deploy".

The values of both Cognito variables show in the public `cdk diff` log (the authorizer issuer URL
holds the pool ID). That is accepted: they are already public in the frontend source.

`AWS_DEPLOY_ROLE_ARN` belongs to the existing `deploy_*.yml` and `deploy-frontend.yml` workflows
and is unchanged by this work. The stacks need no "later stories" variable, so `ALARM_EMAIL` is not
created as a variable yet.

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

**cdk-nag report (optional).** `CDK_NAG=1` adds the cdk-nag `AwsSolutionsChecks` to the app
(`build_app`), so `cdk synth` prints its findings as warnings and errors. Without the variable (or
with any other value) no aspect is added and synth, tests and deploy behave as before; the
template is the same either way. The checks need `pip install -r infra/requirements-dev.txt`. There
are no suppressions, so the report lists every finding, and a synth with the switch on exits with
an error while findings of level error exist. CI runs it in a separate, non-blocking step, see
"CI: `infra_ci.yml`".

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
`backend/close_connection/**`, `backend/paint/**`, `backend/bedrock/**`, `backend/result/**`), the
frontend (`frontend/**`, because `FrontendStack` deploys its build) or the workflow file, and on
`workflow_dispatch`. Runs for the same ref cancel each other.

| Job | What it does |
|---|---|
| `test-and-synth` | No AWS access and no OIDC token. Python 3.12, Node 24, installs `infra/requirements.txt` and `infra/requirements-dev.txt`, installs the pinned CLI, builds the frontend (`npm ci`, `npm run build` in `frontend/`, placeholder `VITE_*` values), runs `pytest infra/tests` from the repository root and `cdk synth` in `infra/`, then a second `cdk synth` with `CDK_NAG=1` in a step with `continue-on-error: true` that prints the cdk-nag findings in the log (a report, never a gate; it writes to a temporary output folder). All of them use dummy account, region, frontend origin and Cognito values and no repository variables. `cdk synth` runs the real pip bundling of the eight Lambda assets |
| `diff` | Runs after `test-and-synth`. Builds the frontend the same way (the diff also synthesises, and synth fails without `frontend/dist`), assumes the read-only role through OIDC and runs `cdk diff`, which bundles the assets the same way (it needs `pip` and network access on the runner) |

The CI build uses placeholder `VITE_*` values and is never deployed. The build that is deployed is
made by the developer with the real values, see "Frontend hosting and deploy".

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

The workflow can only be proven by a run on a pull request. It has not run yet.

## Account-side setup

These steps change the shared AWS account. They are manual and approval-gated, and are never part
of a pull request or of any workflow. The step-by-step instructions are in issue #109. The roles
are created by hand, not by CDK, because CDK needs them before it can deploy anything.

1. Set the repository secret `CDK_DIFF_ROLE_ARN` (`AWS_REGION` exists). Optionally delete the
   repository variables `AWS_ACCOUNT_ID` and `CDK_DIFF_ROLE_ARN`, which the workflow no longer uses.
2. Bootstrap the target account and region with the defaults (default qualifier, bootstrap bucket,
   ECR repository and `cdk-*` roles), using the developer's own admin identity.
3. Create the deploy role `<github-cdk-deploy-role>`. Its trust is limited to this repository
   (OIDC): the required subject is `environment:dev` of this repository (the `deploy` job of
   `deploy.yml` runs in that environment, so its token carries only that environment subject), and it may only assume
   the `cdk-*` bootstrap roles. Set its ARN as the repository secret `CDK_DEPLOY_ROLE_ARN`.
4. Create the read-only role `<github-cdk-diff-role>`. Its trust is limited to pull requests of this
   repository (OIDC), and it may only assume the bootstrap lookup role. A pull request run cannot
   satisfy the `environment:dev` trust of the deploy role, so the diff needs a separate role.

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
  `lambda_.Code.from_asset` with local bundling and the recipe the existing deploy workflows
  already use: `pip install -r requirements.txt -t . --platform manylinux2014_x86_64
  --implementation cp --python-version 3.12 --only-binary=:all: --upgrade` (see
  `.github/workflows/deploy_paint_lambda.yml`; the CDK build adds `--no-compile`, so the asset holds
  no `.pyc` files of the interpreter that runs the synth). The Lambdas may depend on compiled wheels, which
  this recipe fetches for Linux. `PythonLambda` does this: a local bundling step copies the module
  source (without `tests/`, `README.md`, `requirements*.txt` and caches) and runs the pip command
  above into the asset folder. The `image` that the CDK bundling options require is never pulled,
  because the local step always succeeds or raises. Its first real run is the `cdk synth` of the
  API stack story; the unit tests do not run pip, so only the CI synth proves this path.
  Note that every module's own `requirements.txt` is installed as it is, so `lambda_upload` also
  ships `boto3-stubs`.
