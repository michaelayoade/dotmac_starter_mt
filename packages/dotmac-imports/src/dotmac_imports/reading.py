"""Everything a person is shown about runs. Nothing here changes a run.

No reading hands out the stored row: each returns a copy made for this reader,
with reasons as the kind shows them to this reader now. Who may see a run is the
rule of `access.require_run`; the list states the same rule in its query, so a
page is never short. The state word is one SQL expression, used to show a run,
to list it and to filter.
"""

from __future__ import annotations

import copy
from collections.abc import Callable, Collection
from dataclasses import fields
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.query import apply_pagination
from dotmac_kernel.setting_scopes import SettingScope
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy import (
    ColumnElement,
    Text,
    and_,
    case,
    cast,
    false,
    func,
    literal,
    or_,
    select,
    true,
)
from sqlalchemy.dialects.postgresql import JSONPATH
from sqlalchemy.orm import Session, aliased

from dotmac_imports.access import (
    SEE_ALL_PERMISSION,
    ImportCaller,
    held_and_audience,
    held_rights,
    require_run,
    starter_of,
)
from dotmac_imports.contracts import (
    WORK_GAVE_UP_CODES,
    EarlierImport,
    EarlierImports,
    ImportMode,
    ImportRefused,
    ImportRowOutcome,
    ImportRunNotFound,
    ImportRunView,
    RowPage,
    RowStatus,
    RunLine,
    RunPage,
    RunState,
    RunStatus,
    UnknownImportKind,
)
from dotmac_imports.definitions import for_tenant
from dotmac_imports.kinds import ImportKind, all_kinds, get_kind
from dotmac_imports.models import ImportPartition, ImportRun, ImportRunRow
from dotmac_imports.settings import NO_PROGRESS_MINUTES
from dotmac_imports.stored import read_again

DEFAULT_PAGE_SIZE: Final = 50
MAX_PAGE_SIZE: Final = 200
RIGHT_REMOVED_CODE: Final = "right_removed"
#: The person who started the run may no longer do it, or could not then.
_RIGHT_LOST_CODES: Final = (RIGHT_REMOVED_CODE, "person_refused", "right_missing")
_LIVE: Final = (RunStatus.PENDING, RunStatus.RUNNING)

Show = Callable[[str | None], str | None]


def find_run(db: Session, caller: ImportCaller, run_id: UUID) -> ImportRun:
    """The stored row, for the engine only."""
    run = db.execute(
        select(ImportRun).where(
            ImportRun.id == run_id, ImportRun.tenant_id == caller.tenant_id
        )
    ).scalar_one_or_none()
    if run is None:
        raise _not_found(run_id)
    return run


def kind_of(db: Session, caller: ImportCaller, run: ImportRun) -> ImportKind:
    """The run's kind. Where it is not installed, only a person who may open the
    run by ownership is told so; anyone else is told there is no such run."""
    try:
        found = get_kind(run.kind)
        return for_tenant(db, caller.tenant_id, found)
    except UnknownImportKind:
        if starter_of(run) == caller.person_id or _holds_see_all(db, caller):
            raise
        raise _not_found(run.id) from None


def _not_found(run_id: UUID) -> ImportRunNotFound:
    return ImportRunNotFound(f"no import run {run_id} in this tenant")


def _holds_see_all(db: Session, caller: ImportCaller) -> bool:
    try:
        return bool(held_rights(db, caller, (SEE_ALL_PERMISSION,)))
    except ImportRefused:
        return False


def _readable(
    db: Session, caller: ImportCaller, run_id: UUID
) -> tuple[ImportRun, ImportKind]:
    run = find_run(db, caller, run_id)
    kind = kind_of(db, caller, run)
    require_run(db, caller, run, kind, changing=False)
    return run, kind


def get_run(db: Session, caller: ImportCaller, *, run_id: UUID) -> ImportRunView:
    run, word = _read(db, caller.tenant_id, run_id)
    kind = kind_of(db, caller, run)
    require_run(db, caller, run, kind, changing=False)
    return _view(db, caller, run, word, kind)


def get_run_outcomes(
    db: Session, caller: ImportCaller, *, run_id: UUID
) -> tuple[ImportRowOutcome, ...]:
    """Every row verdict of one run, in row order."""
    run, kind = _readable(db, caller, run_id)
    show = _shower(db, caller, kind)
    rows = db.scalars(
        select(ImportRunRow).where(*_rows_of(run)).order_by(ImportRunRow.row_number)
    )
    return tuple(_outcome(row, show) for row in rows)


def get_run_rows(
    db: Session,
    caller: ImportCaller,
    *,
    run_id: UUID,
    outcome: RowStatus | None = None,
    limit: int = DEFAULT_PAGE_SIZE,
    offset: int = 0,
) -> RowPage:
    """One page of a run's row verdicts, in row order; all, or of one outcome."""
    _require_page(limit, offset)
    run, kind = _readable(db, caller, run_id)
    show = _shower(db, caller, kind)
    where = _rows_of(run)
    if outcome is not None:
        where.append(ImportRunRow.status == RowStatus(outcome))
    total = db.scalar(select(func.count()).select_from(ImportRunRow).where(*where))
    rows = db.scalars(
        apply_pagination(
            select(ImportRunRow).where(*where).order_by(ImportRunRow.row_number),
            limit=limit,
            offset=offset,
        )
    )
    return RowPage(
        tuple(_outcome(row, show) for row in rows), int(total or 0), limit, offset
    )


def earlier_imports(
    db: Session, caller: ImportCaller, *, run_id: UUID
) -> EarlierImports:
    """Finished imports of the same content, kind, destination and sheet: a
    warning for the person to read, never a refusal."""
    run, kind = _readable(db, caller, run_id)
    return earlier_of(db, caller, run, kind)


def earlier_of(
    db: Session, caller: ImportCaller, run: ImportRun, kind: ImportKind
) -> EarlierImports:
    """The warning for a run the caller was already checked for."""
    found = db.scalars(
        select(ImportRun)
        .where(
            ImportRun.tenant_id == run.tenant_id,
            ImportRun.id != run.id,
            ImportRun.dry_run.is_(False),
            ImportRun.kind == run.kind,
            ImportRun.destination == run.destination,
            ImportRun.sheet == run.sheet,
            or_(
                ImportRun.source_checksum_sha256 == run.source_checksum_sha256,
                ImportRun.original_checksum_sha256
                == (run.original_checksum_sha256 or "-"),
            ),
            or_(
                ImportRun.status.in_(
                    (RunStatus.COMPLETED, RunStatus.COMPLETED_WITH_ERRORS)
                ),
                # Cancelled or failed, after saving records.
                and_(
                    ImportRun.status.in_((RunStatus.CANCELLED, RunStatus.FAILED)),
                    ImportRun.ok_rows > 0,
                ),
            ),
        )
        .order_by(ImportRun.completed_at, ImportRun.id)
    ).all()
    open_to_reader = []
    for item in found:
        try:
            require_run(db, caller, item, kind, changing=False)
        except ImportRefused:
            continue
        open_to_reader.append(
            EarlierImport(
                run_id=item.id,
                status=RunStatus(item.status),
                completed_at=item.completed_at,
                ok_rows=item.ok_rows,
                skipped_rows=item.skipped_rows,
                failed_rows=item.failed_rows,
                file_name=item.file_name,
                started_by=item.created_by,
            )
        )
    return EarlierImports(bool(found), tuple(open_to_reader))


def list_runs(
    db: Session,
    caller: ImportCaller,
    *,
    states: Collection[RunState] = (),
    kind: str | None = None,
    created_from: datetime | None = None,
    created_before: datetime | None = None,
    limit: int = DEFAULT_PAGE_SIZE,
    offset: int = 0,
) -> RunPage:
    """One page of the runs this person may open, newest first: one line for a
    check and its import.

    `created_from` (included) and `created_before` (excluded) keep the lines
    whose check was made in that time; both carry a time zone. Pages go by
    number, so a run made while someone pages can move a line to the next page.
    """
    _require_page(limit, offset)
    for moment in (created_from, created_before):
        if moment is not None and moment.utcoffset() is None:
            raise ValueError("a time to filter by needs a time zone")
    kinds = [item for item in all_kinds() if kind in (None, item.code)]
    wanted = {SEE_ALL_PERMISSION} if kinds else set()
    for item in kinds:
        wanted.add(item.permission)
        wanted.update(item.also)
        wanted.update(
            spec.write_permission
            for spec in item.fields.fields
            if spec.write_permission
        )
    rights, audience = held_and_audience(db, caller, wanted)
    held = {
        item.code: item
        for item in kinds
        if all(right in rights for right in (item.permission, *item.also))
    }
    lacking = {
        code: [
            spec.name
            for spec in item.fields.fields
            if spec.write_permission and spec.write_permission not in rights
        ]
        for code, item in held.items()
    }
    see_all = SEE_ALL_PERMISSION in rights

    def may_open(run: Any) -> ColumnElement[bool]:
        by_kind = or_(
            false(),
            *(
                and_(
                    run.kind == code,
                    *(~_writes(run.column_mapping, name) for name in names),
                )
                for code, names in lacking.items()
            ),
        )
        own = true() if see_all else run.created_by == str(caller.person_id)
        return and_(by_kind, own, run.audience == audience)

    check, imported = aliased(ImportRun), aliased(ImportRun)
    on = and_(imported.tenant_id == check.tenant_id, imported.source_run_id == check.id)
    check_open = may_open(check)
    imported_open = and_(imported.id.is_not(None), may_open(imported))
    cutoff = _cutoff(db, caller.tenant_id)
    check_state = _state(check, cutoff, imported.id.is_not(None))
    imported_state = _state(imported, cutoff, false())
    state = case((imported_open, imported_state), else_=check_state)
    where = [
        check.tenant_id == caller.tenant_id,
        check.dry_run.is_(True),
        or_(check_open, imported_open),
    ]
    if states:
        where.append(state.in_([RunState(item).value for item in states]))
    if created_from is not None:
        where.append(check.created_at >= created_from)
    if created_before is not None:
        where.append(check.created_at < created_before)
    total = db.scalar(
        select(func.count()).select_from(check).outerjoin(imported, on).where(*where)
    )
    found = read_again(
        db,
        apply_pagination(
            select(
                check,
                imported,
                check_open.label("check_open"),
                imported_open.label("imported_open"),
                state.label("state"),
                check_state.label("check_state"),
                imported_state.label("imported_state"),
            )
            .outerjoin(imported, on)
            .where(*where)
            .order_by(check.created_at.desc(), check.id.desc()),
            limit=limit,
            offset=offset,
        ),
    ).all()
    shown: dict[str, Show] = {}

    def copy_of(run: ImportRun, word: str, check_open: bool) -> ImportRunView:
        if run.kind not in shown:
            shown[run.kind] = _shower(db, caller, held[run.kind])
        return _copy(run, RunState(word), shown[run.kind], check_open)

    lines = tuple(
        RunLine(
            RunState(row.state),
            copy_of(row[0], row.check_state, False) if row.check_open else None,
            copy_of(row[1], row.imported_state, bool(row.check_open))
            if row.imported_open
            else None,
        )
        for row in found
    )
    return RunPage(lines, int(total or 0), limit, offset)


def view_of(
    db: Session, caller: ImportCaller, run: ImportRun, kind: ImportKind
) -> ImportRunView:
    """The copy of a run for a caller already checked for it."""
    run, word = _read(db, run.tenant_id, run.id)
    return _view(db, caller, run, word, kind)


# -- internals -------------------------------------------------------------


def _read(db: Session, tenant_id: UUID, run_id: UUID) -> tuple[ImportRun, str]:
    """A run and its state as they are at one moment."""
    was_imported = _was_imported(ImportRun)
    found = read_again(
        db,
        select(
            ImportRun, _state(ImportRun, _cutoff(db, tenant_id), was_imported)
        ).where(ImportRun.tenant_id == tenant_id, ImportRun.id == run_id),
    ).one_or_none()
    if found is None:
        raise _not_found(run_id)
    return found[0], found[1]


def _view(
    db: Session,
    caller: ImportCaller,
    run: ImportRun,
    word: str,
    kind: ImportKind,
) -> ImportRunView:
    check_open = False
    if run.source_run_id is not None:
        try:
            require_run(
                db,
                caller,
                find_run(db, caller, run.source_run_id),
                kind,
                changing=False,
            )
            check_open = True
        except ImportRefused:
            pass
    return _copy(run, RunState(word), _shower(db, caller, kind), check_open)


def _was_imported(run: Any) -> ColumnElement[bool]:
    later = aliased(ImportRun)
    return and_(
        run.dry_run.is_(True),
        select(later.id)
        .where(later.tenant_id == run.tenant_id, later.source_run_id == run.id)
        .exists(),
    )


def _state(
    run: Any, cutoff: datetime, was_imported: ColumnElement[bool]
) -> ColumnElement[str]:
    """THE state of a run, as SQL over `run`, the model or an alias of it."""
    part_moved = (
        select(ImportPartition.id)
        .where(
            ImportPartition.tenant_id == run.tenant_id,
            ImportPartition.run_id == run.id,
            ImportPartition.updated_at > cutoff,
        )
        .exists()
    )
    failed = run.status == RunStatus.FAILED
    ready = run.status == RunStatus.DRY_RUN_READY
    return case(
        (was_imported, RunState.IMPORTED.value),
        (
            and_(run.status.in_(_LIVE), run.updated_at <= cutoff, ~part_moved),
            RunState.NO_PROGRESS.value,
        ),
        (run.status == RunStatus.PENDING, RunState.WAITING.value),
        (
            and_(run.status == RunStatus.RUNNING, run.dry_run.is_(True)),
            RunState.CHECKING.value,
        ),
        (run.status == RunStatus.RUNNING, RunState.SAVING.value),
        (
            and_(ready, run.mode == ImportMode.ALL_OR_NOTHING, run.failed_rows > 0),
            RunState.REFUSED.value,
        ),
        (and_(ready, run.ok_rows == 0), RunState.NOTHING_TO_SAVE.value),
        (ready, RunState.READY.value),
        (run.status == RunStatus.COMPLETED, RunState.FINISHED.value),
        (
            run.status == RunStatus.COMPLETED_WITH_ERRORS,
            RunState.FINISHED_ROWS_LEFT_OUT.value,
        ),
        (run.status == RunStatus.CANCELLED, RunState.CANCELLED.value),
        (
            and_(failed, run.error_code.in_(_RIGHT_LOST_CODES)),
            RunState.STOPPED_RIGHT_REMOVED.value,
        ),
        (
            and_(failed, run.error_code.in_(WORK_GAVE_UP_CODES)),
            RunState.STOPPED.value,
        ),
        # A check that failed: the file was not accepted.
        (and_(failed, run.dry_run.is_(True)), RunState.REFUSED.value),
        # An all-or-nothing import counts rows only when it judged the file and
        # refused it; one that broke off has nothing to count.
        (
            and_(
                failed,
                run.mode == ImportMode.ALL_OR_NOTHING,
                run.total_rows > 0,
            ),
            RunState.REFUSED.value,
        ),
        else_=RunState.STOPPED.value,
    )


def _cutoff(db: Session, tenant_id: UUID) -> datetime:
    """Nothing changed since this moment means no progress."""
    minutes = resolve(db, NO_PROGRESS_MINUTES, scope=SettingScope.tenant(tenant_id))
    return datetime.now(UTC) - timedelta(minutes=minutes)


def _writes(mapping: Any, name: str) -> ColumnElement[bool]:
    """Whether a stored column mapping fills this field (PostgreSQL)."""
    return func.coalesce(
        func.jsonb_path_exists(
            mapping,
            cast(literal("$[*][0] ? (@ == $name)", Text), JSONPATH),
            func.jsonb_build_object(
                cast(literal("name"), Text), cast(literal(name), Text)
            ),
        ),
        false(),
    )


def _shower(db: Session, caller: ImportCaller, kind: ImportKind) -> Show:
    """How this reader is shown the kind's stored reasons."""
    if kind.show_reason is None:
        return lambda reason: reason
    rule = kind.show_reason(db, caller)

    def show(reason: str | None) -> str | None:
        if reason is None:
            return None
        text = rule(reason)
        if not isinstance(text, str):
            raise TypeError(f"{kind.code}: show_reason must answer with text")
        return text

    return show


def _copy(
    run: ImportRun, state: RunState, show: Show, check_open: bool
) -> ImportRunView:
    """`check_open`: whether the reader may open the check behind an import; its
    id is left out where they may not."""
    values = {
        item.name: copy.deepcopy(getattr(run, item.name))
        for item in fields(ImportRunView)
        if item.name not in ("state", "error_message")
    }
    if not check_open:
        values["source_run_id"] = None
    return ImportRunView(state=state, error_message=show(run.error_message), **values)


def _rows_of(run: ImportRun) -> list[ColumnElement[bool]]:
    return [
        ImportRunRow.tenant_id == run.tenant_id,
        ImportRunRow.run_id == run.id,
    ]


def _outcome(row: ImportRunRow, show: Show) -> ImportRowOutcome:
    return ImportRowOutcome(
        row_number=row.row_number,
        row_fingerprint_sha256=row.row_fingerprint_sha256,
        status=RowStatus(row.status),
        error_code=row.error_code,
        error_message=show(row.error_message),
        error_field=row.error_field,
        source_row=row.source_row,
        source_part=row.source_part,
        source_part_row=row.source_part_row,
    )


def _require_page(limit: int, offset: int) -> None:
    if not 1 <= limit <= MAX_PAGE_SIZE or offset < 0:
        raise ValueError(
            f"a page holds 1 to {MAX_PAGE_SIZE} lines, from offset 0 or later"
        )


__all__ = [
    "DEFAULT_PAGE_SIZE",
    "MAX_PAGE_SIZE",
    "RIGHT_REMOVED_CODE",
    "earlier_imports",
    "earlier_of",
    "find_run",
    "get_run",
    "get_run_outcomes",
    "get_run_rows",
    "kind_of",
    "list_runs",
    "view_of",
]
