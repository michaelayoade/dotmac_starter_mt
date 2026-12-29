"""The company calendar and its days off as records: the framework draws the
lists and forms; `work_calendar` still writes, so nothing about the rules or
the trail changes.

A calendar is never deleted: uses name it.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import date
from typing import Any, Final
from uuid import UUID

from sqlalchemy import select

from dotmac_kernel import record_kinds, work_calendar
from dotmac_kernel.dataset_query import computed
from dotmac_kernel.doctype_resource import module_manifest, resource
from dotmac_kernel.lists import ActionField, ActionRefused, ListContext
from dotmac_kernel.models import CompanyCalendar, CompanyDayOff
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.record_kind import action
from dotmac_kernel.retiring import retiring
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_kernel.wording import audit_words

_CHANGE: Final = record_kinds.CALENDAR_CHANGE
_DAYS: Final = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def _word(code: str, english: str) -> LocalizedText:
    return LocalizedText(f"company_calendar.{code}", english)


_BAD: Final = _word("bad", "Check the days and times, written like 09:00.")
_TAKEN: Final = _word("taken", "That code is taken.")
_NOT_THERE: Final = _word("not_there", "It is not there.")


def _clock(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def minutes(said: str) -> int:
    """``HH:MM`` as minutes after midnight; 24:00 is the end of the day."""
    hours, _, rest = said.strip().partition(":")
    if not (hours.isdigit() and rest.isdigit() and int(rest) < 60):
        raise ValueError("a time like 09:00")
    return int(hours) * 60 + int(rest)


def _ticked(value: object) -> bool:
    return str(value).lower() not in ("", "false", "none", "off", "0")


def _save(ctx: ListContext, code: str, values: Mapping[str, Any]) -> None:
    try:
        work_calendar.save_calendar(
            ctx.db,
            tenant_id=ctx.tenant_id,
            code=code,
            name=str(values.get("calendar_name") or ""),
            working_weekdays=[n for n in range(7) if _ticked(values.get(f"day_{n}"))],
            day_start=minutes(str(values.get("opens_at") or "")),
            day_end=minutes(str(values.get("closes_at") or "")),
            holidays_off=_ticked(values.get("count_off")),
            is_default=_ticked(values.get("make_default")),
            actor_id=ctx.actor.id,
        )
    except ValueError:
        raise ActionRefused(_BAD) from None


def _calendar(ctx: ListContext, record_id: UUID) -> CompanyCalendar:
    row = ctx.db.scalar(
        select(CompanyCalendar).where(
            CompanyCalendar.tenant_id == ctx.tenant_id,
            CompanyCalendar.id == record_id,
        )
    )
    if row is None:
        raise ActionRefused(_NOT_THERE)
    return row


def _new_calendar(ctx: ListContext, values: Mapping[str, Any]) -> UUID:
    code = str(values.get("short_code") or "").strip()
    held = work_calendar.calendars(ctx.db, ctx.tenant_id)
    if any(row.code == code for row in held):
        raise ActionRefused(_TAKEN)
    _save(ctx, code, values)
    return next(
        row.id
        for row in work_calendar.calendars(ctx.db, ctx.tenant_id)
        if row.code == code
    )


def _set_calendar(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    _save(ctx, _calendar(ctx, record_id).code, values)


def _calendar_now(ctx: ListContext, record_id: UUID) -> dict[str, Any]:
    row = _calendar(ctx, record_id)
    worked = {int(part) for part in row.working_days.split(",")}
    return {
        "calendar_name": row.name,
        **{f"day_{n}": n in worked for n in range(7)},
        "opens_at": _clock(row.day_start),
        "closes_at": _clock(row.day_end),
        "count_off": row.holidays_off,
        "make_default": row.is_default,
    }


_TERMS: Final = (
    ActionField("calendar_name", _word("name", "Name"), required=True, max_length=120),
    *(
        ActionField(f"day_{n}", _word(f"day_{n}", name), "checkbox")
        for n, name in enumerate(_DAYS)
    ),
    ActionField("opens_at", _word("from", "From"), required=True, max_length=5),
    ActionField("closes_at", _word("to", "To"), required=True, max_length=5),
    ActionField("count_off", _word("holidays", "Days off count"), "checkbox"),
    ActionField("make_default", _word("default", "Default"), "checkbox"),
)


def _off(ctx: ListContext, record_id: UUID) -> CompanyDayOff:
    row = ctx.db.scalar(
        select(CompanyDayOff).where(
            CompanyDayOff.tenant_id == ctx.tenant_id, CompanyDayOff.id == record_id
        )
    )
    if row is None:
        raise ActionRefused(_NOT_THERE)
    return row


def _set_off(ctx: ListContext, on: date, name: str) -> None:
    try:
        work_calendar.set_day_off(
            ctx.db,
            tenant_id=ctx.tenant_id,
            day=on,
            name=name,
            actor_id=ctx.actor.id,
        )
    except ValueError:
        raise ActionRefused(_NOT_THERE) from None


def _new_off(ctx: ListContext, values: Mapping[str, Any]) -> UUID:
    said, name = values.get("on_day"), str(values.get("off_name") or "").strip()
    on = date.fromisoformat(said) if isinstance(said, str) else said
    if not name or on is None:
        raise ActionRefused(_NOT_THERE)
    _set_off(ctx, on, name)
    return next(
        row.id
        for row in work_calendar.days_off(ctx.db, ctx.tenant_id, on)
        if row.day == on
    )


def _rename_off(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    name = str(values.get("off_name") or "").strip()
    if not name:
        raise ActionRefused(_NOT_THERE)
    _set_off(ctx, _off(ctx, record_id).day, name)


def _take_away(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    _set_off(ctx, _off(ctx, record_id).day, "")


def _worked(column: Callable[[CompanyCalendar], str]) -> Callable[..., Any]:
    def read(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[UUID, str]:
        rows = db.scalars(
            select(CompanyCalendar).where(
                CompanyCalendar.tenant_id == scope.tenant_id,
                CompanyCalendar.id.in_(ids),
            )
        )
        return {row.id: column(row) for row in rows}

    return read


def calendar_module() -> ModuleManifest:
    return module_manifest(
        resource(
            CompanyCalendar,  # type: ignore[arg-type]
            computed=(
                computed(
                    "days",
                    "Days worked",
                    _worked(
                        lambda row: ", ".join(
                            _DAYS[int(n)] for n in row.working_days.split(",")
                        )
                    ),
                ),
                computed(
                    "hours",
                    "Hours",
                    _worked(
                        lambda row: f"{_clock(row.day_start)} to {_clock(row.day_end)}"
                    ),
                ),
            ),
            actions=(
                action(
                    "new",
                    _word("new", "New calendar"),
                    _CHANGE,
                    _new_calendar,
                    ask=(
                        ActionField(
                            "short_code",
                            _word("code", "Code"),
                            required=True,
                            max_length=60,
                        ),
                        *_TERMS,
                    ),
                    refusals=(_BAD, _TAKEN),
                    on="list",
                ),
                action(
                    "set",
                    _word("set", "Change"),
                    _CHANGE,
                    _set_calendar,
                    ask=_TERMS,
                    now=_calendar_now,
                    refusals=(_BAD, _NOT_THERE),
                ),
                *retiring(CompanyCalendar),
            ),
        ),
        resource(
            CompanyDayOff,  # type: ignore[arg-type]
            actions=(
                action(
                    "add",
                    _word("add_off", "Add a day off"),
                    _CHANGE,
                    _new_off,
                    ask=(
                        ActionField(
                            "on_day", _word("day", "Day"), "date", required=True
                        ),
                        ActionField(
                            "off_name",
                            _word("name", "Name"),
                            required=True,
                            max_length=120,
                        ),
                    ),
                    refusals=(_NOT_THERE,),
                    on="list",
                ),
                action(
                    "rename",
                    _word("rename", "Rename"),
                    _CHANGE,
                    _rename_off,
                    ask=(
                        ActionField(
                            "off_name",
                            _word("name", "Name"),
                            required=True,
                            max_length=120,
                        ),
                    ),
                    now=lambda ctx, key: {"off_name": _off(ctx, key).name},
                    refusals=(_NOT_THERE,),
                ),
                action(
                    "take_away",
                    _word("take_away", "Take away"),
                    _CHANGE,
                    _take_away,
                    confirm=_word("take_away.effect", "That day counts again."),
                    refusals=(_NOT_THERE,),
                ),
            ),
        ),
        code="company_calendar",
        version="0.1.0",
        words=audit_words(
            {"calendar.save": "Calendar saved", "calendar.day_off": "Day off set"}
        ),
        audit_actions=("calendar.save", "calendar.day_off"),
    )


__all__ = ["calendar_module", "minutes"]
