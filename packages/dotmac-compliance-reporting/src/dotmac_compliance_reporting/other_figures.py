"""Figures another application keeps, read through the integrator.

An application that receives them declares a flow whose ``apply`` is ``take``,
and says which of its connections are current (``SOURCES_POINT``). Nothing here
imports the integrator. ``line_of`` is what the regulator's file asks: the
figure of exactly the period, never one added up from others, and only from a
current connection; a connection that is off, replaced or behind leaves a hole.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.audit_record import write_fields
from dotmac_kernel.contributions import (
    ContributionError,
    Partner,
    active_contributions,
)
from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve
from sqlalchemy import select

from dotmac_compliance_reporting.models import OtherFigure

READ: Final = "compliance_reporting.other_figure.read"
#: ``Partner``s whose target has ``current(db, tenant_id, since)``: the
#: connections read at or after ``since``. None added: nothing is current.
SOURCES_POINT: Final = "compliance_reporting.other_figure_sources"
LAST_KNOWN: Final = (
    "last known only: its connection is off, replaced, stopped or not read lately"
)
MAX_HOURS: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("compliance_reporting"),
    key="figures.received_max_hours",
    value_type=SettingValueType("integer"),
    default=24,
    label="Hours a received figure stays current",
    description="Older than this since the last good read, another "
    "application's figure is not put in a file. Longer than the time between "
    "two reads.",
    min_value=1,
    max_value=744,
)
register_specs([MAX_HOURS])
_TEXTS: Final = (
    ("code", 120),
    ("label", 200),
    ("meaning", 600),
    ("value", 40),
    ("earlier", 40),
    ("currency", 3),
    ("left_out", 300),
)


def _given(sent: Any, name: str, kind: Any) -> Any:
    said = sent.get(name)
    return None if said is None else kind.fromisoformat(said)


def max_age(db: Any, tenant_id: UUID) -> timedelta:
    return timedelta(hours=int(resolve(db, MAX_HOURS, tenant_id=tenant_id)))


def _aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def take(db: Any, record: Any) -> None:
    said = record.payload
    if said.get("deleted"):
        raise ValueError("a row of the figures list is never removed")
    sent = said["record"]
    values: dict[str, Any] = {
        "source": str(said["source_application"])[:80],
        **{
            name: None if sent[name] is None else str(sent[name])[:size]
            for name, size in _TEXTS
        },
        "first": date.fromisoformat(sent["first"]),
        "last": date.fromisoformat(sent["last"]),
        "worked_out_at": _given(sent, "worked_out_at", datetime),
        "books_seen_to": _given(sent, "books_seen_to", date),
        "read_at": datetime.now(UTC),
        "last_known_on": None,
    }
    row = db.scalar(
        select(OtherFigure)
        .where(
            OtherFigure.tenant_id == record.tenant_id,
            OtherFigure.installation_id == record.installation_id,
            OtherFigure.other_id == str(said["id"]),
        )
        .with_for_update()
    )
    if row is None:
        db.add(
            OtherFigure(
                tenant_id=record.tenant_id,
                installation_id=record.installation_id,
                other_id=str(said["id"]),
                **values,
            )
        )
    else:
        write_fields(OtherFigure, row, values)
    db.flush()


def current(
    db: Any, tenant_id: UUID, now: datetime, point: str = SOURCES_POINT
) -> set[UUID]:
    """The connections whose lists of ``point`` count at ``now``."""
    try:
        added = active_contributions(point)
    except ContributionError:
        return set()
    found: set[UUID] = set()
    for entry in added:
        if isinstance(entry, Partner):
            source: Any = entry.target
            found |= source.current(db, tenant_id, now - max_age(db, tenant_id))
    return found


def line_of(
    db: Any,
    tenant_id: UUID,
    source: str,
    code: str,
    first: date,
    last: date,
    now: datetime,
) -> tuple[Any, str]:
    """That application's figure for that period as it says it now, or why
    there is none: ``(row, "")`` or ``(None, why)``."""
    rows = db.scalars(
        select(OtherFigure)
        .where(
            OtherFigure.tenant_id == tenant_id,
            OtherFigure.source == source,
            OtherFigure.code == code,
            OtherFigure.first == first,
            OtherFigure.last == last,
        )
        .order_by(OtherFigure.read_at.desc())
    ).all()
    if not rows:
        return None, "not received"
    on = current(db, tenant_id, now)
    usable = [row for row in rows if row.installation_id in on]
    if not usable:
        return None, LAST_KNOWN
    # final only when worked out after the period's end, and lately: a sender
    # whose job stands still is never final, however well its list is read
    oldest = now - max_age(db, tenant_id)
    fresh = [
        row
        for row in usable
        if row.worked_out_at is not None
        and row.books_seen_to is not None
        and row.books_seen_to > row.last
        and _aware(row.worked_out_at) >= oldest
    ]
    if not fresh:
        said = [_aware(row.worked_out_at) for row in usable if row.worked_out_at]
        since = f"{max(said).astimezone(UTC):%Y-%m-%d %H:%M} UTC" if said else ""
        return None, f"not up to date since {since or 'it was first received'}"
    if len({(row.value, row.currency, row.left_out) for row in fresh}) > 1:
        return None, "two connections say different figures"
    return fresh[0], ""


def mark_last_known(
    db: Any, tenant_id: UUID, on: set[UUID], model: Any = OtherFigure
) -> int:
    """For the list: rows of a connection that is not in ``on`` get the day
    they were last read; rows of one that is again lose it. How many changed."""
    changed = 0
    for row in db.scalars(select(model).where(model.tenant_id == tenant_id)):
        read = row.read_at
        day = None if row.installation_id in on or read is None else read.date()
        if row.last_known_on != day:
            row.last_known_on = day
            changed += 1
    db.flush()
    return changed


__all__ = [
    "LAST_KNOWN",
    "MAX_HOURS",
    "READ",
    "SOURCES_POINT",
    "current",
    "line_of",
    "mark_last_known",
    "take",
]
