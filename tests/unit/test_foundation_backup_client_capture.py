"""F2: opt-in client-mode backup capture (`[backup.datasets.capture]`).

Design 145dca24 section 3. No Docker, no Postgres, no real `age`: a scripted
runner, a fake popen and a stand-in `age` executable. The real-daemon proof is
`test_foundation_backup_client_docker.py`.

Every key and recipient here is a throwaway; the "DSN" is a planted sentinel.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import os
import stat
import sys
from pathlib import Path

import pytest
from dotmac_deployment_foundation.document import build_canonical_document  # noqa: F401
from dotmac_deployment_foundation.engine.plan import build_plan
from dotmac_deployment_foundation.engine.run import BackupResult, CommandResult
from dotmac_deployment_foundation.errors import (
    PreconditionFailed,
    SpecError,
    StepFailed,
)
from dotmac_deployment_foundation.providers import compose_backup_client as client
from dotmac_deployment_foundation.providers.compose_host import ComposeHostEffects
from dotmac_deployment_foundation.recovery import refuse_identity_stripping
from dotmac_deployment_foundation.spec import ProductDeploymentSpec
from dotmac_deployment_foundation.toolchain import DEFAULT_TOOLS

from tests.unit import test_deployment_foundation_compose_topology as topo

DOCKER = DEFAULT_TOOLS["docker"]
IMAGE_DIGEST = "sha256:" + "e" * 64
PG_IMAGE = "registry.example.invalid/postgres@" + IMAGE_DIGEST
RECIPIENT_A = "age1" + "q" * 58
RECIPIENT_B = "age1" + "p" * 58
FAKE_SECRET_KEY = "AGE-SECRET-KEY-1" + "Q" * 58
# Planted: must never appear in argv, exceptions, results, reprs or evidence.
PLANT_PASSWORD = "plant-pw-7d3f91"
PLANT_USER = "plant_user_7d3f91"
PLANT_HOST = "db.plant-7d3f91.example.invalid"
DSN = f"postgresql://{PLANT_USER}:{PLANT_PASSWORD}@{PLANT_HOST}:5433/appdb?sslmode=require"
RAW_DUMP = b"CREATE TABLE t (id int);\nALTER TABLE t OWNER TO erp_owner;\n" * 500

_BLOCK = (
    '[[backup.datasets]]\ncode = "primary"\nkind = "postgres"\n'
    'material = "BACKUP_DATABASE_URL"\nretention_days = 14\n'
)
_CAPTURE_NONE = _BLOCK + (
    "[backup.datasets.capture]\n"
    f'mode = "client"\nnetwork = "back"\nimage = "{PG_IMAGE}"\n'
)
_CAPTURE_AGE = (
    _BLOCK
    + 'encryption = "age"\n'
    + "[backup.datasets.capture]\n"
    + f'mode = "client"\nnetwork = "back"\nimage = "{PG_IMAGE}"\n'
    + 'recipients_material = "BACKUP_AGE_RECIPIENTS_FILE"\n'
)


def descriptor(block: str = _CAPTURE_AGE, *, extra_material: bool = True) -> str:
    text = topo.DESCRIPTOR
    assert _BLOCK in text
    text = text.replace(_BLOCK, block, 1)
    if extra_material:
        old = '"MIGRATION_DATABASE_URL", "BACKUP_DATABASE_URL",'
        assert old in text
        text = text.replace(old, old + ' "BACKUP_AGE_RECIPIENTS_FILE",', 1)
    return text


def parse(block: str = _CAPTURE_AGE, **kw: object) -> ProductDeploymentSpec:
    return ProductDeploymentSpec.loads(descriptor(block, **kw))  # type: ignore[arg-type]


# ── 1. descriptors without the table are byte-identical ─────────────────────

#: Taken from the integration base (20e14366) BEFORE F2 changed any code:
#: canonical digest and a hash over every plan step field.
PRE_F2 = {
    "v1": (
        "sha256:7bdb51f2359ded23383b3463b7eec9410c2ce5af43ac9584b062575fb5fdf035",
        "7346fcaa1cd2ba2618096732125f423d7ca79f16a4e921d5a2a58bab8193b70a",
    ),
    "v2": (
        "sha256:5eef8508062c04b5db5f9506f4482de303028b89d18e325f79f4fb45194b05c3",
        "17a6418c204ec2c8dc0654e5084a03c834259a77957ac078824a412041b9a2c2",
    ),
    "v3": (
        "sha256:2bc2ef18d828d6efe55b9d0a23ea514e70f895d676131311c2592962016b033d",
        "5973d8a12153abd89a84a755aa6506337f1d696de3fb986e79b557d13dbb72da",
    ),
    "v4": (
        "sha256:29a92d7fa3aa2ca55e3aae42b88f6a4af384594d54d51c38880f22c417b083bc",
        "a0d0176514236f5433ccbc9882281c7cb013c3caaecb58bf62f2e79e9e21770c",
    ),
}


#: `PRE_F2` was taken when the package declared `0.4.0a1`, and the canonical
#: bytes embed `foundation_version`. The pins are NOT edited: the current output
#: is normalised back to exactly that one field before it is compared.
_PINNED_FOUNDATION_VERSION = "0.4.0a1"


def _fingerprint(spec: ProductDeploymentSpec) -> tuple[str, str]:
    from dotmac_deployment_foundation.version import VERSION

    plan = build_plan(spec)
    steps = [
        (s.kind.value, s.description, s.command, s.timeout_seconds, s.retries, s.target)
        for s in plan.steps
    ]
    current = spec.to_canonical_document().canonical_bytes()
    field = f'"foundation_version":"{VERSION}"'.encode()
    assert current.count(field) == 1
    pinned = current.replace(
        field, f'"foundation_version":"{_PINNED_FOUNDATION_VERSION}"'.encode()
    )
    return (
        "sha256:" + hashlib.sha256(pinned).hexdigest(),
        hashlib.sha256(repr(steps).encode()).hexdigest(),
    )


@pytest.mark.parametrize("version", ["v1", "v2", "v3", "v4"])
def test_descriptors_without_capture_keep_digest_and_plan_steps(version: str) -> None:
    root = Path(__file__).resolve().parents[1] / "fixtures/foundation_live_instance"
    path = root / "goldens" / version / "descriptor.toml"
    spec = ProductDeploymentSpec.loads(path.read_text())
    assert all(d.capture is None for d in spec.backup_datasets)
    assert _fingerprint(spec) == PRE_F2[version]
    canonical = spec.to_canonical_document().canonical_bytes()
    assert b'"capture"' not in canonical


def test_cp_shaped_descriptor_keeps_digest_and_plan_steps() -> None:
    assert _fingerprint(topo._parse()) == PRE_F2["v3"]


def test_a_declared_capture_changes_the_digest_and_is_in_the_canonical_bytes() -> None:
    plain, declared = topo._parse(), parse()
    assert plain.to_canonical_document().sha256_digest() != (
        declared.to_canonical_document().sha256_digest()
    )
    assert b'"capture"' in declared.to_canonical_document().canonical_bytes()
    # The plan itself is unchanged: client capture is a different `backup`
    # implementation, not a different step.
    assert [(s.kind, s.description) for s in build_plan(plain).steps] == [
        (s.kind, s.description) for s in build_plan(declared).steps
    ]


# ── 2. parse refusals, one per stable code ──────────────────────────────────


def _code(block: str, **kw: object) -> str:
    with pytest.raises(SpecError) as caught:
        parse(block, **kw)
    return caught.value.code


def test_refusal_mode() -> None:
    bad = _CAPTURE_NONE.replace('mode = "client"', 'mode = "service"')
    assert _code(bad) == "backup.capture.mode"


def test_refusal_tag_only_image() -> None:
    bad = _CAPTURE_NONE.replace(PG_IMAGE, "registry.example.invalid/postgres:16")
    assert _code(bad) == "backup.capture.image"


def test_refusal_non_postgres_kind() -> None:
    bad = _CAPTURE_NONE.replace('kind = "postgres"', 'kind = "volume"')
    with pytest.raises(SpecError) as caught:
        parse(bad)
    assert caught.value.code in {"backup.capture.kind", ""}


def test_refusal_gpg_and_offsite() -> None:
    gpg = _CAPTURE_NONE.replace(
        "[backup.datasets.capture]", 'encryption = "gpg"\n[backup.datasets.capture]'
    )
    assert _code(gpg) == "backup.capture.encryption"
    offsite = _CAPTURE_NONE.replace(
        "[backup.datasets.capture]", 'offsite = "s3"\n[backup.datasets.capture]'
    )
    assert _code(offsite) == "backup.capture.encryption"


def test_refusal_recipients_missing_for_age_and_present_for_none() -> None:
    missing = _CAPTURE_AGE.replace(
        'recipients_material = "BACKUP_AGE_RECIPIENTS_FILE"\n', ""
    )
    assert _code(missing) == "backup.capture.recipients"
    present = _CAPTURE_NONE + 'recipients_material = "BACKUP_AGE_RECIPIENTS_FILE"\n'
    assert _code(present) == "backup.capture.recipients"


def test_refusal_topology_absent() -> None:
    v1 = (
        Path(__file__).resolve().parents[1]
        / "fixtures/foundation_live_instance/goldens/v1/descriptor.toml"
    ).read_text()
    assert "[[backup.datasets]]" in v1
    # Append a capture table to the first dataset of a topology-less descriptor.
    head, _, tail = v1.partition("[[backup.datasets]]")
    body, sep, rest = tail.partition("\n[[")
    text = (
        head
        + "[[backup.datasets]]"
        + body
        + f'\n[backup.datasets.capture]\nmode = "client"\nnetwork = "back"\n'
        f'image = "{PG_IMAGE}"\n' + sep + rest
    )
    with pytest.raises(SpecError) as caught:
        ProductDeploymentSpec.loads(text)
    assert caught.value.code == "backup.capture.topology"


def test_refusal_network_undeclared_or_not_internal() -> None:
    assert _code(_CAPTURE_NONE.replace('network = "back"', 'network = "nope"')) == (
        "backup.capture.network"
    )
    assert _code(_CAPTURE_NONE.replace('network = "back"', 'network = "front"')) == (
        "backup.capture.network"
    )


def test_refusal_backup_material_in_a_serving_role() -> None:
    text = descriptor(_CAPTURE_AGE).replace(
        'materials = ["DATABASE_URL", "PLATFORM_DATABASE_URL"]',
        'materials = ["DATABASE_URL", "PLATFORM_DATABASE_URL", '
        '"BACKUP_AGE_RECIPIENTS_FILE"]',
        1,
    )
    with pytest.raises(SpecError) as caught:
        ProductDeploymentSpec.loads(text)
    assert caught.value.code == "backup.capture.serving_material"
    text = descriptor(_CAPTURE_AGE).replace(
        'materials = ["DATABASE_URL", "PLATFORM_DATABASE_URL"]',
        'materials = ["DATABASE_URL", "PLATFORM_DATABASE_URL", "BACKUP_DATABASE_URL"]',
        1,
    )
    with pytest.raises(SpecError) as caught:
        ProductDeploymentSpec.loads(text)
    assert caught.value.code == "backup.capture.serving_material"


def test_refusal_external_executor() -> None:
    bad = _CAPTURE_NONE.replace(
        "[backup.datasets.capture]",
        'lineage = "opaque-token-1"\n[backup.datasets.external_executor]\n'
        'kind = "x"\nidentifier = "y"\nversion = "1"\nkey_id = "k"\n'
        "[backup.datasets.capture]",
    )
    with pytest.raises(SpecError):
        parse(bad)


# ── helpers for the effects tests ───────────────────────────────────────────


class Runner:
    def __init__(
        self, *, image_present: bool = True, network: str | None = "true"
    ) -> None:
        self.calls: list[list[str]] = []
        self.image_present = image_present
        #: `docker network inspect` result: None = absent, else the Internal flag.
        self.network = network

    def __call__(self, argv, *, timeout, env=None, capture=True):  # type: ignore[no-untyped-def]
        self.calls.append(list(argv))
        if argv[1:3] == ["image", "inspect"]:
            if self.image_present:
                return CommandResult(0, PG_IMAGE + "\n", "")
            return CommandResult(1, "", "no such image")
        if argv[1:3] == ["network", "inspect"]:
            if self.network is None:
                return CommandResult(1, "", "no such network")
            return CommandResult(0, self.network + "\n", "")
        return CommandResult(0, "", "")

    @property
    def removals(self) -> list[list[str]]:
        return [c for c in self.calls if c[1:3] == ["rm", "-f"]]


class FakePopen:
    def __init__(self, out: bytes, err: bytes = b"", rc: int = 0) -> None:
        self.stdout = io.BytesIO(out)
        self.stderr = io.BytesIO(err)
        self._rc = rc
        self.returncode: int | None = None
        self.killed = False

    def wait(self, timeout=None):  # type: ignore[no-untyped-def]
        self.returncode = self._rc
        return self._rc

    def kill(self) -> None:
        self.killed = True


def _fake_age(tmp_path: Path) -> str:
    """A stand-in `age -R <file>`: an age-shaped header, then stdin verbatim."""
    path = tmp_path / "bin" / "age"
    path.parent.mkdir()
    path.write_text(
        f"#!{sys.executable}\n"
        "import sys\n"
        "assert sys.argv[1] == '-R' and len(sys.argv) == 3, sys.argv\n"
        "n = sum(1 for l in open(sys.argv[2]) if l.startswith('age1'))\n"
        "out = sys.stdout.buffer\n"
        "out.write(b'age-encryption.org/v1\\n')\n"
        "for _ in range(n):\n"
        "    out.write(b'-> X25519 ZmFrZQ\\nZmFrZWJvZHk\\n')\n"
        "out.write(b'-> grease-x\\nZw\\n')\n"
        "out.write(b'--- bWFj\\n')\n"
        "out.write(sys.stdin.buffer.read())\n"
    )
    path.chmod(0o755)
    return str(path)


def _recipients_file(tmp_path: Path, *lines: str) -> Path:
    path = tmp_path / "recipients.txt"
    path.write_text("\n".join(lines or ("# offline recipient", RECIPIENT_A)) + "\n")
    path.chmod(0o644)
    return path


@pytest.fixture
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    """An effects object with the fake age and uid check pointed at this user."""
    monkeypatch.setattr(client, "AGE_BIN", _fake_age(tmp_path))
    monkeypatch.setattr(client, "RECIPIENTS_REQUIRED_UID", os.getuid())
    recipients = _recipients_file(tmp_path)
    deploy = tmp_path / "deploy"
    deploy.mkdir()
    (deploy / ".env").write_text(
        f"BACKUP_DATABASE_URL={DSN}\nBACKUP_AGE_RECIPIENTS_FILE={recipients}\n"
    )

    def make(
        block: str = _CAPTURE_AGE,
        *,
        dump: bytes = RAW_DUMP,
        err: bytes = b"",
        rc: int = 0,
        runner: Runner | None = None,
        clock=None,  # type: ignore[no-untyped-def]
        popen=None,  # type: ignore[no-untyped-def]
    ):
        spec = parse(block)
        calls: list[tuple[list[str], dict[str, str] | None]] = []

        def factory(argv, env):  # type: ignore[no-untyped-def]
            calls.append((list(argv), dict(env) if env is not None else None))
            if popen is not None:
                return popen(argv, env)
            return FakePopen(dump, err, rc)

        run = runner or Runner()
        kwargs = {"clock": clock} if clock else {}
        effects = ComposeHostEffects(
            spec,
            deploy,
            runner=run,
            popen_factory=factory,
            backup_dir=tmp_path / "backups",
            retained_compose_assets=topo._retained_asset(tmp_path),
            **kwargs,
        )
        return effects, run, calls

    make.recipients = recipients  # type: ignore[attr-defined]
    make.deploy = deploy  # type: ignore[attr-defined]
    return make


# ── 3. the argv: names only ─────────────────────────────────────────────────


def test_client_argv_is_exact_and_carries_names_only(host) -> None:  # type: ignore[no-untyped-def]
    effects, run, calls = host()
    result = effects.backup("primary", timeout_seconds=60)
    argv, env = calls[0]
    name = argv[argv.index("--name") + 1]
    assert name.startswith("foundation-backup-control-primary-")
    assert argv == [
        DOCKER, "run", "--rm", "--pull", "never", "--name", name,
        "--label", "dotmac.foundation.backup=control/primary",
        "--network", "control_back",
        "--read-only", "--tmpfs", "/tmp",  # noqa: S108
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--user", "65534:65534", "--pids-limit", "64", "--memory", "1g", "--cpus", "1",
        "-e", "PGHOST", "-e", "PGPORT", "-e", "PGDATABASE", "-e", "PGUSER",
        "-e", "PGPASSWORD", "-e", "PGSSLMODE", "-e", "PGAPPNAME",
        "--entrypoint", "pg_dump", PG_IMAGE, "--no-password",
    ]  # fmt: skip
    # The docker CLI's environment carries the parsed values, and not the DSN.
    assert env["PGHOST"] == PLANT_HOST and env["PGPORT"] == "5433"
    assert env["PGDATABASE"] == "appdb" and env["PGUSER"] == PLANT_USER
    assert env["PGPASSWORD"] == PLANT_PASSWORD and env["PGSSLMODE"] == "require"
    assert "BACKUP_DATABASE_URL" not in env
    assert "BACKUP_AGE_RECIPIENTS_FILE" not in env
    for token in (PLANT_PASSWORD, PLANT_USER, PLANT_HOST, DSN):
        assert not any(token in part for part in argv)
        assert not any(token in part for call in run.calls for part in call)
        assert token not in repr(result) and token not in repr(
            effects.resolved_materials()
        )
    refuse_identity_stripping(argv[argv.index(PG_IMAGE) + 1 :], where="test")
    with pytest.raises(SpecError):
        refuse_identity_stripping(("--no-owner",), where="test")
    assert not any(a.startswith("--no-") and a != "--no-password" for a in argv)


# ── 4. capture lifecycle: cleanup on every exit ─────────────────────────────


def test_success_produces_a_0600_file_in_a_0700_directory_and_removes_the_container(
    host,
) -> None:  # type: ignore[no-untyped-def]
    effects, run, _ = host()
    result = effects.backup("primary", timeout_seconds=60)
    path = Path(result.path)
    assert path.name.endswith(".sql.gz.age")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert len(run.removals) == 1
    assert hashlib.sha256(path.read_bytes()).hexdigest() == result.checksum
    assert not list(path.parent.glob("*.part"))


def test_plain_client_capture_is_a_gzip_without_age(host) -> None:  # type: ignore[no-untyped-def]
    effects, run, _ = host(_CAPTURE_NONE)
    result = effects.backup("primary", timeout_seconds=60)
    assert result.path.endswith(".sql.gz")
    assert gzip.decompress(Path(result.path).read_bytes()) == RAW_DUMP
    assert effects.verify_backup(result) is True


def test_nonzero_exit_fails_removes_the_container_and_leaks_nothing(host) -> None:  # type: ignore[no-untyped-def]
    err = (
        f'connection to server at "{PLANT_HOST}" failed: '
        f"password {PLANT_PASSWORD} user {PLANT_USER}"
    )
    effects, run, _ = host(_CAPTURE_NONE, err=err.encode(), rc=2)
    with pytest.raises(StepFailed) as caught:
        effects.backup("primary", timeout_seconds=60)
    text = str(caught.value) + repr(caught.value)
    for token in (PLANT_PASSWORD, PLANT_USER, PLANT_HOST):
        assert token not in text
    assert "exited 2" in text
    assert len(run.removals) == 1
    assert not list((effects._backup_dir).glob("*"))


def test_an_exception_while_starting_removes_the_container(host) -> None:  # type: ignore[no-untyped-def]
    def boom(argv, env):  # type: ignore[no-untyped-def]
        raise RuntimeError("docker is gone")

    effects, run, _ = host(_CAPTURE_NONE, popen=boom)
    with pytest.raises(RuntimeError):
        effects.backup("primary", timeout_seconds=60)
    assert len(run.removals) == 1
    assert not list(effects._backup_dir.glob("*"))


def test_a_timeout_kills_removes_the_container_and_leaves_no_file(host) -> None:  # type: ignore[no-untyped-def]
    ticks = iter([0.0, 0.0])

    def clock() -> float:
        return next(ticks, 10**9)

    procs: list[FakePopen] = []

    def popen(argv, env):  # type: ignore[no-untyped-def]
        procs.append(FakePopen(RAW_DUMP))
        return procs[-1]

    effects, run, _ = host(_CAPTURE_NONE, clock=clock, popen=popen)
    with pytest.raises(StepFailed, match="exceeded"):
        effects.backup("primary", timeout_seconds=5)
    assert procs[0].killed
    assert len(run.removals) == 1
    assert not list(effects._backup_dir.glob("*"))


def test_an_empty_dump_is_refused(host) -> None:  # type: ignore[no-untyped-def]
    effects, _, _ = host(dump=b"")
    with pytest.raises(StepFailed, match="empty"):
        effects.backup("primary", timeout_seconds=60)


# ── 5. age ──────────────────────────────────────────────────────────────────


def test_age_capture_hashes_the_ciphertext_and_verifies(host) -> None:  # type: ignore[no-untyped-def]
    effects, _, _ = host()
    result = effects.backup("primary", timeout_seconds=60)
    data = Path(result.path).read_bytes()
    assert data.startswith(b"age-encryption.org/v1\n")
    assert result.size_bytes == len(data)
    # The stand-in leaves the payload readable so the gzip layer can be proven.
    payload = data.split(b"--- bWFj\n", 1)[1]
    assert gzip.decompress(payload) == RAW_DUMP
    assert effects.verify_backup(result) is True


def test_truncated_or_altered_ciphertext_fails_verification(host, tmp_path) -> None:  # type: ignore[no-untyped-def]
    effects, _, _ = host()
    result = effects.backup("primary", timeout_seconds=60)
    path = Path(result.path)
    original = path.read_bytes()
    assert effects.verify_backup(result) is True
    path.write_bytes(original[:-10])
    assert effects.verify_backup(result) is False
    altered = bytearray(original)
    altered[-1] ^= 0xFF
    path.write_bytes(bytes(altered))
    assert effects.verify_backup(result) is False
    # Same size and hash recorded for a body whose header is not age.
    junk = b"not an age file\n" * 10
    path.write_bytes(junk)
    forged = BackupResult(
        result.dataset, str(path), len(junk), hashlib.sha256(junk).hexdigest(), "sha256"
    )
    assert effects.verify_backup(forged) is False


def test_header_stanza_count_must_match_the_recipients(host) -> None:  # type: ignore[no-untyped-def]
    effects, _, _ = host()
    result = effects.backup("primary", timeout_seconds=60)
    host.recipients.write_text(f"{RECIPIENT_A}\n{RECIPIENT_B}\n")  # type: ignore[attr-defined]
    assert effects.verify_backup(result) is False


def test_recipients_file_checks(tmp_path: Path) -> None:
    uid = os.getuid()
    good = _recipients_file(tmp_path, "# note", "", RECIPIENT_A, RECIPIENT_B)
    assert client.read_recipients(str(good), required_uid=uid) == (
        RECIPIENT_A,
        RECIPIENT_B,
    )
    with pytest.raises(PreconditionFailed, match="root-owned"):
        client.read_recipients(str(good), required_uid=uid + 1)
    with pytest.raises(PreconditionFailed, match="absolute"):
        client.read_recipients("recipients.txt", required_uid=uid)
    good.chmod(0o666)
    with pytest.raises(PreconditionFailed, match="writable"):
        client.read_recipients(str(good), required_uid=uid)
    good.chmod(0o644)
    link = tmp_path / "link.txt"
    link.symlink_to(good)
    with pytest.raises(PreconditionFailed, match="symlink"):
        client.read_recipients(str(link), required_uid=uid)
    with pytest.raises(PreconditionFailed, match="regular"):
        client.read_recipients(str(tmp_path), required_uid=uid)
    for body, why in (
        ([RECIPIENT_A, FAKE_SECRET_KEY], "secret key"),
        (["ssh-ed25519 AAAAC3Nza"], "neither"),
        (["# only a comment"], "no recipient"),
        ([RECIPIENT_A, RECIPIENT_A], "repeats"),
    ):
        bad = _recipients_file(tmp_path, *body)
        with pytest.raises(PreconditionFailed, match=why) as caught:
            client.read_recipients(str(bad), required_uid=uid)
        assert FAKE_SECRET_KEY not in str(caught.value)


# ── 6. admission preflight ──────────────────────────────────────────────────


def test_preflight_refuses_a_missing_image_before_any_dispatch(host) -> None:  # type: ignore[no-untyped-def]
    effects, run, calls = host(runner=Runner(image_present=False))
    with pytest.raises(PreconditionFailed, match="not present locally"):
        effects.preflight_backup("primary")
    assert calls == []


@pytest.mark.parametrize("network", [None, "false"])
def test_preflight_refuses_a_missing_or_non_internal_network(host, network) -> None:  # type: ignore[no-untyped-def]
    effects, run, calls = host(runner=Runner(network=network))
    with pytest.raises(PreconditionFailed) as caught:
        effects.preflight_backup("primary")
    assert caught.value.code == client.NETWORK_REFUSAL
    assert ["network", "inspect"] == run.calls[-1][1:3]
    assert run.calls[-1][-1] == "control_back"
    assert calls == []


def test_preflight_accepts_an_internal_network(host) -> None:  # type: ignore[no-untyped-def]
    effects, run, _ = host(runner=Runner(network="true"))
    effects.preflight_backup("primary")
    assert any(c[1:3] == ["network", "inspect"] for c in run.calls)


def test_preflight_refuses_a_malformed_dsn_without_echoing_it(host) -> None:  # type: ignore[no-untyped-def]
    effects, _, _ = host()
    bad = "mysql://secret-user:secret-pw-91@h.example.invalid/db"
    (host.deploy / ".env").write_text(  # type: ignore[attr-defined]
        f"BACKUP_DATABASE_URL={bad}\nBACKUP_AGE_RECIPIENTS_FILE={host.recipients}\n"  # type: ignore[attr-defined]
    )
    with pytest.raises(PreconditionFailed) as caught:
        effects.preflight_backup("primary")
    assert "secret-pw-91" not in str(caught.value) + repr(caught.value)
    assert "secret-user" not in str(caught.value)


def test_preflight_passes_and_inspects_the_pinned_image(host) -> None:  # type: ignore[no-untyped-def]
    effects, run, calls = host()
    effects.preflight_backup("primary")
    assert run.calls[0][:3] == [DOCKER, "image", "inspect"]
    assert run.calls[0][-1] == PG_IMAGE
    assert calls == []


def test_preflight_refuses_a_secret_key_in_the_recipients_file(host) -> None:  # type: ignore[no-untyped-def]
    effects, _, _ = host()
    host.recipients.write_text(f"{RECIPIENT_A}\n{FAKE_SECRET_KEY}\n")  # type: ignore[attr-defined]
    with pytest.raises(PreconditionFailed, match="secret key"):
        effects.preflight_backup("primary")


def test_age_is_resolved_lazily_and_only_for_age_plans(
    host, monkeypatch, tmp_path
) -> None:  # type: ignore[no-untyped-def]
    assert "age" not in DEFAULT_TOOLS
    monkeypatch.setattr(client, "AGE_BIN", str(tmp_path / "missing" / "age"))
    # Construction succeeds with no age on the host ...
    effects, _, _ = host(_CAPTURE_NONE)
    # ... a plain client plan never asks for it ...
    effects.preflight_backup("primary")
    # ... and an age plan refuses at preflight, not at construction.
    effects, _, _ = host(_CAPTURE_AGE)
    with pytest.raises(PreconditionFailed, match="age"):
        effects.preflight_backup("primary")


def test_service_mode_still_refuses_age_without_a_capture_table(tmp_path: Path) -> None:
    text = topo.DESCRIPTOR.replace(_BLOCK, _BLOCK + 'encryption = "age"\n', 1)
    spec = ProductDeploymentSpec.loads(text)
    effects = ComposeHostEffects(
        spec,
        tmp_path,
        runner=Runner(),
        retained_compose_assets=topo._retained_asset(tmp_path),
    )
    with pytest.raises(PreconditionFailed, match="encryption requirements"):
        effects.preflight_backup("primary")


# ── 7. the DSN ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "dsn",
    [
        "",
        "mysql://u:p@h/db",
        "postgresql://u:p@/db",
        "postgresql://u:p@%2Fvar%2Frun%2Fpg/db",
        "postgresql://:p@h/db",
        "postgresql://u@h/db",
        "postgresql://u:p@h/",
        "postgresql://u:p@h/db?host=/var/run",
        "postgresql://u:p@h/db?sslmode=bogus",
        "postgresql://u:p@h/a/b",
        "postgresql://u:p%00x@h/db",
    ],
)
def test_dsn_refusals_never_echo_the_value(dsn: str) -> None:
    with pytest.raises(PreconditionFailed) as caught:
        client.pg_env_from_dsn(dsn)
    for token in ("u:p", "var/run", "bogus"):
        assert token not in str(caught.value) or token == ""


def test_dsn_quoted_password_is_decoded_for_the_child_only() -> None:
    env = client.pg_env_from_dsn("postgresql://bk:p%40ss%2Fw@h.example.invalid/db")
    assert env["PGPASSWORD"] == "p@ss/w" and env["PGPORT"] == "5432"
    assert "PGSSLMODE" not in env
