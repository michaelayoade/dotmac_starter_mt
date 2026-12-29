"""Notice is given from its list, or by the person on their own record, and taken
back by an action. Ending the employment takes it over."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from typing import Any
from uuid import UUID

from dotmac_kernel.lists import ListContext
from dotmac_kernel.record_kind import action
from dotmac_kernel.web_surfaces import LocalizedText as T

from dotmac_people import work
from dotmac_people.records import Ending, Giver
from dotmac_people.staff_forms import (
    _ask,
    _day_or_none,
    _endings,
    _guarded,
    _who,
)


def _givers(ctx: ListContext) -> list[tuple[str, str]]:
    return [(g.value, g.value.capitalize()) for g in Giver]


ASK = (
    _ask("giver", "Given by", "select", options=_givers),
    _ask("leaving_how", "Kind of leaving", "select", options=_endings),
    _ask("notice_day", "Given on", "date"),
    _ask("final_day_said", "Last day (empty: by the contract)", "date", False),
    _ask("shorter_because", "Why shorter", "textarea", False),
)


def make(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    def run() -> UUID:
        return work.give_notice(
            ctx.db,
            employee_id=values["employee_id"],
            given_by=Giver(str(values["giver"])),
            how=Ending(str(values["leaving_how"])),
            given_on=date.fromisoformat(str(values["notice_day"])),
            last_day=_day_or_none(values, "final_day_said"),
            why_shorter=str(values.get("shorter_because") or ""),
            **_who(ctx),
        ).id

    return _guarded(run)


def from_own(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    """The person's own: their staff record is put in by the kernel, the day is
    today's and it is a resignation."""

    def run() -> UUID:
        last = values.get("last_day")
        return work.give_notice(
            ctx.db,
            employee_id=UUID(str(values["employee_id"])),
            given_by=Giver.PERSON,
            how=Ending.RESIGNED,
            given_on=work.day_of(ctx.db, ctx.tenant_id),
            last_day=date.fromisoformat(str(last)) if last else None,
            why_shorter=str(values.get("why_shorter") or ""),
            **_who(ctx),
        ).id

    return _guarded(run)


def _take_back(ctx: ListContext, record_id: UUID | str, values: Any) -> None:
    _guarded(
        lambda: work.take_back_notice(
            ctx.db, notice_id=UUID(str(record_id)), **_who(ctx)
        )
    )


ACTIONS = (
    action(
        "withdraw",
        T("people.action.take_back_notice", "Take back"),
        "people.leaving_notice.change",
        _take_back,
        confirm=T("people.action.take_back_notice.effect", "It no longer stands."),
    ),
)
