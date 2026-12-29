"""A campaign's tasks: the tasks of whoever keeps tasks, about the campaign.
Nothing about them is kept here."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, time
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.display import company_zone
from dotmac_kernel.lists import ActionField, ActionRefused, ListContext
from dotmac_kernel.records import Entry, EntryLink
from dotmac_kernel.web_surfaces import LocalizedText as T

from dotmac_campaigns.marketing_models import MarketingCampaign

__all__ = ["TASK_ASK", "TASK_POINT", "TASK_REFUSALS", "add_task", "task_entries"]

#: ``Partner(code, source)``; ``source.make(ctx, campaign_id, name, what, on)``
#: makes a task and answers False for who may not add one;
#: ``source.about(ctx, campaign_id)`` gives ``(task id, when, title, status)``
#: of the campaign's tasks the reader may see.
TASK_POINT: Final = "campaigns.tasks"

_NO_TASKS: Final = T("campaigns.task.none", "Tasks need the projects module")
_NOT_ALLOWED: Final = T("campaigns.task.not_allowed", "You may not add tasks")
_WHAT: Final = T("campaigns.task.what_missing", "Say what is to be done")
TASK_REFUSALS: Final = (_NO_TASKS, _NOT_ALLOWED, _WHAT)
TASK_ASK: Final = (
    ActionField("what", T("campaigns.task.what", "What is to be done"), "text"),
    ActionField("due_on", T("campaigns.task.due", "Due"), "date"),
)


def _source() -> Any:
    try:
        found = active_contributions(TASK_POINT)
    except ContributionError:
        return None
    return found[0].target if found else None  # type: ignore[attr-defined]


def add_task(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    row = ctx.db.get(MarketingCampaign, record_id)
    source = _source()
    if row is None or row.tenant_id != ctx.tenant_id or source is None:
        raise ActionRefused(_NO_TASKS)
    what = str(values.get("what") or "").strip()
    if not what:
        raise ActionRefused(_WHAT)
    on = values.get("due_on")
    due = (
        datetime.combine(on, time(16), company_zone(ctx.db, ctx.tenant_id))
        if on
        else None
    )
    if not source.make(ctx, row.id, row.name, what, due):
        raise ActionRefused(_NOT_ALLOWED)


def task_entries(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    source = _source()
    if source is None:
        return []
    return [
        Entry(
            id=str(task_id),
            when=when,
            who="",
            text=title,
            badge=status,
            link=EntryLink(kind="task", id=str(task_id)),
        )
        for task_id, when, title, status in source.about(ctx, UUID(record_id))
    ][offset : offset + limit]
