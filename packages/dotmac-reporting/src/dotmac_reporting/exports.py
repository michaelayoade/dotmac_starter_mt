"""The general export: a declared dataset to CSV or Excel, kept and audited.

``request_export`` writes a small export at once and stores it through files. A
larger one is recorded as ``waiting`` and queued as the ``reporting:export`` task
in the same transaction. The file itself is made by the kernel's
``export_dataset``: the data object, a published layout or the chosen fields,
and every check of rights and limits. This module keeps the record, the stored
file and the message.

A person needs the right to read and to export the data when they ask, when the
file is made and when they download it. A stored export is read only by the
person who asked, until it expires. Filter values are kept with the record until
then, and shown only to that person and to a holder of
``reporting.exports.administer``.
"""

from __future__ import annotations

import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_durable_timers import enqueue_task
from dotmac_files import (
    DeclaredFileStore,
    FileError,
    FileHeld,
    FileUse,
    StorageProvider,
    StoredObjectRef,
    VerifiedFile,
    WrongFileUse,
)
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.audit_record import claimed_job
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.dataset_export import (
    ExportLayout,
    ExportPart,
    ExportPlan,
    ExportSeen,
    check_dataset_export,
    export_dataset,
)
from dotmac_kernel.dataset_query import QueryRefused
from dotmac_kernel.datasets import STAFF, ColumnType, Use, asked_rights, reached_data
from dotmac_kernel.jobs import JobSpec, RunFailed, TaskSpec
from dotmac_kernel.list_export import (
    ExportAudit,
    ExportChanged,
    ExportForbidden,
    ExportRefused,
    ExportResult,
    ExportTooLarge,
    record_export,
)
from dotmac_kernel.lists import EXPORT_ROW_LIMIT, ListContext
from dotmac_kernel.needed_ports import needs_port
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.runner_rights import RunnerRightsError, register_start_check
from dotmac_kernel.settings_models import SettingValueType
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve
from dotmac_kernel.transactions import conflict_savepoint
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.exc import DataError
from sqlalchemy.orm import Session

from dotmac_reporting import access
from dotmac_reporting.access import (
    SETTINGS_DOMAIN,
    has_account,
    may_filter,
    offered_columns,
    require_account,
)
from dotmac_reporting.contracts import (
    EVENT_EXPORT_FAILED,
    EVENT_EXPORT_READY,
    EventPort,
    ReportEvent,
)
from dotmac_reporting.datasets import (
    Dataset,
    DatasetQuery,
    Viewer,
    app_zone,
    find_dataset,
)
from dotmac_reporting.errors import ReportingNotFound, ReportingRefused
from dotmac_reporting.models import ExportRecord

EXPORT_USE: Final = "reporting.export"
EXPORT_REQUESTED: Final = "reporting.export.requested"
EXPORT_DOWNLOADED: Final = "reporting.export.downloaded"
EXPORT_COMPLETED: Final = "reporting.export.completed"
EXPORT_FAILED: Final = "reporting.export.failed"
AUDIT_ACTIONS: Final = (
    EXPORT_REQUESTED,
    EXPORT_DOWNLOADED,
    EXPORT_COMPLETED,
    EXPORT_FAILED,
    "reporting.export.emailed",
    "reporting.report.emailed",
)
ADMINISTER: Final = "reporting.exports.administer"
EXPORT_TASK: Final = "reporting:export"
PAGE: Final = 500
_MEDIA: Final = {
    "csv": "text/csv",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}
_STOPPED: Final = "the export stopped before it finished; ask again"
_NO_LONGER: Final = "you may no longer export this"
BATCH: Final = 500

FILE_USE: Final = FileUse(
    code=EXPORT_USE,
    label="Exports",
    extensions=(".csv", ".xlsx"),
    choosable=(".csv", ".xlsx"),
    max_bytes=64 * 1024 * 1024,
    # Every row the kernel's limit can allow, and the lines above each part.
    csv_max_rows=(EXPORT_ROW_LIMIT.max_value or 0) + 1000,
    # The writer neutralises formula text itself.
    csv_refuse_formulas=False,
    tenant_only=True,
)

INLINE_ROWS: Final[SettingSpec[int]] = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key="export.inline_row_limit",
    value_type=SettingValueType("integer"),
    default=5000,
    label="Exports up to this many rows are written at once",
    description="A larger export is queued and written in the background.",
    min_value=0,
    max_value=50000,
)
KEEP_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key="export.keep_days",
    value_type=SettingValueType("integer"),
    default=7,
    label="Days an export file can be downloaded",
    description="After this the file can no longer be downloaded.",
    min_value=1,
    max_value=365,
)
register_specs([INLINE_ROWS, KEEP_DAYS])


class ExportFormat(StrEnum):
    CSV = "csv"
    XLSX = "xlsx"


class ExportState(StrEnum):
    WAITING = "waiting"
    READY = "ready"
    EXPIRED = "expired"
    FAILED = "failed"


class ExportArgs(BaseModel):
    export_id: UUID


@dataclass(frozen=True, slots=True)
class ExportPorts:
    storage: StorageProvider
    #: Told when a queued export is ready or failed: ids only.
    events: EventPort = field(kw_only=True)
    #: This app runs tasks: a large file, or one of more than one list, is made
    #: by a task, which reads with the asker's rights of that moment
    #: (``access.signed_in_viewer``).
    background: bool = False
    #: A new session scoped to the tenant, in one REPEATABLE READ, read-only
    #: transaction, for the block. A file's rows are counted and read in it. With
    #: the kernel's runtime::
    #:
    #:     with runtime.readonly_session() as db, runtime.tenant_scope(db, tenant):
    #:         yield db
    snapshot: Callable[[UUID], Any] = field(kw_only=True)  # a context manager


_PORTS: ExportPorts | None = None
needs_port("reporting", "export ports", lambda: _PORTS is not None)


def install_export_ports(ports: ExportPorts | None) -> None:
    global _PORTS
    _PORTS = ports


def export_ports_installed() -> bool:
    return _PORTS is not None


def _ports() -> ExportPorts:
    if _PORTS is None:
        raise ReportingRefused("exports are not set up; call install_export_ports()")
    return _PORTS


def snapshot(tenant_id: UUID) -> Any:
    """The installed export snapshot (a context manager), for a module that
    makes its own file through ``layouts.make_file``."""
    return _ports().snapshot(tenant_id)


def check_snapshot_login(login: str) -> None:
    """In a runner with a written list of rights: the session that reads the
    rows signs in as that login too, or the runner stays off."""
    with _ports().snapshot(uuid4()) as db:
        found = db.execute(select(func.session_user(), func.current_user())).one()
    if tuple(found) != (login, login):
        raise RunnerRightsError(
            login,
            [f"extra: the export snapshot signs in as {found[0]}, as {found[1]}"],
        )


register_start_check(check_snapshot_login)


def _store() -> DeclaredFileStore:
    return DeclaredFileStore(_ports().storage, EXPORT_USE)


@dataclass(frozen=True, slots=True)
class ExportView:
    id: UUID
    dataset_code: str
    file_format: ExportFormat
    state: ExportState
    columns: tuple[str, ...]
    row_count: int
    requested_by: UUID
    requested_at: datetime
    expires_at: datetime | None
    #: Filter values: only for the requester and an export administrator.
    filters: Mapping[str, str] | None = None
    period_start: date | None = None
    period_end: date | None = None
    #: Why there is no file, or what to check in it.
    note: str | None = None
    #: The name the file is downloaded as.
    file_name: str = ""


def _view(row: ExportRecord, viewer: Viewer) -> ExportView:
    dataset = find_dataset(row.dataset_code, viewer)
    return ExportView(
        id=row.id,
        dataset_code=row.dataset_code,
        file_format=ExportFormat(row.file_format),
        state=ExportState(row.state),
        columns=tuple(row.columns),
        row_count=row.row_count,
        requested_by=row.requested_by,
        requested_at=row.requested_at,
        expires_at=row.expires_at,
        period_start=row.period_start,
        period_end=row.period_end,
        note=row.note,
        file_name=row.file_name
        or f"{row.dataset_code}-{row.requested_at:%Y%m%d-%H%M%S}.{row.file_format}",
        # A filter the viewer may not use is not told; of data that is gone,
        # none is.
        filters={
            name: value
            for name, value in row.filters.items()
            if dataset is not None and may_filter(dataset, viewer, name)
        }
        if row.requested_by == viewer.person_id or viewer.holds(ADMINISTER)
        else None,
    )


def checked_filters(
    dataset: Dataset, viewer: Viewer, given: Mapping[str, str]
) -> dict[str, str]:
    """For a report on screen. A file's filters are checked by the kernel."""
    declared = {
        item.name: item
        for item in dataset.filters
        if may_filter(dataset, viewer, item.name)
    }
    for name, value in given.items():
        if name not in declared:
            raise ReportingRefused(f"{dataset.code} has no filter {name!r}")
        why = dataset.filter_refusal(name, value)
        if why:
            raise ReportingRefused(why)
    return dict(given)


@dataclass(frozen=True, slots=True)
class PartRequest:
    """Further data in the same file (``dotmac_kernel``'s ``ExportPart``)."""

    dataset_code: str
    columns: Sequence[str] | None = None
    filters: Mapping[str, str] = field(default_factory=dict)
    layout: str = ""
    version: int | None = None


def _refusal_line(
    db: Session,
    scope: TenantScope,
    viewer: Viewer,
    code: str,
    why: str,
    count: int = 0,
) -> None:
    """A request refused here, before the kernel's gate, leaves its line too."""
    record_export(
        db,
        scope.tenant_id,
        ExportAudit(
            actor_id=str(viewer.person_id),
            job=claimed_job() or "",
            list_code=code,
            columns=(),
            filters={},
            searched=False,
            row_count=count,
            refused=why,
        ),
    )


def require_staff(
    db: Session,
    scope: TenantScope,
    viewer: Viewer,
    code: str,
    *,
    asked_as: str = STAFF,
) -> None:
    """A file is made for and handed to the organisation's own people only."""
    if viewer.audience != STAFF or asked_as != viewer.audience:
        _refusal_line(db, scope, viewer, code, "permission")
        raise ReportingRefused("only the organisation's own people get files")


def _rights(datasets: Sequence[Dataset]) -> set[str]:
    """Every right a file of these data objects can ask for."""
    return {right for dataset in datasets for right in asked_rights(dataset)}


def _saw_all(viewer: Viewer, datasets: Sequence[Dataset]) -> list[str]:
    """The "sees all" rights a file was made with: its download asks them again."""
    return sorted(
        {
            item.sees_all
            for dataset in datasets
            for item in reached_data(dataset)
            if item.sees_all and viewer.holds(item.sees_all)
        }
    )


class SameSnapshot:
    """An open snapshot handed on: the file is read in it and, before it ends,
    what the screen would show."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def __enter__(self) -> Session:
        return self._db

    def __exit__(self, *_exc: object) -> None:
        return None


def as_on_screen(
    db: Session,
    scope: TenantScope,
    dataset: Dataset,
    query: DatasetQuery,
    result: ExportResult | ExportSeen,
) -> bool:
    """Whether a money file holds the records and amounts the person's own
    screen shows for the same selection: read with their rights as they are, not
    with the list the file's context was given. A file without amounts: True."""
    declared = {column.name: column for column in dataset.columns}
    money = [
        name
        for name in result.fields
        if name in declared and declared[name].type == ColumnType.MONEY
    ]
    if not money:
        return True
    if dataset.reader.count(db, scope, query) != result.row_count:
        return False
    currency = {name: dataset.currencies.get(name) for name in money}
    query = replace(
        query,
        columns=tuple(dict.fromkeys((*money, *(c for c in currency.values() if c)))),
    )
    sums: dict[tuple[str, str], Decimal] = {}
    after, seen = None, 0
    while True:
        page = dataset.reader.page(db, scope, replace(query, after=after))
        for row in page.rows:
            seen += 1
            for name in money:
                if row[name] is None:
                    continue
                in_which = currency[name]
                key = (name, str(row[in_which] or "") if in_which else "")
                sums[key] = sums.get(key, Decimal(0)) + Decimal(str(row[name]))
        after = page.next
        if after is None or seen > result.row_count:
            break
    shown = {
        (name, code): total for name, code, total in result.totals if name in money
    }
    return seen == result.row_count and sums == shown


NOT_AS_SEEN: Final = "the file does not hold what you see; ask again"


def _context(
    db: Session,
    scope: TenantScope,
    viewer: Viewer,
    datasets: Sequence[Dataset],
    now: datetime,
) -> ListContext:
    return ListContext(
        db=db,
        tenant_id=scope.tenant_id,
        actor=None,
        actor_id=str(viewer.person_id),
        now=now,
        permissions=frozenset(r for r in _rights(datasets) if viewer.holds(r)),
        audience=viewer.audience,
    )


def _words(exc: ExportRefused) -> str:
    """What a person is told. The kernel's words say where a file fails, never
    what a row holds."""
    if isinstance(exc, ExportForbidden):
        return "you may not export this"
    if isinstance(exc, ExportTooLarge):
        return (
            f"{exc.count} rows is more than the {exc.limit} that can be exported; "
            "narrow the filters"
        )
    if isinstance(exc, ExportChanged):
        return "the records changed while exporting; try again"
    return str(exc)


@dataclass(frozen=True, slots=True)
class _Asked:
    """One export as the kernel takes it."""

    dataset: Dataset
    layout: ExportLayout | None
    fields: Sequence[str] | None
    filters: Mapping[str, str]
    parts: tuple[ExportPart, ...]
    #: The layouts' warnings, filled while a file is written.
    warnings: list[str]

    @property
    def datasets(self) -> tuple[Dataset, ...]:
        return (self.dataset, *(part.dataset for part in self.parts))


def _layout(
    db: Session,
    scope: TenantScope,
    viewer: Viewer,
    code: str,
    version: int | None,
    dataset: Dataset,
    warnings: list[str],
    queued: bool,
) -> tuple[ExportLayout, Mapping[str, str]]:
    # layouts builds on this module's settings, so it is taken here.
    from dotmac_reporting import layouts

    return layouts.layout_at(
        db,
        scope=scope,
        viewer=viewer,
        code=code,
        version=version,
        dataset=dataset,
        warnings=warnings,
        queued=queued,
    )


def _asked(
    db: Session,
    scope: TenantScope,
    viewer: Viewer,
    *,
    dataset: Dataset,
    layout: str,
    version: int | None,
    columns: Sequence[str] | None,
    filters: Mapping[str, str] | None,
    parts: Sequence[PartRequest],
    queued: bool = False,
) -> _Asked:
    """``queued``: the request fixed the layout's version and its fields."""
    warnings: list[str] = []

    def one(
        data: Dataset,
        code: str,
        number: int | None,
        names: Sequence[str] | None,
        given: Mapping[str, str] | None,
    ) -> tuple[ExportLayout | None, Sequence[str] | None, Mapping[str, str]]:
        if not code:
            return None, names, dict(given or {})
        if not queued and (names is not None or given):
            _refusal_line(db, scope, viewer, data.code, "columns")
            raise ReportingRefused("the layout names the fields and filters")
        made, fixed = _layout(db, scope, viewer, code, number, data, warnings, queued)
        return made, None, fixed

    main_layout, fields, wanted = one(dataset, layout, version, columns, filters)
    built = []
    for part in parts:
        data = _permitted(db, scope, viewer, part.dataset_code)
        made, names, fixed = one(
            data, part.layout, part.version, part.columns, part.filters
        )
        built.append(ExportPart(data, made, names, fixed))
    return _Asked(dataset, main_layout, fields, wanted, tuple(built), warnings)


def _permitted(db: Session, scope: TenantScope, viewer: Viewer, code: str) -> Dataset:
    dataset = find_dataset(code, viewer)
    # One answer for "no such dataset" and "not yours".
    if dataset is None or not viewer.holds(dataset.permission):
        if dataset is not None:
            _refusal_line(db, scope, viewer, dataset.code, "permission")
        raise ReportingNotFound("no dataset of that name is available to you")
    return dataset


def _make(
    db: Session,
    scope: TenantScope,
    viewer: Viewer,
    asked: _Asked,
    row: ExportRecord,
    now: datetime,
    *,
    counted: int,
) -> None:
    """The kernel's file, stored, and the record marked ready."""
    refused: list[str] = []
    # One snapshot for the file and for what the screen would show.
    with _ports().snapshot(scope.tenant_id) as held:

        def seen(made: ExportSeen) -> bool:
            # A read that sees no organisation sees no record: never a file of
            # that.
            if counted and not made.row_count:
                refused.append("no record could be read, so no file was made")
                return False
            screen = DatasetQuery(
                viewer,
                tuple(n for n in made.fields if "." not in n),
                asked.filters,
                None,
                PAGE,
                row.period_start,
                row.period_end,
                tuple(row.chosen_ids or ()),
                app_zone(held, scope.tenant_id),
                road=Use.FILE,
            )
            if not as_on_screen(held, scope, asked.dataset, screen, made):
                refused.append(NOT_AS_SEEN)
                return False
            return True

        try:
            result: ExportResult = export_dataset(
                _context(db, scope, viewer, asked.datasets, now),
                asked.dataset,
                file_type=row.file_format,
                person_id=viewer.person_id,
                audience=viewer.audience,
                snapshot=lambda: SameSnapshot(held),
                layout=asked.layout,
                fields=asked.fields,
                filters=asked.filters,
                period_start=row.period_start,
                period_end=row.period_end,
                ids=tuple(row.chosen_ids or ()),
                parts=asked.parts,
                as_seen=seen,
            )
        except ExportChanged:
            if not refused:
                raise
            raise ReportingRefused(refused[0]) from None
    row.saw_all = _saw_all(viewer, asked.datasets) or None
    try:
        row.file_ref = _store().save(
            db,
            scope=scope,
            filename=result.filename,
            media_type=_MEDIA[row.file_format],
            chunks=[result.body],
        )
    except FileError:
        raise ReportingRefused("the file could not be stored") from None
    row.file_name = result.filename
    row.columns = list(result.fields)
    row.row_count = result.row_count
    if asked.warnings:
        row.note = f"{len(asked.warnings)} cells of this file should be checked"
    row.state = str(ExportState.READY)
    days = int(resolve(db, KEEP_DAYS, tenant_id=scope.tenant_id))
    row.expires_at = now + timedelta(days=days)


def _audit(
    db: Session,
    scope: TenantScope,
    person: UUID,
    action: str,
    row: ExportRecord,
    *,
    message_sent: bool = True,
) -> None:
    """The life of a record. What a file holds is on the kernel's export line."""
    write_audit_event(
        db,
        tenant_id=scope.tenant_id,
        actor_type="user",
        actor_id=str(person),
        action=action,
        entity_type="reporting.export",
        entity_id=str(row.id),
        details={
            "dataset": row.dataset_code,
            "format": row.file_format,
            "state": row.state,
            **({"note": row.note} if row.note else {}),
            **({} if message_sent else {"message": "not sent"}),
        },
    )


def request_export(
    db: Session,
    *,
    scope: TenantScope,
    viewer: Viewer,
    dataset_code: str,
    file_format: ExportFormat,
    now: datetime,
    columns: Sequence[str] | None = None,
    filters: Mapping[str, str] | None = None,
    period: tuple[date, date] | None = None,
    ids: Sequence[str] = (),
    layout: str = "",
    version: int | None = None,
    parts: Sequence[PartRequest] = (),
) -> ExportView:
    """``ids`` exports only those records, as far as this person may see them.

    With ``layout``, the published ``version`` the person was shown names the
    fields and filters. Every refusal leaves its audit line in ``db``'s
    transaction: commit it."""
    require_account(db, scope, viewer)
    dataset = _permitted(db, scope, viewer, dataset_code)
    require_staff(db, scope, viewer, dataset.code)
    file_format = ExportFormat(file_format)
    ports = _ports()
    picked = tuple(dict.fromkeys(str(item) for item in ids))
    if any(not item or len(item) > 200 for item in picked):
        _refusal_line(db, scope, viewer, dataset.code, "filter")
        raise ReportingRefused("choose records by their ids")
    start, end = period or (None, None)
    asked = _asked(
        db,
        scope,
        viewer,
        dataset=dataset,
        layout=layout,
        version=version,
        columns=columns,
        filters=filters,
        parts=parts,
    )
    context = _context(db, scope, viewer, asked.datasets, now)
    try:
        plan: ExportPlan = check_dataset_export(
            context,
            dataset,
            file_type=str(file_format),
            person_id=viewer.person_id,
            audience=viewer.audience,
            layout=asked.layout,
            fields=asked.fields,
            filters=asked.filters,
            period_start=start,
            period_end=end,
            ids=picked,
            parts=asked.parts,
        )
    except ExportRefused as exc:
        raise ReportingRefused(_words(exc)) from None
    query = DatasetQuery(
        viewer,
        tuple(name for name in plan.fields if "." not in name),
        asked.filters,
        None,
        PAGE,
        start,
        end,
        picked,
        app_zone(db, scope.tenant_id),
        road=Use.FILE,
    )
    try:
        with conflict_savepoint(db):
            count = dataset.reader.count(db, scope, query)
    except (QueryRefused, DataError):
        _refusal_line(db, scope, viewer, dataset.code, "filter")
        raise ReportingRefused("choose a value this filter offers") from None
    if picked and count > len(picked):
        _refusal_line(db, scope, viewer, dataset.code, "changed")
        raise ReportingRefused(f"{dataset.code} did not keep to the chosen records")
    inline = int(resolve(db, INLINE_ROWS, tenant_id=scope.tenant_id))
    most = plan.row_limit if ports.background else min(inline, plan.row_limit)
    if count > most:
        _refusal_line(db, scope, viewer, dataset.code, "limit", count)
        raise ReportingRefused(
            f"{count} rows is more than the {most} that can be exported; "
            "narrow the filters"
        )
    days = int(resolve(db, KEEP_DAYS, tenant_id=scope.tenant_id))
    row = ExportRecord(
        id=uuid4(),
        tenant_id=scope.tenant_id,
        dataset_code=dataset.code,
        file_format=str(file_format),
        columns=list(plan.fields),
        # A layout's filters are fixed in its version.
        filters={} if layout else dict(asked.filters),
        layout_code=layout or None,
        layout_version=version if layout else None,
        parts=[
            {
                "dataset": part.dataset_code,
                "columns": list(fields),
                "filters": {} if part.layout else dict(part.filters),
                "layout": part.layout,
                "version": part.version,
            }
            for part, fields in zip(parts, plan.parts, strict=True)
        ]
        or None,
        period_start=start,
        period_end=end,
        chosen_ids=list(picked) or None,
        requested_by=viewer.person_id,
        audience=viewer.audience,
        requested_at=now,
        state=str(ExportState.WAITING),
        row_count=count,
        # A run that never happens still expires, with its filter values.
        expires_at=now + timedelta(days=days),
    )
    # ``inline`` only chooses direct or queued. Parts add rows that are not
    # counted here, so they are queued where that can be done.
    if not ports.background or (count <= inline and not parts):
        try:
            _make(db, scope, viewer, asked, row, now, counted=count)
        except ExportRefused as exc:
            raise ReportingRefused(_words(exc)) from None
    db.add(row)
    db.flush()
    if row.state == ExportState.WAITING:
        enqueue_task(
            db,
            tenant_id=scope.tenant_id,
            task=EXPORT_TASK,
            args=ExportArgs(export_id=row.id),
            dedupe_key=f"export:{row.id}",
        )
    _audit(db, scope, viewer.person_id, EXPORT_REQUESTED, row)
    return _view(row, viewer)


def _waiting(session: Session, export_id: UUID) -> ExportRecord | None:
    row = session.scalar(
        select(ExportRecord).where(ExportRecord.id == export_id).with_for_update()
    )
    return row if row is not None and row.state == ExportState.WAITING else None


def run_export(session: Session, args: ExportArgs, run_context: Any) -> None:
    """Task handler: write one waiting export as the person who asked for it.

    Anything but a waiting record is left alone, so a repeat does nothing. The
    person is looked up again; if they may no longer export the data, the
    export fails. ``run_context`` belongs to the runner; only its clock is used.
    """
    row = _waiting(session, args.export_id)
    if row is None:
        return
    scope = TenantScope(row.tenant_id)
    now = getattr(run_context, "started_at", None) or datetime.now(UTC)
    viewer = access.signed_in_viewer(session, scope, row.requested_by, row.audience)
    dataset = find_dataset(row.dataset_code, viewer)
    if (
        viewer is None
        or dataset is None
        # The same audience as at the request, and only staff so far.
        or viewer.audience != row.audience
        or viewer.audience != STAFF
        or not has_account(session, scope, row.requested_by)
        or not _still_allowed(dataset, viewer, row)
    ):
        _fail(row, _NO_LONGER)
    else:
        try:
            asked = _asked(
                session,
                scope,
                viewer,
                dataset=dataset,
                layout=row.layout_code or "",
                version=row.layout_version,
                columns=None if row.layout_code else row.columns,
                filters=None if row.layout_code else row.filters,
                parts=[
                    PartRequest(
                        part["dataset"],
                        None if part["layout"] else part["columns"],
                        part["filters"],
                        part["layout"],
                        part["version"],
                    )
                    for part in row.parts or ()
                ],
                queued=True,
            )
            _make(session, scope, viewer, asked, row, now, counted=row.row_count)
        except ReportingRefused as exc:
            _fail(row, str(exc))
        except ExportRefused as exc:
            _fail(row, _words(exc))
    _finish(session, scope, row)


def export_failed(session: Session, args: RunFailed, run_context: Any) -> None:
    """Task handler for an ``export`` run that ended without an answer: the
    record does not stay waiting."""
    row = _waiting(session, ExportArgs.model_validate(args.args).export_id)
    if row is not None:
        _fail(row, _STOPPED)
        _finish(session, TenantScope(row.tenant_id), row)


def _finish(db: Session, scope: TenantScope, row: ExportRecord) -> None:
    """A queued export ended: tell the app, and record the end. A message that
    cannot be sent never undoes the file; the record of the end says so."""
    ready = row.state == ExportState.READY
    name = EVENT_EXPORT_READY if ready else EVENT_EXPORT_FAILED
    payload = {"export_id": str(row.id), "person_id": str(row.requested_by)}
    db.flush()
    sent = True
    try:
        with conflict_savepoint(db):
            _ports().events.emit(db, scope, ReportEvent(name, payload))
    except Exception:  # the app's code
        sent = False
    action = EXPORT_COMPLETED if ready else EXPORT_FAILED
    _audit(db, scope, row.requested_by, action, row, message_sent=sent)
    db.flush()


def _fail(row: ExportRecord, why: str) -> None:
    row.state = str(ExportState.FAILED)
    row.note = why[:200]


def _unmarked(dataset: Dataset, row: ExportRecord, viewer: Viewer) -> str:
    """A field of a stored file that is no longer marked for files; else empty.
    A file not yet written is refused by the kernel."""
    wanted = [(dataset, row.columns)]
    for part in row.parts or ():
        data = find_dataset(part["dataset"], viewer)
        if data is not None:
            wanted.append((data, part["columns"]))
    for data, columns in wanted:
        links = {link.name: find_dataset(link.dataset, viewer) for link in data.related}
        for name in columns:
            link, _, own = name.partition(".")
            target = links.get(link) if own else None
            if not (
                target.allows(own, Use.FILE) if target else data.allows(name, Use.FILE)
            ):
                return name
    return ""


def _still_allowed(dataset: Dataset, viewer: Viewer, row: ExportRecord) -> bool:
    """Whether the person may still read and export everything this export
    holds or names."""
    wanted = [(dataset, row.columns, row.filters or {})]
    for part in row.parts or ():
        data = find_dataset(part["dataset"], viewer)
        if data is None:
            return False
        wanted.append((data, part["columns"], part["filters"]))
    for data, columns, filters in wanted:
        if not (
            viewer.holds(data.permission)
            and data.export_permission
            and viewer.holds(data.export_permission)
            and set(columns) <= set(offered_columns(data, viewer))
            and all(may_filter(data, viewer, name) for name in filters)
        ):
            return False
        for link in data.related:
            if any(name.startswith(f"{link.name}.") for name in columns):
                target = find_dataset(link.dataset, viewer)
                right = target.export_permission if target else None
                if not right or not viewer.holds(right):
                    return False
    return all(viewer.holds(right) for right in row.saw_all or ())


def _own(db: Session, scope: TenantScope, viewer: Viewer, export_id: UUID):
    row = db.scalar(
        select(ExportRecord).where(
            ExportRecord.tenant_id == scope.tenant_id,
            ExportRecord.id == export_id,
            ExportRecord.requested_by == viewer.person_id,
        )
    )
    if row is None:
        raise ReportingNotFound("no export of yours has that id")
    return row


def my_exports(
    db: Session, *, scope: TenantScope, viewer: Viewer, limit: int = 100
) -> tuple[ExportView, ...]:
    require_account(db, scope, viewer)
    rows = db.scalars(
        select(ExportRecord)
        .where(
            ExportRecord.tenant_id == scope.tenant_id,
            ExportRecord.requested_by == viewer.person_id,
        )
        .order_by(ExportRecord.requested_at.desc(), ExportRecord.id)
        .limit(limit)
    )
    return tuple(_view(row, viewer) for row in rows)


def all_exports(
    db: Session, *, scope: TenantScope, viewer: Viewer, limit: int = 100
) -> tuple[ExportView, ...]:
    """Everybody's export records, for an export administrator. Not the files."""
    require_account(db, scope, viewer)
    if not viewer.holds(ADMINISTER):
        raise ReportingNotFound("no export list is available to you")
    rows = db.scalars(
        select(ExportRecord)
        .where(ExportRecord.tenant_id == scope.tenant_id)
        .order_by(ExportRecord.requested_at.desc(), ExportRecord.id)
        .limit(limit)
    )
    return tuple(_view(row, viewer) for row in rows)


def media_of(file_format: str) -> str:
    return _MEDIA[file_format]


def keep_figures(
    db: Session,
    *,
    scope: TenantScope,
    viewer: Viewer,
    dataset_code: str,
    columns: Sequence[str],
    filters: Mapping[str, str],
    period: tuple[date | None, date | None],
    content: bytes,
    lines: int,
    now: datetime,
    file_format: ExportFormat = ExportFormat.CSV,
    name: str = "",
) -> ExportView:
    """The figures a person has on screen, kept as a file of theirs like any
    export: the same rights, expiry, download and record. ``columns`` are the
    data's fields the figures were made from."""
    require_account(db, scope, viewer)
    dataset = _permitted(db, scope, viewer, dataset_code)
    require_staff(db, scope, viewer, dataset.code)
    row = ExportRecord(
        id=uuid4(),
        tenant_id=scope.tenant_id,
        dataset_code=dataset.code,
        file_format=str(file_format),
        columns=list(dict.fromkeys(columns)),
        filters=dict(filters),
        period_start=period[0],
        period_end=period[1],
        requested_by=viewer.person_id,
        audience=viewer.audience,
        requested_at=now,
        state=str(ExportState.READY),
        row_count=lines,
        saw_all=_saw_all(viewer, [dataset]) or None,
        file_name=name or f"{dataset.code}-{now:%Y%m%d-%H%M%S}.csv",
        expires_at=now
        + timedelta(days=int(resolve(db, KEEP_DAYS, tenant_id=scope.tenant_id))),
    )
    if not _still_allowed(dataset, viewer, row) or _unmarked(dataset, row, viewer):
        _refusal_line(db, scope, viewer, dataset.code, "permission")
        raise ReportingRefused("you may not take these figures out in a file")
    try:
        row.file_ref = _store().save(
            db,
            scope=scope,
            filename=row.file_name,
            media_type=_MEDIA[row.file_format],
            chunks=[content],
        )
    except FileError:
        raise ReportingRefused("the file could not be stored") from None
    db.add(row)
    db.flush()
    _audit(db, scope, viewer.person_id, EXPORT_REQUESTED, row)
    return _view(row, viewer)


def openable(
    db: Session, *, scope: TenantScope, viewer: Viewer, export_id: UUID, now: datetime
) -> tuple[ExportRecord, Dataset]:
    """The person's own finished file and its data, or the reason they may not
    have it now: asked at every download, e-mail and delivery."""
    require_account(db, scope, viewer)
    row = _own(db, scope, viewer, export_id)
    dataset = _permitted(db, scope, viewer, row.dataset_code)
    require_staff(db, scope, viewer, dataset.code, asked_as=row.audience)
    if not _still_allowed(dataset, viewer, row):
        _refusal_line(db, scope, viewer, dataset.code, "permission")
        raise ReportingRefused("this export holds what you may no longer export")
    lost = _unmarked(dataset, row, viewer)
    if lost:
        _refusal_line(db, scope, viewer, dataset.code, "columns")
        raise ReportingRefused(f"{lost!r} is not marked for files")
    if row.state != ExportState.READY or row.file_ref is None:
        raise ReportingRefused(f"this export is {row.state}")
    expires = row.expires_at
    if expires is None or expires.replace(tzinfo=expires.tzinfo or now.tzinfo) <= now:
        raise ReportingRefused("this export is expired")
    return row, dataset


def open_export(
    db: Session, *, scope: TenantScope, viewer: Viewer, export_id: UUID, now: datetime
) -> StoredObjectRef:
    """Database phase of a download; end the transaction, then ``read_export``."""
    row, dataset = openable(
        db, scope=scope, viewer=viewer, export_id=export_id, now=now
    )
    try:
        target = _store().read_target(db, scope=scope, file_ref=row.file_ref)
    except WrongFileUse:
        _refusal_line(db, scope, viewer, dataset.code, "content")
        raise ReportingRefused(
            "what this export points at is not an export file"
        ) from None
    _audit(db, scope, viewer.person_id, EXPORT_DOWNLOADED, row)
    return target


def read_export(*, scope: TenantScope, target: StoredObjectRef) -> VerifiedFile:
    """Storage phase: the verified bytes. No database."""
    return _store().read_checked(scope=scope, target=target)


def expire_exports(db: Session, *, scope: TenantScope, now: datetime) -> int:
    """Expire due records, forget their filter values and mark their files for
    deletion. A held file leaves its record for a later run."""
    rows = db.scalars(
        select(ExportRecord)
        .where(
            ExportRecord.tenant_id == scope.tenant_id,
            ExportRecord.state != ExportState.EXPIRED,
            ExportRecord.expires_at <= now,
        )
        .order_by(ExportRecord.expires_at)
        .limit(BATCH)
    ).all()
    expired = 0
    for row in rows:
        # Filter values go on time even when the file is held.
        row.filters = {}
        row.chosen_ids = None
        if row.parts:
            row.parts = [{**part, "filters": {}} for part in row.parts]
        try:
            if row.file_ref is not None:
                _store().discard(db, scope=scope, file_ref=row.file_ref, now=now)
        except FileHeld:
            continue
        row.state = str(ExportState.EXPIRED)
        expired += 1
    db.flush()
    return expired


def run_export_expiry(session: Session, scope: TenantScope, run_context: Any) -> Any:
    """Job handler. ``JobOutcome`` belongs to the runner, which is not imported."""
    expired = expire_exports(session, scope=scope, now=run_context.started_at)
    outcome = sys.modules[type(run_context).__module__].JobOutcome
    return outcome(detail=f"expired {expired}", counters={"expired": expired})


EXPORT_JOBS: Final[tuple[JobSpec, ...]] = (
    JobSpec(
        code="export_expiry",
        handler="dotmac_reporting.exports:run_export_expiry",
        plane="tenant",
        interval_seconds=3600,
        description="Expire exports and mark their files for deletion.",
    ),
)

EXPORT_TASKS: Final[tuple[TaskSpec, ...]] = (
    TaskSpec(
        code="export",
        handler="dotmac_reporting.exports:run_export",
        args_model=ExportArgs,
        lane="reports",
        # Only a waiting record is written, so a repeat does nothing.
        safe_to_repeat=True,
        # A run that is killed or gives up does not leave a record waiting.
        on_failed="export_failed",
        soft_limit_seconds=480,
        hard_limit_seconds=600,
        description="Write one large export and store it.",
    ),
    TaskSpec(
        code="export_failed",
        handler="dotmac_reporting.exports:export_failed",
        args_model=RunFailed,
        lane="reports",
        safe_to_repeat=True,
        retry_on=(Exception,),
        max_attempts=5,
        cancel="owner",
        description="Mark an export failed when its run ended without an answer.",
    ),
)

EXPORT_PERMISSIONS: Final[tuple[PermissionSpec, ...]] = (
    PermissionSpec(
        ADMINISTER,
        "See everybody's export requests and filter values",
        sensitive=True,
    ),
)

__all__ = [
    "ADMINISTER",
    "AUDIT_ACTIONS",
    "EXPORT_COMPLETED",
    "EXPORT_DOWNLOADED",
    "EXPORT_FAILED",
    "EXPORT_JOBS",
    "EXPORT_PERMISSIONS",
    "EXPORT_REQUESTED",
    "EXPORT_TASK",
    "EXPORT_TASKS",
    "EXPORT_USE",
    "FILE_USE",
    "ExportArgs",
    "ExportFormat",
    "ExportPorts",
    "ExportState",
    "ExportView",
    "PartRequest",
    "all_exports",
    "checked_filters",
    "expire_exports",
    "export_failed",
    "install_export_ports",
    "my_exports",
    "open_export",
    "read_export",
    "request_export",
    "run_export",
    "run_export_expiry",
    "snapshot",
]
