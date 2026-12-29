"""What subscriptions asks about money, in one place. The base asks here and
imports nothing that owns money.

Two points. ``subscriptions.money`` has one giver at most, whoever charges; with
nobody there are no accounts, nothing is off for money and charging is off.
``subscriptions.account_closed`` is a road of its own: whether an account is
closed is billing's fact, and billing says it with or without whoever charges.
A check of a module that is switched off still counts, and one that can't answer
is a no.

The base reads and asks money through this file only. With nobody a question is
answered "none", and whatever would ask, hold or credit money is refused: never a
silent yes. No file but the charging composition names money flows: its value
objects are built by the giver, through this file, and with nobody there is none
to build."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Final, cast
from uuid import UUID

from dotmac_kernel.contributions import Check, active_contributions, partner
from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import ConflictError
from sqlalchemy.orm import Session

from dotmac_subscriptions.statuses import NotCharged

MONEY_POINT: Final = "subscriptions.money"
#: For annotations only: money flows' ``ChargeV1``, ``RatedChargeKeyV1`` and
#: ``PeriodOwed``, which this side hands on and never reads the type of.
Charge = Any
ChargeKey = Any
Owed = Any
ACCOUNT_CLOSED_POINT: Final = "subscriptions.account_closed"


def _giver() -> Any:
    return partner(MONEY_POINT)


def charged_here() -> bool:
    """Whether this application has somebody who charges."""
    return _giver() is not None


def made_here() -> dict[str, Any]:
    """What a service made now says about who charges it: with nobody here,
    another system does, and it says why nothing is asked."""
    if charged_here():
        return {}
    return {
        "charged_elsewhere": True,
        "not_charged": NotCharged.charged_elsewhere,
    }


def refusals() -> tuple[type[Exception], ...]:
    """What the charging side raises when it says no; for an ``except``. With
    nobody, nothing is raised by it."""
    giver = _giver()
    return () if giver is None else (giver.FundedChargeRefused,)


def documents_refusals() -> tuple[type[Exception], ...]:
    giver = _giver()
    return () if giver is None else (giver.DocumentsRefused,)


def _asking() -> Any:
    giver = _giver()
    if giver is None:
        raise ConflictError("Charged elsewhere", code="charged_elsewhere")
    return giver


def _checks() -> tuple[Check, ...]:
    return cast("tuple[Check, ...]", active_contributions(ACCOUNT_CLOSED_POINT))


def account_closed(db: Session, tenant_id: UUID, account_id: UUID) -> bool:
    """Nothing new is sold on a closed account. Without billing there are no
    accounts, so there is nothing to refuse."""
    return any(check.ask(db, tenant_id, account_id) for check in _checks())


def charge(**said: Any) -> Any:
    """A charge as money flows writes one; None with nobody who charges."""
    giver = _giver()
    return None if giver is None else giver.ChargeV1(**said)


def charge_key(*said: Any) -> Any:
    """The key of a charge; None with nobody, and no charge stands under it."""
    giver = _giver()
    return None if giver is None else giver.RatedChargeKeyV1(*said)


def period_owed(**said: Any) -> Any:
    giver = _giver()
    return None if giver is None else giver.PeriodOwed(**said)


def would_ask(*said: Any, **named: Any) -> Any:
    """A row of what the charge run would ask. Only the charging side asks."""
    return _asking().WouldAsk(*said, **named)


def open_charges(db: Session, tenant_id: UUID, source_system: str) -> Any:
    """Refused with nobody: "none open" would read as "all is settled"."""
    return _asking().open_charges(db, tenant_id, source_system)


def standing_charges(db: Session, tenant_id: UUID, keys: Any) -> Any:
    return _asking().standing_charges(db, tenant_id, keys)


def refused(code: str) -> Exception:
    """The charging side's own refusal, to raise."""
    giver = _giver()
    if giver is None:
        return ConflictError("Charged elsewhere", code="charged_elsewhere")
    return giver.FundedChargeRefused(code)


def accounts_of(
    db: Session, tenant_id: UUID, customer_id: UUID | None
) -> tuple[tuple[UUID, str], ...]:
    """``(id, currency)`` of the customer's accounts."""
    giver = _giver()
    return () if giver is None else giver.accounts_of(db, tenant_id, customer_id)


def charging_from(db: Session, tenant_id: UUID) -> date | None:
    """The day charging runs from; None: it is off."""
    giver = _giver()
    return None if giver is None else giver.charging_from(db, tenant_id)


def charging_since(db: Session, tenant_id: UUID, now: datetime) -> date | None:
    """The day charging runs from, once that day has come; None: it is off, or
    its day is still ahead. What asks money by itself asks this."""
    from_day = charging_from(db, tenant_id)
    if from_day is None or from_day > company_day(db, tenant_id, now):
        return None
    return from_day


def begun_with(db: Session, tenant_id: UUID) -> tuple[UUID, date] | None:
    """The switch a run begins with; None: charging is off. Read before the
    run's own look at the switch, and handed to ``still_charging``."""
    giver = _giver()
    return None if giver is None else giver.begun_with(db, tenant_id)


def still_charging(
    db: Session, tenant_id: UUID, began: tuple[UUID, date] | None
) -> None:
    """The last thing of a transaction that began a charge by itself: refused,
    and nothing saved, where charging was switched off meanwhile, also if it is
    on again."""
    _asking().still_charging(db, tenant_id, began)


def switched_off() -> tuple[type[Exception], ...]:
    """What ``still_charging`` raises; for an ``except``."""
    giver = _giver()
    return () if giver is None else (giver.SwitchedOff,)


def stops_apply(db: Session, tenant_id: UUID) -> bool:
    """Whether an unpaid prepaid charge stops a service here."""
    giver = _giver()
    return giver is not None and giver.stops_apply(db, tenant_id)


def stops_shut(db: Session) -> bool:
    """Whether the charging side's code keeps every stop for non-payment back:
    then none is warned of either."""
    giver = _giver()
    return giver is not None and giver.shut_by_code(db) is not None


def stops_without_warning(db: Session, tenant_id: UUID) -> bool:
    """Whether the company chose to stop unpaid services without warning."""
    giver = _giver()
    return giver is not None and giver.stops_without_warning(db, tenant_id)


def stops_unheard(db: Session, tenant_id: UUID) -> dict[str, datetime]:
    """Services whose stop waits because nothing reached the customer."""
    giver = _giver()
    return {} if giver is None else giver.stops_unheard(db, tenant_id)


def first_charging_from(db: Session, tenant_id: UUID) -> date | None:
    """The day charging first ran from, also if it is off now; None: never."""
    giver = _giver()
    return None if giver is None else giver.first_charging_from(db, tenant_id)


def prepaid_period_differs(
    db: Session,
    tenant_id: UUID,
    account_id: UUID,
    unit: str,
    count: int,
    at: datetime,
) -> bool:
    """Whether a price per period can't be charged ahead to this account."""
    giver = _giver()
    return giver is not None and giver.prepaid_period_differs(
        db, tenant_id, account_id, unit, count, at
    )


def recheck_waiting(db: Session, tenant_id: UUID, account_id: UUID) -> None:
    """A charge got smaller: the account's waiting ones are tried again."""
    giver = _giver()
    if giver is not None:
        giver.recheck_waiting(db, tenant_id, account_id)


def service_access(db: Session, tenant_id: UUID, service_ref: str) -> tuple[bool, int]:
    """``(off for money, version)``; with nobody, not off."""
    giver = _giver()
    if giver is None:
        return False, 0
    return giver.service_access(db, tenant_id, service_ref)


def may_stop_service(db: Session, tenant_id: UUID, service_ref: str) -> bool:
    giver = _giver()
    return giver is not None and giver.may_stop_service(db, tenant_id, service_ref)


def charge_state(db: Session, tenant_id: UUID, key: Any) -> Any:
    giver = _giver()
    return None if giver is None else giver.charge_state(db, tenant_id, key)


def charge_stopped(db: Session, tenant_id: UUID, key: Any) -> bool:
    """A person pressed "Stop": the charge is never asked again."""
    giver = _giver()
    return giver is not None and giver.charge_stopped(db, tenant_id, key)


def may_have_been_billed(db: Session, tenant_id: UUID, charge: Any) -> bool:
    """Asked now it would wait for a person: it may have been billed before a
    restore."""
    giver = _giver()
    return giver is not None and giver.may_have_been_billed(db, tenant_id, charge)


def needs_period(db: Session, tenant_id: UUID, account_id: UUID, at: datetime) -> bool:
    giver = _giver()
    return False if giver is None else giver.needs_period(db, tenant_id, account_id, at)


def covers_again(
    db: Session, tenant_id: UUID, account_id: UUID, key: Any, **said: Any
) -> bool:
    giver = _giver()
    return (
        False
        if giver is None
        else giver.covers_again(db, tenant_id, account_id, key, **said)
    )


def total_again(db: Session, tenant_id: UUID, charge: Charge) -> Decimal | None:
    giver = _giver()
    return None if giver is None else giver.total_again(db, tenant_id, charge)


def may_charge(db: Session, tenant_id: UUID, asked_for: date) -> bool:
    giver = _giver()
    return False if giver is None else giver.may_charge(db, tenant_id, asked_for)


def has_unpaid_invoices(
    db: Session, tenant_id: UUID, account_id: UUID, code: str, **said: Any
) -> bool:
    giver = _giver()
    return (
        False
        if giver is None
        else giver.has_unpaid_invoices(db, tenant_id, account_id, code, **said)
    )


def free_to_hold(db: Session, scope: Any, account_id: UUID) -> Decimal:
    giver = _giver()
    return Decimal(0) if giver is None else giver.free_to_hold(db, scope, account_id)


def next_period_asked(db: Session, tenant_id: UUID, period_id: UUID) -> bool:
    giver = _giver()
    return False if giver is None else giver.next_period_asked(db, tenant_id, period_id)


def waiting_in_order(
    db: Session, tenant_id: UUID, account_id: UUID, at: datetime
) -> Any:
    giver = _giver()
    return (
        [] if giver is None else giver.waiting_in_order(db, tenant_id, account_id, at)
    )


def waits_behind_services(
    db: Session, tenant_id: UUID, key: Any, service_ref: str | None
) -> bool:
    giver = _giver()
    return (
        False
        if giver is None
        else giver.waits_behind_services(db, tenant_id, key, service_ref)
    )


def ask_for_charges(*said: Any, **named: Any) -> Any:
    return _asking().ask_for_charges(*said, **named)


def credit_unused(*said: Any, **named: Any) -> Any:
    return _asking().credit_unused(*said, **named)


def lock_account(*said: Any, **named: Any) -> None:
    _asking().lock_account(*said, **named)


def release_next_period(*said: Any, **named: Any) -> None:
    _asking().release_next_period(*said, **named)


def ask_for_next_period(*said: Any, **named: Any) -> Any:
    return _asking().ask_for_next_period(*said, **named)


def hold_next_period(*said: Any, **named: Any) -> Any:
    return _asking().hold_next_period(*said, **named)


def tax_on(*said: Any, **named: Any) -> Any:
    return _asking().tax_on(*said, **named)


def unused_money(*said: Any, **named: Any) -> Any:
    return _asking().unused_money(*said, **named)


__all__ = ["ACCOUNT_CLOSED_POINT", "MONEY_POINT"]
