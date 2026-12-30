"""The signed order that lets `backup-run`, `backup-rehearse` and `backup-restore`
execute.

The owner signs a small file on their own computer::

    ssh-keygen -Y sign -f KEY -n dotmac-backup-order order.json

and it is checked here, offline, with `ssh-keygen -Y verify` against the keys
listed on the server. A `standing` order covers run and rehearse of one product
and environment until it runs out. A `restore` order covers one day, one
database server and named runs, and is spent by one successful restore.

It prevents mistakes. It does not stop someone with root on the server, who can
replace the list of keys or run the database tools directly.

This is not the Control Plane's authorization of a deployment and never stands
for one.
"""

from __future__ import annotations

import base64
import binascii
import calendar
import fcntl
import json
import os
import re
import stat
import subprocess
import tempfile
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Final

from .errors import PreconditionFailed, StepFailed

__all__ = [
    "BackupOrder",
    "claim_order",
    "clear_doubt",
    "load_order",
    "mark_in_doubt",
    "mark_spent",
]

NAMESPACE: Final = "dotmac-backup-order"
PRINCIPAL: Final = "backup-order"
SCHEMA: Final = "dotmac.backup-order/1"
STANDING: Final = "standing"
RESTORE: Final = "restore"

#: Fixed places, deliberately not options of any command.
TRUST_DIR = Path("/etc/dotmac/backup-order")
SPENT_DIR = Path("/var/lib/dotmac/backup-order/spent")
#: Who must own the trust files and the record of spent orders.
TRUSTED_UID = 0
SSH_KEYGEN = "/usr/bin/ssh-keygen"
#: A restore refuses a clock further than this from the second place's.
CLOCK_SKEW_SECONDS: Final = 300

_MAX_ORDER: Final = 65536
_MAX_SIGNATURE: Final = 16384
_MAX_TRUST: Final = 16384
_DAY: Final = 86400
_COMMON: Final = frozenset(
    {
        "schema",
        "order_id",
        "kind",
        "product",
        "environment",
        "not_before",
        "not_after",
    }
)
_KEYS: Final = {STANDING: _COMMON, RESTORE: _COMMON | {"server", "runs"}}
# Used as a file name: no separator, no leading dot.
_ORDER_ID: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
_SERVER: Final = re.compile(r"[A-Za-z0-9-]{1,64}")
_TIME_FORMAT: Final = "%Y-%m-%dT%H:%M:%SZ"
_WANTED: Final = (
    "--execute requires --authorization: a signed backup order (order.json, with "
    "its signature in order.json.sig). It is not a Control Plane receipt; see the "
    "README"
)


@dataclass(frozen=True, slots=True)
class BackupOrder:
    """An order whose signature, kind, product, environment and dates passed."""

    order_id: str
    kind: str
    product: str
    environment: str
    not_before: int
    not_after: int
    #: A restore only: the database server restored onto, and dataset to run.
    server: str = ""
    runs: Mapping[str, str] | None = None
    #: True only for a scheduled backup whose standing order has ended.
    run_out: bool = False

    @property
    def window(self) -> str:
        return f"{_shown(self.not_before)} to {_shown(self.not_after)}"


def _shown(epoch: float) -> str:
    return time.strftime(_TIME_FORMAT, time.gmtime(epoch))


def _refuse(why: str) -> PreconditionFailed:
    return PreconditionFailed(f"backup order refused: {why}")


def _trusted(path: Path, *, folder: bool = False) -> None:
    """Owned by the trusted user, no link, nobody else may write it."""
    try:
        found = os.lstat(path)
    except OSError:
        raise _refuse(f"{path} is missing or cannot be read") from None
    right_kind = stat.S_ISDIR if folder else stat.S_ISREG
    if not right_kind(found.st_mode) or (not folder and found.st_nlink != 1):
        raise _refuse(f"{path} must be a plain {'folder' if folder else 'file'}")
    if found.st_uid != TRUSTED_UID:
        raise _refuse(f"{path} is not owned by user {TRUSTED_UID}")
    if found.st_mode & 0o022:
        raise _refuse(f"{path} may be written by others")


def _bytes(path: Path, limit: int, what: str) -> bytes:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise _refuse(f"{what} is not a file")
            data = handle.read(limit + 1)
    except OSError:
        raise _refuse(f"{what} is missing or cannot be read") from None
    if len(data) > limit:
        raise _refuse(f"{what} is too large")
    return data


def _is_ed25519(blob: str) -> bool:
    try:
        raw = base64.b64decode(blob, validate=True)
    except (binascii.Error, ValueError):
        return False
    return len(raw) == 51 and raw.startswith(b"\x00\x00\x00\x0bssh-ed25519")


def _lines(data: bytes, what: str) -> list[str]:
    try:
        text = data.decode("ascii")
    except UnicodeDecodeError:
        raise _refuse(f"{what} is damaged") from None
    return [
        line.strip()
        for line in text.split("\n")
        if line.strip() and not line.startswith("#")
    ]


def _trust() -> tuple[bytes, bytes]:
    """The accepted signers and the revoked keys, both checked line by line."""
    signers_path = TRUST_DIR / "allowed_signers"
    revoked_path = TRUST_DIR / "revoked_keys"
    _trusted(TRUST_DIR, folder=True)
    _trusted(signers_path)
    _trusted(revoked_path)
    signers = _bytes(signers_path, _MAX_TRUST, str(signers_path))
    revoked = _bytes(revoked_path, _MAX_TRUST, str(revoked_path))
    keys = []
    for line in _lines(signers, str(signers_path)):
        parts = line.split()
        if (
            len(parts) != 4
            or parts[0] != PRINCIPAL
            or parts[1] != f'namespaces="{NAMESPACE}"'
            or parts[2] != "ssh-ed25519"
            or not _is_ed25519(parts[3])
        ):
            raise _refuse(f"{signers_path} is damaged")
        keys.append(parts[3])
    if not 1 <= len(keys) <= 2:
        raise _refuse(f"{signers_path} must list the main key and at most a spare")
    for line in _lines(revoked, str(revoked_path)):
        parts = line.split()
        # Two words exactly: a key after the first would otherwise be read as a
        # comment, and stay accepted.
        if len(parts) != 2 or parts[0] != "ssh-ed25519" or not _is_ed25519(parts[1]):
            raise _refuse(f"{revoked_path} is damaged")
    return signers, revoked


def _verify(document: bytes, signature: bytes) -> None:
    signers, revoked = _trust()
    try:
        with tempfile.TemporaryDirectory(prefix="backup-order-") as directory:
            files = {}
            for name, data in (
                ("signers", signers),
                ("revoked", revoked),
                ("signature", signature),
            ):
                files[name] = Path(directory) / name
                files[name].write_bytes(data)
            done = subprocess.run(  # noqa: S603  # nosec B603
                [
                    SSH_KEYGEN,
                    "-Y",
                    "verify",
                    "-f",
                    str(files["signers"]),
                    "-I",
                    PRINCIPAL,
                    "-n",
                    NAMESPACE,
                    "-s",
                    str(files["signature"]),
                    "-r",
                    str(files["revoked"]),
                ],
                input=document,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
                check=False,
                env={"LC_ALL": "C", "PATH": "/usr/bin:/bin"},
            )
    except (OSError, subprocess.TimeoutExpired):
        raise _refuse(f"{SSH_KEYGEN} could not check the signature") from None
    if done.returncode != 0:
        raise _refuse(
            "the signature is not by a listed, unrevoked key for backup orders"
        )


def _once(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    found = dict(pairs)
    if len(found) != len(pairs):
        raise ValueError("a key is repeated")
    return found


def _moment(value: object) -> int:
    if not isinstance(value, str):
        raise ValueError("not a time")
    return calendar.timegm(time.strptime(value, _TIME_FORMAT))


def _matches(pattern: re.Pattern[str], value: object) -> str:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise ValueError("not as expected")
    return value


def _parse(document: bytes) -> BackupOrder:
    try:
        data = json.loads(document.decode("utf-8"), object_pairs_hook=_once)
        kind = data["kind"]
        if data["schema"] != SCHEMA or set(data) != _KEYS[kind]:
            raise ValueError("unexpected schema or keys")
        server, runs = "", None
        if kind == RESTORE:
            server = _matches(_SERVER, data["server"])
            runs = data["runs"]
            if not isinstance(runs, dict) or not runs:
                raise ValueError("no runs")
            for code, run in runs.items():
                if not isinstance(run, str) or not run or Path(run).name != run:
                    raise ValueError(f"the run of {code!r} is not a run name")
        product, environment = data["product"], data["environment"]
        if not isinstance(product, str) or not isinstance(environment, str):
            raise ValueError("product and environment are text")
        order = BackupOrder(
            _matches(_ORDER_ID, data["order_id"]),
            kind,
            product,
            environment,
            _moment(data["not_before"]),
            _moment(data["not_after"]),
            server,
            runs,
        )
    except (ValueError, KeyError, TypeError):
        raise _refuse("the signed file is not a backup order of this version") from None
    if order.not_after <= order.not_before:
        raise _refuse("it ends before it begins")
    if order.kind == RESTORE and order.not_after - order.not_before > _DAY:
        raise _refuse("a restore order lasts at most one day")
    return order


def load_order(
    path: str,
    *,
    kind: str,
    product: str,
    environment: str,
    scheduled_backup: bool = False,
    clock: Any = time.time,
) -> BackupOrder:
    """The verified order, or a refusal. Reads the order, its signature and the
    two trust files (for a restore, also whether it is spent); writes nothing."""
    if not path:
        raise PreconditionFailed(_WANTED)
    document = _bytes(Path(path), _MAX_ORDER, "the order file")
    _verify(document, _bytes(Path(f"{path}.sig"), _MAX_SIGNATURE, "its signature"))
    order = _parse(document)
    if order.kind != kind:
        raise _refuse(f"it is a {order.kind} order; this command needs a {kind} one")
    if (order.product, order.environment) != (product, environment):
        raise _refuse(
            f"it is for {order.product}/{order.environment}, not "
            f"{product}/{environment}"
        )
    now = clock()
    when = f"the order runs {order.window}; this server's time is {_shown(now)}"
    if now < order.not_before:
        raise _refuse(f"it has not begun: {when}")
    if now > order.not_after:
        # The one place that decides what an ended standing order still does:
        # the scheduled backup goes on and removes nothing (owner, 2026-12-26).
        if not (scheduled_backup and kind == STANDING):
            raise _refuse(f"it has run out: {when}")
        order = replace(order, run_out=True)
    if order.kind == RESTORE:
        _refuse_spent(order)
    return order


def _refuse_spent(order: BackupOrder) -> None:
    if os.path.lexists(SPENT_DIR / order.order_id):
        raise _refuse(f"order {order.order_id} is spent: a restore has used it")
    if os.path.lexists(_doubt(order)):
        raise _refuse(
            f"order {order.order_id} is in doubt: a restore under it ended without "
            "saying whether all the data went in; sign a new order"
        )


def _doubt(order: BackupOrder) -> Path:
    return SPENT_DIR / f"{order.order_id}.doubt"


def _record(path: Path) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        os.write(fd, f"{_shown(time.time())}\n".encode())
        os.fsync(fd)
    finally:
        os.close(fd)


def _held(order: BackupOrder) -> Path:
    return SPENT_DIR / f".{order.order_id}.held"


def mark_in_doubt(order: BackupOrder) -> None:
    """Before the last data goes in, so that a record that cannot be written
    afterwards never leaves a used order looking unused."""
    try:
        os.replace(_held(order), _doubt(order))
        folder = os.open(SPENT_DIR, os.O_RDONLY)
        try:
            os.fsync(folder)
        finally:
            os.close(folder)
    except OSError:
        raise _refuse(
            f"the record of spent orders in {SPENT_DIR} cannot be written"
        ) from None


def clear_doubt(order: BackupOrder) -> None:
    """The last data did not all go in, or the order is marked spent. A record
    that cannot be removed stays, and the order is then not used again."""
    with suppress(OSError):
        _doubt(order).unlink()


@contextmanager
def claim_order(order: BackupOrder) -> Iterator[None]:
    """Hold a restore order for one restore at a time, having shown that it can
    be marked spent. A restore that is killed leaves it unspent."""
    lock = SPENT_DIR / f".{order.order_id}.lock"
    try:
        SPENT_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
        _trusted(SPENT_DIR, folder=True)
        fd = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    except OSError:
        raise _refuse(
            f"the record of spent orders in {SPENT_DIR} cannot be written; a "
            "restore runs as root"
        ) from None
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise _refuse(f"order {order.order_id} is in use") from None
        _refuse_spent(order)
        # The doubt record's room, taken before anything is changed: at the
        # last load it only gets its name, also on a disk that has filled.
        try:
            try:
                _record(_held(order))
            except OSError:
                raise _refuse(
                    f"the record of spent orders in {SPENT_DIR} cannot be written"
                ) from None
            yield
        finally:
            with suppress(OSError):
                _held(order).unlink()
    finally:
        os.close(fd)


def mark_spent(order: BackupOrder) -> None:
    try:
        _record(SPENT_DIR / order.order_id)
    except OSError as error:
        raise StepFailed(
            "restore",
            f"all the data is in, but order {order.order_id} could not be marked "
            f"spent ({error.strerror}); it stays in doubt and no further restore "
            "runs under it. Passwords and the check of stored secrets were not done",
        ) from None
    clear_doubt(order)
