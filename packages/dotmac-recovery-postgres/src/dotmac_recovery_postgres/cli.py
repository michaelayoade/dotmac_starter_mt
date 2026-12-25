"""`dotmac-recovery-postgres`: attended capture and read-only verification.

Both subcommands refuse to run in an environment where another distribution
declares Foundation execution bindings. Output carries names, counts, codes and
digests only. `capture` is a DRY RUN unless `--apply` is given.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from dotmac_deployment_foundation.errors import DeploymentFoundationError
from dotmac_deployment_foundation.recovery import load_manifest
from dotmac_deployment_foundation.spec import ProductDeploymentSpec

from .age import Age
from .capture import capture
from .config import DEFAULT_CONFIG_PATH, RecoveryConfig, load_config
from .environment import require_dedicated_environment
from .runtime import ContainerExec, DockerExec
from .verify_restored import verify_restored

__all__ = ["build_parser", "main"]

EXIT_OK = 0
EXIT_REFUSED = 1
EXIT_USAGE = 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dotmac-recovery-postgres",
        description=(
            "Capture a PostgreSQL recovery bundle (age-encrypted, custody-recorded) "
            "and verify a restored database against it. Read-only against the "
            "serving database; install only in a dedicated rehearsal environment."
        ),
    )
    parser.add_argument(
        "--config",
        default=str(DEFAULT_CONFIG_PATH),
        help="root-owned installation config",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    cap = sub.add_parser(
        "capture",
        help="snapshot-consistent capture; DRY RUN unless --apply",
    )
    cap.add_argument(
        "--descriptor", required=True, help="the product's deploy descriptor"
    )
    cap.add_argument(
        "--apply", action="store_true", help="write the bundle (default: dry run)"
    )
    ver = sub.add_parser(
        "verify-restored",
        help="read-only: compare a restored database with the bundle",
    )
    ver.add_argument("--manifest", required=True)
    ver.add_argument("--database", required=True)
    which = ver.add_mutually_exclusive_group(required=True)
    which.add_argument(
        "--descriptor", help="the descriptor whose isolation invariants are checked"
    )
    which.add_argument(
        "--no-isolation-checks",
        action="store_true",
        help="EXPLICITLY skip the descriptor's isolation invariants (recorded in "
        "the output; catalogue and heads are still compared)",
    )
    return parser


def main(argv: Sequence[str] | None = None, *, trusted_uid: int = 0) -> int:
    """`trusted_uid` is a keyword for tests only; the command line has no such flag."""
    args = build_parser().parse_args(argv)
    try:
        require_dedicated_environment()
        config = load_config(args.config, trusted_uid=trusted_uid)
        age = Age(config.age_binary)
        exec_ = DockerExec(config.docker_binary)
        if args.command == "capture":
            return _capture(args, config, age, exec_, trusted_uid)
        return _verify(args, config, age, exec_, trusted_uid)
    except DeploymentFoundationError as exc:
        code = getattr(exc, "code", "")
        print(
            f"refused [{code}]: {exc}" if code else f"refused: {exc}", file=sys.stderr
        )
        return EXIT_REFUSED


def _capture(
    args: argparse.Namespace,
    config: RecoveryConfig,
    age: Age,
    exec_: ContainerExec,
    trusted_uid: int,
) -> int:
    spec = ProductDeploymentSpec.load(args.descriptor)
    result = capture(
        config,
        exec_=exec_,
        age=age,
        product=spec.product,
        environment=spec.environment,
        source_revision=spec.source_revision,
        product_image=spec.image,
        apply=args.apply,
        trusted_uid=trusted_uid,
        log=print,
    )
    print(f"postgres major     {result.postgres_major}")
    print(f"database bytes     {result.database_bytes}")
    print(f"free bytes         {result.free_bytes}")
    print(f"role closure       {list(result.role_closure)}")
    print(f"superusers omitted {list(result.excluded_superusers)}")
    print(f"migration heads    {list(result.migration_heads)}")
    expected = tuple(sorted(spec.migration.expected_heads))
    if expected and expected != tuple(sorted(result.migration_heads)):
        print(
            "NOTE: the descriptor's expected_heads differ from the captured heads; "
            "restore-rehearsal will refuse this bundle until they agree"
        )
    if not result.applied:
        print("DRY RUN. Nothing was written. Re-run with --apply to capture.")
        return EXIT_OK
    print(f"bundle {result.manifest_digest}")
    for component, digest in sorted(result.ciphertext_sha256.items()):
        print(f"  ciphertext {component} sha256:{digest}")
    return EXIT_OK


def _verify(
    args: argparse.Namespace,
    config: RecoveryConfig,
    age: Age,
    exec_: ContainerExec,
    trusted_uid: int,
) -> int:
    manifest = load_manifest(Path(args.manifest).read_bytes())
    isolation: Sequence[Any] = ()
    if args.descriptor:
        spec = ProductDeploymentSpec.load(args.descriptor)
        isolation = spec.database.isolation if spec.database else ()
    result = verify_restored(
        config,
        manifest,
        database=args.database,
        exec_=exec_,
        age=age,
        isolation=isolation,
        trusted_uid=trusted_uid,
    )
    print(f"bundle {manifest.sha256_digest()}")
    if args.no_isolation_checks:
        print("  isolation invariants NOT CHECKED (--no-isolation-checks was given)")
    else:
        print(f"  isolation invariants checked: {len(isolation)}")
    print(f"  baseline heads {list(result.baseline_heads)}")
    print(f"  restored heads {list(result.migration_heads)}")
    for finding in result.findings:
        print(f"  finding: {finding}", file=sys.stderr)
    print(f"{len(result.findings)} finding(s)")
    return EXIT_OK if result.clean else EXIT_REFUSED


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
