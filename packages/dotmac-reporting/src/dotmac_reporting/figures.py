"""General reports: a dataset with filters, grouping and totals.

A module may contribute a ``ReportDefinition`` to ``reporting.reports``; a person
may save their own view of a dataset. Both are a ``ReportShape`` and are worked
out from the records the asker may see.

``close_period`` stores the figures of a finished period. Stored figures never
change. They are the whole organisation's, so closing and reading them need the
dataset's ``sees_all`` permission.
"""

from __future__ import annotations

import hashlib
import json
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_kernel import private_reads
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.datasets import Use
from dotmac_kernel.display import company_day
from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.models import Party, PartyRoleGrant, Role
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.report_declarations import (
    REPORTS_POINT,
    ReportDefinition,
    ReportShape,
    Total,
)
from dotmac_kernel.settings_models import SettingValueType
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    register_specs,
    resolve,
    resolve_value,
)
from dotmac_kernel.tabular import cell_text
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from dotmac_reporting.access import (
    SETTINGS_DOMAIN,
    accounts,
    may_filter,
    own_columns,
    require_account,
)
from dotmac_reporting.contracts import ColumnType
from dotmac_reporting.datasets import (
    Dataset,
    DatasetQuery,
    Viewer,
    app_zone,
    find_dataset,
)
from dotmac_reporting.errors import (
    ReportingConflict,
    ReportingNotFound,
    ReportingRefused,
)
from dotmac_reporting.exports import PAGE, checked_filters
from dotmac_reporting.models import (
    ExportRecord,
    PeriodClose,
    PeriodCloseSignature,
    ReadyReportChoice,
    SavedView,
)

READ: Final = "reporting.reports.read"
SHARE: Final = "reporting.views.share"
CLOSE: Final = "reporting.periods.close"
SIGN: Final = "reporting.kept.sign"
VIEW_SAVED: Final = "reporting.view.saved"
VIEW_DELETED: Final = "reporting.view.deleted"
PERIOD_CLOSED: Final = "reporting.period.closed"
PERIOD_SIGNED: Final = "reporting.period.signed"
READY_CHANGED: Final = "reporting.ready_report.changed"
#: Changing a ready-made report changes it for everyone: a settings right.
CHANGE_READY: Final = "reporting.settings.manage"
AUDIT_ACTIONS: Final = (
    VIEW_SAVED,
    VIEW_DELETED,
    PERIOD_CLOSED,
    PERIOD_SIGNED,
    READY_CHANGED,
)
PERMISSIONS: Final = (
    PermissionSpec(READ, "Open the report screens"),
    PermissionSpec(SHARE, "Make a saved view visible to others"),
    PermissionSpec(CLOSE, "Close a period so that its figures no longer change"),
    PermissionSpec(SIGN, "Sign off a kept copy of a period"),
)
_NUMBERS: Final = frozenset({ColumnType.INTEGER, ColumnType.DECIMAL, ColumnType.MONEY})
_OPERATIONS: Final = ("sum", "min", "max")

MAX_RECORDS: Final[SettingSpec[int]] = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key="report.max_records",
    value_type=SettingValueType("integer"),
    default=100_000,
    label="Largest number of records one report reads",
    description="A report over more records is refused; narrow its filters.",
    min_value=1,
    max_value=1_000_000,
)
MAX_GROUPS: Final[SettingSpec[int]] = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key="report.max_groups",
    value_type=SettingValueType("integer"),
    default=5000,
    label="Largest number of lines one report shows",
    description="A grouping with more lines is refused.",
    min_value=1,
    max_value=50_000,
)
SIGN_NOT_MAKER: Final[SettingSpec[bool]] = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key="periods.sign_not_maker",
    value_type=SettingValueType("boolean"),
    default=False,
    label="Somebody else signs off a kept copy",
    description="When on, who kept a copy of a period cannot sign it off.",
)
register_specs([MAX_RECORDS, MAX_GROUPS, SIGN_NOT_MAKER])


@dataclass(frozen=True, slots=True)
class Figures:
    """One line per group, ending in the record count and each total. ``totals``
    are the overall lines: one, or one per currency."""

    columns: tuple[str, ...]
    rows: tuple[tuple[str, ...], ...]
    total_columns: tuple[str, ...]
    totals: tuple[tuple[str, ...], ...]
    record_count: int
    as_of: datetime
    period_start: date | None = None
    period_end: date | None = None
    #: Set when these are stored figures of a closed period.
    closed_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class SavedViewInfo:
    id: UUID
    name: str
    owner_id: UUID
    shared: bool
    shape: ReportShape
    shared_roles: tuple[str, ...] = ()
    #: The dashboard this report is drawn on; empty for none.
    dashboard: str = ""
    #: Its owner has no working account any more.
    left: bool = False

    @property
    def ref(self) -> str:
        return f"view:{self.id}"


def reports_for(viewer: Viewer) -> tuple[ReportDefinition, ...]:
    """The declared reports over datasets this person may see."""
    found = []
    for item in active_contributions(REPORTS_POINT):
        assert isinstance(item, ReportDefinition)  # the registry checked it
        dataset = find_dataset(item.shape.dataset, viewer)
        if dataset is not None and viewer.holds(dataset.permission):
            found.append(item)
    return tuple(found)


@dataclass(frozen=True, slots=True)
class Ready:
    """A declared report as this organisation has it."""

    definition: ReportDefinition
    hidden: bool = False
    changed: bool = False


def ready_reports(
    db: Session, *, scope: TenantScope, viewer: Viewer
) -> tuple[Ready, ...]:
    """The declared reports with the organisation's choices over them. Hidden
    ones are listed only for who may bring them back."""
    chosen = {
        row.code: row
        for row in db.scalars(
            select(ReadyReportChoice).where(
                ReadyReportChoice.tenant_id == scope.tenant_id
            )
        )
    }
    found = []
    for definition in reports_for(viewer):
        row = chosen.get(definition.code)
        if row is None:
            found.append(Ready(definition))
            continue
        if row.hidden and not viewer.holds(CHANGE_READY):
            continue
        if row.shape is not None:
            definition = replace(
                definition,
                label=row.name or definition.label,
                shape=_shape(row.shape),
                dashboard=row.dashboard or "",
            )
        found.append(Ready(definition, row.hidden, row.shape is not None))
    return tuple(found)


def _ready_row(
    db: Session, scope: TenantScope, viewer: Viewer, code: str
) -> tuple[ReportDefinition, ReadyReportChoice | None]:
    if not viewer.holds(CHANGE_READY):
        raise ReportingRefused("you may not change a ready-made report")
    declared = next((d for d in reports_for(viewer) if d.code == code), None)
    if declared is None:
        raise ReportingNotFound("no report of that name is available to you")
    row = db.scalar(
        select(ReadyReportChoice)
        .where(
            ReadyReportChoice.tenant_id == scope.tenant_id,
            ReadyReportChoice.code == code,
        )
        .with_for_update()
    )
    return declared, row


def _new_choice(db: Session, scope: TenantScope, code: str) -> ReadyReportChoice:
    row = ReadyReportChoice(
        id=uuid4(), tenant_id=scope.tenant_id, code=code, hidden=False
    )
    db.add(row)
    return row


def hide_ready(
    db: Session, *, scope: TenantScope, viewer: Viewer, code: str, hidden: bool
) -> None:
    _, row = _ready_row(db, scope, viewer, code)
    row = row or _new_choice(db, scope, code)
    row.hidden, row.changed_by_id = hidden, viewer.person_id
    db.flush()
    _audit(db, scope, viewer, READY_CHANGED, row.id, {"code": code, "hidden": hidden})


def change_ready(
    db: Session,
    *,
    scope: TenantScope,
    viewer: Viewer,
    code: str,
    name: str,
    shape: ReportShape,
    dashboard: str = "",
) -> None:
    """Keep ``shape`` as this organisation's version. It stays a report of the
    same records as declared."""
    declared, row = _ready_row(db, scope, viewer, code)
    name, board = name.strip(), dashboard.strip()
    if not 1 <= len(name) <= 120:
        raise ReportingRefused("a report needs a name of 1 to 120 characters")
    if len(board) > 80:
        raise ReportingRefused("a dashboard name is at most 80 characters")
    if shape.dataset != declared.shape.dataset:
        raise ReportingRefused("a ready-made report keeps the records it is about")
    checked = _checked(_dataset(viewer, shape.dataset), viewer, shape)
    row = row or _new_choice(db, scope, code)
    row.name, row.dashboard = name, board or None
    row.shape, row.changed_by_id = _stored(checked), viewer.person_id
    db.flush()
    _audit(db, scope, viewer, READY_CHANGED, row.id, {"code": code, "name": name})


def restore_ready(
    db: Session, *, scope: TenantScope, viewer: Viewer, code: str
) -> None:
    """Back to what the module declares, and shown."""
    _, row = _ready_row(db, scope, viewer, code)
    if row is None:
        return
    _audit(db, scope, viewer, READY_CHANGED, row.id, {"code": code, "restored": True})
    db.delete(row)
    db.flush()


def _dataset(viewer: Viewer, code: str) -> Dataset:
    dataset = find_dataset(code, viewer)
    if dataset is None or not viewer.holds(dataset.permission):
        raise ReportingNotFound("no dataset of that name is available to you")
    return dataset


def _theirs(dataset: Dataset, viewer: Viewer, shape: ReportShape) -> ReportShape:
    """The shape without the columns this person may not see: a report shows
    them the rest."""
    hidden = {column.name for column in dataset.columns} - set(
        own_columns(dataset, viewer)
    )
    if not hidden:
        return shape
    return replace(
        shape,
        columns=tuple(name for name in shape.columns if name not in hidden),
        group_by=tuple(name for name in shape.group_by if name not in hidden),
        totals=tuple(t for t in shape.totals if t.column not in hidden),
    )


def _checked(dataset: Dataset, viewer: Viewer, shape: ReportShape) -> ReportShape:
    """The shape with its currency columns added to the grouping. A report asks
    the data object as a file does: only fields marked for files."""
    types = {name: column.type for name, column in own_columns(dataset, viewer).items()}
    for name in (*shape.group_by, *(total.column for total in shape.totals)):
        if name in types and not dataset.allows(name, Use.FILE):
            raise ReportingRefused(f"{name!r} is not marked for files")
    group_by = list(shape.group_by)
    columns = list(dict.fromkeys(shape.columns))
    if columns:
        if group_by:
            raise ReportingRefused("choose columns or a grouping, not both")
        if len(columns) > 12 or not set(columns) <= set(types):
            raise ReportingRefused("at most twelve columns of this dataset")
        if not all(dataset.allows(name, Use.FILE) for name in columns):
            raise ReportingRefused("a chosen column is not marked for files")
        # An amount is never shown without its currency.
        for name in tuple(columns):
            if types[name] == ColumnType.MONEY:
                currency = dataset.currencies.get(name)
                if currency is None or currency not in types:
                    raise ReportingRefused(f"{name!r} has no currency to show")
                if currency not in columns:
                    columns.append(currency)
    if len(set(group_by)) != len(group_by) or len(group_by) > 5:
        raise ReportingRefused("group by at most five different columns")
    if not set(group_by) <= set(types):
        raise ReportingRefused("group by columns of this dataset")
    if len(set(shape.totals)) != len(shape.totals) or len(shape.totals) > 20:
        raise ReportingRefused("at most twenty different totals")
    for total in shape.totals:
        if total.operation not in _OPERATIONS:
            raise ReportingRefused(f"a total is one of {', '.join(_OPERATIONS)}")
        if types.get(total.column) not in _NUMBERS:
            raise ReportingRefused(f"{total.column!r} is not a number column")
        if types[total.column] == ColumnType.MONEY:
            currency = dataset.currencies.get(total.column)
            if currency is None:
                raise ReportingRefused(
                    f"{dataset.code} does not say what currency {total.column!r} is in"
                )
            # Amounts in different currencies are never added together.
            if currency not in types:
                raise ReportingRefused(f"you may not see what {total.column!r} is in")
            if not dataset.allows(currency, Use.FILE):
                raise ReportingRefused(f"{currency!r} is not marked for files")
            into = columns if columns else group_by
            if currency not in into:
                into.append(currency)
    apart = shape.kept_apart
    if apart and (apart not in types or not dataset.allows(apart, Use.FILE)):
        raise ReportingRefused("lines are kept apart by a column of this dataset")
    return ReportShape(
        dataset.code,
        checked_filters(dataset, viewer, shape.filters),
        tuple(group_by),
        tuple(shape.totals),
        tuple(columns),
        shape.by_date,
        apart,
        shape.apart_beside if apart else (),
    )


def _line_key(shape: ReportShape, row: Mapping[str, object]) -> tuple[str, ...]:
    held = (shape.apart,) if shape.apart else ()
    return tuple(cell_text(row[name]) for name in (*held, *shape.group_by))


def _lines(
    shape: ReportShape, groups: Mapping[tuple[str, ...], "_Sums"]
) -> tuple[tuple[str, ...], ...]:
    """In the order of what is shown; what only keeps lines apart is left out."""
    skip = 1 if shape.apart else 0
    ordered = sorted(groups.items(), key=lambda item: (item[0][skip:], item[0]))
    return tuple((*key[skip:], *sums.cells()) for key, sums in ordered)


class _Sums:
    def __init__(self, totals: Sequence[Total]) -> None:
        self.count = 0
        self.values: list[Decimal | None] = [None] * len(totals)

    def add(self, totals: Sequence[Total], row: Mapping[str, object]) -> None:
        self.count += 1
        for index, total in enumerate(totals):
            raw = row[total.column]
            if raw is None or raw == "":
                continue
            if isinstance(raw, float | bool):
                raise ReportingRefused(f"{total.column!r} is not an exact number")
            try:
                value = Decimal(str(raw))
            except InvalidOperation:
                raise ReportingRefused(f"{total.column!r} is not a number") from None
            current = self.values[index]
            if current is None:
                self.values[index] = value
            elif total.operation == "sum":
                self.values[index] = current + value
            elif total.operation == "min":
                self.values[index] = min(current, value)
            else:
                self.values[index] = max(current, value)

    def cells(self) -> tuple[str, ...]:
        return (str(self.count), *(cell_text(value) for value in self.values))


def _setting(db: Session, scope: TenantScope, spec: SettingSpec[int]) -> int:
    value = resolve_value(db, spec.domain, spec.key, tenant_id=scope.tenant_id)
    return int(str(value))


def cut_by(dataset: Dataset, shape: ReportShape) -> str:
    """The date filter a period cuts by for this shape; empty for none. A shape
    may name a field its list cannot filter yet: it then has no period."""
    offered = shape.by_date in {item.name for item in dataset.filters}
    return shape.by_date if offered else ""


def on_dates(
    dataset: Dataset,
    shape: ReportShape,
    period: tuple[date, date] | None,
    today: date,
) -> tuple[dict[str, str], tuple[date, date] | None, tuple[date, date] | None]:
    """``(filters, the period asked of the list, the period shown)``. A shape
    cut by a date field asks for its days as a filter, and without a chosen
    period shows this month so far."""
    filters = dict(shape.filters)
    cut = cut_by(dataset, shape)
    if cut and period is None:
        period = (today.replace(day=1), today)
    if period is None:
        return filters, None, None
    if period[0] > period[1]:
        raise ReportingRefused("the period ends before it starts")
    if cut:
        filters[cut] = f"{period[0].isoformat()}..{period[1].isoformat()}"
        return filters, None, period
    if not dataset.dated:
        raise ReportingRefused(f"{dataset.code} cannot be cut by date")
    return filters, period, period


@private_reads.gathered()
def _figures(
    db: Session,
    scope: TenantScope,
    viewer: Viewer,
    dataset: Dataset,
    shape: ReportShape,
    period: tuple[date, date] | None,
    now: datetime,
) -> Figures:
    # A day is a day in the app's time zone, on this road as on the exports'.
    zone = app_zone(db, scope.tenant_id)
    filters, asked, shown = on_dates(
        dataset, shape, period, now.astimezone(zone).date()
    )
    filters = checked_filters(dataset, viewer, filters)
    start, end = asked or (None, None)
    currencies = tuple(
        dict.fromkeys(
            dataset.currencies[total.column]
            for total in shape.totals
            if total.column in dataset.currencies
        )
    )
    wanted = (
        tuple(
            dict.fromkeys(
                (
                    *shape.columns,
                    *shape.group_by,
                    *((shape.apart,) if shape.apart else ()),
                    *(total.column for total in shape.totals),
                )
            )
        )
        or tuple(
            name
            for name in own_columns(dataset, viewer)
            if name == dataset.key or dataset.allows(name, Use.FILE)
        )[:1]
    )
    largest = _setting(db, scope, MAX_RECORDS)
    most_groups = _setting(db, scope, MAX_GROUPS)
    query = DatasetQuery(
        viewer,
        wanted,
        filters,
        None,
        PAGE,
        start,
        end,
        zone=zone,
        road=Use.FILE,
    )
    if dataset.reader.count(db, scope, query) > largest:
        raise ReportingRefused(
            f"more than {largest} records; narrow the filters or the period"
        )
    groups: dict[tuple[str, ...], _Sums] = {}
    overall: dict[tuple[str, ...], _Sums] = {}
    seen, after = 0, None
    listed: list[tuple[str, ...]] = []
    while True:
        page = dataset.reader.page(
            db,
            scope,
            replace(query, after=after),
        )
        for row in page.rows:
            seen += 1
            if seen > largest:
                raise ReportingRefused("the records changed while reading; ask again")
            missing = [name for name in wanted if name not in row]
            if missing:
                raise ReportingRefused(f"{dataset.code} gave no {missing[0]!r}")
            if shape.columns:
                if len(listed) >= most_groups:
                    raise ReportingRefused(f"more than {most_groups} lines")
                listed.append(tuple(cell_text(row[name]) for name in shape.columns))
            key = _line_key(shape, row)
            if key not in groups:
                if len(groups) >= most_groups:
                    raise ReportingRefused(f"more than {most_groups} lines")
                groups[key] = _Sums(shape.totals)
            groups[key].add(shape.totals, row)
            money = tuple(cell_text(row[name]) for name in currencies)
            overall.setdefault(money, _Sums(shape.totals)).add(shape.totals, row)
        if page.next is None:
            break
        if page.next == after or not page.rows:
            raise ReportingRefused(f"{dataset.code} does not page forward")
        after = page.next
    names = ("count", *(total.name for total in shape.totals))
    return Figures(
        columns=shape.columns or (*shape.group_by, *names),
        rows=tuple(listed) if shape.columns else _lines(shape, groups),
        total_columns=(*currencies, *names),
        totals=tuple((*key, *sums.cells()) for key, sums in sorted(overall.items())),
        record_count=seen,
        as_of=now,
        period_start=shown[0] if shown else None,
        period_end=shown[1] if shown else None,
    )


def run_report(
    db: Session,
    *,
    scope: TenantScope,
    viewer: Viewer,
    shape: ReportShape,
    now: datetime,
    period: tuple[date, date] | None = None,
) -> Figures:
    """Figures worked out now, from the records this person may see."""
    require_account(db, scope, viewer)
    dataset = _dataset(viewer, shape.dataset)
    checked = _checked(dataset, viewer, _theirs(dataset, viewer, shape))
    return _figures(db, scope, viewer, dataset, checked, period, now)


# ── saved views ─────────────────────────────────────────────────────────────


def _stored(shape: ReportShape) -> dict[str, Any]:
    return {
        "dataset": shape.dataset,
        "filters": dict(shape.filters),
        "group_by": list(shape.group_by),
        "columns": list(shape.columns),
        "totals": [[total.column, total.operation] for total in shape.totals],
        "by_date": shape.by_date,
        "apart": shape.apart,
        "apart_beside": list(shape.apart_beside),
    }


def _shape(data: Mapping[str, Any]) -> ReportShape:
    return ReportShape(
        data["dataset"],
        dict(data["filters"]),
        tuple(data["group_by"]),
        tuple(Total(column, operation) for column, operation in data["totals"]),
        tuple(data.get("columns", ())),
        data.get("by_date", ""),
        data.get("apart", ""),
        tuple(data.get("apart_beside", ())),
    )


def _info(row: SavedView, left: bool = False) -> SavedViewInfo:
    return SavedViewInfo(
        row.id,
        row.name,
        row.owner_id,
        row.shared,
        _shape(row.shape),
        tuple(row.shared_roles or ()),
        row.dashboard or "",
        left,
    )


def roles_of(db: Session, tenant_id: UUID, person_id: UUID) -> frozenset[str]:
    """The role codes this person holds now."""
    return frozenset(
        db.scalars(
            select(Role.slug)
            .join(
                PartyRoleGrant,
                (PartyRoleGrant.role_id == Role.id)
                & (PartyRoleGrant.tenant_id == Role.tenant_id),
            )
            .where(Role.tenant_id == tenant_id, PartyRoleGrant.party_id == person_id)
        )
    )


def visible_to(row: SavedView, person_id: UUID, roles: frozenset[str]) -> bool:
    """One's own, shared with everybody, or with a role one holds. What a report
    then shows is still only what this person may see."""
    return (
        row.owner_id == person_id
        or row.shared
        or bool(roles.intersection(row.shared_roles or ()))
    )


def _audit(
    db: Session,
    scope: TenantScope,
    viewer: Viewer,
    action: str,
    entity_id: UUID,
    details: dict[str, object],
) -> None:
    write_audit_event(
        db,
        tenant_id=scope.tenant_id,
        actor_type="user",
        actor_id=str(viewer.person_id),
        action=action,
        entity_type="reporting.report",
        entity_id=str(entity_id),
        details=details,
    )


def _own_view(
    db: Session, scope: TenantScope, viewer: Viewer, view_id: UUID
) -> SavedView:
    row = db.scalar(
        select(SavedView).where(
            SavedView.tenant_id == scope.tenant_id,
            SavedView.id == view_id,
            SavedView.owner_id == viewer.person_id,
        )
    )
    if row is None:
        raise ReportingNotFound("no saved view of yours has that id")
    return row


def save_view(
    db: Session,
    *,
    scope: TenantScope,
    viewer: Viewer,
    name: str,
    shape: ReportShape,
    shared: bool = False,
    shared_roles: Sequence[str] = (),
    dashboard: str = "",
    view_id: UUID | None = None,
) -> SavedViewInfo:
    """Create a view, or change one of your own."""
    require_account(db, scope, viewer)
    name = name.strip()
    if not 1 <= len(name) <= 120:
        raise ReportingRefused("a view needs a name of 1 to 120 characters")
    dataset = _dataset(viewer, shape.dataset)
    checked = _checked(dataset, viewer, shape)
    wanted = sorted({role.strip() for role in shared_roles if role.strip()})
    if (shared or wanted) and not viewer.holds(SHARE):
        raise ReportingRefused("you may not share a view")
    if wanted:
        known = set(
            db.scalars(select(Role.slug).where(Role.tenant_id == scope.tenant_id))
        )
        if not set(wanted) <= known:
            raise ReportingRefused("share with roles that exist")
    board = dashboard.strip()
    if len(board) > 80:
        raise ReportingRefused("a dashboard name is at most 80 characters")
    if view_id is None:
        row = SavedView(
            id=uuid4(), tenant_id=scope.tenant_id, owner_id=viewer.person_id
        )
        db.add(row)
    else:
        row = _own_view(db, scope, viewer, view_id)
    row.name, row.shared, row.shape = name, shared, _stored(checked)
    row.shared_roles, row.dashboard = wanted, board or None
    db.flush()
    _audit(
        db,
        scope,
        viewer,
        VIEW_SAVED,
        row.id,
        {"dataset": dataset.code, "shared": shared, "shared_roles": wanted},
    )
    return _info(row)


def saved_views(
    db: Session, *, scope: TenantScope, viewer: Viewer
) -> tuple[SavedViewInfo, ...]:
    """Your views and the shared ones, over datasets you may see; who may share
    reports also sees those whose owner has left."""
    require_account(db, scope, viewer)
    rows = db.scalars(
        select(SavedView)
        .where(SavedView.tenant_id == scope.tenant_id)
        .order_by(SavedView.name, SavedView.id)
    )
    held = roles_of(db, scope.tenant_id, viewer.person_id)
    rows = list(rows)
    gone = _left(db, scope, {row.owner_id for row in rows})
    found = []
    for row in rows:
        left = row.owner_id in gone
        if not (
            visible_to(row, viewer.person_id, held) or (left and viewer.holds(SHARE))
        ):
            continue
        dataset = find_dataset(row.shape["dataset"], viewer)
        if dataset is not None and viewer.holds(dataset.permission):
            found.append(_info(row, left))
    return tuple(found)


#: Where the owner of a person's record says who has left for good: a
#: ``Partner`` whose target is ``(db, tenant_id, ids) -> set of ids``.
LEFT_POINT: Final = "reporting.left_for_good"


def _left(db: Session, scope: TenantScope, ids: set[UUID]) -> set[UUID]:
    """Of these owners, who has left for good: no working account, and either
    their record was removed or its owner's final step says so. An account that
    is only switched off says nothing."""
    idle = ids - set(db.scalars(accounts(scope))) if ids else set()
    if not idle:
        return set()
    kept = set(
        db.scalars(
            select(Party.id).where(
                Party.tenant_id == scope.tenant_id, Party.id.in_(idle)
            )
        )
    )
    try:
        sources = active_contributions(LEFT_POINT)
    except ContributionError:
        sources = ()
    said: set[UUID] = set()
    for source in sources:
        said |= source.target(db, scope.tenant_id, sorted(kept, key=str))  # type: ignore[attr-defined]
    return (idle - kept) | (said & idle)


def forget_removed_owners(db: Session, *, scope: TenantScope, now: datetime) -> int:
    """Expire the exports of removed accounts; how many. Their saved reports,
    who reads them and their schedules stay: who may share reports sees them as
    their owner's who has left, and deletes what is no longer wanted."""
    cut = db.execute(
        update(ExportRecord)
        .where(
            ExportRecord.tenant_id == scope.tenant_id,
            ExportRecord.requested_by.not_in(accounts(scope)),
            ExportRecord.expires_at > now,
        )
        .values(expires_at=now)
    ).rowcount
    db.flush()
    return int(cut)


def run_view_cleanup(session: Session, scope: TenantScope, run_context: Any) -> Any:
    """Job handler. ``JobOutcome`` belongs to the runner, which is not imported."""
    cut = forget_removed_owners(session, scope=scope, now=run_context.started_at)
    outcome = sys.modules[type(run_context).__module__].JobOutcome
    return outcome(detail=f"expired {cut}", counters={"expired": cut})


JOBS: Final = (
    JobSpec(
        code="view_cleanup",
        handler="dotmac_reporting.figures:run_view_cleanup",
        plane="tenant",
        interval_seconds=86400,
        description="Expire the exports of removed accounts.",
    ),
)


def person_names(
    db: Session, *, scope: TenantScope, ids: Sequence[UUID]
) -> dict[UUID, str]:
    """Display names for a list of people; a removed account has none."""
    rows = db.execute(
        select(Party.id, Party.display_name).where(
            Party.tenant_id == scope.tenant_id, Party.id.in_(set(ids))
        )
    )
    return dict(rows.tuples().all())


def delete_view(
    db: Session, *, scope: TenantScope, viewer: Viewer, view_id: UUID
) -> None:
    """Delete one of your views, or with the right to share one whose owner has
    left. Figures already closed from it remain."""
    require_account(db, scope, viewer)
    left = None
    if viewer.holds(SHARE):
        other = db.scalar(
            select(SavedView).where(
                SavedView.tenant_id == scope.tenant_id, SavedView.id == view_id
            )
        )
        if other is not None and _left(db, scope, {other.owner_id}):
            left = other
    row = left or _own_view(db, scope, viewer, view_id)
    _audit(db, scope, viewer, VIEW_DELETED, row.id, {})
    db.delete(row)
    db.flush()


# ── closed periods ──────────────────────────────────────────────────────────


def _named(
    db: Session, scope: TenantScope, viewer: Viewer, ref: str
) -> tuple[str, ReportShape]:
    """``report:<code>`` or ``view:<id>`` to its title and shape."""
    kind, _, key = ref.partition(":")
    if kind == "report":
        for definition in reports_for(viewer):
            if definition.code == key:
                return definition.label, definition.shape
    elif kind == "view":
        for view in saved_views(db, scope=scope, viewer=viewer):
            if view.ref == ref:
                return view.name, view.shape
    raise ReportingNotFound("no report of that name is available to you")


def _whole(viewer: Viewer, dataset: Dataset) -> bool:
    return dataset.sees_all is not None and viewer.holds(dataset.sees_all)


def _closed_row(
    db: Session, scope: TenantScope, ref: str, start: date, end: date
) -> PeriodClose | None:
    return db.scalar(
        select(PeriodClose)
        .where(
            PeriodClose.tenant_id == scope.tenant_id,
            PeriodClose.report_ref == ref,
            PeriodClose.period_start == start,
            PeriodClose.period_end == end,
        )
        .order_by(PeriodClose.number.desc())
        .limit(1)
    )


def _from_close(row: PeriodClose) -> Figures:
    data = row.figures
    return Figures(
        columns=tuple(data["columns"]),
        rows=tuple(tuple(line) for line in data["rows"]),
        total_columns=tuple(data["total_columns"]),
        totals=tuple(tuple(line) for line in data["totals"]),
        record_count=data["record_count"],
        as_of=row.closed_at,
        period_start=row.period_start,
        period_end=row.period_end,
        closed_at=row.closed_at,
    )


def close_period(
    db: Session,
    *,
    scope: TenantScope,
    viewer: Viewer,
    ref: str,
    period_start: date,
    period_end: date,
    now: datetime,
    again: bool = False,
) -> Figures:
    """Store a finished period's figures. ``now`` is the organisation's time.
    ``again``: another copy beside the ones there are; none is changed."""
    require_account(db, scope, viewer)
    title, shape = _named(db, scope, viewer, ref)
    dataset = _dataset(viewer, shape.dataset)
    if not viewer.holds(CLOSE) or not _whole(viewer, dataset):
        raise ReportingRefused("you may not close periods of this report")
    if period_end >= company_day(db, scope.tenant_id, now):
        raise ReportingRefused("only a finished period can be closed")
    last = _closed_row(db, scope, ref, period_start, period_end)
    if last is not None and not again:
        raise ReportingConflict("that period is already closed")
    checked = _checked(dataset, viewer, _theirs(dataset, viewer, shape))
    figures = _figures(
        db, scope, viewer, dataset, checked, (period_start, period_end), now
    )
    data = {
        "columns": figures.columns,
        "rows": figures.rows,
        "total_columns": figures.total_columns,
        "totals": figures.totals,
        "record_count": figures.record_count,
    }
    row = PeriodClose(
        id=uuid4(),
        tenant_id=scope.tenant_id,
        report_ref=ref,
        title=title,
        dataset_code=dataset.code,
        period_start=period_start,
        period_end=period_end,
        shape=_stored(checked),
        figures=data,
        sha256=hashlib.sha256(
            json.dumps(data, sort_keys=True).encode("utf-8")
        ).hexdigest(),
        closed_by=viewer.person_id,
        closed_at=now,
        number=1 if last is None else last.number + 1,
        declared_as=_fingerprint(dataset, checked),
        zone=str(now.tzinfo or "")[:64],
    )
    db.add(row)
    try:
        db.flush()
    except IntegrityError:
        raise ReportingConflict("that period is already closed") from None
    _audit(
        db,
        scope,
        viewer,
        PERIOD_CLOSED,
        row.id,
        {
            "report": ref,
            "period_start": period_start.isoformat(),
            "period_end": period_end.isoformat(),
            "sha256": row.sha256,
        },
    )
    return _from_close(row)


def _fingerprint(dataset: Dataset, shape: ReportShape) -> str:
    """Of what was asked for and the columns it was asked of."""
    used = {
        *shape.columns,
        *shape.group_by,
        *((shape.kept_apart,) if shape.kept_apart else ()),
        *(total.column for total in shape.totals),
    }
    asked = _stored(shape) | {
        "of": sorted(
            [column.name, str(column.type)]
            for column in dataset.columns
            if column.name in used
        )
    }
    return hashlib.sha256(json.dumps(asked, sort_keys=True).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class ClosedPeriod:
    ref: str
    title: str
    dataset_code: str
    #: The filters, grouping and totals the figures were closed with.
    shape: ReportShape
    figures: Figures
    id: UUID | None = None
    number: int = 1
    made_by: UUID | None = None
    declared_as: str = ""
    zone: str = ""


def _closed_info(row: PeriodClose) -> ClosedPeriod:
    return ClosedPeriod(
        row.report_ref,
        row.title,
        row.dataset_code,
        _shape(row.shape),
        _from_close(row),
        row.id,
        row.number,
        row.closed_by,
        row.declared_as,
        row.zone,
    )


def _reads_closed(viewer: Viewer, row: PeriodClose) -> bool:
    """The whole of the dataset, and every column the figures are made of."""
    dataset = find_dataset(row.dataset_code, viewer)
    if dataset is None or not viewer.holds(dataset.permission):
        return False
    shape = _shape(row.shape)
    seen = own_columns(dataset, viewer)
    declared = {column.name for column in dataset.columns}
    used = {
        *shape.columns,
        *shape.group_by,
        *((shape.kept_apart,) if shape.kept_apart else ()),
        *(total.column for total in shape.totals),
    }
    return (
        _whole(viewer, dataset)
        and (used & declared) <= set(seen)
        # A field that lost its mark takes the stored figures of it along.
        and all(dataset.allows(name, Use.FILE) for name in used & declared)
        and all(
            may_filter(dataset, viewer, name)
            for name in (*shape.filters, cut_by(dataset, shape))
            if name
        )
    )


def closed_period(
    db: Session,
    *,
    scope: TenantScope,
    viewer: Viewer,
    ref: str,
    period_start: date,
    period_end: date,
) -> ClosedPeriod | None:
    """One stored period, if this person may see the whole of its dataset."""
    require_account(db, scope, viewer)
    row = _closed_row(db, scope, ref, period_start, period_end)
    if row is None or not _reads_closed(viewer, row):
        return None
    return _closed_info(row)


def closed_periods(
    db: Session, *, scope: TenantScope, viewer: Viewer, limit: int = 100
) -> tuple[ClosedPeriod, ...]:
    require_account(db, scope, viewer)
    rows = db.scalars(
        select(PeriodClose)
        .where(PeriodClose.tenant_id == scope.tenant_id)
        .order_by(PeriodClose.period_end.desc(), PeriodClose.title, PeriodClose.id)
    )
    found = []
    for row in rows:
        if _reads_closed(viewer, row):
            found.append(_closed_info(row))
            if len(found) == limit:
                break
    return tuple(found)


def copies(
    db: Session,
    *,
    scope: TenantScope,
    viewer: Viewer,
    ref: str,
    period_start: date,
    period_end: date,
) -> tuple[ClosedPeriod, ...]:
    """Every copy of one period this person may see, the first one first."""
    require_account(db, scope, viewer)
    rows = db.scalars(
        select(PeriodClose)
        .where(
            PeriodClose.tenant_id == scope.tenant_id,
            PeriodClose.report_ref == ref,
            PeriodClose.period_start == period_start,
            PeriodClose.period_end == period_end,
        )
        .order_by(PeriodClose.number)
    )
    return tuple(_closed_info(row) for row in rows if _reads_closed(viewer, row))


def differences(before: Figures, after: Figures) -> tuple[tuple[Any, ...], ...]:
    """Lines only one of two copies has: ``("-", *line)`` of the earlier one,
    ``("+", *line)`` of the later one."""
    gone = Counter(before.rows) - Counter(after.rows)
    new = Counter(after.rows) - Counter(before.rows)
    return tuple(("-", *line) for line in gone.elements()) + tuple(
        ("+", *line) for line in new.elements()
    )


def signature(
    db: Session, *, scope: TenantScope, close_id: UUID
) -> PeriodCloseSignature | None:
    """Who signed this copy; ask only for a copy the person may read."""
    return db.scalar(
        select(PeriodCloseSignature).where(
            PeriodCloseSignature.tenant_id == scope.tenant_id,
            PeriodCloseSignature.close_id == close_id,
        )
    )


def sign_period(
    db: Session, *, scope: TenantScope, viewer: Viewer, close_id: UUID, now: datetime
) -> None:
    require_account(db, scope, viewer)
    row = db.scalar(
        select(PeriodClose).where(
            PeriodClose.tenant_id == scope.tenant_id, PeriodClose.id == close_id
        )
    )
    if row is None or not _reads_closed(viewer, row):
        raise ReportingNotFound("no report of that name is available to you")
    if not viewer.holds(SIGN):
        raise ReportingRefused("you may not sign off a period")
    if row.closed_by == viewer.person_id and resolve(
        db, SIGN_NOT_MAKER, tenant_id=scope.tenant_id
    ):
        raise ReportingRefused("somebody else signs off a copy you kept")
    if signature(db, scope=scope, close_id=close_id) is not None:
        raise ReportingConflict("that copy is already signed off")
    db.add(
        PeriodCloseSignature(
            id=uuid4(),
            tenant_id=scope.tenant_id,
            close_id=close_id,
            signed_by=viewer.person_id,
            signed_at=now,
        )
    )
    try:
        db.flush()
    except IntegrityError:
        raise ReportingConflict("that copy is already signed off") from None
    _audit(db, scope, viewer, PERIOD_SIGNED, row.id, {"sha256": row.sha256})


def signed_copy(
    db: Session, *, scope: TenantScope, viewer: Viewer, close_id: UUID
) -> ClosedPeriod:
    """A kept copy this person may read and somebody signed off."""
    require_account(db, scope, viewer)
    row = db.scalar(
        select(PeriodClose).where(
            PeriodClose.tenant_id == scope.tenant_id, PeriodClose.id == close_id
        )
    )
    if row is None or not _reads_closed(viewer, row):
        raise ReportingNotFound("no copy of that name is available to you")
    if signature(db, scope=scope, close_id=close_id) is None:
        raise ReportingRefused("that copy is not signed off")
    return _closed_info(row)


def same_as_kept(
    db: Session,
    *,
    scope: TenantScope,
    viewer: Viewer,
    kept: ClosedPeriod,
    now: datetime,
) -> bool:
    """Whether the records still give the figures of the copy."""
    dataset = _dataset(viewer, kept.dataset_code)
    start, end = kept.figures.period_start, kept.figures.period_end
    assert start is not None and end is not None  # a copy is of a period
    found = _figures(
        db,
        scope,
        viewer,
        dataset,
        _checked(dataset, viewer, kept.shape),
        (start, end),
        now,
    )

    def lines(rows: Sequence[Sequence[object]]) -> list[str]:
        return sorted(json.dumps([str(cell) for cell in row]) for row in rows)

    return found.record_count == kept.figures.record_count and all(
        lines(a) == lines(b)
        for a, b in (
            (found.rows, kept.figures.rows),
            (found.totals, kept.figures.totals),
        )
    )


PERIOD_STATES_POINT: Final = "reporting.period_states"


def reopened_since(
    db: Session, *, scope: TenantScope, kept: ClosedPeriod
) -> datetime | None:
    """When the copy's figures last changed after it was kept: posted to, or
    a month of them reopened.
    A contributor's ``target.reopened_at(db, tenant_id, first, last, dataset)``."""
    start, end = kept.figures.period_start, kept.figures.period_end
    made = kept.figures.closed_at
    if start is None or end is None or made is None:
        return None
    found = [
        when
        for part in active_contributions(PERIOD_STATES_POINT)
        if (
            when := part.target.reopened_at(  # type: ignore[attr-defined]
                db, scope.tenant_id, start, end, kept.dataset_code
            )
        )
        and when > made
    ]
    return max(found, default=None)


def may_close(viewer: Viewer, dataset: Dataset, shape: ReportShape) -> bool:
    dated = dataset.dated or bool(cut_by(dataset, shape))
    return dated and viewer.holds(CLOSE) and _whole(viewer, dataset)


def period_figures(
    db: Session,
    *,
    scope: TenantScope,
    viewer: Viewer,
    ref: str,
    period_start: date,
    period_end: date,
    now: datetime,
) -> Figures:
    """The stored figures of a closed period, otherwise worked out now.

    Stored figures are read even if the view or definition has since changed or
    gone. Someone without ``sees_all`` gets live figures of their own records,
    marked as not closed.
    """
    require_account(db, scope, viewer)
    row = _closed_row(db, scope, ref, period_start, period_end)
    if row is not None:
        _dataset(viewer, row.dataset_code)
        if _reads_closed(viewer, row):
            return _from_close(row)
    _, shape = _named(db, scope, viewer, ref)
    return run_report(
        db,
        scope=scope,
        viewer=viewer,
        shape=shape,
        now=now,
        period=(period_start, period_end),
    )


__all__ = [
    "AUDIT_ACTIONS",
    "CLOSE",
    "ClosedPeriod",
    "JOBS",
    "Figures",
    "CHANGE_READY",
    "PERIOD_CLOSED",
    "PERIOD_SIGNED",
    "SIGN",
    "SIGN_NOT_MAKER",
    "copies",
    "differences",
    "sign_period",
    "signature",
    "signed_copy",
    "reopened_since",
    "PERIOD_STATES_POINT",
    "same_as_kept",
    "PERMISSIONS",
    "READ",
    "REPORTS_POINT",
    "Ready",
    "change_ready",
    "hide_ready",
    "ready_reports",
    "restore_ready",
    "ReportDefinition",
    "ReportShape",
    "SHARE",
    "SavedViewInfo",
    "Total",
    "VIEW_DELETED",
    "VIEW_SAVED",
    "close_period",
    "closed_period",
    "closed_periods",
    "delete_view",
    "forget_removed_owners",
    "may_close",
    "person_names",
    "period_figures",
    "reports_for",
    "roles_of",
    "run_report",
    "run_view_cleanup",
    "save_view",
    "saved_views",
    "visible_to",
]
