"""One undo of one applied import: pressed on the page, carried out by the
run's own worker, in one transaction, with what became of each row kept."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from uuid import UUID

from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.exceptions import DomainError
from dotmac_kernel.file_origin import loading_a_file
from dotmac_kernel.list_action import ActionError, ActionForbidden, ActionNotFound
from dotmac_kernel.lists import ActionRefused, FieldErrors, RecordChanged
from dotmac_kernel.setting_scopes import SettingScope
from dotmac_kernel.settings_resolver import resolve_strict
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_imports.access import ImportCaller, require_run
from dotmac_imports.contracts import ImportRunNotFound, ImportsError, RowStatus
from dotmac_imports.kinds import ImportKind, KindContext
from dotmac_imports.models import ImportRun, ImportRunRow
from dotmac_imports.reading import kind_of
from dotmac_imports.settings import UNDO_DAYS
from dotmac_imports.take_back import Judged

_ENDED = ("completed", "completed_with_errors", "failed", "cancelled")
UNDONE = "imports.run.undone"
TAKEN = "imports.record.taken_back"


class UndoRefused(ImportsError):
    """Said on the run's page."""


@dataclass(frozen=True, slots=True)
class UndoPreview:
    how: str
    instead: str
    records: tuple[Judged, ...]
    #: The last moment it can be pressed; None: no limit.
    until: datetime | None = None

    @property
    def takes(self) -> int:
        return sum(1 for one in self.records if not one.why)

    @property
    def refused(self) -> tuple[Judged, ...]:
        return tuple(one for one in self.records if one.why)


def refusal_of(
    *,
    dry_run: bool,
    status: str,
    ok_rows: int,
    undone: bool,
    offered: bool,
    asked: bool = False,
    late: bool = False,
) -> str:
    """Why a run is not undone at all; empty when it may be."""
    if not offered:
        return "This kind of import has no undo."
    if dry_run or status not in _ENDED or not ok_rows:
        return "Nothing of this run was saved."
    if undone:
        return "This import was already undone."
    if asked:
        return "This import is being taken back."
    if late:
        return "The time to take this import back has passed."
    return ""


def last_moment(db: Session, run: ImportRun) -> datetime | None:
    """Until when this run can be taken back, by the company's setting."""
    days = resolve_strict(db, UNDO_DAYS, scope=SettingScope.tenant(run.tenant_id))
    if not days:
        return None
    ended = run.completed_at or run.created_at
    if ended.tzinfo is None:
        ended = ended.replace(tzinfo=UTC)
    return ended + timedelta(days=days)


def _found(
    db: Session, caller: ImportCaller, run_id: UUID, *, lock: bool
) -> tuple[ImportRun, ImportKind]:
    query = select(ImportRun).where(
        ImportRun.tenant_id == caller.tenant_id, ImportRun.id == run_id
    )
    run = db.scalar(query.with_for_update() if lock else query)
    if run is None:
        raise ImportRunNotFound(f"no import run {run_id}")
    kind = kind_of(db, caller, run)
    # the rights to import this kind now, and to open this run
    require_run(db, caller, run, kind)
    return run, kind


def _run(
    db: Session, caller: ImportCaller, run_id: UUID, *, lock: bool
) -> tuple[ImportRun, ImportKind, datetime | None]:
    """The run that may be taken back now, and until when."""
    run, kind = _found(db, caller, run_id, lock=lock)
    until = last_moment(db, run)
    why = refusal_of(
        dry_run=run.dry_run,
        status=run.status,
        ok_rows=run.ok_rows,
        # closed only when nothing was left: the rest may be pressed again
        undone=run.undone_at is not None and not run.left_in_place,
        offered=kind.take_back is not None,
        asked=run.undo_asked_at is not None,
        late=until is not None and datetime.now(UTC) > until,
    )
    if why:
        raise UndoRefused(why)
    return run, kind, until


def _context(caller: ImportCaller, db: Session, run: ImportRun) -> KindContext:
    """The person who undoes, not the one who imported."""
    return KindContext(
        db=db,
        tenant_id=run.tenant_id,
        actor_id=caller.person_id,
        run_id=run.id,
        destination=run.destination,
        sheet=run.sheet,
        choices=dict(run.choices or {}),
    )


def _made(row: ImportRunRow) -> list[str]:
    """The records a row's writer says it made."""
    return [str(one) for one in (row.result or {}).get("ids", ())]  # type: ignore[attr-defined]


def _judged(
    context: KindContext, run: ImportRun, kind: ImportKind, lock: bool = False
) -> tuple[list[Judged], list[ImportRunRow]]:
    """Every record of the run judged, those of one save together."""
    assert kind.take_back is not None
    rows = list(
        context.db.scalars(
            select(ImportRunRow)
            .where(
                ImportRunRow.tenant_id == run.tenant_id,
                ImportRunRow.run_id == run.id,
                ImportRunRow.status == RowStatus.OK,
            )
            .order_by(ImportRunRow.row_number)
        )
    )
    context = replace(
        context,
        gone=frozenset(
            UUID(one) for row in rows if row.taken_back for one in _made(row)
        ),
    )
    # what an earlier press took back is not judged again
    rows = [row for row in rows if not row.taken_back]
    if lock and kind.take_back.hold is not None:
        ids = dict.fromkeys(UUID(one) for row in rows for one in _made(row))
        kind.take_back.hold(context, list(ids))
    saves: dict[datetime, dict[str, dict[object, None]]] = {}
    for row in rows:
        joined = saves.setdefault(row.created_at, {})
        for name, value in (row.result or {}).items():
            values = value if isinstance(value, list) else [value]
            joined.setdefault(name, {}).update(dict.fromkeys(values))
    found: dict[UUID, Judged] = {}
    for since, joined in saves.items():
        result = {name: list(values) for name, values in joined.items()}
        for one in kind.take_back.judge(context, result, since):
            found.setdefault(one.record_id, one)
    return list(found.values()), rows


def preview(db: Session, caller: ImportCaller, *, run_id: UUID) -> UndoPreview:
    """What the undo would do. Nothing is written."""
    run, kind, until = _run(db, caller, run_id, lock=False)
    assert kind.take_back is not None
    judged, _ = _judged(_context(caller, db, run), run, kind)
    return UndoPreview(kind.take_back.how, kind.take_back.instead, tuple(judged), until)


def ask_undo(
    db: Session,
    caller: ImportCaller,
    *,
    run_id: UUID,
    expected: int,
    start: Callable[[], UUID | None],
    reason: str,
    rest: bool = False,
) -> None:
    """Pressed. ``expected`` is the number the person was shown: if it differs
    now, nothing is done. Where something stays, ``rest`` says the others are
    taken back all the same. What stays is noted on its rows, so that the worker
    takes no record the person was not shown; ``start`` queues the run's work.
    The caller commits."""
    reason = reason.strip()
    if not reason:
        raise UndoRefused("Say why.")
    run, kind, _ = _run(db, caller, run_id, lock=True)
    judged, rows = _judged(_context(caller, db, run), run, kind)
    if sum(1 for one in judged if not one.why) != expected:
        raise UndoRefused("The records changed since you looked. Look again.")
    stays = {str(one.record_id): one.why for one in judged if one.why}
    if stays and not rest:
        raise UndoRefused(
            "Some can't be taken back. Tick that the rest may be taken back."
        )
    versions = {str(one.record_id): one.version for one in judged if one.version}
    for row in rows:
        row.seen = {one: versions[one] for one in _made(row) if one in versions}
        why = next((stays[one] for one in _made(row) if one in stays), None)
        row.left_why = None if why is None else why[:500]
    run.undo_asked_at = datetime.now(UTC)
    run.undo_asked_by = str(caller.person_id)
    run.undo_reason = reason[:500]
    run.undo_said = None
    work_id = start()
    if work_id is not None:
        run.work_id = work_id
    db.flush()


def undo_waiting(db: Session, tenant_id: UUID, run_id: UUID) -> UUID | None:
    """Who asked for a take-back that is not yet carried out."""
    said = db.scalar(
        select(ImportRun.undo_asked_by).where(
            ImportRun.tenant_id == tenant_id,
            ImportRun.id == run_id,
            ImportRun.undo_asked_at.is_not(None),
        )
    )
    return None if said is None else UUID(said)


def drop_undo(
    db: Session,
    tenant_id: UUID,
    run_id: UUID,
    *,
    why: str,
    work_id: UUID | None = None,
) -> None:
    """A take-back that was given up: nothing of it was saved, so it may be
    pressed again, and the run says ``why``. ``work_id``: only if that work is
    still the run's."""
    run = db.scalar(
        select(ImportRun)
        .where(ImportRun.tenant_id == tenant_id, ImportRun.id == run_id)
        .with_for_update()
    )
    if run is None or run.undo_asked_at is None:
        return
    if work_id is not None and run.work_id != work_id:
        return
    run.undo_asked_at = None
    run.undo_said = f"Nothing was taken back. {why}"[:500]
    db.flush()


def _take_one(
    kind: ImportKind, context: KindContext, one: Judged, reason: str
) -> Judged:
    assert kind.take_back is not None
    step = context.db.begin_nested()
    try:
        kind.take_back.back(
            context, one, f"undo:{context.run_id}:{one.record_id}", reason
        )
    except FieldErrors:
        why = "Its own rules refuse."
    except (ActionForbidden, ActionNotFound):
        why = "You may not do this to it."
    except (ActionRefused, DomainError) as refusal:
        word = getattr(refusal, "word", None)
        why = str(word.default if word else refusal)
    except (ActionError, RecordChanged):
        why = "It could not be changed now."
    else:
        step.commit()
        return one
    step.rollback()
    return replace(one, why=why)


def carry_out(db: Session, caller: ImportCaller, *, run_id: UUID) -> None:
    """The worker's part, once: take back what was shown and still can be. The
    person who pressed is asked their rights again. The caller commits."""
    run, kind = _found(db, caller, run_id, lock=True)
    if run.undo_asked_at is None:
        return
    if kind.take_back is None:
        raise UndoRefused("This kind of import has no undo.")
    context = _context(caller, db, run)
    judged, rows = _judged(context, run, kind, True)
    seen = {one: version for row in rows for one, version in (row.seen or {}).items()}
    said = {one: row.left_why for row in rows if row.left_why for one in _made(row)}
    done: list[Judged] = []
    # A record that came from a file starts nothing by itself, ended too.
    with loading_a_file():
        # in reverse, so that what was made under another goes first
        for one in reversed(judged):
            if (before := said.get(str(one.record_id))) is not None:
                one = replace(one, why=before)
            elif not one.why and one.version != seen.get(str(one.record_id), ""):
                one = replace(one, why="It changed since you looked.")
            elif not one.why:
                one = _take_one(kind, context, one, run.undo_reason or "")
            done.append(one)
        db.flush()
    stays = {str(one.record_id): one.why for one in done}
    for row in rows:
        if made := [one for one in _made(row) if one in stays]:
            why = next((stays[one] for one in made if stays[one]), "")
            row.taken_back = not why
            row.left_why = why[:500] or None
    taken = [one for one in done if not one.why]
    run.undo_asked_at = None
    run.undone_at = datetime.now(UTC)
    run.undone_by = str(caller.person_id)
    run.taken_back = (run.taken_back or 0) + len(taken)
    run.left_in_place = len(done) - len(taken)
    write_audit_event(
        db,
        tenant_id=run.tenant_id,
        actor_party_id=caller.person_id,
        actor_type="user",
        actor_id=str(caller.person_id),
        action=UNDONE,
        entity_type="import_run",
        entity_id=str(run.id),
        details={
            "taken_back": len(taken),
            "left": run.left_in_place,
            "reason": run.undo_reason,
        },
    )
    # each record's own history says that, and why
    for one in taken:
        write_audit_event(
            db,
            tenant_id=run.tenant_id,
            actor_party_id=caller.person_id,
            actor_type="user",
            actor_id=str(caller.person_id),
            action=TAKEN,
            entity_type=kind.take_back.entity_type,
            entity_id=str(one.record_id),
            details={"reason": run.undo_reason, "import_run": str(run.id)},
        )
    db.flush()


__all__ = [
    "TAKEN",
    "UNDONE",
    "UndoPreview",
    "UndoRefused",
    "ask_undo",
    "carry_out",
    "drop_undo",
    "last_moment",
    "preview",
    "refusal_of",
    "undo_waiting",
]
