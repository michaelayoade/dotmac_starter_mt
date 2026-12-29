"""One verified, local backup of one PostgreSQL database in a container.

The tools run inside the database container over its local socket with
`--no-password`, so no password is read, passed or logged. One run writes, into
``<root>/<environment>/<product>/<dataset>/``:

* ``<stem>.globals.sql.gz``   roles and memberships, never password material
* ``<stem>.dump``             the database, pg_dump custom format, fully read back
* ``<stem>.catalogue.gz``     roles, owners, rights, policies and migration heads
* ``<stem>.dmbackup.json``    the manifest, written last: its presence means
  complete. Nothing without one is a backup.

A run that needs a person is kept and marked with a *hold*; while the newest
run has one, nothing is deleted anywhere and a deploy stops.

For a deploy engine: `capture_before_change` takes every dataset that asks for a
backup before a deploy, in the shared folder, holds their locks until the block
ends, and raises when any run is held or incomplete.

Folders are 0700 and files 0600 from their first byte. Tool output can carry
customer data, so it goes to ``<stem>.log`` and never into an exception.
"""

from __future__ import annotations

import fcntl
import gzip
import hashlib
import json
import os
import re
import shutil
import subprocess  # nosec B404 -- argv lists, shell=False
import threading
import time
import zlib
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any, Final

from .errors import LockUnavailableError, PreconditionFailed, StepFailed
from .spec import BackupDataset, BackupServer

__all__ = [
    "DEFAULT_ROOT",
    "MANIFEST_SUFFIX",
    "BackupRun",
    "Docker",
    "capture_before_change",
    "dataset_folder",
    "dataset_lock",
    "dataset_locks",
    "files_in_no_backup",
    "files_not_named",
    "files_sentence",
    "known_databases",
    "manifests",
    "run_backup",
    "unreadable_manifests",
    "verify_run",
    "without_own_role",
]

DEFAULT_ROOT: Final = Path("/var/backups/dotmac-shared")
MANIFEST_SUFFIX: Final = ".dmbackup.json"
SCHEMA: Final = "dotmac.foundation.backup.v1"
#: Exit code of a failed globals capture, as the scripts this replaces used it.
GLOBALS_EXIT: Final = 3
#: A time further ahead than this is wrong, not slow.
CLOCK_SKEW_SECONDS: Final = 300
_ROOT_MARK: Final = ".dmbackup-root"
_CHUNK: Final = 1024 * 1024
_GRACE_SECONDS: Final = 15

# Every line is one fact about roles or rights; the caller sorts them.
# `acldefault` makes "not set" and "set to the default" compare equal, and the
# grants are ordered.
CATALOGUE_SQL: Final = r"""
SET search_path TO pg_catalog;
WITH ns AS (
  SELECT oid, nspname, nspowner, nspacl FROM pg_namespace
  WHERE nspname <> 'information_schema' AND nspname !~ '^pg_'
), ext AS (
  SELECT classid, objid FROM pg_depend WHERE deptype = 'e'
)
SELECT concat_ws('|', 'role', rolname, rolsuper, rolinherit, rolcreaterole,
         rolcreatedb, rolcanlogin, rolreplication, rolbypassrls, rolconnlimit,
         rolvaliduntil)
  FROM pg_roles WHERE rolname !~ '^pg_'
UNION ALL
SELECT concat_ws('|', 'member', r.rolname, u.rolname, m.admin_option,
         to_jsonb(m)->>'inherit_option', to_jsonb(m)->>'set_option')
  FROM pg_auth_members m
  JOIN pg_roles r ON r.oid = m.roleid JOIN pg_roles u ON u.oid = m.member
  WHERE u.rolname !~ '^pg_'
UNION ALL
SELECT concat_ws('|', 'database', pg_get_userbyid(datdba),
         (SELECT string_agg(a::text, ',' ORDER BY a::text)
            FROM unnest(coalesce(datacl, acldefault('d', datdba))) a))
  FROM pg_database WHERE datname = current_database()
UNION ALL
SELECT concat_ws('|', 'setting', coalesce(r.rolname, '*'),
         CASE WHEN s.setdatabase = 0 THEN '*' ELSE 'this' END, c)
  FROM pg_db_role_setting s
  LEFT JOIN pg_roles r ON r.oid = s.setrole
  LEFT JOIN pg_database d ON d.oid = s.setdatabase
  CROSS JOIN unnest(s.setconfig) c
  WHERE s.setdatabase = 0 OR d.datname = current_database()
UNION ALL
SELECT concat_ws('|', 'schema', nspname, pg_get_userbyid(nspowner),
         (SELECT string_agg(a::text, ',' ORDER BY a::text)
            FROM unnest(coalesce(nspacl, acldefault('n', nspowner))) a))
  FROM ns
UNION ALL
SELECT concat_ws('|', 'relation', ns.nspname, c.relname, c.relkind,
         pg_get_userbyid(c.relowner), c.relrowsecurity, c.relforcerowsecurity,
         (SELECT string_agg(a::text, ',' ORDER BY a::text) FROM unnest(coalesce(
            c.relacl, acldefault(
              CASE WHEN c.relkind = 'S' THEN 's'::"char" ELSE 'r'::"char" END,
              c.relowner))) a))
  FROM pg_class c JOIN ns ON ns.oid = c.relnamespace
  WHERE c.relkind IN ('r', 'p', 'v', 'm', 'S', 'f') AND NOT EXISTS (
    SELECT 1 FROM ext WHERE ext.classid = 'pg_class'::regclass AND ext.objid = c.oid)
UNION ALL
SELECT concat_ws('|', 'column', ns.nspname, c.relname, a.attname,
         (SELECT string_agg(x::text, ',' ORDER BY x::text) FROM unnest(a.attacl) x))
  FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid
  JOIN ns ON ns.oid = c.relnamespace
  WHERE a.attacl IS NOT NULL AND NOT a.attisdropped
UNION ALL
SELECT concat_ws('|', 'function', ns.nspname, p.proname,
         pg_get_function_identity_arguments(p.oid), pg_get_userbyid(p.proowner),
         p.prosecdef, array_to_string(p.proconfig, ';'),
         (SELECT string_agg(a::text, ',' ORDER BY a::text)
            FROM unnest(coalesce(p.proacl, acldefault('f', p.proowner))) a))
  FROM pg_proc p JOIN ns ON ns.oid = p.pronamespace
  WHERE NOT EXISTS (
    SELECT 1 FROM ext WHERE ext.classid = 'pg_proc'::regclass AND ext.objid = p.oid)
UNION ALL
SELECT concat_ws('|', 'type', ns.nspname, t.typname, pg_get_userbyid(t.typowner),
         (SELECT string_agg(a::text, ',' ORDER BY a::text)
            FROM unnest(coalesce(t.typacl, acldefault('T', t.typowner))) a))
  FROM pg_type t JOIN ns ON ns.oid = t.typnamespace
  WHERE t.typtype IN ('e', 'd') AND NOT EXISTS (
    SELECT 1 FROM ext WHERE ext.classid = 'pg_type'::regclass AND ext.objid = t.oid)
UNION ALL
SELECT concat_ws('|', 'default', pg_get_userbyid(defaclrole),
         coalesce(n.nspname, '*'), defaclobjtype,
         (SELECT string_agg(a::text, ',' ORDER BY a::text) FROM unnest(defaclacl) a))
  FROM pg_default_acl d LEFT JOIN pg_namespace n ON n.oid = d.defaclnamespace
UNION ALL
SELECT concat_ws('|', 'policy', schemaname, tablename, policyname, permissive,
         array_to_string(roles, ','), cmd, qual, with_check)
  FROM pg_policies
UNION ALL
SELECT concat_ws('|', 'extension', e.extname, e.extversion, n.nspname)
  FROM pg_extension e JOIN pg_namespace n ON n.oid = e.extnamespace
UNION ALL
SELECT concat_ws('|', 'head', ns.nspname, c.relname, (xpath('/row/h/text()',
         query_to_xml(format(CASE
           WHEN c.relname = 'databasechangelog' THEN
             'SELECT md5(string_agg(id || author, %L ORDER BY id, author)) AS h '
             'FROM %I.%I'
           ELSE
             'SELECT string_agg(version_num, %L ORDER BY version_num) AS h FROM %I.%I'
           END, ',', ns.nspname, c.relname), false, true, '')))[1]::text)
  FROM pg_class c JOIN ns ON ns.oid = c.relnamespace
  WHERE c.relkind = 'r'
    AND (c.relname LIKE 'alembic\_version%' OR c.relname = 'databasechangelog');
"""

_FACTS_SQL: Final = """
SELECT json_build_object(
  'system_identifier', (SELECT system_identifier::text FROM pg_control_system()),
  'database_bytes', pg_database_size(current_database()),
  'server_version', current_setting('server_version'),
  'administrator', (SELECT rolname FROM pg_roles WHERE oid = 10),
  'databases', (SELECT json_agg(datname ORDER BY datname) FROM pg_database
                WHERE NOT datistemplate AND datname <> 'postgres'),
  'custom_settings', coalesce((SELECT json_agg(DISTINCT split_part(c, '=', 1))
     FROM pg_db_role_setting, unnest(setconfig) c
     WHERE split_part(c, '=', 1) LIKE '%.%'), '[]'::json),
  'tablespaces', (SELECT count(*) FROM pg_tablespace
                  WHERE spcname NOT IN ('pg_default', 'pg_global')),
  'passwords_in_objects',
     (SELECT count(*) FROM pg_user_mappings, unnest(umoptions) o
       WHERE o ILIKE 'password=%')
   + (SELECT count(*) FROM pg_foreign_server, unnest(srvoptions) o
       WHERE o ILIKE 'password=%')
   + (SELECT count(*) FROM pg_subscription WHERE subconninfo ILIKE '%password%'),
  'app_keys', to_regclass('public.app_key_checks') IS NOT NULL);
"""

#: Where `dotmac-app-key` keeps every app's keys unless told otherwise.
_APP_KEY_ROOT: Final = "/etc/dotmac/app-keys"

_ROWS_SQL: Final = """
SELECT n.nspname || '.' || c.relname || '|' || (xpath('/row/n/text()',
  query_to_xml(format('SELECT count(*) AS n FROM ONLY %I.%I', n.nspname, c.relname),
               false, true, '')))[1]::text
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE c.relkind = 'r' AND n.nspname <> 'information_schema' AND n.nspname !~ '^pg_'
  AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.deptype = 'e'
                  AND d.classid = 'pg_class'::regclass AND d.objid = c.oid);
"""


def without_own_role(lines: Iterable[str], administrator: str) -> Iterator[str]:
    """The captured globals without the line that makes the administrator, which
    the server being restored into already has. Every other line is kept."""
    own = re.compile(rf'CREATE ROLE "?{re.escape(administrator)}"?;\n?')
    return (line for line in lines if not own.fullmatch(line))


class _ToolFailed(Exception):
    def __init__(self, what: str, code: int) -> None:
        super().__init__(f"{what} exited {code}")
        self.what = what
        self.code = code


@dataclass(frozen=True, slots=True)
class Docker:
    """The docker CLI. Output goes to a sink or the log, never to a message."""

    binary: str

    def inside(self, server: BackupServer, seconds: int, *command: str) -> list[str]:
        # The limit is enforced inside the container too: killing the client
        # would leave the tool running there.
        return [
            self.binary,
            "exec",
            "-i",
            "-u",
            server.os_user,
            server.container,
            "timeout",
            "-s",
            "KILL",
            str(seconds),
            *command,
        ]

    def run(
        self,
        argv: Sequence[str],
        *,
        what: str,
        log: IO[bytes],
        seconds: int,
        stdin: Path | None = None,
        sink: Callable[[bytes], object] | None = None,
    ) -> None:
        source = open(stdin, "rb") if stdin else None
        try:
            proc = subprocess.Popen(  # noqa: S603  # nosec B603 -- argv, no shell
                list(argv),
                stdin=source or subprocess.DEVNULL,
                stdout=subprocess.PIPE if sink else log,
                stderr=log,
            )
            watchdog = threading.Timer(seconds + _GRACE_SECONDS, proc.kill)
            watchdog.start()
            try:
                if sink and proc.stdout:
                    while block := proc.stdout.read(_CHUNK):
                        sink(block)
                code = proc.wait()
            finally:
                watchdog.cancel()
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
                if proc.stdout:
                    proc.stdout.close()
        finally:
            if source:
                source.close()
        if code != 0:
            raise _ToolFailed(what, code)

    def output(
        self, argv: Sequence[str], *, what: str, log: IO[bytes], seconds: int
    ) -> str:
        found = bytearray()
        self.run(argv, what=what, log=log, seconds=seconds, sink=found.extend)
        return found.decode("utf-8", "replace")

    def query(
        self,
        server: BackupServer,
        sql: str,
        *,
        what: str,
        log: IO[bytes],
        seconds: int,
        database: str | None = None,
    ) -> str:
        psql = (
            "psql",
            "-X",
            "-q",
            "-A",
            "-t",
            "-v",
            "ON_ERROR_STOP=1",
            "--no-password",
            "-U",
            server.user,
            "-d",
            database or server.database,
            "-c",
            sql,
        )
        return self.output(
            self.inside(server, seconds, *psql), what=what, log=log, seconds=seconds
        )


@dataclass(frozen=True, slots=True)
class BackupRun:
    manifest_path: Path
    manifest: dict[str, Any] = field(repr=False)

    @property
    def holds(self) -> tuple[str, ...]:
        """Why nothing may be deleted and someone must look. Empty when fine."""
        return tuple(self.manifest["holds"])

    def artifact(self, role: str) -> tuple[Path, dict[str, Any]]:
        entry = next(a for a in self.manifest["artifacts"] if a["role"] == role)
        return self.manifest_path.parent / entry["file"], entry


def dataset_folder(root: Path, environment: str, product: str, dataset: str) -> Path:
    return root / environment / product / dataset


def _refuse_key_folder(root: Path) -> None:
    """An app's main key never travels with its backups: the backup root and a
    key folder may not contain one another, and no key file may lie under it."""
    there = root.resolve()
    named = [os.environ.get("DOTMAC_APP_KEY_DIR", ""), _APP_KEY_ROOT]
    named += [
        os.path.dirname(os.environ.get(name, ""))
        for name in ("DOTMAC_WEB_KEYS_FILE", "DOTMAC_WORKER_KEYS_FILE")
    ]
    for keys in (Path(value).resolve() for value in named if value):
        if there.is_relative_to(keys) or keys.is_relative_to(there):
            raise PreconditionFailed(
                f"the backup folder {root} and the app key folder {keys} overlap; "
                "a backup never includes a key"
            )
    if root.is_dir():
        for pattern in ("main.key", "web.keys", "worker.keys"):
            if found := next(root.rglob(pattern), None):
                raise PreconditionFailed(
                    f"{found} is an app key file inside the backup folder; move it"
                )


def _private_folders(folder: Path) -> None:
    """The root and the three folders below it, 0700.

    A root that holds files and was not made by this tool is refused rather than
    closed to whoever else uses it.
    """
    root = folder.parents[2]
    _refuse_key_folder(root)
    mark = root / _ROOT_MARK
    root.parent.mkdir(parents=True, exist_ok=True)
    created = not root.exists()
    if not created and not mark.exists() and any(root.iterdir()):
        raise PreconditionFailed(
            f"{root} holds other files and was not made by this tool; give an "
            "empty or new folder"
        )
    for level in (root, folder.parents[1], folder.parents[0], folder):
        new = not level.exists()
        level.mkdir(mode=0o700, exist_ok=True)
        os.chmod(level, 0o700)
        if new:
            _sync_folder(level.parent)
    with suppress(FileExistsError):
        _private_file(mark).close()


def _private_file(path: Path) -> IO[bytes]:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    return os.fdopen(fd, "wb")


@contextmanager
def dataset_lock(folder: Path, *, wait_seconds: int = 0) -> Iterator[None]:
    """One run, rehearsal or retention at a time. A second one never skips.

    Not re-entrant: what a run does after its capture runs inside its own lock.
    """
    _private_folders(folder)
    fd = os.open(folder / ".lock", os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        deadline = time.monotonic() + wait_seconds
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise LockUnavailableError(
                        f"another backup or rehearsal holds {folder.name!r} "
                        f"(waited {wait_seconds}s)"
                    ) from None
                time.sleep(0.2)
        yield
    finally:
        os.close(fd)


def _scan(folder: Path) -> tuple[list[tuple[Path, dict[str, Any]]], list[str]]:
    found: list[tuple[Path, dict[str, Any]]] = []
    broken: list[str] = []
    for path in folder.glob(f"*{MANIFEST_SUFFIX}"):
        try:
            data = json.loads(path.read_text("utf-8"))
            if data["schema"] != SCHEMA or not isinstance(data["holds"], list):
                raise ValueError("schema")
            int(data["created_at_epoch"])
            int(data["sequence"])
        except (OSError, ValueError, KeyError, TypeError):
            broken.append(path.name)
            continue
        found.append((path, data))
    # The run number decides what is newest: a clock can be wrong, and a name
    # is made from the clock.
    found.sort(key=lambda item: (item[1]["sequence"], item[1]["created_at_epoch"]))
    return found, sorted(broken)


def manifests(folder: Path) -> list[tuple[Path, dict[str, Any]]]:
    """Complete, readable runs, oldest first."""
    return _scan(folder)[0]


def unreadable_manifests(folder: Path) -> list[str]:
    return _scan(folder)[1]


class _Hashing:
    """Hashes and counts exactly the bytes that reach the file."""

    def __init__(self, handle: IO[bytes], algorithm: str) -> None:
        self._handle = handle
        self.digest = hashlib.new(algorithm)
        self.size = 0

    def write(self, data: bytes) -> int:
        self.digest.update(data)
        self.size += len(data)
        return self._handle.write(data)

    def flush(self) -> None:
        self._handle.flush()


@contextmanager
def _artifact(
    folder: Path,
    name: str,
    role: str,
    done: list[dict[str, Any]],
    algorithm: str,
    *,
    compress: bool,
) -> Iterator[Callable[[bytes], object]]:
    """Write `<name>.part`, fsync it and record it. Renaming comes later."""
    with _private_file(folder / f"{name}.part") as handle:
        hashing = _Hashing(handle, algorithm)
        if compress:
            with gzip.GzipFile(fileobj=hashing, mode="wb", mtime=0) as packed:
                yield packed.write
        else:
            yield hashing.write
        handle.flush()
        os.fsync(handle.fileno())
    if not hashing.size:
        raise StepFailed("backup", f"the {role} capture is empty")
    done.append(
        {
            "role": role,
            "file": name,
            "bytes": hashing.size,
            "digest": hashing.digest.hexdigest(),
        }
    )


def _sync_folder(folder: Path) -> None:
    fd = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _image(docker: Docker, server: BackupServer, log: IO[bytes]) -> dict[str, Any]:
    """The running container's image. The container itself is never inspected:
    that would load its whole environment."""
    listing = [
        docker.binary,
        "ps",
        # Cut short, a container run by digest is listed as part of the digest,
        # which names no image.
        "--no-trunc",
        "--filter",
        f"name=^/{re.escape(server.container)}$",
        "--format",
        "{{.Image}}",
    ]
    found = docker.output(
        listing, what="listing the database container", log=log, seconds=60
    ).split()
    if len(found) != 1:
        raise StepFailed("backup", f"container {server.container!r} is not running")
    inspected = json.loads(
        docker.output(
            [docker.binary, "image", "inspect", found[0]],
            what="reading the database image",
            log=log,
            seconds=60,
        )
    )[0]
    return {
        "reference": found[0],
        "id": inspected["Id"],
        "digests": inspected.get("RepoDigests") or [],
    }


def _rows(
    docker: Docker,
    server: BackupServer,
    log: IO[bytes],
    seconds: int,
    database: str | None = None,
) -> dict[str, int]:
    text = docker.query(
        server,
        _ROWS_SQL,
        what="counting rows",
        log=log,
        seconds=seconds,
        database=database,
    )
    counts = (line.rpartition("|") for line in text.split("\n") if line)
    return {table: int(count) for table, _, count in counts}


#: The tables of the files module. Which of their bytes a backup of ours holds
#: is declared (a `volume` dataset's `storage_code`), never told by a name.
_FILE_TABLES: Final = ("mod_files.stored_files", "mod_files.platform_stored_files")


def _stored_files(
    docker: Docker,
    server: BackupServer,
    rows: Mapping[str, int],
    log: IO[bytes],
    seconds: int,
) -> dict[str, dict[str, Any]]:
    """Files and bytes per storage code that the database records. Codes and
    counts only: no key, name or address is read."""
    stored: dict[str, dict[str, Any]] = {}
    for table in _FILE_TABLES:
        if not rows.get(table):
            continue
        found = docker.query(
            server,
            "SELECT provider_code || '|' || count(*) || '|' "  # noqa: S608  # nosec B608 -- constants
            f"|| coalesce(sum(size_bytes), 0) FROM {table} "
            "WHERE purged_at IS NULL GROUP BY provider_code",
            what="reading where files are",
            log=log,
            seconds=seconds,
        )
        for line in found.split("\n"):
            if not line:
                continue
            code, number, size = line.rsplit("|", 2)
            entry = stored.setdefault(code, {"files": 0, "bytes": 0})
            entry["files"] += int(number)
            entry["bytes"] += int(size)
    return stored


def _outside(stored: Mapping[str, Mapping[str, int]]) -> dict[str, int]:
    """Storage code to the number of files no run of ours holds."""
    return {
        code: entry["files"]
        for code, entry in stored.items()
        if not entry.get("volume")
    }


def _volume_is_current(folder: Path, dataset: BackupDataset, now: int) -> bool:
    """Whether a volume dataset's newest run is there, whole by size, without a
    hold and not late (the health check's own allowance)."""
    runs, broken = _scan(folder)
    if broken or not runs:
        return False
    path, newest = runs[-1]
    interval = dataset.expected_backup_interval_seconds
    try:
        if newest["engine"] != "volume" or newest["holds"]:
            return False
        if now - newest["created_at_epoch"] > interval + max(3600, interval // 4):
            return False
        return bool(newest["artifacts"]) and all(
            (path.parent / entry["file"]).stat().st_size == entry["bytes"]
            for entry in newest["artifacts"]
        )
    except (OSError, KeyError, TypeError):
        return False


def _cover(
    stored: Mapping[str, dict[str, Any]],
    datasets: Iterable[BackupDataset],
    folder: Path,
    now: int,
) -> None:
    """Say on each storage code which volume dataset holds its files: `volume`,
    or `declared` when one names it and has no current run. Where several name
    one code, every one of them must be current."""
    for dataset in datasets:
        source = dataset.volume
        if source is None or source.storage_code not in stored:
            continue
        entry = stored[source.storage_code]
        if "declared" in entry:
            continue
        if _volume_is_current(folder.parent / dataset.code, dataset, now):
            entry["volume"] = dataset.code
        else:
            entry.pop("volume", None)
            entry["declared"] = dataset.code


#: The only environment names that are not production: the kernel's own words
#: for development and test. The tool knows an environment by the name a run is
#: taken under and by nothing else, so any other name counts as production.
_NOT_PRODUCTION: Final = frozenset(
    {"dev", "development", "local", "test", "testing", "ci"}
)


def _left_to_provider(dataset: BackupDataset, environment: str) -> bool:
    """The dataset's switch, which in production lifts nothing: until there is a
    second copy and deleted bytes wait for the oldest kept run, the hold stays."""
    return (
        dataset.outside_files_kept_by_provider is True
        and environment in _NOT_PRODUCTION
    )


def _files_hold(
    previous: list[tuple[Path, dict[str, Any]]],
    outside: Mapping[str, int],
    accept: Mapping[str, str],
    *,
    left_to_provider: bool,
    files_judged: bool = False,
) -> tuple[list[str], dict[str, int]]:
    """The hold for files in no backup of ours, and the number per storage code
    that a person has accepted. Like every hold, an accepted one stays accepted
    against the last good run; one file more under a code holds again.

    `files_judged`: a deploy's second run. Its `prepare` judged the files; no
    hold here and nothing new accepted, so the next run holds again."""
    good = [data for _, data in previous if not data["holds"]]
    before = good[-1].get("files", {}).get("accepted", {}) if good else {}
    allowed = {code: min(n, int(before.get(code, 0))) for code, n in outside.items()}
    kept = {code: n for code, n in allowed.items() if n}
    if (
        files_judged
        or left_to_provider
        or all(n <= allowed[code] for code, n in outside.items())
    ):
        return [], kept
    hold = f"files-outside:{sum(outside.values())}"
    return [hold], dict(outside) if hold in accept else kept


_STORAGE_CODE: Final = re.compile(r"^[a-z][a-z0-9_-]{1,31}$")
#: How every sentence about a database run's files begins.
_DATABASE_ONLY: Final = "database only; files"


def files_sentence(manifest: Mapping[str, Any]) -> str:
    """What one database run says of the files its database records: the same
    words wherever the run is spoken of. Codes and counts only. Empty for a run
    that is not of a PostgreSQL database, or whose database records no file."""
    if manifest.get("engine") != "postgres":
        return ""
    fact = manifest.get("files")
    if fact is None:
        return f"{_DATABASE_ONLY}: not recorded in this backup"
    try:
        parts = []
        for code, entry in sorted(fact["storages"].items()):
            name = code if _STORAGE_CODE.fullmatch(code) else "unknown"
            where = "in no backup of ours"
            if volume := entry.get("volume"):
                where = f"in volume dataset {volume}'s own runs, not in this one"
            elif declared := entry.get("declared"):
                where += f" (volume dataset {declared} has no current run)"
            parts.append(
                f"{name} {int(entry['files'])} file(s) {int(entry['bytes'])} "
                f"bytes, {where}"
            )
    except (AttributeError, KeyError, TypeError, ValueError):
        return f"{_DATABASE_ONLY}: not readable in this backup"
    if not parts:
        return ""
    return f"{_DATABASE_ONLY}, counted after the dump: {'; '.join(parts)}"


def files_in_no_backup(manifest: Mapping[str, Any]) -> bool:
    """Whether the run records files that no backup of ours holds."""
    try:
        return bool(_outside(manifest["files"]["storages"]))
    except (AttributeError, KeyError, TypeError):
        return False


#: Said by `validate`, `app init` and, as `files-not-named`, the nightly health.
FILES_NOT_NAMED: Final = (
    "files kept on this server are in no backup until the volume dataset that "
    "holds them names storage_code (for the usual store: local_disk); the first "
    "upgrade with a file is held"
)


def files_not_named(datasets: Iterable[BackupDataset], *, uploads: bool) -> bool:
    """A database is backed up, the application has files of its own, and no
    volume dataset says which storage it holds. `uploads`: a running role has a
    declared volume, or, where only `[backup]` is read, a run is held for files."""
    declared = tuple(datasets)
    return (
        uploads
        and any(d.kind == "postgres" for d in declared)
        and not any(d.volume is not None and d.volume.storage_code for d in declared)
    )


def _app_keys(
    docker: Docker, server: BackupServer, log: IO[bytes], seconds: int
) -> list[str]:
    """The ids of the main keys this database was written under. No secrets."""
    text = docker.query(
        server,
        "SELECT key_id FROM public.app_key_checks ORDER BY key_id",
        what="reading the key ids",
        log=log,
        seconds=seconds,
    )
    return [line for line in text.split("\n") if line]


def _catalogue(
    docker: Docker,
    server: BackupServer,
    log: IO[bytes],
    seconds: int,
    database: str | None = None,
) -> list[str]:
    text = docker.query(
        server,
        CATALOGUE_SQL,
        what="reading roles and rights",
        log=log,
        seconds=seconds,
        database=database,
    )
    return sorted(line for line in text.split("\n") if line)


def _empty_tables(
    docker: Docker,
    server: BackupServer,
    log: IO[bytes],
    seconds: int,
    database: str | None = None,
) -> list[str]:
    empty = []
    for table in server.not_empty:
        found = docker.query(
            server,
            f"SELECT EXISTS (SELECT 1 FROM {table})",  # noqa: S608  # nosec B608 -- validated identifier
            what=f"checking {table}",
            log=log,
            seconds=seconds,
            database=database,
        ).strip()
        if found != "t":
            empty.append(table)
    return empty


def known_databases(
    datasets: Iterable[BackupDataset], container: str
) -> frozenset[str]:
    """Every database this file accounts for on one container's server."""
    known: set[str] = set()
    for dataset in datasets:
        if dataset.server is not None and dataset.server.container == container:
            known.add(dataset.server.database)
            known.update(dataset.server.not_backed_up)
    return frozenset(known)


#: What the deploy engine's restore leaves beside a database: the one it put
#: aside, with the time, and a copy it has not finished.
_KEPT: Final = r"(_failed_(?P<at>[0-9]{9,11})|_r[0-9a-f]{6})"


def kept_databases(databases: Iterable[str], known: frozenset[str]) -> dict[str, int]:
    """Name to the time it was put aside (0 for an unfinished copy)."""
    found = {}
    for name in databases:
        for base in known:
            match = re.fullmatch(re.escape(base) + _KEPT, name)
            if match and name not in known:
                found[name] = int(match["at"] or 0)
    return found


def _dump_bytes(manifest: Mapping[str, Any]) -> int:
    return int(next(a["bytes"] for a in manifest["artifacts"] if a["role"] == "dump"))


def _lasting(rows: Mapping[str, int], expiring: set[str]) -> dict[str, int]:
    return {name: count for name, count in rows.items() if name not in expiring}


def _holds(
    previous: list[tuple[Path, dict[str, Any]]],
    server: BackupServer,
    facts: dict[str, Any],
    rows: dict[str, int],
    dump_bytes: int,
    known: frozenset[str],
    broken: list[str],
    now: int,
) -> list[str]:
    """Compared with the last run that had nothing wrong, so a change stays
    flagged until it is accepted rather than becoming normal the next night."""
    holds = [
        f"database-not-named:{name}" for name in facts["databases"] if name not in known
    ]
    if broken:
        holds.append("unreadable-manifest")
    if previous and now <= previous[-1][1]["created_at_epoch"]:
        holds.append("clock-went-back")
    good = [
        data
        for _, data in previous
        if all(hold.startswith("files-outside:") for hold in data["holds"])
    ]
    if not good:
        return holds
    last = good[-1]
    if last["system_identifier"] != facts["system_identifier"]:
        holds.append("server-changed")
    keep = (100 - server.shrink_percent) / 100
    if (
        facts["database_bytes"] < last["database_bytes"] * keep
        or dump_bytes < _dump_bytes(last) * keep
    ):
        holds.append("database-shrank")
    before = last["rows"]
    if sum(rows.values()) < sum(before.values()) * keep:
        holds.append("rows-dropped:total")
    for table, count in sorted(before.items()):
        # Other tables, such as work queues, may rightly empty; the total
        # and the size still catch a real loss.
        if table in server.not_empty and rows.get(table, 0) < count * keep:
            holds.append(f"rows-dropped:{table}")
    return holds


def run_backup(
    *,
    product: str,
    environment: str,
    dataset: BackupDataset,
    server: BackupServer,
    docker: Docker,
    root: Path = DEFAULT_ROOT,
    lock_wait_seconds: int = 0,
    after: Callable[[BackupRun], None] | None = None,
    **options: Any,
) -> BackupRun:
    """Capture, read back and record one run, or leave nothing that looks like one.

    `options` are those of `_capture`. `after` runs inside the same lock, with
    the run already complete: a failure there keeps the local run.
    """
    folder = dataset_folder(root, environment, product, dataset.code)
    with dataset_lock(folder, wait_seconds=lock_wait_seconds):
        run = _capture(
            folder,
            product=product,
            environment=environment,
            dataset=dataset,
            server=server,
            docker=docker,
            **options,
        )
        if after is not None:
            after(run)
    return run


@contextmanager
def dataset_locks(
    root: Path,
    environment: str,
    product: str,
    codes: Iterable[str],
    *,
    wait_seconds: int = 0,
) -> Iterator[None]:
    """Several datasets' locks, always taken in the same order."""
    with ExitStack() as stack:
        for code in sorted(codes):
            folder = dataset_folder(root, environment, product, code)
            stack.enter_context(dataset_lock(folder, wait_seconds=wait_seconds))
        yield


@contextmanager
def capture_before_change(
    *,
    product: str,
    environment: str,
    datasets: Sequence[BackupDataset],
    servers: Mapping[str, BackupServer],
    docker: Docker,
    root: Path = DEFAULT_ROOT,
    lock_wait_seconds: int = 1800,
    after: Callable[[BackupDataset, BackupRun], None] | None = None,
    files_judged: bool = False,
    **options: Any,
) -> Iterator[list[BackupRun]]:
    """What a deploy does before it changes a database.

    Backs up every dataset whose `before_deploy` is not false, from
    `servers[code]`, keeps all their locks until the block ends (so no other run,
    rehearsal or clean-up interleaves with the migration), and refuses to enter
    the block when any run is held.
    """
    # A migration changes no files; the scheduled backup has those.
    wanted = [
        d for d in datasets if d.before_deploy is not False and d.kind != "volume"
    ]
    codes = [d.code for d in wanted]
    with dataset_locks(
        root, environment, product, codes, wait_seconds=lock_wait_seconds
    ):
        runs = []
        for dataset in wanted:
            server = servers[dataset.code]
            known = {server.database, *server.not_backed_up}
            for other in datasets:
                # A dataset left to the night is still accounted for.
                there = servers.get(other.code) or other.server
                if there is not None and there.container == server.container:
                    known.add(there.database)
            run = _capture(
                dataset_folder(root, environment, product, dataset.code),
                product=product,
                environment=environment,
                dataset=dataset,
                server=server,
                docker=docker,
                known=frozenset(known),
                datasets=datasets,
                files_judged=files_judged,
                **options,
            )
            if after is not None:
                after(dataset, run)
            runs.append(run)
        held = {r.manifest["dataset"]: list(r.holds) for r in runs if r.holds}
        if held:
            said = "".join(
                f". {r.manifest['dataset']}: {text}"
                for r in runs
                if r.holds and (text := files_sentence(r.manifest))
            )
            raise StepFailed(
                "backup",
                f"the runs are kept, but {held}; nothing is changed until someone "
                f"has looked and accepted it{said}",
            )
        yield runs


def _capture(
    folder: Path,
    *,
    product: str,
    environment: str,
    dataset: BackupDataset,
    server: BackupServer,
    docker: Docker,
    known: frozenset[str] | None = None,
    timeout_seconds: int = 3600,
    reserve_bytes: int = 1024**3,
    accept: Mapping[str, str] | None = None,
    accepted_by: str = "",
    revision: str = "",
    clock: Callable[[], float] = time.time,
    datasets: Sequence[BackupDataset] = (),
    files_judged: bool = False,
) -> BackupRun:
    """One run, inside a lock the caller holds.

    `known` names the databases on this server that are accounted for. `accept`
    maps a hold, by its exact name, to the reason a person gives.
    """
    seconds = timeout_seconds
    accept = dict(accept or {})
    if accept and not (accepted_by and all(v.strip() for v in accept.values())):
        raise PreconditionFailed("accepting a hold needs a person and a reason")
    if any(hold.startswith("database-not-named:") for hold in accept):
        raise PreconditionFailed(
            "a database that no dataset names is not accepted away: declare it, "
            "or list it in not_backed_up with a reason"
        )
    if known is None:
        known = frozenset({server.database, *server.not_backed_up})
    own = re.compile(rf"{re.escape(dataset.code)}_\d{{8}}_\d{{6}}\..*\.part")
    for leftover in folder.iterdir():
        if own.fullmatch(leftover.name):
            leftover.unlink()
    previous, broken = _scan(folder)
    now = int(clock())
    # A name taken (a run in the same second) moves the name on, not the time
    # the run records.
    named = now
    while True:
        stamp = time.strftime("%Y%m%d_%H%M%S", time.gmtime(named))
        stem = f"{dataset.code}_{stamp}"
        if not any(folder.glob(f"{stem}.*")):
            break
        named += 1
    log_path = folder / f"{stem}.log"
    artifacts: list[dict[str, Any]] = []
    step = "preflight"
    with _private_file(log_path) as log:
        try:
            image = _image(docker, server, log)

            def at(name: str) -> None:
                nonlocal step
                step = name

            if dataset.kind == "mongodb":
                from . import dataset_mongo

                facts, rows = dataset_mongo.capture_run(
                    folder=folder,
                    stem=stem,
                    dataset=dataset,
                    server=server,
                    docker=docker,
                    log=log,
                    log_path=log_path,
                    seconds=seconds,
                    reserve_bytes=reserve_bytes,
                    previous=previous,
                    artifacts=artifacts,
                    at=at,
                )
                keys: list[str] = []
                # The whole server is dumped, so nothing in it is left out.
                known |= set(facts["databases"])
            else:
                facts, rows, keys = _capture_postgres(
                    folder=folder,
                    stem=stem,
                    dataset=dataset,
                    server=server,
                    docker=docker,
                    log=log,
                    seconds=seconds,
                    reserve_bytes=reserve_bytes,
                    previous=previous,
                    artifacts=artifacts,
                    at=at,
                )

            step = "record"
            # A collection the server empties by itself is no sign of loss.
            expiring = set(facts.get("expiring", ()))
            compared = [
                (path, {**d, "rows": _lasting(d["rows"], expiring)})
                for path, d in previous
            ]
            kept = kept_databases(facts["databases"], known)
            found = _holds(
                compared,
                server,
                facts,
                _lasting(rows, expiring),
                _dump_bytes({"artifacts": artifacts}),
                known | set(kept),
                broken,
                now,
            )
            files: dict[str, Any] = {}
            if (stored := facts.get("stored")) is not None:
                _cover(stored, datasets, folder, now)
                held, accepted = _files_hold(
                    previous,
                    _outside(stored),
                    accept,
                    left_to_provider=_left_to_provider(dataset, environment),
                    files_judged=files_judged,
                )
                found += held
                files = {
                    "files": {
                        "counted": "after the dump",
                        "storages": stored,
                        "accepted": accepted,
                    }
                }
            manifest = {
                "schema": SCHEMA,
                "product": product,
                "environment": environment,
                "dataset": dataset.code,
                "engine": dataset.kind,
                "sequence": 1
                + max((data["sequence"] for _, data in previous), default=0),
                "created_at_epoch": now,
                "database": server.database,
                "database_bytes": facts["database_bytes"],
                "system_identifier": facts["system_identifier"],
                "server_version": facts["server_version"],
                "administrator": facts.get("administrator", ""),
                **({"expiring": sorted(expiring)} if "expiring" in facts else {}),
                **({"one_moment": False} if "one_moment" in facts else {}),
                "databases_in_server": facts["databases"],
                "kept_databases": kept,
                "rows": rows,
                "image": image,
                "app_key_ids": keys,
                "holds": [h for h in found if h not in accept],
                "accepted": {
                    "by": accepted_by,
                    "holds": {h: accept[h] for h in found if h in accept},
                },
                "revision": revision,
                "checksum": dataset.checksum,
                "artifacts": artifacts,
                **files,
            }
            for entry in artifacts:
                os.replace(folder / f"{entry['file']}.part", folder / entry["file"])
            target = folder / f"{stem}{MANIFEST_SUFFIX}"
            with _private_file(folder / f"{target.name}.part") as handle:
                handle.write(json.dumps(manifest, indent=2).encode())
                handle.flush()
                os.fsync(handle.fileno())
            # The files must be on disk under their names before the manifest
            # says they are there.
            _sync_folder(folder)
            os.replace(folder / f"{target.name}.part", target)
            _sync_folder(folder)
        except BaseException as error:
            _discard(folder, stem, step)
            where = f"{dataset.code}: {step}"
            if isinstance(error, _ToolFailed):
                raise StepFailed(
                    "backup",
                    f"{where}: {error.what} exited {error.code}; "
                    f"its output is in {log_path.name}",
                    exit_code=GLOBALS_EXIT if step == "globals" else error.code,
                ) from None
            if isinstance(error, StepFailed) and step == "globals":
                error.exit_code = GLOBALS_EXIT
            if isinstance(error, OSError):
                reason = error.strerror or type(error).__name__
                raise StepFailed("backup", f"{where}: {reason}") from None
            raise
    return BackupRun(target, manifest)


def _capture_postgres(
    *,
    folder: Path,
    stem: str,
    dataset: BackupDataset,
    server: BackupServer,
    docker: Docker,
    log: IO[bytes],
    seconds: int,
    reserve_bytes: int,
    previous: list[tuple[Path, dict[str, Any]]],
    artifacts: list[dict[str, Any]],
    at: Callable[[str], None],
) -> tuple[dict[str, Any], dict[str, int], list[str]]:
    """The globals, the dump, its full read and the catalogue."""
    facts = json.loads(
        docker.query(
            server,
            _FACTS_SQL,
            what="reading the server",
            log=log,
            seconds=seconds,
        )
    )
    facts["databases"] = facts["databases"] or []
    unknown = set(facts["custom_settings"]) - set(server.allowed_settings)
    if unknown:
        raise StepFailed(
            "backup",
            f"custom setting(s) {sorted(unknown)} would be captured in "
            "clear; list them in allowed_settings if they are not secrets",
        )
    if facts["tablespaces"]:
        raise StepFailed(
            "backup", "the server has tablespaces, which cannot be restored"
        )
    if facts["passwords_in_objects"]:
        raise StepFailed(
            "backup",
            "a foreign server, user mapping or subscription holds a password "
            "that would be captured in clear",
        )
    _need_room(folder, previous, reserve_bytes, facts["database_bytes"])
    if empty := _empty_tables(docker, server, log, seconds):
        raise StepFailed("backup", f"table(s) {empty} hold no row")
    keys = _app_keys(docker, server, log, seconds) if facts["app_keys"] else []
    before = _catalogue(docker, server, log, seconds)

    at("globals")
    text = bytearray()
    name = f"{stem}.globals.sql.gz"
    with _artifact(
        folder, name, "globals", artifacts, dataset.checksum, compress=True
    ) as to:

        def both(data: bytes) -> None:
            text.extend(data)
            to(data)

        docker.run(
            docker.inside(
                server,
                seconds,
                "pg_dumpall",
                "--no-password",
                "-U",
                server.user,
                "--globals-only",
                "--no-role-passwords",
            ),
            what="pg_dumpall",
            log=log,
            seconds=seconds,
            sink=both,
        )
    if not re.search(rb"^CREATE ROLE ", bytes(text), re.M):
        raise StepFailed("backup", "the globals capture holds no role")
    if re.search(rb"PASSWORD\s+'", bytes(text), re.I):
        raise StepFailed("backup", "the globals capture holds password material")

    at("dump")
    dump = f"{stem}.dump"
    with _artifact(
        folder, dump, "dump", artifacts, dataset.checksum, compress=False
    ) as to:
        docker.run(
            docker.inside(
                server,
                seconds,
                "pg_dump",
                "--no-password",
                "-U",
                server.user,
                "-d",
                server.database,
                "-Fc",
            ),
            what="pg_dump",
            log=log,
            seconds=seconds,
            sink=to,
        )
    at("full read")
    # `--list` reads only the table of contents; a dump cut in half
    # passes it. This reads every block.
    docker.run(
        docker.inside(server, seconds, "pg_restore", "-f", "/dev/null"),
        what="pg_restore",
        log=log,
        seconds=seconds,
        stdin=folder / f"{dump}.part",
    )

    at("catalogue")
    rows = _rows(docker, server, log, seconds)
    facts["stored"] = _stored_files(docker, server, rows, log, seconds)
    if _catalogue(docker, server, log, seconds) != before:
        raise StepFailed("backup", "roles or rights changed during the run; run again")
    name = f"{stem}.catalogue.gz"
    with _artifact(
        folder, name, "catalogue", artifacts, dataset.checksum, compress=True
    ) as to:
        to("\n".join(before).encode())
    return facts, rows, keys


def _need_room(
    folder: Path,
    previous: list[tuple[Path, dict[str, Any]]],
    reserve_bytes: int,
    database_bytes: int,
) -> None:
    last = sum(a["bytes"] for a in previous[-1][1]["artifacts"]) if previous else 0
    needed = reserve_bytes + (2 * last if last else database_bytes)
    if shutil.disk_usage(folder).free < needed:
        raise StepFailed("backup", f"not enough free space: {needed} bytes are needed")


def _discard(folder: Path, stem: str, step: str) -> None:
    """Remove this run's files, keep its log, and say where it stopped."""
    for path in folder.glob(f"{stem}.*"):
        if path.name != f"{stem}.log":
            with suppress(OSError):
                path.unlink()
    # A full disk may refuse even this; the missing manifest already says it.
    with suppress(OSError), _private_file(folder / f"{stem}.FAILED") as handle:
        handle.write(f"failed at: {step}\n".encode())


def _marker(manifest_path: Path) -> Path:
    stem = manifest_path.name.removesuffix(MANIFEST_SUFFIX)
    return manifest_path.parent / f"{stem}.needed"


def keep_run(manifest_path: Path, until: float | None) -> None:
    """A deploy engine still needs this run: no clean-up removes it until then.
    `None` while the deploy or restore that may need it is unfinished."""
    path = _marker(manifest_path)
    part = path.with_name(f"{path.name}.part")
    part.unlink(missing_ok=True)
    with _private_file(part) as handle:
        handle.write(b"open" if until is None else str(int(until)).encode())
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(part, path)
    _sync_folder(path.parent)


def run_needed(manifest_path: Path, now: float) -> bool:
    """A mark that cannot be read counts as needed."""
    try:
        return now < int(_marker(manifest_path).read_text("ascii"))
    except FileNotFoundError:
        return False
    except (OSError, ValueError):
        return True


def verify_run(manifest_path: Path) -> list[str]:
    """Every file present, unchanged and, where compressed, readable to the end."""
    try:
        manifest = json.loads(manifest_path.read_text("utf-8"))
        entries = manifest["artifacts"]
        algorithm = manifest["checksum"]
        if algorithm not in BackupDataset.CHECKSUMS:
            return ["the manifest names an unknown checksum"]
        roles = {a["role"] for a in entries}
        wanted = {"dump", "catalogue"}
        if manifest["engine"] not in ("mongodb", "volume"):
            wanted.add("globals")
        if manifest["schema"] != SCHEMA or roles != wanted:
            return ["the manifest is not a complete backup manifest"]
    except (OSError, ValueError, KeyError, TypeError):
        return ["the manifest cannot be read"]
    problems = []
    for entry in entries:
        name = entry["file"]
        if Path(name).name != name:
            return ["the manifest names a file outside its folder"]
        digest, size = hashlib.new(algorithm), 0
        try:
            with open(manifest_path.parent / name, "rb") as handle:
                while block := handle.read(_CHUNK):
                    digest.update(block)
                    size += len(block)
            if size != entry["bytes"] or digest.hexdigest() != entry["digest"]:
                problems.append(f"{name} is not the file that was written")
            elif name.endswith(".gz"):
                with gzip.open(manifest_path.parent / name, "rb") as packed:
                    while packed.read(_CHUNK):
                        pass
        except (OSError, EOFError, zlib.error):
            problems.append(f"{name} cannot be read to the end")
    return problems
