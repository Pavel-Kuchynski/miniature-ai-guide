---
name: workflows-skill
description: Create a new GitHub Actions workflow or change an existing one in .github/workflows/ by delegating to the devops subagent with this repository's workflow rules. Use this skill whenever the user asks to change a trigger, test step or AWS auth in an existing workflow, add a CI job, fix a failing pipeline run, or says things like "update deploy.yml", "add a job to infra_ci.yml", "add concurrency/environment to the deploy". Not for application code (use python-developer / javascript-developer) and not for changing CDK stacks or AWS resources (use the aws-architect / devops agents).
---
# Workflows skill

You are the orchestrator. You do not write the workflow yourself. You gather the facts, brief the `devops` subagent, then verify the result. The rules live in `references/` next to this file; subagents do not inherit skills, so the brief must give the agent the absolute paths of the files it has to read.

```
request -> [1 gather facts] -> [2 brief devops] -> [3 verify diff] -> [4 report]
            you                 devops subagent     you
```

## Rules index

Read the files that match the task (and pass the same paths to the agent). Paths are relative to `.claude/skills/workflows-skill/`.

| File | Covers | Read when |
|---|---|---|
| `references/cdk-deploy-workflow.md` | the workflows in `.github/workflows/`, naming, header comment, triggers, permissions/concurrency, deploy job, tests | any workflow, new or changed |
| `references/packaging.md` | how the CDK construct bundles Lambda code | the task touches packaging or dependencies |
| `references/security.md` | OIDC, permissions, action pinning, injection, IAM scoping | always |

## Reference workflows

Copy conventions from the closest existing file in `.github/workflows/`:

| Need | Copy from |
|---|---|
| CDK deploy (environment, OIDC, two-phase deploy) | `deploy.yml` |
| PR gate for infra (tests, synth, diff) | `infra_ci.yml` |
| PR test matrix | `run_unit_tests.yml` |
| Lint gate | `lint.yml` |

## Step 1: Gather facts

Decide whether this is a new workflow or a change to an existing one, then collect what the agent needs. Read these yourself so the brief is concrete:

- **New backend module:** it is added to the CDK app, not to a new workflow. Check that the discovery steps of `deploy.yml`, `infra_ci.yml` and `run_unit_tests.yml` pick up its `tests/` folder and the test framework matches.
- **Change to an existing workflow:** the current file plus the closest sibling from the table above.
- **Pipeline failure:** the run link or log. If `gh` is available, `gh run view <id> --log-failed`.

Ask the user only for what you cannot infer: whether a change needs manual approval in the `dev` environment, and any trigger other than push to `main`. Otherwise use the defaults in the references.

## Step 2: Brief the devops subagent

Launch the `devops` agent (Agent tool, `subagent_type: "devops"`). The prompt must contain:
- the task and the exact files to create or edit;
- the facts from Step 1 (module, test framework, dependencies, env vars, trigger);
- the absolute paths of the reference files to read first (at least `cdk-deploy-workflow.md` and `security.md`, plus `packaging.md` as relevant) and the sibling workflow to copy from;
- constraints: edit files only, do not commit or push, do not run mutating AWS CLI commands, report in under 200 words what changed per file and anything skipped.

## Step 3: Verify

Do not trust the summary. Run `git diff -- .github/workflows` and check against the reference files and the checklist below. Validate YAML syntax of every changed file (`python -c "import yaml; yaml.safe_load(open(f))"`). If something is off, send the agent a specific correction (SendMessage to the same agent). One correction round is normally enough.

## Step 4: Report

Two or three sentences: which files changed, anything left for the user to configure in GitHub/AWS (repo variables and secrets, IAM role permissions, Environment reviewers), and that nothing was committed.

## Checklist before reporting

- [ ] File name, `name:` and header comment match what the workflow does; prerequisites are listed.
- [ ] Path filter of a deploy workflow includes the workflow file itself.
- [ ] `permissions`, `concurrency` and `env` blocks are present and match the pattern.
- [ ] Tests gate the deploy; the test command matches the module's framework.
- [ ] OIDC auth, role ARN from a secret, values from `vars.*`.
- [ ] No secrets, no hardcoded ARNs, account IDs or names, YAML parses (and `actionlint` is clean if available).
- [ ] Report lists the repo variables, secrets and AWS setup the user still has to do.
