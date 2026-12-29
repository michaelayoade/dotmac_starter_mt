"""Restore a run: into a throwaway server to rehearse it, or onto a new one.

A rehearsal's server is made here, from the image the run records, with no
network, and is removed with its volume whatever happens, also after a stop
signal. A kill leaves it: the next backup run, rehearsal or health check removes
what carries this folder's rehearsal label, and nothing else.

A clean rehearsal makes a set `restorable` (ADR-0071, amendment of 2026-12-22);
nothing here says `proved`. Restorable means the stored secrets too. A missing
main key does not look like a failure in the running product, which falls back
to defaults, so the restored copy is searched for every value carrying a sealed
or encrypted marker, and the app's own program says whether the keys at hand
belong to this copy. This package holds no cryptography and opens no secret.

A held run is never called restorable and never chosen by itself: the newest run
without a hold is taken and the passed-over ones are named. A held run is used
only when named, with a reason, and both are written down.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import secrets
import shutil
import signal
import threading
import time
import uuid
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager, suppress
from dataclasses import dataclass, replace
from pathlib import Path
from typing import IO, Any, Final, Protocol

from . import backup_age, volume_backup
from . import dataset_backup as capture
from . import dataset_mongo as mongo
from .backup_offsite import MANIFEST_ROLE, Offsite
from .backup_order import (
    BackupOrder,
    claim_order,
    clear_doubt,
    mark_in_doubt,
    mark_spent,
)
from .dataset_backup import CLOCK_SKEW_SECONDS, DEFAULT_ROOT, Docker
from .errors import LockUnavailableError, PreconditionFailed, StepFailed
from .restore_numbers import (
    came_from_unread,
    database_tag,
    read_counters,
    write_restore_numbers,
)
from .spec import BackupDataset, BackupServer

REHEARSAL_SUFFIX: Final = ".rehearsal.json"
OPENED_SUFFIX: Final = ".offsite-rehearsal.json"

__all__ = [
    "DATA_ONLY",
    "FAILED",
    "HELD",
    "RESTORABLE",
    "AppKeyCheck",
    "Rehearsal",
    "Restored",
    "SecretKeyCheck",
    "remove_leftovers",
    "rehearse",
    "rehearse_offsite",
    "restore",
]

RESTORABLE: Final = "restorable"
#: The data came back; the stored secrets cannot be shown to be readable.
DATA_ONLY: Final = "secrets-not-recoverable"
FAILED: Final = "failed"
#: It restored, but the run was held when it was taken.
HELD: Final = "held"
_LABEL: Final = "dotmac.backup.rehearsal"
#: Where a copy fetched back from the second place is rehearsed.
FETCHED: Final = ".fetched"
_DOCKER_ROOT: Final = Path("/var/lib/docker")

# Every text and JSON column, so a secret is found wherever an app keeps it.
_MARKED_SQL: Final = r"""
WITH columns AS (
  SELECT format('%I.%I', n.nspname, c.relname) AS rel, a.attname AS col,
         format('%I.%I', rn.nspname, r.relname) AS declared
  FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid
  JOIN pg_namespace n ON n.oid = c.relnamespace
  JOIN pg_class r ON r.oid = coalesce(pg_partition_root(c.oid), c.oid)
  JOIN pg_namespace rn ON rn.oid = r.relnamespace
  JOIN pg_type t ON t.oid = a.atttypid
  WHERE c.relkind = 'r' AND a.attnum > 0 AND NOT a.attisdropped
    AND n.nspname <> 'information_schema' AND n.nspname !~ '^pg_'
    AND (t.typcategory = 'S' OR t.typname IN ('json', 'jsonb', '_text', '_varchar'))
)
SELECT concat_ws('|', declared, col, f.k, f.n) FROM columns,
LATERAL (SELECT (xpath('/row/k/text()', x))[1]::text AS k,
                (xpath('/row/n/text()', x))[1]::text AS n
  FROM unnest(xpath('//row', query_to_xml(format(
    $q$SELECT kind || ':' || id AS k, count(*) AS n FROM (
         SELECT CASE WHEN m[1] IS NOT NULL THEN 'sealed'
                     WHEN m[3] IS NOT NULL THEN 'bare' ELSE 'enc' END AS kind,
                coalesce(m[1], m[2], 'unnamed') AS id
         FROM ONLY %s, LATERAL regexp_matches(%I::text,
           '(?:^|["{,\[])(?:sealed:v1:([A-Za-z0-9._-]+):|enc:(?:([A-Za-z0-9._-]+):)?'
           || '|(gAAAA)[A-Za-z0-9_-]{60,})',
           'g') AS m) q GROUP BY 1$q$, rel, col), false, false, ''))) x) f;
"""

# A settings row declared secret whose value carries no marker.
_DECLARED_SQL: Final = r"""
SELECT format('%I.%I', table_schema, table_name) || '|' || (xpath('/row/n/text()',
  query_to_xml(format($q$SELECT count(*) AS n FROM %I.%I WHERE is_secret
     AND coalesce(value_text, '') <> ''
     AND value_text !~ '^(enc:|sealed:v1:)'$q$, table_schema, table_name),
     false, true, '')))[1]::text
FROM information_schema.columns WHERE column_name IN ('is_secret', 'value_text')
GROUP BY table_schema, table_name HAVING count(*) = 2;
"""


class SecretKeyCheck(Protocol):
    """Which main keys at hand belong to a restored database."""

    def passing_keys(
        self, *, docker: Docker, server: BackupServer, log: IO[bytes]
    ) -> frozenset[str]: ...


def _beside(
    docker: Docker,
    server: BackupServer,
    image: str,
    command: Sequence[str],
    *,
    url_scheme: str = "postgresql+psycopg",
    options: Sequence[str] = (),
) -> list[str]:
    """The app's image running one command next to a server: it joins that
    container's network, so it reaches the database over loopback."""
    url = f"{url_scheme}://{server.user}@127.0.0.1/{server.database}"
    return [
        docker.binary,
        "run",
        "--rm",
        "--pull",
        "never",
        "--network",
        f"container:{server.container}",
        *options,
        "-e",
        f"MIGRATION_DATABASE_URL={url}",
        "--entrypoint",
        command[0],
        image,
        *command[1:],
    ]


def _pause_outside_work(
    docker: Docker,
    server: BackupServer,
    image: str,
    log: IO[bytes],
    seconds: int,
    backup_epoch: int,
    key_dir: Path | None = None,
) -> None:
    """So a restored app sends nothing from an old state (`dotmac-app-key pause`,
    undone by a person with `confirm-restore`). The backup's time also ends
    every sign-in (D-1582)."""
    backup = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(backup_epoch))
    command = ("dotmac-app-key", "pause", "--backup-time", backup)
    options: tuple[str, ...] = ()
    if key_dir is not None and (key_dir / "web").is_dir():
        # it reads the numbers file there, and counts the restore in it
        options = (
            "--user",
            "0:0",
            "-v",
            f"{(key_dir / 'web').resolve()}:/keys/web",
            "-e",
            "DOTMAC_APP_KEY_DIR=/keys",
        )
    try:
        docker.output(
            _beside(docker, server, image, command, options=options),
            what="pausing outside work",
            log=log,
            seconds=seconds,
        )
    except capture._ToolFailed as error:
        raise StepFailed(
            "restore",
            f"outside work could not be paused (exit {error.code}; see restore.log). "
            "The data is restored but no password was set: do not start the app",
        ) from None


@dataclass(frozen=True, slots=True)
class AppKeyCheck:
    """The app's own image runs its own check beside the restored copy.

    It joins the rehearsal server's network namespace, which has loopback only,
    so it reaches that database and nothing else. `key_dir` holds the key files,
    restored from the separately kept copy; it is mounted read-only.
    """

    image: str
    key_dir: Path
    url_scheme: str = "postgresql+psycopg"
    timeout_seconds: int = 600

    def passing_keys(
        self, *, docker: Docker, server: BackupServer, log: IO[bytes]
    ) -> frozenset[str]:
        argv = _beside(
            docker,
            server,
            self.image,
            server.key_check,
            url_scheme=self.url_scheme,
            options=(
                "-v",
                f"{self.key_dir.resolve()}:/keys:ro",
                "-e",
                "DOTMAC_APP_KEY_DIR=/keys",
            ),
        )
        try:
            said = docker.output(
                argv,
                what="the app's key check",
                log=log,
                seconds=self.timeout_seconds,
            )
        except capture._ToolFailed:
            return frozenset()
        found = re.search(r"keys pass: (.+)", said)
        ids = found.group(1).split(",") if found else []
        return frozenset(i.strip() for i in ids)


@dataclass(frozen=True, slots=True)
class Rehearsal:
    manifest_path: Path
    outcome: str
    problems: tuple[str, ...]
    at_epoch: int
    #: Newer runs that were held and therefore not taken.
    passed_over: tuple[str, ...] = ()
    #: False when the engine's dump is not a picture of one moment (MongoDB).
    one_moment: bool = True
    #: What the run says of the files its database records.
    files: str = ""


@dataclass(frozen=True, slots=True)
class Restored:
    #: Dataset code to the run it came from.
    runs: dict[str, Path]
    #: Login roles that got a new password, and the file each is in.
    passwords: dict[str, Path]
    #: Dataset code to the newer held runs that were not taken.
    passed_over: dict[str, tuple[str, ...]]
    #: Dataset code to whether outside work was paused; False: no app keys.
    paused: dict[str, bool]


def _label(folder: Path) -> str:
    return f"{_LABEL}={folder.resolve()}"


def remove_leftovers(
    docker: Docker, folder: Path, log: IO[bytes], *, locked: bool = True
) -> int:
    """Remove this folder's rehearsal servers. A killed rehearsal leaves a
    readable copy of live data. With `locked` false, take the folder's lock and
    do nothing while a rehearsal holds it."""
    if not locked:
        try:
            with capture.dataset_lock(folder):
                return remove_leftovers(docker, folder, log)
        except LockUnavailableError:
            return 0
    try:
        found = docker.output(
            [docker.binary, "ps", "-a", "-q", "--filter", f"label={_label(folder)}"],
            what="listing earlier rehearsals",
            log=log,
            seconds=60,
        ).split()
        for container in found:
            docker.output(
                [docker.binary, "rm", "-f", "-v", container],
                what="removing a rehearsal server",
                log=log,
                seconds=120,
            )
    except capture._ToolFailed as error:
        raise StepFailed(
            "rehearse",
            f"{error.what} failed: a copy of the data may still be running",
        ) from None
    return len(found)


@contextmanager
def _stops_cleanly() -> Iterator[None]:
    """A stop signal becomes a normal exit, so the clean-up runs."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def stop(number: int, _frame: object) -> None:
        raise SystemExit(128 + number)

    before = {n: signal.signal(n, stop) for n in (signal.SIGTERM, signal.SIGHUP)}
    try:
        yield
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)


def _stem(name: str) -> str:
    return name.removesuffix(capture.MANIFEST_SUFFIX)


def _choose(
    runs: Iterable[tuple[str, Mapping[str, Any]]],
    wanted: str | None,
    held_reason: str,
    by: str,
) -> tuple[str, tuple[str, ...]]:
    """(the manifest to use, the newer held ones passed over). `runs` is
    (manifest file name, manifest), in any order."""
    ordered = sorted(
        runs, key=lambda run: (run[1]["sequence"], run[1]["created_at_epoch"])
    )
    if not ordered:
        raise PreconditionFailed("there is no complete run")
    listed = ", ".join(
        f"{_stem(name)}{' (held)' if data['holds'] else ''}" for name, data in ordered
    )
    if wanted:
        for name, data in ordered:
            if _stem(name) == _stem(wanted):
                if data["holds"] and not (held_reason.strip() and by):
                    raise PreconditionFailed(
                        f"{_stem(name)} is held: {data['holds']}; using it needs a "
                        "stated reason"
                    )
                return name, ()
        raise PreconditionFailed(f"there is no run {wanted!r}; there are: {listed}")
    passed: list[str] = []
    for name, data in reversed(ordered):
        if not data["holds"]:
            return name, tuple(passed)
        passed.append(_stem(name))
    raise PreconditionFailed(
        f"every run is held, so none is taken by itself; name one: {listed}"
    )


def _load(manifest_path: Path, now: float) -> tuple[dict[str, Any], dict[str, Path]]:
    if damaged := capture.verify_run(manifest_path):
        raise StepFailed("restore", "; ".join(damaged))
    manifest = json.loads(manifest_path.read_text("utf-8"))
    if manifest["created_at_epoch"] > now + CLOCK_SKEW_SECONDS:
        raise StepFailed(
            "restore", "the run is dated in the future; a clock was wrong when it ran"
        )
    files = {a["role"]: manifest_path.parent / a["file"] for a in manifest["artifacts"]}
    return manifest, files


_ROLE: Final = r'("(?:[^"]|"")+"|[^\s;"]+)'
_CREATES: Final = re.compile(rf"CREATE ROLE {_ROLE};")
_ALTERS: Final = re.compile(rf"ALTER ROLE {_ROLE} ")
#: A membership (group, member), and a server setting granted to a role.
_MEMBERS: Final = re.compile(rf"GRANT {_ROLE} TO {_ROLE}[ ;]")
_PARAMETER: Final = re.compile(rf"GRANT .+ ON PARAMETER .+ TO {_ROLE}[ ;]")


def _psql_value(value: str) -> str:
    """One argument of psql's `\\set`, read back exactly by `:'name'`."""
    escaped = value.replace("\\", "\\\\").replace("'", "\\'")
    return f"'{escaped}'"


# Adds the mark unless that very line is there, keeping what the comment says.
_MARK_ROLE_SQL: Final = (
    "SELECT format('COMMENT ON ROLE %I IS %L', rolname, concat_ws(chr(10), "
    "shobj_description(oid, 'pg_authid'), :'mark')) FROM pg_roles "
    "WHERE rolname = :'role' AND strpos(chr(10) || coalesce(shobj_description("
    "oid, 'pg_authid'), '') || chr(10), chr(10) || :'mark' || chr(10)) = 0 "
    "\\gexec"
)

_ROLE_COMMENTS_SQL: Final = (
    "SELECT r.rolname || chr(9) || said FROM pg_roles r, unnest(string_to_array("
    "shobj_description(r.oid, 'pg_authid'), chr(10))) AS said"
)


def _mark(product: str, environment: str, manifest: Mapping[str, Any]) -> str:
    """The line a restore leaves in the comment of every role of its run: the
    product, the environment and the database server that was backed up, so that
    one dataset or a newer run of it still knows the roles as its own."""
    return f"dotmac-restore:{product}:{environment}:{manifest['system_identifier']}"


def _unquoted(name: str) -> str:
    return name[1:-1].replace('""', '"') if name.startswith('"') else name


def _apply(
    manifest: dict[str, Any],
    files: dict[str, Path],
    docker: Docker,
    target: BackupServer,
    log: IO[bytes],
    seconds: int,
    scratch: Path,
    *,
    replace_empty: bool = False,
    existing: frozenset[str] = frozenset(),
    untouched: frozenset[str] = frozenset(),
    mark: str = "",
) -> None:
    """Globals, then the database, stopping at the first error. Used alike by
    a rehearsal and a real restore."""
    admin, database = manifest["administrator"], manifest["database"]
    created: list[str] = []
    scratch.unlink(missing_ok=True)
    try:
        with (
            gzip.open(files["globals"], "rt", encoding="utf-8") as packed,
            capture._private_file(scratch) as plain,
        ):
            for line in capture.without_own_role(packed, admin):
                made = _CREATES.match(line)
                if made:
                    created.append(_unquoted(made[1]))
                    if created[-1] in existing:
                        continue
                altered = _ALTERS.match(line)
                if altered and _unquoted(altered[1]) in untouched:
                    continue
                # Nor are its memberships and settings rights: `_check_roles`
                # saw that it already holds what the run would give it.
                gains = _MEMBERS.match(line) or _PARAMETER.match(line)
                if gains and _unquoted(gains[gains.lastindex or 1]) in untouched:
                    continue
                plain.write(line.encode())
            # Last, so a comment the source gave a role is kept above the mark.
            for role in created if mark else ():
                plain.write(
                    (
                        f"\\set mark {_psql_value(mark)}\n"
                        f"\\set role {_psql_value(role)}\n{_MARK_ROLE_SQL}\n"
                    ).encode()
                )
        psql = ("psql", "-X", "-q", "-v", "ON_ERROR_STOP=1", "--no-password")
        # All the roles or none, each with its mark: a repeat finds no half.
        whole = ("--single-transaction", "-f", "-")
        docker.run(
            docker.inside(
                target, seconds, *psql, *whole, "-U", admin, "-d", "postgres"
            ),
            what="restoring the globals",
            log=log,
            seconds=seconds,
            stdin=scratch,
        )
        create = [] if database == "postgres" else ["--create"]
        if create and replace_empty:
            # Only ever for a database just seen to hold nothing.
            create = ["--clean", "--if-exists", "--create"]
        docker.run(
            docker.inside(
                target,
                seconds,
                "pg_restore",
                *create,
                "--exit-on-error",
                "--no-password",
                "-U",
                admin,
                "-d",
                "postgres",
            ),
            what="restoring the database",
            log=log,
            seconds=seconds,
            stdin=files["dump"],
        )
    finally:
        scratch.unlink(missing_ok=True)


def _compare(
    manifest: dict[str, Any],
    files: dict[str, Path],
    docker: Docker,
    target: BackupServer,
    log: IO[bytes],
    seconds: int,
    *,
    other_roles_allowed: bool = False,
) -> list[str]:
    problems = []
    with gzip.open(files["catalogue"], "rt", encoding="utf-8") as packed:
        taken = set(packed.read().split("\n"))
    restored = set(capture._catalogue(docker, target, log, seconds))
    missing, extra = taken - restored, restored - taken
    if other_roles_allowed:
        # Roles belong to the whole server, which may hold other databases.
        extra = {
            line
            for line in extra
            if not line.startswith(("role|", "member|", "setting|"))
        }
    if missing or extra:
        for sign, lines in (("-", missing), ("+", extra)):
            text = "".join(f"{sign} {line}\n" for line in sorted(lines))
            log.write(text.encode())
        problems.append(
            f"roles or rights differ: {len(missing)} missing and "
            f"{len(extra)} extra; see the log"
        )
    rows = capture._rows(docker, target, log, seconds)
    lost = sorted(
        table
        for table, count in manifest["rows"].items()
        if count and not rows.get(table)
    )
    if empty := capture._empty_tables(docker, target, log, seconds):
        lost = sorted({*lost, *empty})
    if lost:
        problems.append(f"table(s) {lost} hold no row after the restore")
    return problems


def _secret_problems(
    manifest: dict[str, Any],
    docker: Docker,
    target: BackupServer,
    log: IO[bytes],
    seconds: int,
    key_check: SecretKeyCheck | None,
) -> list[str]:
    def rows(sql: str, what: str) -> list[list[str]]:
        text = docker.query(target, sql, what=what, log=log, seconds=seconds)
        return [line.split("|") for line in text.split("\n") if line]

    problems = [
        f"{table}: {count} declared secret(s) stored without a marker"
        for table, count in rows(_DECLARED_SQL, "reading the declared secrets")
        if int(count)
    ]
    found = rows(_MARKED_SQL, "searching for stored secrets")
    keys = set(manifest["app_key_ids"])
    if not found and not keys:
        return problems
    passing = (
        key_check.passing_keys(docker=docker, server=target, log=log)
        if key_check is not None and keys
        else frozenset()
    )
    undeclared = sorted(
        {f"{table}.{column}" for table, column, _, _ in found}
        - set(target.encrypted_columns)
    )
    if undeclared:
        problems.append(
            f"encrypted values in column(s) the app does not declare: {undeclared}"
        )
    for table, column, marked, count in found:
        key_id = marked.partition(":")[2]
        if key_id not in passing:
            why = (
                "no key check was given (--app-image with --key-dir)"
                if key_check is None
                else "the keys at hand do not show they open it"
            )
            problems.append(f"{table}.{column}: {count} value(s) of {marked}: {why}")
    if keys - passing and not problems:
        problems.append(f"the keys at hand do not cover {sorted(keys - passing)}")
    return problems


def rehearse(
    *,
    product: str,
    environment: str,
    dataset: BackupDataset,
    server: BackupServer,
    docker: Docker,
    root: Path = DEFAULT_ROOT,
    manifest_path: Path | None = None,
    run: str | None = None,
    held_reason: str = "",
    by: str = "",
    key_check: SecretKeyCheck | None = None,
    timeout_seconds: int = 3600,
    lock_wait_seconds: int = 0,
    space_dir: Path | None = None,
    clock: Callable[[], float] = time.time,
    recorded_sha256: str = "",
) -> Rehearsal:
    """Rehearse the newest run without a hold, or the one named, and write down
    how it went."""
    folder = capture.dataset_folder(root, environment, product, dataset.code)
    if key_check is not None and isinstance(key_check, AppKeyCheck):
        if key_check.key_dir.resolve().is_relative_to(root.resolve()):
            raise PreconditionFailed("the main key must not be kept beside the backups")
    with capture.dataset_lock(folder, wait_seconds=lock_wait_seconds):
        passed: tuple[str, ...] = ()
        if manifest_path is None:
            found = {path.name: data for path, data in capture.manifests(folder)}
            name, passed = _choose(found.items(), run, held_reason, by)
            manifest_path = folder / name
        elif manifest_path.parent not in (folder, folder / FETCHED):
            raise PreconditionFailed("the run is not one of this dataset's")
        one_moment, said = True, ""
        try:
            data = json.loads(manifest_path.read_text("utf-8"))
            holds, one_moment = list(data["holds"]), data.get("one_moment", True)
            said = capture.files_sentence(data)
        except (OSError, ValueError, KeyError, TypeError):
            holds = []
        stem = _stem(manifest_path.name)
        # A copy opened with the key proves the second place, not this one.
        opened = manifest_path.parent == folder / FETCHED
        record_path = folder / (stem + (OPENED_SUFFIX if opened else REHEARSAL_SUFFIX))
        # For a fetched copy the proof names the record kept at the far side.
        digest = (
            recorded_sha256 or hashlib.sha256(manifest_path.read_bytes()).hexdigest()
        )

        def record(outcome: str, problems: tuple[str, ...]) -> Rehearsal:
            result = Rehearsal(
                manifest_path,
                outcome,
                problems,
                int(clock()),
                passed,
                one_moment,
                said,
            )
            extra = (
                {"holds": holds, "held_reason": held_reason, "by": by} if holds else {}
            )
            _record(record_path, result, stem, digest, extra)
            return result

        # An earlier success must not outlive an attempt that did not finish.
        record(FAILED, ("the rehearsal did not finish",))
        log_path = folder / f"{stem}.rehearsal.log"
        log_path.unlink(missing_ok=True)
        with capture._private_file(log_path) as log, _stops_cleanly():
            remove_leftovers(docker, folder, log)
            try:
                problems, secret_problems = _attempt(
                    manifest_path,
                    server,
                    docker,
                    folder,
                    log,
                    key_check=key_check,
                    seconds=timeout_seconds,
                    space_dir=space_dir
                    or (_DOCKER_ROOT if _DOCKER_ROOT.is_dir() else folder),
                    clock=clock,
                )
            except StepFailed as error:
                record(FAILED, (str(error),))
                raise
        outcome = FAILED if problems else DATA_ONLY if secret_problems else RESTORABLE
        if holds and outcome == RESTORABLE:
            outcome = HELD
            problems = [f"the run was held when it was taken: {holds}"]
        return record(outcome, tuple(problems + secret_problems))


def _record(
    path: Path,
    result: Rehearsal,
    run: str,
    manifest_sha256: str,
    extra: Mapping[str, Any],
) -> None:
    _write_json(
        path,
        {
            "outcome": result.outcome,
            "at_epoch": result.at_epoch,
            "run": run,
            "manifest_sha256": manifest_sha256,
            "problems": list(result.problems),
            **extra,
        },
    )


def _write_json(path: Path, document: Mapping[str, Any]) -> None:
    part = path.with_name(f"{path.name}.part")
    part.unlink(missing_ok=True)
    with capture._private_file(part) as handle:
        handle.write(json.dumps(document).encode())
    os.replace(part, path)


def _image_to_use(docker: Docker, image: dict[str, Any], log: IO[bytes]) -> str:
    """The recorded local id, else a recorded registry digest: another machine
    can hold the same image under a different id."""
    for reference in (image["id"], *image["digests"]):
        with suppress(capture._ToolFailed):
            docker.output(
                [docker.binary, "image", "inspect", reference],
                what="looking for the database image",
                log=log,
                seconds=60,
            )
            return str(reference)
    raise StepFailed(
        "rehearse", f"this machine does not hold the image {image['reference']}"
    )


def _attempt(
    manifest_path: Path,
    source: BackupServer,
    docker: Docker,
    folder: Path,
    log: IO[bytes],
    *,
    key_check: SecretKeyCheck | None,
    seconds: int,
    space_dir: Path,
    clock: Callable[[], float],
) -> tuple[list[str], list[str]]:
    """(what is wrong with the data, what is wrong with the secrets)."""
    try:
        manifest, files = _load(manifest_path, clock())
    except StepFailed as error:
        return [str(error)], []
    if manifest["engine"] == "volume":
        # Read to the end and compared; nothing is made that could be left.
        return volume_backup.read_back(files), []
    needed = 3 * manifest["database_bytes"]
    if shutil.disk_usage(space_dir).free < needed:
        raise PreconditionFailed(
            f"a rehearsal needs {needed} free bytes; run it on a larger machine"
        )
    if manifest["engine"] == "mongodb":
        return _attempt_mongo(
            manifest, files, source, docker, folder, log, seconds=seconds
        )
    admin = manifest["administrator"]
    target = BackupServer(
        container=f"dotmac-rehearsal-{uuid.uuid4().hex[:16]}",
        database=manifest["database"],
        user=admin,
        os_user=source.os_user,
        not_empty=source.not_empty,
        key_check=source.key_check,
        encrypted_columns=source.encrypted_columns,
    )
    scratch = manifest_path.parent / f"{target.container}.globals.sql.part"
    step = "start"
    try:
        docker.output(
            [
                docker.binary,
                "run",
                "-d",
                "--pull",
                "never",
                "--network",
                "none",
                "--name",
                target.container,
                "--label",
                _label(folder),
                "-e",
                "POSTGRES_HOST_AUTH_METHOD=trust",
                "-e",
                f"POSTGRES_USER={admin}",
                # Otherwise the image makes a database named after the
                # administrator, and a restore of that name finds it there.
                "-e",
                "POSTGRES_DB=postgres",
                # The server ends by itself if nothing ever removes it.
                "--entrypoint",
                "timeout",
                _image_to_use(docker, manifest["image"], log),
                "-s",
                "KILL",
                str(4 * seconds),
                "docker-entrypoint.sh",
                "postgres",
            ],
            what="starting the rehearsal server",
            log=log,
            seconds=120,
        )
        _wait_ready(docker, target, log)
        step = "restore"
        _apply(manifest, files, docker, target, log, seconds, scratch)
        step = "compare"
        problems = _compare(manifest, files, docker, target, log, seconds)
        step = "secrets"
        return problems, _secret_problems(
            manifest, docker, target, log, seconds, key_check
        )
    except capture._ToolFailed as error:
        return [f"{step}: {error.what} exited {error.code}"], []
    finally:
        scratch.unlink(missing_ok=True)
        remove_leftovers(docker, folder, log)


def _attempt_mongo(
    manifest: dict[str, Any],
    files: dict[str, Path],
    source: BackupServer,
    docker: Docker,
    folder: Path,
    log: IO[bytes],
    *,
    seconds: int,
) -> tuple[list[str], list[str]]:
    target = BackupServer(
        container=f"dotmac-rehearsal-{uuid.uuid4().hex[:16]}",
        database=manifest["database"],
        os_user=source.os_user,
        not_empty=source.not_empty,
    )
    step = "start"
    try:
        docker.output(
            [
                docker.binary,
                "run",
                "-d",
                "--pull",
                "never",
                "--network",
                "none",
                "--name",
                target.container,
                "--label",
                _label(folder),
                # The server ends by itself if nothing ever removes it.
                "--entrypoint",
                "timeout",
                _image_to_use(docker, manifest["image"], log),
                "-s",
                "KILL",
                str(4 * seconds),
                "docker-entrypoint.sh",
                "mongod",
                "--bind_ip",
                "127.0.0.1",
                # Expired documents must still be there to be counted.
                "--setParameter",
                "ttlMonitorEnabled=false",
            ],
            what="starting the rehearsal server",
            log=log,
            seconds=120,
        )
        mongo.wait_ready(docker, target, log)
        step = "restore"
        mongo.load(files, docker, target, log, seconds)
        step = "compare"
        problems = mongo.compare(
            manifest, files, docker, target, log, seconds, server_is_live=False
        )
        step = "secrets"
        return problems, mongo.marked(docker, target, log, seconds)
    except capture._ToolFailed as error:
        return [f"{step}: {error.what} exited {error.code}"], []
    finally:
        remove_leftovers(docker, folder, log)


def _wait_ready(docker: Docker, target: BackupServer, log: IO[bytes]) -> None:
    deadline = time.monotonic() + 180
    # Only TCP: the temporary first-start server listens on the socket alone.
    ready = docker.inside(target, 30, "pg_isready", "-h", "127.0.0.1")
    while True:
        try:
            docker.output(ready, what="waiting for the server", log=log, seconds=30)
            return
        except capture._ToolFailed:
            if time.monotonic() >= deadline:
                raise StepFailed(
                    "rehearse", "the rehearsal server did not start"
                ) from None
            time.sleep(1)


def _set_passwords(
    docker: Docker,
    target: BackupServer,
    log: IO[bytes],
    seconds: int,
    secrets_dir: Path,
    wanted: frozenset[str],
) -> dict[str, Path]:
    """A new password for every login role, each in its own 0600 file.

    `psql`'s `\\password` is the writer of the statement; this package writes
    none. It works out the stored form itself, so the password never reaches the
    server or its log.
    """
    roles = docker.query(
        target,
        "SELECT rolname FROM pg_authid WHERE rolcanlogin AND oid <> 10 "
        "AND rolname !~ '^pg_' AND rolpassword IS NULL ORDER BY 1",
        what="listing the login roles",
        log=log,
        seconds=seconds,
        database="postgres",
    ).split("\n")
    secrets_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    written: dict[str, Path] = {}
    for role in filter(wanted.__contains__, roles):
        password = secrets.token_urlsafe(32)
        path = secrets_dir / target.role_secrets.get(role, role)
        part = path.with_name(f".{path.name}.part")
        part.unlink(missing_ok=True)
        feed = secrets_dir / f".{uuid.uuid4().hex}"
        try:
            with capture._private_file(part) as handle:
                handle.write(password.encode())
            with capture._private_file(feed) as handle:
                handle.write(f"{password}\n{password}\n".encode())
            docker.run(
                docker.inside(
                    target,
                    seconds,
                    "psql",
                    "-X",
                    "-q",
                    "-v",
                    "ON_ERROR_STOP=1",
                    "--no-password",
                    "-U",
                    target.user,
                    "-d",
                    "postgres",
                    "-c",
                    f'\\password "{role}"',
                ),
                what=f"setting the password of {role}",
                log=log,
                seconds=seconds,
                stdin=feed,
            )
            os.replace(part, path)
        finally:
            feed.unlink(missing_ok=True)
            part.unlink(missing_ok=True)
        written[role] = path
    return written


_USER_OBJECTS_SQL: Final = """
SELECT count(*) FROM (
  SELECT c.oid FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
   WHERE c.relkind IN ('r', 'p', 'v', 'm', 'S', 'f')
     AND n.nspname <> 'information_schema' AND n.nspname !~ '^pg_'
     AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.deptype = 'e'
                     AND d.classid = 'pg_class'::regclass AND d.objid = c.oid)
  UNION ALL
  SELECT p.oid FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
   WHERE n.nspname <> 'information_schema' AND n.nspname !~ '^pg_'
     AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.deptype = 'e'
                     AND d.classid = 'pg_proc'::regclass AND d.objid = p.oid)
  UNION ALL
  SELECT oid FROM pg_largeobject_metadata
  UNION ALL
  SELECT t.oid FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace
   WHERE n.nspname <> 'information_schema' AND n.nspname !~ '^pg_'
     AND (t.typtype IN ('e', 'd', 'r') OR EXISTS (SELECT 1 FROM pg_class c
          WHERE c.oid = t.typrelid AND c.relkind = 'c'))
     AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.deptype = 'e'
                     AND d.classid = 'pg_type'::regclass AND d.objid = t.oid)
  UNION ALL
  SELECT n.oid FROM pg_namespace n
   WHERE n.nspname NOT IN ('information_schema', 'public') AND n.nspname !~ '^pg_'
     AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.deptype = 'e'
                     AND d.classid = 'pg_namespace'::regclass AND d.objid = n.oid)
  UNION ALL
  SELECT oid FROM pg_publication
) found;
"""

_CAME_FROM: Final = (
    "this is the database server the run was taken from; a restore goes only "
    "onto another server"
)


def _lines(
    docker: Docker, server: BackupServer, sql: str, log: IO[bytes], seconds: int
) -> list[str]:
    said = docker.query(
        server,
        sql,
        what="reading the server restored into",
        log=log,
        seconds=seconds,
        database="postgres",
    )
    return [line for line in said.split("\n") if line]


@dataclass(frozen=True, slots=True)
class _Target:
    """One database about to be restored, checked before anything changes."""

    code: str
    server: BackupServer
    manifest: dict[str, Any]
    files: dict[str, Path]
    path: Path
    #: The database is there already and holds nothing.
    replace_empty: bool


def server_identity(
    server: BackupServer, engine: str, docker: Docker, log: IO[bytes], seconds: int
) -> str:
    """Which database server this is: what a manifest records of the source and
    what a restore order names of the target."""
    try:
        if engine == "mongodb":
            facts = mongo.snapshot(docker, server, log, seconds)["facts"]
            return str(facts["system_identifier"])
        return str(
            docker.query(
                server,
                "SELECT system_identifier::text FROM pg_control_system()",
                what="reading which server this is",
                log=log,
                seconds=seconds,
                database="postgres",
            ).strip()
        )
    except capture._ToolFailed as error:
        raise PreconditionFailed(
            f"the database server in container {server.container!r} cannot be "
            f"asked which server it is ({error})"
        ) from None


def _check_server(
    code: str, found: str, manifest: Mapping[str, Any], named: str
) -> None:
    """Never the server the run came from; only the one the order names."""
    if found == manifest["system_identifier"]:
        raise PreconditionFailed(f"{code}: {_CAME_FROM}")
    if found != named:
        raise PreconditionFailed(
            f"{code}: this is database server {found or '(without an identifier)'}, "
            f"not the server the order names ({named})"
        )


def _check_target(
    code: str,
    server: BackupServer,
    path: Path,
    docker: Docker,
    log: IO[bytes],
    seconds: int,
    now: float,
    named: str,
) -> _Target:
    manifest, files = _load(path, now)
    if manifest["engine"] == "mongodb":
        found = server_identity(server, "mongodb", docker, log, seconds)
        _check_server(code, found, manifest, named)
        if held_data := mongo.holds_data(docker, server, log, seconds):
            raise PreconditionFailed(
                f"the server already holds {held_data}; a restore goes only onto "
                "a new one"
            )
        return _Target(code, server, manifest, files, path, False)
    if server.user != manifest["administrator"]:
        raise PreconditionFailed(
            "the server's administrator must be named "
            f"{manifest['administrator']!r}, as the source's was"
        )
    found = server_identity(server, manifest["engine"], docker, log, seconds)
    _check_server(code, found, manifest, named)
    database = manifest["database"]
    if database != server.database:
        raise PreconditionFailed(f"{code}: the run is of another database")
    there = database in _lines(
        docker, server, "SELECT datname FROM pg_database", log, seconds
    )
    if there:
        held = docker.query(
            server,
            _USER_OBJECTS_SQL,
            what="reading the database restored into",
            log=log,
            seconds=seconds,
            database=database,
        ).strip()
        if held != "0":
            raise PreconditionFailed(
                f"the database {database!r} already exists and is not empty"
            )
    return _Target(code, server, manifest, files, path, there)


def _check_roles(
    group: Sequence[_Target],
    docker: Docker,
    log: IO[bytes],
    seconds: int,
    secrets_dir: Path,
    *,
    shared: bool,
    marks: frozenset[str],
) -> frozenset[str]:
    """Before anything changes on one server: no secret file is overwritten,
    beside another product a role that is there already gains no membership and
    no password, none of ours joins it, and a role the run would create is there
    only if a restore of this product and environment, from a server these runs
    were taken from, created it: the dump's rights are never given to anybody
    else's role. Returns the roles there that are such a restore's own."""
    server = group[0].server

    def read(sql: str) -> set[str]:
        return set(_lines(docker, server, sql, log, seconds))

    existing = read("SELECT rolname FROM pg_roles")
    passwordless = read(
        "SELECT rolname FROM pg_authid WHERE rolcanlogin AND rolpassword IS NULL"
    )
    held = read(
        "SELECT g.rolname || chr(9) || m.rolname FROM pg_auth_members a "
        "JOIN pg_roles g ON g.oid = a.roleid JOIN pg_roles m ON m.oid = a.member"
    )
    created: set[str] = set()
    logins: set[str] = set()
    members: set[tuple[str, str]] = set()
    files: dict[str, str] = {}
    for target in group:
        files.update(target.server.role_secrets)
        with gzip.open(target.files["globals"], "rt", encoding="utf-8") as packed:
            for line in capture.without_own_role(
                packed, target.manifest["administrator"]
            ):
                if made := _CREATES.match(line):
                    created.add(_unquoted(made[1]))
                elif (altered := _ALTERS.match(line)) and " LOGIN " in line:
                    logins.add(_unquoted(altered[1]))
                elif joined := _MEMBERS.match(line):
                    members.add((_unquoted(joined[1]), _unquoted(joined[2])))
    ours = {
        name
        for name, _, line in (said.partition("\t") for said in read(_ROLE_COMMENTS_SQL))
        if line in marks
    }
    # What an earlier attempt of ours made is not somebody else's.
    others = existing - ours
    if shared:
        for group_role, member in sorted(members):
            if f"{group_role}\t{member}" in held:
                continue
            if member in others or group_role in others:
                raise PreconditionFailed(
                    f"this server holds other databases, and the run would make "
                    f"{member!r} a member of {group_role!r}, one of which is "
                    "already there; restore onto a new server"
                )
        if taken := sorted(created & others & passwordless):
            raise PreconditionFailed(
                f"this server holds other databases, and role(s) {taken} are "
                "there already without a password; a restore gives them none"
            )
    if foreign := sorted(created & others):
        raise PreconditionFailed(
            f"role(s) {foreign} are on this server and were not made by a restore "
            "of this product, environment and backed-up server; the run's rights "
            "are not given to them"
        )
    for role in sorted(created):
        gets_one = role in passwordless or (role not in existing and role in logins)
        path = secrets_dir / files.get(role, role)
        if gets_one and path.exists():
            raise PreconditionFailed(
                f"the secret file {path} is there already and is not overwritten; "
                "move it away or give another --secrets-dir"
            )
    return frozenset(ours)


def _has_keys(key_check: SecretKeyCheck | None, target: _Target) -> bool:
    """A key check with something to check by. For `dotmac-app-key check ROLE`
    that is `ROLE/ROLE.keys` of its form, holding a key the run names; for an
    app's own program, a folder with any file."""
    folder = getattr(key_check, "key_dir", None)
    if folder is None:
        return key_check is not None
    command = tuple(target.server.key_check)
    if command[:2] != ("dotmac-app-key", "check") or len(command) != 3:
        return any(path.is_file() for path in Path(folder).rglob("*"))
    role = command[2]
    try:
        # Nothing of this file is ever shown or logged: it holds keys.
        found = json.loads((Path(folder) / role / f"{role}.keys").read_bytes())
        if found["format"] != f"dotmac-app-{role}-keys/1":
            return False
        ids = {entry["key_id"] for entry in found["keys"]}
    except (OSError, ValueError, KeyError, TypeError):
        return False
    return bool(ids & set(target.manifest["app_key_ids"]))


@contextmanager
def _last_load(order: BackupOrder, last: bool) -> Iterator[None]:
    """Around the load that uses the order up: in doubt while it runs, and not
    any more when it fails."""
    if not last:
        yield
        return
    mark_in_doubt(order)
    try:
        yield
    except BaseException:
        clear_doubt(order)
        raise


def _replaced_numbers(
    docker: Docker,
    replaces: str,
    targets: Sequence[_Target],
    log: IO[bytes],
    seconds: int,
) -> tuple[list[dict[str, Any]] | None, bool]:
    """The counters of the database this restore replaces, None when it holds
    no counters table; and whether it was itself put back unread. Refused while
    anything else is connected to it: it may still be numbering."""
    container, _, database = replaces.partition("/")
    if not container or not database:
        raise PreconditionFailed("--replaces is <container>/<database>")
    server = replace(targets[0].server, container=container, database=database)

    def ask(sql: str) -> str:
        return docker.query(
            server,
            sql,
            what="reading the database being replaced",
            log=log,
            seconds=seconds,
        ).strip()

    try:
        others = ask(
            "SELECT count(*) FROM pg_stat_activity "
            "WHERE datname = current_database() AND pid <> pg_backend_pid()"
        )
        if others != "0":
            raise PreconditionFailed(
                f"{replaces}: others are connected to it; stop the app that "
                "uses it first"
            )
        return read_counters(ask), came_from_unread(ask)
    except (capture._ToolFailed, ValueError):
        raise PreconditionFailed(
            f"{replaces}: its numbers could not be read; see restore.log, or "
            "leave out --replaces so the app jumps further instead"
        ) from None


def _numbers_for_pause(
    docker: Docker,
    replaces: str,
    targets: Sequence[_Target],
    put_back: BackupServer,
    key_folder: Path,
    log: IO[bytes],
    seconds: int,
) -> None:
    """Right before a pause: the replaced database is read a second time, and
    its numbers are marked as that of the database about to be paused. Where it
    can't be read any more the restore goes on: the data is in."""
    try:
        found, came = _replaced_numbers(docker, replaces, targets, log, seconds)
        tag = database_tag(
            lambda sql: docker.query(
                put_back,
                sql,
                what="telling the restored database apart",
                log=log,
                seconds=seconds,
            )
        )
    except (PreconditionFailed, capture._ToolFailed):
        return  # the file says it was read for nobody
    with suppress(StepFailed, OSError):
        write_restore_numbers(
            key_folder,
            found or (),
            read_for=tag if found is not None and not came else "",
        )


def restore(
    *,
    order: BackupOrder,
    product: str,
    environment: str,
    datasets: Sequence[BackupDataset],
    docker: Docker,
    secrets_dir: Path,
    root: Path = DEFAULT_ROOT,
    offsites: Mapping[str, Offsite] | None = None,
    identity: Path | None = None,
    run: str | None = None,
    held_reason: str = "",
    by: str = "",
    key_check: SecretKeyCheck | None = None,
    app_image: str | None = None,
    data_only: bool = False,
    timeout_seconds: int = 3600,
    clock: Callable[[], float] = time.time,
    mark: Callable[[], None] | None = None,
    key_folder: Path | None = None,
    replaces: str = "",
) -> tuple[Restored, list[str]]:
    """Restore under a verified `order`, which names the server and the runs
    and is spent once all the data is in.

    Restore several datasets, each into its declared server: roles once, then
    each database, passwords last. A server may hold other databases; only a
    database that exists and is not empty is refused, before anything changes.
    With `offsites`, the runs are fetched from the second place first. Returns
    also what is still wrong with the stored secrets."""
    if (order.kind, order.product, order.environment) != (
        "restore",
        product,
        environment,
    ):
        raise PreconditionFailed("the order is not a restore order of this product")
    if data_only and key_check is not None:
        raise PreconditionFailed(
            "--data-only is for a restore without the app keys: leave out --key-dir"
        )
    runs_named = dict(order.runs or {})
    if other := sorted(d.code for d in datasets if d.code not in runs_named):
        raise PreconditionFailed(f"the order does not cover {other}")
    if run and (
        len(datasets) != 1 or _stem(run) != _stem(runs_named[datasets[0].code])
    ):
        raise PreconditionFailed("the order names another run")
    folders = {
        d.code: capture.dataset_folder(root, environment, product, d.code)
        for d in datasets
    }
    fetched: list[Path] = []
    with (
        claim_order(order),
        capture.dataset_locks(root, environment, product, folders),
    ):
        with ExitStack() as stack:
            logs: dict[str, IO[bytes]] = {}
            for code, folder in folders.items():
                log_path = folder / "restore.log"
                log_path.unlink(missing_ok=True)
                logs[code] = stack.enter_context(capture._private_file(log_path))
            started = False
            try:
                passed: dict[str, tuple[str, ...]] = {}
                paths: dict[str, Path] = {}
                for dataset in datasets:
                    code, folder = dataset.code, folders[dataset.code]
                    run = runs_named[code]
                    if offsites is not None:
                        fetched.append(folder / FETCHED)
                        path, passed[code], _ = _fetch_run(
                            offsites[code],
                            folder,
                            logs[code],
                            run,
                            held_reason,
                            by,
                            identity=identity,
                            root=root,
                        )
                    else:
                        found = {p.name: m for p, m in capture.manifests(folder)}
                        name, passed[code] = _choose(
                            found.items(), run, held_reason, by
                        )
                        path = folder / name
                    paths[code] = path
                # Only after the last fetch: a server can change while one runs.
                targets = []
                for dataset in datasets:
                    code, server = dataset.code, dataset.server
                    assert server is not None  # nosec B101
                    targets.append(
                        _check_target(
                            code,
                            server,
                            paths[code],
                            docker,
                            logs[code],
                            timeout_seconds,
                            clock(),
                            order.server,
                        )
                    )
                keyed = [t.code for t in targets if t.manifest["app_key_ids"]]
                if keyed and not app_image:
                    raise PreconditionFailed(
                        f"{keyed}: the run records app keys; give --app-image so "
                        "outside work is paused before the app starts"
                    )
                if (
                    keyed
                    and not data_only
                    and not all(
                        _has_keys(key_check, t) for t in targets if t.code in keyed
                    )
                ):
                    raise PreconditionFailed(
                        f"{keyed}: the run records app keys and none were given: "
                        "give the app's key files with --key-dir, or --data-only "
                        "to restore the data alone; stored passwords and keys "
                        "then cannot be recovered"
                    )
                containers: dict[str, list[_Target]] = {}
                for target in targets:
                    if target.manifest["engine"] == "mongodb":
                        continue
                    containers.setdefault(target.server.container, []).append(target)
                shared: dict[str, bool] = {}
                before: dict[str, frozenset[str]] = {}
                for container, group in containers.items():
                    names = {t.server.database for t in group}
                    if len(names) != len(group):
                        raise PreconditionFailed("two datasets name the same database")
                    first = group[0]
                    held = _lines(
                        docker,
                        first.server,
                        "SELECT datname FROM pg_database "
                        "WHERE NOT datistemplate AND datname <> 'postgres'",
                        logs[first.code],
                        timeout_seconds,
                    )
                    shared[container] = bool(set(held) - names)
                    before[container] = frozenset(
                        _lines(
                            docker,
                            first.server,
                            "SELECT rolname FROM pg_roles",
                            logs[first.code],
                            timeout_seconds,
                        )
                    )
                ours: dict[str, frozenset[str]] = {}
                for container, group in containers.items():
                    ours[container] = _check_roles(
                        group,
                        docker,
                        logs[group[0].code],
                        timeout_seconds,
                        secrets_dir,
                        shared=shared[container],
                        marks=frozenset(
                            _mark(product, environment, t.manifest) for t in group
                        ),
                    )
                # Everything is checked and nothing changed yet: from here the
                # data goes back in time, also if the restore stops half way.
                found = None
                if replaces:
                    found, _ = _replaced_numbers(
                        docker,
                        replaces,
                        targets,
                        logs[targets[0].code],
                        timeout_seconds,
                    )
                if mark is not None:
                    mark()
                if key_folder is not None:
                    # read for nobody until the database to be paused exists
                    write_restore_numbers(key_folder, found or (), read_for="")
                remaining: list[str] = []
                for number, checked in enumerate(targets):
                    log, server = logs[checked.code], checked.server
                    last = number == len(targets) - 1
                    # Again, right before this one is changed.
                    target = _check_target(
                        checked.code,
                        server,
                        checked.path,
                        docker,
                        log,
                        timeout_seconds,
                        clock(),
                        order.server,
                    )
                    if target.manifest["engine"] == "mongodb":
                        with _last_load(order, last):
                            started = True
                            mongo.load(
                                target.files, docker, server, log, timeout_seconds
                            )
                            if problems := mongo.compare(
                                target.manifest,
                                target.files,
                                docker,
                                server,
                                log,
                                timeout_seconds,
                                server_is_live=True,
                            ):
                                raise StepFailed("restore", "; ".join(problems))
                        if last:
                            mark_spent(order)
                        # Accounts come back with the passwords they had.
                        remaining += mongo.marked(docker, server, log, timeout_seconds)
                        continue
                    container = server.container
                    existing = frozenset(
                        _lines(
                            docker,
                            server,
                            "SELECT rolname FROM pg_roles",
                            log,
                            timeout_seconds,
                        )
                    )
                    scratch = folders[target.code] / f"restore-{uuid.uuid4().hex}.part"
                    with _last_load(order, last):
                        started = True
                        _apply(
                            target.manifest,
                            target.files,
                            docker,
                            server,
                            log,
                            timeout_seconds,
                            scratch,
                            replace_empty=target.replace_empty,
                            existing=existing,
                            mark=_mark(product, environment, target.manifest),
                            untouched=before[container] - ours[container]
                            if shared[container]
                            else frozenset(),
                        )
                        problems = _compare(
                            target.manifest,
                            target.files,
                            docker,
                            server,
                            log,
                            timeout_seconds,
                            other_roles_allowed=shared[container] or len(targets) > 1,
                        )
                        if problems:
                            raise StepFailed("restore", "; ".join(problems))
                    # All the data is in: the order is used, secrets or not.
                    if last:
                        mark_spent(order)
                    remaining += _secret_problems(
                        target.manifest,
                        docker,
                        server,
                        log,
                        timeout_seconds,
                        key_check,
                    )
                    # Before any password is set, so the app cannot start first.
                    if target.code in keyed and app_image:
                        if replaces and key_folder is not None:
                            _numbers_for_pause(
                                docker,
                                replaces,
                                targets,
                                server,
                                key_folder,
                                log,
                                timeout_seconds,
                            )
                        _pause_outside_work(
                            docker,
                            server,
                            app_image,
                            log,
                            timeout_seconds,
                            int(target.manifest["created_at_epoch"]),
                            key_folder,
                        )
                passwords: dict[str, Path] = {}
                for group in containers.values():
                    wanted: set[str] = set()
                    files: dict[str, str] = {}
                    for target in group:
                        with gzip.open(target.files["globals"], "rt") as packed:
                            wanted.update(
                                _unquoted(m[1])
                                for line in packed
                                if (m := _CREATES.match(line))
                            )
                        files.update(target.server.role_secrets)
                    first = group[0]
                    _check_server(
                        first.code,
                        server_identity(
                            first.server,
                            first.manifest["engine"],
                            docker,
                            logs[first.code],
                            timeout_seconds,
                        ),
                        first.manifest,
                        order.server,
                    )
                    passwords |= _set_passwords(
                        docker,
                        replace(first.server, role_secrets=files),
                        logs[first.code],
                        timeout_seconds,
                        secrets_dir,
                        frozenset(wanted),
                    )
                for target in targets:
                    stem = _stem(target.path.name)
                    record = folders[target.code] / f"{stem}.restore.json"
                    holds = target.manifest["holds"]
                    _write_json(
                        record,
                        {
                            "run": stem,
                            "at_epoch": int(clock()),
                            "holds": holds,
                            **({"held_reason": held_reason, "by": by} if holds else {}),
                            **({"data_only": True, "by": by} if data_only else {}),
                        },
                    )
            except capture._ToolFailed as error:
                raise StepFailed(
                    "restore",
                    f"{error.what} exited {error.code}; see restore.log"
                    + (
                        ". Part was restored: remove what this run made before "
                        "trying again"
                        if started
                        else ""
                    ),
                ) from None
            finally:
                for folder in fetched:
                    shutil.rmtree(folder, ignore_errors=True)
    runs = {t.code: t.path for t in targets}
    paused = {t.code: t.code in keyed for t in targets}
    return Restored(runs, passwords, passed, paused), remaining


def _fetch_run(
    offsite: Offsite,
    folder: Path,
    log: IO[bytes],
    run: str | None,
    held_reason: str,
    by: str,
    *,
    identity: Path | None,
    root: Path,
) -> tuple[Path, tuple[str, ...], str]:
    """Fetch one run from the second place and open it into `.fetched`; the
    caller holds the lock and removes the folder. Returns also the checksum of
    the record at the far side. A key that does not open the run is refused
    before any data is fetched. `_load` verifies every checksum afterwards."""
    if identity is None:
        raise PreconditionFailed(
            "the copy at the second place is encrypted: give the opening key file "
            "with --identity-file"
        )
    opens = backup_age.identity_fingerprints(identity, age=offsite.age, backups=root)
    fetched = folder / FETCHED
    shutil.rmtree(fetched, ignore_errors=True)
    fetched.mkdir(mode=0o700)
    _, files = offsite.listing(log)
    found = {}
    records = {}
    for name in files:
        if name.endswith(capture.MANIFEST_SUFFIX):
            try:
                raw = offsite.read(name, log)
                data = json.loads(raw)
                int(data["sequence"]), int(data["created_at_epoch"]), data["holds"]
            except (ValueError, KeyError, TypeError):
                continue
            found[name], records[name] = data, raw
    if not found:
        raise PreconditionFailed("the second place holds no complete run")
    name, passed = _choose(found.items(), run, held_reason, by)
    record = found[name]
    try:
        keys = frozenset(record["encryption"]["recipients"])
        sent = {
            str(a["role"]): (str(a["file"]), int(a["bytes"]), str(a["digest"]))
            for a in record["artifacts"]
        }
        sent[MANIFEST_ROLE]
    except (KeyError, TypeError, ValueError):
        raise StepFailed(
            "restore", "the run's record does not describe an encrypted run"
        ) from None
    if not opens & keys:
        raise PreconditionFailed(
            "this opening key does not open the run; it is encrypted for key(s) "
            + ", ".join(sorted(key[:16] for key in keys))
        )
    stem = _stem(name)

    def open_file(role: str, plain: str) -> None:
        far, size, sha256 = sent[role]
        for file in (far, plain):
            if Path(file).name != file or not file.startswith(f"{stem}."):
                raise StepFailed("restore", "the manifest names another run's file")
        offsite.fetch_decrypted(
            far, fetched / plain, identity, size=size, sha256=sha256, log=log
        )

    open_file(MANIFEST_ROLE, name)
    try:
        opened = json.loads((fetched / name).read_text("utf-8"))
        entries = {str(a["role"]): str(a["file"]) for a in opened["artifacts"]}
        same = (
            opened["dataset"] == record["dataset"] == folder.name
            and opened["product"] == folder.parent.name
            and opened["environment"] == folder.parent.parent.name
            and opened["sequence"] == record["sequence"]
            and opened["created_at_epoch"] == record["created_at_epoch"]
            and bool(opened["holds"]) == bool(record["holds"])
            and set(entries) | {MANIFEST_ROLE} == set(sent)
        )
    except (OSError, ValueError, KeyError, TypeError):
        same = False
    if not same:
        raise StepFailed(
            "restore", "the run's record and its encrypted manifest do not agree"
        )
    for role, plain in entries.items():
        open_file(role, plain)
    return fetched / name, passed, hashlib.sha256(records[name]).hexdigest()


def rehearse_offsite(
    offsite: Offsite,
    *,
    product: str,
    environment: str,
    dataset: BackupDataset,
    root: Path = DEFAULT_ROOT,
    identity: Path | None = None,
    **options: Any,
) -> Rehearsal:
    """Fetch the newest run back from the second place, rehearse THAT copy, and
    leave the record there, where the health check reads it."""
    folder = capture.dataset_folder(root, environment, product, dataset.code)
    fetched = folder / FETCHED
    with capture.dataset_lock(folder):
        log_path = folder / "fetch.log"
        log_path.unlink(missing_ok=True)
        with capture._private_file(log_path) as log:
            try:
                manifest_path, passed, recorded = _fetch_run(
                    offsite,
                    folder,
                    log,
                    options.pop("run", None),
                    options.get("held_reason", ""),
                    options.get("by", ""),
                    identity=identity,
                    root=root,
                )
            except BaseException:
                shutil.rmtree(fetched, ignore_errors=True)
                raise
    stem = _stem(manifest_path.name)

    def send() -> None:
        record = folder / f"{stem}{OPENED_SUFFIX}"
        if not record.exists():
            return
        told = json.loads(record.read_text("utf-8"))
        at = told["at_epoch"]
        # Problems name tables and roles: they stay here.
        clear = fetched / "proof.json"
        _write_json(
            clear,
            {k: told[k] for k in ("outcome", "run", "manifest_sha256", "at_epoch")},
        )
        sent = fetched / "send.log"
        sent.unlink(missing_ok=True)
        with capture._private_file(sent) as log:
            offsite.put(
                clear, f"{stem}.{at}.{uuid.uuid4().hex[:8]}.rehearsal.json", log
            )

    (folder / f"{stem}{OPENED_SUFFIX}").unlink(missing_ok=True)
    try:
        try:
            result = rehearse(
                product=product,
                environment=environment,
                dataset=dataset,
                root=root,
                manifest_path=manifest_path,
                recorded_sha256=recorded,
                **options,
            )
            return replace(result, passed_over=passed)
        finally:
            send()
    finally:
        shutil.rmtree(fetched, ignore_errors=True)
