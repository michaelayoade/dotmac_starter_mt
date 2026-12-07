"""The fixed Foundation argv of a governed deploy (WP10a AB-14, AB6-A config check).

`foundation_argv` is root-owned configuration. Every path the agent writes for
Foundation (the descriptor, the manifest, the evidence, the `--authorization`
pair) is named by it and by nothing a dispatch carries. The shape is exactly:

    <abs>/dotmac-deploy -f <deploy_dir>/<descriptor> deploy --execute
        --provider dotmac-control-plane --target <target_ref>
        --authorization <run_dir>/<file> --deploy-dir <deploy_dir>
        [--lock-dir <abs>]

Why a CLOSED vocabulary rather than "refuse these two flags": Foundation's parser
is argparse, which accepts unambiguous prefixes (`--prev` is `--previous-image`,
`--skip` is `--skip-backup`) and `--flag=value`. A name blacklist is bypassed by
either spelling, so every `-`-prefixed flag must be one of the listed flags,
spelled in full, with its value as the next flag. `--previous-image` and
`--skip-backup` change the rendered plan (Foundation `cli.py:560-566`) and the
propose-time renderer assumes their absence.

Pure: parses the tuple, touches no file.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from .refusal import Refusal

PROVIDER: Final = "dotmac-control-plane"
_VALUE_FLAGS: Final = frozenset(
    {"--provider", "--target", "--authorization", "--deploy-dir", "--lock-dir"}
)
_ONCE: Final = frozenset({"--execute", *_VALUE_FLAGS})
#: Inbox directories under the run directory: the authorization file never lives
#: where an attended drop could overwrite or be overwritten by it.
INBOX_NAMES: Final = ("images", "release")
#: Names the agent itself writes in its run directory: the pair may never be one.
RESERVED_NAMES: Final = frozenset(
    {
        "params.env", "job-params.env", "prestate.json", "candidate-product.toml",
        "host-admission.json", "last_app_image", "credentials", "registry",
    }
)  # fmt: skip


@dataclass(frozen=True)
class FoundationInputs:
    """What the agent may write for Foundation, as named by the root-owned argv."""

    descriptor: Path
    authorization: Path
    deploy_dir: Path


def _clean_absolute(value: str) -> Path:
    path = Path(value)
    if (
        not path.is_absolute()
        or "\\" in value
        or "\x00" in value
        or os.path.normpath(value) != value
    ):
        raise Refusal("config_invalid", "argv_path")
    return path


def _under(path: Path, root: Path) -> bool:
    return path != root and root in path.parents


def check_foundation_argv(
    argv: tuple[str, ...], *, target_ref: str, deploy_dir: Path, run_dir: Path
) -> FoundationInputs:
    """Refuse (`config_invalid`) any argv that is not exactly the governed shape."""
    if len(argv) < 2 or not os.path.isabs(argv[0]):
        raise Refusal("config_invalid", "argv_shape")
    rest = list(argv[1:])
    # Global option first: `-f/--descriptor <path>` then the subcommand.
    if rest[0] not in ("-f", "--descriptor") or len(rest) < 3:
        raise Refusal("config_invalid", "argv_descriptor")
    descriptor = _clean_absolute(rest[1])
    if rest[2] != "deploy":
        raise Refusal("config_invalid", "argv_subcommand")
    options = rest[3:]
    seen: dict[str, str] = {}
    index = 0
    while index < len(options):
        flag = options[index]
        if flag not in _ONCE or flag in seen:
            raise Refusal("config_invalid", "argv_flag")
        if flag == "--execute":
            seen[flag] = ""
            index += 1
            continue
        if index + 1 >= len(options) or options[index + 1].startswith("-"):
            raise Refusal("config_invalid", "argv_flag")
        seen[flag] = options[index + 1]
        index += 2
    for required in ("--execute", "--provider", "--target", "--authorization"):
        if required not in seen:
            raise Refusal("config_invalid", "argv_missing")
    if "--deploy-dir" not in seen:
        raise Refusal("config_invalid", "argv_missing")
    if seen["--provider"] != PROVIDER or seen["--target"] != target_ref:
        raise Refusal("config_invalid", "argv_binding")
    if _clean_absolute(seen["--deploy-dir"]) != deploy_dir:
        raise Refusal("config_invalid", "argv_deploy_dir")
    if "--lock-dir" in seen:
        _clean_absolute(seen["--lock-dir"])
    if not _under(descriptor, deploy_dir):
        raise Refusal("config_invalid", "argv_descriptor")
    authorization = _clean_absolute(seen["--authorization"])
    if (
        not _under(authorization, run_dir)
        or authorization.name in RESERVED_NAMES
        or any(
            p.name in RESERVED_NAMES
            for p in authorization.parents
            if p != run_dir and run_dir in p.parents
        )
    ) or any(
        authorization == run_dir / name or run_dir / name in authorization.parents
        for name in INBOX_NAMES
    ):
        raise Refusal("config_invalid", "argv_authorization")
    return FoundationInputs(descriptor, authorization, deploy_dir)


def foundation_inputs(config: object) -> FoundationInputs:
    """`check_foundation_argv` over an `AgentConfig` (duck-typed: this module stays
    import-free of `config`, whose own import allow-list is a pinned guard)."""
    return check_foundation_argv(
        config.foundation_argv,  # type: ignore[attr-defined]
        target_ref=config.target_ref,  # type: ignore[attr-defined]
        deploy_dir=config.deploy_dir,  # type: ignore[attr-defined]
        run_dir=config.run_dir,  # type: ignore[attr-defined]
    )
