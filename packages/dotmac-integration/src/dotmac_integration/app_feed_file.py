"""The files of a record another application publishes, fetched and handed to
the module that keeps them.

The list names each file (id, name, size, checksum). The receiving module calls
``queue_files`` in the save that applies the record; one durable task per file
asks the other application for it, with no save open, and hands the bytes to the
module's ``FileTaker``. The bytes are kept in no record and no log here. A file
with another checksum than the list named is not taken. A final refusal, and a
file that never arrives, are written on the record in words.

Not imported by the package itself: it needs ``dotmac-durable-timers``.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import logging
from collections.abc import Mapping
from typing import Any, Final
from uuid import UUID

from dotmac_durable_timers import enqueue_task
from dotmac_kernel.contributions import active_contributions
from dotmac_kernel.jobs import RunFailed
from dotmac_kernel.resource_api import MAX_SENT_FILE_BYTES

from dotmac_integration.app_feed import (
    FILE_COMMAND_SCHEMA,
    FILE_FETCH,
    FILE_OBSERVATION_SCHEMA,
)
from dotmac_integration.flows import (
    FILE_TAKERS_POINT,
    FileNotAccepted,
    FileNotHere,
    FileTaker,
    OfferedFile,
)
from dotmac_integration.media import ask
from dotmac_integration.spi import QueryStatus
from dotmac_integration.task_args import FileArgs

TASK: Final = "integration:feed_file"
#: What is written on the record, by why no file came.
WORDS: Final = {
    "too_large": "A file was too large: ask for it there",
    "gone": "A file is no longer there: ask for it there",
    "gave_up": "A file did not arrive: ask for it there",
}
_LOG = logging.getLogger(__name__)


class FileRefused(RuntimeError):
    """No bytes: ``gone`` and ``too_large`` are final, ``unavailable`` is not."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def fetch_file(sessions: Any, *, tenant_id: UUID, file: OfferedFile) -> bytes:
    """The bytes of one named file, checked against the size and checksum the
    list named. For a task, with no transaction open."""
    if file.size > MAX_SENT_FILE_BYTES:
        raise FileRefused("too_large")
    result = ask(
        sessions,
        tenant_id=tenant_id,
        installation_id=file.connection_id,
        capability_id=FILE_FETCH,
        payload={
            "resource": file.resource,
            "record": file.record_id,
            "file": file.file_id,
            "max_bytes": max(file.size, 1),
        },
    )
    if result is None or result.status is not QueryStatus.SUCCEEDED:
        raise FileRefused("unavailable")
    seen = result.observation or {}
    if refused := seen.get("refused"):
        raise FileRefused(str(refused))
    try:
        content = base64.b64decode(str(seen["content_base64"]), validate=True)
    except (KeyError, binascii.Error, ValueError):
        raise FileRefused("unavailable") from None
    if len(content) != file.size or hashlib.sha256(content).hexdigest() != file.sha256:
        raise FileRefused("unavailable")
    return content


def queue_files(
    db: Any,
    *,
    tenant_id: UUID,
    taker: str,
    connection_id: UUID,
    resource: str,
    record_id: str,
    record: Mapping[str, Any],
) -> int:
    """One task for each file the record names and the taker hasn't settled.
    Call it in the save that applies the record. A list of files that can't be
    read refuses the record."""
    named = record.get("files") or ()
    found = _taker(taker)
    queued = 0
    for one in named:
        try:
            args = FileArgs(
                taker=taker,
                connection_id=connection_id,
                resource=resource,
                record_id=record_id,
                file_id=one["id"],
                name=one["name"],
                size=one["size"],
                sha256=one["sha256"],
            )
        except (KeyError, TypeError) as exc:
            raise ValueError("the record's list of files can't be read") from exc
        if found.settled(db, tenant_id, _offered(args)):
            continue
        enqueue_task(
            db,
            tenant_id=tenant_id,
            task=TASK,
            args=args,
            dedupe_key=_queued_key(args),
        )
        queued += 1
    return queued


def _queued_key(args: FileArgs) -> str:
    """One queued run for one content of one file: everything the task is told,
    so another name or checksum while the first waits is its own run and not a
    refusal of the record. Hashed: a key holds 200 characters."""
    said = hashlib.sha256(args.model_dump_json().encode()).hexdigest()
    return f"intg.file:{args.connection_id}:{said}"


def _taker(code: str) -> FileTaker:
    for entry in active_contributions(FILE_TAKERS_POINT):
        # the point's entries are the takers themselves
        if isinstance(entry, FileTaker) and entry.code == code:
            return entry
    raise LookupError("no module here takes these files")


def _offered(args: FileArgs) -> OfferedFile:
    return OfferedFile(
        connection_id=args.connection_id,
        resource=args.resource,
        record_id=args.record_id,
        file_id=args.file_id,
        name=args.name,
        size=args.size,
        sha256=args.sha256,
    )


def _say(
    sessions: Any, tenant_id: UUID, taker: FileTaker, file: Any, words: str
) -> None:
    with sessions.transaction() as db:
        if not taker.settled(db, tenant_id, file):
            taker.refused(db, tenant_id, file, words)


def feed_file(sessions: Any, args: FileArgs, context: Any) -> dict[str, object]:
    """Fetch one file and hand it to its module, once."""
    tenant_id = context.tenant_id
    taker, file = _taker(args.taker), _offered(args)
    with sessions.transaction() as db:
        if taker.settled(db, tenant_id, file):
            return {"outcome": "already"}
    try:
        content = fetch_file(sessions, tenant_id=tenant_id, file=file)
    except FileRefused as exc:
        if exc.code not in WORDS:
            raise FileNotHere(exc.code) from None
        _say(sessions, tenant_id, taker, file, WORDS[exc.code])
        return {"outcome": exc.code}
    try:
        taker.keep(sessions, tenant_id, file, content)
    except FileNotAccepted as exc:
        _say(sessions, tenant_id, taker, file, exc.words)
        return {"outcome": "refused"}
    return {"outcome": "kept"}


def feed_file_gave_up(
    sessions: Any, args: RunFailed, context: Any
) -> dict[str, object]:
    """A file that never arrived is said on its record, not passed over."""
    wanted = FileArgs.model_validate(args.args)
    _LOG.warning("a file of another application never arrived: %s", args.error_type)
    _say(
        sessions,
        context.tenant_id,
        _taker(wanted.taker),
        _offered(wanted),
        WORDS["gave_up"],
    )
    return {"outcome": "gave_up"}


__all__ = [
    "FILE_COMMAND_SCHEMA",
    "FILE_FETCH",
    "FILE_OBSERVATION_SCHEMA",
    "TASK",
    "WORDS",
    "FileRefused",
    "feed_file",
    "feed_file_gave_up",
    "fetch_file",
    "queue_files",
]
