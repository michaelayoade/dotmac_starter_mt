"""Events the app gave up on, and their line in "What waits for me"."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Final
from uuid import UUID

from dotmac_kernel import given_up, waiting
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.lists import (
    ActionField,
    ActionRefused,
    ActionSpec,
    ListContext,
    ListSpec,
    VersionSpec,
)
from dotmac_kernel.web_surfaces import LocalizedText, WebPage
from dotmac_kernel.wording import ColumnCatalogueSpec, ColumnSpec

from dotmac_staff_workspace.work_list import _day

CODE: Final = "staff_workspace.given_up"
#: Sees the errors as they were raised, and decides.
MANAGE: Final = "staff_workspace.given_up"
ROUTE: Final = "given_up"
TRIED: Final = "staff_workspace.event.tried_again"
LEFT: Final = "staff_workspace.event.left"


def _word(key: str, default: str) -> LocalizedText:
    return LocalizedText(f"staff_workspace.given_up.{key}", default)


def _column(key: str, label: str, kind: str = "text", **how: Any) -> ColumnSpec:
    return ColumnSpec(key, _word(f"col.{key}", label), True, kind=kind, **how)


_AGAIN: Final = {
    "": _word("again.yes", "Yes"),
    given_up.UNKNOWN_OUTCOME: _word(
        "again.unknown", "No: it may already have been done"
    ),
    given_up.OWN_RECORD: _word("again.own", "No: start it again in its module"),
    given_up.NO_LISTENER: _word("again.none", "No: nothing here runs it"),
    given_up.TOO_OLD: _word("again.old", "No: too old, it may have been done"),
    given_up.NEW_LINK: _word("again.link", "No: ask for a new one-time link"),
}
_REFUSALS: Final = {
    given_up.GONE: _word("refused.gone", "It no longer waits."),
    given_up.DISPATCH: _word(
        "refused.dispatch",
        "The message may not be sent again: it may have gone out, or the address "
        "takes no messages.",
    ),
    given_up.UNKNOWN_OUTCOME: _word(
        "refused.unknown", "It may already have been done."
    ),
    given_up.OWN_RECORD: _word("refused.own", "Start it again in its module."),
    given_up.NO_LISTENER: _word("refused.none", "Nothing here runs it."),
    given_up.NOT_QUEUED: _word(
        "refused.not_queued",
        "Nothing was queued: the message still says it waits. Nothing changed.",
    ),
    given_up.NEW_LINK: _word(
        "refused.link", "It held a one-time link: ask for a new one."
    ),
    given_up.TOO_OLD: _word(
        "refused.old",
        "It is older than what is kept of what was done: it may already have "
        "been done.",
    ),
}
_WHY: Final = _word("refused.why", "Say why.")


def _uuid(raw: object) -> UUID | None:
    try:
        return UUID(str(raw))
    except ValueError:
        return None


def _row(ctx: ListContext, one: given_up.GivenUp) -> dict[str, Any]:
    return {
        "id": str(one.id),
        "event": one.event_type,
        "about": one.about,
        "module": ", ".join(code.replace("_", " ") for code in one.modules),
        "happened": _day(ctx, one.happened),
        "tried": _day(ctx, one.tried),
        "why": one.error[:300],
        "again": str(one.new_link or _AGAIN[one.not_again]),
        "may_try": not one.not_again,
        "version": one.version,
    }


class _Reader:
    def _window(
        self,
        ctx: ListContext,
        offset: int,
        limit: int,
        ids: Any = None,
        newest_first: bool = False,
    ) -> list[dict[str, Any]]:
        if not ctx.can(MANAGE):
            return []
        found = given_up.found(
            ctx.db,
            ctx.tenant_id,
            ids=ids,
            offset=offset,
            limit=limit,
            newest_first=newest_first,
        )
        return [_row(ctx, one) for one in found]

    def page(self, ctx: ListContext, query: Any) -> list[dict[str, Any]]:
        return self._window(
            ctx,
            query.offset,
            query.per_page,
            newest_first=query.sort_dir == "desc",
        )

    def count(self, ctx: ListContext, query: Any) -> int:
        return given_up.count(ctx.db, ctx.tenant_id) if ctx.can(MANAGE) else 0

    def rows(
        self, ctx: ListContext, query: Any, *, limit: int
    ) -> Sequence[dict[str, Any]]:
        return self._window(ctx, 0, limit)

    def ids(self, ctx: ListContext, query: Any, *, limit: int) -> Sequence[str]:
        return [row["id"] for row in self._window(ctx, 0, limit)]

    def records(
        self, ctx: ListContext, ids: Sequence[str]
    ) -> Mapping[str, Mapping[str, Any]]:
        wanted = [found for found in map(_uuid, ids) if found is not None]
        rows = self._window(ctx, 0, len(wanted), wanted)
        return {row["id"]: row for row in rows}


def _version(ctx: ListContext, record_id: str) -> str | None:
    event_id = _uuid(record_id)
    if event_id is None:
        return None
    row = given_up.held(ctx.db, ctx.tenant_id, event_id)
    if row is None:
        return None
    return f"{row.attempts}:{row.available_at.isoformat()}"


def _decide(
    ctx: ListContext, record_id: str, values: Mapping[str, str], action: str
) -> None:
    event_id = _uuid(record_id)
    reason = str(values.get("reason") or "").strip()
    if event_id is None:
        raise ActionRefused(_REFUSALS[given_up.GONE])
    if not reason:
        raise ActionRefused(_WHY)
    try:
        if action == TRIED:
            was = given_up.try_again(
                ctx.db,
                ctx.tenant_id,
                event_id,
                actor_id=ctx.actor_id,
                reason=reason,
            )
        else:
            was = given_up.leave(ctx.db, ctx.tenant_id, event_id, reason=reason)
    except given_up.Refused as exc:
        raise ActionRefused(_REFUSALS[exc.why]) from exc
    write_audit_event(
        ctx.db,
        tenant_id=ctx.tenant_id,
        actor_type="user",
        actor_id=ctx.actor_id,
        action=action,
        entity_type="outbox_event",
        entity_id=record_id,
        is_success=True,
        details={"event_type": was.event_type, "reason": reason[:200]},
    )


def _try_again(
    ctx: ListContext, record_id: str, values: Mapping[str, str], seen: Any
) -> None:
    _decide(ctx, record_id, values, TRIED)


def _leave(
    ctx: ListContext, record_id: str, values: Mapping[str, str], seen: Any
) -> None:
    _decide(ctx, record_id, values, LEFT)


def waits(ctx: ListContext) -> waiting.WaitingKind | None:
    if not ctx.can(MANAGE):
        return None
    count = given_up.count(ctx.db, ctx.tenant_id)
    if not count:
        return None
    return waiting.WaitingKind(
        code=CODE,
        label="Given up",
        list_code=CODE,
        filters={},
        count=min(count, waiting.LIMIT),
        more=count > waiting.LIMIT,
        oldest=given_up.oldest(ctx.db, ctx.tenant_id),
    )


waiting.install_waiting_source(CODE, waits)

CATALOGUE: Final = ColumnCatalogueSpec(
    CODE,
    (
        _column("event", "What", priority=1),
        _column("about", "Record", priority=2),
        _column("module", "Module", priority=1),
        _column("happened", "Since", "date", sortable=True, priority=2),
        _column("tried", "Last tried", "date", priority=3),
        _column("why", "Why", priority=1),
        _column("again", "Can be tried again", priority=2),
    ),
    default_sort="happened",
    default_direction="asc",
    page_size=25,
    page_sizes=(10, 25, 50, 100),
)

_REASON: Final = ActionField(
    "reason", _word("field.reason", "Reason"), "textarea", max_length=200
)

PAGE: Final = WebPage(ROUTE, _word("page", "Given up"))

LIST: Final = ListSpec(
    code=CODE,
    title=_word("title", "Given up"),
    route=ROUTE,
    read=MANAGE,
    columns=CODE,
    reader=_Reader(),
    version=VersionSpec(of=lambda row: row["version"], read=_version),
    actions=(
        ActionSpec(
            code="try_again",
            label=_word("action.try_again", "Try again"),
            permission=MANAGE,
            command=_try_again,
            fields=(_REASON,),
            refusals=(*_REFUSALS.values(), _WHY),
            applies_to=lambda row: row["may_try"],
        ),
        ActionSpec(
            code="leave",
            label=_word("action.leave", "Leave it"),
            permission=MANAGE,
            command=_leave,
            fields=(_REASON,),
            confirm=_word("action.leave.effect", "It is not run."),
            refusals=(_REFUSALS[given_up.GONE], _WHY),
        ),
    ),
)

__all__ = [
    "CATALOGUE",
    "CODE",
    "LEFT",
    "LIST",
    "MANAGE",
    "PAGE",
    "ROUTE",
    "TRIED",
    "waits",
]
