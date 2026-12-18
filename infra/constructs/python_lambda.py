"""Python Lambda construct: function and least-privilege role.

This folder has no `__init__.py` on purpose: a regular package named
`constructs` here would shadow the PyPI `constructs` package that every
stack imports `Construct` from.
"""

import fnmatch
import hashlib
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

__all__ = ["LocalPipBundling", "PythonLambda", "compute_asset_hash"]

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

# The shared logging package that every Lambda asset carries.
DEFAULT_SHARED_PACKAGE_DIR = (
    Path(__file__).resolve().parents[2]
    / "backend"
    / "_shared"
    / "miniature_logging"
)


def _is_excluded(relative_path: Path) -> bool:
    """Tell whether a path is left out of the asset (same patterns)."""
    return any(
        fnmatch.fnmatch(part, pattern)
        for part in relative_path.parts
        for pattern in EXCLUDED_FROM_ASSET
    )


def _update_with_tree(
    digest: "hashlib._Hash",
    root: Path,
    label: str,
    included: tuple[str, ...] = (),
) -> None:
    """Feed sorted relative paths and contents of a tree to a digest.

    `included` lists relative paths hashed although they match an
    exclusion pattern.
    """
    files = sorted(
        path.relative_to(root)
        for path in root.rglob("*")
        if path.is_file()
        and (
            path.relative_to(root).as_posix() in included
            or not _is_excluded(path.relative_to(root))
        )
    )
    for relative in files:
        digest.update(f"{label}/{relative.as_posix()}\0".encode())
        digest.update((root / relative).read_bytes())
        digest.update(b"\0")


def compute_asset_hash(source_dir: Path, shared_package_dir: Path) -> str:
    """Hash the module folder and the shared package for the asset.

    The CDK hashes only the source folder, so a change in the shared
    package would not change the asset. Excluded files (tests, caches,
    docs) are skipped, as in the copy. The module's `requirements.txt`
    is hashed because bundling installs from it; `requirements-dev.txt`
    is not.

    Returns:
        The hex sha256 digest.
    """
    digest = hashlib.sha256()
    _update_with_tree(
        digest, source_dir, "module", included=("requirements.txt",)
    )
    _update_with_tree(digest, shared_package_dir, "miniature_logging")
    return digest.hexdigest()


def _install_requirements(requirements_file: Path, output_dir: Path) -> None:
    """Install the requirements for the Lambda runtime into a folder.

    The platform flags (`--platform`, `--implementation`,
    `--python-version`, `--only-binary`) make pip fetch wheels built
    for the Lambda platform, whatever machine runs the synth.
    `--no-compile` keeps the interpreter that runs the synth from
    writing its `.pyc` files into the asset, so the asset hash does
    not depend on the machine.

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

    def __init__(
        self,
        source_dir: Path,
        shared_package_dir: Path = DEFAULT_SHARED_PACKAGE_DIR,
    ) -> None:
        """Remember the module folder and the shared package folder.

        Args:
            source_dir: Module folder that holds `requirements.txt`.
            shared_package_dir: The `miniature_logging` package folder,
                copied into the asset root.
        """
        self._source_dir = source_dir
        self._shared_package_dir = shared_package_dir

    def try_bundle(
        self, output_dir: str, options: cdk.BundlingOptions
    ) -> bool:
        """Copy the module and shared package, install requirements.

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
        shutil.copytree(
            self._shared_package_dir,
            output_path / self._shared_package_dir.name,
            ignore=shutil.ignore_patterns(*EXCLUDED_FROM_ASSET),
            dirs_exist_ok=True,
        )
        _install_requirements(
            self._source_dir / "requirements.txt", output_path
        )
        return True


class PythonLambda(Construct):
    """A Python 3.12 Lambda with its own role, writing to a shared log group.

    The log group is created once by the foundation stack and passed in;
    the construct creates none. The role has no managed policy: it may
    only write to that log group. The caller adds what the handler needs
    with `role.add_to_policy(...)`.
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        source_dir: Path,
        log_group: logs.ILogGroup,
        log_level: str,
        environment: Mapping[str, str] | None = None,
        timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
        shared_package_dir: Path = DEFAULT_SHARED_PACKAGE_DIR,
    ) -> None:
        """Create the function.

        Args:
            scope: The parent construct.
            construct_id: The construct id.
            source_dir: Module folder with `handler.py` and
                `requirements.txt`; its code and requirements make up
                the asset.
            log_group: The shared log group the function writes to; the
                role may write to it and to no other log group.
            log_level: Value of the `LOG_LEVEL` variable; it wins over
                a `LOG_LEVEL` in `environment`.
            environment: Environment variables of the function.
            timeout_seconds: Function timeout in seconds (default 15).
                The memory is fixed at 256 MB.
            shared_package_dir: The `miniature_logging` folder bundled
                into the asset; its content is part of the asset hash.
        """
        super().__init__(scope, construct_id)
        self.log_group = log_group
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
                asset_hash=compute_asset_hash(
                    source_dir, shared_package_dir
                ),
                bundling=cdk.BundlingOptions(
                    image=cdk.DockerImage.from_registry(
                        UNUSED_BUNDLING_IMAGE
                    ),
                    local=LocalPipBundling(
                        source_dir, shared_package_dir
                    ),
                ),
            ),
            timeout=cdk.Duration.seconds(timeout_seconds),
            memory_size=MEMORY_SIZE_MB,
            environment={**(environment or {}), "LOG_LEVEL": log_level},
            log_group=self.log_group,
            role=self.role,
        )
