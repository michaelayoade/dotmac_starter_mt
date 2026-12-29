"""Are the stored files still there? The daily check, and the same check for
one file.

One full read per file proves it is there, its size and its sha256, and keeps
nothing. There are three answers, never mixed: good; not found or damaged; the
storage doesn't answer, which marks nothing.

Before the first bad answer of a storage counts, up to a few other files that
were good at their last check are read there. None good: it is the storage,
not the files (a wrong or empty volume), and nothing is marked until a person
says on the health page that the storage is right. Where no file there was ever
checked, bad answers wait for one good one.

Organisation files only. The log gets file ids and error classes, never a name
or content.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.jobs import JobOutcome, JobSpec
from dotmac_kernel.settings_models import SettingValueType
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_files.cleanup import StorageNotInstalled, installed_provider
from dotmac_files.contracts import (
    FileState,
    Found,
    InvalidFileState,
    StaleObjectRef,
    StoredFileNotFound,
    StoredObjectRef,
)
from dotmac_files.models import TenantStorageCheck, TenantStoredFile
from dotmac_files.physical import examine_object
from dotmac_files.providers import StorageError
from dotmac_files.service import reconciliation_target, record_check
from dotmac_files.uses import SETTINGS_DOMAIN

logger = logging.getLogger(__name__)

#: Trouble of a whole storage, kept for the health page.
UNANSWERED: Final = "unanswered"
NONE_THERE: Final = "none_there"
#: Where no file was ever checked: this many bad answers and no good one.
_UNPROVEN_LIMIT: Final = 10

BAD_STATES: Final = (FileState.MISSING, FileState.DAMAGED)
CHECKED_STATES: Final = (FileState.AVAILABLE, *BAD_STATES)


def _number(
    key: str, default: int, label: str, description: str, low: int, high: int
) -> SettingSpec[Any]:
    return SettingSpec(
        domain=SETTINGS_DOMAIN,
        key=key,
        value_type=SettingValueType("integer"),
        default=default,
        min_value=low,
        max_value=high,
        label=label,
        description=description,
    )


CHECK_ON: Final[SettingSpec[Any]] = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key="check_stored_files",
    value_type=SettingValueType("boolean"),
    default=True,
    label="Check stored files",
    description="Read the stored files in turn and say which are gone or changed.",
)
CHECK_FILES: Final = _number(
    "check_files_a_day", 500, "Files checked a day", "At most.", 5, 100_000
)
CHECK_MEGABYTES: Final = _number(
    "check_megabytes_a_day",
    2000,
    "Megabytes read a day",
    "At most; one file is always read.",
    1,
    10_000_000,
)
CHECK_STOP_AFTER: Final = _number(
    "check_stop_after",
    5,
    "Failures in a row before stopping",
    "A storage that doesn't answer this often is left for the next day.",
    1,
    100,
)
CHECK_ROUND_DAYS: Final = _number(
    "check_round_days",
    90,
    "Days a full round may take",
    "The health page warns when a file was not checked for longer.",
    1,
    3650,
)
CHECK_CONTROL_FILES: Final = _number(
    "check_control_files",
    3,
    "Control files",
    "Files known to be there, read before another is marked.",
    1,
    20,
)
CHECK_SETTINGS: Final = (
    CHECK_ON,
    CHECK_FILES,
    CHECK_MEGABYTES,
    CHECK_STOP_AFTER,
    CHECK_ROUND_DAYS,
    CHECK_CONTROL_FILES,
)
register_specs(list(CHECK_SETTINGS))


@dataclass
class _Storage:
    code: str
    #: A person said it is right.
    confirmed: bool = False
    #: A control file was good in this round.
    right: bool = False
    #: The person's word ends: a file known to be there was good again.
    end_confirm: bool = False
    stopped: str = ""
    streak: int = 0
    unanswered: int = 0
    answered: int = 0
    #: A file there was read and found good in this round.
    good: bool = False
    #: Bad answers waiting for one good one.
    waiting: list[tuple[StoredObjectRef, Found]] = field(default_factory=list)


class _OneSession:
    """A request's session, where a job has sessions of its own."""

    def __init__(self, db: Session) -> None:
        self._db = db

    @contextmanager
    def transaction(self) -> Iterator[Session]:
        yield self._db


class Round:
    """One round of checking. ``look`` at files one by one, then ``finish``."""

    def __init__(self, sessions: Any, scope: TenantScope) -> None:
        self._sessions = sessions
        self._scope = scope
        self._storages: dict[str, _Storage] = {}
        with sessions.transaction() as db:
            self._control_files = resolve(
                db, CHECK_CONTROL_FILES, tenant_id=scope.tenant_id
            )
            self._stop_after = resolve(db, CHECK_STOP_AFTER, tenant_id=scope.tenant_id)

    @classmethod
    def within(cls, db: Session, scope: TenantScope) -> Round:
        return cls(_OneSession(db), scope)

    def look(self, file_id: UUID) -> str:
        outcome = self._look(file_id)
        if outcome in (UNANSWERED, NONE_THERE, "waiting"):
            # tried all the same, or one silent storage would fill every day
            self._tried(file_id)
        return outcome

    def _look(self, file_id: UUID) -> str:
        """``good``, ``missing`` or ``damaged`` as recorded; else why nothing
        was: ``skipped``, ``unanswered`` or ``none_there``; ``waiting`` for a
        bad answer that needs a good one first."""
        try:
            with self._sessions.transaction() as db:
                target = reconciliation_target(db, scope=self._scope, file_id=file_id)
        except (StoredFileNotFound, InvalidFileState):
            return "skipped"
        storage = self._storage(target.provider_code)
        if storage.stopped:
            return storage.stopped
        try:
            found = self._read(target)
        except StorageNotInstalled:
            storage.stopped = UNANSWERED
            return UNANSWERED
        except StorageError as exc:
            logger.error(
                "file check unanswered file=%s error=%s", file_id, type(exc).__name__
            )
            storage.unanswered += 1
            storage.streak += 1
            if storage.streak >= self._stop_after:
                storage.stopped = UNANSWERED
            return UNANSWERED
        storage.streak = 0
        storage.answered += 1
        if found is Found.GOOD:
            storage.good = True
            self._record(target, found)
            waiting, storage.waiting = storage.waiting, []
            if waiting:
                storage.right = True
            for held, verdict in waiting:
                self._record(held, verdict)
            return found
        marked_so = target.state == (
            FileState.MISSING if found is Found.MISSING else FileState.DAMAGED
        )
        if not (marked_so or storage.right or storage.confirmed):
            try:
                control = self._control(storage.code, file_id)
            except (StorageError, StorageNotInstalled):
                storage.stopped = UNANSWERED
                return UNANSWERED
            if control is False:
                storage.stopped = NONE_THERE
                return NONE_THERE
            if control is None:
                storage.waiting.append((target, found))
                if len(storage.waiting) >= _UNPROVEN_LIMIT:
                    storage.stopped = NONE_THERE
                    storage.waiting = []
                    return NONE_THERE
                return "waiting"
            storage.right = True
        self._record(target, found)
        return found

    def finish(self) -> dict[str, str]:
        """Say for the health page what each storage looked at showed; answers
        the trouble by storage code."""
        now = datetime.now(UTC)
        troubles: dict[str, str] = {}
        for storage in self._storages.values():
            trouble = storage.stopped
            if not trouble and storage.waiting:
                trouble = NONE_THERE  # nothing there was good
            if not trouble and storage.unanswered and not storage.answered:
                trouble = UNANSWERED
            if trouble:
                troubles[storage.code] = trouble
            elif not (storage.good or storage.right or storage.confirmed):
                continue  # nothing proved: what was said of it stays
            with self._sessions.transaction() as db:
                row = _check_row(db, self._scope, storage.code, lock=True)
                if row is None:
                    row = TenantStorageCheck(
                        id=uuid4(),
                        tenant_id=self._scope.tenant_id,
                        provider_code=storage.code,
                        trouble="",
                    )
                    db.add(row)
                if row.trouble != trouble:
                    row.trouble = trouble
                    row.trouble_since = now if trouble else None
                if storage.end_confirm:
                    row.confirmed_at = None
                row.updated_at = now
                db.flush()
        return troubles

    def _storage(self, code: str) -> _Storage:
        if (found := self._storages.get(code)) is not None:
            return found
        with self._sessions.transaction() as db:
            row = _check_row(db, self._scope, code)
            confirmed = row is not None and row.confirmed_at is not None
        storage = self._storages[code] = _Storage(code, confirmed=confirmed)
        if confirmed:
            # the person's word holds only until a known file is good again
            try:
                if self._control(code, None):
                    storage.right = storage.end_confirm = True
                    storage.confirmed = False
            except (StorageError, StorageNotInstalled):
                storage.stopped = UNANSWERED
        return storage

    def _control(self, code: str, but: UUID | None) -> bool | None:
        """Whether a file known to be there is there; ``None``: none is known.
        The longest kept first: a file added to a wrong volume doesn't vouch
        for it."""
        stored = TenantStoredFile
        query = select(stored.id).where(
            stored.tenant_id == self._scope.tenant_id,
            stored.provider_code == code,
            stored.state == FileState.AVAILABLE,
            stored.checked_at.is_not(None),
            stored.deleted_at.is_(None),
        )
        if but is not None:
            query = query.where(stored.id != but)
        with self._sessions.transaction() as db:
            targets = [
                reconciliation_target(db, scope=self._scope, file_id=one)
                for one in db.scalars(
                    query.order_by(stored.created_at, stored.id).limit(
                        self._control_files
                    )
                )
            ]
        if not targets:
            return None
        return any(self._read(one) is Found.GOOD for one in targets)

    def _read(self, target: StoredObjectRef) -> Found:
        return examine_object(
            installed_provider(target.provider_code),
            scope=self._scope,
            target=target,
        )

    def _record(self, target: StoredObjectRef, found: Found) -> None:
        try:
            with self._sessions.transaction() as db:
                record_check(db, target=target, found=found, now=datetime.now(UTC))
        except (StoredFileNotFound, StaleObjectRef):
            pass  # removed while it was being read

    def _tried(self, file_id: UUID) -> None:
        with self._sessions.transaction() as db:
            row = db.scalar(
                select(TenantStoredFile).where(
                    TenantStoredFile.tenant_id == self._scope.tenant_id,
                    TenantStoredFile.id == file_id,
                )
            )
            if row is not None:
                row.tried_at = datetime.now(UTC)
                db.flush()


def _check_row(
    db: Session, scope: TenantScope, code: str, *, lock: bool = False
) -> TenantStorageCheck | None:
    query = select(TenantStorageCheck).where(
        TenantStorageCheck.tenant_id == scope.tenant_id,
        TenantStorageCheck.provider_code == code,
    )
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return db.scalar(query)


def storage_is_right(db: Session, scope: TenantScope, code: str) -> bool:
    """A person's word that a storage with none of the known files is the right
    one; False when nothing waits for it."""
    row = _check_row(db, scope, code, lock=True)
    if row is None or row.trouble != NONE_THERE or row.confirmed_at is not None:
        return False
    row.confirmed_at = datetime.now(UTC)
    db.flush()
    return True


def _queue(db: Session, scope: TenantScope, files: int) -> list[tuple[UUID, int, bool]]:
    """The day's files: at most a fifth of them already known missing or
    damaged, the rest the longest not tried."""
    stored = TenantStoredFile
    known_bad = stored.state.in_(BAD_STATES) & stored.lost_at.is_(None)
    base = select(stored.id, stored.size_bytes).where(
        stored.tenant_id == scope.tenant_id,
        stored.state.in_(CHECKED_STATES),
        stored.deleted_at.is_(None),
    )
    order = (stored.tried_at.asc().nulls_first(), stored.created_at, stored.id)
    first = db.execute(base.where(known_bad).order_by(*order).limit(files // 5)).all()
    rest = db.execute(
        base.where(~known_bad).order_by(*order).limit(files - len(first))
    ).all()
    return [
        *((row.id, row.size_bytes, True) for row in first),
        *((row.id, row.size_bytes, False) for row in rest),
    ]


def _spend(
    queue: list[tuple[UUID, int, bool]], most: int, look: Callable[[UUID], str]
) -> dict[str, int]:
    """Look at the day's files within its bytes. A file not found was not read
    and costs none. Those already known bad get a fifth of the bytes; of them,
    and of the others, one is read however large it is."""
    counters = dict.fromkeys(("good", "missing", "damaged", "not_answered"), 0)
    spent = {True: 0, False: 0}
    others = 0
    for file_id, size, bad in queue:
        if bad and spent[True] and spent[True] + size > most // 5:
            continue
        if not bad and others and spent[True] + spent[False] + size > most:
            break
        outcome = look(file_id)
        if outcome == UNANSWERED:
            counters["not_answered"] += 1
        if outcome not in (Found.GOOD, Found.MISSING, Found.DAMAGED):
            continue
        counters[outcome] += 1
        if outcome != Found.MISSING:
            spent[bad] += size
            others += not bad
    return counters


def _pass_empty(sessions: Any, scope: TenantScope) -> None:
    """A storage with no live file left is never looked at by a round, and has
    nothing that could be wrong: its trouble goes, and a person's word about
    it. One that has a file and looks wrong is not touched here."""
    stored, checked = TenantStoredFile, TenantStorageCheck
    live = (
        select(stored.id)
        .where(
            stored.tenant_id == scope.tenant_id,
            stored.provider_code == checked.provider_code,
            stored.state.in_(CHECKED_STATES),
            stored.deleted_at.is_(None),
        )
        .exists()
    )
    with sessions.transaction() as db:
        for row in db.scalars(
            select(checked)
            .where(checked.tenant_id == scope.tenant_id, ~live)
            .with_for_update()
        ):
            row.trouble = ""
            row.trouble_since = row.confirmed_at = None
            row.updated_at = datetime.now(UTC)
        db.flush()


def run_files_check(sessions: Any, scope: object, context: Any) -> JobOutcome:
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    own = TenantScope(tenant_id)
    with sessions.transaction() as db:
        if not resolve(db, CHECK_ON, tenant_id=tenant_id):
            return JobOutcome(detail="switched off", counters={})
        most = resolve(db, CHECK_MEGABYTES, tenant_id=tenant_id) * 1_000_000
        queue = _queue(db, own, resolve(db, CHECK_FILES, tenant_id=tenant_id))
    round_ = Round(sessions, own)
    counters = _spend(queue, most, round_.look)
    troubles = round_.finish()
    _pass_empty(sessions, own)
    return JobOutcome(
        detail=(
            f"good {counters['good']}, missing {counters['missing']}, "
            f"damaged {counters['damaged']}, not answered {counters['not_answered']}; "
            f"{len(troubles)} storages in trouble"
        ),
        counters=counters,
    )


CHECK_JOBS: Final[tuple[JobSpec, ...]] = (
    JobSpec(
        code="files.check_kept",
        handler="dotmac_files.kept:run_files_check",
        plane="tenant",
        mode="own_session",
        interval_seconds=24 * 3600,
        hard_limit_seconds=3600,
        description="Read stored files in turn and say which are gone or changed.",
    ),
)

__all__ = [
    "CHECK_JOBS",
    "CHECK_SETTINGS",
    "Round",
    "run_files_check",
    "storage_is_right",
]
