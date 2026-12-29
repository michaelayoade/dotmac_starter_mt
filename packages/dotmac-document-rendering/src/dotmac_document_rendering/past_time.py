"""The papers past their keeping time, and the release of one of them."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.keeping_times import SET_RIGHT, hold_over, times_list
from dotmac_kernel.lists import (
    ActionRefused,
    ActionSpec,
    ListContext,
    ListSpec,
    SaidRefusal,
    VersionSpec,
    list_slot,
)
from dotmac_kernel.settings_resolver import resolve_value
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy import select

from dotmac_document_rendering.keeping import (
    disposal,
    months_before,
    series_code,
)
from dotmac_document_rendering.models import IssuedDocument
from dotmac_document_rendering.screens import (
    ISSUED,
    IssuedReader,
    _declared,
    _may_see,
    _uuid,
    router,
)

PAST_TIME: Final = "document_rendering.past_time"
RELEASE: Final = "document_rendering.issued.release"
RELEASED: Final = "document_rendering.issued.released"
#: The oldest ones shown at once.
_MOST: Final = 500
_BATCH: Final = 500

_NOT_LISTED = T(
    "document_rendering.refused.not_past",
    "This paper is not past its time, or something still keeps it",
)
#: A hold stops a paper it can't be told apart from; the list says which.
_HELD: Final = "A legal hold stands in the way: {}"
_CANNOT = T(
    "document_rendering.refused.no_removal",
    "Files cannot be removed here: purging of issued documents is off",
)


def past_time(
    ctx: ListContext, *, only: UUID | None = None
) -> list[tuple[IssuedDocument, int, str | None, frozenset[UUID] | None]]:
    """``(paper, months of its kind, hold in the way, whom it is about)``: past
    the time, seen by this person, and nothing needs or holds it. A paper a
    legal hold names is not here; one a hold stops because it can't be told
    whom it is about is, with that hold. Worked out at each asking."""
    removal = disposal()
    if removal is None:
        return []
    person = UUID(ctx.actor_id)
    found: list[tuple[IssuedDocument, int, str | None, frozenset[UUID] | None]] = []
    for code, access in _declared().items():
        keeping = access.keeping
        if keeping is None or not ctx.can(access.right):
            continue
        months = int(
            resolve_value(
                ctx.db,
                keeping.months.domain,
                keeping.months.key,
                tenant_id=ctx.tenant_id,
            )
        )
        if months <= 0:
            continue
        query = (
            select(IssuedDocument)
            .where(
                _may_see(ctx.db, ctx.tenant_id, person, ctx.can),
                IssuedDocument.record_type == code,
                IssuedDocument.issued_at < months_before(ctx.now, months),
            )
            .order_by(IssuedDocument.issued_at, IssuedDocument.id)
        )
        if only is not None:
            query = query.where(IssuedDocument.id == only)
        start, kept = 0, 0
        while kept < _MOST:
            rows = list(ctx.db.scalars(query.offset(start).limit(_BATCH)))
            if not rows:
                break
            start += len(rows)
            needed = set(
                keeping.needed(ctx.db, ctx.tenant_id, [r.record_id for r in rows])
            )
            ids = [row.id for row in rows]
            gone = removal.released(ctx.db, ctx.tenant_id, ids)
            free = [r for r in rows if r.record_id not in needed and r.id not in gone]
            held = set(removal.held(ctx.db, ctx.tenant_id, free))
            people = keeping.about(ctx.db, ctx.tenant_id, [r.record_id for r in free])
            for row in free:
                if row.id in held:
                    continue
                about = people.get(row.record_id)
                hold = hold_over(
                    ctx.db, ctx.tenant_id, about=about, series=series_code(code)
                )
                if hold is None or not hold.told:
                    name = None if hold is None else hold.name
                    found.append((row, months, name, about))
                    kept += 1
    found.sort(key=lambda item: (item[0].issued_at, item[0].id))
    return found[:_MOST]


class PastTimeReader(IssuedReader):
    def _listed(self, ctx: ListContext, query: Any) -> list[dict[str, Any]]:
        needle = (getattr(query, "search", "") or "").strip().lower()
        listed = [
            (row, hold)
            for row, _months, hold, _about in past_time(ctx)
            if needle in (row.number or "").lower()
        ]
        shown = self._shown(ctx, [(row, False) for row, _hold in listed])
        states = [
            {"label": "Past its time", "tone": "warning"}
            if hold is None
            else {"label": _HELD.format(hold), "tone": "negative"}
            for _row, hold in listed
        ]
        return [
            {**line, "state": state} for line, state in zip(shown, states, strict=True)
        ]

    def page(self, ctx: ListContext, query: Any) -> list[dict[str, Any]]:
        return self._listed(ctx, query)[query.offset : query.offset + query.per_page]

    def count(self, ctx: ListContext, query: Any) -> int:
        return len(self._listed(ctx, query))

    def rows(
        self, ctx: ListContext, query: Any, *, limit: int
    ) -> Sequence[dict[str, Any]]:
        return self._listed(ctx, query)[:limit]

    def records(
        self, ctx: ListContext, ids: Sequence[str]
    ) -> dict[str, dict[str, Any]]:
        wanted = {str(found) for found in map(_uuid, ids) if found is not None}
        return {
            row["id"]: row for row in self._listed(ctx, None) if row["id"] in wanted
        }


def _release(
    ctx: ListContext, record_id: str, values: Any, expected: Any = None
) -> str:
    removal = disposal()
    wanted = _uuid(record_id)
    if removal is None or wanted is None:
        raise ActionRefused(_NOT_LISTED)
    if not removal.ready(ctx.db, ctx.tenant_id):
        raise ActionRefused(_CANNOT)
    # asked again at the press: a hold or a dispute since the page was drawn
    listed = past_time(ctx, only=wanted)
    if not listed:
        raise ActionRefused(_NOT_LISTED)
    row, months, hold, about = listed[0]
    if hold is not None:
        raise SaidRefusal(_HELD.format(hold))
    actor = UUID(ctx.actor_id)
    now: datetime = ctx.now
    try:
        # all of it or nothing: a refused removal leaves every hold in place
        with ctx.db.begin_nested():
            removal.release(
                ctx.db,
                ctx.tenant_id,
                row,
                months=months,
                about=about,
                actor_id=actor,
                now=now,
            )
    except ValueError as error:
        raise ActionRefused(_NOT_LISTED) from error
    write_audit_event(
        ctx.db,
        tenant_id=ctx.tenant_id,
        actor_party_id=actor,
        actor_type="user",
        actor_id=str(actor),
        action=RELEASED,
        entity_type="document_rendering.issued_document",
        entity_id=str(row.id),
        details={"number": row.number, "months": months},
    )
    return str(row.id)


PAST_LIST: Final = ListSpec(
    code=PAST_TIME,
    title=T(
        "document_rendering.list.past_time",
        "Papers past their keeping time (the 500 oldest)",
    ),
    route="papers_past_time",
    read=RELEASE,
    columns=ISSUED,
    reader=PastTimeReader(),
    # an issued document never changes; the press asks again what may go
    version=VersionSpec(of=lambda row: "1", read=lambda ctx, record_id: "1"),
    actions=(
        ActionSpec(
            "release",
            T("document_rendering.action.release", "Remove the file"),
            RELEASE,
            _release,
            tone="negative",
            confirm=T(
                "document_rendering.confirm.release",
                "The kept file is removed for good. The line stays and says who "
                "removed it, when and by which rule. Copies already sent and "
                "backups are not removed.",
            ),
            confirm_self=True,
            refusals=(_NOT_LISTED, _CANNOT),
        ),
    ),
)

list_slot(
    router, PAST_TIME, name="papers_past_time", path="/past-time", permission=RELEASE
)

TIMES_LIST, TIMES_COLUMNS = times_list(
    "document_rendering.keeping_times",
    T("document_rendering.times.title", "Keeping times of papers"),
    "paper_keeping_times",
    # one for each kind of paper a module composed here may release
    lambda: [
        access.keeping.months
        for access in _declared().values()
        if access.keeping is not None
    ],
    not_yet=T(
        "document_rendering.times.not_yet",
        "No keeping time can be set for papers yet: the checks of a removal "
        "have not been run",
    ),
)
list_slot(
    router,
    TIMES_LIST.code,
    name=TIMES_LIST.route,
    path="/keeping-times",
    permission=SET_RIGHT,
)

__all__ = [
    "TIMES_COLUMNS",
    "TIMES_LIST",
    "PAST_LIST",
    "PAST_TIME",
    "RELEASE",
    "RELEASED",
    "past_time",
]
