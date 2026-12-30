"""A period's figures for a regulator in one data object: each figure, how it
is counted, and what was left out. A duty's file is a layout made over it; a
person looks at the file, sends it themselves and records that.

Which figures is a setting naming measures. One that is not there, or that the
person making the file may not see, is a line saying so, never a nought.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import installed_datasets
from dotmac_kernel.dataset_query import QueryRefused
from dotmac_kernel.datasets import (
    ColumnType,
    Dataset,
    DatasetPage,
    DatasetQuery,
    SourceColumn,
    Viewer,
)
from dotmac_kernel.display import company_zone
from dotmac_kernel.measures import (
    MeasureRefused,
    may_read,
    measures,
    read,
)
from dotmac_kernel.report_declarations import LayoutExample
from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve
from sqlalchemy.orm import Session

from dotmac_compliance_reporting import headcount
from dotmac_compliance_reporting.definitions import PERIODS_READ
from dotmac_compliance_reporting.other_figures import READ, line_of
from dotmac_compliance_reporting.regulator_categories import (
    DATA_CODE,
    filed_as,
    in_force,
)

__all__ = ["DATA", "FIGURES", "LAYOUT", "rights_of"]

_CODE: Final = DATA_CODE

FIGURES: Final[SettingSpec[str]] = SettingSpec(
    domain=SettingDomain("compliance_reporting"),
    key="return.figures",
    value_type=SettingValueType("string"),
    default=(
        "subscriptions.customers_active, subscriptions.customers_entered_later, "
        "subscriptions.customers_no_service, subscriptions.customers_state_unknown, "
        "subscriptions.customers_paused_apart, "
        "subscriptions.customers_suspended_apart, "
        "subscriptions.customers_ordered, subscriptions.customers_ended, "
        "ticketing.complaints_received, ticketing.complaint_days_to_solve, "
        "ticketing.complaints_open_at_end"
    ),
    label="Figures in the regulator's file",
    description="The names of the measured figures, separated by commas, in order. "
    "application:name is another application's figure.",
)
register_specs([FIGURES])


#: The figures split by our kind of complaint.
_COMPLAINTS: Final = "ticketing.complaint"


def _rows(db: Session, tenant_id: UUID, query: DatasetQuery) -> list[dict[str, Any]]:
    return _read(db, tenant_id, query)[0]


def _read(
    db: Session, tenant_id: UUID, query: DatasetQuery
) -> tuple[list[dict[str, Any]], list[str]]:
    """The file's lines, and the figures that could not be read."""
    first, last = query.period_start, query.period_end
    today: date = query.moment.astimezone(query.zone).date()
    if first is None or last is None or last >= today:
        raise QueryRefused("the figures are for a period that is over: choose one")
    known = {measure.code: measure for measure in measures()}
    asked = str(resolve(db, FIGURES, tenant_id=tenant_id)).split(",")
    rows: list[dict[str, Any]] = []
    missing: list[str] = []
    # as it stood on the period's first day: a later version changes nothing
    categories = in_force(db, tenant_id, first)

    def add(label: str, how: str, part: str = "", value: object = None,
            left_out: str = "", currency: str | None = "") -> None:  # fmt: skip
        rows.append(
            {
                "id": f"{len(rows):05d}",
                "figure": label,
                "part": part,
                "value": "" if value is None else str(value),
                "currency": "" if value is None else currency or "",
                "how": how,
                "first": first,
                "last": last,
                "left_out": left_out,
            }
        )

    for code in filter(None, (one.strip() for one in asked)):
        source, colon, remote = code.partition(":")
        if code == headcount.MEASURE or (colon and remote == headcount.RESOURCE):
            label = f"{headcount.LABEL}, {source}" if colon else headcount.LABEL
            right = headcount.OTHER_READ if colon else headcount.OWN_READ
            found, why = [], "you may not see staff numbers"
            if query.viewer.holds(right):
                found, why = (
                    headcount.other_lines(
                        db, tenant_id, source, first, last, query.moment
                    )
                    if colon
                    else headcount.own_lines(db, tenant_id, first, last)
                )
            if why:
                add(label, "", left_out=why)
                missing.append(label)
            for one in found:
                how = f"From {source}." if colon else "Counted and confirmed."
                if one.earlier is not None:
                    how += f" Restated: it said {one.earlier} before."
                add(label, how, part=one.part, value=one.value)
            continue
        if colon:
            other, why = None, "you may not see figures of another application"
            if query.viewer.holds(READ):
                other, why = line_of(
                    db, tenant_id, source, remote, first, last, query.moment
                )
            if other is None:
                add(code, "", left_out=why)
                missing.append(code)
                continue
            how = f"{other.meaning or ''} From {source}."
            if other.earlier is not None:
                how += f" Restated: it said {other.earlier} before."
            add(other.label or code, how, value=other.value,
                left_out=other.left_out or "", currency=other.currency)  # fmt: skip
            if other.value is None:
                missing.append(str(other.label or code))
            continue
        measure = known.get(code)
        if measure is None:
            add(code, "", left_out="there is no such figure here")
            missing.append(code)
            continue
        split = measure.split_by[0] if measure.split_by else ""
        try:
            reading = read(
                db,
                tenant_id,
                query.viewer,
                code,
                first=first,
                last=last,
                zone=query.zone,
                split=split,
            )
        except MeasureRefused as refused:
            add(measure.label, measure.meaning, left_out=str(refused))
            missing.append(str(measure.label))
            continue
        counted = reading.value
        if counted is None and measure.operation == "count":
            counted = 0
        why = "" if counted is not None else "nothing to measure"
        if counted is None and len(reading.amounts) > 1:  # never added together
            why = "in more than one currency"
            missing.append(str(measure.label))
        add(measure.label, measure.meaning, value=counted, left_out=why,
            currency=reading.currency)  # fmt: skip
        if categories and split == "kind" and code.startswith(_COMPLAINTS):
            for part, figure, unmapped in filed_as(
                categories, reading.parts, measure.operation
            ):
                how = measure.meaning
                if unmapped:
                    how += f" No category from that day: {', '.join(unmapped)}."
                add(measure.label, how, part=part, value=figure)
            continue
        for one in reading.parts:
            add(measure.label, measure.meaning, part=one.value or "not said",
                value=one.figure, currency=one.currency)  # fmt: skip
    if (
        "value" in query.columns
        and "currency" not in query.columns
        and any(row["currency"] for row in rows)
    ):  # a layout copied before the column: said, never changed by itself
        add("Add the Currency column to this layout: its amounts have none.", "")
        missing.append("the currency of its amounts (add the Currency column)")
    if not rows:
        missing.append("every figure: none is chosen")
    return rows, missing


def without_amounts(
    db: Session,
    tenant_id: UUID,
    viewer: Viewer,
    *,
    first: date,
    last: date,
    now: datetime,
    columns: tuple[str, ...] = (),
) -> bool:
    """Whether this person's file of the period holds no amount: every chosen
    figure is staff numbers or a measure of ours whose unit isn't money, and no
    line names a currency. Another application's figure says no unit, so it may
    be an amount; so does a figure that isn't here."""
    known = {measure.code: measure for measure in measures()}
    asked = str(resolve(db, FIGURES, tenant_id=tenant_id)).split(",")
    chosen = [one.strip() for one in asked if one.strip()]
    for code in chosen:
        source, colon, remote = code.partition(":")
        if code == headcount.MEASURE or (colon and remote == headcount.RESOURCE):
            continue
        measure = known.get(code)
        if colon or measure is None or measure.unit == "money":
            return False
    query = DatasetQuery(
        viewer,
        columns or ("id",),
        {},
        None,
        1,
        first,
        last,
        moment=now,
        zone=company_zone(db, tenant_id),
    )
    return bool(chosen) and not any(r["currency"] for r in _rows(db, tenant_id, query))


def holes(
    db: Session,
    tenant_id: UUID,
    viewer: Viewer,
    *,
    first: date,
    last: date,
    now: datetime,
    columns: tuple[str, ...] = (),
) -> tuple[str, ...]:
    """The chosen figures this person's file of the period would be without. A
    figure with nothing to measure is an answer, not a hole."""
    query = DatasetQuery(
        viewer,
        columns or ("id",),
        {},
        None,
        1,
        first,
        last,
        moment=now,
        zone=company_zone(db, tenant_id),
    )
    return tuple(_read(db, tenant_id, query)[1])


def rights_of(db: Session, tenant_id: UUID, viewer: Viewer) -> tuple[str, ...]:
    """The rights of the chosen figures this person's file holds, asked of
    whoever opens it: for a measure of ours its data's own right and, where its
    data says who sees everybody's, that one too. A figure this person may not
    see is not in the file and adds none."""
    known = {measure.code: measure for measure in measures()}
    asked = str(resolve(db, FIGURES, tenant_id=tenant_id)).split(",")
    rights: set[str] = set()
    for code in filter(None, (one.strip() for one in asked)):
        source, colon, remote = code.partition(":")
        if code == headcount.MEASURE or (colon and remote == headcount.RESOURCE):
            right = headcount.OTHER_READ if colon else headcount.OWN_READ
        elif colon:
            right = READ
        else:
            measure = known.get(code)
            if measure is None or not may_read(measure, viewer, own=False):
                continue
            data = next(d for d in installed_datasets() if d.code == measure.dataset)
            rights.update(filter(None, (data.permission, data.sees_all)))
            continue
        if viewer.holds(right):
            rights.add(right)
    return tuple(sorted(rights))


class _Reader:
    def count(self, db: Session, scope: TenantScope, query: DatasetQuery) -> int:
        return len(_rows(db, scope.tenant_id, query))

    def page(self, db: Session, scope: TenantScope, query: DatasetQuery) -> DatasetPage:
        found = _rows(db, scope.tenant_id, query)
        if query.after is not None:
            found = [row for row in found if row["id"] > query.after]
        rows = found[: query.limit]
        more = len(found) > query.limit
        return DatasetPage(rows, rows[-1]["id"] if more else None)


_COLUMNS: Final = (
    ("figure", "Figure", ColumnType.TEXT),
    ("part", "Of which", ColumnType.TEXT),
    ("value", "Value", ColumnType.TEXT),
    ("currency", "Currency", ColumnType.TEXT),
    ("how", "How it is counted", ColumnType.TEXT),
    ("first", "From", ColumnType.DATE),
    ("last", "To", ColumnType.DATE),
    ("left_out", "Left out", ColumnType.TEXT),
)

DATA: Final = Dataset(
    code=_CODE,
    label="Figures for a regulator",
    permission=PERIODS_READ,
    export_permission="compliance_reporting.calendar.do",
    reader=_Reader(),
    key="id",
    order=("id",),
    dated=True,
    columns=(
        SourceColumn("id", label="Id"),
        *(SourceColumn(name, type=kind, label=label) for name, label, kind in _COLUMNS),
    ),
)

#: A start for the file: copy it and change it on the page.
LAYOUT: Final = LayoutExample(
    "compliance_reporting.regulator_return",
    "Figures for a regulator",
    _CODE,
    tuple(
        {"heading": label, "sources": [{"field": name}]}
        for name, label, _kind in _COLUMNS
    ),
)
