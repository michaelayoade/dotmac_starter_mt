#!/usr/bin/env python3
"""``lane3.negative-baseline.v1`` — prepare the negative disposable target.

Item 8 (`provoked_rollback`) needs a host on which the apply genuinely cannot
verify, so that the Executor's own compensation runs and the bystanders survive
it. Michael's 2026-11-08 Gate 2 ruling puts the preparation HERE, and nowhere
else: a separately prepared disposable baseline, made BEFORE its lease handoff,
holding non-empty foreign rules in both families plus an inert IPv6
`DOCKER-USER` rule. **No Runner seeding.** The runner (the E7 launcher and the
target session) never seeds; `lane3_runner_capability` refuses any runtime file
that calls a seeding seam.

This is the one legitimate home of `provoke_apply_failure` and
`seed_foreign_rules`. It defines no rule of its own: the seams, the foreign
owner comment and the ports all come from `lane3_provocation` (one definition).

## Where and by whom

ON the negative target, as root, in Michael's E10 session, BEFORE the lease
handoff, from the Starter checkout at the frozen revision, in the candidate venv
(`-E -P`). Local commands only (`lane3_target_runner.local_runner`). There is no
host, address, SSH, network, OpenBao or key argument, by construction.

## Subcommands

* `arm`    seed both families' foreign rules, then arm the inert chain.
* `check`  read-only: prove the armed baseline is what `verify_exposure` meets.
* `disarm` withdraw exactly the foreign seeds and the inert rule (re-prepare).

`arm` and `disarm` are DRY-RUN unless `--apply` is given: every interlock and
the read-only observation run, nothing is written, and the record says so.

## Interlocks (all before the first write; a refusal mutates nothing)

1. this machine's id equals `--machine-id` (typed from the E10 record);
2. no lease is present in `--lease-dir` (the baseline precedes the handoff);
3. the host is empty: `docker ps -q` returns nothing;
4. (`arm`) the host is not already armed: no rule for the private port in ipv6
   `DOCKER-USER` and no foreign seed in either family.

If anything raises after seeding, the host is unwound before the error
propagates: a host is never left half-armed.

## Evidence

A JSON record, printed and (for `arm --apply`) written to `--out` with mode
0600. Fields only; no addresses, hostnames or raw dumps. It is informational:
offline N6 re-derives the baseline from the Executor's first recorded `observe`,
so this tool's word is never trusted.

## Not decided here

TODO(Q3): whether Michael's E10 go plus this record counts as the "separately
CP-authorized" baseline in the 2026-11-08 ruling, or whether Control must issue
a record, is NOT decided. Nothing here encodes an answer. It is needed before
the first real two-target run, and until it is ruled that first run must not
be started from this tool on the strength of this module alone.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import pathlib
import re
import shlex
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any, Final

# git here never fetches what this partial clone lacks (D-1369)
os.environ["GIT_NO_LAZY_FETCH"] = "1"

# With `-E -P` the script's directory is not on `sys.path`.
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from dotmac_deployment_foundation import ingress
from dotmac_deployment_foundation.errors import DeploymentFoundationError
from dotmac_deployment_foundation.exposure import (
    HostObservation,
    ownership_comment,
    verify_exposure,
)
from dotmac_deployment_foundation.providers.exposure_host import (
    ComposeHostExposureEffects,
)
from dotmac_deployment_foundation.spec import ProductDeploymentSpec
from lane3_provocation import (
    FOREIGN_OWNER,
    SeededRule,
    disarm_apply_failure,
    observed_foreign,
    private_port,
    provoke_apply_failure,
    seed_foreign_rules,
    withdraw_foreign_rules,
)
from lane3_target_runner import local_runner, read_machine_id

SCHEMA: Final = "lane3.negative-baseline.v1"
REPO: Final = pathlib.Path(__file__).resolve().parents[1]
_HEX40: Final = re.compile(r"^[0-9a-f]{40}$")
_MACHINE_ID: Final = re.compile(r"[0-9a-f]{32}")
_COUNTERS: Final = re.compile(r"\[\d+:\d+\]")


class BaselineRefused(DeploymentFoundationError):
    """An interlock or read-back refused. Names the FIELD, never a value."""


def _sha(data: str | bytes) -> str:
    raw = data.encode("utf-8") if isinstance(data, str) else data
    return hashlib.sha256(raw).hexdigest()


def _rules_with_owner(observation: HostObservation, owner: str):
    """Rules in the shared filter chains that carry `owner` as their comment."""
    found = []
    for chain in observation.chains:
        if ingress.FILTER_CHAIN.get(chain.family) != chain.name:
            continue
        found.extend(rule for rule in chain.rules if owner in rule.arguments)
    return found


def _inert_present(observation: HostObservation, port: int) -> bool:
    return any(
        chain.family == "ipv6"
        and chain.name == ingress.DOCKER_USER_CHAIN
        and chain.rules_for(port)
        for chain in observation.chains
    )


def _seeds_by_family(observation: HostObservation) -> dict[str, int]:
    counts = {family: 0 for family in sorted(ingress.FILTER_CHAIN)}
    for rule in _rules_with_owner(observation, FOREIGN_OWNER):
        counts[rule.family] = counts.get(rule.family, 0) + 1
    return counts


# ── interlocks ──────────────────────────────────────────────────────────────


def require_machine(expected: str, *, reader: Callable[[], str]) -> str:
    if not expected:
        raise BaselineRefused("--machine-id is empty")
    actual = reader()
    if actual != expected:
        raise BaselineRefused("this machine's id is not the --machine-id given")
    return actual


def require_other_machine(value: str | None, machine_id: str) -> str | None:
    """The OTHER target's machine-id: normalised, shaped like one, and different.

    `None` means the optional check was not asked for. Anything else is refused
    unless it is exactly 32 lowercase hex characters after strip + lower, and
    unless it differs from this machine's id.
    """
    if value is None:
        return None
    other = value.strip().lower()
    if not _MACHINE_ID.fullmatch(other):
        raise BaselineRefused(
            "--other-machine-id is not 32 hex characters (after strip + lowercase)"
        )
    if other == machine_id:
        raise BaselineRefused(
            "--other-machine-id equals this machine's id: the two disposable "
            "targets must have different machine-ids"
        )
    return other


def require_no_lease(lease_dir: pathlib.Path) -> str:
    """The baseline is prepared BEFORE the handoff, so no lease may exist.

    The directory must EXIST and be empty: a typo'd path that does not exist
    would otherwise satisfy "no lease" vacuously.
    """
    if not lease_dir.exists():
        raise BaselineRefused(
            "--lease-dir does not exist, so 'no lease present' cannot be shown"
        )
    if not lease_dir.is_dir():
        raise BaselineRefused("--lease-dir exists and is not a directory")
    if any(lease_dir.iterdir()):
        raise BaselineRefused(
            "--lease-dir is not empty: a lease is present, and the negative "
            "baseline is prepared before the lease handoff"
        )
    return "empty"


def require_no_containers(runner) -> None:
    result = runner(["docker", "ps", "-q"], timeout=60, env=None, capture=True)
    if not result.ok:
        raise BaselineRefused("`docker ps -q` failed, so an empty host cannot be shown")
    if result.stdout.strip():
        raise BaselineRefused("the host is not empty: a container is running")


def require_not_armed(observation: HostObservation, port: int) -> None:
    if _inert_present(observation, port):
        raise BaselineRefused(
            "already armed: an ipv6 DOCKER-USER rule exists for the private port"
        )
    if _rules_with_owner(observation, FOREIGN_OWNER):
        raise BaselineRefused("already armed: a foreign seed is present")


def _starter_head(runner) -> str:
    result = runner(
        ["git", "-C", str(REPO), "rev-parse", "HEAD"],
        timeout=60,
        env=None,
        capture=True,
    )
    head = result.stdout.strip() if result.ok else ""
    if not _HEX40.fullmatch(head):
        raise BaselineRefused("the Starter checkout's HEAD could not be read")
    return head


def _dumps(runner) -> tuple[str, str]:
    out: list[str] = []
    for binary in ("iptables-save", "ip6tables-save"):
        result = runner([binary], timeout=60, env=None, capture=True)
        if not result.ok:
            raise BaselineRefused(f"`{binary}` failed, so the baseline is unreadable")
        out.append(result.stdout)
    return out[0], out[1]


def normalise_save(text: str) -> str:
    """`*-save` output without what changes on every call: the `# Generated`
    comment lines (timestamps) and the `[packets:bytes]` counters."""
    kept = [
        _COUNTERS.sub("[0:0]", line.rstrip())
        for line in text.splitlines()
        if not line.lstrip().startswith("#")
    ]
    return "\n".join(kept) + "\n"


def state_digests(runner) -> dict[str, str]:
    """Normalised digests of both families: comparable across calls."""
    v4, v6 = _dumps(runner)
    return {
        "iptables_save_sha256": _sha(normalise_save(v4)),
        "ip6tables_save_sha256": _sha(normalise_save(v6)),
    }


# ── the post-check, shared by arm and check ─────────────────────────────────


def verify_armed(effects, spec: ProductDeploymentSpec, port: int) -> HostObservation:
    """Prove the OBSERVED host holds what the Executor's verification will meet.

    Every conclusion is drawn from the observation: the inert rule is there, a
    foreign seed is in each family, the Executor's own foreign-rule comparison
    ranges over something, and the library's own `verify_exposure` refuses the
    host with `inert_chain`.
    """
    observation = effects.observe()
    if not _inert_present(observation, port):
        raise BaselineRefused("the inert ipv6 DOCKER-USER rule is not present")
    foreign = observed_foreign(observation, owner=ownership_comment(spec.product))
    seeds = _seeds_by_family(observation)
    for family, count in seeds.items():
        if count < 1:
            raise BaselineRefused(f"no foreign seed in the {family} filter chain")
    if not foreign:
        raise BaselineRefused("the foreign rule set the Executor compares is empty")
    report = verify_exposure(spec, observation)
    if "inert_chain" not in {finding.code for finding in report.refusals}:
        raise BaselineRefused(
            "the library's verification does not refuse this host as inert_chain"
        )
    return observation


def _unwind(runner, effects, seeded: Sequence[SeededRule]) -> None:
    disarm_apply_failure(effects)
    withdraw_foreign_rules(runner, seeded)


def _remaining(effects, port: int) -> bool:
    observation = effects.observe()
    return _inert_present(observation, port) or bool(
        _rules_with_owner(observation, FOREIGN_OWNER)
    )


def _unwind_checked(
    runner,
    effects,
    seeded: Sequence[SeededRule],
    port: int,
    original: BaseException | None,
    pre_arm: dict[str, str] | None = None,
) -> None:
    """Unwind, then LOOK. `withdraw_foreign_rules` and `_delete_owned` are
    best-effort, so a failed unwind is otherwise invisible. Raises
    `BaselineRefused` if anything armed remains, chained from `original` so the
    cause is still surfaced."""
    cause: BaseException | None = original
    try:
        _unwind(runner, effects, seeded)
    except Exception as exc:
        cause = cause or exc
    try:
        left = _remaining(effects, port)
    except Exception as exc:
        raise BaselineRefused(
            "unwind could not be verified; the host may be half-armed: reinstall "
            "the disposable VM"
        ) from (cause or exc)
    if left:
        raise BaselineRefused(
            "unwind incomplete; the host is half-armed: reinstall the disposable "
            "VM"
            + (f" (original failure: {type(original).__name__})" if original else "")
        ) from cause
    if pre_arm is not None:
        try:
            drifted = state_digests(runner) != pre_arm
        except Exception as exc:
            raise BaselineRefused(
                "unwind could not be compared with the pre-arm state: reinstall "
                "the disposable VM"
            ) from (cause or exc)
        if drifted:
            raise BaselineRefused(
                "the seeds and the inert rule are gone, but the host is not in "
                "the state captured before arming (normalised iptables-save "
                "differs): reinstall the disposable VM"
            ) from cause


def _record(
    *,
    runner,
    spec: ProductDeploymentSpec,
    descriptor_digest: str,
    port: int,
    observation: HostObservation,
    machine_id: str,
) -> dict[str, Any]:
    return {
        "schema": SCHEMA,
        "starter_head": _starter_head(runner),
        "descriptor_digest": descriptor_digest,
        "product": spec.product,
        "private_port": port,
        "inert_rule": {"family": "ipv6", "chain": ingress.DOCKER_USER_CHAIN},
        "foreign_seed_count": _seeds_by_family(observation),
        **state_digests(runner),
        "machine_id_sha256": _sha(machine_id),
        "armed_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def render_record(record: dict[str, Any]) -> str:
    """The ONE place this tool renders its record (stdout and `--out` agree)."""
    return json.dumps(record, indent=2, sort_keys=True) + "\n"


def _write_record(path: pathlib.Path, record: dict[str, Any]) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(render_record(record))


# ── commands ────────────────────────────────────────────────────────────────


def _spec(descriptor: pathlib.Path) -> tuple[ProductDeploymentSpec, str]:
    spec = ProductDeploymentSpec.loads(
        descriptor.read_text(encoding="utf-8"), source=str(descriptor)
    )
    return spec, str(spec.to_canonical_document().sha256_digest())


def run_command(
    args: argparse.Namespace,
    *,
    runner=local_runner,
    machine_id_reader: Callable[[], str] = read_machine_id,
    effects_factory=None,
) -> dict[str, Any]:
    """Execute one subcommand and return its record. Refusals raise."""
    spec, digest = _spec(args.descriptor)
    port = private_port(spec)
    machine_id = require_machine(args.machine_id, reader=machine_id_reader)
    factory = effects_factory or (
        lambda: ComposeHostExposureEffects(
            spec, deploy_dir=str(args.deploy_dir), runner=runner
        )
    )
    effects = factory()
    lease_dir = pathlib.Path(args.lease_dir)

    if args.command == "check":
        observation = verify_armed(effects, spec, port)
        return {
            **_record(
                runner=runner,
                spec=spec,
                descriptor_digest=digest,
                port=port,
                observation=observation,
                machine_id=machine_id,
            ),
            "mode": "check",
        }

    lease_state = require_no_lease(lease_dir)

    if args.command == "arm":
        require_no_containers(runner)
        other = require_other_machine(args.other_machine_id, machine_id)
        require_not_armed(effects.observe(), port)
        if args.out is not None and pathlib.Path(args.out).exists():
            raise BaselineRefused("--out already exists; it is never overwritten")
        _starter_head(runner)  # unreadable before the first write, not after
        if not args.apply:
            return {"schema": SCHEMA, "mode": "dry-run", "would": "arm"}
        pre_arm = state_digests(runner)  # captured BEFORE the first write
        seeded: tuple[SeededRule, ...] = ()
        try:
            seeded = seed_foreign_rules(runner)
            provoke_apply_failure(effects, port=port)
            observation = verify_armed(effects, spec, port)
            record = _record(
                runner=runner,
                spec=spec,
                descriptor_digest=digest,
                port=port,
                observation=observation,
                machine_id=machine_id,
            )
            record["mode"] = "arm"
            record["lease_dir_state"] = lease_state
            record["pre_arm_state"] = pre_arm
            record["other_machine_id_checked"] = other is not None
            if args.out is not None:
                _write_record(pathlib.Path(args.out), record)
        except BaseException as original:
            _unwind_checked(runner, effects, seeded, port, original, pre_arm)
            raise
        return record

    # disarm: exactly the seeds present plus the inert rule, then prove the host
    # is back to the state captured BEFORE arming.
    if args.baseline_record is None:
        raise BaselineRefused(
            "disarm needs --baseline-record, the record `arm --out` wrote, to "
            "compare the restored host against its pre-arm state"
        )
    pre_arm = _load_pre_arm(args.baseline_record, digest, machine_id)
    observation = effects.observe()
    seeds = [
        SeededRule(
            family=rule.family,
            chain=rule.chain,
            arguments=rule.arguments,
            insert_argv=(),
            delete_argv=(
                "iptables" if rule.family == "ipv4" else "ip6tables",
                "-D",
                rule.chain,
                *shlex.split(rule.arguments),
            ),
        )
        for rule in _rules_with_owner(observation, FOREIGN_OWNER)
    ]
    if not args.apply:
        return {
            "schema": SCHEMA,
            "mode": "dry-run",
            "would": "disarm",
            "foreign_seed_count": _seeds_by_family(observation),
        }
    _unwind_checked(runner, effects, seeds, port, None)
    if state_digests(runner) != pre_arm:
        raise BaselineRefused(
            "disarm removed what it armed, but the host is not in the state "
            "captured before arming (normalised iptables-save differs)"
        )
    return {
        "schema": SCHEMA,
        "mode": "disarm",
        "private_port": port,
        "restored_to_pre_arm_state": True,
    }


def _load_pre_arm(path: pathlib.Path, digest: str, machine_id: str) -> dict[str, str]:
    try:
        record = json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
        pre = record["pre_arm_state"]
        ok = (
            record["schema"] == SCHEMA
            and record["descriptor_digest"] == digest
            and record["machine_id_sha256"] == _sha(machine_id)
            and set(pre) == {"iptables_save_sha256", "ip6tables_save_sha256"}
        )
    except (OSError, ValueError, KeyError, TypeError):
        ok = False
    if not ok:
        raise BaselineRefused(
            "--baseline-record is not this machine's arm record for this descriptor"
        )
    return dict(pre)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Prepare, check or withdraw the Lane 3 negative-target baseline. "
            "Local, root, before the lease handoff. Dry-run unless --apply."
        )
    )
    parser.add_argument("command", choices=("arm", "check", "disarm"))
    parser.add_argument("--descriptor", type=pathlib.Path, required=True)
    parser.add_argument("--deploy-dir", type=pathlib.Path, required=True)
    parser.add_argument("--machine-id", required=True)
    parser.add_argument("--lease-dir", type=pathlib.Path, required=True)
    parser.add_argument("--out", type=pathlib.Path)
    parser.add_argument(
        "--baseline-record",
        type=pathlib.Path,
        help="disarm: the record `arm --out` wrote (carries the pre-arm state)",
    )
    parser.add_argument(
        "--other-machine-id",
        help="arm: the OTHER disposable target's machine-id; must differ",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="actually write; without it arm and disarm only report",
    )
    return parser


def main(
    argv: list[str] | None = None,
    *,
    runner=local_runner,
    machine_id_reader: Callable[[], str] = read_machine_id,
) -> int:
    args = build_parser().parse_args(argv)
    try:
        record = run_command(args, runner=runner, machine_id_reader=machine_id_reader)
    except (DeploymentFoundationError, OSError) as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 1
    print(render_record(record), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
