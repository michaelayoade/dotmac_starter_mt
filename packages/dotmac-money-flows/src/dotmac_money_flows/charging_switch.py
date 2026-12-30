"""Whether the company charges by itself. Off until somebody with the right
switches it on, from a day they say: nothing before that day is asked.

Every run that begins a charge asks `may_charge` first. Taking in a payment and
giving money back don't ask: they begin no charge."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any, Final, Protocol
from uuid import UUID

import sqlalchemy as sa
from dotmac_billing import missing_details
from dotmac_kernel.app_keys import database_mark, outside_paused, throwaway_name
from dotmac_kernel.channels import OWN_MAIL, outward
from dotmac_kernel.config import in_production, parts_disagree
from dotmac_kernel.contributions import active_contributions
from dotmac_kernel.dataset_query import computed
from dotmac_kernel.display import company_day
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Record,
    Use,
    action,
    choice,
    day,
    flag,
    helped,
    kept,
    kind,
    lets_go,
    steps,
    text,
)
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ListContext, Worked
from dotmac_kernel.point_calls import say_missing
from sqlalchemy import select
from sqlalchemy.orm import Mapped, Session, mapped_column, object_session

from dotmac_money_flows.models import SCHEMA
from dotmac_money_flows.stop_press import (
    answering,
    being_answered,
    choose_stops,
    stop_rows,
)

#: Held by nobody until given by name: switching on, and the prepaid stops on.
SWITCH: Final = "money_flows.charging.switch"
#: Switching off, and the prepaid stops off.
STOP: Final = "money_flows.charging.stop"
READ: Final = "money_flows.charging.read"
#: Contributed by a module that charges by itself: what its next run would ask.
CHARGE_PREVIEWS: Final = "money_flows.charge_previews"
#: Contributed by a module with a reason why charging must not be switched on.
CHARGE_BLOCKERS: Final = "money_flows.charge_blockers"


#: "Charge services" stops prepaid services too. With this False nothing
#: charges anywhere, not even in the test kit's copies.
AHEAD_READY: Final = True
_OPEN_POINTS: Final = (
    "Charging can't be switched on yet: a stop for a payment that went back, "
    "waiting charges beyond twenty, the rights of the charging jobs, switching "
    "a service off and on at the network, the written cases on a database and "
    "the owner's yes are still open. Each company also needs its setup."
)


#: The second bolt. False: charging, the stops for non-payment and their
#: warnings work only in a throwaway copy of the test kit, in a process that
#: isn't production; on every installation they are shut. It needs the points
#: marked "ahead" or "both" in the one list "BEFORE STOPS MAY GO ON" (8 to 12
#: and 15 to 17), the test programme's proofs and the owner's yes. A constant,
#: never a setting. The commit that makes it True names the hosted run and the
#: money code it ran, and the date of the owner's yes, and keeps "every company
#: presses anew": a switch counts in production only with `_PRESSED` in its mark
#: (`test_setting_proven_makes_every_company_press_anew`).
PROVEN: Final = False
_UNPROVEN: Final = (
    "Charging can't be switched on yet: it is not proven and the owner has not "
    "said yes."
)
#: Said to staff beside the stop switch and in its preview while `shut_by_code`.
STOPS_SHUT: Final = "Services aren't stopped for non-payment yet."
_PAUSED: Final = (
    "Work outside this application is paused on this database: confirm the "
    "restore first, then switch charging off and on again."
)
_ELSEWHERE: Final = (
    "This switch was not pressed in this database (restored, copied, or pressed "
    "in a test phase): nothing is charged. Switch it off and make a new one."
)


class SwitchedOff(ConflictError):
    """Charging was switched off while a charge was being made by itself: the
    transaction is not saved."""

    def __init__(self) -> None:
        super().__init__("Charging is switched off.", code="charging_off")


class StopUnpaid(StrEnum):
    yes = "yes"
    yes_without_warning = "yes_without_warning"
    no = "no"


#: The answers under which an unpaid prepaid service is stopped.
STOPPING: Final = (StopUnpaid.yes, StopUnpaid.yes_without_warning)


class SwitchState(StrEnum):
    draft = "draft"
    on = "on"
    off = "off"


@dataclass(frozen=True, slots=True)
class WouldAsk:
    """What one kind of charge comes to in the next run, before tax."""

    what: str
    services: int
    #: Empty, with no day: a count of services that asks no money of its own.
    currency: str = ""
    total: Decimal = Decimal(0)
    oldest: date | None = None
    #: False: a source that starts charging too and works nothing out here.
    counted: bool = True


class ChargePreview(Protocol):
    def would_ask(self, ctx: ListContext, from_day: date) -> Iterable[WouldAsk]:
        """Reads only."""
        ...


class ChargeBlocker(Protocol):
    def why_not(self, db: Session, tenant_id: UUID) -> str | None:
        """The sentence the person reads; None: nothing stands in the way."""
        ...


class ChargingSwitch(Record):
    __tablename__ = "charging_switches"
    __kind__ = kind(
        "charging_switch",
        "Charging switch",
        plural="Charge services",
        read=READ,
        change=SWITCH,
        title="why",
        sees=EVERYONE_WITH_THE_RIGHT,
        no_import="Charging is switched on here, by the person who decides it.",
        lifecycle=steps(
            "status",
            start="draft",
            actions=(
                action(
                    "switch_on",
                    "Switch on",
                    right=SWITCH,
                    from_states=("draft",),
                    to="on",
                    warns="Money starts to be asked of customers by itself. With "
                    "yes, an unpaid prepaid service is stopped.",
                    # no preset: the person says it
                    ask={
                        "stop_unpaid": helped(
                            choice(
                                "Stop prepaid services that aren't paid", StopUnpaid
                            ),
                            "Yes: stopped at the end of the paid time, after a "
                            "warning. Yes, without warning: also when the customer "
                            "could not be told first. No: it goes on without being "
                            "paid.",
                        ),
                    },
                    works_out=lambda ctx, record_id, values: would_ask(
                        ctx, record_id, values
                    ),
                    undone_by="switch_off",
                ),
                lets_go(
                    action(
                        "switch_off",
                        "Switch off",
                        right=STOP,
                        from_states=("on",),
                        to="off",
                        works_out=lambda ctx, record_id, values: would_wait(ctx),
                        undone_by=(
                            "can't be undone, "
                            "because a new switch is made to charge again"
                        ),
                    )
                ),
            ),
        ),
        ends=kept("When charging was on."),
    )
    __table_args__ = (
        # one switch is on at a time
        sa.Index(
            "uq_charging_switches_on",
            "tenant_id",
            unique=True,
            postgresql_where=sa.text("status = 'on'"),
            sqlite_where=sa.text("status = 'on'"),
        ),
        {"schema": SCHEMA},
    )

    why: Mapped[str] = text("Why", 255, uses=Use.LIST | Use.PAGE | Use.CREATE)
    from_day: Mapped[date] = day(
        "Ask from this day on", uses=Use.LIST | Use.PAGE | Use.CREATE
    )
    status: Mapped[SwitchState] = choice(
        "Status", SwitchState, default=SwitchState.draft, uses=Use.LIST | Use.PAGE
    )
    #: The database it was switched on in; only the press writes it.
    database_mark: Mapped[str | None] = mapped_column(sa.String(200))
    #: Chosen at a press: the ordinary stop doesn't wait for a handed-over
    #: warning. It ends with the switch.
    without_warning: Mapped[bool] = flag(
        "Stops without warning", False, uses=Use.LIST | Use.PAGE
    )


def _switched_on(db: Session, tenant_id: UUID) -> Any:
    """``(from_day, database_mark)`` of the switch that is on, or None."""
    return db.execute(
        select(ChargingSwitch.from_day, ChargingSwitch.database_mark).where(
            ChargingSwitch.tenant_id == tenant_id,
            ChargingSwitch.status == SwitchState.on,
        )
    ).first()


def live_outward(db: Session, tenant_id: UUID) -> tuple[str, ...]:
    """What reaches real people: the kernel's one answer."""
    return outward(db, tenant_id).real


_PARTS_DISAGREE: Final = (
    "The parts of this application don't agree whether it is production."
)
_OWN_MAIL_UNSAID: Final = (
    "This installation hasn't said that its own mail reaches nobody "
    "(OWN_MAIL_REACHES_NOBODY)."
)


def reaches_real_people(db: Session, tenant_id: UUID) -> str | None:
    """Why charging stays shut for whom it would reach: the parts of the
    application don't agree whether it is production, or, on an installation
    that is not, the connections and the application's own mail that would
    reach real people. None: nothing of it, or this is production, where they
    are what the application is for."""
    if parts_disagree():
        return _PARTS_DISAGREE
    if in_production():
        return None
    names = live_outward(db, tenant_id)
    said: list[str] = []
    if connected := tuple(name for name in names if name != OWN_MAIL):
        said.append(
            "This is not a production installation, and these reach real people: "
            f"{', '.join(connected)}. Switch those connections off first."
        )
    if OWN_MAIL in names:
        said.append(_OWN_MAIL_UNSAID)
    return " ".join(said) or None


_TEST: Final = "test:"
#: Before this database's mark on a switch pressed in production.
_PRESSED: Final = "proven:"
_RESTORED: Final = (
    "Charging ran before this database was restored. What was asked after the "
    "backup isn't known here: from a day before the restore it is asked again."
)


def _here(db: Session) -> str:
    """This database's mark with a word before it: a switch pressed outside
    production never counts in production, and in production only one pressed
    since charging was proven does."""
    mark = database_mark(db)
    return f"{_PRESSED if in_production() else _TEST}{mark}"


def _in_throwaway_database(db: Session) -> bool:
    """Whether the live connection itself says it stands in a throwaway copy of
    the test kit. Any doubt or failure: no."""
    try:
        name = db.scalar(select(sa.func.current_database()))
    except Exception:
        return False
    return throwaway_name(name)


def shut_by_code(db: Session) -> str | None:
    """Why the code itself keeps charging, the stops for non-payment and their
    warnings shut here; None: it doesn't. No setting, word, right or page opens
    it: before `PROVEN`, only a process that isn't production, whose live
    connection stands in a throwaway copy of the test kit."""
    if not AHEAD_READY:
        return _OPEN_POINTS
    if PROVEN or (not in_production() and _in_throwaway_database(db)):
        return None
    return _UNPROVEN


def why_shut(db: Session, tenant_id: UUID, marked: str | None) -> str | None:
    """Why a switch that is on charges nothing here; None: it does."""
    if why := shut_by_code(db):
        return why
    if outside_paused(db):
        return _PAUSED
    if marked != _here(db):
        return _ELSEWHERE
    return reaches_real_people(db, tenant_id)


def charging_from(db: Session, tenant_id: UUID) -> date | None:
    """The day charging runs from; None: it is off, or shut here."""
    if shut_by_code(db):
        return None
    found = _switched_on(db, tenant_id)
    if found is None or why_shut(db, tenant_id, found.database_mark) is not None:
        return None
    return found.from_day


def first_charging_from(db: Session, tenant_id: UUID) -> date | None:
    """The day the company first charged from: of a switch that is on or was
    switched off, never of a draft, also one pressed before this database was
    restored; in production never one of a test phase. None: never."""
    found = select(sa.func.min(ChargingSwitch.from_day)).where(
        ChargingSwitch.tenant_id == tenant_id,
        ChargingSwitch.status.in_((SwitchState.on, SwitchState.off)),
    )
    if in_production():
        mark = ChargingSwitch.database_mark
        found = found.where(sa.or_(mark.is_(None), mark.not_like(f"{_TEST}%")))
    return db.scalar(found)


def _ran_before_restore(db: Session, tenant_id: UUID) -> bool:
    """A switch that was on or off carries another database's mark, or none, and
    is not one of a test phase."""
    mark = ChargingSwitch.database_mark
    here = database_mark(db)
    found = db.scalar(
        select(ChargingSwitch.from_day)
        .where(
            ChargingSwitch.tenant_id == tenant_id,
            ChargingSwitch.status.in_((SwitchState.on, SwitchState.off)),
            sa.or_(
                mark.is_(None),
                sa.and_(
                    mark.not_in((here, f"{_PRESSED}{here}")),
                    mark.not_like(f"{_TEST}%"),
                ),
            ),
        )
        .limit(1)
    )
    return found is not None


def _switch_here(db: Session, tenant_id: UUID) -> ChargingSwitch | None:
    """The switch that is on and was pressed in this database."""
    switch = db.scalar(
        select(ChargingSwitch).where(
            ChargingSwitch.tenant_id == tenant_id,
            ChargingSwitch.status == SwitchState.on,
        )
    )
    if switch is None or switch.database_mark != _here(db):
        return None
    return switch


def _switch_running(db: Session, tenant_id: UUID) -> ChargingSwitch | None:
    """The switch pressed here, only while nothing shuts it."""
    switch = _switch_here(db, tenant_id)
    if switch is None or why_shut(db, tenant_id, switch.database_mark) is not None:
        return None
    return switch


def stops_without_warning(db: Session, tenant_id: UUID) -> bool:
    """Whether the company chose stops without warning: on the switch that is on
    here and not shut. Anything else: no, so customers are warned."""
    asked = being_answered(db)
    if asked is not None:
        return asked
    switch = _switch_running(db, tenant_id)
    return switch is not None and bool(switch.without_warning)


def charging_is_on_here(db: Session, tenant_id: UUID) -> bool:
    return _switch_running(db, tenant_id) is not None


def say_without_warning(db: Session, tenant_id: UUID, without: bool) -> None:
    """On the switch that is on here, where there is one. The last write of a
    press: a run waits for this row."""
    switch = _switch_here(db, tenant_id)
    if switch is not None:
        switch.without_warning = without
        db.flush()


def pressed_switch(db: Session, tenant_id: UUID) -> UUID | None:
    """The switch a press about stops opens: the one that is on, else the
    newest; None: there is none."""
    return db.scalar(
        select(ChargingSwitch.id)
        .where(ChargingSwitch.tenant_id == tenant_id)
        .order_by(
            (ChargingSwitch.status == SwitchState.on).desc(),
            ChargingSwitch.created_at.desc(),
        )
        .limit(1)
    )


def refuse_blocked(db: Session, tenant_id: UUID) -> None:
    """Every module's reason why charging must not run like this."""
    for contributed in active_contributions(CHARGE_BLOCKERS):
        port: ChargeBlocker = contributed.target  # type: ignore[attr-defined]
        if why := port.why_not(db, tenant_id):
            raise ConflictError(why, code="blocked")


def may_charge(db: Session, tenant_id: UUID, asked_for: date) -> bool:
    """Whether a run may begin a charge for what happened on ``asked_for``."""
    from_day = charging_from(db, tenant_id)
    return from_day is not None and asked_for >= from_day


def begun_on(db: Session, tenant_id: UUID, charge: Any) -> date:
    """The company's day on which what this charge is of began: what its source
    declares, else the start of its period, else of the use, else the day it is
    due. Compared with the switch's first day."""
    from dotmac_money_flows.charging import declared_begun  # it imports this

    at = (
        declared_begun(db, tenant_id, charge.key)
        or charge.starts_at
        or (charge.used_in[0] if charge.used_in else None)
        or charge.due_at
    )
    return company_day(db, tenant_id, at)


def begun_with(db: Session, tenant_id: UUID) -> tuple[UUID, date] | None:
    """The switch a run begins with, as ``(id, first day)``; None: charging is
    off or shut. Read before anything else is asked of the switch: the last
    check wants exactly this one."""
    if charging_from(db, tenant_id) is None:
        return None
    found = db.execute(_on(tenant_id)).first()
    return None if found is None else (found.id, found.from_day)


def _on(tenant_id: UUID) -> Any:
    return select(ChargingSwitch.id, ChargingSwitch.from_day).where(
        ChargingSwitch.tenant_id == tenant_id,
        ChargingSwitch.status == SwitchState.on,
    )


def still_charging(
    db: Session, tenant_id: UUID, began: tuple[UUID, date] | None
) -> None:
    """The last thing of a transaction that began a charge by itself: asked
    again under a shared lock on the switch, so switching off either comes
    first and nothing is saved, or waits for this save. ``began`` is
    ``begun_with`` of the run: switched off and on again meanwhile, also for the
    same first day, is another switch, and nothing is saved.

    No deadlock: only switching on and off write a switch, and they lock no
    service, account, invoice or waiting charge."""
    found = None
    if began is not None and charging_from(db, tenant_id) is not None:
        found = db.execute(_on(tenant_id).with_for_update(read=True)).first()
    if found is None or (found.id, found.from_day) != began:
        raise SwitchedOff()


class _Details:
    """For ``brand_profiles.details_in_use``: while charging is on, what an
    invoice prints of the company can't be taken away."""

    def in_use(self, db: Session, tenant_id: UUID) -> bool:
        # also while a pause or a connection shuts it: until it is switched off
        return shut_by_code(db) is None and _switched_on(db, tenant_id) is not None


DETAILS_IN_USE: Final = _Details()


def would_ask(
    ctx: ListContext, record_id: str, values: Mapping[str, Any] | None = None
) -> Worked:
    """What the next run would ask, if this switch were on, and what the answer
    about prepaid stops would mean."""
    switch = ctx.db.scalar(
        select(ChargingSwitch).where(
            ChargingSwitch.tenant_id == ctx.tenant_id,
            ChargingSwitch.id == UUID(record_id),
        )
    )
    if switch is None:
        return Worked()
    found: list[WouldAsk] = []
    say_missing(CHARGE_PREVIEWS)
    say_missing(CHARGE_BLOCKERS)  # what would hold the switch and is not asked
    for contributed in active_contributions(CHARGE_PREVIEWS):
        port: ChargePreview = contributed.target  # type: ignore[attr-defined]
        found.extend(port.would_ask(ctx, switch.from_day))
    totals: dict[str, Decimal] = {}
    for one in found:
        if not one.currency:
            continue
        totals[one.currency] = totals.get(one.currency, Decimal(0)) + one.total
    found.append(WouldAsk("Used days asked again", 0, counted=False))
    values = values or {}
    stops: list[tuple[str, str]] = []
    if answer := values.get("stop_unpaid"):
        stops = stop_rows(
            ctx.db,
            ctx.tenant_id,
            str(answer) in STOPPING,
            SWITCH,
            STOP,
            str(answer) == StopUnpaid.yes_without_warning,
        )
    if shut_by_code(ctx.db):
        stops.append((STOPS_SHUT, ""))
    if _ran_before_restore(ctx.db, ctx.tenant_id):
        stops.append((_RESTORED, ""))
    if not in_production():
        if named := outward(ctx.db, ctx.tenant_id).said_test:
            stops.append((f"Said to reach nobody real: {', '.join(named)}", ""))
    return Worked(
        columns=("What", "Services", "Before tax", "Oldest day"),
        rows=tuple(
            (
                one.what,
                str(one.services) if one.counted else "not counted",
                f"{one.currency} {one.total:,.2f}" if one.currency else "",
                "" if one.oldest is None else one.oldest.isoformat(),
            )
            for one in found
        )
        + tuple((what, count, "", "") for what, count in stops),
        totals=tuple(sorted(totals.items())),
    )


def would_wait(ctx: ListContext) -> Worked:
    """What still waits for money, and the next payment pays also while off."""
    from dotmac_money_flows.waiting_money import MoneyWaiting

    found = ctx.db.execute(
        select(MoneyWaiting.currency, sa.func.count(), sa.func.sum(MoneyWaiting.amount))
        .where(MoneyWaiting.tenant_id == ctx.tenant_id)
        .group_by(MoneyWaiting.currency)
        .order_by(MoneyWaiting.currency)
    ).all()
    return Worked(
        columns=("Still waiting for money", "Charges", "To pay"),
        rows=tuple(
            ("Paid by the next money", str(count), f"{code} {total:,.2f}")
            for code, count, total in found
        ),
        totals=tuple((code, total) for code, _count, total in found),
    )


def only_one(_locked: Any, record: Any, act: Any, _now: datetime) -> Iterable[Any]:
    """Switching on: once, and only while an invoice can be made at all."""
    db = object_session(record)
    assert db is not None
    if why := shut_by_code(db):
        raise ConflictError(why, code="blocked")
    if missing := missing_details(db, record.tenant_id):
        raise ConflictError(
            f"Invoices can't be made: set {missing} on the Organisation page first.",
            code="blocked",
        )
    if _switched_on(db, record.tenant_id) is not None:
        raise ConflictError(
            "Charging is on already: switch it off first.", code="blocked"
        )
    if outside_paused(db):
        raise ConflictError(_PAUSED, code="blocked")
    if why := reaches_real_people(db, record.tenant_id):
        raise ConflictError(why, code="blocked")
    # the answer is saved first, so that a blocker about the stop message is
    # asked only where stops apply; a refusal takes it back with everything
    answer = str(act.values.get("stop_unpaid"))
    without = answer == StopUnpaid.yes_without_warning
    with answering(db, without):
        choose_stops(db, record.tenant_id, stop=answer in STOPPING, why=record.why)
        refuse_blocked(db, record.tenant_id)
    record.database_mark = _here(db)
    record.without_warning = without
    return ()


def _why_nothing(db: Session, scope: Any, ids: Any, viewer: object) -> dict[UUID, str]:
    """Beside each switch that is on and charges nothing here."""
    on = db.execute(
        select(ChargingSwitch.id, ChargingSwitch.database_mark).where(
            ChargingSwitch.tenant_id == scope.tenant_id,
            ChargingSwitch.id.in_(ids),
            ChargingSwitch.status == SwitchState.on,
        )
    )
    said = {row.id: why_shut(db, scope.tenant_id, row.database_mark) for row in on}
    return {row_id: why for row_id, why in said.items() if why}


WHY_NOTHING: Final = computed("why_nothing", "Why nothing is charged", _why_nothing)


__all__ = [
    "CHARGE_BLOCKERS",
    "CHARGE_PREVIEWS",
    "DETAILS_IN_USE",
    "READ",
    "STOP",
    "STOPPING",
    "STOPS_SHUT",
    "SWITCH",
    "WHY_NOTHING",
    "ChargeBlocker",
    "ChargePreview",
    "ChargingSwitch",
    "StopUnpaid",
    "SwitchState",
    "SwitchedOff",
    "WouldAsk",
    "begun_with",
    "charging_from",
    "charging_is_on_here",
    "first_charging_from",
    "may_charge",
    "only_one",
    "pressed_switch",
    "reaches_real_people",
    "refuse_blocked",
    "say_without_warning",
    "shut_by_code",
    "still_charging",
    "stops_without_warning",
    "why_shut",
    "would_ask",
    "would_wait",
]
