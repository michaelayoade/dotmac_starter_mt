"""AB8-A / AB8-P: Foundation's read-only prestate and the pre-spend plan-digest check.

Both run the installed Foundation through ONE seam (`FoundationRun`), with the
agent's static bindings environment and a fixed, absolute `foundation_argv[0]`.
Neither can mutate: the only Foundation subcommands this module names are
`observe-prestate` and `execution-plan`, which Foundation itself documents as
read-only / render-only.

* **AB8-A** (`observe`): attended, as the agent user, through a root-installed
  oneshot unit (W-WP10a-8). Prints Foundation's `HostPrestateV1` document, closed
  and re-serialised. It reads the release-bound `product.toml` from the release
  inbox, selected by its sha256 and verified against it.
* **AB8-P** (`check_plan_digest`): after the release inputs and the authorization
  pair are installed and before `executed.record`, re-observe the prestate, render
  `execution-plan --format digest` over the INSTALLED candidate and refuse
  (`execution_plan_drift`) unless it equals the `execution_plan_digest` of the
  verified, signed dispatch statement. A stale prestate therefore costs no secret
  mint and no `executed.record`.

Foundation re-renders on the host and refuses any difference before mutation; this
is the earlier, cheaper refusal, not the control.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess  # nosec B404 - argv list, shell=False, absolute executable
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Protocol

from .canon import DIGEST, sha256_hex
from .commands import MAX_OUTPUT, CommandResult
from .config import AgentConfig
from .files import ensure_private_dir, remove_file, write_private
from .foundation_argv import PROVIDER, foundation_inputs
from .refusal import Refusal
from .release_inputs import MAX_TOML, inbox_dir, read_inbox_file
from .systemd_creds import read_credential

PRESTATE_TIMEOUT_SECONDS: Final = 300
PRESTATE_FILE: Final = "prestate.json"
#: The verified candidate, held privately in the agent run dir for the pre-lease plan
#: check. It is written into `deploy_dir` only later, by `release_inputs.install`.
PRIVATE_CANDIDATE: Final = "candidate-product.toml"
_ROLE: Final = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
_HEX64: Final = re.compile(r"[0-9a-f]{64}")
_ENV_PATH: Final = "/usr/local/bin:/usr/bin:/bin"


class FoundationRun(Protocol):
    """Run Foundation (never a shell) with an explicit environment."""

    def run(
        self, argv: tuple[str, ...], *, env: Mapping[str, str], timeout: float
    ) -> CommandResult: ...


class SubprocessFoundation:
    def run(
        self, argv: tuple[str, ...], *, env: Mapping[str, str], timeout: float
    ) -> CommandResult:
        if not argv or not os.path.isabs(argv[0]):
            raise Refusal("prestate_unavailable")
        try:
            completed = subprocess.run(  # nosec B603  # noqa: S603
                list(argv),
                env=dict(env),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=max(timeout, 1.0),
                shell=False,
                check=False,
                start_new_session=True,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise Refusal("prestate_unavailable") from None
        return CommandResult(completed.returncode, completed.stdout[:MAX_OUTPUT])


def foundation_env(
    config: AgentConfig,
    *,
    credentials_directory: str | None,
    dispatch_id: str | None = None,
    plan_digest: str | None = None,
    params_env: Path | None = None,
) -> dict[str, str]:
    """An allow-list, as `runner.runner_environment`: the bindings' own names from the
    root-owned config, the agent's `DOTMAC_DEPLOY_*` names, nothing inherited."""
    env = {
        "PATH": _ENV_PATH,
        "LANG": "C.UTF-8",
        **dict(config.bindings_env),
        "DOTMAC_DEPLOY_TARGET_REF": config.target_ref,
        "DOTMAC_DEPLOY_PRODUCT": config.product,
    }
    if config.config_path is not None:
        env["DOTMAC_DEPLOY_AGENT_CONFIG"] = str(config.config_path)
    if credentials_directory is not None:
        env["CREDENTIALS_DIRECTORY"] = credentials_directory
    if dispatch_id is not None:
        env["DOTMAC_DEPLOY_DISPATCH_ID"] = dispatch_id
    if plan_digest is not None:
        env["DOTMAC_DEPLOY_PLAN_DIGEST"] = plan_digest
    if params_env is not None:
        env["DOTMAC_DEPLOY_PARAMS_ENV"] = str(params_env)
    return env


@dataclass(frozen=True)
class Prestate:
    roles: tuple[tuple[str, str], ...]

    def as_document(self) -> dict[str, object]:
        return {
            "roles": [{"image_digest": d, "role": r} for r, d in self.roles],
        }

    def canonical(self) -> bytes:
        return json.dumps(self.as_document(), sort_keys=True, indent=2).encode() + b"\n"


def parse_prestate(raw: bytes) -> Prestate:
    """Foundation's `HostPrestateV1.as_document`: `{"roles": [{role, image_digest}]}`,
    sorted by role, unique, closed. Anything else is `prestate_unavailable`."""
    refused = Refusal("prestate_unavailable")
    try:
        document = json.loads(raw.decode("utf-8"))
    except ValueError:
        raise refused from None
    if not isinstance(document, dict) or set(document) != {"roles"}:
        raise refused
    rows = document["roles"]
    if not isinstance(rows, list):
        raise refused
    pairs: list[tuple[str, str]] = []
    for row in rows:
        if (
            not isinstance(row, dict)
            or set(row) != {"role", "image_digest"}
            or not isinstance(row["role"], str)
            or not _ROLE.fullmatch(row["role"])
            or not isinstance(row["image_digest"], str)
            or not DIGEST.fullmatch(row["image_digest"])
        ):
            raise refused
        pairs.append((row["role"], row["image_digest"]))
    codes = [code for code, _ in pairs]
    if codes != sorted(set(codes)):
        raise refused
    return Prestate(tuple(pairs))


def _foundation(config: AgentConfig) -> str:
    return config.foundation_argv[0]


def observe(
    config: AgentConfig,
    runner: FoundationRun,
    *,
    descriptor: Path,
    env: Mapping[str, str],
) -> Prestate:
    """`dotmac-deploy -f <descriptor> observe-prestate --deploy-dir D --provider P`."""
    foundation_inputs(config)  # the argv itself must be the governed one
    argv = (
        _foundation(config),
        "-f", str(descriptor),
        "observe-prestate",
        "--deploy-dir", str(config.deploy_dir),
        "--provider", PROVIDER,
    )  # fmt: skip
    result = runner.run(argv, env=env, timeout=PRESTATE_TIMEOUT_SECONDS)
    if result.exit_code != 0:
        raise Refusal("prestate_unavailable")
    return parse_prestate(result.stdout)


def attended_observe(
    config: AgentConfig,
    runner: FoundationRun,
    *,
    product_toml_sha256: str,
    environ: Mapping[str, str],
    root_uid: int = 0,
) -> Prestate:
    """The attended subcommand: the bound `product.toml` is picked from the release
    inbox by the sha256 the operator states and PROVEN against it; Foundation then
    reads that very file."""
    _ = root_uid
    if not _HEX64.fullmatch(product_toml_sha256):
        raise Refusal("release_input_mismatch", "product_toml_sha256")
    directory = inbox_dir(config)
    raw = read_inbox_file(
        directory, f"product-{product_toml_sha256}.toml", limit=MAX_TOML
    )
    if sha256_hex(raw) != product_toml_sha256:
        raise Refusal("release_input_mismatch", "product_toml_sha256")
    # M1: Foundation and the CP bindings get `pop-key` only, never the unit's whole
    # credentials directory (delivery and attester secret_ids, the K-pres seed).
    ensure_private_dir(config.run_dir)
    narrowed = config.run_dir / "prestate-credentials"
    shutil.rmtree(narrowed, ignore_errors=True)
    ensure_private_dir(narrowed)
    try:
        write_private(
            narrowed / "pop-key",
            read_credential(environ, config.pop_key_credential, code="config_invalid"),
            0o400,
        )
        return observe(
            config,
            runner,
            descriptor=directory / f"product-{product_toml_sha256}.toml",
            env=foundation_env(config, credentials_directory=str(narrowed)),
        )
    finally:
        shutil.rmtree(narrowed, ignore_errors=True)


def check_plan_digest(
    config: AgentConfig,
    runner: FoundationRun,
    *,
    descriptor: Path,
    operation: str,
    expected_digest: str,
    dispatch_id: str,
    plan_digest: str,
    params_env: Path,
    credentials_directory: str,
    run_dir: Path,
) -> str:
    """AB8-P. Returns the observed digest or raises `execution_plan_drift`."""
    if operation not in ("deploy", "rollback") or not DIGEST.fullmatch(expected_digest):
        raise Refusal("execution_plan_drift")
    foundation_inputs(config)
    env = foundation_env(
        config,
        credentials_directory=credentials_directory,
        dispatch_id=dispatch_id,
        plan_digest=plan_digest,
        params_env=params_env,
    )
    prestate = observe(config, runner, descriptor=descriptor, env=env)
    path = run_dir / PRESTATE_FILE
    write_private(path, prestate.canonical(), 0o400)
    try:
        argv = (
            _foundation(config),
            "-f", str(descriptor),
            "execution-plan",
            "--target", config.target_ref,
            "--operation", operation,
            "--prestate", str(path),
            "--format", "digest",
        )  # fmt: skip
        result = runner.run(argv, env=env, timeout=PRESTATE_TIMEOUT_SECONDS)
    finally:
        remove_file(path)
    if result.exit_code != 0:
        raise Refusal("prestate_unavailable")
    observed = result.stdout.decode("ascii", errors="replace").strip()
    if not DIGEST.fullmatch(observed) or observed != expected_digest:
        raise Refusal("execution_plan_drift")
    return observed
