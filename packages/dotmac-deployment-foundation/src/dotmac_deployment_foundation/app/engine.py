"""Prepare, deploy, go back, try again, restore, and continue after a crash.

One run per environment, recorded step by step in the journal. Every step may be
executed twice; `resume` relies on that.

A failed run goes back by itself. The one exception is a closed deploy that has
changed the database: the app stays closed and a person chooses `try-again` or
`restore`.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import shutil
import time
import uuid
from collections.abc import Callable, Iterator, Mapping
from contextlib import ExitStack, contextmanager, suppress
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Any

from ..dataset_backup import FILES_NOT_NAMED, files_not_named
from ..errors import (
    DeploymentFoundationError,
    LockUnavailableError,
    PreconditionFailed,
    SpecError,
    StepFailed,
)
from ..restore_mark import APP_KEY_ROOT, write_restore_mark
from ..restore_numbers import (
    came_from_unread,
    database_tag,
    read_counters,
    write_restore_numbers,
)
from ..spec import BackupDataset, BackupServer, installed_volume
from . import database, install
from .config import (
    Environment,
    Server,
    load_environment,
    require_one_installation,
)
from .contain import CHECK_PROJECT, as_bytes, contained, job_limits
from .host import Host
from .journal import Journal, write_private
from .release import Release, load_release

State = dict[str, Any]
Hook = Callable[[str, str], None]

DEPLOY = (
    "check",
    "close",
    "backup",
    "migrate",
    "start",
    "ready",
    "switch",
    "watch",
    "finish",
)
GO_BACK = ("start", "ready", "switch", "watch", "finish")
RESTORE = ("load", "shut", "numbers", "swap", "reopen", "record")
#: Before these, the database has not been touched.
BEFORE_MIGRATE = ("check", "close", "backup")
ACTIVE = ("running", "restoring", "needs-choice")
#: What each operation of an order carries to the engine, exactly.
_VERSION = ("image", "source_commit", "expected_running_image", "values")
ORDER_FIELDS = {
    "prepare": set(_VERSION),
    "deploy": {*_VERSION, "prepare_id", "closes_app", "confirm_seconds"},
    "try_again": {*_VERSION, "prepare_id", "closes_app", "confirm_seconds"},
    "go_back": {"expected_running_image"},
    "restore": {"backup_ref", "expected_running_image"},
    "back_up": {"expected_running_image"},
    "rehearse_backup": {"expected_running_image"},
    "confirm": {"expected_running_image"},
}
_SWAP_TRIES = 10
_MOST_TRANSACTIONS = 100_000
_CONTENTION = ("lock timeout", "could not obtain lock", "deadlock detected")


class Engine:
    def __init__(
        self,
        server: Server,
        environment: str,
        *,
        hook: Hook | None = None,
        report: Hook | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.server = server
        self.env: Environment = load_environment(server, environment)
        self.folder = server.state_dir / self.env.name
        server.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.journal = Journal(self.folder)
        self.host = Host(server, self.env, self.folder / "tools.log")
        #: The backups' locks, from the deploy's backup until its migration ends.
        self._held = ExitStack()
        self.hook = hook or (lambda step, point: None)
        #: `report(step, started|done|failed|skipped)`, for the step reports.
        self.report = report or (lambda step, state: None)
        self.clock = clock

    # ── one order at a time on this server ──
    @contextmanager
    def locked(self) -> Iterator[None]:
        path = self.server.state_dir / "server.lock"
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            deadline = time.monotonic() + self.env.lock_wait_seconds
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    holder = os.pread(fd, 200, 0).decode("utf-8", "replace")
                    if (
                        holder.split(" ")[0] == self.env.name
                        or time.monotonic() >= deadline
                    ):
                        raise LockUnavailableError(
                            f"refused: already running: {holder or 'unknown'}"
                        ) from None
                    time.sleep(0.2)
            # On a full disk the lock still holds; only the name is missing.
            with suppress(OSError):
                os.ftruncate(fd, 0)
                os.pwrite(fd, f"{self.env.name} pid {os.getpid()}".encode(), 0)
            try:
                yield
            finally:
                with suppress(DeploymentFoundationError, OSError):
                    self._sweep_env_files()
        finally:
            os.close(fd)

    def _sweep_env_files(self) -> None:
        """Values files hold secrets. Only those of a version still kept stay:
        the running one, the one before, the one a restore offers and those of
        an unfinished run. A job's file is written again when it is needed."""
        state = self.journal.read()
        kept: set[str] = set()

        def collect(value: Any) -> None:
            if not isinstance(value, Mapping):
                return
            for name, inner in value.items():
                if name == "env" and isinstance(inner, str):
                    kept.add(inner)
                else:
                    collect(inner)

        for name in ("current", "previous", "restorable"):
            collect(state.get(name))
        run = state.get("run")
        if run and run["status"] in ACTIVE:
            collect(run)
        for path in (self.folder / "releases").glob("*/*.env"):
            if str(path) not in kept:
                path.unlink(missing_ok=True)

    def _refuse_unconfirmed(self, state: State) -> None:
        if state.get("confirm"):
            raise PreconditionFailed(
                "the running version waits to be confirmed; confirm it or go back",
                code="awaiting_confirm",
            )

    # ── releases ──
    def _folder_of(self, record: State) -> Path:
        return self.folder / "releases" / record["image"].rsplit(":", 1)[1]

    def _load(self, record: State) -> Release:
        return load_release(
            self._folder_of(record),
            image=record["image"],
            source_commit=record["source_commit"],
        )

    def _fetch(self, image: str, source_commit: str) -> Release:
        record = {"image": image, "source_commit": source_commit}
        self.host.fetch(image, source_commit, self._folder_of_checked(record))
        release = self._load(record)
        if release.spec.product != self.env.product:
            raise PreconditionFailed(
                f"the image is {release.spec.product!r}, this environment is "
                f"{self.env.product!r}",
                code="wrong_product",
            )
        self._compose_file(
            release,
            env_file="/dotmac-check/env",
            port=self.env.ports[0],
            network=self.env.network,
        )
        return release

    def _volume_names(self, release: Release) -> dict[str, str]:
        return {
            code: self.env.volumes.get(code, installed_volume(self.env.name, code))
            for code in {v.name for r in release.spec.roles for v in r.volumes}
        }

    def _compose_file(
        self,
        release: Release,
        *,
        env_file: str,
        port: int,
        network: str,
        trial: bool = False,
    ) -> dict[str, Any]:
        """The image's compose file as this server will run it, or a refusal."""
        model = json.loads(
            self.host.compose(
                CHECK_PROJECT,
                release.compose,
                self._variables(release, env_file, port=port, network=network),
                "config",
                "--no-env-resolution",
                "--format",
                "json",
            )
        )
        return contained(
            model,
            release,
            env_file=env_file,
            network=network,
            port=port,
            volumes=self._volume_names(release),
            trial=trial,
        )

    def _up(
        self,
        release: Release,
        project: str,
        env_file: str,
        services: tuple[str, ...],
        *,
        port: int,
        network: str = "",
        trial: bool = False,
    ) -> None:
        document = self._compose_file(
            release,
            env_file=env_file,
            port=port,
            network=network or self.env.network,
            trial=trial,
        )
        for volume in document["volumes"].values():
            self.host.docker("volume", "volume", "create", volume["name"])
        text = json.dumps(document, sort_keys=True)
        path = self.folder / f"compose-{project}.json"
        write_private(path, text)
        self.host.compose(
            project, path, {}, "up", "-d", "--pull", "never", "--no-deps", *services
        )

    def _require_volumes(self, current: State | None, release: Release) -> None:
        """Uploads live in declared volumes: a version may not lose one."""
        if current and (lost := sorted(self._load(current).volumes - release.volumes)):
            raise PreconditionFailed(
                f"this version no longer declares the volume(s) {', '.join(lost)}; "
                "what is in them would vanish from the app",
                code="volume_removed",
            )

    def _folder_of_checked(self, record: State) -> Path:
        if "@sha256:" not in record["image"]:
            raise PreconditionFailed("an image is named by digest", code="not_a_digest")
        return self._folder_of(record)

    def _image_id(self, release: Release) -> str:
        found = self.host.image(release.image)
        if found is None:
            raise StepFailed("image", "the image is no longer on this server")
        return str(found["Id"])

    # ── values: secrets stay on the server, the rest are recorded per version ──
    def _server_file(self) -> dict[str, str]:
        try:
            lines = self.env.values.read_text("utf-8").splitlines()
        except OSError:
            raise PreconditionFailed(
                "the values file cannot be read", code="values"
            ) from None
        return dict(
            line.split("=", 1)
            for line in lines
            if "=" in line and not line.lstrip().startswith("#")
        )

    def _resolve(
        self,
        release: Release,
        ordered: Mapping[str, str],
        recorded: Mapping[str, str],
    ) -> dict[str, str]:
        """The non-secret values: the order's, else the running version's, the
        server's file, the image's default. Each is checked against its
        declaration here, wherever it came from."""
        secret = {
            *release.spec.runtime_materials,
            release.spec.migration.owner_material,
        }
        declared = {v.name: v for v in release.values}
        for name in ordered:
            if name in secret:
                raise PreconditionFailed(
                    f"{name} is a secret; an order may not set it", code="secret_name"
                )
            if name not in declared:
                raise PreconditionFailed(
                    f"the image declares no value {name!r}", code="undeclared_value"
                )
        defaults = {v.name: v.default for v in release.values if v.default is not None}
        known = {**defaults, **self._server_file(), **recorded, **ordered}
        if missing := sorted(n for n in declared if n not in known):
            raise PreconditionFailed(f"value(s) missing: {missing}", code="values")
        if bad := sorted(n for n, v in declared.items() if not v.accepts(known[n])):
            raise PreconditionFailed(
                f"value(s) not one line of the declared type: {bad}", code="bad_value"
            )
        return {name: known[name] for name in declared}

    def _env_file(
        self, release: Release, values: Mapping[str, str], *, owner: bool = False
    ) -> str:
        """The declared secrets as the server holds them now, plus `values`.

        The name follows the content. A version's record keeps the file it was
        started with: going back by itself uses that, not secrets changed for
        the version that failed.
        """
        secrets = self._server_file()
        spec = release.spec
        names = [
            n for n in spec.runtime_materials if n != spec.migration.owner_material
        ]
        if owner:
            names.append(spec.migration.owner_material)
        if missing := sorted(n for n in names if not secrets.get(n)):
            raise PreconditionFailed(
                f"value(s) missing on this server: {missing}", code="values"
            )
        text = "".join(f"{n}={secrets[n]}\n" for n in names)
        text += "".join(f"{n}={v}\n" for n, v in values.items())
        folder = self._folder_of(
            {"image": release.image, "source_commit": release.source_commit}
        )
        kind = "owner" if owner else "runtime"
        path = folder / f"{kind}-{_digest(text)[:16]}.env"
        write_private(path, text)
        return str(path)

    def _variables(
        self, release: Release, env_file: str, *, port: int, network: str = ""
    ) -> dict[str, str]:
        return {
            "DOTMAC_IMAGE": release.image,
            "DOTMAC_NETWORK": network or self.env.network,
            "DOTMAC_ENV_FILE": env_file,
            "DOTMAC_WEB_PORT": str(port),
        }

    # ── the database ──
    def _heads(
        self,
        release: Release,
        values: Mapping[str, str],
        *,
        network: str = "",
        job: str = "heads",
    ) -> list[str]:
        name = f"{self.env.name}-{job}"
        try:
            self.host.start_job(
                name,
                release.image,
                release.spec.migration.heads_command,
                env_file=Path(self._env_file(release, values, owner=True)),
                network=network or self.env.network,
                limits=_limits(release),
            )
            if self.host.wait_job(name, 300) != 0:
                raise StepFailed("heads", "reading the database version failed")
            return sorted(
                line.split()[0]
                for line in self.host.job_output(name).splitlines()
                if line.strip()
            )
        finally:
            self.host.remove(name)

    def _wait_healthy(
        self, release: Release, project: str, role: str, seconds: int
    ) -> None:
        probe = self._probe(release, role)
        image = self._image_id(release)
        deadline = time.monotonic() + seconds
        while not self.host.healthy(project, role, probe, image):
            if time.monotonic() >= deadline:
                raise StepFailed("ready", f"{role} did not become ready in {seconds}s")
            time.sleep(0.5)

    # ── real checks ──
    def _check(self, release: Release, containers: dict[str, str]) -> list[str]:
        """Codes of the declared checks that fail in these roles' containers."""
        failed = []
        for check in release.checks:
            if check.role not in containers:
                continue
            found = self.host.containers(containers[check.role], check.role)
            code = 1
            if found:
                code, _ = self.host.docker(
                    "check",
                    "exec",
                    found[0],
                    *check.command,
                    check=False,
                    seconds=self.env.check_seconds,
                )
            if code != 0:
                failed.append(check.code)
        return failed

    def _live(self, release: Release, slot: int) -> dict[str, str]:
        """Which compose project holds each role."""
        found = {role: self._work for role in release.worker_roles}
        found[release.web_roles[0]] = self._web(slot)
        return found

    def _trial_checks(
        self, release: Release, values: Mapping[str, str], network: str
    ) -> list[str]:
        """Pages in the trial's web container; jobs one at a time, by hand,
        so that no worker ever runs on the copy."""
        web = release.web_roles[0]
        pages = tuple(c for c in release.checks if c.kind != "background_job")
        failed = self._check(replace(release, checks=pages), {web: f"{network}-web"})
        name = f"{network}-check"
        for check in release.checks:
            if check.kind != "background_job":
                continue
            try:
                self.host.start_job(
                    name,
                    release.image,
                    check.command,
                    env_file=Path(self._env_file(release, values)),
                    network=network,
                    limits=_limits(release),
                )
                if self.host.wait_job(name, self.env.check_seconds) != 0:
                    failed.append(check.code)
            finally:
                self.host.remove(name)
        return failed

    def _require_memory(self, release: Release) -> None:
        """A second copy of the web role runs beside the old one."""
        role = release.spec.role(release.web_roles[0])
        needed = (
            as_bytes(role.resources.memory) * role.replicas
            + self.env.memory_reserve_bytes
        )
        available = self.host.memory_available()
        if available < needed:
            raise PreconditionFailed(
                f"not enough free memory: {needed} bytes are needed beside the "
                f"running version, {available} available",
                code="memory",
            )

    def _probe(self, release: Release, role: str) -> tuple[str, ...]:
        declared = release.spec.role(role)
        if declared.worker is not None:
            return declared.worker.ping_command
        check = declared.ready or declared.live
        return check.probe_command() if check else ("true",)

    def _grace(self, release: Release) -> int:
        return max(role.stop_grace_seconds for role in release.spec.roles)

    def _web(self, slot: int) -> str:
        return f"{self.env.name}-web-{'ab'[slot]}"

    @property
    def _work(self) -> str:
        return f"{self.env.name}-work"

    def _start_web(
        self, release: Release, slot: int, env_file: str, *, ready: bool = True
    ) -> None:
        self._up(
            release,
            self._web(slot),
            env_file,
            release.web_roles,
            port=self.env.ports[slot],
        )
        if ready:
            self._wait_healthy(
                release, self._web(slot), release.web_roles[0], self.env.ready_seconds
            )

    def _start_workers(self, release: Release, env_file: str) -> None:
        if not release.worker_roles:
            return
        self._up(
            release,
            self._work,
            env_file,
            release.worker_roles,
            port=self.env.ports[0],
        )

    # ── orders ──
    def status(self) -> State:
        return self.journal.read()

    def adopt(self, image: str, source_commit: str) -> State:
        """Record what already runs, without touching it."""
        with self.locked():
            state = self.journal.read()
            if state["current"] is not None:
                raise PreconditionFailed(
                    "a version is already recorded", code="already_recorded"
                )
            release = self._fetch(image, source_commit)
            slot = next(
                (
                    s
                    for s in (0, 1)
                    if self.host.healthy(
                        self._web(s),
                        release.web_roles[0],
                        self._probe(release, release.web_roles[0]),
                        self._image_id(release),
                    )
                ),
                None,
            )
            if slot is None:
                raise PreconditionFailed(
                    "that version is not what runs here", code="drift"
                )
            self._require_mounted(release, slot)
            values = self._resolve(release, {}, {})
            env_file = self._env_file(release, values)
            recorded = _record(release, slot, values, env_file, closed=False)
            self.journal.write({**state, "current": recorded})
            return recorded

    def _require_mounted(self, release: Release, slot: int) -> None:
        """The running containers already use the volumes this server would."""
        names = self._volume_names(release)
        for role in release.spec.roles:
            if role.code in release.web_roles:
                project = self._web(slot)
            elif role.code in release.worker_roles:
                project = self._work
            else:
                continue
            for container in self.host.containers(project, role.code):
                found = self.host.inspect(container) or {}
                mounted = {
                    (m.get("Name"), m.get("Destination"))
                    for m in found.get("Mounts", ())
                }
                if any((names[v.name], v.target) not in mounted for v in role.volumes):
                    raise PreconditionFailed(
                        f"{role.code} does not run on the volumes this server would "
                        "give it; name them under [volumes] in environment.toml",
                        code="drift",
                    )

    def _refuse_active(self, state: State) -> None:
        run = state["run"]
        if run and run["status"] in ACTIVE:
            hint = {
                "needs-choice": "use try-again or restore",
            }.get(run["status"], "use resume")
            raise PreconditionFailed(
                f"run {run['id']} ({run['kind']}) is {run['status']}: {hint}",
                code="active_run",
            )

    def _require_running(self, state: State, expected: str | None) -> None:
        """`""` means the caller expects nothing to be running."""
        if expected is not None and expected != _running(state):
            raise PreconditionFailed(
                "what runs is not what the order expects", code="running_image"
            )

    def prepare(
        self,
        image: str,
        source_commit: str,
        *,
        expected_running_image: str | None = None,
        values: Mapping[str, str] | None = None,
    ) -> State:
        with self.locked():
            state = self.journal.read()
            self._refuse_active(state)
            self._require_running(state, expected_running_image)
            self._clear_trial()
            state["prepared"] = None
            self.journal.write(state)
            release = self._fetch(image, source_commit)
            current = state["current"]
            self._require_volumes(current, release)
            if image in state.get("superseded", []):
                raise PreconditionFailed(
                    "that is an earlier version; older versions run only through "
                    "go-back",
                    code="older_version",
                )
            resolved = self._resolve(
                release, values or {}, current["values"] if current else {}
            )
            self._env_file(release, resolved)
            self._env_file(release, resolved, owner=True)
            sources = database.datasets_of(self.env, release)
            size = sum(
                int(
                    self.host.psql(
                        f"SELECT pg_database_size('{source.database}')",  # nosec B608
                        container=source.container,
                        user=source.user,
                    )
                )
                for _, source in sources
            )
            needed = 3 * size + self.env.reserve_bytes
            free = shutil.disk_usage(self.folder).free
            if free < needed:
                raise PreconditionFailed(
                    f"not enough free space: {needed} bytes are needed, {free} free",
                    code="space",
                )
            self._require_memory(release)
            heads = self._heads(release, resolved)
            pending = release.migrations.pending(tuple(heads))
            # A first installation: nothing to back up and nothing to try on.
            fresh = not current and (
                bool(state.get("installing")) or self._holds_nothing(sources)
            )
            started = time.monotonic()
            backups: list[str] = []
            if not fresh:
                with database.before_change(
                    self.env,
                    self.server,
                    release,
                    clock=self.clock,
                ) as backups:
                    pass
            measured = {"backup": time.monotonic() - started}
            old = self._load(current) if current else None
            # A check the old version fails today says nothing about the marks.
            sound = False
            if old is not None and current is not None:
                sound = not self._check(old, self._live(old, current["slot"]))
            old_failed: list[str] = []
            if not fresh:
                times, old_failed = self._trial(
                    release, resolved, old, current, sources, backups, pending
                )
                measured.update(times)
            safe = release.migrations.previous_can_run(pending)
            if sound and pending and safe and old_failed:
                raise StepFailed(
                    "trial",
                    f"the old version fails its checks on the migrated copy "
                    f"({', '.join(old_failed)}): the mark on these migrations is wrong",
                )
            state["prepared"] = {
                "id": uuid.uuid4().hex,
                "image": image,
                "source_commit": source_commit,
                "from": current["image"] if current else None,
                "values": resolved,
                "heads": heads,
                "pending": list(pending),
                "closed": bool(current) and not safe,
                "fresh": fresh,
                "old_version_fails": old_failed,
                "at": int(self.clock()),
                "measured": {k: round(v, 1) for k, v in measured.items()},
                "free_space": shutil.disk_usage(self.folder).free,
            }
            self.journal.write(state)
            files = database.files_said(backups)
            self.journal.note("prepared", image=image)
            return {
                **_finish(state, "succeeded"),
                **({"backup_files": files} if files else {}),
                "prepare_id": state["prepared"]["id"],
                "closes_app": state["prepared"]["closed"],
                "measured": state["prepared"]["measured"],
                "free_space": state["prepared"]["free_space"],
            }

    def _clear_trial(self) -> None:
        name = f"{self.env.name}-trial"
        self.host.remove_project(f"{name}-web", 5)
        self.host.remove(
            f"{name}-migrate",
            f"{name}-heads",
            f"{name}-check",
            f"{name}-db",
            *(f"{name}-db-{code}" for code in self.env.datasets),
        )
        self.host.docker("trial network", "network", "rm", name, check=False)

    def _trial(
        self,
        release: Release,
        values: Mapping[str, str],
        old: Release | None,
        current: State | None,
        sources: list[tuple[BackupDataset, BackupServer]],
        backups: list[str],
        pending: tuple[str, ...],
    ) -> tuple[dict[str, float], list[str]]:
        """(measured seconds, checks the old version fails on the copy)."""
        """On a throwaway copy, on a network with no way out: restore, migrate,
        start the new web process on it, then the old one."""
        name = f"{self.env.name}-trial"
        copies: dict[str, BackupServer] = {}  # live container to its copy
        restores = []
        for (dataset, source), backup in zip(sources, backups, strict=True):
            suffix = f"-{dataset.code}" if copies else ""
            copy = copies.get(source.container) or replace(
                source, container=f"{name}-db{suffix}"
            )
            copies.setdefault(source.container, copy)
            restores.append((replace(source, container=copy.container), Path(backup)))
        measured: dict[str, float] = {}
        old_failed: list[str] = []
        try:
            self.host.create_trial_network(name)
            started = time.monotonic()
            for container, copy in copies.items():
                self._trial_database(
                    name,
                    container,
                    copy,
                    next(b for s, b in restores if s.container == copy.container),
                )
            for target, run_path in restores:
                database.restore_into(
                    self.host,
                    target,
                    run_path,
                    target.database,
                    seconds=self.env.backup_seconds,
                )
            main = restores[0][0]
            measured["restore"] = time.monotonic() - started
            if release.companions:
                self._trial_up(release, values, name, release.companions)
            started = time.monotonic()
            if pending:
                self.host.psql(
                    "SELECT 1", container=main.container
                )  # the copy answers before jobs start
                self._prerequisites_on_copy(release, values, name)
                self._migrate(release, values, job="trial-migrate", network=name)
            measured["migrate"] = time.monotonic() - started
            if self._heads(release, values, network=name, job="trial-heads") != sorted(
                release.spec.migration.expected_heads
            ):
                raise StepFailed("trial", "the trial did not reach the expected heads")
            old_values = current["values"] if current else {}
            for label, version, given in (
                ("start", release, values),
                ("old_start", old, old_values),
            ):
                if version is None:
                    continue
                started = time.monotonic()
                self._trial_up(version, given, name, version.web_roles)
                try:
                    self._wait_healthy(
                        version,
                        f"{name}-web",
                        version.web_roles[0],
                        self.env.ready_seconds,
                    )
                    failed = self._trial_checks(version, given, name)
                except StepFailed:
                    if version is release:
                        raise
                    failed = ["ready"]
                if version is release:
                    if failed:
                        raise StepFailed(
                            "trial", f"the new version fails its checks: {failed}"
                        )
                else:
                    old_failed = failed
                measured[label] = time.monotonic() - started
                self.host.remove_project(f"{name}-web", self._grace(version))
            return measured, old_failed
        finally:
            self._clear_trial()

    def _prerequisites_on_copy(
        self, release: Release, values: Mapping[str, str], network: str
    ) -> None:
        name = f"{self.env.name}-trial-prepare-db"
        try:
            self.host.start_job(
                name,
                release.image,
                release.spec.migration.preflight_command,
                env_file=Path(self._env_file(release, values, owner=True)),
                network=network,
                limits=_limits(release),
            )
            if self.host.wait_job(name, self.env.migrate_seconds) != 0:
                raise StepFailed("trial", "the database prerequisites failed")
        finally:
            self.host.remove(name)

    def _trial_database(
        self, network: str, live: str, copy: BackupServer, backup: Path
    ) -> None:
        """An empty server answering to the live container's names, with the
        roles of the backup."""
        manifest = database.require_readable(backup)
        found = self.host.inspect(live)
        if found is None:
            raise PreconditionFailed("the database container is not there")
        attached = found["NetworkSettings"]["Networks"].get(self.env.network) or {}
        aliases = {live, *(attached.get("Aliases") or ())}
        self.host.docker(
            "trial database",
            "run",
            "-d",
            "--pull",
            "never",
            "--network",
            network,
            *(x for alias in sorted(aliases) for x in ("--network-alias", alias)),
            "--name",
            copy.container,
            "-e",
            "POSTGRES_HOST_AUTH_METHOD=trust",
            "-e",
            f"POSTGRES_USER={copy.user}",
            manifest["image"]["id"],
        )
        database.wait_ready(self.host, copy)
        database.load_globals(self.host, copy, backup)

    def _trial_up(
        self,
        release: Release,
        values: Mapping[str, str],
        network: str,
        services: tuple[str, ...],
    ) -> None:
        self._up(
            release,
            f"{network}-web",
            self._env_file(release, values),
            services,
            port=0,
            network=network,
            trial=True,
        )

    def deploy(
        self,
        image: str,
        source_commit: str,
        *,
        prepare_id: str | None = None,
        closes_app: bool | None = None,
        expected_running_image: str | None = None,
        values: Mapping[str, str] | None = None,
        confirm_seconds: int | None = None,
    ) -> State:
        with self.locked():
            state = self.journal.read()
            self._refuse_active(state)
            self._refuse_unconfirmed(state)
            self._require_running(state, expected_running_image)
            prepared = state["prepared"]
            current = state["current"]
            if (
                not prepared
                or (prepared["image"], prepared["source_commit"])
                != (image, source_commit)
                or prepare_id not in (None, prepared["id"])
            ):
                raise PreconditionFailed(
                    "that version is not prepared", code="not_prepared"
                )
            if closes_app is not None and closes_app != prepared["closed"]:
                raise PreconditionFailed(
                    "the prepare says otherwise about closing the app",
                    code="closes_app",
                )
            if prepared["from"] != (current["image"] if current else None):
                raise PreconditionFailed(
                    "the running version changed since prepare", code="stale_prepare"
                )
            if self.clock() - prepared["at"] > self.env.prepare_valid_hours * 3600:
                raise PreconditionFailed("prepare is too old", code="stale_prepare")
            release = self._fetch(image, source_commit)
            self._require_volumes(current, release)
            slot = 1 - current["slot"] if current else 0
            # What was tried is what runs: other values need another prepare.
            resolved = self._resolve(release, values or {}, prepared["values"])
            if resolved != prepared["values"]:
                raise PreconditionFailed(
                    "the values differ from the prepared ones", code="stale_prepare"
                )
            env_file = self._env_file(release, resolved)
            state["run"] = _run(
                "deploy",
                target=_record(
                    release, slot, resolved, env_file, closed=prepared["closed"]
                ),
                old=current,
                closed=prepared["closed"],
                pending=prepared["pending"],
                heads=prepared["heads"],
                prepare_id=prepared["id"],
                step="check",
                confirm_seconds=confirm_seconds or 0,
                fresh=prepared.get("fresh", False),
            )
            if prepared.get("fresh"):
                # Until a version runs, a half-made database is still ours.
                state["installing"] = True
            state["prepared"] = None
            self.journal.write(state)
            return self._advance(state)

    def go_back(self, *, expected_running_image: str | None = None) -> State:
        with self.locked():
            state = self.journal.read()
            self._refuse_active(state)
            self._require_running(state, expected_running_image)
            return self._go_back(state)

    def _go_back(self, state: State) -> State:
        current, previous = state["current"], state["previous"]
        if not previous:
            raise PreconditionFailed(
                "no earlier version is recorded", code="no_previous"
            )
        if current["closed"]:
            raise PreconditionFailed(
                "the earlier version cannot run on this database; use restore, "
                f"which {_loses(state)}",
                code="needs_restore",
            )
        release = self._load(previous)
        # The values recorded with the version it returns to; today's secrets.
        resolved = self._resolve(release, {}, previous["values"])
        env_file = self._env_file(release, resolved)
        state["run"] = _run(
            "go-back",
            target=_record(
                release, 1 - current["slot"], resolved, env_file, closed=False
            ),
            old=current,
            closed=False,
            pending=[],
            heads=[],
            prepare_id="",
            step="start",
        )
        state["prepared"] = None
        self.journal.write(state)
        if kept := state.get("restorable"):
            self._keep(kept)
        return self._advance(state)

    def try_again(
        self,
        image: str | None = None,
        source_commit: str | None = None,
        *,
        prepare_id: str | None = None,
        closes_app: bool | None = None,
        expected_running_image: str | None = None,
        values: Mapping[str, str] | None = None,
        confirm_seconds: int | None = None,
    ) -> State:
        """The same version again, after a closed deploy that needs a choice."""
        with self.locked():
            state = self.journal.read()
            run = state["run"]
            if not run or run["status"] != "needs-choice":
                raise PreconditionFailed(
                    "there is nothing to try again", code="nothing_to_try"
                )
            self._require_running(state, expected_running_image)
            target = run["target"]
            if (
                image not in (None, target["image"])
                or source_commit not in (None, target["source_commit"])
                or prepare_id not in (None, run["prepare_id"])
                or closes_app not in (None, True)
            ):
                raise PreconditionFailed(
                    "that is not the deploy that failed", code="not_that_deploy"
                )
            release = self._load(target)
            # A person asked again, perhaps after correcting a value or a secret.
            target["values"] = self._resolve(release, values or {}, target["values"])
            target["env"] = self._env_file(release, target["values"])
            self.host.remove(f"{self.env.name}-migrate")
            if confirm_seconds is not None:
                run["confirm_seconds"] = confirm_seconds
            run.update(status="running", recovering=None, step="migrate", stage="start")
            state["prepared"] = None
            self.journal.write(state)
            return self._advance(state)

    def restore(
        self,
        backup_ref: str | None = None,
        *,
        expected_running_image: str | None = None,
    ) -> State:
        """Back to the version and data from before the newest deploy.

        Loses the work since that backup. The screen, or the command line here,
        makes the person say so first.
        """
        with self.locked():
            state = self.journal.read()
            run = state["run"]
            if run and run["status"] in ("running", "restoring"):
                self._refuse_active(state)
            self._refuse_unconfirmed(state)
            self._require_running(state, expected_running_image)
            kept = state.get("restorable")
            if not kept or kept["old"] is None:
                raise PreconditionFailed(
                    "there is no earlier version and backup",
                    code="nothing_to_restore",
                )
            if backup_ref not in (None, database.ref(kept["backup"])):
                raise PreconditionFailed(
                    "that is not the backup of the newest deploy", code="backup_ref"
                )
            keys = install.app_keys_of(self._load(kept["target"]).spec)
            if keys is not None and install.missing_key_files(keys):
                raise PreconditionFailed(
                    f"the app key files are not all in {keys.folder}, and the "
                    "restored database cannot be opened without them: put back the "
                    "copy kept apart from the database (or `dotmac-app-key import`), "
                    "then restore",
                    code="app_keys",
                )
            sources = database.datasets_of(self.env, self._load(kept["target"]))
            backups = [kept["backup"], *kept["others"]]
            for backup in backups:
                database.require_readable(Path(backup))
            short = uuid.uuid4().hex[:6]
            state["run"] = _run(
                "restore",
                target=kept["target"],
                old=kept["old"],
                closed=kept["closed"],
                pending=[],
                heads=[],
                prepare_id="",
                step="load",
            )
            self._keep(kept, unfinished=True)
            state["run"].update(
                status="restoring",
                backup=kept["backup"],
                others=kept["others"],
                reopened_at=kept["reopened_at"],
                before=run,
                restore={
                    "databases": [
                        {
                            "code": dataset.code,
                            "backup": backup,
                            "new": f"{source.database}_r{short}",
                            "failed": f"{source.database}_failed_{int(self.clock())}",
                        }
                        for (dataset, source), backup in zip(
                            sources, backups, strict=True
                        )
                    ],
                    "step": "load",
                },
            )
            state["prepared"] = None
            self.journal.write(state)
            return self._restore(state)

    def resume(self) -> State:
        """Continue what a crash or a reboot interrupted."""
        with self.locked():
            self._clear_trial()
            state = self.journal.read()
            run = state["run"]
            if not run or run["status"] not in ("running", "restoring"):
                if self._unconfirmed_too_long(state):
                    return self._go_back_unconfirmed(state)
                return _finish(state)
            if run["status"] == "restoring":
                return self._restore(state)
            if run["recovering"]:
                return self._recover(state, run["recovering"])
            if run["step"] in BEFORE_MIGRATE:
                return self._recover(state, "interrupted before migrating")
            return self._advance(state, resuming=True)

    # ── the one entry for an order ──
    def back_up(self, *, expected_running_image: str | None = None) -> State:
        """A run of every dataset now; the newest deploy's run stays the one a
        restore offers."""
        with self.locked():
            state = self.journal.read()
            self._refuse_active(state)
            self._require_running(state, expected_running_image)
            release = self._current(state)
            with database.before_change(
                self.env,
                self.server,
                release,
                clock=self.clock,
            ) as backups:
                pass
            files = database.files_said(backups)
            self.journal.note("backed_up", backup=database.ref(backups[0]))
            return {
                **_finish(state, "succeeded"),
                "database_changed": False,
                "backup_ref": database.ref(backups[0]),
                "backup_at": int(self.clock()),
                **({"backup_files": files} if files else {}),
            }

    def rehearse_backup(self, *, expected_running_image: str | None = None) -> State:
        """Restore the newest run of each dataset into a throwaway server."""
        with self.locked():
            state = self.journal.read()
            self._refuse_active(state)
            self._require_running(state, expected_running_image)
            said: list[str] = []
            code = database.rehearse_newest(
                self.env,
                self.server,
                self._current(state),
                clock=self.clock,
                said=said,
            )
            report = _finish(state, "failed_unchanged" if code else "succeeded")
            if said:
                report["backup_files"] = "; ".join(said)
            return {**report, "database_changed": False, "code": code}

    def confirm(self, *, expected_running_image: str | None = None) -> State:
        """A person says the newest deploy works, in time."""
        with self.locked():
            state = self.journal.read()
            self._refuse_active(state)
            self._require_running(state, expected_running_image)
            if not state.get("confirm"):
                raise PreconditionFailed(
                    "nothing waits to be confirmed", code="nothing_to_confirm"
                )
            if self._unconfirmed_too_long(state):
                raise PreconditionFailed(
                    "the time to confirm has passed", code="confirm_too_late"
                )
            state["confirm"] = None
            self.journal.write(state)
            self.journal.note("confirmed", image=state["current"]["image"])
            return {
                **_finish(state, "succeeded"),
                "database_changed": False,
                "database": "unchanged",
            }

    def _unconfirmed_too_long(self, state: State) -> bool:
        pending = state.get("confirm")
        return bool(pending) and self.clock() >= pending["by"]

    def _go_back_unconfirmed(self, state: State) -> State:
        """Nobody said it works: back to the version before. Until that has
        succeeded the wait stays, so it is tried again."""
        state["confirm_expired"] = {
            "image": state["confirm"]["image"],
            "at": int(self.clock()),
        }
        self.journal.write(state)
        self.journal.note("unconfirmed", image=state["confirm"]["image"])
        return self._go_back(state)

    def _holds_nothing(self, sources: list[tuple[BackupDataset, BackupServer]]) -> bool:
        """No table of anybody's in any database."""
        return not any(
            int(
                self.host.psql(
                    "SELECT count(*) FROM pg_class c "
                    "JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE c.relkind IN ('r', 'p', 'm') AND n.nspname NOT IN "
                    "('pg_catalog', 'information_schema') "
                    "AND n.nspname NOT LIKE 'pg\\_%'",
                    database=source.database,
                    container=source.container,
                    user=source.user,
                )
            )
            for _, source in sources
        )

    # ── a new installation ──
    def init(self, image: str, source_commit: str) -> State:
        """The database, its roles and the keys, before the first prepare."""
        with self.locked():
            state = self.journal.read()
            if state["current"] is not None:
                raise PreconditionFailed(
                    "a version is already recorded", code="already_recorded"
                )
            require_one_installation(self.server, self.env)
            spec = self._fetch(image, source_commit).spec
            missing = install.init_database(
                self.host,
                (*spec.runtime_materials, spec.migration.owner_material),
            )
            made = self._first_keys(image, spec)
            uploads = any(role.volumes for role in spec.roles if role.replicas)
            if files_not_named(spec.backup_datasets, uploads=uploads):
                made = {**made, "files_note": FILES_NOT_NAMED}
            self.journal.note("initialised", image=image)
            return {
                **_finish(state, "succeeded"),
                **made,
                "values_to_give": missing,
                "keep": install.KEEP_KEYS,
            }

    def _first_keys(self, image: str, spec: Any) -> dict[str, str]:
        """The app's key files, made once; one that exists is never replaced."""
        keys = install.app_keys_of(spec)
        if keys is None:
            return {}
        if not (keys.folder / "main.key").is_file():
            if install.database_records_a_key(self.host):
                raise PreconditionFailed(
                    f"the database records an app key that is not in {keys.folder}: "
                    "put back the copy kept apart from the database",
                    code="app_keys",
                )
        install.run_app_keys(self.host, image, keys, "init-files")
        self.journal.note("app_keys", folder=str(keys.folder))
        return {"app_keys": str(keys.folder)}

    def first_admin(
        self,
        organisation: str,
        organisation_name: str,
        email: str,
        first_name: str,
        last_name: str,
        assembly: str,
    ) -> State:
        """Made inside the running app, once. The one-time link is printed and
        written nowhere."""
        with self.locked():
            state = self.journal.read()
            release = self._current(state)
            role = release.web_roles[0]
            found = self.host.containers(self._web(state["current"]["slot"]), role)
            if not found:
                raise PreconditionFailed("the app does not run", code="drift")
            code, said = self.host.docker(
                "first administrator",
                "exec",
                found[0],
                "python",
                "-m",
                "dotmac_staff_workspace.signin.first_administrator",
                f"--organisation-name={organisation_name}",
                f"--email={email}",
                f"--first-name={first_name}",
                f"--last-name={last_name}",
                f"--assembly={assembly}",
                "--apply",
                "--",
                organisation,
                check=False,
            )
            if code != 0:
                raise PreconditionFailed(
                    "not made: there is an administrator already, or the app "
                    "cannot reach its database",
                    code="first_admin",
                )
            self.journal.note("first_admin")
            return {**_finish(state, "succeeded"), "link": said.strip()}

    def _current(self, state: State) -> Release:
        if not state["current"]:
            raise PreconditionFailed("nothing is recorded here", code="not_recorded")
        return self._load(state["current"])

    def carry_out(
        self, operation: str, order_number: int | None = None, **fields: Any
    ) -> State:
        """A finish report for an order; a refusal is a result, not an error.

        With a number, the same order delivered again gets its report, or the
        present state, and is never carried out twice. The agent keeps its own
        numbers and passes none.
        """
        if order_number is None:
            return self._carry_out(operation, fields)
        content = _digest(json.dumps([operation, fields], sort_keys=True))
        seen = self.journal.folder / "order.json"
        with _exclusive(self.journal.folder / "order.lock"):
            try:
                last = json.loads(seen.read_text("utf-8"))
            except FileNotFoundError:
                last = {"number": 0}
            if order_number == last["number"] and content == last["content"]:
                return last["report"] or {
                    **_finish(self.journal.read()),
                    "order_number": order_number,
                }
            if order_number <= last["number"]:
                return {
                    **_refused(self.journal.read(), "number_used"),
                    "order_number": order_number,
                }
            # Recorded before it starts: a crash must not let it start again.
            record = {"number": order_number, "content": content, "report": None}
            write_private(seen, json.dumps(record))
        report = {
            **self._carry_out(operation, fields),
            "order_number": order_number,
        }
        with _exclusive(self.journal.folder / "order.lock"):
            if json.loads(seen.read_text("utf-8"))["number"] == order_number:
                write_private(seen, json.dumps({**record, "report": report}))
        return report

    def _carry_out(self, operation: str, fields: Mapping[str, Any]) -> State:
        wanted = ORDER_FIELDS.get(operation)
        if wanted is None:
            return _refused(self.journal.read(), "unsupported")
        if set(fields) != wanted:
            return _refused(self.journal.read(), "fields")
        try:
            report: State = getattr(self, operation)(**fields)
        except (PreconditionFailed, LockUnavailableError, SpecError) as error:
            return _refused(self.journal.read(), getattr(error, "code", "") or "busy")
        except (DeploymentFoundationError, OSError):
            state = self.journal.read()
            run = state["run"]
            unfinished = run and run["status"] in ("running", "restoring")
            return _finish(state, "abandoned" if unfinished else "failed_unchanged")
        return report

    # ── the run ──
    def _mark(self, state: State, step: str, stage: str) -> None:
        state["run"].update(step=step, stage=stage)
        self.journal.write(state)

    def _advance(self, state: State, *, resuming: bool = False) -> State:
        run = state["run"]
        steps = GO_BACK if run["kind"] == "go-back" else DEPLOY
        try:
            for step in steps[steps.index(run["step"]) :]:
                interrupted = (
                    resuming and run["step"] == step and run["stage"] == "start"
                )
                self.hook(step, "before")
                self._mark(state, step, "start")
                self._say(step, "started")
                self.hook(step, "start")
                run = state["run"]
                skipped = (step == "close" and not run["closed"]) or (
                    step == "migrate" and not run["pending"]
                )
                getattr(self, f"_step_{step}")(state, interrupted)
                if step == "migrate":
                    self._held.close()
                self.hook(step, "done")
                if step != "finish":
                    self._mark(state, step, "done")
                self._say(step, "skipped" if skipped else "done")
                self.hook(step, "after")
        except Exception as error:  # every failure goes back
            self._held.close()
            self._say(state["run"]["step"], "failed")
            return self._recover(state, _reason(error))
        finally:
            self._held.close()
        return _finish(state)

    def _say(self, step: str, what: str) -> None:
        with suppress(Exception):  # a report never decides a run
            self.report(step, what)

    def _step_check(self, state: State, interrupted: bool) -> None:
        run = state["run"]
        old = run["old"]
        if old:
            release = self._load(old)
            # Which version, not how healthy: a broken one must take its fix.
            if not self.host.runs(
                self._web(old["slot"]),
                release.web_roles[0],
                self._image_id(release),
            ):
                raise PreconditionFailed(
                    "what runs is not the recorded version", code="drift"
                )
        if not run["closed"]:
            self._require_memory(self._load(run["target"]))
        target = run["target"]
        if self._heads(self._load(target), target["values"]) != run["heads"]:
            raise PreconditionFailed(
                "the database changed since prepare", code="stale_prepare"
            )
        self.host.remove(f"{self.env.name}-migrate")

    def _step_close(self, state: State, interrupted: bool) -> None:
        run = state["run"]
        if not run["closed"]:
            return
        old = self._load(run["old"])
        self.host.route(None)
        self.host.stop_project(self._web(run["old"]["slot"]), self._grace(old))
        self.host.stop_project(self._work, self._grace(old))

    def _step_backup(self, state: State, interrupted: bool) -> None:
        run = state["run"]
        release = self._load(run["target"])
        if run.get("fresh"):
            sources = database.datasets_of(self.env, release)
            if not (state.get("installing") and not run["old"] and sources):
                raise PreconditionFailed("not a first installation", code="drift")
            run["schema"] = _digest(self.host.schema())
            return
        backups = self._held.enter_context(
            database.before_change(
                self.env,
                self.server,
                release,
                clock=self.clock,
                # `prepare` judged the files, with the app still open.
                files_judged=True,
            )
        )
        run["backup"], run["others"] = backups[0], backups[1:]
        self._keep(run, unfinished=True)
        run["schema"] = _digest(self.host.schema())
        state["restorable"] = {
            "backup": run["backup"],
            "others": run["others"],
            "backup_at": int(self.clock()),
            "old": run["old"],
            "target": run["target"],
            "closed": run["closed"],
            "reopened_at": None,
            "files": database.files_said(backups),
        }
        if state["restorable"]["files"]:
            self.journal.note("backup_files", files=state["restorable"]["files"])

    def _migrate(
        self,
        release: Release,
        values: Mapping[str, str],
        *,
        job: str,
        network: str,
    ) -> None:
        name = f"{self.env.name}-{job}"
        migration = release.spec.migration
        for attempt in range(1, max(1, migration.lock_retries) + 1):
            if self.host.inspect(name) is None:
                self.host.start_job(
                    name,
                    release.image,
                    migration.command,
                    env_file=Path(self._env_file(release, values, owner=True)),
                    network=network,
                    limits=_limits(release),
                )
            self.hook("migrate", "job")
            code = self.host.wait_job(name, self.env.migrate_seconds)
            if code == 0:
                self.host.remove(name)
                return
            if code is None:
                self._stop_job(name)
                raise StepFailed(
                    "migrate", f"still running after {self.env.migrate_seconds}s"
                )
            said = self.host.job_output(name, both=True).lower()
            self.host.remove(name)
            if attempt >= migration.lock_retries or not any(
                word in said for word in _CONTENTION
            ):
                raise StepFailed("migrate", f"the migration exited {code}")

    def _prerequisites(
        self,
        release: Release,
        values: Mapping[str, str],
        *,
        job: str,
        network: str,
    ) -> None:
        """The descriptor's `preflight_command`, after the backup, before DDL."""
        name = f"{self.env.name}-{job}"
        try:
            self.host.start_job(
                name,
                release.image,
                release.spec.migration.preflight_command,
                env_file=Path(self._env_file(release, values, owner=True)),
                network=network,
                limits=_limits(release),
            )
            if self.host.wait_job(name, self.env.migrate_seconds) != 0:
                raise StepFailed("migrate", "the database prerequisites failed")
        finally:
            self._stop_job(name)

    def _stop_job(self, name: str) -> None:
        """Stop the job AND its sessions: a killed client leaves DDL running."""
        self.host.remove(name)
        self.host.psql(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "  # noqa: S608  # nosec B608
            f"WHERE application_name = '{name}'"
        )

    def _step_migrate(self, state: State, interrupted: bool) -> None:
        run = state["run"]
        release = self._load(run["target"])
        if not run["pending"]:
            return
        expected = sorted(release.spec.migration.expected_heads)
        name = f"{self.env.name}-migrate"
        values = run["target"]["values"]
        job = self.host.inspect(name)
        if interrupted and job is None:
            if self._heads(release, values) != expected:
                raise StepFailed("migrate", "interrupted before the migration ran")
        else:
            # A migration still there from before is waited for, with nothing
            # started beside it.
            if job is None:
                # Read before the preparation command: what it writes counts.
                if "mark" not in run:
                    run["mark"] = self._positions(release)
                    self.journal.write(state)
                self._prerequisites(
                    release, values, job="prepare-db", network=self.env.network
                )
            self._migrate(release, values, job="migrate", network=self.env.network)
        if self._heads(release, values) != expected:
            raise StepFailed("migrate", "the database is not at the expected heads")

    def _step_start(self, state: State, interrupted: bool) -> None:
        run = state["run"]
        target = run["target"]
        release = self._load(target)
        keys = install.app_keys_of(release.spec)
        if keys is not None and run["kind"] != "go-back":
            # After the migration, which makes the table the key is recorded in.
            install.run_app_keys(
                self.host,
                release.image,
                keys,
                "create",
                "--if-absent",
                network=self.env.network,
                env_file=Path(self._env_file(release, target["values"], owner=True)),
            )
        self._start_web(release, target["slot"], target["env"], ready=False)

    def _step_ready(self, state: State, interrupted: bool) -> None:
        run = state["run"]
        release = self._load(run["target"])
        self._wait_healthy(
            release,
            self._web(run["target"]["slot"]),
            release.web_roles[0],
            self.env.ready_seconds,
        )
        web = {release.web_roles[0]: self._web(run["target"]["slot"])}
        if failed := self._check(release, web):
            raise StepFailed("ready", f"checks failed: {failed}")

    def _step_switch(self, state: State, interrupted: bool) -> None:
        run = state["run"]
        release = self._load(run["target"])
        if run["closed"] and not run["reopened_at"]:
            # Written BEFORE the app opens: from here a restore loses work.
            run["reopened_at"] = int(self.clock())
            state["restorable"]["reopened_at"] = run["reopened_at"]
            self.journal.write(state)
        self.host.route(self.env.ports[run["target"]["slot"]])
        self.host.remove_project(self._work, self._grace(release))
        self._start_workers(release, run["target"]["env"])

    def _step_watch(self, state: State, interrupted: bool) -> None:
        run = state["run"]
        release = self._load(run["target"])
        image = self._image_id(release)
        watched = [(self._web(run["target"]["slot"]), release.web_roles[0])]
        watched += [(self._work, role) for role in release.worker_roles]
        for project, role in watched[1:]:
            self._wait_healthy(release, project, role, self.env.ready_seconds)
        if failed := self._check(release, self._live(release, run["target"]["slot"])):
            raise StepFailed("watch", f"checks failed: {failed}")
        deadline = time.monotonic() + self.env.watch_seconds
        while True:
            for project, role in watched:
                if not self.host.healthy(
                    project, role, self._probe(release, role), image
                ):
                    raise StepFailed("watch", f"{role} became unhealthy")
            if time.monotonic() >= deadline:
                return
            time.sleep(min(2.0, max(0.1, deadline - time.monotonic())))

    def _step_finish(self, state: State, interrupted: bool) -> None:
        run = state["run"]
        old, new = run["old"], run["target"]
        if old:
            self.host.remove_project(
                self._web(old["slot"]), self._grace(self._load(old))
            )
        superseded = set(state.get("superseded", [])) - {new["image"]}
        previous = None
        if run["kind"] == "deploy":
            previous = state["previous"]
            if old and old["image"] != new["image"]:
                superseded.add(old["image"])
                previous = old
        # Only an open deploy can be undone by going back.
        confirm = None
        wait = run.get("confirm_seconds", 0)
        if run["kind"] == "deploy" and wait and not run["closed"] and previous:
            confirm = {"by": int(self.clock()) + wait, "image": new["image"]}
        # One write: a write that fails leaves the recorded state as it was.
        done = {
            **state,
            "confirm": confirm,
            "installing": False,
            "current": new,
            "previous": previous,
            "superseded": sorted(superseded),
            "run": {
                **run,
                "status": "done",
                "stage": "done",
                "database": "changed" if run["pending"] else "unchanged",
            },
        }
        self.journal.write(done)
        state.update(done)
        with suppress(OSError):  # an open mark only keeps longer
            self._keep(state["run"])
        self.journal.note(run["kind"], image=new["image"], outcome="done")
        with suppress(DeploymentFoundationError, OSError):
            self._drop_old_failed()

    # ── going back by itself ──
    def _changed(self, run: State, release: Release) -> str:
        """`unchanged`, `changed` (by this deploy) or `cannot_tell`.

        A closed app has no other writer, so a write after the migration job
        started is this deploy's. An open one does, and Postgres cannot say
        whose a commit was.
        """
        if not run["pending"]:
            return "unchanged"
        try:
            if (
                self._heads(release, run["target"]["values"]) != run["heads"]
                or _digest(self.host.schema()) != run["schema"]
            ):
                return "changed"
            if "mark" in run and self._written_since(release, run["mark"]):
                return "changed" if run["closed"] else "cannot_tell"
        except (DeploymentFoundationError, OSError):
            return "cannot_tell"
        return "unchanged"

    def _sequences(self, source: Any) -> str:
        return _digest(
            self.host.psql(
                "SELECT schemaname, sequencename, last_value FROM pg_sequences "
                "ORDER BY 1, 2",
                database=source.database,
                container=source.container,
                user=source.user,
            )
        )

    def _positions(self, release: Release) -> list[State]:
        """Taken just before the migration job: where each database stood.

        Read from a snapshot, so that looking writes nothing.
        """
        return [
            {
                "xid": int(
                    self.host.psql(
                        "SELECT pg_snapshot_xmax(pg_current_snapshot())",
                        container=source.container,
                        user=source.user,
                    )
                ),
                "sequences": self._sequences(source),
            }
            for _, source in database.datasets_of(self.env, release)
        ]

    def _written_since(self, release: Release, mark: list[State]) -> bool:
        """Whether anything may have committed since the mark.

        Postgres does not say who committed, so every transaction on the server
        counts: unchanged means each one since the mark was rolled back, and
        none is still open.
        """
        sources = database.datasets_of(self.env, release)
        for (_, source), before in zip(sources, mark, strict=True):
            since = int(before["xid"])
            left = self.host.psql(
                "WITH now AS (SELECT pg_snapshot_xmax(pg_current_snapshot())"  # noqa: S608
                "::text::bigint AS x) "
                f"SELECT CASE WHEN x - {since} > {_MOST_TRANSACTIONS} THEN 1 ELSE "  # nosec B608
                f"(SELECT count(*) FROM generate_series({since}, x - 1) AS g "
                "WHERE pg_xact_status(g::text::xid8) IS DISTINCT FROM 'aborted') "
                "+ (SELECT count(*) FROM pg_stat_activity "
                "WHERE backend_xid IS NOT NULL) END FROM now",
                container=source.container,
                user=source.user,
            )
            if int(left) or self._sequences(source) != before["sequences"]:
                return True
        return False

    def _recover(self, state: State, reason: str) -> State:
        run = state["run"]
        run["recovering"] = reason
        self.journal.write(state)
        self.hook("recover", "start")
        step = run["step"]
        status, data = "failed", "unchanged"
        if step == "check" or (step in BEFORE_MIGRATE and not run["closed"]):
            pass  # nothing was touched
        elif step in BEFORE_MIGRATE or run["kind"] == "go-back":
            self._back_to_old(run)
        else:
            if run["pending"]:
                self._stop_job(f"{self.env.name}-prepare-db")
                self._stop_job(f"{self.env.name}-migrate")
            data = self._changed(run, self._load(run["target"]))
            # Closed, the old version opens only on a database shown unchanged.
            if run["closed"] and data != "unchanged":
                release = self._load(run["target"])
                self.host.route(None)
                self.host.remove_project(
                    self._web(run["target"]["slot"]), self._grace(release)
                )
                self.host.remove_project(self._work, self._grace(release))
                status = "needs-choice"
            else:
                self._back_to_old(run)
        if broken := run.get("old_version_fails"):
            reason += f"; the old version fails its checks: {broken}"
        if data == "cannot_tell":
            reason += (
                "; cannot tell whether the database changed: keep to the previous "
                "image and do not restore"
            )
        run.update(status=status, database=data, recovering=None, reason=reason)
        if data == "changed":
            # The version before last never ran on this database.
            state["previous"] = None
        self.journal.write(state)
        if status == "failed":
            with suppress(OSError):
                self._keep(run)
        self.journal.note(run["kind"], outcome=status, step=step, database=data)
        return _finish(state)

    def _back_to_old(self, run: State) -> None:
        old, new = run["old"], run["target"]
        release = self._load(new)
        if old is None:
            self.host.route(None)
            self.host.remove_project(self._web(new["slot"]), self._grace(release))
            self.host.remove_project(self._work, self._grace(release))
            return
        previous = self._load(old)
        self._start_web(previous, old["slot"], old["env"])
        self.host.route(self.env.ports[old["slot"]])
        if new["slot"] != old["slot"]:
            self.host.remove_project(self._web(new["slot"]), self._grace(release))
        # `up` leaves unchanged workers alone and replaces the new ones.
        self._start_workers(previous, old["env"])
        self._note_checks(run, previous, old["slot"])

    def _note_checks(self, run: State, release: Release, slot: int) -> None:
        """Healthy is not working: say so when the version gone back to fails."""
        try:
            for role in release.worker_roles:
                self._wait_healthy(release, self._work, role, self.env.ready_seconds)
        except StepFailed:
            run["old_version_fails"] = ["workers"]
            return
        run["old_version_fails"] = self._check(release, self._live(release, slot))

    # ── restore: into a new database, then swap names ──
    def _databases(self, source: BackupServer) -> set[str]:
        return set(
            self.host.psql(
                "SELECT datname FROM pg_database",
                container=source.container,
                user=source.user,
            ).split()
        )

    def _restore(self, state: State) -> State:
        run = state["run"]
        plan = run["restore"]
        if plan["step"] in ("numbers", "swap"):
            # The old database may have been opened since: shut and read again.
            plan["step"] = "shut"
        try:
            for step in RESTORE[RESTORE.index(plan["step"]) :]:
                self.hook(f"restore_{step}", "before")
                plan["step"] = step
                self.journal.write(state)
                self._say(step, "started")
                self.hook(f"restore_{step}", "start")
                getattr(self, f"_restore_{step}")(state)
                self.hook(f"restore_{step}", "done")
                self._say(step, "done")
        except Exception as error:
            reason = _reason(error)
            self._say(plan["step"], "failed")
            self.journal.note("restore", outcome="failed", step=plan["step"])
            if plan["step"] == "load":
                # Nothing was touched: drop the copy and forget this attempt.
                with suppress(DeploymentFoundationError, OSError):
                    for source, entry in self._restoring(run):
                        self.host.psql(
                            f"DROP DATABASE IF EXISTS {entry['new']}",
                            container=source.container,
                            user=source.user,
                        )
                before = run["before"]
                state["run"] = before
                if not before or before["status"] != "needs-choice":
                    with suppress(OSError):
                        self._keep(run)
                if before:
                    before["reason"] = reason
                self.journal.write(state)
                waiting = before and before["status"] == "needs-choice"
                return _finish(state, "needs_choice" if waiting else "failed_unchanged")
            run["reason"] = reason  # `resume` continues the swap or the reopen
            self.journal.write(state)
            return _finish(state, "abandoned")
        return _finish(state)

    def _restore_shut(self, state: State) -> None:
        release = self._load(state["run"]["target"])
        self.host.route(None)
        for project in (self._web(0), self._web(1), self._work):
            self.host.stop_project(project, self._grace(release))

    def _restoring(self, run: State) -> list[tuple[BackupServer, State]]:
        release = self._load(run["target"])
        sources = {d.code: s for d, s in database.datasets_of(self.env, release)}
        return [(sources[e["code"]], e) for e in run["restore"]["databases"]]

    def _restore_load(self, state: State) -> None:
        for source, entry in self._restoring(state["run"]):
            database.restore_into(
                self.host,
                source,
                Path(entry["backup"]),
                entry["new"],
                seconds=self.env.backup_seconds,
            )

    def _key_folder(self) -> Path:
        return Path(self.env.app_key_dir or f"{APP_KEY_ROOT}/{self.env.product}")

    def _restore_numbers(self, state: State) -> None:
        """The highest numbers of the database about to be replaced, read while
        it is shut (D-1795). What can't be read never stops the restore: the
        app then jumps further."""
        series: list[dict[str, Any]] = []
        tables = unread = came = False
        tag = ""  # of the database put back, the one with the app's keys
        for source, entry in self._restoring(state["run"]):
            on = {"container": source.container, "user": source.user}
            try:
                # after a swap that stopped half way the old one is `failed`
                old, new = entry["failed"], source.database
                if old not in self._databases(source):
                    old, new = source.database, entry["new"]
                # a restore killed while refusing connections left them shut
                self._allow_connections(source, True, old, new)
                ask = partial(self.host.psql, database=old, **on)
                found = read_counters(ask)
                came = came_from_unread(ask) or came
                if (source.container, source.database) == (
                    self.env.db_container,
                    self.env.db_name,
                ):
                    tag = database_tag(partial(self.host.psql, database=new, **on))
            except (DeploymentFoundationError, OSError, ValueError):
                unread = True
                continue
            if found is not None:
                tables = True
                series += found
        folder = self._key_folder()
        # what an unread restore forgot, this database never knew
        read_for = tag if tables and not unread and not came else ""
        written = write_restore_numbers(folder, series, read_for=read_for)
        self.journal.note("restore_numbers", read=bool(read_for), written=written)

    def _restore_mark(self) -> None:
        """Before the older data is in place, so before the app starts again."""
        folder = self._key_folder()
        written = write_restore_mark(folder)
        self.journal.note("restore_mark", written=written, folder=str(folder))

    def _restore_swap(self, state: State) -> None:
        """Each database on its own; a repeat after a crash finishes the rest.

        New connections are refused before the old ones are ended, so a client
        that reconnects at once cannot keep the name busy.
        """
        self._restore_mark()
        for source, entry in self._restoring(state["run"]):
            live, new, failed = source.database, entry["new"], entry["failed"]
            on = {"container": source.container, "user": source.user}
            found = self._databases(source)
            try:
                if not (new not in found and failed in found and live in found):
                    self._rename_in(live, new, failed, on)
            finally:
                self._allow_connections(source, True, live, new, failed)

    def _allow_connections(self, source: Any, allow: bool, *names: str) -> None:
        for name in names:
            if name in self._databases(source):
                self.host.psql(
                    f"ALTER DATABASE {name} ALLOW_CONNECTIONS {str(allow).lower()}",
                    container=source.container,
                    user=source.user,
                )

    def _rename_in(self, live: str, new: str, failed: str, on: State) -> None:
        for name in (live, new):
            self.host.psql(f"ALTER DATABASE {name} ALLOW_CONNECTIONS false", **on)
        self.hook("restore", "refusing")
        for attempt in range(1, _SWAP_TRIES + 1):
            # A session ends a moment after it is told to; the rename waits.
            self.host.psql(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "  # noqa: S608  # nosec B608
                f"WHERE datname IN ('{live}', '{new}') "
                "AND pid <> pg_backend_pid()",
                **on,
            )
            try:
                self.host.psql(
                    f"ALTER DATABASE {live} RENAME TO {failed};\n"
                    f"ALTER DATABASE {new} RENAME TO {live};\n",
                    one_transaction=True,
                    **on,
                )
                break
            except StepFailed:
                if attempt == _SWAP_TRIES:
                    raise
                time.sleep(1)
        self.hook("restore", "renamed")

    def _restore_reopen(self, state: State) -> None:
        old = state["run"]["old"]
        release = self._load(old)
        for project in (self._web(0), self._web(1), self._work):
            self.host.remove_project(project, self._grace(release))
        self._restore_pause(state["run"], release, old)
        self._start_web(release, old["slot"], old["env"])
        self.host.route(self.env.ports[old["slot"]])
        self._start_workers(release, old["env"])
        self._note_checks(state["run"], release, old["slot"])

    def _restore_pause(self, run: State, release: Any, old: State) -> None:
        """Before the app opens: outside work waits and every sign-in ends
        (D-1558, D-1582). Safe to repeat for the same backup."""
        keys = install.app_keys_of(release.spec)
        if keys is None:
            return
        backups = [run["backup"], *run["others"]]
        manifests = [database.require_readable(Path(b)) for b in backups]
        if not any(manifest["app_key_ids"] for manifest in manifests):
            return  # from before the first key: the next start records one
        epoch = min(int(manifest["created_at_epoch"]) for manifest in manifests)
        install.run_app_keys(
            self.host,
            release.image,
            keys,
            "pause",
            "--backup-time",
            time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(epoch)),
            network=self.env.network,
            env_file=Path(self._env_file(release, old["values"], owner=True)),
        )

    def _restore_record(self, state: State) -> None:
        run = state["run"]
        state["current"] = run["old"]
        state["previous"] = None
        state["restorable"] = None
        state["superseded"] = sorted(
            set(state.get("superseded", [])) - {run["old"]["image"]}
        )
        if broken := run.get("old_version_fails"):
            run["reason"] = f"the restored version fails its checks: {broken}"
        run.update(status="restored", database="changed")
        self.journal.write(state)
        self.journal.note("restore", outcome="restored")
        with suppress(DeploymentFoundationError, OSError):
            self._keep(run)
            self._drop_old_failed()

    def _keep(self, held: Mapping[str, Any], *, unfinished: bool = False) -> None:
        """Keep the runs of a deploy or restore while it may still need them."""
        if held.get("backup"):
            until = self.clock() + self.env.keep_backup_days * 86400
            database.keep(
                [held["backup"], *held.get("others", [])],
                None if unfinished else until,
            )

    def _drop_old_failed(self) -> None:
        limit = self.clock() - self.env.keep_failed_days * 86400
        main = (self.env.db_container, self.env.db_name, self.env.db_user)
        for container, database_name, user in (main, *self.env.datasets.values()):
            source = BackupServer(
                container=container, database=database_name, user=user
            )
            prefix = f"{database_name}_failed_"
            kept = sorted(
                (int(name.removeprefix(prefix)), name)
                for name in self._databases(source)
                if name.startswith(prefix) and name.removeprefix(prefix).isdigit()
            )
            over = len(kept) - self.env.keep_failed_count
            for number, (stamp, name) in enumerate(kept):
                if number < over or stamp < limit:
                    self.host.psql(
                        f"DROP DATABASE {name}", container=container, user=user
                    )


@contextmanager
def _exclusive(path: Path) -> Iterator[None]:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _record(
    release: Release,
    slot: int,
    values: Mapping[str, str],
    env_file: str,
    *,
    closed: bool,
) -> State:
    return {
        "image": release.image,
        "source_commit": release.source_commit,
        "slot": slot,
        "values": dict(values),
        "env": env_file,
        "closed": closed,
    }


def _run(kind: str, **facts: Any) -> State:
    return {
        "id": uuid.uuid4().hex[:12],
        "kind": kind,
        "status": "running",
        "stage": "start",
        "backup": "",
        "schema": "",
        "reopened_at": None,
        "recovering": None,
        "reason": "",
        "database": "unchanged",
        **facts,
    }


def _limits(release: Release) -> list[str]:
    """Jobs run in the web role's envelope."""
    return job_limits(release.spec.role(release.web_roles[0]))


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _reason(error: Exception) -> str:
    """Our own refusals say what; anything else is named by type only."""
    if isinstance(error, DeploymentFoundationError):
        return str(error)
    if isinstance(error, OSError):
        return f"{type(error).__name__}: {error.strerror}"
    return type(error).__name__


def _running(state: State) -> str:
    """The image serving now; empty when none, or when the app is closed."""
    run = state["run"]
    if run and run["status"] in ("needs-choice", "restoring"):
        return ""
    current = state["current"]
    return str(current["image"]) if current else ""


def _result(run: State) -> str:
    if run["status"] in ("done", "restored"):
        return "succeeded"
    if run["status"] == "needs-choice":
        return "needs_choice"
    if run["status"] != "failed":
        return "abandoned"  # unfinished: `resume` continues it
    untouched = (*BEFORE_MIGRATE, "migrate")
    if run["database"] == "unchanged" and run["step"] in untouched:
        return "failed_unchanged"
    return "went_back"


def _loses(state: State) -> str:
    since = (state.get("restorable") or {}).get("backup_at")
    if not since:
        return "loses the work since the backup"
    when = time.strftime("%Y-%m-%d %H:%M:%SZ", time.gmtime(since))
    return f"loses the work since {when}"


def _finish(state: State, result: str = "") -> State:
    """The finish report. No tool output, value or secret is ever in it."""
    run = state["run"]
    kept = state.get("restorable") or {}
    return {
        **({"backup_files": kept["files"]} if kept.get("files") else {}),
        "result": result or (_result(run) if run else "succeeded"),
        # True unless shown unchanged; `database` says which of the three.
        "database_changed": bool(run) and run["database"] != "unchanged",
        "database": run["database"] if run else "unchanged",
        "restore_loses_work_since": kept.get("backup_at"),
        "running_image": _running(state),
        "backup_ref": database.ref(kept["backup"]) if kept else "",
        "backup_at": kept.get("backup_at"),
        "reopened_at": kept.get("reopened_at"),
        "confirm_by": (state.get("confirm") or {}).get("by"),
    }


def _refused(state: State, code: str) -> State:
    return {
        **_finish(state, "refused"),
        "database_changed": False,
        "database": "unchanged",
        "confirm_by": None,
        "code": code,
    }
