# IAM Configuration roles and permissions.

Note: the execution roles of the paint, bedrock and result Lambdas are defined by `PipelineStack` (`infra/pipeline_stack.py`).

## CDK Roles.

**Description:** The `infra/` CDK app (see `infra/README.md`) needs two IAM roles besides the bootstrap roles that `cdk bootstrap` creates (default qualifier, `cdk-*` names). Both are created by hand, not by CDK, and both are assumed by GitHub Actions through the OIDC provider that already exists in the account. The step-by-step instructions are in issue #109.

**RoleName:** `<github-cdk-deploy-role>`\
**Purpose:** Assumed by the `deploy` job of `deploy.yml` to run `cdk deploy` on merge to `main` or manual dispatch. Its ARN is stored in the repository secret `CDK_DEPLOY_ROLE_ARN`.\
**Trust:** OIDC, limited to this repository and to the `dev` environment: the required subject is `repo:<owner>/<repo>:environment:dev`. The deploy job runs in the `dev` environment, so its token carries only that environment subject (not the `main` ref subject), and the trust must allow exactly that subject. The job is guarded by `if: github.ref == 'refs/heads/main'`, and the `dev` environment is restricted to the `main` deployment branch (a manual GitHub setting), so a run from another branch cannot reach this role.\
**Permissions:** `sts:AssumeRole` on the `cdk-*` bootstrap roles only (`<cdk-bootstrap-roles-arn>`). The bootstrap roles hold the real deployment permissions.

**RoleName:** `<github-cdk-diff-role>`\
**Purpose:** Assumed by the `diff` job of `infra_ci.yml` to run `cdk diff` on pull requests. Its ARN is stored in the repository secret `CDK_DIFF_ROLE_ARN`. Fork pull requests get no OIDC token and do not use it.\
**Trust:** OIDC, limited to pull requests of this repository.\
**Permissions:** `sts:AssumeRole` on the bootstrap lookup role only (`<cdk-lookup-role-arn>`). It cannot assume the deploy role of the bootstrap or write anything. A pull request run cannot satisfy the `main`-only trust of `<github-cdk-deploy-role>`, so the diff needs this separate role.
