"""S2: capture, the bundle, custody. Everything here runs without a database.

The serving container is a fake that logs what it was asked, so these tests
assert the package's REQUESTS (one read-only snapshot transaction, one snapshot
shared by the catalogue and the dump, no identity-stripping flag) and its
refusals. The real-database behaviour is `test_rpg_docker_rehearsal.py`.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest
from dotmac_deployment_foundation.errors import SecretValueError
from dotmac_deployment_foundation.recovery import (
    IDENTITY_STRIPPING_ARGS,
    REQUIRED_COMPONENTS,
    REQUIRED_ROLE_CAPTURE_ARG,
    BundleComponent,
    build_manifest,
    load_manifest,
)
from dotmac_deployment_foundation.secrets_guard import require_no_secrets
from dotmac_recovery_postgres import errors
from dotmac_recovery_postgres.bundle import (
    component_path,
    load_custody,
    locate_bundle,
    verify_bundle,
)
from dotmac_recovery_postgres.runtime import scrub_stderr
from rpg_support import catalog_fixture


def test_capture_asks_for_one_read_only_snapshot_shared_by_catalogue_and_dump(env):
    result = env.capture()
    log = env.exec.log()
    psql = [e for e in log if e["tool"] == "psql" and "statement" in e]
    statements = [e["statement"] for e in psql]
    # The FIRST thing the session does is open a read-only repeatable-read txn.
    assert statements[0] == "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;"
    assert statements[1].startswith("SELECT pg_export_snapshot")
    # ONE session read the catalogue after exporting the snapshot...
    assert len({e["pid"] for e in psql}) == 1
    kinds = [e["kind"] for e in psql]
    assert kinds[:2] == ["other", "snapshot"]
    assert "facts" in kinds[2:] and "effective" in kinds[2:]
    # ...and pg_dump imported exactly that snapshot.
    dump = next(e for e in log if e["tool"] == "pg_dump")
    assert f"--snapshot={catalog_fixture.SNAPSHOT}" in dump["argv"]
    # The session was still open (no ROLLBACK) when pg_dump ran.
    order = [e.get("statement", e["tool"]) for e in log]
    dump_at = order.index("pg_dump")
    assert not any(s == "ROLLBACK;" for s in order[:dump_at])
    assert result.applied


def test_every_session_forces_default_transaction_read_only(env):
    env.capture()
    psql_calls = [c for c in env.exec.calls if c[1][0] == "psql"]
    dumps = [c for c in env.exec.calls if c[1][0] in ("pg_dump", "pg_dumpall")]
    assert psql_calls and dumps
    for _, _, environment in psql_calls + dumps:
        assert environment["PGOPTIONS"] == "-c default_transaction_read_only=on"


def test_argv_never_carries_identity_stripping_and_globals_always_strip_passwords(
    env,
):
    env.capture()
    for entry in env.exec.log():
        argv = set(entry.get("argv", ()))
        assert not argv & IDENTITY_STRIPPING_ARGS
    globals_call = next(e for e in env.exec.log() if e["tool"] == "pg_dumpall")
    assert REQUIRED_ROLE_CAPTURE_ARG in globals_call["argv"]
    assert "--globals-only" in globals_call["argv"]
    dump = next(e for e in env.exec.log() if e["tool"] == "pg_dump")
    assert "-Fc" in dump["argv"]


def test_globals_are_filtered_to_the_closure_and_superusers_are_reported(env):
    result = env.capture()
    assert result.role_closure == ("app_admin", "app_group", "app_user")
    assert result.excluded_superusers == ("postgres",)
    manifest = load_manifest(
        (Path(result.bundle_directory) / "manifest.json").read_bytes()
    )
    location = locate_bundle(env.root, manifest)
    documents = verify_bundle(env.age, env.identity, location)
    globals_sql = documents[BundleComponent.ROLE_CLOSURE].decode()
    created = set(re.findall(r"^CREATE ROLE (\w+);", globals_sql, re.MULTILINE))
    assert created == {"app_admin", "app_group", "app_user"}
    for dropped in ("other_product_role", "unrelated", "postgres", "otherdb"):
        assert dropped not in globals_sql
    assert "GRANTED BY" not in globals_sql
    assert "PASSWORD" not in globals_sql.upper()
    custody = load_custody(Path(result.bundle_directory))
    assert custody.content["excluded_superusers"] == ["postgres"]


def test_manifest_and_custody_carry_no_secret_and_no_row_data(env):
    result = env.capture()
    directory = Path(result.bundle_directory)
    manifest = json.loads((directory / "manifest.json").read_text())
    custody = json.loads((directory / "custody.json").read_text())
    require_no_secrets(manifest, source="manifest")
    require_no_secrets(custody, source="custody")
    text = (directory / "manifest.json").read_text() + (
        directory / "custody.json"
    ).read_text()
    assert "alpha-secret-row" not in text
    # The shapes the custody record promises.
    assert custody["class"] == "recovery_bundle"
    assert custody["bundle_schema"] == "PostgresRecoveryBundle.v1"
    assert custody["db_image_id"] == "sha256:" + "a" * 64
    assert set(custody["ciphertext"]) == {c.value for c in REQUIRED_COMPONENTS}
    assert manifest["role_closure"] == ["app_admin", "app_group", "app_user"]


def test_a_secret_in_the_custody_record_is_refused(env, tmp_path):
    from dotmac_recovery_postgres.bundle import write_custody

    with pytest.raises(SecretValueError):
        write_custody(tmp_path, {"note": "password=hunter2hunter2"})


def test_files_and_directory_are_private(env):
    result = env.capture()
    directory = Path(result.bundle_directory)
    assert directory.stat().st_mode & 0o077 == 0
    for path in directory.rglob("*"):
        assert path.stat().st_mode & 0o077 == 0, path


def test_the_plaintext_never_lands_on_disk(env):
    result = env.capture()
    for path in Path(result.bundle_directory).rglob("*"):
        if path.is_file():
            assert b"FAKE-PGDUMP-ARCHIVE" not in path.read_bytes()
            assert b"alpha-secret-row" not in path.read_bytes()
    # And the staging directory is gone.
    assert not list(env.root.glob(".capture-*"))


def test_dry_run_is_the_default_and_writes_nothing(env):
    result = env.capture(apply=False)
    assert not result.applied
    assert result.migration_heads == ("head_a",)
    assert not any(env.root.iterdir())
    assert not [e for e in env.exec.log() if e["tool"] == "pg_dump"]
    # It still closed its transaction.
    statements = [e["statement"] for e in env.exec.log() if "statement" in e]
    assert statements[-1] == "ROLLBACK;"


def test_a_mutated_ciphertext_byte_is_refused(env):
    result = env.capture()
    directory = Path(result.bundle_directory)
    manifest = load_manifest((directory / "manifest.json").read_bytes())
    target = component_path(directory, BundleComponent.DATABASE_DUMP)
    blob = bytearray(target.read_bytes())
    blob[len(blob) // 2] ^= 0xFF
    target.write_bytes(bytes(blob))
    with pytest.raises(errors.RecoveryRefused) as raised:
        locate_bundle(env.root, manifest)
    assert raised.value.code == errors.BUNDLE_TAMPERED


def test_a_missing_component_is_refused(env):
    result = env.capture()
    directory = Path(result.bundle_directory)
    manifest = load_manifest((directory / "manifest.json").read_bytes())
    component_path(directory, BundleComponent.ROW_SECURITY).unlink()
    with pytest.raises(errors.RecoveryRefused) as raised:
        locate_bundle(env.root, manifest)
    assert raised.value.code == errors.BUNDLE_TAMPERED


def test_a_swapped_but_validly_encrypted_component_fails_the_plaintext_digest(env):
    """Re-encrypting different plaintext passes the ciphertext digest only if
    custody is edited too; the manifest's plaintext digest still refuses it."""
    result = env.capture()
    directory = Path(result.bundle_directory)
    manifest = load_manifest((directory / "manifest.json").read_bytes())
    path = component_path(directory, BundleComponent.EXTENSIONS)
    path.unlink()
    env.age.encrypt_bytes(b'{"extensions":[]}', env.recipient, path)
    import hashlib

    custody = json.loads((directory / "custody.json").read_text())
    custody["ciphertext"]["extensions"]["sha256"] = hashlib.sha256(
        path.read_bytes()
    ).hexdigest()
    (directory / "custody.json").write_text(json.dumps(custody))
    location = locate_bundle(env.root, manifest)  # ciphertext now agrees with custody
    with pytest.raises(errors.RecoveryRefused) as raised:
        verify_bundle(env.age, env.identity, location)
    assert raised.value.code == errors.BUNDLE_TAMPERED


def test_a_manifest_that_is_not_the_stored_one_is_refused(env):
    result = env.capture()
    directory = Path(result.bundle_directory)
    stored = json.loads((directory / "manifest.json").read_text())
    stored["source_revision"] = "f" * 40  # same directory name is impossible...
    forged = load_manifest(json.dumps(stored))
    with pytest.raises(errors.RecoveryRefused) as raised:
        locate_bundle(env.root, forged)
    assert raised.value.code == errors.BUNDLE_ABSENT  # its digest names no directory
    # ...so the only way to reach the directory is the real digest, and then a
    # hand-edited stored manifest no longer equals the one presented.
    real = load_manifest((directory / "manifest.json").read_bytes())
    (directory / "manifest.json").write_text(json.dumps(stored))
    with pytest.raises(errors.RecoveryRefused) as raised:
        locate_bundle(env.root, real)
    assert raised.value.code == errors.BUNDLE_MANIFEST_MISMATCH


def test_foundation_refuses_a_bundle_missing_a_component():
    evidence = catalog_fixture  # only to keep the import honest
    assert evidence
    from dotmac_deployment_foundation.errors import SpecError
    from dotmac_deployment_foundation.recovery import CatalogEvidence

    with pytest.raises(SpecError, match="missing"):
        build_manifest(
            product="p",
            environment="e",
            postgres_major=16,
            source_revision="0" * 40,
            captured_at_epoch=1,
            evidence=CatalogEvidence(),
            component_digests={},
        )


def test_a_dump_failure_leaves_no_bundle_and_no_staging(env, monkeypatch):
    monkeypatch.setenv("FAKE_DUMP_STATUS", "3")
    with pytest.raises(errors.RecoveryRefused) as raised:
        env.capture()
    assert raised.value.code == errors.CAPTURE_FAILED
    assert not any(env.root.iterdir())


def test_a_marker_in_flight_refuses_before_any_query(env, tmp_path):
    marker = tmp_path / "inflight.json"
    marker.write_text("{}")
    import dataclasses

    env.config = dataclasses.replace(env.config, must_be_absent=(marker,))
    with pytest.raises(errors.RecoveryRefused) as raised:
        env.capture()
    assert raised.value.code == errors.NOT_QUIESCENT
    assert env.exec.calls == []


def test_a_non_empty_queue_directory_refuses(env, tmp_path):
    queue = tmp_path / "outbox"
    queue.mkdir()
    (queue / "item").write_text("x")
    import dataclasses

    env.config = dataclasses.replace(env.config, must_be_empty_dirs=(queue,))
    with pytest.raises(errors.RecoveryRefused) as raised:
        env.capture()
    assert raised.value.code == errors.NOT_QUIESCENT


def test_free_disk_below_three_times_the_database_refuses(env):
    with pytest.raises(errors.RecoveryRefused) as raised:
        env.capture(disk_free=lambda root: 3 * 1024 - 1)
    assert raised.value.code == errors.DISK_INSUFFICIENT
    assert not [e for e in env.exec.log() if e["tool"] == "pg_dump"]


def test_a_superuser_that_owns_something_refuses_the_capture(tmp_path, age_pair):
    from conftest import Env

    doc = catalog_fixture.facts(extra_owner="postgres")
    env = Env(tmp_path, age_pair, facts_doc=doc)
    with pytest.raises(errors.RecoveryRefused) as raised:
        env.capture()
    assert raised.value.code == errors.SUPERUSER_REFERENCED


def test_a_bundle_root_open_to_others_is_refused(env):
    os.chmod(env.root, 0o755)  # noqa: S103 - the unsafe mode IS the test
    with pytest.raises(errors.RecoveryRefused) as raised:
        env.capture()
    assert raised.value.code == errors.BUNDLE_ROOT_UNSAFE


def test_stderr_is_scrubbed_of_copy_context_and_values():
    raw = (
        'pg_restore: error: COPY failed for table "users": ERROR:  invalid input '
        'syntax for type integer: "4111-1111-1111-1111"\n'
        'CONTEXT:  COPY users, line 17, column id: "4111-1111-1111-1111"\n'
        "DETAIL:  Key (email)=(someone@example.invalid) already exists.\n"
        "Command was: COPY public.users (id, email) FROM stdin;\n"
        "psql: error: connection failed (SQLSTATE 08006)\n"
    )
    scrubbed = scrub_stderr(raw)
    assert "4111" not in scrubbed
    assert "someone@example" not in scrubbed
    assert "CONTEXT" not in scrubbed and "Command was" not in scrubbed
    assert "SQLSTATE 08006" in scrubbed
    assert "ERROR" in scrubbed or "error" in scrubbed


# ── review fixes (#1203): F3, F5, F9 ─────────────────────────────────────────


def test_dump_and_session_carry_a_lock_wait_timeout(env):
    env.capture()
    dump = next(e for e in env.exec.log() if e["tool"] == "pg_dump")
    assert "--lock-wait-timeout=60000" in dump["argv"]
    statements = [e["statement"] for e in env.exec.log() if "statement" in e]
    assert "SET lock_timeout = 60000;" in statements


def test_the_lock_wait_timeout_is_typed_config(env):
    import dataclasses

    env.config = dataclasses.replace(env.config, capture_lock_wait_timeout_seconds=5)
    env.capture()
    dump = next(e for e in env.exec.log() if e["tool"] == "pg_dump")
    assert "--lock-wait-timeout=5000" in dump["argv"]
    with pytest.raises(errors.RecoveryRefused):
        dataclasses.replace(env.config, capture_lock_wait_timeout_seconds=0)


def test_the_custody_record_names_the_single_public_recipient(env):
    result = env.capture()
    custody = json.loads((Path(result.bundle_directory) / "custody.json").read_text())
    recipient = env.recipients.read_text().strip()
    assert custody["recipient"] == recipient and recipient.startswith("age1")


def test_a_recipients_file_with_two_recipients_is_refused(env):
    second = "age1" + "q" * 58
    env.recipients.write_text(env.recipients.read_text() + second + "\n")
    with pytest.raises(errors.RecoveryRefused) as raised:
        env.capture()
    assert raised.value.code == errors.CONFIG_INVALID
    assert env.exec.calls == []


def test_a_recipients_file_writable_by_others_or_foreign_is_refused(env):
    os.chmod(env.recipients, 0o666)  # noqa: S103 - the unsafe mode IS the test
    with pytest.raises(errors.RecoveryRefused) as raised:
        env.capture()
    assert raised.value.code == errors.CONFIG_UNTRUSTED
    os.chmod(env.recipients, 0o644)
    with pytest.raises(errors.RecoveryRefused) as raised:
        env.capture(trusted_uid=os.getuid() + 1)
    assert raised.value.code in (errors.CONFIG_UNTRUSTED, errors.BUNDLE_ROOT_UNSAFE)


def test_capture_apply_refuses_when_no_quiescence_path_is_configured(env):
    import dataclasses

    env.config = dataclasses.replace(env.config, must_be_empty_dirs=())
    with pytest.raises(errors.RecoveryRefused) as raised:
        env.capture()
    assert raised.value.code == errors.NOT_QUIESCENT
    assert env.exec.calls == []
    env.capture(apply=False)  # a dry run still reports, naming the count


def test_age_receives_the_checked_recipient_by_value_never_a_path(env, monkeypatch):
    seen = []
    original = type(env.age).encrypt_process

    def spy(self, recipient, out):
        seen.append(recipient)
        return original(self, recipient, out)

    monkeypatch.setattr(type(env.age), "encrypt_process", spy)
    env.capture()
    assert seen and set(seen) == {env.recipient}
    assert not any("/" in r for r in seen)


def test_an_identity_in_a_directory_open_to_others_is_refused(env, tmp_path):
    shared = tmp_path / "shared"
    shared.mkdir()
    moved = shared / "identity.txt"
    moved.write_bytes(env.identity.read_bytes())
    moved.chmod(0o600)
    os.chmod(shared, 0o777)  # noqa: S103 - the unsafe mode IS the test
    import dataclasses

    from dotmac_recovery_postgres.verify_restored import verify_restored

    env.capture()
    manifest = load_manifest((next(env.root.iterdir()) / "manifest.json").read_bytes())
    config = dataclasses.replace(env.config, identity_file=moved)
    with pytest.raises(errors.RecoveryRefused) as raised:
        verify_restored(
            config,
            manifest,
            database="x",
            exec_=env.exec,
            age=env.age,
            trusted_uid=os.getuid(),
        )
    assert raised.value.code == errors.BUNDLE_ROOT_UNSAFE
