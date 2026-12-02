"""S3 (no Docker): the guard, the effects' argv, bindings and discovery.

These tests use an in-memory docker, so they assert what the effects ASK docker
to do. That the argv does what is intended on a real daemon is what
`test_rpg_docker_rehearsal.py` proves.
"""

from __future__ import annotations

import dataclasses
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from dotmac_deployment_foundation.discovery import DISCOVERY_AMBIGUOUS
from dotmac_deployment_foundation.errors import PreconditionFailed
from dotmac_deployment_foundation.execution_bindings import (
    ExecutionBindings,
    discover_bindings,
)
from dotmac_deployment_foundation.recovery import load_manifest
from dotmac_deployment_foundation.recovery_execution import RecoveryEffects
from dotmac_recovery_postgres import errors
from dotmac_recovery_postgres.bindings import PROVIDER_NAME, bindings
from dotmac_recovery_postgres.docker_guard import DockerGuard
from dotmac_recovery_postgres.environment import (
    foreign_declarers,
    require_dedicated_environment,
)
from dotmac_recovery_postgres.session import build_recovery_session
from rpg_support.fake_docker import FakeDocker

RUN = "0123456789ab"
DENIED = frozenset({"serving-db", "dr-rehearsal-0123456789ab-prod-lookalike"})


def guard(fake: FakeDocker | None = None) -> DockerGuard:
    runner = fake.runner if fake else (lambda argv, data: pytest.fail("ran"))
    return DockerGuard("docker", run_id=RUN, denied=DENIED, runner=runner)


# ── the guard ────────────────────────────────────────────────────────────────


def test_guard_refuses_an_object_without_this_runs_prefix():
    g = guard()
    for argv in (
        ["rm", "-f", "-v", "serving-db"],
        ["rm", "-f", "-v", "dr-rehearsal-ffffffffffff-db"],
        ["exec", "-i", "some-other-container", "psql"],
        ["logs", "postgres"],
        ["inspect", "--format", "{{.State.Running}}", "web"],
        ["volume", "rm", "-f", "pgdata"],
    ):
        with pytest.raises(errors.RecoveryRefused) as raised:
            g.validate(argv)
        assert raised.value.code in (errors.OBJECT_NOT_OURS, errors.OBJECT_DENIED), argv


def test_guard_refuses_a_deny_listed_name_even_with_the_prefix():
    with pytest.raises(errors.RecoveryRefused) as raised:
        guard().validate(["rm", "-f", "-v", "dr-rehearsal-0123456789ab-prod-lookalike"])
    assert raised.value.code == errors.OBJECT_DENIED


def test_guard_refuses_run_without_label_or_name_and_any_publish():
    g = guard()
    good = [
        "run", "-d", "--name", g.name("db"), "--label", g.label,
        "--network", "none", "img",
    ]  # fmt: skip
    g.validate(good)
    for bad in (
        [a for a in good if a not in ("--label", g.label)],
        [*good[:2], "--name", "serving-db", *good[4:]],
        [*good[:-1], "-p", "5432:5432", good[-1]],
        [*good[:-1], "--publish", "5432", good[-1]],
        [*good[:-1], "--privileged", good[-1]],
        [a for a in good if a not in ("--network", "none")],
        [*good[:6], "--network", "bridge", good[-1]],
        [*good[:6], "--network", "container:serving-db", good[-1]],
    ):
        with pytest.raises(errors.RecoveryRefused):
            g.validate(bad)


def test_guard_permits_joining_only_this_runs_own_target_namespace():
    g = guard()
    g.validate(
        ["run", "-d", "--name", g.name("app"), "--label", g.label,
         "--network", f"container:{g.name('db')}", "img"]
    )  # fmt: skip


def test_guard_has_no_pull_build_push_cp_or_network_connect():
    g = guard()
    for argv in (
        ["pull", "postgres:16"],
        ["build", "."],
        ["push", "x"],
        ["cp", "a", "b"],
        ["network", "connect", "bridge", g.name("db")],
        ["network", "create", g.name("n")],
        ["system", "prune", "-f"],
    ):
        with pytest.raises(errors.RecoveryRefused):
            g.validate(argv)


def test_guard_listings_must_be_filtered_to_this_runs_label():
    g = guard()
    with pytest.raises(errors.RecoveryRefused):
        g.validate(["ps", "-a", "-q"])
    g.validate(["ps", "-a", "-q", "--filter", f"label={g.label}"])


# ── the effects' argv ────────────────────────────────────────────────────────


class Rehearsal:
    """A session built over fakes from a really captured (fake-served) bundle."""

    def __init__(self, env, *, spec=None, images=None):
        self.env = env
        result = env.capture()
        self.manifest = load_manifest(
            (Path(result.bundle_directory) / "manifest.json").read_bytes()
        )
        self.fake = FakeDocker(
            local_images=images
            if images is not None
            else {"sha256:" + "a" * 64, "sha256:" + "d" * 64, "app@sha256:" + "d" * 64}
        )
        self.spec = spec or SimpleNamespace(
            product="demo",
            image="app@sha256:" + "d" * 64,
            database=SimpleNamespace(
                roles=(SimpleNamespace(name="app_user", kind="tenant_app"),),
                isolation=(),
            ),
        )

    def session(self):
        config = dataclasses.replace(
            self.env.config,
            app_env=(
                (
                    "DATABASE_URL",
                    "pg://{runtime_role}:{runtime_password}@{db_host}/{db_name}",
                ),
            ),
            readiness_command=("true",),
        )
        return build_recovery_session(
            self.spec,
            self.manifest,
            config=config,
            trusted_uid=os.getuid(),
            runner=self.fake.runner,
            popen=self.fake.popen,
            run_id=RUN,
            age=self.env.age,
        )


@pytest.fixture
def rehearsal(env):
    # `docker` must resolve for build_recovery_session; any executable will do.
    import shutil

    if shutil.which("docker") is None:
        pytest.skip("needs a `docker` on PATH only to resolve the binary name")
    return Rehearsal(env)


def test_the_session_is_a_real_recovery_session_with_the_descriptor_image(rehearsal):
    session = rehearsal.session()
    assert isinstance(session.effects, RecoveryEffects)
    assert session.product_image == "app@sha256:" + "d" * 64
    assert session.source_evidence.role_names == {"app_admin", "app_group", "app_user"}
    assert rehearsal.fake.argvs == []  # nothing touched docker while building it


def test_create_fresh_target_has_no_network_no_ports_limits_and_scram(rehearsal):
    session = rehearsal.session()
    target = session.effects.create_fresh_target(major_version=16)
    argv = rehearsal.fake.containers[target.identifier]
    assert argv[argv.index("--network") + 1] == "none"
    for forbidden in ("-p", "--publish", "-P", "--privileged"):
        assert forbidden not in argv
    assert argv[argv.index("--label") + 1] == f"dotmac.recovery_rehearsal.run={RUN}"
    for flag in ("--cpus", "--memory", "--pids-limit", "--cap-drop"):
        assert flag in argv
    assert argv[argv.index("--cap-drop") + 1] == "ALL"
    assert "no-new-privileges" in argv
    # The image is the custody record's image id, found locally. No pull.
    assert argv[-1] == "sha256:" + "a" * 64
    assert not any(a[0] in ("pull", "build") for a in rehearsal.fake.argvs)
    # The bootstrap password lives in an env-file, never in an argv...
    env_text = rehearsal.fake.env_file_text[target.identifier]
    assert "POSTGRES_PASSWORD=" in env_text
    secret = env_text.split("POSTGRES_PASSWORD=")[1].splitlines()[0]
    assert all(secret not in token for a in rehearsal.fake.argvs for token in a)
    assert "POSTGRES_HOST_AUTH_METHOD=scram-sha-256" in env_text
    assert "--auth-host=scram-sha-256" in env_text
    # ...and the file is gone once the container exists.
    run_dir = rehearsal.env.config.run_dir
    assert not list(run_dir.rglob("*.env"))


def test_a_manifest_major_that_differs_from_custody_is_refused_before_docker(rehearsal):
    session = rehearsal.session()
    with pytest.raises(errors.RecoveryRefused) as raised:
        session.effects.create_fresh_target(major_version=15)
    assert raised.value.code == errors.MAJOR_MISMATCH
    assert rehearsal.fake.argvs == []


def test_a_missing_local_image_refuses_and_never_pulls(env):
    import shutil

    if shutil.which("docker") is None:
        pytest.skip("needs a `docker` on PATH only to resolve the binary name")
    rehearsal = Rehearsal(env, images=set())
    session = rehearsal.session()
    with pytest.raises(errors.RecoveryRefused) as raised:
        session.effects.create_fresh_target(major_version=16)
    assert raised.value.code == errors.IMAGE_ABSENT
    assert all(a[0] != "pull" for a in rehearsal.fake.argvs)
    assert rehearsal.fake.created() == []


def test_a_failed_start_destroys_what_it_created_and_reports_the_failure(rehearsal):
    rehearsal.fake.fail_run_for = "-db"
    session = rehearsal.session()
    with pytest.raises(errors.RecoveryRefused) as raised:
        session.effects.create_fresh_target(major_version=16)
    assert raised.value.code == errors.TARGET_FAILED
    assert rehearsal.fake.volumes == set()  # the labelled volume was removed too


def test_destroy_removes_every_object_and_proves_it(rehearsal):
    session = rehearsal.session()
    target = session.effects.create_fresh_target(major_version=16)
    session.effects.destroy_target(target)
    assert rehearsal.fake.containers == {}
    assert rehearsal.fake.volumes == set()
    assert session.effects.count_run_objects() == {
        "containers": 0,
        "volumes": 0,
        "networks": 0,
    }


def test_destroy_raises_when_something_survives(rehearsal):
    session = rehearsal.session()
    target = session.effects.create_fresh_target(major_version=16)
    original = rehearsal.fake.runner

    def stubborn(argv, data):
        if list(argv[1:2]) == ["rm"]:
            return original(["docker", "inspect", argv[-1]], data)  # does not remove
        return original(argv, data)

    session.effects._guard._runner = stubborn
    with pytest.raises(errors.RecoveryRefused) as raised:
        session.effects.destroy_target(target)
    assert raised.value.code == errors.TARGET_FAILED


def test_an_effect_on_a_target_that_is_not_this_runs_is_refused(rehearsal):
    session = rehearsal.session()
    session.effects.create_fresh_target(major_version=16)
    from dotmac_deployment_foundation.recovery_execution import RestoreTarget

    with pytest.raises(errors.RecoveryRefused) as raised:
        session.effects.observe_plane_isolation(
            RestoreTarget(identifier="serving-db", major_version=16)
        )
    assert raised.value.code == errors.OBJECT_NOT_OURS


def test_session_refuses_a_descriptor_for_another_product(env):
    rehearsal = Rehearsal(env)
    rehearsal.spec = SimpleNamespace(product="someone-else", image="x")
    with pytest.raises(errors.RecoveryRefused) as raised:
        rehearsal.session()
    assert raised.value.code == errors.BUNDLE_PRODUCT_MISMATCH


def test_a_tampered_bundle_is_refused_before_any_docker_call(env):
    import shutil

    if shutil.which("docker") is None:
        pytest.skip("needs a `docker` on PATH only to resolve the binary name")
    rehearsal = Rehearsal(env)
    directory = next(env.root.iterdir())
    target = directory / "components" / "database_dump.pgdump.age"
    blob = bytearray(target.read_bytes())
    blob[-3] ^= 0x01
    target.write_bytes(bytes(blob))
    with pytest.raises(errors.RecoveryRefused) as raised:
        rehearsal.session()
    assert raised.value.code == errors.BUNDLE_TAMPERED
    assert rehearsal.fake.argvs == []


def test_a_manifest_with_no_bundle_is_refused(env):
    rehearsal = Rehearsal(env)
    import shutil

    shutil.rmtree(next(env.root.iterdir()))
    with pytest.raises(errors.RecoveryRefused) as raised:
        rehearsal.session()
    assert raised.value.code == errors.BUNDLE_ABSENT


def test_the_runtime_role_must_be_exactly_one_tenant_app_role(env):
    rehearsal = Rehearsal(env)
    rehearsal.spec = SimpleNamespace(
        product="demo",
        image="x@sha256:" + "d" * 64,
        database=SimpleNamespace(roles=(), isolation=()),
    )
    with pytest.raises(errors.RecoveryRefused) as raised:
        rehearsal.session()
    assert raised.value.code == errors.ROLE_AMBIGUOUS


# ── bindings, discovery and the dedicated environment ────────────────────────


def test_bindings_set_only_the_recovery_session_and_no_admission_yet():
    bound = bindings()
    assert isinstance(bound, ExecutionBindings)
    assert bound.provider == PROVIDER_NAME
    assert bound.build_recovery_session is build_recovery_session
    assert bound.restore_rehearsal_admission_provider is None
    others = {
        f.name
        for f in dataclasses.fields(bound)
        if f.name not in ("provider", "build_recovery_session")
    }
    assert all(getattr(bound, name) is None for name in others)


def _entry(dist: str, name: str):
    return SimpleNamespace(
        name=name, dist=SimpleNamespace(name=dist), load=lambda: bindings
    )


def test_this_distribution_alone_is_discovered():
    found = discover_bindings(
        entries=[_entry("dotmac-recovery-postgres", PROVIDER_NAME)]
    )
    assert found is not None and found.provider == PROVIDER_NAME


def test_two_bindings_distributions_make_discovery_refuse():
    entries = [
        _entry("dotmac-recovery-postgres", PROVIDER_NAME),
        _entry("an-agents-own-bindings", "assembly"),
    ]
    with pytest.raises(PreconditionFailed) as raised:
        discover_bindings(entries=entries)
    assert raised.value.code == DISCOVERY_AMBIGUOUS


def test_the_package_refuses_to_run_beside_another_bindings_distribution():
    require_dedicated_environment(
        entries=[_entry("dotmac_recovery_postgres", PROVIDER_NAME)]
    )
    other = [
        _entry("dotmac-recovery-postgres", PROVIDER_NAME),
        _entry("an-agents-own-bindings", "assembly"),
    ]
    assert foreign_declarers(entries=other) == ("an-agents-own-bindings",)
    with pytest.raises(errors.RecoveryRefused) as raised:
        require_dedicated_environment(entries=other)
    assert raised.value.code == errors.ENVIRONMENT_NOT_DEDICATED


def test_the_installed_entry_point_resolves_to_these_bindings():
    import importlib.metadata as md

    entries = list(
        md.entry_points(group="dotmac_deployment_foundation.execution_bindings")
    )
    ours = [e for e in entries if e.dist and e.dist.name == "dotmac-recovery-postgres"]
    assert [e.name for e in ours] == [PROVIDER_NAME]
    assert ours[0].load() is bindings


def test_real_metadata_discovery_refuses_when_a_second_distribution_declares_the_group(
    tmp_path, monkeypatch
):
    """The same refusal with REAL installed-distribution metadata, not fakes.

    A throwaway `fake-agent-bindings` dist-info is put on the import path
    declaring the same entry-point group, exactly as an agent's own bindings
    distribution would. Foundation discovery must refuse to pick, and this
    package's own guard must refuse to run.
    """
    import importlib
    import sys

    dist = tmp_path / "fake_agent_bindings-0.0.1.dist-info"
    dist.mkdir()
    (dist / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: fake-agent-bindings\nVersion: 0.0.1\n"
    )
    (dist / "entry_points.txt").write_text(
        "[dotmac_deployment_foundation.execution_bindings]\n"
        "assembly = fake_agent_bindings:bindings\n"
    )
    (tmp_path / "fake_agent_bindings.py").write_text(
        "def bindings():\n    raise AssertionError('never loaded')\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    importlib.invalidate_caches()
    assert "fake_agent_bindings" not in sys.modules
    with pytest.raises(PreconditionFailed) as raised:
        discover_bindings()
    assert raised.value.code == DISCOVERY_AMBIGUOUS
    assert "dotmac-recovery-postgres" in str(raised.value)
    assert "fake-agent-bindings" in str(raised.value)
    with pytest.raises(errors.RecoveryRefused) as guard_raised:
        require_dedicated_environment()
    assert guard_raised.value.code == errors.ENVIRONMENT_NOT_DEDICATED


def test_destroy_is_idempotent_and_removes_nothing_the_second_time(rehearsal):
    session = rehearsal.session()
    target = session.effects.create_fresh_target(major_version=16)
    session.effects.destroy_target(target)
    removals_after_first = [
        a for a in rehearsal.fake.argvs if a[0] == "rm" or a[:2] == ["volume", "rm"]
    ]
    assert removals_after_first  # the first call really removed things
    session.effects.destroy_target(target)  # already destroyed: succeeds
    session.effects.destroy_target(target)
    removals_after_third = [
        a for a in rehearsal.fake.argvs if a[0] == "rm" or a[:2] == ["volume", "rm"]
    ]
    assert removals_after_third == removals_after_first  # and removed nothing else
    assert rehearsal.fake.containers == {} and rehearsal.fake.volumes == set()


def test_destroy_on_a_partly_destroyed_target_finishes_the_job(rehearsal):
    session = rehearsal.session()
    target = session.effects.create_fresh_target(major_version=16)
    rehearsal.fake.containers.pop(target.identifier)  # the container is already gone
    assert rehearsal.fake.volumes  # its volume is not
    session.effects.destroy_target(target)
    assert rehearsal.fake.volumes == set()


def test_destroy_sweeps_a_labelled_object_the_effects_never_tracked(rehearsal):
    session = rehearsal.session()
    target = session.effects.create_fresh_target(major_version=16)
    stray = session.effects._guard.name("stray")
    rehearsal.fake.containers[stray] = ["run"]
    session.effects.destroy_target(target)
    assert stray not in rehearsal.fake.containers


def test_destroy_never_acts_for_a_target_outside_this_run(rehearsal):
    from dotmac_deployment_foundation.recovery_execution import RestoreTarget

    session = rehearsal.session()
    with pytest.raises(errors.RecoveryRefused) as raised:
        session.effects.destroy_target(
            RestoreTarget(identifier="serving-db", major_version=16)
        )
    assert raised.value.code == errors.OBJECT_NOT_OURS
    assert rehearsal.fake.argvs == []


def test_every_partial_creation_failure_cleans_up_before_raising(rehearsal):
    """Foundation knows no target when creation fails midway, so the effects
    must leave nothing labelled behind - at each point creation can fail."""
    for failing in ("volume", "run", "ready", "major"):
        fake = rehearsal.fake = FakeDocker(
            local_images=set(rehearsal.fake.local_images)
        )
        if failing == "run":
            fake.fail_run_for = "-db"
        if failing == "major":
            fake.major = "150002"
        if failing == "volume":
            original = fake.runner

            def refuse_volume(argv, data, _o=original):
                if list(argv[1:3]) == ["volume", "create"]:
                    return subprocess.CompletedProcess(argv, 1, b"", b"no")
                return _o(argv, data)

            fake.runner = refuse_volume
        if failing == "ready":
            original_logs = fake.runner

            def never_ready(argv, data, _o=original_logs):
                if list(argv[1:2]) == ["logs"]:
                    return subprocess.CompletedProcess(argv, 0, b"", b"")
                return _o(argv, data)

            fake.runner = never_ready
        session = rehearsal.session()
        session.effects._config = dataclasses.replace(
            session.effects._config, ready_timeout_seconds=1
        )
        session.effects._sleep = lambda seconds: None
        ticks = iter(range(10_000))
        session.effects._clock = lambda ticks=ticks: float(next(ticks))
        with pytest.raises(errors.RecoveryRefused):
            session.effects.create_fresh_target(major_version=16)
        assert fake.containers == {}, failing
        assert fake.volumes == set(), failing
        assert not list(rehearsal.env.config.run_dir.rglob("*.env")), failing


# ── review fixes (#1203): F2, F8, F9 ─────────────────────────────────────────


def _dead_daemon(argv, data):
    return subprocess.CompletedProcess(
        argv,
        1,
        b"",
        b"Cannot connect to the Docker daemon at unix:///var/run/docker.sock",
    )


def test_destroy_never_returns_normally_when_docker_cannot_list(rehearsal):
    """F2: an unreachable daemon must read as 'destruction unproven', never 0."""
    session = rehearsal.session()
    target = session.effects.create_fresh_target(major_version=16)
    session.effects._guard._runner = _dead_daemon
    with pytest.raises(errors.RecoveryRefused) as raised:
        session.effects.destroy_target(target)
    assert raised.value.code == errors.TARGET_FAILED
    assert "unproven" in str(raised.value)
    with pytest.raises(errors.RecoveryRefused):
        session.effects.count_run_objects()


def test_a_failed_removal_other_than_already_gone_is_unproven(rehearsal):
    session = rehearsal.session()
    target = session.effects.create_fresh_target(major_version=16)
    original = session.effects._guard._runner

    def refuse_rm(argv, data):
        if list(argv[1:2]) == ["rm"]:
            return subprocess.CompletedProcess(argv, 1, b"", b"device busy")
        return original(argv, data)

    session.effects._guard._runner = refuse_rm
    with pytest.raises(errors.RecoveryRefused) as raised:
        session.effects.destroy_target(target)
    assert "unproven" in str(raised.value)


def test_a_container_already_gone_is_not_an_error(rehearsal):
    session = rehearsal.session()
    target = session.effects.create_fresh_target(major_version=16)
    original = session.effects._guard._runner

    def already_gone(argv, data):
        if list(argv[1:2]) == ["rm"]:
            rehearsal.fake.containers.clear()
            return subprocess.CompletedProcess(
                argv, 1, b"", b"Error: No such container"
            )
        return original(argv, data)

    session.effects._guard._runner = already_gone
    session.effects.destroy_target(target)


def test_a_failed_creation_with_a_dead_daemon_keeps_the_cleanup_failure_visible(
    rehearsal,
):
    rehearsal.fake.fail_run_for = "-db"
    session = rehearsal.session()
    original = session.effects._guard._runner
    state = {"dead": False}

    def flaky(argv, data):
        if list(argv[1:2]) == ["run"]:
            state["dead"] = True
        if state["dead"] and list(argv[1:2]) in (["ps"], ["rm"]):
            return _dead_daemon(argv, data)
        return original(argv, data)

    session.effects._guard._runner = flaky
    with pytest.raises(errors.RecoveryRefused) as raised:
        session.effects.create_fresh_target(major_version=16)
    assert any("cleanup" in note for note in getattr(raised.value, "__notes__", []))


def test_guard_refuses_host_mounts_host_network_and_other_privilege_flags():
    g = guard()
    base = ["run", "-d", "--name", g.name("x"), "--label", g.label, "--network", "none"]
    g.validate([*base, "img"])
    for extra in (
        ["-v", "/etc:/x"],
        ["--volume", "/etc:/x"],
        ["--network=host"],
        ["--pid", "host"],
        ["--pid=host"],
        ["--ipc", "host"],
        ["--userns", "host"],
        ["--device", "/dev/sda"],
        ["--cap-add", "SYS_ADMIN"],
        ["--cap-add", "ALL"],
        ["--security-opt", "seccomp=unconfined"],
        ["--mount", "type=bind,src=/etc,dst=/x"],
        ["--mount", "type=volume,src=somebody-elses,dst=/x"],
        ["--mount", f"type=volume,src={g.name('d')},dst=/x,bind-propagation=rshared"],
        ["--tmpfs", "/x"],
        ["--cap-drop", "NET_RAW"],
        ["--label", "other=1"],
    ):
        with pytest.raises(errors.RecoveryRefused):
            g.validate([*base, *extra, "img"])
    # a mount of a volume this run has NOT created is refused (docker would
    # auto-create it unlabelled), and is allowed once it was created and labelled
    mount = ["--mount", f"type=volume,src={g.name('d')},dst=/data"]
    with pytest.raises(errors.RecoveryRefused):
        g.validate([*base, *mount, "img"])
    g.validate(["volume", "create", "--label", g.label, g.name("d")])
    g.validate([*base, *mount, "--cap-add", "CHOWN", "--cap-drop", "ALL", "img"])


def test_an_identity_readable_by_others_is_refused_before_any_docker_call(env):
    import shutil

    if shutil.which("docker") is None:
        pytest.skip("needs a `docker` on PATH only to resolve the binary name")
    rehearsal = Rehearsal(env)
    os.chmod(env.identity, 0o644)
    try:
        with pytest.raises(errors.RecoveryRefused) as raised:
            rehearsal.session()
        assert raised.value.code == errors.CONFIG_UNTRUSTED
        assert rehearsal.fake.argvs == []
    finally:
        os.chmod(env.identity, 0o600)


def test_a_run_directory_open_to_others_is_refused(rehearsal):
    session = rehearsal.session()
    directory = rehearsal.env.config.run_dir / "dotmac-recovery-postgres"
    directory.mkdir(parents=True, mode=0o755)
    os.chmod(directory, 0o755)  # noqa: S103 - the unsafe mode IS the test
    with pytest.raises(errors.RecoveryRefused) as raised:
        session.effects.create_fresh_target(major_version=16)
    assert raised.value.code == errors.BUNDLE_ROOT_UNSAFE
    assert rehearsal.fake.created() == []


def test_env_file_must_sit_inside_the_runs_private_directory(tmp_path):
    inside = tmp_path / "run" / "dotmac-recovery-postgres"
    inside.mkdir(parents=True)
    g = DockerGuard(
        "docker", run_id=RUN, denied=DENIED, runner=lambda a, d: None, env_dir=inside
    )
    base = ["run", "-d", "--name", g.name("x"), "--label", g.label, "--network", "none"]
    g.validate([*base, "--env-file", str(inside / "x.env"), "img"])
    for bad in (
        str(tmp_path / "other.env"),
        str(inside / ".." / "other.env"),
        str(inside / "sub" / "x.env"),
        "relative.env",
        "/etc/shadow",
    ):
        with pytest.raises(errors.RecoveryRefused):
            g.validate([*base, "--env-file", bad, "img"])
    with pytest.raises(errors.RecoveryRefused):
        guard().validate([*base, "--env-file", str(inside / "x.env"), "img"])
