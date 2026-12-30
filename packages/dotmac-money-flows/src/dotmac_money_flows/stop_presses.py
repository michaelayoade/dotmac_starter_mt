"""On "Charge services": turning the prepaid stops on or off later, each a
press of its own with its own right."""

from __future__ import annotations

from typing import Any, Final
from uuid import UUID

from dotmac_kernel.action_preview import confirm_worked
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import (
    ActionField,
    ActionRefused,
    ListContext,
    SaidRefusal,
    Worked,
)
from dotmac_kernel.record_kind import action
from dotmac_kernel.web_surfaces import LocalizedText

from dotmac_money_flows.charging_switch import (
    STOP,
    STOPS_SHUT,
    SWITCH,
    StopUnpaid,
    charging_is_on_here,
    pressed_switch,
    refuse_blocked,
    say_without_warning,
    shut_by_code,
)
from dotmac_money_flows.stop_press import answering, choose_stops, stop_rows

_NOT_DONE: Final = LocalizedText(
    "money_flows.stops.not_done",
    "Not changed: a person with a reason, and something that stops services "
    "and can tell their customers, are needed.",
)
_NO_SWITCH: Final = LocalizedText(
    "money_flows.stops.no_switch",
    "Charging was never set up: this is chosen when it is switched on.",
)
_OFF_NOW: Final = LocalizedText(
    "money_flows.stops.off_now",
    "Charging is off: this is chosen when it is switched on.",
)
_WHY: Final = ActionField(
    "because",
    LocalizedText("money_flows.stops.why", "Why"),
    "text",
    required=True,
)
# no preset: the person says it
_ANSWER: Final = ActionField(
    "stop_unpaid",
    LocalizedText("money_flows.stops.answer", "Stop prepaid services that aren't paid"),
    "select",
    required=True,
    options=(
        (StopUnpaid.yes.value, LocalizedText("money_flows.stops.yes", "Yes")),
        (
            StopUnpaid.yes_without_warning.value,
            LocalizedText("money_flows.stops.yes_unwarned", "Yes, without warning"),
        ),
    ),
    help=LocalizedText(
        "money_flows.stops.answer_help",
        "Yes: stopped at the end of the paid time, after a warning. Yes, without "
        "warning: also when the customer could not be told first.",
    ),
)


def _switch(ctx: ListContext) -> UUID:
    """The record the press opens."""
    found = pressed_switch(ctx.db, ctx.tenant_id)
    if found is None:
        raise ActionRefused(_NO_SWITCH)
    return found


def _choose(ctx: ListContext, stop: bool, why: str) -> None:
    try:
        choose_stops(ctx.db, ctx.tenant_id, stop=stop, why=why)
    except ConflictError:
        raise ActionRefused(_NOT_DONE) from None


def _on(ctx: ListContext, values: dict[str, Any]) -> UUID:
    if why := shut_by_code(ctx.db):
        raise SaidRefusal(why)
    record_id = _switch(ctx)
    without = str(values["stop_unpaid"]) == StopUnpaid.yes_without_warning
    if without and not charging_is_on_here(ctx.db, ctx.tenant_id):
        raise ActionRefused(_OFF_NOW)
    # before the answer is saved: afterwards the figures are the new setting's
    confirm_worked()
    with ctx.db.begin_nested(), answering(ctx.db, without):
        # the setting first, the switch row last: a run waits for that row
        _choose(ctx, True, str(values["because"]))
        try:
            refuse_blocked(ctx.db, ctx.tenant_id)
        except ConflictError as why:
            raise SaidRefusal(str(why)) from None
        say_without_warning(ctx.db, ctx.tenant_id, without)
    return record_id


def _off(ctx: ListContext, values: dict[str, Any]) -> None:
    """Always saved, also where charging was never set up: no record is made."""
    _choose(ctx, False, str(values["because"]))
    say_without_warning(ctx.db, ctx.tenant_id, False)


def _shown(ctx: ListContext, _record_id: str, values: dict[str, Any]) -> Worked:
    without = str(values.get("stop_unpaid")) == StopUnpaid.yes_without_warning
    rows = stop_rows(ctx.db, ctx.tenant_id, True, SWITCH, STOP, without)
    if shut_by_code(ctx.db):
        rows.append((STOPS_SHUT, ""))
    return Worked(columns=("What", "Services"), rows=tuple(rows))


STOPS_ON: Final = action(
    "stops_on",
    LocalizedText("money_flows.stops.on", "Turn prepaid stops on"),
    SWITCH,
    _on,
    on="list",
    refusals=(_NOT_DONE, _NO_SWITCH, _OFF_NOW),
    ask=(_ANSWER, _WHY),
    works_out=_shown,
    confirm=LocalizedText(
        "money_flows.stops.on_confirm",
        "A prepaid service whose charge is not paid will be stopped.",
    ),
)
STOPS_OFF: Final = action(
    "stops_off",
    LocalizedText("money_flows.stops.off", "Turn prepaid stops off"),
    STOP,
    _off,
    on="list",
    refusals=(_NOT_DONE,),
    opens=False,
    ask=(_WHY,),
    confirm=LocalizedText(
        "money_flows.stops.off_confirm",
        "Prepaid services that aren't paid will go on without being paid.",
    ),
)

__all__ = ["STOPS_OFF", "STOPS_ON"]
