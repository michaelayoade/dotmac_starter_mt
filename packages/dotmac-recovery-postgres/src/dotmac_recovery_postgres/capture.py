"""Attended, read-only, snapshot-consistent capture of a recovery bundle.

Runs as root on the host and reaches the database ONLY through `docker exec`
into the one configured serving container, as the superuser over the container's
local socket. Everything it runs there is read-only: the catalogue session is a
`REPEATABLE READ READ ONLY` transaction with `default_transaction_read_only`
forced on, `pg_dump` and `pg_dumpall` write nothing, and every other action is
on the host's own bundle root.

Order (the design's section 2.2 (a)):

1. open the snapshot transaction and export its snapshot;
2. read the catalogue inside it;
3. `pg_dump -Fc --snapshot=<id>` (no identity-stripping flag);
4. `pg_dumpall --globals-only --no-role-passwords`, filtered to the closure;
5. digest each component's PLAINTEXT, build the Foundation manifest;
6. age-encrypt every component into a staging directory;
7. write the custody record; rename the staging directory into place.

`apply=False` (the default) performs the read-only preflight and stops: it
creates nothing.
"""

from __future__ import annotations

import dataclasses
import hashlib
import os
import re
import shutil
import subprocess  # nosec B404 -- argv lists, shell=False
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Final

from dotmac_deployment_foundation.recovery import (
    REQUIRED_COMPONENTS,
    REQUIRED_ROLE_CAPTURE_ARG,
    BundleComponent,
    build_manifest,
    refuse_identity_stripping,
)

from . import errors
from .age import Age
from .bundle import CUSTODY_SCHEMA, component_path, directory_name, write_custody
from .catalog import (
    SUMMARY_NOTE,
    RawCatalog,
    derive_closure_names,
    evidence_to_components,
    read_catalog,
    shape_evidence,
)
from .config import RecoveryConfig, read_single_recipient, require_private_directory
from .globals_filter import filter_globals
from .runtime import ContainerExec, PsqlSession, pump, scrub_stderr

__all__ = ["CaptureResult", "capture", "check_quiescent", "psql_argv"]

_SNAPSHOT: Final = re.compile(r"^[0-9A-F]{8}-[0-9A-F]{8}-[0-9]+$")
_IMAGE_ID: Final = re.compile(r"^sha256:[0-9a-f]{64}$")
#: Forced on every session this package opens against a serving database.
READ_ONLY_ENV: Final = {"PGOPTIONS": "-c default_transaction_read_only=on"}


def psql_argv(config: RecoveryConfig, database: str) -> list[str]:
    return [
        "psql",
        "-X",
        "-q",
        "-t",
        "-A",
        "-v",
        "ON_ERROR_STOP=1",
        "-U",
        config.superuser,
        "-d",
        database,
    ]


@dataclasses.dataclass(frozen=True, slots=True)
class CaptureResult:
    applied: bool
    manifest_digest: str
    bundle_directory: str
    postgres_major: int
    database_bytes: int
    free_bytes: int
    role_closure: tuple[str, ...]
    excluded_superusers: tuple[str, ...]
    migration_heads: tuple[str, ...]
    ciphertext_sha256: dict[str, str]


def check_quiescent(config: RecoveryConfig) -> None:
    """Refuse while a dispatch is in flight or a lock is held (the G-8 reads).

    The paths are typed configuration. A present marker or a non-empty queue
    directory refuses. The lease-free read is the operator's own G-8 read; this
    checks only what the filesystem can say.
    """
    for marker in config.must_be_absent:
        if marker.exists():
            raise errors.refuse(
                errors.NOT_QUIESCENT,
                f"a configured in-flight marker exists: {marker.name}",
            )
    for directory in config.must_be_empty_dirs:
        if directory.is_dir() and any(directory.iterdir()):
            raise errors.refuse(
                errors.NOT_QUIESCENT,
                f"a configured queue directory is not empty: {directory.name}",
            )


def default_image_id(docker_binary: str, container: str) -> str:
    """The serving DB container's image ID, by `docker inspect` (read-only)."""
    resolved = shutil.which(docker_binary)
    if resolved is None:
        raise errors.refuse(errors.TOOL_MISSING, f"{docker_binary!r} is not installed")
    done = subprocess.run(  # noqa: S603  # nosec B603 -- argv list, shell=False
        [resolved, "inspect", "--format", "{{.Image}}", container],
        capture_output=True,
        check=False,
    )
    value = done.stdout.decode("utf-8", errors="replace").strip()
    if done.returncode != 0 or not _IMAGE_ID.fullmatch(value):
        raise errors.refuse(
            errors.CAPTURE_FAILED, "cannot read the serving container's image id"
        )
    return value


def _tool_version(exec_: ContainerExec, container: str, tool: str) -> str:
    process = exec_.popen(
        container, [tool, "--version"], env=READ_ONLY_ENV, stdin=subprocess.DEVNULL
    )
    out, _ = process.communicate()
    return out.decode("utf-8", errors="replace").strip()[:80]


def _read_text(process: subprocess.Popen[bytes]) -> tuple[int, str, str]:
    out, err = process.communicate()
    return (
        process.returncode,
        out.decode("utf-8", errors="replace"),
        err.decode("utf-8", errors="replace"),
    )


def capture(
    config: RecoveryConfig,
    *,
    exec_: ContainerExec,
    age: Age,
    product: str,
    environment: str,
    source_revision: str,
    product_image: str,
    apply: bool = False,
    trusted_uid: int = 0,
    image_id: Callable[[str], str] | None = None,
    clock: Callable[[], float] = time.time,
    disk_free: Callable[[Path], int] | None = None,
    log: Callable[[str], None] = lambda message: None,
) -> CaptureResult:
    """Capture one bundle (or, with `apply=False`, preflight and stop)."""
    require_private_directory(
        config.bundle_root, trusted_uid=trusted_uid, what="bundle root"
    )
    if config.recipient_file is None or not config.recipient_file.is_file():
        raise errors.refuse(
            errors.CONFIG_INVALID,
            "capture needs recipient_file (an age recipients file)",
        )
    recipient = read_single_recipient(config.recipient_file, trusted_uid=trusted_uid)
    if apply and not (config.must_be_absent or config.must_be_empty_dirs):
        raise errors.refuse(
            errors.NOT_QUIESCENT,
            "no quiescence paths are configured (must_be_absent / "
            "must_be_empty_dirs), so nothing could notice an in-flight dispatch",
        )
    check_quiescent(config)
    log(
        f"quiescence checks: {len(config.must_be_absent)} marker(s), "
        f"{len(config.must_be_empty_dirs)} queue dir(s)"
    )
    get_image = image_id or (lambda c: default_image_id(config.docker_binary, c))
    db_image = get_image(config.serving_container)
    free = (disk_free or (lambda p: shutil.disk_usage(p).free))(config.bundle_root)

    session = PsqlSession(
        exec_.popen(
            config.serving_container,
            psql_argv(config, config.database),
            env=READ_ONLY_ENV,
        )
    )
    staging: Path | None = None
    try:
        session.query("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;")
        snapshot = session.query("SELECT pg_export_snapshot();").strip()
        if not _SNAPSHOT.fullmatch(snapshot):
            raise errors.refuse(errors.CAPTURE_FAILED, "unexpected snapshot identifier")
        lock_ms = config.capture_lock_wait_timeout_seconds * 1000
        session.query(f"SET lock_timeout = {lock_ms};")

        closure_box: dict[str, Any] = {}

        def effective_roles(facts: dict[str, Any]) -> frozenset[str]:
            names, supers = derive_closure_names(facts)
            closure_box["closure"] = names
            closure_box["supers"] = supers
            return names

        raw: RawCatalog = read_catalog(
            session.query,
            version_tables=config.migration_version_tables,
            roles_for_effective=effective_roles,
        )
        shaped = shape_evidence(
            raw.facts, raw.effective, closure=closure_box["closure"]
        )
        evidence = shaped.evidence
        database_bytes = int(raw.facts["database_bytes"])
        server_version = int(raw.facts["server_version_num"])
        major = server_version // 10000
        if database_bytes * config.capture_disk_factor > free:
            raise errors.refuse(
                errors.DISK_INSUFFICIENT,
                f"free space {free} B is below {config.capture_disk_factor}x the "
                f"database size ({database_bytes} B)",
            )
        log(
            f"preflight ok: closure={len(shaped.closure)} roles, "
            f"heads={list(evidence.migration_heads)}"
        )
        if not apply:
            return CaptureResult(
                applied=False,
                manifest_digest="",
                bundle_directory="",
                postgres_major=major,
                database_bytes=database_bytes,
                free_bytes=free,
                role_closure=tuple(sorted(shaped.closure)),
                excluded_superusers=shaped.excluded_superusers,
                migration_heads=evidence.migration_heads,
                ciphertext_sha256={},
            )

        staging = config.bundle_root / f".capture-{os.urandom(8).hex()}"
        staging.mkdir(mode=0o700)
        (staging / "components").mkdir(mode=0o700)
        digests: dict[str, str] = {}
        ciphertext: dict[str, dict[str, Any]] = {}

        # 3. the dump, as a stream: pg_dump -> hash -> age -> file.
        dump_argv = [
            "pg_dump",
            "-Fc",
            f"--snapshot={snapshot}",
            f"--lock-wait-timeout={lock_ms}",
            "-U",
            config.superuser,
            "-d",
            config.database,
        ]
        refuse_identity_stripping(dump_argv, where="capture pg_dump")
        dump_path = component_path(staging, BundleComponent.DATABASE_DUMP)
        fd = os.open(dump_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as handle:
            producer = exec_.popen(
                config.serving_container,
                dump_argv,
                env=READ_ONLY_ENV,
                stdin=subprocess.DEVNULL,
            )
            consumer = age.encrypt_process(config.recipient_file, handle)
            result = pump(producer, consumer)
        if result.producer_status != 0 or result.consumer_status != 0:
            raise errors.refuse(
                errors.CAPTURE_FAILED,
                "pg_dump or age failed: " + scrub_stderr(result.stderr),
            )
        digests[BundleComponent.DATABASE_DUMP.value] = f"sha256:{result.sha256}"

        # 4. the globals, filtered to the closure.
        globals_argv = [
            "pg_dumpall",
            "--globals-only",
            REQUIRED_ROLE_CAPTURE_ARG,
            "-U",
            config.superuser,
        ]
        if REQUIRED_ROLE_CAPTURE_ARG not in globals_argv:  # pragma: no cover
            raise errors.refuse(errors.IDENTITY_STRIPPED, "role capture lost its flag")
        refuse_identity_stripping(globals_argv, where="capture pg_dumpall")
        status, out, err = _read_text(
            exec_.popen(
                config.serving_container,
                globals_argv,
                env=READ_ONLY_ENV,
                stdin=subprocess.DEVNULL,
            )
        )
        if status != 0:
            raise errors.refuse(
                errors.CAPTURE_FAILED, "pg_dumpall failed: " + scrub_stderr(err)
            )
        filtered = filter_globals(out, closure=shaped.closure, database=config.database)
        pg_dump_version = _tool_version(exec_, config.serving_container, "pg_dump")
        pg_dumpall_version = _tool_version(
            exec_, config.serving_container, "pg_dumpall"
        )
        session.query("ROLLBACK;")

        # 5. plaintext digests of the small components, then the manifest.
        plaintexts: dict[BundleComponent, bytes] = evidence_to_components(evidence)
        plaintexts[BundleComponent.ROLE_CLOSURE] = filtered.sql
        for component, data in plaintexts.items():
            digests[component.value] = f"sha256:{hashlib.sha256(data).hexdigest()}"
        manifest = build_manifest(
            product=product,
            environment=environment,
            postgres_major=major,
            source_revision=source_revision,
            captured_at_epoch=int(clock()),
            evidence=evidence,
            component_digests=digests,
        )

        # 6. encrypt the remaining components.
        for component, data in plaintexts.items():
            age.encrypt_bytes(
                data, config.recipient_file, component_path(staging, component)
            )
        for component in REQUIRED_COMPONENTS:
            path = component_path(staging, component)
            ciphertext[component.value] = {
                "file": f"components/{path.name}",
                "sha256": _sha256_file(path),
                "bytes": path.stat().st_size,
            }

        # 7. manifest, custody, atomic placement.
        manifest_path = staging / "manifest.json"
        fd = os.open(manifest_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(manifest.canonical_bytes() + b"\n")
        custody: dict[str, Any] = {
            "schema": CUSTODY_SCHEMA,
            "class": "recovery_bundle",
            "bundle_schema": "PostgresRecoveryBundle.v1",
            "manifest_digest": manifest.sha256_digest(),
            "product": product,
            "source_database": config.database,
            "captured_at_epoch": int(clock()),
            "postgres_major": major,
            "server_version_num": server_version,
            "db_image_id": db_image,
            "product_image": product_image,
            "tools": {
                "pg_dump": pg_dump_version,
                "pg_dumpall": pg_dumpall_version,
                "age": age.version(),
                "dump_format": "custom (pg_dump -Fc)",
                "globals_format": "SQL (pg_dumpall --globals-only --no-role-passwords)",
                "catalog_format": "JSON",
            },
            "recipient_file_sha256": _sha256_file(config.recipient_file),
            "recipient": recipient,
            "excluded_superusers": list(shaped.excluded_superusers),
            "dropped_global_statements": filtered.dropped_statements,
            "ciphertext": ciphertext,
            "notes": SUMMARY_NOTE,
        }
        write_custody(staging, custody)
        final = config.bundle_root / directory_name(manifest)
        if final.exists():
            raise errors.refuse(errors.BUNDLE_EXISTS, "a bundle for this digest exists")
        staging.rename(final)
        staging = None
        log("bundle written")
        return CaptureResult(
            applied=True,
            manifest_digest=manifest.sha256_digest(),
            bundle_directory=str(final),
            postgres_major=major,
            database_bytes=database_bytes,
            free_bytes=free,
            role_closure=tuple(sorted(shaped.closure)),
            excluded_superusers=shaped.excluded_superusers,
            migration_heads=evidence.migration_heads,
            ciphertext_sha256={k: v["sha256"] for k, v in ciphertext.items()},
        )
    finally:
        try:
            session.query("ROLLBACK;")
        except Exception:  # noqa: S110  # nosec B110 -- best effort; the session is closing
            pass
        session.close()
        if staging is not None:
            shutil.rmtree(staging, ignore_errors=True)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()
