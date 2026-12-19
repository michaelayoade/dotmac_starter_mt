# ruff: noqa: S603, S607
"""S3 against a REAL Docker daemon and a REAL PostgreSQL.

What this proves end to end, with nothing mocked but the admission provider:

* `capture` reads a live PostgreSQL 16 container as its superuser, read-only,
  into an age-encrypted bundle;
* Foundation's `recovery-bundle --manifest` prints the restore procedure for it;
* Foundation's `restore-rehearsal --execute --manifest` drives all ten steps
  against a disposable `--network none` target built from the serving image and
  prints `RESTORE REHEARSAL PROVED`;
* the negative paths refuse: a tampered component (zero containers ever
  created), a planted catalogue defect (REFUSED), missing admission (zero
  containers), a wrong credential at step 9, readiness as the wrong role;
* `verify-restored` finds a planted drift in a restored database.

The ONE test double is the admission provider: the rehearsal admission provider
(S4) is a separate security-reviewed slice that does not exist yet, so the
executor is handed a synthetic accepting provider (see synthetic_admission.py).
Until S4, a rehearsal through the installed entry point refuses, and
`test_missing_admission_is_refused_with_zero_containers` proves that.

Run only where Docker is available. `RECOVERY_REQUIRE_DOCKER=1` turns "no
daemon" into a failure so CI cannot pass by skipping.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import secrets
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest
from dotmac_deployment_foundation import cli as foundation_cli
from dotmac_deployment_foundation.execution_bindings import ExecutionBindings
from dotmac_deployment_foundation.recovery import (
    BundleComponent,
    build_manifest,
    load_manifest,
)
from dotmac_deployment_foundation.recovery_execution import (
    RecoveryExecutor,
    RecoveryOutcome,
)
from dotmac_deployment_foundation.spec import ProductDeploymentSpec
from dotmac_recovery_postgres import errors
from dotmac_recovery_postgres.age import Age
from dotmac_recovery_postgres.bundle import (
    component_path,
    directory_name,
    locate_bundle,
    verify_bundle,
)
from dotmac_recovery_postgres.capture import capture
from dotmac_recovery_postgres.catalog import components_to_evidence
from dotmac_recovery_postgres.config import RecoveryConfig
from dotmac_recovery_postgres.runtime import DockerExec
from dotmac_recovery_postgres.session import session_factory
from dotmac_recovery_postgres.verify_restored import verify_restored
from rpg_support.synthetic_admission import SyntheticAcceptingProvider

pytestmark = pytest.mark.docker

HERE = Path(__file__).parent
BASE_IMAGE = os.environ.get("RECOVERY_TEST_POSTGRES_IMAGE", "postgres:16")
PREFIX = "dr-rehearsal-"


def docker(*args: str, data: bytes | None = None, check: bool = True):
    done = subprocess.run(  # nosec B603 B607 -- fixed argv, shell=False
        ["docker", *args], input=data, capture_output=True, check=False
    )
    if check and done.returncode != 0:
        raise AssertionError(
            f"docker {args[0]} failed ({done.returncode}): "
            + done.stderr.decode(errors="replace")[:400]
        )
    return done


def _docker_up() -> bool:
    if shutil.which("docker") is None:
        return False
    return docker("info", check=False).returncode == 0


@pytest.fixture(scope="module", autouse=True)
def _require_docker():
    if _docker_up():
        return
    if os.environ.get("RECOVERY_REQUIRE_DOCKER") == "1":
        pytest.fail("RECOVERY_REQUIRE_DOCKER=1 and there is no Docker daemon")
    pytest.skip("no Docker daemon")


def rehearsal_objects() -> dict[str, list[str]]:
    """Everything this package could have created, by name prefix."""

    def names(*argv: str) -> list[str]:
        out = docker(*argv, check=False).stdout.decode().split()
        return sorted(out)

    return {
        "containers": names(
            "ps", "-a", "--filter", f"name={PREFIX}", "--format", "{{.Names}}"
        ),
        "volumes": names(
            "volume", "ls", "--filter", f"name={PREFIX}", "--format", "{{.Name}}"
        ),
        "networks": names(
            "network", "ls", "--filter", f"name={PREFIX}", "--format", "{{.Name}}"
        ),
    }


def reap() -> None:
    """Test hygiene only (never the package): remove anything left by a run."""
    objects = rehearsal_objects()
    for name in objects["containers"]:
        docker("rm", "-f", "-v", name, check=False)
    for name in objects["volumes"]:
        docker("volume", "rm", "-f", name, check=False)


def created_since(started: float) -> list[str]:
    """Names of every rehearsal container CREATED since `started` (even if gone)."""
    done = docker(
        "events", "--since", str(int(started) - 1), "--until", str(time.time()),
        "--filter", "type=container", "--filter", "event=create",
        "--format", "{{.Actor.Attributes.name}}",
        check=False,
    )  # fmt: skip
    return [n for n in done.stdout.decode().split() if n.startswith(PREFIX)]


def foundation_destroys_on_every_exit() -> bool:
    """Has Foundation's S1 landed? Detected by S1's real shape (#1202):
    `RecoveryExecutor._destroy_created_target` exists and `RecoveryOutcome`
    carries `destroy_failed`. The workflow's one allowed skip is conditional on
    this same check failing (it asks the dedicated environment directly)."""
    return hasattr(
        RecoveryExecutor, "_destroy_created_target"
    ) and "destroy_failed" in {
        field.name for field in dataclasses.fields(RecoveryOutcome)
    }


@dataclasses.dataclass
class Rig:
    tmp: Path
    serving: str
    config: RecoveryConfig
    descriptor: Path
    spec: ProductDeploymentSpec
    manifest_path: Path
    manifest: Any
    identity: Path
    recipients: Path
    app_image_ref: str
    result: Any
    results: dict[str, Any] = dataclasses.field(default_factory=dict)


def _wait_serving_ready(name: str) -> None:
    deadline = time.time() + 120
    while time.time() < deadline:
        logs = docker("logs", name, check=False)
        text = logs.stdout.decode(errors="replace") + logs.stderr.decode(
            errors="replace"
        )
        if "init process complete" in text:
            ready = docker(
                "exec", name, "pg_isready", "-U", "postgres", "-d", "appdb",
                check=False,
            )  # fmt: skip
            if ready.returncode == 0:
                return
        time.sleep(1)
    raise AssertionError("the serving fixture container never became ready")


@pytest.fixture(scope="module")
def rig(tmp_path_factory):
    for tool in ("age", "age-keygen"):
        if shutil.which(tool) is None:
            pytest.fail(f"{tool} is required for the Docker rehearsal")
    tmp = tmp_path_factory.mktemp("rehearsal")
    reap()
    suffix = secrets.token_hex(4)
    serving = f"rpg-ci-serving-{suffix}"
    app_tag = f"rpg-ci-app:{suffix}"
    if docker("image", "inspect", BASE_IMAGE, check=False).returncode != 0:
        docker("pull", BASE_IMAGE)  # test fixture only; the package never pulls
    try:
        docker(
            "run", "-d", "--name", serving,
            "-e", f"POSTGRES_PASSWORD={secrets.token_urlsafe(24)}",
            "-e", "POSTGRES_DB=appdb",
            BASE_IMAGE,
        )  # fmt: skip
        _wait_serving_ready(serving)
        sql = (HERE / "fixtures" / "serving.sql").read_bytes()
        docker(
            "exec", "-i", serving, "psql", "-X", "-q", "-v", "ON_ERROR_STOP=1",
            "-U", "postgres", "-d", "appdb",
            data=sql,
        )  # fmt: skip
        docker(
            "build", "-t", app_tag, "-",
            data=f'FROM {BASE_IMAGE}\nCMD ["sleep", "infinity"]\n'.encode(),
        )  # fmt: skip
        app_id = docker("image", "inspect", "--format", "{{.Id}}", app_tag).stdout
        app_ref = "localhost/rpg-ci-app@" + app_id.decode().strip()
        descriptor = tmp / "product.toml"
        descriptor.write_text(
            (HERE / "fixtures" / "rehearsal-product.toml.tmpl")
            .read_text()
            .replace("@@IMAGE@@", app_ref)
        )
        spec = ProductDeploymentSpec.load(descriptor)

        identity = tmp / "identity.txt"
        subprocess.run(  # nosec B603 B607 -- fixed argv
            ["age-keygen", "-o", str(identity)], capture_output=True, check=True
        )
        recipients = tmp / "recipients.txt"
        recipients.write_text(
            subprocess.run(  # nosec B603 B607 -- fixed argv
                ["age-keygen", "-y", str(identity)], capture_output=True, check=True
            ).stdout.decode()
        )
        root = tmp / "bundles"
        root.mkdir(mode=0o700)
        config = RecoveryConfig(
            bundle_root=root,
            serving_container=serving,
            database="appdb",
            superuser="postgres",
            recipient_file=recipients,
            identity_file=identity,
            run_dir=tmp / "run",
            ready_timeout_seconds=90,
            must_be_empty_dirs=(tmp / "outbox",),
            app_env=(
                (
                    "DATABASE_URL",
                    "postgresql://{runtime_role}:{runtime_password}"
                    "@{db_host}:{db_port}/{db_name}",
                ),
            ),
            readiness_command=(
                "sh", "-c",
                'psql "$DATABASE_URL" -X -q -t -A -c "select current_user"',
            ),
        )  # fmt: skip
        result = capture(
            config,
            exec_=DockerExec("docker"),
            age=Age(),
            product=spec.product,
            environment=spec.environment,
            source_revision=spec.source_revision,
            product_image=spec.image,
            apply=True,
            trusted_uid=os.getuid(),
        )
        manifest_path = Path(result.bundle_directory) / "manifest.json"
        yield Rig(
            tmp=tmp,
            serving=serving,
            config=config,
            descriptor=descriptor,
            spec=spec,
            manifest_path=manifest_path,
            manifest=load_manifest(manifest_path.read_bytes()),
            identity=identity,
            recipients=recipients,
            app_image_ref=app_ref,
            result=result,
        )
    finally:
        reap()
        docker("rm", "-f", "-v", serving, check=False)
        docker("rmi", "-f", app_tag, check=False)


@pytest.fixture(autouse=True)
def _clean_between_tests():
    reap()
    yield
    reap()


def bind(rig: Rig, *, config: RecoveryConfig | None = None, admission: Any = None):
    """Make the CLI discover bindings built from this rig's session factory."""
    cfg = config or rig.config
    bindings = ExecutionBindings(
        provider="recovery-rehearsal",
        build_recovery_session=session_factory(config=cfg, trusted_uid=os.getuid()),
        restore_rehearsal_admission_provider=admission,
    )
    return lambda args: bindings


def rehearse(rig: Rig, monkeypatch, capsys, *, manifest_path=None, **bind_args):
    monkeypatch.setattr(foundation_cli, "_load_bindings", bind(rig, **bind_args))
    started = time.time()
    code = foundation_cli.main(
        [
            "--descriptor", str(rig.descriptor),
            "restore-rehearsal",
            "--execute",
            "--manifest", str(manifest_path or rig.manifest_path),
        ]
    )  # fmt: skip
    out = capsys.readouterr()
    return code, out.out, out.err, started


# ── S2 on a real database ────────────────────────────────────────────────────


def test_capture_produced_a_real_bundle_of_the_thirteen_components(rig):
    directory = Path(rig.result.bundle_directory)
    assert directory.name == directory_name(rig.manifest)
    assert rig.result.postgres_major == 16
    assert rig.result.excluded_superusers == ("postgres",)
    # The cluster-mate role of another product is not in the bundle.
    assert "unrelated_role" not in rig.result.role_closure
    assert set(rig.result.role_closure) == {
        "other_reader", "rb_admin", "rb_app", "rb_disp", "rb_group",
    }  # fmt: skip
    assert rig.result.migration_heads == ("head_a", "head_b")
    assert len(list((directory / "components").iterdir())) == 13
    for path in directory.rglob("*"):
        if path.is_file():
            blob = path.read_bytes()
            assert b"alpha-row-value" not in blob and b"PGDMP" not in blob


def test_the_extension_owned_objects_are_not_source_evidence(rig):
    location = locate_bundle(rig.config.bundle_root, rig.manifest)
    evidence = components_to_evidence(verify_bundle(Age(), rig.identity, location))
    assert {e.name for e in evidence.extensions} >= {"pgcrypto", "plpgsql"}
    assert not [f for f in evidence.functions if "pgp_" in f.signature]
    assert evidence.role_names == set(rig.manifest.role_closure)


def test_recovery_bundle_prints_the_procedure_for_the_manifest(rig, capsys):
    code = foundation_cli.main(
        [
            "--descriptor", str(rig.descriptor),
            "recovery-bundle",
            "--manifest", str(rig.manifest_path),
        ]
    )  # fmt: skip
    out = capsys.readouterr().out
    assert code == 0
    assert f"bundle {rig.manifest.sha256_digest()}" in out
    assert "restore procedure" in out


def test_verify_restored_proves_a_faithful_restore_and_finds_planted_drift(rig):
    root = rig.config.bundle_root
    location = locate_bundle(root, rig.manifest)
    age = Age()
    dump = b"".join(
        age.decrypt_chunks(
            rig.identity,
            component_path(location.directory, BundleComponent.DATABASE_DUMP),
        )
    )

    def restore_into(name: str) -> None:
        docker("exec", rig.serving, "createdb", "-U", "postgres", name)
        docker(
            "exec", "-i", rig.serving, "pg_restore", "--exit-on-error",
            "-U", "postgres", "-d", name, data=dump,
        )  # fmt: skip

    exec_ = DockerExec("docker")
    restore_into("restored_ok")
    ok = verify_restored(
        rig.config, rig.manifest, database="restored_ok", exec_=exec_, age=age,
        isolation=rig.spec.database.isolation, trusted_uid=os.getuid(),
    )  # fmt: skip
    assert ok.findings == ()
    assert ok.migration_heads == ("head_a", "head_b")

    restore_into("restored_drift")
    docker(
        "exec", rig.serving, "psql", "-X", "-q", "-U", "postgres",
        "-d", "restored_drift",
        "-c", "REVOKE SELECT ON public.tenants FROM rb_app; "
              "GRANT SELECT ON public.platform_admins TO rb_app;",
    )  # fmt: skip
    bad = verify_restored(
        rig.config, rig.manifest, database="restored_drift", exec_=exec_, age=age,
        isolation=rig.spec.database.isolation, trusted_uid=os.getuid(),
    )  # fmt: skip
    text = " ".join(bad.findings)
    assert "lost SELECT" in text and "rb_app" in text
    assert "tenant-role-cannot-reach-platform-tables" in text


# ── S3: the rehearsal ────────────────────────────────────────────────────────


def test_a_real_rehearsal_is_proved(rig, monkeypatch, capsys):
    code, out, err, started = rehearse(
        rig, monkeypatch, capsys, admission=SyntheticAcceptingProvider()
    )
    print(out)  # the step lines are the CI evidence
    assert code == 0, err
    assert "RESTORE REHEARSAL PROVED" in out
    for step in (
        "fresh_target", "restore_roles", "restore_objects", "adjudicate",
        "install_login_material", "prove_catalog", "prove_plane_isolation",
        "prove_revocations", "start_product_image", "emit_receipt",
    ):  # fmt: skip
        assert f"  ok    {step}" in out
    assert len(created_since(started)) == 2  # the target and the application
    # No plaintext and no env-file left behind.
    assert not list((rig.tmp / "run").rglob("*.env"))
    rig.results["proved"] = (out, rehearsal_objects())


def test_target_is_destroyed_on_success_once_foundation_destroys_on_every_exit(rig):
    """Depends on S1 (Foundation: destroy the target on EVERY exit).

    Until S1 is in this branch's Foundation the executor only destroys on an
    adjudicated DESTROY, so a proved run leaves its target behind and this test
    is skipped (named, visible), not weakened. This package's `destroy_target`
    is exercised for real by `test_target_isolation_and_destroy_are_proved`.
    """
    if not foundation_destroys_on_every_exit():
        pytest.skip("Foundation S1 (destroy on every exit) is not in this tree")
    if "proved" not in rig.results:
        pytest.fail("the proved rehearsal did not run first")
    out, objects = rig.results["proved"]
    assert "target DESTROYED" in out
    assert objects == {"containers": [], "volumes": [], "networks": []}


def test_target_isolation_and_destroy_are_proved(rig):
    session = session_factory(config=rig.config, trusted_uid=os.getuid())(
        rig.spec, rig.manifest
    )
    effects = session.effects
    target = effects.create_fresh_target(major_version=16)
    try:
        inspected = json.loads(docker("inspect", target.identifier).stdout.decode())[0]
        host = inspected["HostConfig"]
        assert host["NetworkMode"] == "none"
        assert not host.get("PortBindings")
        assert not inspected["NetworkSettings"].get("Ports")
        assert host["NanoCpus"] and host["Memory"] and host["PidsLimit"]
        assert host["CapDrop"] == ["ALL"]
        assert "no-new-privileges" in " ".join(host["SecurityOpt"])
        run_label = inspected["Config"]["Labels"]["dotmac.recovery_rehearsal.run"]
        assert target.identifier.startswith(f"{PREFIX}{run_label}-")
        assert target.identifier != rig.serving
        # Host connections never use trust: the CP 2026-08-30 lesson.
        assert effects.hba_trust_host_lines() == 0
        # The guard refuses the serving container by name, for real.
        from dotmac_recovery_postgres.effects import GuardedExec

        with pytest.raises(errors.RecoveryRefused) as raised:
            GuardedExec(effects._guard, set()).popen(rig.serving, ["psql"])
        assert raised.value.code in (errors.OBJECT_DENIED, errors.OBJECT_NOT_OURS)
    finally:
        effects.destroy_target(target)
    assert rehearsal_objects() == {"containers": [], "volumes": [], "networks": []}
    assert effects.count_run_objects() == {"containers": 0, "volumes": 0, "networks": 0}
    assert docker("inspect", rig.serving, check=False).returncode == 0  # still there


def test_a_tampered_component_is_refused_with_zero_containers_ever_created(
    rig, monkeypatch, capsys, tmp_path
):
    copy_root = tmp_path / "bundles"
    copy_root.mkdir(mode=0o700)
    shutil.copytree(
        rig.result.bundle_directory, copy_root / directory_name(rig.manifest)
    )
    victim = component_path(
        copy_root / directory_name(rig.manifest), BundleComponent.ROW_SECURITY
    )
    blob = bytearray(victim.read_bytes())
    blob[len(blob) // 2] ^= 0xFF
    victim.write_bytes(bytes(blob))
    config = dataclasses.replace(rig.config, bundle_root=copy_root)

    with pytest.raises(errors.RecoveryRefused) as raised:
        session_factory(config=config, trusted_uid=os.getuid())(rig.spec, rig.manifest)
    assert raised.value.code == errors.BUNDLE_TAMPERED

    code, out, err, started = rehearse(
        rig, monkeypatch, capsys, config=config, admission=SyntheticAcceptingProvider()
    )
    assert code == 1 and "PROVED" not in out
    assert created_since(started) == []


def test_missing_admission_is_refused_with_zero_containers(rig, monkeypatch, capsys):
    code, out, err, started = rehearse(rig, monkeypatch, capsys, admission=None)
    assert code == 1 and "PROVED" not in out
    assert created_since(started) == []
    assert rehearsal_objects() == {"containers": [], "volumes": [], "networks": []}


def _forge_bundle_with_planted_privilege(rig: Rig, tmp_path: Path) -> Path:
    """A bundle whose catalogue evidence claims a grant the dump does not carry.

    Everything is re-hashed and re-encrypted, so it passes every integrity
    check; the only thing wrong is that its CLAIM about the source is false. That
    is exactly what a catalogue proof exists to catch.
    """
    root = tmp_path / "forged"
    root.mkdir(mode=0o700)
    age = Age()
    location = locate_bundle(rig.config.bundle_root, rig.manifest)
    documents = verify_bundle(age, rig.identity, location)
    doc = json.loads(documents[BundleComponent.OBJECT_PRIVILEGES])
    doc["privileges"].append(
        {
            "scope": "table", "identity": "public.tenants", "grantee": "rb_app",
            "privilege": "DELETE", "grantor": "rb_admin", "grantable": False,
        }
    )  # fmt: skip
    documents[BundleComponent.OBJECT_PRIVILEGES] = json.dumps(
        doc, sort_keys=True, separators=(",", ":")
    ).encode()
    digests = {c.value: str(rig.manifest.component_digest(c)) for c in BundleComponent}
    digests["object_privileges"] = (
        "sha256:"
        + hashlib.sha256(documents[BundleComponent.OBJECT_PRIVILEGES]).hexdigest()
    )
    manifest = build_manifest(
        product=rig.manifest.product,
        environment=rig.manifest.content["environment"],
        postgres_major=rig.manifest.postgres_major,
        source_revision=rig.manifest.content["source_revision"],
        captured_at_epoch=rig.manifest.content["captured_at_epoch"] + 1,
        evidence=components_to_evidence(documents),
        component_digests=digests,
    )
    target = root / directory_name(manifest)
    shutil.copytree(rig.result.bundle_directory, target)
    path = component_path(target, BundleComponent.OBJECT_PRIVILEGES)
    path.unlink()
    age.encrypt_bytes(
        documents[BundleComponent.OBJECT_PRIVILEGES],
        rig.recipients.read_text().strip(),
        path,
    )
    custody = json.loads((target / "custody.json").read_text())
    custody["manifest_digest"] = manifest.sha256_digest()
    custody["ciphertext"]["object_privileges"]["sha256"] = hashlib.sha256(
        path.read_bytes()
    ).hexdigest()
    (target / "custody.json").write_text(json.dumps(custody))
    (target / "manifest.json").write_bytes(manifest.canonical_bytes() + b"\n")
    return target / "manifest.json"


def test_a_planted_catalogue_defect_is_refused_and_the_target_is_destroyed(
    rig, monkeypatch, capsys, tmp_path
):
    forged = _forge_bundle_with_planted_privilege(rig, tmp_path)
    config = dataclasses.replace(rig.config, bundle_root=forged.parent.parent)
    code, out, err, started = rehearse(
        rig, monkeypatch, capsys, config=config, manifest_path=forged,
        admission=SyntheticAcceptingProvider(),
    )  # fmt: skip
    assert code == 1
    assert "RESTORE REHEARSAL REFUSED" in err and "PROVED" not in out
    assert "lost DELETE" in err and "rb_app" in err
    assert "  ok    install_login_material" in out
    assert "  ok    prove_catalog" not in out
    assert len(created_since(started)) == 1  # the target; never the application
    if foundation_destroys_on_every_exit():
        assert rehearsal_objects() == {"containers": [], "volumes": [], "networks": []}
        assert "target DESTROYED" in out


def test_a_wrong_credential_at_step_9_is_refused(rig, monkeypatch, capsys):
    config = dataclasses.replace(
        rig.config,
        ready_timeout_seconds=15,
        app_env=(
            (
                "DATABASE_URL",
                "postgresql://{runtime_role}:{runtime_password}x"
                "@{db_host}:{db_port}/{db_name}",
            ),
        ),
    )
    code, out, err, _ = rehearse(
        rig, monkeypatch, capsys, config=config, admission=SyntheticAcceptingProvider()
    )
    assert code == 1
    assert "did not become ready" in err and "PROVED" not in out
    assert "  ok    prove_revocations" in out


def test_the_application_reaches_readiness_only_as_the_tenant_role(
    rig, monkeypatch, capsys
):
    config = dataclasses.replace(
        rig.config,
        ready_timeout_seconds=15,
        readiness_command=("sh", "-c", "echo rb_admin"),  # succeeds, as the WRONG role
    )
    code, out, err, _ = rehearse(
        rig, monkeypatch, capsys, config=config, admission=SyntheticAcceptingProvider()
    )
    assert code == 1
    assert "did not become ready" in err and "PROVED" not in out
