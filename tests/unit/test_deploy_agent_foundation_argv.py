"""AB-14: the fixed `foundation_argv` of a governed deploy (WP10a sweep s2.7).

Refusal matrix: every malformed argv is `config_invalid` at Launcher construction,
which is before any cycle, so no lease, transfer, mint, record or install can
follow. Documentation paths only.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from dotmac_deploy_agent.foundation_argv import check_foundation_argv
from dotmac_deploy_agent.launcher import Launcher
from dotmac_deploy_agent.refusal import Refusal

from tests.unit.deploy_agent_support import (
    TARGET,
    Keys,
    governed_argv,
    make_config,
    make_rig,
)

DEPLOY = Path("/opt/example/app")
RUN = Path("/run/example-agent/erp")


def good() -> list[str]:
    return list(
        governed_argv(target_ref=TARGET, deploy_dir=DEPLOY, runtime_root=RUN.parent)
    )


def check(argv: list[str]) -> None:
    check_foundation_argv(
        tuple(argv), target_ref=TARGET, deploy_dir=DEPLOY, run_dir=RUN
    )


def test_the_governed_argv_is_accepted_and_names_the_write_targets() -> None:
    inputs = check_foundation_argv(
        tuple(good()), target_ref=TARGET, deploy_dir=DEPLOY, run_dir=RUN
    )
    assert inputs.descriptor == DEPLOY / "deploy/product.toml"
    assert inputs.authorization == RUN / "deploy/authorization.json"


def test_an_optional_lock_dir_is_accepted() -> None:
    check([*good(), "--lock-dir", "/var/lib/example/lock"])


REFUSED = {
    "previous_image": lambda a: [*a, "--previous-image", "x"],
    "skip_backup": lambda a: [*a, "--skip-backup"],
    "skip_backup_reason": lambda a: [*a, "--skip-backup-reason", "x"],
    "argparse_prefix_previous": lambda a: [*a, "--prev", "x"],
    "argparse_prefix_skip": lambda a: [*a, "--skip"],
    "equals_form_previous": lambda a: [*a, "--previous-image=x"],
    "equals_form_target": lambda a: [*a, "--target=x"],
    "two_targets": lambda a: [*a, "--target", TARGET],
    "two_authorizations": lambda a: [*a, "--authorization", str(RUN / "deploy/b")],
    "two_providers": lambda a: [*a, "--provider", "dotmac-control-plane"],
    "two_deploy_dirs": lambda a: [*a, "--deploy-dir", str(DEPLOY)],
    "no_execute": lambda a: [x for x in a if x != "--execute"],
    "no_target": lambda a: _drop(a, "--target"),
    "no_authorization": lambda a: _drop(a, "--authorization"),
    "no_provider": lambda a: _drop(a, "--provider"),
    "no_deploy_dir": lambda a: _drop(a, "--deploy-dir"),
    "other_provider": lambda a: _swap(a, "dotmac-control-plane", "compose-host"),
    "other_target": lambda a: _swap(a, TARGET, "erp/staging/host-b"),
    "other_deploy_dir": lambda a: _swap(a, str(DEPLOY), "/opt/example/other"),
    "relative_authorization": lambda a: _swap(
        a, str(RUN / "deploy/authorization.json"), "authorization.json"
    ),
    "authorization_outside_run_dir": lambda a: _swap(
        a, str(RUN / "deploy/authorization.json"), "/srv/example/authorization.json"
    ),
    "authorization_in_release_inbox": lambda a: _swap(
        a, str(RUN / "deploy/authorization.json"), str(RUN / "release/a.json")
    ),
    "authorization_in_image_inbox": lambda a: _swap(
        a, str(RUN / "deploy/authorization.json"), str(RUN / "images/a.json")
    ),
    "authorization_traversal": lambda a: _swap(
        a, str(RUN / "deploy/authorization.json"), str(RUN / "deploy/../../x")
    ),
    "authorization_is_params_env": lambda a: _swap(
        a, str(RUN / "deploy/authorization.json"), str(RUN / "deploy/params.env")
    ),
    "authorization_is_prestate": lambda a: _swap(
        a, str(RUN / "deploy/authorization.json"), str(RUN / "deploy/prestate.json")
    ),
    "authorization_is_private_candidate": lambda a: _swap(
        a,
        str(RUN / "deploy/authorization.json"),
        str(RUN / "deploy/candidate-product.toml"),
    ),
    "authorization_in_credentials_dir": lambda a: _swap(
        a, str(RUN / "deploy/authorization.json"), str(RUN / "credentials/a.json")
    ),
    "authorization_in_registry_dir": lambda a: _swap(
        a, str(RUN / "deploy/authorization.json"), str(RUN / "registry/a.json")
    ),
    "descriptor_outside_deploy_dir": lambda a: _swap(
        a, str(DEPLOY / "deploy/product.toml"), "/etc/product.toml"
    ),
    "descriptor_relative": lambda a: _swap(
        a, str(DEPLOY / "deploy/product.toml"), "deploy/product.toml"
    ),
    "two_descriptors": lambda a: [a[0], "-f", "/opt/example/app/b.toml", *a[1:]],
    "descriptor_after_subcommand": lambda a: [a[0], "deploy", *a[1:3], *a[3:]],
    "wrong_subcommand": lambda a: _swap(a, "deploy", "rollback"),
    "unknown_flag": lambda a: [*a, "--docker-bin", "/usr/bin/docker"],
    "dangling_value_flag": lambda a: [*a, "--lock-dir"],
    "value_looks_like_flag": lambda a: [*a, "--lock-dir", "--execute"],
    "relative_executable": lambda a: ["dotmac-deploy", *a[1:]],
    "bare_executable_only": lambda a: [a[0]],
    "positional_extra": lambda a: [*a, "extra"],
}


def _drop(argv: list[str], flag: str) -> list[str]:
    index = argv.index(flag)
    return argv[:index] + argv[index + 2 :]


def _swap(argv: list[str], old: str, new: str) -> list[str]:
    return [new if token == old else token for token in argv]


@pytest.mark.parametrize("name", sorted(REFUSED))
def test_refused_argv_is_config_invalid(name: str) -> None:
    with pytest.raises(Refusal) as caught:
        check(REFUSED[name](good()))
    assert caught.value.code == "config_invalid", name


@pytest.mark.parametrize("name", ["previous_image", "skip_backup", "two_targets"])
def test_a_launcher_is_not_constructible_on_a_refused_argv(
    name: str, tmp_path: Path
) -> None:
    """The refusal precedes every cycle: nothing can be leased or minted."""
    rig = make_rig(tmp_path)
    argv = REFUSED[name](list(rig.config.foundation_argv))
    config = make_config(tmp_path / "x", Keys(), foundation_argv=tuple(argv))
    with pytest.raises(Refusal) as caught:
        Launcher(
            config, rig.launcher.client, rig.runner, rig.bao, rig.launcher.lease,
            rig.transfer, rig.launcher.read_only, rig.commands,
        )  # fmt: skip
    assert caught.value.code == "config_invalid"
    assert rig.cp.lease_log == [] and rig.runner.specs == []
