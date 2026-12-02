"""`RecoveryEffects` over the docker CLI: a disposable PostgreSQL target.

What this can do, and what it cannot
------------------------------------

It creates, fills, observes and destroys objects of ONE rehearsal run. The
`RecoveryEffects` protocol has no method that names a deployment, and the docker
guard refuses any argv whose object lacks this run's label and name prefix or is
on the serving deny-list (`docker_guard`).

Isolation of the target
-----------------------

* the image is the exact image ID the serving database ran at capture, found
  locally; there is no pull, and absence refuses;
* `--network none`, no published port, CPU/memory/pids limits, a labelled volume;
* host connections use scram: `POSTGRES_INITDB_ARGS` sets `--auth-host=scram-sha-256`
  so `127.0.0.1` is never `trust` (initdb's default would leave it trusted ahead
  of the appended `POSTGRES_HOST_AUTH_METHOD` line - the CP 2026-08-30 lesson);
* the bootstrap password is a random value in a 0600 env-file under the run
  directory, deleted as soon as the container has started.

The application container joins the TARGET's network namespace
(`--network container:<target>`), so it reaches the database on loopback and has
no other interface at all: no egress, no DNS, no second network to administer.

Streams
-------

Roles and objects are restored by piping `age -d` into `docker exec -i`; the
plaintext is hashed in flight and never lands on disk.
"""

from __future__ import annotations

import dataclasses
import os
import re
import secrets
import subprocess  # nosec B404 -- argv lists, shell=False
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import IO, Any, Final

from dotmac_deployment_foundation.recovery import (
    BundleComponent,
    CatalogEvidence,
    RecoveryBundleManifestV1,
    RestoreAttempt,
)
from dotmac_deployment_foundation.recovery_execution import RestoreTarget

from . import errors
from .age import Age
from .bundle import BundleLocation, component_path
from .capture import READ_ONLY_ENV
from .catalog import read_catalog, shape_evidence
from .config import RecoveryConfig, require_private_directory
from .docker_guard import DockerGuard
from .runtime import PsqlSession, pump, scrub_stderr

__all__ = ["DockerRecoveryEffects", "GuardedExec"]

_MISSING_ROLE: Final = re.compile(r'role "[^"]*" does not exist')
_INIT_DONE: Final = "PostgreSQL init process complete; ready for start up."
_DB_CAPS: Final = ("CHOWN", "SETUID", "SETGID", "FOWNER", "DAC_OVERRIDE")
_TARGET_SUPERUSER: Final = "postgres"


def _quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


class GuardedExec:
    """`ContainerExec` that only enters containers of this run."""

    def __init__(
        self,
        guard: DockerGuard,
        owned: set[str],
        popen: Callable[..., subprocess.Popen[bytes]] = subprocess.Popen,
    ) -> None:
        self._guard = guard
        self._owned = owned
        self._popen = popen

    def popen(
        self,
        container: str,
        argv: Sequence[str],
        *,
        env: Mapping[str, str] | None = None,
        stdin: int | IO[bytes] | None = subprocess.PIPE,
    ) -> subprocess.Popen[bytes]:
        command = ["exec", "-i"]
        for key, value in (env or {}).items():
            command += ["-e", f"{key}={value}"]
        command += [container, *argv]
        full = self._guard.popen_argv(command)
        if container not in self._owned:
            raise errors.refuse(
                errors.OBJECT_NOT_OURS, "this run did not create that container"
            )
        return self._popen(  # nosec B603 -- argv list, shell=False
            full, stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE
        )


@dataclasses.dataclass(slots=True)
class _State:
    target: RestoreTarget | None = None
    app: str = ""
    passwords: dict[str, str] = dataclasses.field(default_factory=dict)
    env_files: list[Path] = dataclasses.field(default_factory=list)


class DockerRecoveryEffects:
    """The restore target, over docker. One instance is one rehearsal run."""

    def __init__(
        self,
        *,
        config: RecoveryConfig,
        guard: DockerGuard,
        age: Age,
        spec: Any,
        manifest: RecoveryBundleManifestV1,
        location: BundleLocation,
        bundle: Mapping[str, Any],
        identity_file: Path,
        runtime_role: str,
        login_roles: Sequence[str],
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        popen: Callable[..., subprocess.Popen[bytes]] = subprocess.Popen,
        trusted_uid: int = 0,
    ) -> None:
        self._trusted_uid = trusted_uid
        self._config = config
        self._guard = guard
        self._age = age
        self._spec = spec
        self._manifest = manifest
        self._location = location
        self._bundle = bundle
        self._identity = identity_file
        self._runtime_role = runtime_role
        self._login_roles = tuple(login_roles)
        self._sleep = sleep
        self._clock = clock
        self._owned: set[str] = set()
        self._volumes: set[str] = set()
        self._state = _State()
        self._exec = GuardedExec(guard, self._owned, popen)
        self._last_duration = 0

    # ── helpers ─────────────────────────────────────────────────────────────

    def _docker(
        self, argv: Sequence[str], data: bytes | None = None
    ) -> subprocess.CompletedProcess[bytes]:
        return self._guard.run(argv, data)

    def _image_local(self, reference: str) -> str:
        """Resolve a reference to a LOCAL image id, or refuse. Never pulls.

        A repo-digest reference (`name@sha256:<d>`) is tried as given; if the
        image is local but was never given a repo digest (a locally built or
        loaded image), the digest names its image ID.
        """
        candidates = [reference]
        if "@sha256:" in reference:
            candidates.append("sha256:" + reference.rsplit("@sha256:", 1)[1])
        for candidate in candidates:
            done = self._docker(["image", "inspect", "--format", "{{.Id}}", candidate])
            if done.returncode == 0:
                return done.stdout.decode("utf-8", errors="replace").strip()
        raise errors.refuse(
            errors.IMAGE_ABSENT,
            "the required image is not present locally (a rehearsal never pulls)",
        )

    def _write_env_file(self, name: str, lines: Sequence[str]) -> Path:
        for line in lines:
            if "\n" in line or "\r" in line:
                raise errors.refuse(
                    errors.CONFIG_INVALID, "an env value contains a newline"
                )
        directory = self._config.run_dir / "dotmac-recovery-postgres"
        directory.parent.mkdir(parents=True, exist_ok=True)
        directory.mkdir(mode=0o700, exist_ok=True)
        require_private_directory(
            directory, trusted_uid=self._trusted_uid, what="run directory"
        )
        path = directory / f"{name}.env"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")
        self._state.env_files.append(path)
        return path

    def _drop_env_file(self, path: Path) -> None:
        path.unlink(missing_ok=True)
        if path in self._state.env_files:
            self._state.env_files.remove(path)

    def _limits(self) -> list[str]:
        return [
            "--cpus",
            self._config.rehearsal_cpus,
            "--memory",
            self._config.rehearsal_memory,
            "--pids-limit",
            str(self._config.rehearsal_pids),
            "--security-opt",
            "no-new-privileges",
        ]

    def _psql(
        self, target_name: str, sql: str, *, database: str
    ) -> tuple[int, str, str]:
        process = self._exec.popen(
            target_name,
            [
                "psql",
                "-X",
                "-q",
                "-t",
                "-A",
                "-v",
                "ON_ERROR_STOP=1",
                "-U",
                _TARGET_SUPERUSER,
                "-d",
                database,
            ],
            env=READ_ONLY_ENV if sql.lstrip().upper().startswith("SELECT") else None,
        )
        out, err = process.communicate(sql.encode("utf-8"))
        return (
            process.returncode,
            out.decode("utf-8", errors="replace"),
            err.decode("utf-8", errors="replace"),
        )

    def _wait_ready(self, name: str) -> None:
        deadline = self._clock() + self._config.ready_timeout_seconds
        while self._clock() < deadline:
            state = self._docker(["inspect", "--format", "{{.State.Running}}", name])
            if state.returncode != 0 or state.stdout.strip() != b"true":
                raise errors.refuse(
                    errors.TARGET_FAILED, "the target container stopped"
                )
            logs = self._docker(["logs", name])
            text = logs.stdout.decode("utf-8", errors="replace") + logs.stderr.decode(
                "utf-8", errors="replace"
            )
            if _INIT_DONE in text:
                ready = self._exec.popen(
                    name,
                    [
                        "pg_isready",
                        "-U",
                        _TARGET_SUPERUSER,
                        "-d",
                        self._config.database,
                    ],
                    stdin=subprocess.DEVNULL,
                )
                ready.communicate()
                if ready.returncode == 0:
                    return
            self._sleep(1.0)
        raise errors.refuse(
            errors.TARGET_FAILED, "the target did not become ready in time"
        )

    # ── step 1 ──────────────────────────────────────────────────────────────

    def create_fresh_target(self, *, major_version: int) -> RestoreTarget:
        custody = self._location.custody
        if major_version != custody.postgres_major:
            raise errors.refuse(
                errors.MAJOR_MISMATCH,
                f"the manifest declares major {major_version} and the custody "
                f"record was captured at {custody.postgres_major}",
            )
        image = self._image_local(custody.db_image_id)
        name = self._guard.name("db")
        volume = self._guard.name("data")
        env_path: Path | None = None
        try:
            env_path = self._write_env_file(
                name,
                [
                    f"POSTGRES_PASSWORD={secrets.token_urlsafe(32)}",
                    f"POSTGRES_USER={_TARGET_SUPERUSER}",
                    f"POSTGRES_DB={self._config.database}",
                    "POSTGRES_HOST_AUTH_METHOD=scram-sha-256",
                    "POSTGRES_INITDB_ARGS=--auth-host=scram-sha-256 --auth-local=trust",
                ],
            )
            self._volumes.add(volume)
            self._check(
                self._docker(["volume", "create", "--label", self._guard.label, volume])
            )
            run = [
                "run",
                "-d",
                "--name",
                name,
                "--label",
                self._guard.label,
                "--network",
                "none",
                "--env-file",
                str(env_path),
                *self._limits(),
                "--cap-drop",
                "ALL",
            ]
            for cap in _DB_CAPS:
                run += ["--cap-add", cap]
            run += [
                "--mount",
                f"type=volume,src={volume},dst=/var/lib/postgresql/data",
                image,
            ]
            self._owned.add(name)
            self._check(self._docker(run))
            # The password file has done its job: the entrypoint read it at start.
            self._drop_env_file(env_path)
            self._wait_ready(name)
            code, out, _ = self._psql(
                name,
                "SELECT current_setting('server_version_num');",
                database=self._config.database,
            )
            if code != 0 or int(out.strip()) // 10000 != major_version:
                raise errors.refuse(
                    errors.MAJOR_MISMATCH,
                    "the started cluster is not the manifest's major",
                )
        except BaseException as original:
            if env_path is not None:
                self._drop_env_file(env_path)
            try:
                self._destroy_everything()
            except errors.RecoveryRefused as cleanup:
                # The original failure is the one to report; but a cleanup that
                # ALSO failed must not vanish, because objects may remain.
                original.add_note(f"cleanup after the failure also failed: {cleanup}")
            raise
        target = RestoreTarget(identifier=name, major_version=major_version)
        self._state.target = target
        return target

    def _check(self, done: subprocess.CompletedProcess[bytes]) -> None:
        if done.returncode != 0:
            raise errors.refuse(
                errors.TARGET_FAILED,
                "docker refused an effect: "
                + scrub_stderr(done.stderr.decode("utf-8", errors="replace")),
            )

    # ── steps 2 and 3 ───────────────────────────────────────────────────────

    def _require_target(self, target: RestoreTarget) -> str:
        if (
            self._state.target is None
            or target.identifier != self._state.target.identifier
        ):
            raise errors.refuse(errors.OBJECT_NOT_OURS, "that target is not this run's")
        return target.identifier

    def _verify_bundle_arg(self, bundle: Mapping[str, Any]) -> None:
        if bundle is not self._bundle and dict(bundle) != dict(self._bundle):
            raise errors.refuse(
                errors.BUNDLE_MANIFEST_MISMATCH,
                "a different bundle than this session's",
            )

    def _counts(self, name: str) -> tuple[int, int, int]:
        code, out, _ = self._psql(
            name,
            "SELECT (SELECT count(*) FROM pg_tables WHERE schemaname NOT IN "
            "('pg_catalog','information_schema')), (SELECT count(*) FROM pg_policies), "
            "(SELECT count(*) FROM pg_class WHERE relrowsecurity);",
            database=self._config.database,
        )
        if code != 0:
            return (0, 0, 0)
        tables, policies, rls = (int(x) for x in out.strip().split("|"))
        return (tables, policies, rls)

    def _stream_into(
        self,
        name: str,
        component: BundleComponent,
        argv: Sequence[str],
    ) -> tuple[int, str, str]:
        """age -d -> hash -> docker exec -i <argv>. Returns (status, stderr, digest)."""
        started = self._clock()
        path = component_path(self._location.directory, component)
        with path.open("rb") as ciphertext:
            producer = self._age.decrypt_process(self._identity, ciphertext)
            consumer = self._exec.popen(name, argv)
            result = pump(producer, consumer)
        expected = str(self._manifest.component_digest(component))
        status = result.consumer_status or result.producer_status
        if f"sha256:{result.sha256}" != expected:
            status = status or 1
        self._last_duration = int(self._clock() - started)
        return status, result.stderr, result.sha256

    def restore_roles(
        self, target: RestoreTarget, *, bundle: Mapping[str, Any]
    ) -> RestoreAttempt:
        self._verify_bundle_arg(bundle)
        name = self._require_target(target)
        status, stderr, _ = self._stream_into(
            name,
            BundleComponent.ROLE_CLOSURE,
            [
                "psql",
                "-X",
                "-q",
                "-v",
                "ON_ERROR_STOP=1",
                "-U",
                _TARGET_SUPERUSER,
                "-d",
                "postgres",
            ],
        )
        tables, policies, rls = self._counts(name)
        return RestoreAttempt(
            exit_status=status,
            tables_present=tables,
            policies_present=policies,
            rls_tables_present=rls,
            missing_role_errors=len(_MISSING_ROLE.findall(stderr)),
            stderr_excerpt=scrub_stderr(stderr),
            duration_seconds=self._last_duration,
        )

    def restore_objects(
        self, target: RestoreTarget, *, bundle: Mapping[str, Any]
    ) -> RestoreAttempt:
        self._verify_bundle_arg(bundle)
        name = self._require_target(target)
        status, stderr, _ = self._stream_into(
            name,
            BundleComponent.DATABASE_DUMP,
            [
                "pg_restore",
                "--exit-on-error",
                "--no-password",
                "-U",
                _TARGET_SUPERUSER,
                "-d",
                self._config.database,
            ],
        )
        tables, policies, rls = self._counts(name)
        return RestoreAttempt(
            exit_status=status,
            tables_present=tables,
            policies_present=policies,
            rls_tables_present=rls,
            missing_role_errors=len(_MISSING_ROLE.findall(stderr)),
            stderr_excerpt=scrub_stderr(stderr),
            duration_seconds=self._last_duration,
        )

    # ── step 4's actuator ───────────────────────────────────────────────────

    def destroy_target(self, target: RestoreTarget) -> None:
        """Remove every object of this run. Raises if any survives.

        IDEMPOTENT: calling it on a target that is already destroyed, or only
        partly so, succeeds and removes nothing beyond this run's own labelled
        objects. It also acts only on this run: a target naming anything outside
        this run's prefix is refused, never "destroyed".
        """
        if not target.identifier.startswith(self._guard.prefix):
            raise errors.refuse(errors.OBJECT_NOT_OURS, "that target is not this run's")
        self._destroy_everything()

    def _destroy_everything(self) -> None:
        """Remove tracked objects, then sweep anything else carrying this label.

        Used by `destroy_target` AND by `create_fresh_target` when creation fails
        part-way: Foundation knows of no target then, so cleanup is this
        class's own responsibility. Removing an object that is already gone is
        not an error.
        """
        for path in list(self._state.env_files):
            self._drop_env_file(path)
        for name in sorted(self._owned, reverse=True):
            self._remove(["rm", "-f", "-v", name])
        self._owned.clear()
        for volume in sorted(self._volumes):
            self._remove(["volume", "rm", "-f", volume])
        self._volumes.clear()
        label = f"label={self._guard.label}"
        for name in self._listed(
            ["ps", "-a", "--filter", label, "--format", "{{.Names}}"]
        ):
            self._remove(["rm", "-f", "-v", name])
        for name in self._listed(
            ["volume", "ls", "--filter", label, "--format", "{{.Name}}"]
        ):
            self._remove(["volume", "rm", "-f", name])
        leftovers = self.count_run_objects()  # raises if it cannot be read
        self._state.passwords.clear()
        self._state.target = None
        if any(leftovers.values()):
            raise errors.refuse(
                errors.TARGET_FAILED,
                f"objects of run {self._guard.run_id} survived destruction: "
                f"{leftovers}",
            )

    def _remove(self, argv: Sequence[str]) -> None:
        """Remove one object. An object already gone is fine; any other failure
        is not, because a failed removal is an unproven destruction."""
        done = self._docker(argv)
        if done.returncode != 0 and b"No such" not in done.stderr:
            raise errors.refuse(
                errors.TARGET_FAILED,
                "destruction unproven: docker could not remove an object of this "
                "run: " + scrub_stderr(done.stderr.decode("utf-8", errors="replace")),
            )

    def _listed(self, argv: Sequence[str]) -> list[str]:
        """List this run's objects. A failed listing is never an empty one."""
        done = self._docker(argv)
        if done.returncode != 0:
            raise errors.refuse(
                errors.TARGET_FAILED,
                "destruction unproven: docker could not list this run's objects: "
                + scrub_stderr(done.stderr.decode("utf-8", errors="replace")),
            )
        return [x for x in done.stdout.decode("utf-8", errors="replace").split() if x]

    def count_run_objects(self) -> dict[str, int]:
        """Counts of this run's labelled objects; raises if docker cannot answer.

        Never returns zeros for a listing that failed.
        """
        label = f"label={self._guard.label}"
        return {
            "containers": len(self._listed(["ps", "-a", "-q", "--filter", label])),
            "volumes": len(self._listed(["volume", "ls", "-q", "--filter", label])),
            "networks": len(self._listed(["network", "ls", "-q", "--filter", label])),
        }

    # ── step 5 ──────────────────────────────────────────────────────────────

    def install_login_material(self, target: RestoreTarget) -> None:
        """Ephemeral random passwords for the closure's login roles.

        Fed on stdin, so no value is in an argv; kept in memory only; never
        printed, persisted or derived from any production secret.
        """
        name = self._require_target(target)
        statements = []
        for role in self._login_roles:
            password = secrets.token_urlsafe(32)
            self._state.passwords[role] = password
            statements.append(f"ALTER ROLE {_quote_ident(role)} PASSWORD '{password}';")
        if not statements:
            return
        process = self._exec.popen(
            name,
            [
                "psql",
                "-X",
                "-q",
                "-v",
                "ON_ERROR_STOP=1",
                "-U",
                _TARGET_SUPERUSER,
                "-d",
                "postgres",
            ],
        )
        _, err = process.communicate("\n".join(statements).encode("utf-8"))
        if process.returncode != 0:
            raise errors.refuse(
                errors.TARGET_FAILED,
                "installing login material failed: "
                + scrub_stderr(err.decode("utf-8", errors="replace")),
            )

    # ── steps 6, 7, 8 ───────────────────────────────────────────────────────

    def observe_catalog(self, target: RestoreTarget) -> CatalogEvidence:
        name = self._require_target(target)
        session = PsqlSession(
            self._exec.popen(
                name,
                [
                    "psql",
                    "-X",
                    "-q",
                    "-t",
                    "-A",
                    "-v",
                    "ON_ERROR_STOP=1",
                    "-U",
                    _TARGET_SUPERUSER,
                    "-d",
                    self._config.database,
                ],
                env=READ_ONLY_ENV,
            )
        )
        try:
            raw = read_catalog(
                session.query,
                version_tables=self._config.migration_version_tables,
                roles_for_effective=lambda facts: self._manifest.role_closure,
            )
        finally:
            session.close()
        return shape_evidence(raw.facts, raw.effective, closure=None).evidence

    def observe_plane_isolation(self, target: RestoreTarget) -> Sequence[Any]:
        """The descriptor's invariants. The effective-privilege OBSERVATIONS they
        are judged against are in `observe_catalog` (`has_*_privilege`)."""
        self._require_target(target)
        database = getattr(self._spec, "database", None)
        return tuple(getattr(database, "isolation", ()) if database else ())

    # ── step 9 ──────────────────────────────────────────────────────────────

    def start_product_image(self, target: RestoreTarget, *, image: str) -> bool:
        name = self._require_target(target)
        password = self._state.passwords.get(self._runtime_role)
        if password is None:
            raise errors.refuse(
                errors.TARGET_FAILED, "no login material for the runtime role"
            )
        local_image = self._image_local(image)
        values = {
            "db_host": "localhost",
            "db_port": "5432",
            "db_name": self._config.database,
            "runtime_role": self._runtime_role,
            "runtime_password": password,
        }
        app = self._guard.name("app")
        env_lines = [
            f"{key}={template.format_map(values)}"
            for key, template in self._config.app_env
        ]
        env_path = self._write_env_file(app, env_lines)
        try:
            self._owned.add(app)
            self._state.app = app
            run = [
                "run",
                "-d",
                "--name",
                app,
                "--label",
                self._guard.label,
                "--network",
                f"container:{name}",
                "--env-file",
                str(env_path),
                *self._limits(),
                "--cap-drop",
                "ALL",
                local_image,
                *self._config.app_command,
            ]
            self._check(self._docker(run))
        finally:
            self._drop_env_file(env_path)
        deadline = self._clock() + self._config.ready_timeout_seconds
        while self._clock() < deadline:
            state = self._docker(["inspect", "--format", "{{.State.Running}}", app])
            if state.stdout.strip() != b"true":
                return False
            process = self._exec.popen(
                app, list(self._config.readiness_command), stdin=subprocess.DEVNULL
            )
            out, _ = process.communicate()
            if process.returncode == 0:
                lines = out.decode("utf-8", errors="replace").strip().splitlines()
                # The probe must print the database role it connected as. Anything
                # but the tenant/runtime role is not readiness: the question is
                # whether the APPLICATION can work, not somebody else.
                return bool(lines) and lines[-1].strip() == self._runtime_role
            self._sleep(1.0)
        return False

    # ── test and operator read-back ─────────────────────────────────────────

    def hba_trust_host_lines(self) -> int:
        """How many host (TCP) pg_hba rules use `trust`. Must be 0."""
        if self._state.target is None:
            return -1
        code, out, _ = self._psql(
            self._state.target.identifier,
            "SELECT count(*) FROM pg_hba_file_rules "
            "WHERE type LIKE 'host%' AND auth_method = 'trust';",
            database="postgres",
        )
        return int(out.strip()) if code == 0 else -1
