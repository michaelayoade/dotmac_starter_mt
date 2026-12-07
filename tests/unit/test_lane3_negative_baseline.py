"""The pre-lease negative-baseline tool (`lane3.negative-baseline.v1`).

Hosted tests only: a fake host that interprets just the argv this tool issues.
No real host, address or credential; documentation values throughout. The
behavioural tests are what make the static seam check honest: the capability
record only sees that the calls EXIST, and these prove they are reachable from
`main()` and that the baseline they build is the one `verify_exposure` refuses.
"""

from __future__ import annotations

import ast
import json
import pathlib
import re
import shlex
import sys

import pytest
from dotmac_deployment_foundation.engine.run import CommandResult

REPO = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts"))

import lane3_negative_baseline as baseline  # noqa: E402
import lane3_provocation as provocation  # noqa: E402
from dotmac_deployment_foundation import exposure  # noqa: E402
from dotmac_deployment_foundation.policy import build_firewall_plan  # noqa: E402

from tests.unit import lane3_negative_support as support  # noqa: E402

MACHINE = "0123456789abcdef0123456789abcdef"
HEAD = "a" * 40
MUTATING = ("-I", "-A", "-D")


class FakeHost:
    """A host whose firewall is two dicts, driven only through argv."""

    def __init__(
        self,
        *,
        containers: str = "",
        fail_on: str | None = None,
        preset: dict[tuple[str, str], list[str]] | None = None,
    ) -> None:
        self.rules: dict[tuple[str, str], list[str]] = preset or {}
        self.containers = containers
        self.fail_on = fail_on
        self.calls: list[list[str]] = []
        self.mutations: list[list[str]] = []

    def _dump(self, family: str) -> str:
        lines = ["*filter"]
        chains = {c for (f, c) in self.rules if f == family}
        chains |= {"INPUT", "DOCKER-USER"}
        lines += [f":{c} - [0:0]" for c in sorted(chains)]
        for (f, chain), rules in sorted(self.rules.items()):
            if f == family:
                lines += [f"-A {chain} {r}" for r in rules]
        return "\n".join([*lines, "COMMIT"]) + "\n"

    def __call__(self, argv, *, timeout=60, env=None, capture=True):
        argv = list(argv)
        self.calls.append(argv)
        binary = argv[0]
        if binary in ("iptables", "ip6tables") and argv[1] in MUTATING:
            self.mutations.append(argv)
            if self.fail_on and self.fail_on in " ".join(argv):
                return CommandResult(1, "", "refused")
            family = "ipv4" if binary == "iptables" else "ipv6"
            chain, args = argv[2], shlex.join(argv[3:])
            bucket = self.rules.setdefault((family, chain), [])
            if argv[1] == "-D":
                if args in bucket:
                    bucket.remove(args)
                    return CommandResult(0, "", "")
                return CommandResult(1, "", "no such rule")
            bucket.insert(0, args) if argv[1] == "-I" else bucket.append(args)
            return CommandResult(0, "", "")
        if binary == "iptables-save":
            return CommandResult(0, self._dump("ipv4"), "")
        if binary == "ip6tables-save":
            return CommandResult(0, self._dump("ipv6"), "")
        if argv[:3] == ["docker", "ps", "-q"]:
            return CommandResult(0, self.containers, "")
        if binary == "git":
            return CommandResult(0, HEAD + "\n", "")
        return CommandResult(0, "", "")  # ss, ps

    def armed(self) -> bool:
        return any(self.rules.get(k) for k in self.rules)


def make_args(tmp_path, command="arm", *, apply=True, machine=MACHINE, lease=None):
    lease_dir = lease if lease is not None else tmp_path / "leases"
    descriptor = REPO / "scripts/exposure-rehearsal/product.toml"
    argv = [
        command,
        "--descriptor",
        str(descriptor),
        "--deploy-dir",
        str(tmp_path / "deploy"),
        "--machine-id",
        machine,
        "--lease-dir",
        str(lease_dir),
    ]
    if command == "arm":
        argv += ["--out", str(tmp_path / "record.json")]
    if apply:
        argv.append("--apply")
    return baseline.build_parser().parse_args(argv)


def go(tmp_path, host, command="arm", **kwargs):
    return baseline.run_command(
        make_args(tmp_path, command, **kwargs),
        runner=host,
        machine_id_reader=lambda: MACHINE,
    )


# ── arm: what it writes, and that it is the baseline that matters ───────────


def test_arm_issues_two_foreign_seeds_and_one_inert_replace(tmp_path) -> None:
    host = FakeHost()
    record = go(tmp_path, host)
    inserts = [m for m in host.mutations if m[1] == "-I"]
    assert [m[0] for m in inserts] == ["iptables", "ip6tables"]
    assert all(provocation.FOREIGN_OWNER in m for m in inserts)
    appended = [m for m in host.mutations if m[1] == "-A"]
    assert len(appended) == 1 and appended[0][:3] == ["ip6tables", "-A", "DOCKER-USER"]
    assert record["foreign_seed_count"] == {"ipv4": 1, "ipv6": 1}
    assert record["schema"] == baseline.SCHEMA


def test_the_armed_host_makes_verify_exposure_refuse_with_inert_chain(
    tmp_path,
) -> None:
    """BEHAVIOURAL: the armed baseline is the one the Executor refuses.

    The fake host is read back through the real `iptables-save` parser, the
    product's own rules are added as the Executor's apply would add them, and
    the real verifier must refuse with `inert_chain`. Unreachable code in `arm`
    cannot satisfy this, and neither can a host armed some other way.
    """
    host = FakeHost()
    go(tmp_path, host)
    spec = support.load_spec()
    parsed = exposure.observation_from_text(
        iptables_save={"ipv4": host._dump("ipv4"), "ipv6": host._dump("ipv6")}
    )
    owner = exposure.ownership_comment(spec.product)
    ours = [
        exposure.ObservedRule(
            family=rule.family,
            chain=rule.chain,
            arguments=f"-p tcp --ctorigdstport {rule.host_port} -m comment "
            f"--comment {owner} -j {rule.action}",
        )
        for rule in build_firewall_plan(spec)
    ]
    chains = tuple(
        exposure.ObservedChain(
            c.family,
            c.name,
            c.policy,
            c.rules
            + tuple(r for r in ours if (r.family, r.chain) == (c.family, c.name)),
        )
        for c in parsed.chains
    )
    report = exposure.verify_exposure(
        spec, exposure.HostObservation(chains=chains, closed_port_behaviour="rst")
    )
    assert not report.ok
    assert "inert_chain" in {finding.code for finding in report.refusals}
    assert provocation.observed_foreign(parsed, owner=owner)


def test_an_unarmed_host_is_not_refused_for_that_reason(tmp_path) -> None:
    """The counterfactual: without `arm`, there is no inert rule to meet."""
    spec = support.load_spec()
    clean = support.baseline_observation(inert=False)
    report = exposure.verify_exposure(spec, clean)
    assert "inert_chain" not in {finding.code for finding in report.refusals}


def test_arm_writes_the_record_mode_0600_with_nothing_address_shaped(
    tmp_path,
) -> None:
    go(tmp_path, FakeHost())
    path = tmp_path / "record.json"
    assert path.stat().st_mode & 0o777 == 0o600
    text = path.read_text()
    assert not re.search(r"\b\d{1,3}(\.\d{1,3}){3}\b", text)
    assert MACHINE not in text
    assert json.loads(text)["machine_id_sha256"] != MACHINE


def test_arm_is_a_dry_run_without_apply(tmp_path) -> None:
    host = FakeHost()
    record = go(tmp_path, host, apply=False)
    assert record["mode"] == "dry-run"
    assert host.mutations == []
    assert not (tmp_path / "record.json").exists()


# ── interlocks: every one refuses with ZERO mutating calls ──────────────────


def _refuses(tmp_path, host, command="arm", **kwargs):
    with pytest.raises(baseline.BaselineRefused):
        go(tmp_path, host, command, **kwargs)
    assert host.mutations == []


def test_wrong_machine_id_refuses(tmp_path) -> None:
    _refuses(tmp_path, FakeHost(), machine="f" * 32)


def test_a_present_lease_refuses(tmp_path) -> None:
    lease = tmp_path / "leases"
    lease.mkdir()
    (lease / "host.json").write_text("{}")
    _refuses(tmp_path, FakeHost(), lease=lease)


def test_a_running_container_refuses(tmp_path) -> None:
    _refuses(tmp_path, FakeHost(containers="abc123\n"))


def test_an_unreadable_container_list_refuses(tmp_path) -> None:
    host = FakeHost()
    original = host.__call__
    host.__class__ = type(
        "Broken",
        (FakeHost,),
        {
            "__call__": lambda self, argv, **kw: CommandResult(1, "", "no docker")
            if list(argv)[:2] == ["docker", "ps"]
            else original(argv, **kw)
        },
    )
    _refuses(tmp_path, host)


def test_an_already_armed_host_refuses(tmp_path) -> None:
    host = FakeHost()
    go(tmp_path, host)
    host.mutations.clear()
    (tmp_path / "record.json").unlink()
    _refuses(tmp_path, host)


def test_an_existing_out_path_refuses(tmp_path) -> None:
    (tmp_path / "record.json").write_text("{}")
    _refuses(tmp_path, FakeHost())


# ── partial failure never leaves a half-armed host ──────────────────────────


def test_a_failed_second_seed_leaves_nothing_armed(tmp_path) -> None:
    host = FakeHost(fail_on="ip6tables -I")
    with pytest.raises(provocation.ProvocationError):
        go(tmp_path, host)
    assert not host.armed()


def test_a_failed_provocation_withdraws_the_seeds(tmp_path) -> None:
    host = FakeHost(fail_on="ip6tables -A")
    with pytest.raises(Exception):  # noqa: B017 - the library's StepFailed
        go(tmp_path, host)
    assert not host.armed()


# ── check and disarm ────────────────────────────────────────────────────────


def test_check_is_read_only_and_needs_an_armed_host(tmp_path) -> None:
    host = FakeHost()
    with pytest.raises(baseline.BaselineRefused):
        go(tmp_path, host, "check")
    go(tmp_path, host)
    host.mutations.clear()
    record = go(tmp_path, host, "check")
    assert host.mutations == [] and record["mode"] == "check"


def test_disarm_removes_exactly_the_armed_set(tmp_path) -> None:
    host = FakeHost()
    go(tmp_path, host)
    host.rules[("ipv4", "FORWARD")] = ["-j ACCEPT"]  # a bystander, not ours
    go(tmp_path, host, "disarm")
    assert host.rules[("ipv4", "FORWARD")] == ["-j ACCEPT"]
    assert not any(v for k, v in host.rules.items() if k != ("ipv4", "FORWARD"))


def test_disarm_is_a_dry_run_without_apply(tmp_path) -> None:
    host = FakeHost()
    go(tmp_path, host)
    host.mutations.clear()
    assert go(tmp_path, host, "disarm", apply=False)["mode"] == "dry-run"
    assert host.mutations == []


def test_disarm_refuses_while_a_lease_exists(tmp_path) -> None:
    host = FakeHost()
    go(tmp_path, host)
    host.mutations.clear()
    lease = tmp_path / "leases"
    lease.mkdir()
    (lease / "host.json").write_text("{}")
    _refuses(tmp_path, host, "disarm", lease=lease)


# ── shape: what the tool cannot do ──────────────────────────────────────────


def test_the_command_line_has_no_host_address_or_ssh_option() -> None:
    options = {
        action.option_strings[0]
        for action in baseline.build_parser()._actions
        if action.option_strings and action.option_strings[0] != "-h"
    }
    assert options == {
        "--descriptor",
        "--deploy-dir",
        "--machine-id",
        "--lease-dir",
        "--out",
        "--apply",
    }


def test_the_tool_defines_no_rule_of_its_own() -> None:
    """One definition (S8B section 4): the seams come from `lane3_provocation`."""
    source = (REPO / "scripts/lane3_negative_baseline.py").read_text()
    tree = ast.parse(source)
    built = {
        getattr(node.func, "id", None) or getattr(node.func, "attr", None)
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
    }
    assert not built & {"FirewallRule", "ObservedRule"}
    imported = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module == "lane3_provocation"
        for alias in node.names
    }
    assert {"provoke_apply_failure", "seed_foreign_rules"} <= imported
    assert not {"ssh", "socket", "urllib", "requests"} & {
        alias.name.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    }
