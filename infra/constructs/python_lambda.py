"""Python Lambda construct: function, log group and least-privilege role.

This folder has no `__init__.py` on purpose: a regular package named
`constructs` here would shadow the PyPI `constructs` package that every
stack imports `Construct` from.
"""

import shutil
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path

import aws_cdk as cdk
import jsii
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs

from constructs import Construct

__all__ = ["LocalPipBundling", "PythonLambda"]

HANDLER = "handler.lambda_handler"
DEFAULT_TIMEOUT_SECONDS = 15
MEMORY_SIZE_MB = 256

# The `image` of BundlingOptions is required by the CDK API, but it is
# never pulled while the local bundling below succeeds.
UNUSED_BUNDLING_IMAGE = "public.ecr.aws/sam/build-python3.12"

# Left out of the asset: tests, docs, requirement files (pip reads them
# from the source folder) and Python caches.
EXCLUDED_FROM_ASSET = (
    "tests",
    "README.md",
    "requirements*.txt",
    "__pycache__",
    "*.pyc",
    ".pytest_cache",
)


def _install_requirements(requirements_file: Path, output_dir: Path) -> None:
    """Install the requirements for the Lambda runtime into a folder.

    The pip options follow the packaging step of the deploy workflows
    (`deploy_paint_lambda.yml`): wheels built for the Lambda platform,
    whatever machine runs the synth. `--no-compile` (not in the
    workflow) keeps the interpreter that runs the synth from writing
    its `.pyc` files into the asset, so the asset hash does not depend
    on the machine.

    Raises:
        subprocess.CalledProcessError: pip failed.
    """
    subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "install",
            "-r",
            str(requirements_file),
            "-t",
            str(output_dir),
            "--platform",
            "manylinux2014_x86_64",
            "--implementation",
            "cp",
            "--python-version",
            "3.12",
            "--only-binary=:all:",
            "--upgrade",
            "--no-compile",
        ],
        check=True,
    )


@jsii.implements(cdk.ILocalBundling)
class LocalPipBundling:
    """Builds a Lambda asset on the local machine, without Docker."""

    def __init__(self, source_dir: Path) -> None:
        """Remember the module folder that holds `requirements.txt`."""
        self._source_dir = source_dir

    def try_bundle(
        self, output_dir: str, options: cdk.BundlingOptions
    ) -> bool:
        """Copy the module source and install its requirements.

        Returns:
            True, so the CDK never falls back to the Docker image.

        Raises:
            subprocess.CalledProcessError: pip failed.
        """
        output_path = Path(output_dir)
        shutil.copytree(
            self._source_dir,
            output_path,
            ignore=shutil.ignore_patterns(*EXCLUDED_FROM_ASSET),
            dirs_exist_ok=True,
        )
        _install_requirements(
            self._source_dir / "requirements.txt", output_path
        )
        return True


class PythonLambda(Construct):
    """A Python 3.12 Lambda with its own log group and role.

    The role has no managed policy: it may only write to the log group
    of this function. The caller adds what the handler needs with
    `role.add_to_policy(...)`.
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        source_dir: Path,
        environment: Mapping[str, str] | None = None,
        timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        """Create the function.

        Args:
            scope: The parent construct.
            construct_id: The construct id.
            source_dir: Module folder with `handler.py` and
                `requirements.txt`; its code and requirements make up
                the asset.
            environment: Environment variables of the function.
            timeout_seconds: Function timeout in seconds (default 15).
                The memory is fixed at 256 MB.
        """
        super().__init__(scope, construct_id)
        self.log_group = logs.LogGroup(
            self, "LogGroup", retention=logs.RetentionDays.ONE_MONTH
        )
        self.role = iam.Role(
            self,
            "Role",
            assumed_by=iam.ServicePrincipal("lambda.amazonaws.com"),
        )
        self.log_group.grant_write(self.role)
        self.function = lambda_.Function(
            self,
            "Function",
            runtime=lambda_.Runtime.PYTHON_3_12,
            handler=HANDLER,
            code=lambda_.Code.from_asset(
                str(source_dir),
                bundling=cdk.BundlingOptions(
                    image=cdk.DockerImage.from_registry(
                        UNUSED_BUNDLING_IMAGE
                    ),
                    local=LocalPipBundling(source_dir),
                ),
            ),
            timeout=cdk.Duration.seconds(timeout_seconds),
            memory_size=MEMORY_SIZE_MB,
            environment=dict(environment) if environment else None,
            log_group=self.log_group,
            role=self.role,
        )
