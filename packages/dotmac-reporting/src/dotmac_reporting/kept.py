""" "Keep this": a report's figures for a period, as a file on the record of that
period, for example a closed month. Reporting keeps and signs nothing itself.

The module that owns such records contributes to ``reporting.kept_on`` a
``Partner`` whose target is ``(db, tenant_id, first_day, last_day) ->
[(record kind, record id, words)]``: the records that are exactly those days
and take files.

The figures then reach whoever may read that record, also who has no right to
the data. So only a report its owner marks ``keeps``, exactly as delivered,
without a line per person, by somebody who may take the data out in a file and
sees every record of it.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import date, datetime
from typing import Final
from uuid import UUID

from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.datasets import Dataset, Viewer
from dotmac_kernel.doctype_resource import Resource, all_resources, keep_staff_file
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Party
from dotmac_kernel.report_declarations import ReportShape
from sqlalchemy.orm import Session

from dotmac_reporting import figures
from dotmac_reporting.errors import ReportingRefused

KEPT_ON_POINT: Final = "reporting.kept_on"
_PERSONS: Final = ("party.", "people.")

Place = tuple[str, UUID, str]


def _resource(kind: str) -> Resource | None:
    return next((r for r in all_resources() if r.code == kind), None)


def per_person(dataset: Dataset, shape: ReportShape) -> bool:
    """Whether a line could be about one person: a personal field, a field that
    names a person, or one of a related record (not judged, so refused)."""
    columns = {column.name: column for column in dataset.columns}
    used = (*shape.columns, *shape.group_by, *(t.column for t in shape.totals))
    # lines kept apart by a person's id are about that person
    return bool(shape.kept_apart) or any(
        (column := columns.get(name)) is None
        or column.private
        or (column.record or "").startswith(_PERSONS)
        for name in used
    )


def may_keep(viewer: Viewer, ref: str, dataset: Dataset, shape: ReportShape) -> bool:
    code = ref.removeprefix("report:")
    return (
        code != ref
        and any(d.code == code and d.keeps for d in figures.reports_for(viewer))
        and dataset.export_permission is not None
        and viewer.holds(dataset.export_permission)
        and (dataset.sees_all is None or viewer.holds(dataset.sees_all))
        and not per_person(dataset, shape)
    )


def places(
    db: Session, tenant_id: UUID, viewer: Viewer, first: date, last: date
) -> Sequence[Place]:
    """The records these days can be kept on by this person."""
    try:
        sources = active_contributions(KEPT_ON_POINT)
    except ContributionError:
        return ()
    found: list[Place] = []
    for source in sources:
        for kind, record_id, words in source.target(db, tenant_id, first, last):  # type: ignore[attr-defined]
            item = _resource(kind)
            if item is not None and viewer.holds(item.model.__kind__.change):
                found.append((kind, record_id, words))
    return found


def keep(
    db: Session,
    tenant_id: UUID,
    viewer: Viewer,
    *,
    place: Place,
    content: bytes,
    title: str,
    now: datetime,
) -> None:
    kind, record_id, _ = place
    item = _resource(kind)
    if item is None:
        raise ReportingRefused("these figures can't be kept there")
    held = item.model.__kind__
    ctx = ListContext(
        db=db,
        tenant_id=tenant_id,
        actor=db.get(Party, viewer.person_id),
        actor_id=str(viewer.person_id),
        now=now,
        permissions=frozenset(c for c in (held.read, held.change) if viewer.holds(c)),
        audience=viewer.audience,
    )
    name = re.sub(r"[^\w .-]+", " ", title).strip()[:120]
    keep_staff_file(ctx, item, record_id, content, name)
