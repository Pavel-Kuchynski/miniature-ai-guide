# Packaging Lambda code

Packaging is done by the CDK app, not by workflows. `infra/constructs/python_lambda.py` (`PythonLambda`, `LocalPipBundling`) builds each Lambda asset with `pip` during `cdk synth` (no Docker). Runtime and architecture are python3.12 on x86_64.

## What the construct does

- Copies `backend/<module>/` into the asset and leaves out `tests`, `README.md`, `requirements*.txt`, `__pycache__`, `*.pyc` and `.pytest_cache`.
- Installs the module's `requirements.txt` into the asset with `--platform manylinux2014_x86_64 --implementation cp --python-version 3.12 --only-binary=:all: --upgrade --no-compile`, so compiled wheels (pydantic-core, Pillow, cryptography) match the Lambda platform whatever machine runs the synth.

## Rules for a module

- `boto3`, `botocore` and `s3transfer` are provided by the Lambda runtime and `boto3-stubs*`/`mypy-boto3-*` are dev-only; keep them out of what has to be bundled (see the construct and `infra/README.md` for how the current modules handle it).
- Handler is `handler.lambda_handler`.
- Changing packaging means editing the construct and its tests (`pytest infra/tests`), then `cdk synth` with placeholder values (see `infra/README.md`). If the Lambda moves to arm64, change the platform flag in the construct.
