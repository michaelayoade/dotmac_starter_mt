"""Figures of ended periods that another application reads through the integrator.

A person with the right says which measured figure may leave; none does at
first. A job reads each as that person, with their rights at that moment, for
the last ended quarter and year (a setting), and again for every period already
said, so a figure that changed is said again with what it was; one that comes
back as it was says nothing more. Totals only: a
measure about a person or a team never leaves. A figure that cannot be given
goes with the reason, never as a nought. One that is no longer shared, its line
switched off or naming another figure now, is taken back: its value goes.
"""

from __future__ import annotations

import sys
import uuid
from collections.abc import Mapping
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.audit_record import acting_for, write_fields
from dotmac_kernel.datasets import STAFF, Viewer
from dotmac_kernel.deps import authorize_party
from dotmac_kernel.display import company_day, company_zone
from dotmac_kernel.exceptions import DomainError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.measures import MeasureRefused, measures, read
from dotmac_kernel.models import Tenant
from dotmac_kernel.person_now import person_now
from dotmac_kernel.resource_api import (
    ResourceDeclaration,
    ResourceScopes,
    publish_router,
)
from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve
from sqlalchemy import select

from dotmac_compliance_reporting.headcount import MEASURE as HEADCOUNT
from dotmac_compliance_reporting.models import FigureShare, FigureShared

RESOURCE: Final = "figures"
READ_SCOPE: Final = "compliance_reporting.figure_share.read"
_FIELDS: Final = (
    "code",
    "label",
    "meaning",
    "value",
    "earlier",
    "currency",
    "first",
    "last",
    "left_out",
    "worked_out_at",
    "books_seen_to",
)

PERIODS: Final[SettingSpec[str]] = SettingSpec(
    domain=SettingDomain("compliance_reporting"),
    key="share.periods",
    value_type=SettingValueType("string"),
    default="quarter, year",
    label="Periods of shared figures",
    description="month, quarter, year: the calendar periods said, once ended.",
)
DAYS_AFTER: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("compliance_reporting"),
    key="share.days_after",
    value_type=SettingValueType("integer"),
    default=5,
    label="Days after a period before its figures are said",
    description="The days after a period has ended.",
    min_value=0,
    max_value=90,
)
register_specs([PERIODS, DAYS_AFTER])

_MONTHS: Final = {"month": 1, "quarter": 3, "year": 12}
#: Written on every run, so that a job that stands still shows.
_STAMPS: Final = ("worked_out_at", "books_seen_to")
_TAKEN_BACK: Final = {
    "value": None,
    "currency": None,
    "left_out": "no longer shared",
}


def _said(row: Any) -> Mapping[str, Any]:
    said = {name: getattr(row, name) for name in _FIELDS}
    said["first"], said["last"] = row.first.isoformat(), row.last.isoformat()
    for name in ("worked_out_at", "books_seen_to"):
        said[name] = None if said[name] is None else said[name].isoformat()
    return said


DECLARATION: Final = ResourceDeclaration(
    name=RESOURCE,
    model=FigureShare,
    scopes=ResourceScopes(read=READ_SCOPE),
    serialize=_said,
    stamped_by_trigger=True,
    deleted_at_column=None,
)
router = publish_router(DECLARATION, fields=lambda db, principal: frozenset(_FIELDS))


def share(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """A new figure to share: it is read as the person who adds it."""
    ctx.db.add(
        FigureShared(
            id=record_id,
            tenant_id=ctx.tenant_id,
            shared_by=UUID(ctx.actor_id),
            **values,
        )
    )
    ctx.db.flush()


def change(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """Whoever changes it is who it is read as from now."""
    row: Any = ctx.db.get(FigureShared, record_id, with_for_update=True)
    write_fields(FigureShared, row, values)
    row.shared_by = UUID(ctx.actor_id)
    ctx.db.flush()


def ended(today: date, lengths: str, days_after: int) -> list[tuple[date, date]]:
    """The last calendar period of each asked length that ended long enough ago."""
    reached = today - timedelta(days=days_after)
    found = []
    for word in (one.strip() for one in lengths.split(",")):
        months = _MONTHS.get(word)
        if months is None:
            continue
        month = (reached.month - 1) // months * months + 1
        start = date(reached.year, month, 1)  # of the period not yet over
        last = start - timedelta(days=1)
        before = start.year * 12 + start.month - 1 - months
        found.append((date(before // 12, before % 12 + 1, 1), last))
    return found


def _figure(
    db: Any, tenant_id: UUID, viewer: Viewer, code: str, first: date, last: date
) -> dict[str, Any]:
    nothing: dict[str, Any] = {"value": None, "currency": None}
    measure = next((m for m in measures() if m.code == code), None)
    if measure is None:
        return {**nothing, "left_out": "there is no such figure here"}
    said = {"label": str(measure.label)[:200], "meaning": str(measure.meaning)[:600]}
    if code == HEADCOUNT:
        why = "staff numbers leave only by their own list, once confirmed"
        return {**said, **nothing, "left_out": why}
    if measure.person or measure.team:
        return {**said, **nothing, "left_out": "only totals of the company leave"}
    try:
        reading = read(
            db,
            tenant_id,
            viewer,
            code,
            first=first,
            last=last,
            zone=company_zone(db, tenant_id),
        )
    except (MeasureRefused, DomainError) as refused:
        return {**said, **nothing, "left_out": str(refused)[:300]}
    value = reading.value
    if value is None and measure.operation == "count":
        value = 0
    if value is None:
        why = "in more than one currency" if reading.amounts else "nothing booked"
        return {**said, **nothing, "left_out": why}
    return {
        **said,
        "value": str(value)[:40],
        "currency": reading.currency or None,
        "left_out": None,
    }


def _same(row: Any, value: str, currency: str | None) -> bool:
    return row.said_currency == currency and Decimal(row.said_value) == Decimal(value)


def _keep(
    db: Any, tenant_id: UUID, code: str, first: date, last: date, values: dict
) -> bool:
    """Write what differs. A figure is restated only where its value or its
    currency is not what was last said, however long it was without one in
    between; what it was then stands beside it while it has a value."""
    row_id = uuid.uuid5(tenant_id, f"figure_share:{code}:{first}:{last}")
    row = db.get(FigureShare, row_id, with_for_update=True)
    value, currency = values["value"], values["currency"]
    if row is None:
        db.add(
            FigureShare(
                id=row_id,
                tenant_id=tenant_id,
                code=code,
                first=first,
                last=last,
                said_value=value,
                said_currency=currency,
                **values,
            )
        )
        return True
    if value is not None:
        if row.said_value is not None and not _same(row, value, currency):
            row.said_earlier = row.said_value
            if row.said_currency != currency:
                was = f"{row.said_value} {row.said_currency or ''}"
                row.said_earlier = was.strip()[:40]
        row.said_value, row.said_currency = value, currency
    values = {**values, "earlier": None if value is None else row.said_earlier}
    differs = {k: v for k, v in values.items() if getattr(row, k) != v}
    write_fields(FigureShare, row, differs)
    return bool(set(differs) - set(_STAMPS))


def job(sessions: Any, scope: Any, run_context: Any) -> Any:
    outcome = sys.modules[type(run_context).__module__].JobOutcome
    tenant_id = scope.tenant_id
    moment = run_context.started_at
    with sessions.transaction() as db:
        zone = company_zone(db, tenant_id)
        today = company_day(db, tenant_id, moment)
        stamp = {
            "worked_out_at": run_context.started_at,
            "books_seen_to": run_context.started_at.astimezone(zone).date(),
        }
        asked = str(resolve(db, PERIODS, tenant_id=tenant_id))
        days = int(resolve(db, DAYS_AFTER, tenant_id=tenant_id))
        chosen = db.execute(
            select(
                FigureShared.id,
                FigureShared.figure,
                FigureShared.shared,
                FigureShared.shared_by,
            ).where(FigureShared.tenant_id == tenant_id)
        ).all()
        said = db.execute(
            select(FigureShare.code, FigureShare.first, FigureShare.last).where(
                FigureShare.tenant_id == tenant_id
            )
        ).all()
    changed = 0
    named = {code for _id, code, _on, _person in chosen}
    for code, first, last in said:
        if code not in named:  # its line names another figure now
            with sessions.transaction() as db:
                values = {**_TAKEN_BACK, **stamp}
                changed += _keep(db, tenant_id, code, first, last, values)
    for record_id, code, on, person in chosen:
        periods = set(ended(today, asked, days)) if on else set()
        periods |= {(first, last) for one, first, last in said if one == code}
        for first, last in sorted(periods):
            with sessions.transaction() as db:
                if not on or person is None:
                    values = {**_TAKEN_BACK, **stamp}
                    changed += _keep(db, tenant_id, code, first, last, values)
                    continue
                with acting_for(
                    db,
                    person_id=person,
                    audience=STAFF,
                    stored=record_id,
                    label=f"The shared figure {code}",
                    tenant_id=tenant_id,
                ):
                    values = _figure(
                        db, tenant_id, _viewer(db, tenant_id, person), code, first, last
                    )
                changed += _keep(db, tenant_id, code, first, last, {**values, **stamp})
    return outcome(counters={"figures": changed})


def _viewer(db: Any, tenant_id: UUID, person: UUID) -> Viewer:
    tenant = db.get(Tenant, tenant_id)
    party = person_now(db, tenant_id, person, STAFF)

    def holds(code: str) -> bool:
        return (
            tenant is not None
            and party is not None
            and authorize_party(db, tenant=tenant, party=party, code=code)
        )

    return Viewer(person, holds, STAFF)


__all__ = [
    "DAYS_AFTER",
    "DECLARATION",
    "PERIODS",
    "READ_SCOPE",
    "RESOURCE",
    "change",
    "ended",
    "job",
    "router",
    "share",
]
