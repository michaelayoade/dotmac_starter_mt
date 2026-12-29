"""The one place that uses the shared backup, and restores its runs.

Folder, locks, holds, format and capture are `dataset_backup`'s. Here: which
datasets an environment has, and putting a run into a new database (the trial's
throwaway one, or the one a restore swaps in).

Not yet: a second copy and clean-up after a deploy's own run (the scheduled
backup does both), and protecting the run a failed deploy may still need from
that clean-up.
"""

from __future__ import annotations

import gzip
import json
import os
import re
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

from .. import dataset_backup as capture
from .. import dataset_rehearsal
from ..errors import PreconditionFailed, StepFailed
from ..spec import BackupDataset, BackupServer
from .config import Environment, Server
from .host import Host
from .release import Release


def datasets_of(
    env: Environment, release: Release
) -> list[tuple[BackupDataset, BackupServer]]:
    """What is backed up before a change and restored together.

    The first is `[database]`, the one migrations run on; every other one has a
    `[datasets.<code>]` table. Datasets with `before_deploy = false` are left to
    the scheduled backup.
    """
    wanted = [
        d
        for d in release.spec.backup_datasets
        if d.before_deploy is not False and d.kind != "volume"
    ]
    main = [d for d in wanted if d.code not in env.datasets]
    if len(main) != 1 or any(
        d.kind != "postgres" or d.externally_executed for d in wanted
    ):
        raise PreconditionFailed(
            "one PostgreSQL dataset is [database]; every other one needs a "
            "[datasets.<code>] table on this server",
            code="dataset",
        )
    found = []
    for dataset in (*main, *(d for d in wanted if d is not main[0])):
        container, name, user = env.datasets.get(
            dataset.code, (env.db_container, env.db_name, env.db_user)
        )
        declared = dataset.server
        here = (
            replace(declared, container=container, database=name, user=user)
            if declared
            else BackupServer(container=container, database=name, user=user)
        )
        found.append((dataset, here))
    return found


@contextmanager
def before_change(
    env: Environment,
    server: Server,
    release: Release,
    *,
    clock: Callable[[], float],
    files_judged: bool = False,
) -> Iterator[list[str]]:
    """A run of every dataset, in `datasets_of` order, locked until the block
    ends. A held run refuses."""
    pairs = datasets_of(env, release)
    while True:
        context = capture.capture_before_change(
            product=env.product,
            environment=env.name,
            datasets=release.spec.backup_datasets,
            servers={d.code: s for d, s in pairs},
            docker=capture.Docker(server.docker),
            root=server.backup_root,
            timeout_seconds=env.backup_seconds,
            lock_wait_seconds=env.backup_seconds,
            reserve_bytes=env.reserve_bytes,
            clock=clock,
            files_judged=files_judged,
        )
        try:
            runs = context.__enter__()
            break
        except StepFailed as error:
            if "already exist" not in str(error):
                raise
            time.sleep(1)  # two runs within one second
    try:
        paths = {r.manifest["dataset"]: r.manifest_path for r in runs}
        for path in paths.values():
            require_readable(path)
        yield [str(paths[d.code]) for d, _ in pairs]
    finally:
        context.__exit__(None, None, None)


def files_said(manifests: list[str]) -> str:
    """The shared backup's sentence on files, for each run that has one."""
    said = []
    for manifest in manifests:
        path = Path(manifest)
        try:
            data = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            said.append(f"{ref(manifest)}: database only; files: not readable")
            continue
        if text := capture.files_sentence(data):
            said.append(f"{data['dataset']}: {text}")
    return "; ".join(said)


def rehearse_newest(
    env: Environment,
    server: Server,
    release: Release,
    *,
    clock: Callable[[], float],
    said: list[str] | None = None,
) -> str:
    """The shared backup's rehearsal of every dataset; "" when all are
    restorable, else why not. No key check is configured here."""
    worst = ""
    for dataset, source in datasets_of(env, release):
        result = dataset_rehearsal.rehearse(
            product=env.product,
            environment=env.name,
            dataset=dataset,
            server=source,
            docker=capture.Docker(server.docker),
            root=server.backup_root,
            timeout_seconds=env.backup_seconds,
            lock_wait_seconds=env.backup_seconds,
            clock=clock,
        )
        if said is not None and result.files:
            said.append(f"{dataset.code}: {result.files}")
        if result.outcome != dataset_rehearsal.RESTORABLE:
            worst = {
                dataset_rehearsal.DATA_ONLY: "secrets_not_recoverable",
                dataset_rehearsal.HELD: "backup_held",
            }.get(result.outcome, "rehearsal_failed")
    return worst


def keep(manifests: list[str], until: float | None) -> None:
    """Mark runs as needed, so that the nightly clean-up leaves them."""
    for manifest in manifests:
        if Path(manifest).exists():
            capture.keep_run(Path(manifest), until)


def ref(manifest: str) -> str:
    return Path(manifest).name.removesuffix(capture.MANIFEST_SUFFIX)


def require_readable(manifest: Path) -> dict:
    if problems := capture.verify_run(manifest):
        raise PreconditionFailed(
            f"the backup {manifest.name} is not usable: {'; '.join(problems)}",
            code="backup_unreadable",
        )
    return json.loads(manifest.read_text("utf-8"))


def _files(manifest_path: Path, manifest: dict) -> dict[str, Path]:
    return {a["role"]: manifest_path.parent / a["file"] for a in manifest["artifacts"]}


def _tool(host: Host, what: str, argv: list[str], stdin: Path, seconds: int) -> str:
    docker = capture.Docker(host.server.docker)
    found = bytearray()
    fd = os.open(host.log, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    with os.fdopen(fd, "ab") as log:
        try:
            docker.run(
                argv,
                what=what,
                log=log,
                seconds=seconds,
                stdin=stdin,
                sink=found.extend,
            )
        except capture._ToolFailed as error:
            raise StepFailed("restore", f"{error.what} exited {error.code}") from None
    return found.decode("utf-8", "replace")


def load_globals(host: Host, server: BackupServer, manifest_path: Path) -> None:
    """The roles, into an empty throwaway server."""
    manifest = require_readable(manifest_path)
    with gzip.open(
        _files(manifest_path, manifest)["globals"], "rt", encoding="utf-8"
    ) as packed:
        script = "".join(capture.without_own_role(packed, server.user))
    host.psql(script, container=server.container)


def restore_into(
    host: Host,
    server: BackupServer,
    manifest_path: Path,
    database: str,
    *,
    seconds: int,
) -> None:
    """Restore under the dataset lock, so nothing removes the run meanwhile."""
    with capture.dataset_lock(manifest_path.parent, wait_seconds=seconds):
        _restore_into(host, server, manifest_path, database, seconds=seconds)


def _restore_into(
    host: Host,
    server: BackupServer,
    manifest_path: Path,
    database: str,
    *,
    seconds: int,
) -> None:
    """Create `database`, fill it from the backup, and compare its rights."""
    manifest = require_readable(manifest_path)
    files = _files(manifest_path, manifest)
    original = manifest["database"]
    docker = capture.Docker(host.server.docker)

    def inside(*command: str) -> list[str]:
        return docker.inside(server, seconds, *command)

    # The database's own properties (encoding, owner, grants, settings) as
    # pg_restore would write them, renamed to the new database.
    script = _tool(
        host,
        "reading the dump",
        inside("pg_restore", "--create", "--schema-only", "-f", "-"),
        files["dump"],
        seconds,
    )
    named = re.compile(rf'\bDATABASE "?{re.escape(original)}"?(?=[ ;])')
    head = script.split("\\connect", 1)[0]
    properties = [
        statement
        for statement in re.findall(r"^[A-Z][^\n]*;$", script, re.M)
        if named.search(statement)
        and statement.startswith(("GRANT ", "REVOKE ", "ALTER "))
    ]
    create = next(
        (
            line
            for line in head.splitlines()
            if line.startswith("CREATE DATABASE ") and named.search(line)
        ),
        "",
    )
    if not create:
        raise StepFailed("restore", "the dump does not describe its database")
    if database != original and host.psql(
        f"SELECT 1 FROM pg_database WHERE datname = '{database}'",  # noqa: S608  # nosec B608
        container=server.container,
    ):
        host.psql(f"DROP DATABASE {database}", container=server.container)
    exists = host.psql(
        f"SELECT 1 FROM pg_database WHERE datname = '{database}'",  # noqa: S608  # nosec B608
        container=server.container,
    )
    if not exists:
        host.psql(named.sub(f"DATABASE {database}", create), container=server.container)
    _tool(
        host,
        "restoring the database",
        inside("pg_restore", "--exit-on-error", "-U", server.user, "-d", database),
        files["dump"],
        seconds,
    )
    if properties:
        host.psql(
            "\n".join(named.sub(f"DATABASE {database}", p) for p in properties),
            container=server.container,
        )
    compare(host, server, manifest_path, database, seconds=seconds)


def compare(
    host: Host,
    server: BackupServer,
    manifest_path: Path,
    database: str,
    *,
    seconds: int,
) -> None:
    """Rights, owners, policies and heads as at capture.

    Roles and memberships belong to the whole server, which a restore of one
    database does not rewind, so they are not compared.
    """
    manifest = json.loads(manifest_path.read_text("utf-8"))
    with gzip.open(
        _files(manifest_path, manifest)["catalogue"], "rt", encoding="utf-8"
    ) as packed:
        taken = set(packed.read().split("\n"))
    target = BackupServer(
        container=server.container,
        database=database,
        user=server.user,
        os_user=server.os_user,
    )
    fd = os.open(host.log, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    with os.fdopen(fd, "ab") as log:
        try:
            restored = set(
                capture._catalogue(
                    capture.Docker(host.server.docker), target, log, seconds
                )
            )
        except capture._ToolFailed as error:
            raise StepFailed("restore", f"{error.what} exited {error.code}") from None
        shared = ("role|", "member|")
        missing = {line for line in taken - restored if not line.startswith(shared)}
        extra = {line for line in restored - taken if not line.startswith(shared)}
        if missing or extra:
            log.write(
                "".join(
                    [f"- {line}\n" for line in sorted(missing)]
                    + [f"+ {line}\n" for line in sorted(extra)]
                ).encode()
            )
            raise StepFailed(
                "restore",
                f"rights differ from the backup: {len(missing)} missing, "
                f"{len(extra)} extra",
            )


def wait_ready(host: Host, server: BackupServer, seconds: int = 180) -> None:
    deadline = time.monotonic() + seconds
    while True:
        code, _ = host.docker(
            "waiting for the server",
            "exec",
            server.container,
            "pg_isready",
            "-h",
            "127.0.0.1",
            check=False,
        )
        if code == 0:
            return
        if time.monotonic() >= deadline:
            raise StepFailed("trial", "the throwaway database did not start")
        time.sleep(0.5)
