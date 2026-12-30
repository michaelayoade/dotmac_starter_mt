"""One main key per application, the files derived from it, and their life.

    <dir>/main.key            the main key            root only; in no container
    <dir>/web/web.keys        settings key + public sealing half   web and worker
    <dir>/worker/worker.keys  private sealing half            outside worker only
    <dir>/signing/signing.keys  seals the signing keys        the signer only

`<dir>` is `DOTMAC_APP_KEY_DIR`, default `/etc/dotmac/app-keys/<DOTMAC_APP_NAME>`.
Mount role FOLDERS into containers, never `<dir>`. Every file names its
application and installation; another one refuses it.

`dotmac-app-key create | publish | export | import | rotate | rewrite | retire |
forget-keys | reset-lost | pause | confirm-restore | detach-copy | check |
status`. No
command takes a key or a passphrase as an argument, and none prints one.

First start: migrate, `create`, `export`, start. Rotation: STOP web and workers,
`rotate`, `export`, start, `rewrite`, `retire`. `rotate` refuses while anything
is connected; `rewrite` and `retire` refuse until the active key has a verified
copy. The database also refuses a write under a key that is not active (kernel
0042 `app_key_guard`).

A retired key stays in main.key, and so in every later export, until
`forget-keys` finds that no kept backup's manifest names it (`app_key_ids`).

A restored database: `pause` (the restore tool, with the backup's time, which
also ends every sign-in; `ensure` does it where rows were put back by hand),
`publish` or `import`, then `confirm-restore --apply`; until then
`outside_paused` is true. Rows restored by hand into the SAME tables keep the
mark and nothing notices: run `pause --backup-time` by hand then. A test copy of
live data never gets the live key: `detach-copy`, never in production; the copy
stays shut for good. A key lost with no copy:
`reset-lost`, which leaves outside work paused. These three are dry runs without
`--apply`.

Settings (environment, because they are needed before the database answers):
`DOTMAC_APP_NAME` (required once a key exists), `DOTMAC_APP_KEY_DIR`,
`DOTMAC_WEB_KEYS_FILE`, `DOTMAC_WORKER_KEYS_FILE`,
`DOTMAC_APP_KEY_MIN_PASSPHRASE` (can only raise the floor of 20), and for the
command `MIGRATION_DATABASE_URL`.

`cryptography` is required (the `settings-crypto` extra).
"""

from __future__ import annotations

import argparse
import base64
import fcntl
import getpass
import hashlib
import hmac
import importlib
import json
import logging
import os
import re
import secrets
import stat
import sys
import time
import unicodedata
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final, Protocol, cast
from uuid import UUID

from sqlalchemy import (
    Connection,
    Table,
    create_engine,
    delete,
    false,
    func,
    insert,
    inspect,
    select,
    text,
    true,
    update,
)
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session

from dotmac_kernel import _hpke, record_secrets, settings_crypto, signing_key
from dotmac_kernel.audit import insert_platform_audit_event, write_audit_event
from dotmac_kernel.audit_actions import (
    AuditActionRegistry,
    AuditActionsNotInstalledError,
    active_audit_actions,
    install_audit_actions,
)
from dotmac_kernel.database_errors import install_database_error_cleaning
from dotmac_kernel.locked_reads import install_fresh_locked_reads
from dotmac_kernel.models_platform import AppKeyCheck, AppRestore
from dotmac_kernel.settings_crypto import (
    SEALED_PREFIX,
    AppKey,
    KeyringError,
    SettingPlace,
)
from dotmac_kernel.settings_models import DomainSetting

NAME_ENV_VAR = "DOTMAC_APP_NAME"
DIR_ENV_VAR = "DOTMAC_APP_KEY_DIR"
WEB_FILE_ENV_VAR = "DOTMAC_WEB_KEYS_FILE"
WORKER_FILE_ENV_VAR = "DOTMAC_WORKER_KEYS_FILE"
MIN_PASSPHRASE_ENV_VAR = "DOTMAC_APP_KEY_MIN_PASSPHRASE"  # noqa: S105  # nosec B105 - a name
DATABASE_ENV_VAR = "MIGRATION_DATABASE_URL"
DEFAULT_ROOT = "/etc/dotmac/app-keys"
_PASSPHRASE_FLOOR = 20
_PAUSED = "paused"
#: The mark of a test copy: it stays shut, and nothing overwrites it.
_COPY = "copy"
#: The times of a pause, without colons: "paused:<pause>:<backup>".
_TIME = "%Y%m%dT%H%M%SZ"
#: main.key made by `init-files`, before the database has its tables.
_FIRST = "first-start"
# The kernel's audit action for `reset-lost`.
_RESET_ACTION = "app_key.lost_reset"
_CONFIRM_ACTION = "app_key.restore_confirmed"
#: What a confirm that has to write the restore mark saves first.
_SETTLED_ACTION = "app_key.restore_settled"
_APP_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")

logger = logging.getLogger(__name__)

_MAIN_FORMAT = "dotmac-app-main-key/1"
_WEB_FORMAT = "dotmac-app-web-keys/1"
_WORKER_FORMAT = "dotmac-app-worker-keys/1"
_SIGNING_FORMAT = "dotmac-app-signing-keys/1"
_EXPORT_FORMAT = "dotmac-app-key-copy/1"
#: In the key folder's `web`, never in a backup: the restores seen here, and the
#: highest number of each series and period the restore tool could read (names
#: of series and numbers only).
_NUMBERS_FILE = "restore.numbers.json"
_NUMBERS_FORMAT = "dotmac-restore-numbers/1"
_SCRYPT = {"n": 2**17, "r": 8, "p": 1}
# The shared backup tool's run manifest.
_MANIFEST_SUFFIX = ".dmbackup.json"

key_checks = cast(Table, AppKeyCheck.__table__)
_restores = cast(Table, AppRestore.__table__)


class AppKeyError(RuntimeError):
    """The keys cannot be used. Messages carry ids and paths, never material."""


class SealedStore(Protocol):
    """A module's sealed column: only the module writes it.

    The column is named `sealed_value`, which is how `retire` finds values still
    under an old key whether or not the module was loaded.
    """

    def rewrite(self, connection: Connection, active_key_id: str) -> int:
        """Move the values onto the active key."""
        ...

    def discard(self, connection: Connection, key_ids: Sequence[str] | None) -> int:
        """Delete the rows under `key_ids`, or every row when None."""
        ...


_sealed_stores: list[SealedStore] = []

#: Run inside the command's transaction; return how many things were changed.
Hook = Callable[[Connection], int]
_detach_hooks: list[Hook] = []

#: The roads out of an application, as `--send` and `--dont-send` name them.
ROADS = ("mail", "outside", "network", "records", "files")


class Restore:
    """What a restore hook is told, and where it counts what it found.

    Rows made before the pause may have gone out since the backup: they end
    "for a person". Rows made since go out after the confirm, unless the road
    was answered "don't send"."""

    def __init__(self, before: datetime | None, dont_send: frozenset[str]) -> None:
        #: Rows made before this are old; None: no moment is known, all are.
        self.before = before
        self.dont_send = dont_send
        self.old: Counter[str] = Counter()
        self.since: Counter[str] = Counter()

    def is_old(self, made_at: Any) -> Any:
        """The condition on a column that says when a row was made."""
        return true() if self.before is None else made_at < self.before

    def is_since(self, made_at: Any) -> Any:
        return false() if self.before is None else made_at >= self.before

    def count(self, road: str, *, old: int = 0, since: int = 0) -> None:
        if road not in ROADS:
            raise ValueError(f"{road!r} is not a road")
        self.old[road] += old
        self.since[road] += since


RestoreHook = Callable[[Connection, Restore], int]
_restore_hooks: list[RestoreHook] = []
#: Run by `confirm-restore` also where nothing is paused: how many organisations
#: had confirmed another restore mark than the one beside the database.
_mark_hooks: list[Hook] = []


def register_restore_hook(hook: RestoreHook) -> None:
    """`confirm-restore`: settle this module's unfinished outside work."""
    if hook not in _restore_hooks:
        _restore_hooks.append(hook)


def register_mark_hook(hook: Hook) -> None:
    """`confirm-restore`: take the restore mark beside the database as
    confirmed."""
    if hook not in _mark_hooks:
        _mark_hooks.append(hook)


#: (schema.table, column) of secrets that may not be empty.
_copy_erasers: list[tuple[str, str]] = []


def register_copy_eraser(table: str, column: str) -> None:
    """A module's mandatory secret column: `detach-copy` can't empty it, so each
    value becomes `record_secrets.ERASED` under the copy's new key. Only there:
    `reset-lost` works on a live database and leaves this to nobody."""
    if (table, column) not in _copy_erasers:
        _copy_erasers.append((table, column))


def register_detach_hook(hook: Hook) -> None:
    """`detach-copy`: switch connections off, cancel waiting outside work."""
    if hook not in _detach_hooks:
        _detach_hooks.append(hook)


#: A module's own links: end those made before the moment (None: all).
LinkEndHook = Callable[[Connection, "datetime | None"], int]
_link_end_hooks: list[LinkEndHook] = []


def register_link_end_hook(hook: LinkEndHook) -> None:
    """End a module's own one-time links after a restore or in a copy."""
    if hook not in _link_end_hooks:
        _link_end_hooks.append(hook)


def register_sealed_store(store: SealedStore) -> None:
    if store not in _sealed_stores:
        _sealed_stores.append(store)


# -- derivation and files -----------------------------------------------------


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


def _derive(main: bytes, purpose: str) -> bytes:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    info = f"dotmac/app-key/v1/{purpose}".encode()
    return HKDF(hashes.SHA256(), 32, None, info).derive(main)


def _settings_check(settings_key: str, key_id: str) -> str:
    message = f"dotmac/app-key/settings-check/v1|{key_id}".encode()
    return hmac.new(settings_key.encode(), message, hashlib.sha256).hexdigest()


@dataclass(frozen=True)
class _Main:
    key_id: str
    status: str
    main: bytes = field(repr=False)

    def derived(self) -> AppKey:
        from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

        private = _derive(self.main, "outside")
        return AppKey(
            key_id=self.key_id,
            active=self.status == "active",
            settings_key=base64.urlsafe_b64encode(
                _derive(self.main, "settings")
            ).decode(),
            outside_public=_hpke.public_bytes(
                X25519PrivateKey.from_private_bytes(private)
            ),
            outside_private=private,
        )


def app_name() -> str:
    """This application's name, a deployment value. No default: two apps on one
    host must never agree by accident."""
    name = os.environ.get(NAME_ENV_VAR, "").strip()
    if not _APP_NAME.fullmatch(name):
        raise AppKeyError(f"set {NAME_ENV_VAR} to this application's short name")
    return name


def key_dir() -> Path:
    configured = os.environ.get(DIR_ENV_VAR, "").strip()
    return Path(configured) if configured else Path(DEFAULT_ROOT) / app_name()


def _web_file(directory: Path) -> Path:
    configured = os.environ.get(WEB_FILE_ENV_VAR, "").strip()
    return Path(configured) if configured else directory / "web" / "web.keys"


def _worker_file(directory: Path) -> Path:
    configured = os.environ.get(WORKER_FILE_ENV_VAR, "").strip()
    return Path(configured) if configured else directory / "worker" / "worker.keys"


def _signing_file(directory: Path) -> Path:
    return directory / "signing" / "signing.keys"


def _present(path: Path) -> bool:
    try:
        path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        raise AppKeyError(f"cannot read the key file {path}") from None
    return True


def _check_safe(path: Path, *, owner_only: bool) -> None:
    """No link; owned by root or by us; nothing for others; no group write."""
    try:
        for target, is_kind in ((path, stat.S_ISREG), (path.parent, stat.S_ISDIR)):
            found = target.lstat()
            if not is_kind(found.st_mode):
                raise AppKeyError(f"{target} is a link or not what it should be")
            if found.st_uid not in (0, os.geteuid()):
                raise AppKeyError(f"{target} has the wrong owner")
            if target == path:
                if owner_only and found.st_mode & 0o077:
                    raise AppKeyError(
                        f"{target} must be readable by its owner only (chmod 600)"
                    )
                if found.st_mode & 0o027:
                    raise AppKeyError(f"{target} is open to others or group-writable")
            # main.key's folder may let named groups pass through (not list).
            elif found.st_mode & (0o022 if owner_only else 0o027):
                raise AppKeyError(f"{target} is open to others or group-writable")
    except OSError:
        raise AppKeyError(f"cannot read the key file {path}") from None


def _document(path: Path, expected: str, text_: str) -> dict[str, Any]:
    try:
        document = json.loads(text_)
        if document["format"] != expected:
            raise ValueError
        _APP_NAME.fullmatch(document["app"]).group()  # type: ignore[union-attr]
        str(document["installation"])
        list(document["keys"])
    except (ValueError, KeyError, TypeError, AttributeError):
        # `from None`: a parse error object carries the whole file.
        raise AppKeyError(f"{path} is not a usable {expected} file") from None
    return dict(document)


def _read(path: Path, expected: str) -> dict[str, Any]:
    _check_safe(path, owner_only=expected == _MAIN_FORMAT)
    try:
        content = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):  # the error object holds the bytes
        raise AppKeyError(f"cannot read the key file {path}") from None
    document = _document(path, expected, content)
    if document["app"] != app_name():
        content = ""  # no raw keys in the frames of an error report
        document = {}
        raise AppKeyError(f"{path} belongs to another application")
    return document


def _folder(path: Path, *, group: int | None) -> None:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if group is not None:
        os.chown(path, -1, group)
        path.chmod(0o750)


def _write(path: Path, content: str, *, group: int | None = None) -> None:
    """Atomic, owner-only unless a group is named. The partial file lives beside
    the target, in the key folder, with the same mode."""
    if group is None and path.exists():  # a rewrite keeps the access given before
        current = path.stat()
        if current.st_mode & 0o040:
            group = current.st_gid
    partial = path.with_name(f".{path.name}.partial")
    partial.unlink(missing_ok=True)
    descriptor = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            if group is not None:
                os.fchown(handle.fileno(), -1, group)
                os.fchmod(handle.fileno(), 0o640)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(partial, path)
        folder = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(folder)  # the new name must survive a power cut
        finally:
            os.close(folder)
    finally:
        partial.unlink(missing_ok=True)


@dataclass(frozen=True)
class _MainFile:
    app: str
    installation: str
    keys: tuple[_Main, ...]
    #: The database `create` is still recording into; None once recorded.
    pending: str | None = None

    def document(self) -> str:
        return json.dumps(
            {
                "format": _MAIN_FORMAT,
                "app": self.app,
                "installation": self.installation,
                "pending": self.pending,
                "keys": [
                    {"key_id": k.key_id, "status": k.status, "main": _b64(k.main)}
                    for k in self.keys
                ],
            }
        )


def _parse_main(path: Path, document: dict[str, Any]) -> _MainFile:
    try:
        keys = tuple(
            _Main(
                entry["key_id"],
                entry["status"],
                base64.b64decode(entry["main"], validate=True),
            )
            for entry in document["keys"]
        )
    except (KeyError, ValueError, TypeError):
        raise AppKeyError(f"{path} holds an unusable entry") from None
    if sum(key.status == "active" for key in keys) != 1 or any(
        len(key.main) != 32 for key in keys
    ):
        raise AppKeyError(f"{path} must hold exactly one active 32-byte key")
    return _MainFile(
        document["app"], document["installation"], keys, document.get("pending")
    )


def _read_main(directory: Path) -> _MainFile:
    path = directory / "main.key"
    return _parse_main(path, _read(path, _MAIN_FORMAT))


def _write_main(directory: Path, main: _MainFile) -> None:
    _write(directory / "main.key", main.document())


def _publish(
    directory: Path,
    main: _MainFile,
    *,
    web_gid: int | None,
    worker_gid: int | None,
    signer_gid: int | None = None,
) -> None:
    """Write web.keys, worker.keys and signing.keys from main.key. Safe to
    repeat. Archived keys stay in main.key only.

    The signing folder is given to the signer's own group, never the worker's;
    without ``signer_gid`` it keeps the group it has, or stays root's only."""
    if signer_gid is not None and signer_gid in (web_gid, worker_gid):
        raise AppKeyError("the signer has a group id of its own")
    if any(g is not None for g in (web_gid, worker_gid, signer_gid)):
        directory.chmod(0o711)  # named groups may pass to a role folder, not list
    web, worker, signing = [], [], []
    for key in main.keys:
        if key.status == "archived":
            continue
        derived = key.derived()
        common = {"key_id": key.key_id, "status": key.status}
        web.append(
            common
            | {
                "settings_key": derived.settings_key,
                "outside_public": _b64(derived.outside_public),
            }
        )
        worker.append(
            common | {"outside_private": _b64(derived.outside_private or b"")}
        )
        # One way from the main key, which no program holds: the worker's half
        # does not give this, so the job runner cannot open a signing key.
        signing.append(common | {"signing_key": _b64(_derive(key.main, "signing"))})
    for path, form, keys, gid in (
        (_web_file(directory), _WEB_FORMAT, web, web_gid),
        (_worker_file(directory), _WORKER_FORMAT, worker, worker_gid),
        (_signing_file(directory), _SIGNING_FORMAT, signing, signer_gid),
    ):
        _folder(path.parent, group=gid)
        content = {
            "format": form,
            "app": main.app,
            "installation": main.installation,
            "keys": keys,
        }
        _write(path, json.dumps(content), group=gid)


# -- the start check ----------------------------------------------------------


def _rows(db: Connection | Session) -> dict[str, Any] | None:
    """key id -> row, or None when migration 0042 has not run."""
    connection = db.connection() if isinstance(db, Session) else db
    if not inspect(connection).has_table(key_checks.name):
        return None
    return {row.key_id: row for row in connection.execute(select(key_checks))}


def other_application(db: Connection | Session, name: str) -> str:
    """Why the application called ``name`` may not use this database: its keys
    were recorded for another one. Empty when it may, also before the first key.
    Asked with the name the program itself says, whatever its environment says."""
    others = sorted({row.app for row in (_rows(db) or {}).values()} - {name})
    if not others:
        return ""
    return f"this database belongs to {', '.join(others)}, not to {name}"


def _matches(key: AppKey, row: Any) -> bool:
    return hmac.compare_digest(
        _settings_check(key.settings_key, key.key_id), row.settings_check
    ) and hmac.compare_digest(_b64(key.outside_public), row.outside_public)


_HOW_TO_CREATE = (
    "Create one: run the migrations, set MIGRATION_DATABASE_URL and "
    "DOTMAC_APP_NAME, then run `dotmac-app-key create` (with `--web-gid` and "
    "`--worker-gid` for containers) and `dotmac-app-key export --out <file>`"
)
_HOW_TO_RESTORE = (
    "If main.key is still there, run `dotmac-app-key publish`. If not: with the "
    "copy, `dotmac-app-key import --in <copy>`; with no copy, "
    "`dotmac-app-key reset-lost --database <name>` (without `--apply` first)"
)
_ENVIRONMENT_KEY = (
    "the old environment key is still set: text stored under it can be copied to "
    "another row and still opens. Run `rewrite`, then remove "
    "SETTINGS_ENCRYPTION_KEYS, SETTINGS_ENCRYPTION_KEY and "
    "SETTINGS_ENCRYPTION_KEY_FILE and restart"
)


def environment_key_set() -> bool:
    return bool(settings_crypto._keyring_from_env().keys)


def _required() -> bool:
    from dotmac_kernel.config import settings

    return bool(settings.is_production)


def keys_expected() -> bool:
    """True when this process must not start without checking its keys, even if
    the database cannot be reached: production, or a web key file is present."""
    if _required():
        return True
    try:
        return _present(_web_file(key_dir()))
    except AppKeyError:
        return bool(os.environ.get(NAME_ENV_VAR, "").strip())


def _openable(path: Path) -> bool:
    try:
        os.close(os.open(path, os.O_RDONLY | os.O_NONBLOCK))
    except OSError:
        return False
    return True


def _require_isolated(role: str, directory: Path) -> None:
    forbidden = [directory / "main.key"]
    if role == "web":
        forbidden.append(_worker_file(directory))
    if role == "signer":
        forbidden.append(_worker_file(directory))
    elif role != "reseal":
        forbidden.append(_signing_file(directory))
    for path in forbidden:
        if _openable(path):
            raise AppKeyError(
                f"the {role} process can read {path} and must not. Mount only its "
                "role folder and run it as an ordinary user"
            )


def start_check(
    role: str, db: Connection | Session, *, required: bool | None = None
) -> tuple[str, ...]:
    """Load, verify and install this process's keys, or raise `AppKeyError`.

    Call once at start, as `"web"`, `"worker"` or `"signer"` (the one program
    that signs; `"reseal"` is its one-time move of keys sealed the old way).
    Returns the installed key ids; empty only when this application has no key
    at all (no record, no file) and is not required to have one. `required` can
    only add the requirement:
    production always requires a key, and there is no switch that starts a
    process past a missing or wrong one. In production web must also be unable
    to read the worker's or the main key, and a worker the main key.
    """
    if role not in ("web", "worker", "signer", "reseal"):
        raise ValueError("role is 'web', 'worker', 'signer' or 'reseal'")
    production = _required()
    found = _load(role, db, needed=production or bool(required), isolated=production)
    if not found:
        logger.warning(
            "no app key: this process is not treated as production (ENVIRONMENT "
            "is neither 'prod' nor 'production')"
        )
    return found


def _load(
    role: str, db: Connection | Session, *, needed: bool, isolated: bool
) -> tuple[str, ...]:
    rows = _rows(db)
    try:
        directory = key_dir()
    except AppKeyError:
        if rows or needed:
            raise
        return ()
    web_path = _web_file(directory)
    if isolated:
        _require_isolated(role, directory)
    if not rows and not _present(web_path) and not needed:
        return ()
    if rows is None:
        raise AppKeyError(f"no app key exists. {_HOW_TO_CREATE}")
    active = [key_id for key_id, row in rows.items() if row.status == "active"]
    if len(active) != 1:
        raise AppKeyError(f"the database records no app key. {_HOW_TO_CREATE}")
    name = app_name()
    if any(row.app != name for row in rows.values()):
        raise AppKeyError("this database belongs to another application")
    installations = {row.installation for row in rows.values()}

    def read(path: Path, form: str) -> list[dict[str, str]]:
        if not _present(path):
            raise AppKeyError(
                f"missing {path}; the database expects key {active[0]!r}. "
                f"{_HOW_TO_RESTORE}"
            )
        document = _read(path, form)
        if installations != {document["installation"]}:
            raise AppKeyError(f"{path} belongs to another installation")
        return list(document["keys"])

    held: dict[str, AppKey] = {}
    private: dict[str, bytes] = {}
    entries: list[dict[str, str]] = []
    try:
        if role in ("worker", "reseal"):
            entries = read(_worker_file(directory), _WORKER_FORMAT)
            try:
                private = {
                    e["key_id"]: base64.b64decode(e["outside_private"], validate=True)
                    for e in entries
                }
            except (KeyError, ValueError, TypeError):
                raise AppKeyError(
                    f"{_worker_file(directory)} holds an unusable entry"
                ) from None
        entries = read(web_path, _WEB_FORMAT)
        try:
            for entry in entries:
                key_id = entry["key_id"]
                if key_id not in rows:  # never load a key nothing vouches for
                    continue
                held[key_id] = AppKey(
                    key_id=key_id,
                    active=key_id == active[0],
                    settings_key=entry["settings_key"],
                    outside_public=base64.b64decode(
                        entry["outside_public"], validate=True
                    ),
                    outside_private=private.get(key_id),
                )
        except (KeyError, ValueError, TypeError):
            raise AppKeyError(f"{web_path} holds an unusable entry") from None

        for key_id, row in sorted(rows.items()):
            key = held.get(key_id)
            if key is None:
                raise AppKeyError(
                    f"missing app key {key_id!r}, which the database records. "
                    f"{_HOW_TO_RESTORE}"
                )
            if not _matches(key, row):
                raise AppKeyError(f"wrong app key: {key_id!r} does not pass its check")
            if role in ("worker", "reseal"):
                _require_pair(key)
        sealing: dict[str, bytes] = {}
        if role in ("signer", "reseal"):
            entries = read(_signing_file(directory), _SIGNING_FORMAT)
            try:
                sealing = {
                    e["key_id"]: base64.b64decode(e["signing_key"], validate=True)
                    for e in entries
                    if e["key_id"] in rows
                }
            except (KeyError, ValueError, TypeError):
                raise AppKeyError(
                    f"{_signing_file(directory)} holds an unusable entry"
                ) from None
            if set(rows) - set(sealing) or any(len(k) != 32 for k in sealing.values()):
                raise AppKeyError(f"missing signing key. {_HOW_TO_RESTORE}")
        try:
            settings_crypto.install_app_keys(held.values())
            signing_key.install(sealing, active[0])
        except KeyringError:
            raise AppKeyError(f"the key files do not hold key {active[0]!r}") from None
        if rows[active[0]].exported_at is None:
            logger.warning("app key %s has no copy yet: run `export`", active[0])
        if environment_key_set():
            logger.warning("%s", _ENVIRONMENT_KEY)
        return tuple(sorted(held))
    finally:
        # A refused start must not leave raw keys in frames an error report reads.
        held.clear()
        private.clear()
        entries = []
        entry = {}


def _require_pair(key: AppKey) -> None:
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

    try:
        public = _hpke.public_bytes(
            X25519PrivateKey.from_private_bytes(key.outside_private or b"")
        )
    except ValueError:
        raise AppKeyError(f"missing private half of app key {key.key_id!r}") from None
    if public != key.outside_public:
        raise AppKeyError(f"wrong private half for app key {key.key_id!r}")


# -- the command --------------------------------------------------------------


@contextmanager
def _locked(directory: Path) -> Iterator[None]:
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    found = directory.lstat()
    if stat.S_ISLNK(found.st_mode) or found.st_uid not in (0, os.geteuid()):
        raise AppKeyError(f"{directory} is a link or has the wrong owner")
    if found.st_mode & 0o022:
        raise AppKeyError(f"{directory} is open to others or group-writable")
    descriptor = os.open(directory / ".lock", os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        os.close(descriptor)


@contextmanager
def _database() -> Iterator[Connection]:
    url = os.environ.get(DATABASE_ENV_VAR, "").strip()
    if not url:
        raise AppKeyError(f"set {DATABASE_ENV_VAR} (the offline app_admin login)")
    engine = create_engine(url, hide_parameters=True)
    try:
        with engine.connect() as connection:
            if connection.dialect.name == "postgresql":
                # Counting values under an old key through row security would
                # report none and let `retire` destroy the only key to them.
                sees_all = connection.scalar(
                    text(
                        "SELECT rolbypassrls OR rolsuper FROM pg_roles "
                        "WHERE rolname = current_user"
                    )
                )
                if not sees_all:
                    raise AppKeyError(
                        f"{DATABASE_ENV_VAR} must log in as a role that is not "
                        "limited by row security (app_admin)"
                    )
            yield connection
    finally:
        engine.dispose()


def _require_rows(connection: Connection) -> dict[str, Any]:
    rows = _rows(connection)
    if rows is None:
        raise AppKeyError("app_key_checks is missing: run the migrations (0042)")
    return rows


def _require_main_matches(main: _MainFile, rows: dict[str, Any]) -> None:
    by_id = {key.key_id: key for key in main.keys}
    for key_id, row in sorted(rows.items()):
        if (row.app, row.installation) != (main.app, main.installation):
            raise AppKeyError("main.key belongs to another installation")
        if key_id not in by_id:
            raise AppKeyError(f"main.key lacks recorded key {key_id!r}")
        if not _matches(by_id[key_id].derived(), row):
            raise AppKeyError(f"wrong main key: {key_id!r} does not pass its check")


def _follow(main: _MainFile, rows: dict[str, Any]) -> _MainFile:
    """main.key with the statuses the database records; unrecorded keys are
    archived. What a restored database needs."""
    keys = tuple(
        _Main(k.key_id, rows[k.key_id].status, k.main)
        if k.key_id in rows
        else _Main(k.key_id, "archived", k.main)
        for k in main.keys
    )
    return replace(main, keys=keys, pending=None)


def _record(
    connection: Connection,
    main: _MainFile,
    *,
    mark: str | None = None,
    commit: bool = True,
) -> None:
    """Make the database agree with main.key's ids and statuses. ``commit``
    False: the caller has more to write in the same save, and commits."""
    _lock_key_writers(connection)
    rows = _require_rows(connection)
    # A new key keeps the mark: rotating does not confirm a restored database.
    mark = (
        mark
        or next(
            (row.database_mark for row in rows.values() if row.status == "active"),
            None,
        )
        or database_mark(connection)
    )
    # Retire first: only one row may be active at any moment.
    for key in sorted(main.keys, key=lambda k: k.status == "active"):
        if key.status == "archived":
            continue
        derived = key.derived()
        values = {"status": key.status}
        if key.key_id in rows:
            connection.execute(
                update(key_checks)
                .where(key_checks.c.key_id == key.key_id)
                .values(values)
            )
        else:
            connection.execute(
                insert(key_checks).values(
                    key_id=key.key_id,
                    app=main.app,
                    installation=main.installation,
                    settings_check=_settings_check(derived.settings_key, key.key_id),
                    outside_public=_b64(derived.outside_public),
                    database_mark=mark,
                    **values,
                )
            )
    if commit:
        connection.commit()


#: What the test kit names its throwaway copies (`testing.template_database`).
CLONE_PREFIX: Final = "dotmac_test_clone_"
#: The whole name of one copy: the run's token and the copy's own number.
CLONE_NAME: Final = rf"{CLONE_PREFIX}[0-9a-f]{{8}}_[0-9a-f]{{12}}"


def throwaway_name(name: object) -> bool:
    """Whether this is the whole name of a throwaway copy of the test kit.
    Anything else, no answer included: no."""
    return isinstance(name, str) and re.fullmatch(CLONE_NAME, name) is not None


def database_mark(db: Connection | Session) -> str:
    """Cluster, database and key-table numbers. A dump restored into a new
    database, or over this one, changes it; a disk-level copy or a data-only
    restore does not, so the restore tool also runs `pause`."""
    connection = db.connection() if isinstance(db, Session) else db
    if connection.dialect.name != "postgresql":
        return connection.dialect.name
    number = connection.scalar(
        text(
            "SELECT s.system_identifier::text || ':' || d.oid::text || ':' || "
            "'public.app_key_checks'::regclass::oid::text "
            "FROM pg_control_system() s, pg_database d "
            "WHERE d.datname = current_database()"
        )
    )
    return str(number)


def _lock_key_writers(connection: Connection) -> None:
    """Wait for every transaction writing under an app key, and hold new ones
    until this one ends. The other side is `app_key_guard` (0042)."""
    if connection.dialect.name == "postgresql":
        connection.execute(
            text("SELECT pg_advisory_xact_lock(hashtext('dotmac.app_key'))")
        )


def _require_stopped(connection: Connection) -> None:
    """A process left running would read values it cannot open as "no value"."""
    if connection.dialect.name != "postgresql":
        return
    # `usename`, not `backend_type`: app_admin sees the latter as NULL for other
    # roles' sessions, which would count none of them.
    others = connection.scalar(
        text(
            "SELECT count(*) FROM pg_stat_activity "
            "WHERE datname = current_database() AND pid <> pg_backend_pid() "
            "AND usename IS NOT NULL"
        )
    )
    if others:
        raise AppKeyError(
            f"stop web and workers first: {others} other connection(s) are open "
            "on this database"
        )


_FEED_MARK_FORM: Final = re.compile(r"[A-Za-z0-9_-]{8,128}")


def file_mark() -> str:
    """``restore.mark`` in the app's key folder, outside the database and never
    in its backup; every restore tool ends by writing a new one. Empty where
    none can be read."""
    try:
        text_ = (key_dir() / "web" / "restore.mark").read_text("ascii")
    except (AppKeyError, OSError, UnicodeError):
        return ""
    found = text_.strip()
    return found if _FEED_MARK_FORM.fullmatch(found) else ""


def feed_state(db: Connection | Session) -> tuple[str, bool]:
    """``(mark, stopped)`` of the lists published to other applications:
    stopped while outside work waits (a restore not yet confirmed) and where no
    mark can be read, so that no list goes out without one."""
    found = file_mark()
    return found, not found or outside_paused(db)


def outside_paused(db: Connection | Session) -> bool:
    """Whether outside work must wait. True on a database this key was not
    confirmed on (restored, paused, or a copy) and when no key is recorded."""
    rows = _rows(db) or {}
    marks = [row.database_mark for row in rows.values() if row.status == "active"]
    return marks != [database_mark(db)]


@dataclass(frozen=True, slots=True)
class Pause:
    """A pause as the mark says it. ``at`` is None where the mark carries no
    time: every row then counts as made before it."""

    at: datetime | None
    backup_at: datetime | None
    #: A short hash of the number of the database that was paused; empty where
    #: the mark names none.
    database: str = ""
    #: Paused on the database it was confirmed on, with no backup's time:
    #: nothing was put back, so there are no lost hours.
    precaution: bool = False

    @property
    def token(self) -> str:
        """What ``confirm-restore --pause`` is given."""
        return self.at.strftime(_TIME) if self.at else "unknown"


def _is_paused(mark: str) -> bool:
    return mark == _PAUSED or mark.startswith(f"{_PAUSED}:")


def _whole(at: datetime) -> datetime:
    return at.astimezone(UTC).replace(microsecond=0)


def _read_time(text_: str) -> datetime | None:
    try:
        return datetime.strptime(text_, _TIME).replace(tzinfo=UTC)
    except ValueError:
        return None


def _database_tag(number: str) -> str:
    return hashlib.sha256(number.encode()).hexdigest()[:16]


def _other_database(pause: Pause, here: str) -> bool:
    """A pause that came along in a backup made during it (D-1624): its times
    say nothing about this database."""
    return bool(pause.database) and pause.database != _database_tag(here)


def _stamp(at: datetime | None) -> str:
    return _whole(at).strftime(_TIME) if at else ""


def _pause_mark(
    at: datetime, backup_at: datetime | None, here: str, *, precaution: bool = False
) -> str:
    mark = f"{_PAUSED}:{_stamp(at)}:{_stamp(backup_at)}:{_database_tag(here)}"
    return f"{mark}:p" if precaution else mark


def _pause_from(mark: str) -> Pause | None:
    if not _is_paused(mark):
        return None
    parts = [*mark.split(":"), "", "", "", ""]
    return Pause(_read_time(parts[1]), _read_time(parts[2]), parts[3], parts[4] == "p")


def _active_marks(rows: dict[str, Any]) -> list[str]:
    return [row.database_mark for row in rows.values() if row.status == "active"]


def pause_of(db: Connection | Session) -> Pause | None:
    """The pause this database is in, or None (also for a copy and no key)."""
    marks = _active_marks(_rows(db) or {})
    return _pause_from(marks[0]) if len(marks) == 1 else None


@dataclass(frozen=True, slots=True)
class LastRestore:
    """One restore: what was done between `restored_from` and `restored_until`
    may be missing here."""

    #: The pause's own mark: another restore has another.
    mark: str
    #: The backup's time; None where unknown: all of it up to the pause.
    restored_from: datetime | None
    restored_until: datetime
    confirmed_at: datetime | None


@dataclass(frozen=True, slots=True)
class RestoreNumbers:
    """What the last restore knows about one company's numbers."""

    mark: str
    #: How often the backup has been put back since it was taken, at least 1.
    times: int
    #: True: the highest numbers were read from the database this restore
    #: replaced. False: `last` holds what earlier restores read, if anything.
    read: bool
    #: (series code, period key) -> the highest number known to be given out
    last: Mapping[tuple[str, str], int]


def _utc(at: datetime | None) -> datetime | None:
    if at is None or at.tzinfo:
        return at
    return at.replace(tzinfo=UTC)


def restores(db: Connection | Session) -> tuple[LastRestore, ...]:
    """Every restore this database knows of, the oldest first; also during the
    pause. Empty: never restored."""
    found = db.execute(_restore_question().order_by(_restores.c.restored_until))
    return tuple(_restore_of(row) for row in found)


def last_restore(db: Connection | Session) -> LastRestore | None:
    """The newest restore, also during its pause; None: never restored."""
    row = db.execute(
        _restore_question()
        .order_by(_restores.c.restored_until.desc(), _restores.c.mark.desc())
        .limit(1)
    ).first()
    return None if row is None else _restore_of(row)


def _restore_question() -> Any:
    # Not `numbers`: it is large.
    return select(
        _restores.c.mark,
        _restores.c.restored_from,
        _restores.c.restored_until,
        _restores.c.confirmed_at,
    )


def _restore_of(row: Any) -> LastRestore:
    return LastRestore(
        row.mark,
        _utc(row.restored_from),
        cast(datetime, _utc(row.restored_until)),
        _utc(row.confirmed_at),
    )


def restore_numbers(db: Connection | Session, tenant_id: UUID) -> RestoreNumbers | None:
    """One company's numbers as the last restore knows them."""
    return _numbers_of(db, str(tenant_id))


def platform_restore_numbers(db: Connection | Session) -> RestoreNumbers | None:
    """The numbers of the series that belong to no company."""
    return _numbers_of(db, None)


def _numbers_of(db: Connection | Session, tenant: str | None) -> RestoreNumbers | None:
    row = db.execute(
        select(_restores.c.mark, _restores.c.times, _restores.c.numbers)
        .order_by(_restores.c.restored_until.desc(), _restores.c.mark.desc())
        .limit(1)
    ).first()
    if row is None:
        return None
    held = row.numbers or {}
    last = {
        (str(entry["series"]), str(entry["period"])): int(entry["last"])
        for entry in held.get("series", ())
        if entry.get("tenant") == tenant
    }
    return RestoreNumbers(row.mark, max(row.times, 1), bool(held.get("read")), last)


def _has_restores(connection: Connection) -> bool:
    """False on a database put back to a release from before the table."""
    return inspect(connection).has_table(_restores.name)


def _numbers_document(path: Path) -> dict[str, Any]:
    """The numbers file; a lost one is empty, an unreadable one is said and
    counts as lost."""
    empty: dict[str, Any] = {
        "format": _NUMBERS_FORMAT,
        "restores": [],
        "read_for": "",
        "series": [],
    }
    try:
        if not _present(path):
            return empty
        document = json.loads(path.read_text(encoding="utf-8"))
        if document["format"] != _NUMBERS_FORMAT:
            raise ValueError
        found = [*document["restores"], *document["series"]]
        if not all(isinstance(entry, dict) for entry in found):
            raise ValueError
    except (OSError, ValueError, KeyError, TypeError, AppKeyError):
        logger.warning("%s can't be read: counted as lost", path)
        return empty
    return dict(document)


def _web_group(directory: Path) -> int | None:
    try:
        found = _web_file(directory).stat()
    except OSError:
        return None
    return found.st_gid if found.st_mode & 0o040 else None


def _count_restore(
    backup_at: datetime | None,
    here: str,
    *,
    at: datetime,
    same_restore: bool,
    write: bool,
) -> tuple[int, dict[str, Any] | None]:
    """(restores since that backup, the numbers known) with this restore added to
    the file, before the save. ``same_restore``: the same database, still paused,
    is paused again. A file that can't be written never stops a pause; the
    restore then counts as the only one."""
    try:
        directory = key_dir()
        path = directory / "web" / _NUMBERS_FILE
        document = _numbers_document(path)
    except AppKeyError:
        logger.warning("no key folder: the restore is not counted")
        return 1, None
    seen = list(document["restores"])
    tag = _database_tag(here)
    read = document.get("read_for") == tag
    if same_restore and seen and seen[-1].get("database") == tag:
        earlier = seen.pop()
        # another known backup in the same database: rows were put back again
        if earlier.get("backup_at") in ("", _stamp(backup_at)):
            read = bool(earlier.get("read")) or read
    seen.append(
        {
            "at": _stamp(at),
            "backup_at": _stamp(backup_at),
            "database": tag,
            "read": read,
        }
    )
    since = _stamp(backup_at)
    times = sum(1 for entry in seen if str(entry.get("at", "")) >= since)
    series = document["series"]
    numbers = {"read": read, "series": series} if read or series else None
    if write:
        document.update(restores=seen, read_for="")
        try:
            _write(path, json.dumps(document), group=_web_group(directory))
        except (OSError, AppKeyError):
            logger.warning(
                "%s could not be written: a second restore of the same backup "
                "won't be seen",
                path,
            )
    return times, numbers


def _open_restore(
    connection: Connection,
    mark: str,
    *,
    backup_at: datetime | None,
    same_restore: bool,
    write: bool,
) -> None:
    """The row of a new pause over restored data, in the caller's transaction,
    after the mark is set (which makes a second pause wait). At most one row is
    open: a pause over it changes it, keeping the earlier start."""
    here = database_mark(connection)
    held = cast(Pause, _pause_from(mark))
    at = held.at or datetime.now(UTC)
    times, numbers = _count_restore(
        backup_at, here, at=at, same_restore=same_restore, write=write
    )
    if not _has_restores(connection):
        return
    start = _whole(backup_at) if backup_at else None
    found = connection.execute(
        select(_restores.c.mark, _restores.c.restored_from).where(
            _restores.c.confirmed_at.is_(None)
        )
    ).first()
    if found is not None:
        before = _utc(found.restored_from)
        opened = _pause_from(found.mark)
        if before:  # a row that came along lies in the backup: its start stays
            start = min(start, before) if start else before
        elif not (
            opened
            and opened.backup_at is None
            and opened.database == _database_tag(here)
        ):
            start = None  # an unknown start stays unknown
    values = {
        "mark": mark,
        "restored_from": start,
        "restored_until": at,
        "confirmed_at": None,
        "numbers": numbers,
        "times": times,
    }
    target = mark if found is None else found.mark
    with command_session(connection) as session:  # the write rules see it
        changed = session.execute(
            update(AppRestore).where(AppRestore.mark == target).values(values)
        )
        if not cast(CursorResult[Any], changed).rowcount:
            session.add(AppRestore(**values))


def _forget_read_numbers() -> None:
    """The restore tool's "the numbers were read" counts for that restore only:
    left standing, a later restore by hand would trust them."""
    try:
        directory = key_dir()
        path = directory / "web" / _NUMBERS_FILE
        document = _numbers_document(path)
    except AppKeyError:
        return
    if not document.get("read_for"):
        return
    document["read_for"] = ""
    try:
        _write(path, json.dumps(document), group=_web_group(directory))
    except OSError:
        raise AppKeyError(
            f"{path} could not be written: it still says the numbers of an earlier "
            "restore were read; make the key folder writable and confirm again"
        ) from None


def _known_from_file(
    backup_at: datetime | None, here: str
) -> tuple[int, dict[str, Any] | None]:
    """As `_count_restore` without writing, for a pause that made no row: one
    the file already holds for this database isn't counted twice."""
    try:
        path = key_dir() / "web" / _NUMBERS_FILE
        document = _numbers_document(path)
    except AppKeyError:
        return 1, None
    seen = document["restores"]
    since = _stamp(backup_at)
    times = sum(1 for entry in seen if str(entry.get("at", "")) >= since)
    tag = _database_tag(here)
    own = bool(seen) and seen[-1].get("database") == tag
    read = bool(seen[-1].get("read")) if own else document.get("read_for") == tag
    series = document["series"]
    numbers = {"read": read, "series": series} if read or series else None
    return max(times + (0 if own else 1), 1), numbers


def _close_restore(connection: Connection, mark: str, held: Pause, *, now: Any) -> None:
    """The confirm fills the row of the pause it lifts, by its mark; a pause from
    before the table gets its row here."""
    times, numbers = _known_from_file(held.backup_at, database_mark(connection))
    row = connection.execute(
        select(_restores.c.times, _restores.c.numbers).where(_restores.c.mark == mark)
    ).first()
    with command_session(connection) as session:  # the write rules see it
        if row is None:
            session.add(
                AppRestore(
                    mark=mark,
                    restored_from=held.backup_at,
                    restored_until=held.at or datetime.now(UTC),
                    confirmed_at=now,
                    numbers=numbers,
                    times=times,
                )
            )
            return
        session.execute(
            update(AppRestore)
            .where(AppRestore.mark == mark)
            .values(
                confirmed_at=now,
                numbers=row.numbers or numbers,
                times=max(row.times, times),
            )
        )


def given_before_restore(db: Connection | Session, given_at: datetime | None) -> bool:
    """Whether a link or code given at ``given_at`` came back with a restore.
    Asked where one is taken in, until ``confirm-restore`` ends it; the answer
    to the person is that road's ordinary "not known"."""
    if not outside_paused(db):
        return False
    if _active_marks(_rows(db) or {}) == [_COPY]:
        return False  # a copy's links ended in the same save
    held = pause_of(db)
    if held is None or held.at is None or given_at is None:
        return True
    if _other_database(held, database_mark(db)):
        return True
    at = given_at if given_at.tzinfo else given_at.replace(tzinfo=UTC)
    return at < held.at + timedelta(seconds=1)  # as confirm-restore draws it


@contextmanager
def command_session(connection: Connection) -> Iterator[Session]:
    """For a restore or detach hook that changes records: one object each, so
    that the audit sees it, with the server command named as who did it. Saved
    on leaving, in the command's own transaction."""
    from dotmac_kernel.audit_record import set_audit_actor

    with Session(bind=connection) as db:
        set_audit_actor(db, actor_type="system", actor_id="app-keys")
        yield db
        db.commit()


def _say_which_application() -> None:
    """Every audit line names the application it was written in. Asked before a
    command's first write: the audit's names are narrower than ours (D-1653).
    By the web start's rule (D-2540); this application's short name stands where
    no composition was loaded."""
    from dotmac_kernel.source_applications import (
        InvalidSourceApplicationError,
        declare_application,
        host_application_or_none,
    )

    if host_application_or_none() is not None:
        return
    name = app_name()
    try:
        said = declare_application(name)
    except InvalidSourceApplicationError:
        raise AppKeyError(
            "SOURCE_APPLICATION or ACCEPTED_SOURCE_APPLICATIONS can't be named in "
            "the audit: lowercase letters, digits and underscores, starting with a "
            "letter, 2-64 characters"
        ) from None
    if said is None:
        raise AppKeyError(
            f"{NAME_ENV_VAR} {name!r} can't be named in the audit: it needs two "
            "characters or more and begins with a letter"
        )


def _set_mark(connection: Connection, mark: str) -> None:
    connection.execute(update(key_checks).values(database_mark=mark))


def _end_sign_ins(connection: Connection, reason: str) -> int:
    """Every sign-in and unused one-time value ends (D-1582): a restore brings
    back what was taken away since the backup. Enrolled authenticators and
    recovery codes stay. A link whose use proves something (``used_at`` of
    ``one_time_links``) is superseded instead."""
    from dotmac_kernel import models, models_platform

    now = datetime.now(UTC)
    inspector = inspect(connection)

    def present(table: Table) -> bool:
        return inspector.has_table(table.name, schema=table.schema)

    def table_of(model: Any) -> Table:
        return cast(Table, model.__table__)

    changed = 0

    def end(model: Any, open_column: str, **values: Any) -> None:
        nonlocal changed
        table = table_of(model)
        if present(table):
            statement = update(table).where(table.c[open_column].is_(None))
            changed += connection.execute(statement.values(**values)).rowcount

    end(models.AuthSession, "revoked_at", revoked_at=now, revoked_reason=reason)
    end(models.PortalSession, "revoked_at", revoked_at=now)
    end(models_platform.PlatformSession, "revoked_at", revoked_at=now)
    end(models.SecondStepDevice, "ended_at", ended_at=now)
    links = table_of(models.OneTimeLink)
    if present(links):
        changed += connection.execute(
            update(links)
            .where(links.c.used_at.is_(None), links.c.superseded_at.is_(None))
            .values(superseded_at=now)
        ).rowcount
    # No column but `used_at`, and nothing reads it as a proof. A ticket is
    # emptied as spending it does.
    end(models.PortalLink, "used_at", used_at=now)
    for model in (models.SecondStepTicket, models_platform.PlatformSecondStepTicket):
        end(model, "used_at", used_at=now, sealed_value=None)
    access = table_of(models.AccessLink)
    if present(access):
        changed += connection.execute(
            update(access)
            .where(access.c.session_hash.is_not(None) | access.c.code_hash.is_not(None))
            .values(
                session_hash=None, session_until=None, code_hash=None, code_until=None
            )
        ).rowcount
    portal = table_of(models.PortalSecondFactor)
    if present(portal):
        changed += connection.execute(
            update(portal)
            .where(portal.c.pending_hash.is_not(None) | portal.c.code_hash.is_not(None))
            .values(
                pending_hash=None,
                pending_expires_at=None,
                code_hash=None,
                code_expires_at=None,
            )
        ).rowcount
    for model in (models.AuthPushAddress, models.ExternalSignInState):
        table = table_of(model)
        if present(table):
            changed += connection.execute(delete(table)).rowcount
    return changed


def _end_links(connection: Connection, before: datetime | None) -> int:
    return sum(hook(connection, before) for hook in _link_end_hooks)


def _write_pause(
    connection: Connection,
    rows: dict[str, Any],
    *,
    backup_at: datetime | None = None,
    write: bool = True,
) -> str:
    """The pause mark, in the caller's transaction. A pause already written
    keeps its times, unless the backup or the database differs. Sign-ins end,
    and the restore is recorded (D-1795), with a new pause over a mark that isn't
    this database's, or for a named backup (D-1582). ``write`` False: a dry
    run, the numbers file is left as it is."""
    marks = _active_marks(rows)
    held = _pause_from(marks[0]) if len(marks) == 1 else None
    here = database_mark(connection)
    if held is not None and held.at is not None:
        if not _other_database(held, here):
            if backup_at is None or held.backup_at == _whole(backup_at):
                return marks[0]
    restored = backup_at is not None or marks != [here]
    mark = _pause_mark(datetime.now(UTC), backup_at, here, precaution=not restored)
    _set_mark(connection, mark)
    if restored:
        _end_sign_ins(connection, "database_restored")
        _end_links(connection, None)
        _open_restore(
            connection,
            mark,
            backup_at=backup_at,
            same_restore=held is not None and not _other_database(held, here),
            write=write,
        )
    return mark


def pause(backup_at: datetime | None = None) -> bool:
    """Stop outside work until `confirm-restore`. For the restore tool, which
    gives the time of the backup. Also run by hand, with that time, after rows
    were put back into the same tables: nothing else notices that. Safe to
    repeat: a pause for the same backup keeps its time. A test copy is left as
    it is. False: paused as a precaution, nothing was recorded as put back."""
    with _database() as connection:
        rows = _require_rows(connection)
        if not rows:
            raise AppKeyError(f"the database records no app key. {_HOW_TO_CREATE}")
        if _COPY in _active_marks(rows):
            return True
        mark = _write_pause(connection, rows, backup_at=backup_at)
        connection.commit()
    held = _pause_from(mark)
    return held is None or not held.precaution


def _pause_restored_by_hand(connection: Connection, rows: dict[str, Any]) -> None:
    """A database put back without the restore tool: its mark is neither this
    database's, a pause of this database nor a copy. Paused, and every sign-in
    ended."""
    marks = _active_marks(rows)
    here = database_mark(connection)

    def stands(mark: str) -> bool:
        if mark in (here, _COPY):
            return True
        held = _pause_from(mark)
        return held is not None and not _other_database(held, here)

    if marks and not any(stands(mark) for mark in marks):
        _write_pause(connection, rows)
        connection.commit()


def _new_key() -> _Main:
    return _Main(f"ak-{secrets.token_hex(6)}", "active", secrets.token_bytes(32))


def _active_id(main: _MainFile) -> str:
    return next(key.key_id for key in main.keys if key.status == "active")


def _first_restore_mark(directory: Path, *, web_gid: int | None) -> None:
    """``restore.mark``: copying between apps confirms it, and a restore writes
    another. Without a first one, the first restore goes unnoticed. Never over
    one that is there; it is not a secret."""
    path = directory / "web" / "restore.mark"
    if not _present(path):
        _write(path, secrets.token_urlsafe(24) + "\n", group=web_gid)


def create(
    *,
    web_gid: int | None = None,
    worker_gid: int | None = None,
    signer_gid: int | None = None,
    adopt: str | None = None,
) -> str:
    """The first key. `adopt` is the app's name, typed: record the main.key that
    is already here in a database holding no record (a backup from before the
    first key). Outside work then stays paused until `confirm-restore`."""
    directory = key_dir()
    name = app_name()
    with _locked(directory), _database() as connection:
        rows = _require_rows(connection)
        path = directory / "main.key"
        if rows:
            here = (
                "run `publish` to rewrite its files, or `rotate` to replace it"
                if _present(path)
                else "with the copy run `import --in <copy>`; with no copy, "
                "`reset-lost --database <name>` (without `--apply` first)"
            )
            raise AppKeyError(
                f"a key already exists ({', '.join(sorted(rows))}); {here}"
            )
        mark = database_mark(connection)
        if _present(path):  # only an interrupted create of THIS app and database
            main = _read_main(directory)
            if adopt is not None:
                if adopt != name:
                    raise AppKeyError("that is not this application's name")
                mark = _pause_mark(datetime.now(UTC), None, mark)
            elif main.pending not in (mark, _FIRST):
                raise AppKeyError(
                    f"{path} already serves another database; nothing was changed. "
                    "If this is your own database, restored from before its first "
                    f"key, run `create --adopt {name}`"
                )
        elif _present(_web_file(directory)) or _present(_worker_file(directory)):
            raise AppKeyError(
                "derived key files exist without main.key; restore it with `import`"
            )
        else:
            main = _MainFile(name, secrets.token_hex(16), (_new_key(),), mark)
            _write_main(directory, main)
        _publish(
            directory,
            main,
            web_gid=web_gid,
            worker_gid=worker_gid,
            signer_gid=signer_gid,
        )
        _first_restore_mark(directory, web_gid=web_gid)
        if _is_paused(mark):
            # An adopted database is a restored one: in the same save.
            _end_sign_ins(connection, "database_restored")
            _end_links(connection, None)
            _open_restore(
                connection, mark, backup_at=None, same_restore=False, write=True
            )
        _record(connection, main, mark=mark if _is_paused(mark) else None)
        _write_main(directory, replace(main, pending=None))
    return _active_id(main)


def init_files(
    *,
    web_gid: int | None = None,
    worker_gid: int | None = None,
    signer_gid: int | None = None,
) -> Path:
    """The key files of a new installation, before its database has tables;
    `create` records them afterwards. A main.key that is there is never
    replaced. Returns the folder."""
    directory = key_dir()
    name = app_name()
    with _locked(directory):
        if _present(directory / "main.key"):
            main = _read_main(directory)
            if main.pending != _FIRST:
                return directory
        elif _present(_web_file(directory)) or _present(_worker_file(directory)):
            raise AppKeyError(
                "derived key files exist without main.key; restore it with `import`"
            )
        else:
            main = _MainFile(name, secrets.token_hex(16), (_new_key(),), _FIRST)
            _write_main(directory, main)
        _publish(
            directory,
            main,
            web_gid=web_gid,
            worker_gid=worker_gid,
            signer_gid=signer_gid,
        )
        _first_restore_mark(directory, web_gid=web_gid)
    return directory


def ensure(
    *,
    web_gid: int | None = None,
    worker_gid: int | None = None,
    signer_gid: int | None = None,
) -> str:
    """`create --if-absent`, for every start of a deployment: record the first
    key, or write the role files of the recorded one again. A database that
    records a key whose main.key is missing is refused, never given another."""
    with _database() as connection:
        rows = _require_rows(connection)
        recorded = bool(rows)
        _pause_restored_by_hand(connection, rows)
    if not recorded:
        return create(web_gid=web_gid, worker_gid=worker_gid, signer_gid=signer_gid)
    if not _present(key_dir() / "main.key"):
        raise AppKeyError(f"the database records a key. {_HOW_TO_RESTORE}")
    return publish(web_gid=web_gid, worker_gid=worker_gid, signer_gid=signer_gid)


def rotate(*, web_gid: int | None = None, worker_gid: int | None = None) -> str:
    directory = key_dir()
    with _locked(directory), _database() as connection:
        main = _read_main(directory)
        rows = _require_rows(connection)
        if not rows:
            raise AppKeyError("no key is recorded yet: run `create`")
        _require_stopped(connection)
        _require_main_matches(main, rows)
        active = next(key for key in main.keys if key.status == "active")
        row = rows.get(active.key_id)
        if row is not None and row.status == "active":
            retired = sorted(k for k, r in rows.items() if r.status == "retired")
            if retired:
                # Republish in case the last run stopped between the two files.
                _publish(directory, main, web_gid=web_gid, worker_gid=worker_gid)
                raise AppKeyError(
                    f"key {', '.join(retired)} is not retired yet: restart, run "
                    "`rewrite`, then `retire`"
                )
            older = tuple(
                _Main(k.key_id, "archived", k.main) for k in main.keys if k != active
            )
            main = replace(
                main,
                keys=(*older, _Main(active.key_id, "retired", active.main), _new_key()),
                pending=None,
            )
            _write_main(directory, main)
        # else: main.key is ahead of the database; finish that rotation.
        _publish(directory, main, web_gid=web_gid, worker_gid=worker_gid)
        _record(connection, main)
    return _active_id(main)


def publish(
    *,
    web_gid: int | None = None,
    worker_gid: int | None = None,
    signer_gid: int | None = None,
) -> str:
    """Write web.keys and worker.keys again from main.key, following the statuses
    the database records. Makes and drops no key."""
    directory = key_dir()
    with _locked(directory), _database() as connection:
        main = _read_main(directory)
        rows = _require_rows(connection)
        if not rows:
            raise AppKeyError(
                "this database records no app key. If it is your own, restored "
                "from before its first key, run `create --adopt "
                f"{app_name()}`; if it is new, run `create` with an empty key folder"
            )
        _require_main_matches(main, rows)
        main = _follow(main, rows)
        _write_main(directory, main)
        _publish(
            directory,
            main,
            web_gid=web_gid,
            worker_gid=worker_gid,
            signer_gid=signer_gid,
        )
    return _active_id(main)


def _sealed_tables(connection: Connection) -> list[str]:
    """Every table with a column named `sealed_value`, quoted."""
    inspector = inspect(connection)
    quote = connection.dialect.identifier_preparer.quote
    found = []
    for schema in inspector.get_schema_names():
        if schema in ("information_schema", "pg_catalog", "pg_toast"):
            continue
        for name in inspector.get_table_names(schema=schema):
            columns = inspector.get_columns(name, schema=schema)
            if any(column["name"] == "sealed_value" for column in columns):
                found.append(f"{quote(schema)}.{quote(name)}")
    return found


def _discard_sealed(connection: Connection, key_ids: list[str] | None) -> int:
    """Have each owner discard its sealed values, then look in every table.

    A table that still holds one refuses the whole command, whether its module
    was not loaded or has no way to discard: nothing is left behind unnoticed.
    """
    removed = sum(
        discard(connection, key_ids)
        for store in _sealed_stores
        if (discard := getattr(store, "discard", None)) is not None
    )
    left = [
        table
        for table in _sealed_tables(connection)
        if _holds_sealed(connection, table, key_ids)
    ]
    if left:
        raise AppKeyError(
            f"{', '.join(left)} still holds sealed values and no loaded module "
            "discarded them: name the owning module with `--load`. Nothing was "
            "changed"
        )
    return removed


def _holds_sealed(
    connection: Connection, table: str, key_ids: list[str] | None
) -> bool:
    prefixes = (
        ["%"]
        if key_ids is None
        else [f"{SEALED_PREFIX}{key_id}:%" for key_id in key_ids]
    )
    query = f"SELECT 1 FROM {table} WHERE sealed_value LIKE :p LIMIT 1"  # noqa: S608  # nosec B608
    return any(
        connection.execute(text(query), {"p": prefix}).first() is not None
        for prefix in prefixes
    )


def _require_guarded(
    connection: Connection, table: str, *, trigger: str | None = None
) -> None:
    if connection.dialect.name != "postgresql":
        return
    guarded = connection.scalar(
        text(
            "SELECT count(*) FROM pg_trigger "
            "WHERE tgrelid = to_regclass(:t) AND tgenabled <> 'D' "
            "AND tgfoid = 'public.app_key_guard()'::regprocedure "
            "AND (CAST(:n AS text) IS NULL OR tgname = :n)"
        ),
        {"t": table, "n": trigger},
    )
    if not guarded:
        raise AppKeyError(
            f"{table} holds sealed values without the `app_key_guard` trigger: "
            "an old process could still write to it"
        )


def _run_hooks(connection: Connection, hooks: list[Hook], command: str) -> int:
    if not hooks and _sealed_tables(connection):
        raise AppKeyError(
            f"no module told {command} what to do with its outside work: name the "
            "app's module with `--load`"
        )
    return sum(hook(connection) for hook in hooks)


def _name_of_composition(loaded: object) -> None:
    """A loaded module that holds the app's composition names this process, as
    in the web start. A bad SOURCE_APPLICATION is refused where a line is
    written, not in `status` or `pause`."""
    from dotmac_kernel.assembly import ProductAssemblySpec
    from dotmac_kernel.source_applications import (
        InvalidSourceApplicationError,
        declare_application,
    )

    found = getattr(loaded, "assembly", None)
    if isinstance(found, ProductAssemblySpec):
        with suppress(InvalidSourceApplicationError):
            declare_application(found.name)


def _require_modules(connection: Connection, without: Sequence[str]) -> None:
    """Every module with tables here is loaded, or is named as one that is no
    longer installed: a module nobody loaded is never told anything."""
    from dotmac_kernel.models import Base

    inspector = inspect(connection)
    found = {
        schema
        for schema in inspector.get_schema_names()
        if schema.startswith("mod_") and inspector.get_table_names(schema=schema)
    }
    loaded = {table.schema for table in Base.metadata.tables.values()}
    missing = found - loaded
    if unknown := sorted(set(without) - missing):
        raise AppKeyError(
            f"--without-module {', '.join(unknown)}: not the schema of a module "
            "with tables here that isn't loaded"
        )
    if left := sorted(missing - set(without)):
        raise AppKeyError(
            f"{', '.join(left)} has tables and its module isn't loaded: name the "
            "app's module with `--load`; only for a module that is no longer "
            "installed, `--without-module <schema>`"
        )


def _end_waiting_mail(
    connection: Connection, reason: str, restore: Restore | None = None
) -> int:
    """The kernel's own outside work: a message still waiting may have gone out
    since the backup, so it is for a person (`requeue` asks before sending).
    Ended the ordinary way, so that it has an end time and is erased like any
    other. Not a registered hook: it never stands in for a module that wasn't
    loaded."""
    from dotmac_kernel.delivery_dispatch import settle_dispatch
    from dotmac_kernel.delivery_models import (
        DISPATCH_DEAD,
        DISPATCH_PENDING,
        CommunicationDispatch,
    )

    table = cast(Table, CommunicationDispatch.__table__)
    if not inspect(connection).has_table(table.name, schema=table.schema):
        return 0
    pending = select(table.c.tenant_id, table.c.dispatch_id).where(
        table.c.status == DISPATCH_PENDING
    )
    if restore is None:  # a copy: every waiting message ends
        waiting = [(*row, reason) for row in connection.execute(pending)]
    else:
        old = connection.execute(pending.where(restore.is_old(table.c.created_at)))
        waiting = [(*row, reason) for row in old]
        since = connection.execute(
            pending.where(restore.is_since(table.c.created_at))
        ).all()
        restore.count("mail", old=len(waiting), since=len(since))
        if "mail" in restore.dont_send:
            waiting += [(*row, "not sent after a restore") for row in since]
    if not waiting:
        return 0
    try:
        active_audit_actions()
    except AuditActionsNotInstalledError:  # the command builds no app
        install_audit_actions(AuditActionRegistry.from_manifests(()))
    ended = 0
    with Session(bind=connection) as db:
        for tenant_id, dispatch_id, why in waiting:
            if not settle_dispatch(db, tenant_id, dispatch_id, DISPATCH_DEAD):
                continue
            ended += 1
            write_audit_event(
                db,
                tenant_id=tenant_id,
                actor_type="system",
                actor_id="app-keys",
                action="communication.dispatch.outcome_unknown",
                entity_type="communication_dispatch",
                entity_id=str(dispatch_id),
                is_success=False,
                details={"reason": why, "retried": False},
            )
        db.flush()
    return ended


@dataclass(frozen=True)
class Confirmation:
    #: False: only the restore mark beside the database differed.
    paused: bool
    pause: str
    backup_at: datetime | None
    paused_at: datetime | None
    #: road -> (made before the pause, made since)
    roads: dict[str, tuple[int, int]]
    restore_marks: int
    changed: int
    #: The pause is over data that was put back: there are lost hours.
    restored: bool = False
    #: The highest numbers were read from the database the restore replaced.
    numbers_read: bool = False


def _server_account() -> str:
    """Who runs the command, for the audit line."""
    named = os.environ.get("SUDO_USER", "").strip()
    if named:
        return named
    try:
        return getpass.getuser()
    except (OSError, KeyError):
        return f"uid {os.geteuid()}"


def _write_restore_mark(directory: Path, *, new: bool = False) -> None:
    """A server that has none gets one; ``new``, the confirm of a real restore,
    writes another over it (D-2415: a restore by hand leaves the old mark, and
    nobody else would notice). Whole or not at all. It is not a secret."""
    path = directory / "web" / "restore.mark"
    if not new and _present(path):
        return
    if not path.parent.is_dir():
        _folder(path.parent, group=None)
    part = path.with_name("restore.mark.part")
    part.unlink(missing_ok=True)
    descriptor = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    try:
        with os.fdopen(descriptor, "w", encoding="ascii") as handle:
            os.fchmod(handle.fileno(), 0o644)  # the web role reads it
            handle.write(secrets.token_urlsafe(24) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(part, path)
        folder = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(folder)  # the new name must survive a power cut
        finally:
            os.close(folder)
    finally:
        part.unlink(missing_ok=True)


def _roads(restore: Restore) -> dict[str, tuple[int, int]]:
    return {
        road: (restore.old[road], restore.since[road])
        for road in ROADS
        if restore.old[road] or restore.since[road]
    }


def _confirm_line(
    connection: Connection,
    rows: dict[str, Any],
    held: Pause | None,
    roads: dict[str, tuple[int, int]],
    restore: Restore,
    without_modules: Sequence[str],
    *,
    lifted: bool,
    restore_marks: int | None = None,
) -> None:
    """The audit line of a confirm, in the transaction it tells of."""
    _install_actions()
    backup_at = held.backup_at if held else None
    details: dict[str, Any] = {
        "lifted": lifted,
        "backup_time": backup_at.isoformat() if backup_at else None,
        "pause_time": (held.token if held else "") or None,
        "roads": {
            road: {
                "made_before": old,
                "made_since": since,
                "answer": "dont_send" if road in restore.dont_send else "send",
            }
            for road, (old, since) in roads.items()
        },
        "without_modules": sorted(without_modules),
        "server_account": _server_account(),
    }
    if restore_marks is not None:
        details["restore_marks"] = restore_marks
    insert_platform_audit_event(
        connection,
        action=_CONFIRM_ACTION if lifted else _SETTLED_ACTION,
        entity_type="app_key",
        entity_id=",".join(sorted({r.installation for r in rows.values()})),
        details=details,
    )


def _refuse_new_pause(connection: Connection) -> None:
    """Another pause began while this run was confirming the one before it."""
    now = _active_marks(_require_rows(connection))
    held = _pause_from(now[0]) if len(now) == 1 else None
    token = held.token if held else "unknown"
    raise AppKeyError(f"that is not this pause; it is --pause {token}")


def _require_same_pause(connection: Connection, mark: str) -> None:
    """After a save the key lock is new: the pause is read again."""
    if _active_marks(_require_rows(connection)) != [mark]:
        _refuse_new_pause(connection)


def _commit_then_mark(connection: Connection, directory: Path, *, new: bool) -> None:
    """The database first, then the file, so the file is never ahead of it. The
    pause is still in place: it is lifted only once the file is there, and a run
    that stops here is simply run again."""
    connection.commit()
    try:
        _write_restore_mark(directory, new=new)
    except (OSError, AppKeyError):
        raise AppKeyError(
            f"the restore mark could not be written in {directory / 'web'}: the "
            "application stays paused. What was settled is saved; repair the "
            "folder and run the same command again"
        ) from None
    _lock_key_writers(connection)


def _require_answers(answers: Sequence[tuple[str, bool]]) -> frozenset[str]:
    """The roads answered "don't send"; each road once, and a road by name."""
    seen: set[str] = set()
    for road, _ in answers:
        if road not in ROADS:
            raise AppKeyError(
                f"{road!r} is not a road; the roads are {', '.join(ROADS)}"
            )
        if road in seen:
            raise AppKeyError(f"the road {road!r} is answered twice")
        seen.add(road)
    return frozenset(road for road, send in answers if not send)


def _install_actions() -> None:
    try:
        active_audit_actions()
    except AuditActionsNotInstalledError:  # the command builds no app
        install_audit_actions(AuditActionRegistry.from_manifests(()))


def confirm_restore(
    *,
    pause: str | None = None,
    answers: Sequence[tuple[str, bool]] = (),
    access_checked: bool = False,
    without_modules: Sequence[str] = (),
    apply: bool = False,
) -> Confirmation:
    """Settle what waits and lift the pause; without `apply` everything is
    rolled back.

    `pause` is the time the dry run showed (another pause's is refused),
    `answers` says for each road with rows made since the pause whether they go
    out, and `access_checked` that access taken away since the backup has been
    looked at. After a real restore a new restore mark is written. Where
    nothing is paused, only a differing restore mark is confirmed."""
    dont_send = _require_answers(answers)
    directory = key_dir()
    _say_which_application()
    with _database() as connection:
        rows = _require_rows(connection)
        _require_main_matches(_read_main(directory), rows)
        if not rows:
            raise AppKeyError(f"the database records no app key. {_HOW_TO_CREATE}")
        marks = _active_marks(rows)
        if _COPY in marks:
            raise AppKeyError("This is a test copy. It stays shut.")
        paused = outside_paused(connection)
        held = _pause_from(marks[0]) if len(marks) == 1 else None
        if paused and (
            held is None or _other_database(held, database_mark(connection))
        ):
            raise AppKeyError(
                "this database was put back and not paused: run "
                "`pause --backup-time <time of the backup>` first"
            )
        token = held.token if held else ""
        _require_modules(connection, without_modules)
        if apply:
            if paused and pause != token:
                raise AppKeyError(f"give this pause's time: --pause {token}")
            if not access_checked:
                raise AppKeyError(
                    "look at who has access again first, then add --access-checked"
                )
        elif pause not in (None, token):
            raise AppKeyError(f"that is not this pause; it is --pause {token}")
        # A second's rows count as old: the pause's time has no fraction.
        before = held.at + timedelta(seconds=1) if held and held.at else None
        restore = Restore(before, dont_send)
        changed = 0
        lost = bool(paused and held and not held.precaution)
        numbers_read = False
        if paused:
            _lock_key_writers(connection)
            if not _restore_hooks and _sealed_tables(connection):
                _run_hooks(connection, [], "confirm-restore")
            changed += sum(hook(connection, restore) for hook in _restore_hooks)
            changed += _end_waiting_mail(connection, "database restored", restore)
            # Modules' own links and grants, now that every module is loaded.
            changed += _end_links(connection, before)
            answered = {road for road, _ in answers}
            missing = sorted(r for r, n in restore.since.items() if n) if apply else []
            if unanswered := [r for r in missing if r not in answered]:
                raise AppKeyError(
                    f"rows wait that were made since the pause: answer --send or "
                    f"--dont-send for {', '.join(unanswered)}"
                )
            # A real restore always gets a new mark, a precaution only where
            # none is there. After the restore tool, and on a repeated run, that
            # is one more: no harm, no list has gone out while paused.
            if apply and (lost or not _present(directory / "web" / "restore.mark")):
                # in the transaction of what it ends: a second run finds zeros
                _confirm_line(
                    connection,
                    rows,
                    held,
                    _roads(restore),
                    restore,
                    without_modules,
                    lifted=False,
                )
                _commit_then_mark(connection, directory, new=lost)
                _require_same_pause(connection, marks[0])
        restore_marks = sum(hook(connection) for hook in _mark_hooks)
        if not paused and not restore_marks:
            raise AppKeyError("nothing to confirm")
        roads = _roads(restore)
        if paused:
            # `pause` takes no lock: only the pause this run saw is lifted
            lifted = connection.execute(
                update(key_checks)
                .where(key_checks.c.database_mark == marks[0])
                .values(database_mark=database_mark(connection))
            )
            if not lifted.rowcount:
                _refuse_new_pause(connection)
        # After the key rows, the order a pause takes too: neither waits for the
        # other the wrong way round.
        if lost and held is not None and _has_restores(connection):
            _close_restore(connection, marks[0], held, now=func.now())
            found = connection.scalar(
                select(_restores.c.numbers).where(_restores.c.mark == marks[0])
            )
            numbers_read = bool(found and found.get("read"))
        if apply:
            _confirm_line(
                connection,
                rows,
                held,
                roads,
                restore,
                without_modules,
                lifted=True,
                restore_marks=restore_marks,
            )
            _forget_read_numbers()
            connection.commit()
        else:
            connection.rollback()
    return Confirmation(
        paused,
        token,
        held.backup_at if held else None,
        held.at if held else None,
        roads,
        restore_marks,
        changed,
        lost,
        numbers_read,
    )


@dataclass(frozen=True)
class Detached:
    secret_settings: int
    sealed_values: int
    changed_by_modules: int
    key_id: str | None  # the copy's own new key; None on a dry run


def detach_copy(
    database: str,
    *,
    apply: bool = False,
    disk_copy: bool = False,
    without_modules: Sequence[str] = (),
    web_gid: int | None = None,
    worker_gid: int | None = None,
) -> Detached:
    """Take every stored login out of a COPY of a database, end its sign-ins and
    give it a new key that keeps it shut.

    Refused where the environment says production (nothing stated counts as
    production), where the key folder holds any key (a copy never gets the live
    one), and, unless `disk_copy` says the machine was cloned, where the
    database number does not show this is a copy. `database` is its name, typed.
    The emptying and the new key, marked `copy`, are one save; a run that was
    interrupted is simply run again.
    """
    from dotmac_kernel.config import resolve_production

    if resolve_production(None, attached=False):
        raise AppKeyError(
            "detach-copy is refused where the environment says production, or "
            "says nothing"
        )
    directory = key_dir()
    name_of_app = app_name()
    _say_which_application()
    held = [
        directory / "main.key",
        _web_file(directory),
        _worker_file(directory),
        _signing_file(directory),
    ]
    table = cast(Table, DomainSetting.__table__)
    with _locked(directory), _database() as connection:
        rows = _require_rows(connection)
        name = (
            connection.scalar(text("SELECT current_database()"))
            if connection.dialect.name == "postgresql"
            else connection.engine.url.database
        )
        if database != name:
            raise AppKeyError("that is not the name of the connected database")
        pending = f"detach:{database_mark(connection)}"
        own = None
        if _present(directory / "main.key"):
            found = _read_main(directory)
            # Its own half-done work: a key this database never recorded.
            if found.pending == pending and not any(
                key.key_id in rows for key in found.keys
            ):
                own = found
        if rows and own is None and any(_present(path) for path in held):
            raise AppKeyError(
                f"{directory} already holds keys: a test copy has none. This may "
                "be the live installation"
            )
        marks = {row.database_mark for row in rows.values()}
        # Only cluster and database numbers prove a copy: a live database that
        # was restored or paused must not pass for one.
        here = database_mark(connection).split(":")[:2]
        proven_copy = bool(marks) and all(
            not _is_paused(mark) and mark.split(":")[:2] != here for mark in marks
        )
        if not proven_copy and not disk_copy:
            raise AppKeyError(
                "nothing shows this database is a copy. Pass `--disk-copy` only "
                "for a cloned disk or machine, never for the live database"
            )
        _require_modules(connection, without_modules)
        _lock_key_writers(connection)
        changed = _run_hooks(connection, _detach_hooks, "detach-copy")
        # First: a waiting outside sign-in holds a mandatory secret column.
        _end_sign_ins(connection, "database_copied")
        _end_links(connection, None)
        changed += _end_waiting_mail(connection, "database copied")
        sealed = _discard_sealed(connection, None)
        sealed += len(
            record_secrets.empty_secrets(connection, None, skip=_copy_erasers)
        )
        erasing = [
            found
            for found in record_secrets.secret_columns(connection)
            if found in _copy_erasers
        ]
        sealed += sum(
            record_secrets.secret_rows(connection, *found) for found in erasing
        )
        sealed += len(_discard_signing(connection, None))
        secret = connection.execute(delete(table).where(table.c.is_secret)).rowcount
        if _has_restores(connection):  # a copy has no lost hours
            with command_session(connection) as session:
                session.execute(delete(AppRestore))
        connection.execute(delete(key_checks))
        if not apply:
            connection.rollback()
            return Detached(secret, sealed, changed, None)
        main = own or _MainFile(
            name_of_app, secrets.token_hex(16), (_new_key(),), pending
        )
        _write_main(directory, main)
        _publish(directory, main, web_gid=web_gid, worker_gid=worker_gid)
        _first_restore_mark(directory, web_gid=web_gid)
        _record(connection, main, mark=_COPY, commit=False)
        if erasing:  # under the new key, which the database now records
            _install_from_files(connection)
            for found in erasing:
                record_secrets.write_erased(connection, *found)
        connection.commit()
        _write_main(directory, replace(main, pending=None))
    return Detached(secret, sealed, changed, _active_id(main))


def _install_from_files(connection: Connection) -> str:
    """Install this process's keys for `rewrite`; returns the active id."""
    _load("worker", connection, needed=True, isolated=False)
    rows = _require_rows(connection)
    return next(k for k, row in rows.items() if row.status == "active")


def _require_copy(connection: Connection, command: str) -> None:
    rows = _require_rows(connection)
    if any(r.status == "active" and r.exported_at is None for r in rows.values()):
        raise AppKeyError(
            f"the active key has no verified copy: run `export` before `{command}`"
        )


def rewrite() -> tuple[str, int, list[str]]:
    """Move every stored secret onto the active key: (id, rewritten, unreadable).

    Needs web.keys and worker.keys, and a verified copy of the active key. Each
    row is updated only if unchanged since it was read, and committed alone, so
    it can be interrupted and re-run.
    """
    _say_which_application()
    table = cast(Table, DomainSetting.__table__)
    rewritten = 0
    failed: list[str] = []
    with _database() as connection:
        _require_copy(connection, "rewrite")
        active_id = _install_from_files(connection)
        rows = connection.execute(
            select(table).where(table.c.is_secret, table.c.value_text.is_not(None))
        ).all()
        ring = settings_crypto.keyring()
        for row in rows:
            tenant: UUID | None = row.tenant_id
            target = ring.active(tenant)
            stored = row.value_text
            if not stored or target is None:
                continue
            if settings_crypto.encrypted_key_id(stored) == target.key_id:
                continue
            try:
                moved = settings_crypto.encrypt_value(
                    stored, place=SettingPlace.of(row)
                )
            except settings_crypto.SettingsEncryptionError:
                failed.append(_setting_name(row))
                continue
            result = connection.execute(
                update(table)
                .where(table.c.id == row.id, table.c.value_text == stored)
                .values(value_text=moved)
            )
            connection.commit()
            rewritten += result.rowcount
        for store in _sealed_stores:
            rewritten += store.rewrite(connection, active_id)
            connection.commit()
        sealed_again, unread = record_secrets.rewrite_secrets(connection)
        connection.commit()
        rewritten += sealed_again
        failed += unread
    return active_id, rewritten, failed


def _setting_name(row: Any) -> str:
    domain = getattr(row.domain, "value", row.domain)
    owner = f"organisation {row.tenant_id}" if row.tenant_id else "platform"
    return f"{domain}.{row.key} ({row.scope_kind}, {owner})"


def _signing_rows(connection: Connection, key_ids: list[str] | None) -> list[Any]:
    """Settings holding a signing key sealed under one of ``key_ids`` (or any)."""
    table = cast(Table, DomainSetting.__table__)
    prefixes = [f"{signing_key.PREFIX}{k}:" for k in key_ids] if key_ids else []
    rows = connection.execute(
        select(table).where(
            table.c.value_text.startswith(signing_key.PREFIX, autoescape=True)
        )
    ).all()
    return [
        row
        for row in rows
        if key_ids is None or row.value_text.startswith(tuple(prefixes))
    ]


def _discard_signing(connection: Connection, key_ids: list[str] | None) -> list[str]:
    table = cast(Table, DomainSetting.__table__)
    rows = _signing_rows(connection, key_ids)
    if rows:
        connection.execute(delete(table).where(table.c.id.in_([r.id for r in rows])))
    return [_setting_name(row) for row in rows]


def _values_under(connection: Connection, key_id: str) -> int:
    """Stored values only `key_id` can read: secret settings and every column
    named `sealed_value` in the database."""
    table = DomainSetting.__table__
    count = connection.scalar(
        select(func.count())
        .select_from(table)
        .where(
            table.c.is_secret,
            table.c.value_text.startswith(f"enc:{key_id}:", autoescape=True),
        )
    )
    total = int(count or 0)
    total += len(_signing_rows(connection, [key_id]))
    for sealed_table in _sealed_tables(connection):
        _require_guarded(connection, sealed_table)
        query = (
            f"SELECT count(*) FROM {sealed_table} "  # noqa: S608  # nosec B608
            "WHERE sealed_value LIKE :prefix"
        )
        prefix = f"{SEALED_PREFIX}{key_id}:%"
        total += int(connection.scalar(text(query), {"prefix": prefix}) or 0)
    for table_name, column in record_secrets.secret_columns(connection):
        _require_guarded(connection, table_name, trigger=f"app_key_guard_{column}")
    return total + record_secrets.count_secrets(connection, key_id)


def retire(*, web_gid: int | None = None, worker_gid: int | None = None) -> list[str]:
    """Stop using retired keys, only once no stored value is left under them.
    They stay in main.key and its copies until `forget_keys`."""
    directory = key_dir()
    with _locked(directory), _database() as connection:
        main = _read_main(directory)
        rows = _require_rows(connection)
        _require_main_matches(main, rows)
        if _active_id(main) not in rows:
            raise AppKeyError("a rotation is unfinished: run `rotate` again")
        _require_copy(connection, "retire")
        _lock_key_writers(connection)  # no write may arrive between count and delete
        retired = sorted(k for k, row in rows.items() if row.status == "retired")
        left = {key_id: _values_under(connection, key_id) for key_id in retired}
        if any(left.values()):
            described = ", ".join(f"{k}: {n}" for k, n in left.items() if n)
            raise AppKeyError(
                f"values are still stored under the old key ({described}): "
                "run `rewrite`"
            )
        connection.execute(delete(key_checks).where(key_checks.c.status == "retired"))
        connection.commit()
        main = replace(
            main,
            keys=tuple(
                k if k.status == "active" else _Main(k.key_id, "archived", k.main)
                for k in main.keys
            ),
        )
        _write_main(directory, main)
        _publish(directory, main, web_gid=web_gid, worker_gid=worker_gid)
    return retired


def _kept_backup_keys(folders: Sequence[Path]) -> set[str]:
    """Every key id any kept backup's manifest names. Anything unclear refuses.

    An empty list is clear: the backup was taken before the app had a key, so
    it needs none. A manifest without the list says nothing and refuses."""
    needed: set[str] = set()
    for folder in folders:
        try:
            found = sorted(folder.glob(f"*{_MANIFEST_SUFFIX}"))
            for path in found:
                ids = json.loads(path.read_text(encoding="utf-8"))["app_key_ids"]
                if not isinstance(ids, list):
                    raise ValueError
                needed.update(str(key_id) for key_id in ids)
        except (OSError, ValueError, KeyError, TypeError):
            raise AppKeyError(
                f"a backup manifest in {folder} does not say which keys it needs"
            ) from None
        if not found:
            raise AppKeyError(f"no backup manifest in {folder}; nothing is forgotten")
    return needed


def forget_keys(folders: Sequence[Path], *, apply: bool = False) -> list[str]:
    """Drop archived keys that no kept backup names. Name EVERY backup folder,
    second copies included."""
    directory = key_dir()
    if not folders:
        raise AppKeyError("name the backup folders with `--manifests`")
    with _locked(directory):
        main = _read_main(directory)
        needed = _kept_backup_keys(folders)
        dropped = sorted(
            k.key_id
            for k in main.keys
            if k.status == "archived" and k.key_id not in needed
        )
        if apply and dropped:
            _write_main(
                directory,
                replace(
                    main, keys=tuple(k for k in main.keys if k.key_id not in dropped)
                ),
            )
    return dropped


def _drop_sign_ins_on_the_way(connection: Connection) -> None:
    """An outside sign-in that waits lives minutes, and its secret column takes
    no empty value: the row goes."""
    from dotmac_kernel.models import ExternalSignInState

    table = cast(Table, ExternalSignInState.__table__)
    if inspect(connection).has_table(table.name, schema=table.schema):
        connection.execute(delete(table))


@dataclass(frozen=True)
class Lost:
    secrets: tuple[str, ...]  # names to be entered again
    key_id: str | None  # the new key; None on a dry run


def _sealed_names(connection: Connection, table: str, key_ids: list[str]) -> list[str]:
    """The identifying columns of the rows under lost keys; never the value."""
    query = f"SELECT * FROM {table} WHERE sealed_value LIKE :p"  # noqa: S608  # nosec B608
    names = []
    for key_id in key_ids:
        found = connection.execute(text(query), {"p": f"{SEALED_PREFIX}{key_id}:%"})
        for row in found.mappings():
            named = ", ".join(
                f"{column} {row[column]}"
                for column in ("organisation_id", "connection_id", "name", "id")
                if column in row
            )
            names.append(f"{table} ({named})")
    return names


def _still_opening(directory: Path, rows: dict[str, Any]) -> list[Path]:
    """Key files whose material passes a recorded key's check, whatever their
    rights. A file that is there and cannot be read also counts. signing.keys is
    asked apart: nothing in the database checks it."""
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

    def works(form: str, entry: dict[str, str]) -> bool:
        row = rows.get(entry["key_id"])
        if row is None:
            return False
        if form == _WORKER_FORMAT:
            private = X25519PrivateKey.from_private_bytes(
                base64.b64decode(entry["outside_private"])
            )
            return _b64(_hpke.public_bytes(private)) == row.outside_public
        if form == _WEB_FORMAT:
            return hmac.compare_digest(
                _settings_check(entry["settings_key"], entry["key_id"]),
                row.settings_check,
            )
        main = _Main(entry["key_id"], "active", base64.b64decode(entry["main"]))
        return _matches(main.derived(), row)

    found = []
    for path, form in (
        (directory / "main.key", _MAIN_FORMAT),
        (_web_file(directory), _WEB_FORMAT),
        (_worker_file(directory), _WORKER_FORMAT),
    ):
        if not _present(path):
            continue
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
            if any(works(form, entry) for entry in document["keys"]):
                found.append(path)
        except OSError:
            found.append(path)
        except (ValueError, KeyError, TypeError):
            continue  # damaged: opens nothing
    return found


def reset_lost(
    database: str,
    *,
    confirm_app: str | None = None,
    copy_lost: bool = False,
    apply: bool = False,
    web_gid: int | None = None,
    worker_gid: int | None = None,
) -> Lost:
    """The exit for a key lost with no copy: empty what only it could read, name
    each secret to enter again, make a new key, and audit it.

    Refused while a key file here still works (signing.keys: while a signing key
    is stored that it may open), and while the database records a verified copy
    (unless `copy_lost`). `apply` needs the app's name typed. The
    new key starts PAUSED: only `confirm-restore` lifts that. Never runs by
    itself."""
    _say_which_application()
    directory = key_dir()
    name_of_app = app_name()
    table = cast(Table, DomainSetting.__table__)
    with _locked(directory), _database() as connection:
        rows = _require_rows(connection)
        name = (
            connection.scalar(text("SELECT current_database()"))
            if connection.dialect.name == "postgresql"
            else connection.engine.url.database
        )
        if database != name:
            raise AppKeyError("that is not the name of the connected database")
        if not rows:
            raise AppKeyError("this database records no key: nothing is lost")
        if any(row.app != name_of_app for row in rows.values()):
            raise AppKeyError("this database belongs to another application")
        working = _still_opening(directory, rows)
        signing = _signing_file(directory)
        # Whether it is the right file nothing here can tell: it counts wherever
        # something sealed under a recorded key is stored, and only there.
        signed = [_setting_name(row) for row in _signing_rows(connection, sorted(rows))]
        if not _present(signing):
            signed = []
        trusted = (
            f"{signing} still opens {', '.join(signed)}: with that key gone, a new "
            "one is made and everybody who trusts the old one must be given its "
            "public half"
        )
        if working:
            raise AppKeyError(
                f"the key is not lost: {', '.join(map(str, working))} still opens "
                "secrets. With main.key run `publish`; otherwise read or note them "
                "first, then move the file away" + (f". {trusted}" if signed else "")
            )
        if signed:
            raise AppKeyError(
                f"{trusted}. If main.key or a copy of it may still turn up, stop "
                "here: `publish` or `import` brings everything back. Only if not, "
                "move that file away and run this again"
            )
        copied = [r.exported_at for r in rows.values() if r.exported_at is not None]
        if copied and not copy_lost:
            raise AppKeyError(
                f"a copy of this key was verified on {max(copied):%Y-%m-%d}: run "
                "`import --in <copy>`. Only if that copy is gone too, add "
                "`--copy-lost`"
            )
        if apply and confirm_app != name_of_app:
            raise AppKeyError("to empty, type this application's name in `--app`")
        _require_stopped(connection)
        lost = sorted(rows)
        installations = {row.installation for row in rows.values()}
        # A restored database keeps its pause, or gets one with every sign-in
        # ended; with only the key lost the sign-ins stay. A copy stays one.
        marked = _COPY if _COPY in _active_marks(rows) else ""
        if not marked:
            marked = _write_pause(connection, rows, write=apply)
        _lock_key_writers(connection)
        names: list[str] = []
        ids: list[Any] = []
        for row in connection.execute(select(table).where(table.c.is_secret)).all():
            if settings_crypto.encrypted_key_id(row.value_text) in lost:
                ids.append(row.id)
                names.append(_setting_name(row))
        for sealed_table in _sealed_tables(connection):
            names += _sealed_names(connection, sealed_table, lost)
        _discard_sealed(connection, lost)
        _drop_sign_ins_on_the_way(connection)
        names += _discard_signing(connection, lost)
        names += record_secrets.empty_secrets(connection, lost)
        connection.execute(delete(table).where(table.c.id.in_(ids)))
        connection.execute(delete(key_checks))
        try:
            active_audit_actions()
        except AuditActionsNotInstalledError:  # the command builds no app
            install_audit_actions(AuditActionRegistry.from_manifests(()))
        insert_platform_audit_event(
            connection,
            action=_RESET_ACTION,
            entity_type="app_key",
            entity_id=",".join(sorted(installations)),
            details={"lost_keys": lost, "secrets": names},
        )
        if not apply:
            connection.rollback()
            return Lost(tuple(names), None)
        for path in (
            directory / "main.key",
            _web_file(directory),
            _worker_file(directory),
            _signing_file(directory),
        ):
            if _present(path):  # kept aside, in case the loss was a mistake
                path.rename(path.with_name(f"{path.name}.lost-{int(time.time())}"))
        main = _MainFile(name_of_app, secrets.token_hex(16), (_new_key(),), marked)
        _write_main(directory, main)
        _publish(directory, main, web_gid=web_gid, worker_gid=worker_gid)
        # One transaction with the emptying: the pause is never lost in between.
        _record(connection, main, mark=marked)
        _write_main(directory, replace(main, pending=None))
    return Lost(tuple(names), _active_id(main))


def _passphrase_key(passphrase: str, salt: bytes) -> bytes:
    from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

    # One spelling of each character, whichever system typed it.
    normal = unicodedata.normalize("NFC", passphrase)
    return Scrypt(salt=salt, length=32, **_SCRYPT).derive(normal.encode())


def _require_strong(passphrase: str) -> None:
    minimum = max(
        _PASSPHRASE_FLOOR, int(os.environ.get(MIN_PASSPHRASE_ENV_VAR, "") or 0)
    )
    normal = unicodedata.normalize("NFC", passphrase)
    if len(normal) < minimum or len(set(normal)) < 8:
        raise AppKeyError(
            f"the passphrase needs at least {minimum} characters, not all alike; "
            "let the password manager make it"
        )


def _open_copy(source: Path, passphrase: str) -> bytes:
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

    try:
        outer = json.loads(source.read_text(encoding="utf-8"))
        if outer["format"] != _EXPORT_FORMAT:
            raise ValueError
        salt, nonce, sealed = (
            base64.b64decode(outer[name], validate=True)
            for name in ("salt", "nonce", "sealed")
        )
    except OSError:
        raise AppKeyError(f"cannot read {source}") from None
    except (ValueError, KeyError, TypeError):
        raise AppKeyError(f"{source} is not a key copy") from None
    try:
        return ChaCha20Poly1305(_passphrase_key(passphrase, salt)).decrypt(
            nonce, sealed, _EXPORT_FORMAT.encode()
        )
    except InvalidTag:
        raise AppKeyError("wrong passphrase, or the copy is damaged") from None


def _mark_copied(connection: Connection, main: _MainFile) -> None:
    connection.execute(
        update(key_checks)
        .where(key_checks.c.key_id.in_([k.key_id for k in main.keys]))
        .values(exported_at=datetime.now(UTC))
    )
    connection.commit()


def export_copy(out: Path, passphrase: str) -> None:
    """One file holding main.key, locked with the passphrase. It is read back and
    opened before the database records that a copy exists."""
    from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

    _require_strong(passphrase)
    directory = key_dir()
    if out.exists() or out.is_symlink():
        raise AppKeyError(f"{out} exists; a copy is never overwritten")
    if out.resolve().is_relative_to(directory.resolve()):
        raise AppKeyError("keep the copy outside the key folder and off this server")
    with _locked(directory), _database() as connection:
        main = _read_main(directory)
        _require_main_matches(main, _require_rows(connection))
        document = main.document().encode()
        salt, nonce = secrets.token_bytes(16), secrets.token_bytes(12)
        sealed = ChaCha20Poly1305(_passphrase_key(passphrase, salt)).encrypt(
            nonce, document, _EXPORT_FORMAT.encode()
        )
        _write(
            out,
            json.dumps(
                {
                    "format": _EXPORT_FORMAT,
                    "salt": _b64(salt),
                    "nonce": _b64(nonce),
                    "sealed": _b64(sealed),
                }
            ),
        )
        if not hmac.compare_digest(_open_copy(out, passphrase), document):
            raise AppKeyError(f"{out} did not read back; do not rely on it")
        _mark_copied(connection, main)


def import_copy(
    source: Path,
    passphrase: str,
    *,
    web_gid: int | None = None,
    worker_gid: int | None = None,
) -> str:
    """Restore the key files from a copy, onto a restored database. Where a
    main.key exists, missing keys are added to it; none is replaced."""
    directory = key_dir()
    opened = _open_copy(source, passphrase)
    copy = _parse_main(source, _document(source, _MAIN_FORMAT, opened.decode()))
    if copy.app != app_name():
        raise AppKeyError(f"{source} belongs to another application")
    with _locked(directory), _database() as connection:
        rows = _require_rows(connection)
        if not rows:
            raise AppKeyError(
                "this database records no key: it is from before the first key. "
                "Run `create` (with main.key here, `create --adopt <app name>`); "
                "keep this copy for newer backups"
            )
        if _present(directory / "main.key"):
            held = _read_main(directory)
            if held.installation != copy.installation:
                raise AppKeyError(f"{source} belongs to another installation")
            have = {k.key_id: k.main for k in held.keys}
            if any(have.get(k.key_id, k.main) != k.main for k in copy.keys):
                raise AppKeyError("the copy and main.key disagree; nothing changed")
            extra = tuple(
                k for k in held.keys if k.key_id not in {c.key_id for c in copy.keys}
            )
            copy = replace(copy, keys=(*copy.keys, *extra))
        # Before anything is written: a wrong copy leaves the folder untouched.
        _require_main_matches(copy, rows)
        main = _follow(copy, rows)
        _write_main(directory, main)
        _publish(directory, main, web_gid=web_gid, worker_gid=worker_gid)
        _mark_copied(connection, _parse_main(source, json.loads(opened)))
    return _active_id(main)


def _typed_passphrase(*, confirm: bool) -> str:
    if not sys.stdin.isatty():
        raise AppKeyError("the passphrase is typed: run this from a terminal")
    first = getpass.getpass("Passphrase: ")
    if confirm and getpass.getpass("Again: ") != first:
        raise AppKeyError("the two passphrases differ")
    return first


def _typed_time(value: str) -> datetime:
    """ISO 8601 with its zone, or 20261227T204500Z."""
    at = _read_time(value)
    if at is not None:
        return at
    try:
        at = datetime.fromisoformat(value)
    except ValueError:
        raise argparse.ArgumentTypeError("not a time") from None
    if at.tzinfo is None:
        raise argparse.ArgumentTypeError("give the time with its zone")
    return at


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="dotmac-app-key", allow_abbrev=False)
    parser.add_argument(
        "--load",
        action="append",
        default=[],
        metavar="MODULE",
        help="import an app module first (registers its settings and sealed stores)",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    for name in (
        "create",
        "publish",
        "rotate",
        "retire",
        "import",
        "detach-copy",
        "reset-lost",
    ):
        sub = commands.add_parser(name)
        sub.add_argument("--web-gid", type=int, help="group that may read web.keys")
        sub.add_argument("--worker-gid", type=int, help="group for worker.keys")
        if name == "import":
            sub.add_argument("--in", dest="source", type=Path, required=True)
        if name in ("detach-copy", "reset-lost"):
            sub.add_argument("--database", required=True, help="its name, typed")
        if name == "reset-lost":
            sub.add_argument("--app", help="this app's name, typed, to apply")
            sub.add_argument("--copy-lost", action="store_true")
        if name == "create":
            sub.add_argument("--adopt", metavar="APP", help="record the key here")
            sub.add_argument("--if-absent", action="store_true")
        if name in ("create", "publish"):
            sub.add_argument("--signer-gid", type=int, help="group for signing.keys")
        if name in ("detach-copy", "reset-lost"):
            sub.add_argument("--apply", action="store_true")
        if name == "detach-copy":
            sub.add_argument("--disk-copy", action="store_true")
            sub.add_argument(
                "--without-module", action="append", default=[], metavar="SCHEMA"
            )
    first = commands.add_parser("init-files")
    for flag in ("--web-gid", "--worker-gid", "--signer-gid"):
        first.add_argument(flag, type=int)
    forget = commands.add_parser("forget-keys")
    forget.add_argument("--manifests", type=Path, action="append", default=[])
    forget.add_argument("--apply", action="store_true")
    paused = commands.add_parser("pause")
    paused.add_argument(
        "--backup-time",
        type=_typed_time,
        help="when the restored backup was taken: also ends every sign-in",
    )
    for flag in ("--web-gid", "--worker-gid", "--signer-gid"):
        paused.add_argument(flag, type=int, help=argparse.SUPPRESS)
    commands.add_parser("status")
    confirm = commands.add_parser("confirm-restore")
    confirm.add_argument("--apply", action="store_true")
    confirm.add_argument("--pause", help="the pause's time, as the dry run shows it")
    confirm.add_argument("--access-checked", action="store_true")
    for flag, send in (("--send", True), ("--dont-send", False)):
        confirm.add_argument(
            flag,
            dest="answers",
            action="append",
            default=[],
            type=lambda road, send=send: (road, send),
            metavar="ROAD",
        )
    confirm.add_argument(
        "--without-module", action="append", default=[], metavar="SCHEMA"
    )
    commands.add_parser("export").add_argument("--out", type=Path, required=True)
    commands.add_parser("rewrite")
    commands.add_parser("check").add_argument(
        "role", choices=("web", "worker", "signer")
    )
    return parser


def _access_words(found: Confirmation) -> str:
    since = f"{found.backup_at:%Y-%m-%d %H:%M} UTC" if found.backup_at else "the backup"
    until = (
        f" (restored {found.paused_at:%Y-%m-%d %H:%M} UTC)" if found.paused_at else ""
    )
    return (
        f"What was taken away since {since}{until} is back: people who left or were "
        "suspended, roles, keys for other applications, a changed password, a "
        "second step set anew, support and remote access, links to one record "
        "that were taken back; also people at customers and vendors who sign in "
        "to a portal. Remote access given since "
        f"{since} isn't known here: look at the device. The proof may be outside "
        'this database: sent "password changed" mail, whoever manages staff, '
        "the log server. Recovery codes still work."
    )


def _say_confirmation(
    found: Confirmation, args: argparse.Namespace, say: Callable[[str], None]
) -> None:
    if args.apply:
        say("confirmed; outside work goes on")
        return
    if found.paused:
        say(f"paused; --pause {found.pause}")
        for road, (old, since) in found.roads.items():
            say(
                f"  {road}: {old} made before the pause (for a person), "
                f"{since} made since (--send or --dont-send)"
            )
        since_backup = (
            f"{found.backup_at:%Y-%m-%d %H:%M} UTC" if found.backup_at else "the backup"
        )
        if found.restored:
            say(
                "Document numbers go on from the last one given before the restore."
                if found.numbers_read
                else "The last numbers given out weren't read. Answer Document "
                "numbering first: until then no invoice, receipt or ticket gets a "
                "number."
            )
            say(
                f"Not known here since {since_backup}: asks from customers, credit "
                "notes and voids, invoices made by hand, write-offs, transfers "
                "between customers, order refunds and deposits made by hand, "
                "payouts, waiting-list decisions, control figures, receipts and "
                "statements."
            )
        say(
            f"Files for the bank taken since {since_backup} aren't known here: "
            "compare with the bank's statement before making a new one."
        )
    say(f"restore marks to confirm: {found.restore_marks}")
    say(_access_words(found))
    words = ["dotmac-app-key"]
    words += [f"--load {module}" for module in args.load]
    words.append("confirm-restore")
    if found.paused:
        words.append(f"--pause {found.pause}")
    words += [f"--without-module {name}" for name in args.without_module]
    words += [
        f"<--send|--dont-send> {road}"
        for road, (_, since) in found.roads.items()
        if since
    ]
    words += ["--access-checked", "--apply"]
    say(" ".join(words))


def _run(args: argparse.Namespace, say: Callable[[str], None]) -> int:
    install_database_error_cleaning()
    install_fresh_locked_reads()
    for module in args.load:
        _name_of_composition(importlib.import_module(module))
    groups = {
        "web_gid": getattr(args, "web_gid", None),
        "worker_gid": getattr(args, "worker_gid", None),
    }
    signer = {"signer_gid": getattr(args, "signer_gid", None)}
    if args.command == "publish":
        say(f"wrote the key files for {publish(**groups, **signer)}")
    elif args.command == "confirm-restore":
        found = confirm_restore(
            pause=args.pause,
            answers=args.answers,
            access_checked=args.access_checked,
            without_modules=args.without_module,
            apply=args.apply,
        )
        _say_confirmation(found, args, say)
    elif args.command == "detach-copy":
        found = detach_copy(
            args.database,
            apply=args.apply,
            disk_copy=args.disk_copy,
            without_modules=args.without_module,
            **groups,
        )
        done = "deleted" if args.apply else "would delete"
        say(
            f"{done} {found.secret_settings} secret setting(s) and "
            f"{found.sealed_values} sealed value(s); modules changed "
            f"{found.changed_by_modules}; new key: {found.key_id or 'none (dry run)'}"
        )
    elif args.command == "init-files":
        say(f"the key files are in {init_files(**groups, **signer)}")
    elif args.command == "create" and args.if_absent:
        say(f"key {ensure(**groups, **signer)} is ready")
    elif args.command == "create":
        key_id = create(adopt=args.adopt, **groups, **signer)
        say(f"recorded key {key_id}; no copy yet: run `export`")
    elif args.command == "rotate":
        say(
            f"active key is {rotate(**groups)}; now `export` a copy, start web and "
            "workers, then `rewrite` and `retire`"
        )
    elif args.command == "rewrite":
        key_id, moved, failed = rewrite()
        say(f"rewrote {moved} value(s) onto {key_id}")
        for name in failed:
            say(f"could not be read, enter again: {name}")
        if environment_key_set():
            say(_ENVIRONMENT_KEY)
        return 1 if failed else 0
    elif args.command == "retire":
        say(f"removed: {', '.join(retire(**groups)) or 'nothing to remove'}")
    elif args.command == "forget-keys":
        dropped = forget_keys(args.manifests, apply=args.apply)
        done = "forgot" if args.apply else "would forget"
        say(f"{done}: {', '.join(dropped) or 'nothing'}")
    elif args.command == "status":
        with _database() as connection:
            rows = _require_rows(connection)
            for key_id, row in sorted(rows.items()):
                copy = row.exported_at
                say(
                    f"{key_id}: {row.status}; "
                    + (f"copy verified {copy:%Y-%m-%d}" if copy else "NO COPY YET")
                )
            say(f"outside work paused: {outside_paused(connection)}")
        if environment_key_set():
            say(_ENVIRONMENT_KEY)
    elif args.command == "pause":
        recorded = pause(args.backup_time)
        say("outside work is paused until `confirm-restore --apply`")
        if not recorded:
            say(
                "Nothing was recorded as put back. After a restore, give --backup-time."
            )
    elif args.command == "reset-lost":
        lost = reset_lost(
            args.database,
            confirm_app=args.app,
            copy_lost=args.copy_lost,
            apply=args.apply,
            **groups,
        )
        done = "emptied" if args.apply else "would empty"
        say(f"{done} {len(lost.secrets)} secret(s); enter each again:")
        for name in lost.secrets:
            say(f"  {name}")
        say(f"new key: {lost.key_id or 'none (dry run)'}")
        if lost.key_id:
            say("outside work stays paused until `confirm-restore --apply`")
    elif args.command == "export":
        export_copy(args.out, _typed_passphrase(confirm=True))
        say(f"wrote {args.out}; move it off this server")
    elif args.command == "import":
        passphrase = _typed_passphrase(confirm=False)
        say(f"restored key {import_copy(args.source, passphrase, **groups)}")
    else:
        with _database() as connection:
            ids = _load(args.role, connection, needed=True, isolated=False)
            waiting = any(
                r.status == "active" and r.exported_at is None
                for r in _require_rows(connection).values()
            )
        say(f"{args.role} keys pass: {', '.join(ids)}")
        if waiting:
            say("no copy yet: run `export`")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        return _run(args, print)
    except AppKeyError as exc:
        print(f"refused: {exc}", file=sys.stderr)
    except Exception as exc:
        # Type only: a driver or parser error can quote what it was given.
        print(f"failed: {type(exc).__name__}", file=sys.stderr)
    return 1


__all__ = [
    "CLONE_NAME",
    "CLONE_PREFIX",
    "ROADS",
    "AppKeyError",
    "Confirmation",
    "Detached",
    "LastRestore",
    "Lost",
    "Pause",
    "Restore",
    "RestoreNumbers",
    "SealedStore",
    "app_name",
    "command_session",
    "confirm_restore",
    "create",
    "database_mark",
    "detach_copy",
    "ensure",
    "environment_key_set",
    "export_copy",
    "feed_state",
    "file_mark",
    "forget_keys",
    "given_before_restore",
    "import_copy",
    "init_files",
    "key_checks",
    "key_dir",
    "keys_expected",
    "last_restore",
    "main",
    "other_application",
    "outside_paused",
    "pause",
    "pause_of",
    "platform_restore_numbers",
    "publish",
    "register_copy_eraser",
    "register_detach_hook",
    "register_link_end_hook",
    "register_mark_hook",
    "register_restore_hook",
    "register_sealed_store",
    "reset_lost",
    "restore_numbers",
    "restores",
    "retire",
    "rewrite",
    "rotate",
    "start_check",
    "throwaway_name",
]

if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
