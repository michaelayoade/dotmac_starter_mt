"""The warning before a prepaid service stops.

The service stops when its paid time ends; this only says so beforehand, once
per paid period. The message is checked again as it is sent: somebody who has
paid meanwhile gets nothing. Who a customer is told at is the application's to
say (``bind_customer_people``)."""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.audit_record import running_job
from dotmac_kernel.display import settings_display
from dotmac_kernel.jobs import JobOutcome
from dotmac_kernel.models import Party, PartyRoleGrant, Role
from dotmac_kernel.money import DEFAULT_ROUNDING
from dotmac_kernel.notice_road import (
    full_days_since,
    notice_accepted_at,
    notice_state,
    notice_unreached_since,
)
from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.settings_models import DomainSetting, DomainSettingHistory
from dotmac_kernel.settings_resolver import resolve, resolve_value
from dotmac_template_studio import (
    NOTICE_POINT as NOTICE_POINT,
)
from dotmac_template_studio import (
    NoticeType,
    cannot_send,
    raise_notice,
    standing,
)
from dotmac_template_studio import (
    message_accepted_at as message_accepted_at,
)
from dotmac_template_studio import (
    message_state as message_state,
)
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from dotmac_subscriptions.charges import (
    _asked,
    _discounted,
    _in_force,
    _line,
    _versions,
    line_state,
    money_is_there,
)
from dotmac_subscriptions.kept_on import never_stopped_for_money
from dotmac_subscriptions.models import (
    Offer,
    SubscriptionContract,
    SubscriptionLineCharge,
    SubscriptionPlanChange,
)
from dotmac_subscriptions.money import (
    needs_period,
    refusals,
    stops_apply,
    stops_shut,
)
from dotmac_subscriptions.next_hold import ON_GIVEN_BACK
from dotmac_subscriptions.renewal_reads import ahead, next_taken
from dotmac_subscriptions.rows import NOBODY_REACHED, said_row
from dotmac_subscriptions.settings import (
    DISCOUNT_NOTICE_DAYS,
    PREPAID_AFTER_DAYS,
    PREPAID_WARN_DAYS,
    UNREACHED_DAYS,
    UNREACHED_ROLES,
)
from dotmac_subscriptions.statuses import ENDED, POSTPAID_CHARGED, PREPAID_CHARGED
from dotmac_subscriptions.stop_told_answer import stop_without_warning
from dotmac_subscriptions.upgrade_back import bounced_unpaid

#: ``people(db, tenant_id, customer_id)``: the parties to tell, bound by the app.
_PEOPLE: list[Callable[[Session, UUID, UUID], Sequence[UUID]]] = []


def bind_customer_people(
    people: Callable[[Session, UUID, UUID], Sequence[UUID]],
) -> None:
    _PEOPLE[:] = [people]


def _about(key: str) -> tuple[UUID, date, UUID | None] | None:
    """The account, day and customer of ``word:account:day:customer``, with or
    without a print of what was said behind it."""
    try:
        _, account, day, customer = key.split(":")[:4]
        return (
            UUID(account),
            date.fromisoformat(day),
            None if customer == "-" else UUID(customer),
        )
    except ValueError:
        return None


def _key(word: str, account: UUID, day: date, customer: UUID | None) -> str:
    return f"{word}:{account}:{day.isoformat()}:{customer or '-'}"


def _print(*said: str) -> str:
    """A short print of what a message says, kept in its key."""
    return hashlib.sha256("|".join(said).encode()).hexdigest()[:10]


def _name(contract: SubscriptionContract) -> str:
    return contract.service_number or contract.description or ""


def _renewing(
    db: Session, tenant_id: UUID, now: datetime, account: UUID | None = None
) -> list[Any]:
    """The prepaid services that renew from a balance and go on."""
    query = select(SubscriptionContract).where(
        SubscriptionContract.tenant_id == tenant_id,
        SubscriptionContract.status.in_(PREPAID_CHARGED),
        SubscriptionContract.billing_account_id.is_not(None),
        SubscriptionContract.charged_elsewhere.is_(False),
    )
    if account is not None:
        query = query.where(SubscriptionContract.billing_account_id == account)
    found = []
    for contract in db.scalars(query.order_by(SubscriptionContract.id)).all():
        if contract.planned_step == "end":
            continue
        try:
            if needs_period(db, tenant_id, contract.billing_account_id, now):
                continue
        except refusals():
            continue
        found.append(contract)
    return found


#: said where the amount can't be worked out
_UNSAID: Final = "what the next period costs beyond your unused money"


@dataclass(frozen=True)
class _Said:
    """What one customer is to hear about one account."""

    amount: str
    #: (service, the day it is paid until), None: it waits for money now.
    services: tuple[tuple[str, date | None], ...]
    #: (contract, the day of its end that is named)
    ending: tuple[tuple[UUID, date], ...] = ()


def _played(
    db: Session,
    tenant_id: UUID,
    now: datetime,
    account: UUID,
    customer: UUID | None,
    through: date,
) -> _Said | None:
    """Everything of this customer's services that waits or falls due up to
    ``through``, and the one amount that pays it; None where the unused money
    does, or nothing of theirs is concerned."""
    theirs = {
        contract.id: contract
        for contract in _renewing(db, tenant_id, now, account)
        if contract.customer_id == customer
        and not never_stopped_for_money(db, tenant_id, contract.id)
    }
    if not theirs:
        return None
    played = ahead(db, tenant_id, account, through, now)
    paid, _ = played.covered(played.have.amount)
    missed = [
        one
        for one in played.items
        if one.contract_id in theirs and not any(one is other for other in paid)
    ]
    short = played.to_add(lambda one: one.contract_id in theirs)
    if short is not None:
        # an extra alone stops no service
        if not any(one.first for one in missed):
            return None
    elif not any(one.contract_id in theirs and one.first for one in played.items):
        return None
    today = now.astimezone(settings_display(db, tenant_id).timezone).date()
    days: dict[UUID, date | None] = {}
    extras: set[UUID] = set()
    for one in missed if short is not None else played.items:
        if one.contract_id not in theirs:
            continue
        # a day that is here or past: it waits for money now
        until = None if one.day <= today else one.day
        if one.first:
            if one.contract_id not in days or until is None:
                days[one.contract_id] = until
        else:
            extras.add(one.contract_id)
    for key in extras:
        days.setdefault(key, None)
    services = tuple(
        (
            _name(theirs[key]) + (" with its extras" if key in extras else ""),
            until,
        )
        for key, until in days.items()
    )
    amount = _UNSAID if short is None else f"{short.currency.code} {short.amount:,f}"
    return _Said(
        amount, services, tuple((k, until) for k, until in days.items() if until)
    )


def _listed(services: Sequence[tuple[str, date | None]]) -> str:
    return "; ".join(
        f"{name}, waiting for money"
        if until is None
        else f"{name}, paid until {until:%d %B %Y}"
        for name, until in services
    )


def _warning(said: _Said) -> dict[str, Any] | None:
    """What the warning says; None: no day is coming."""
    coming = [until for _, until in said.services if until]
    if not coming:
        return None
    return {
        "service": _listed(sorted(said.services, key=str)),
        "ends_on": min(coming),
        "amount": said.amount,
    }


def _warning_print(values: dict[str, Any]) -> str:
    return _print(values["service"], values["ends_on"].isoformat(), values["amount"])


def _paid_no_longer(db: Session, tenant_id: UUID, key: str) -> str | None:
    """Why the warning is no longer what it would say now; None: send it. The
    next run of the job says it anew where there is still something to say."""
    about = _about(key)
    if about is None:
        return "not running"
    account, through, customer = about
    if stops_shut(db) or not stops_apply(db, tenant_id):
        return "unpaid services aren't stopped"
    said = _played(db, tenant_id, datetime.now(UTC), account, customer, through)
    values = None if said is None else _warning(said)
    if values is None:
        return "paid, ended or covered"
    if key.split(":")[4:] != [_warning_print(values)]:
        return "what it says has changed"
    return None


PREPAID_GIVEN_BACK = NoticeType(
    code="subscriptions.prepaid_given_back",
    label="Money paid ahead is unused again",
    variables=("service", "reason", "paid_until"),
    audiences=("customer",),
    outside=("customer",),
    sample={
        "service": "SVC-000123",
        "reason": "the service ended",
        "paid_until": "31 January 2027",
    },
)


def _tell_given_back(db: Session, row: Any, reason: str, now: datetime) -> None:
    contract = db.get(SubscriptionContract, row.contract_id)
    if contract is None:
        return
    customer = contract.customer_id
    people = () if customer is None else _PEOPLE[0](db, row.tenant_id, customer)
    paid_until = "the end of the paid time"
    history = _asked(db, row.tenant_id, row.line_key)
    for past in reversed(history):
        state = line_state(db, row.tenant_id, past)
        if state is not None and state.ends_at is not None:
            until = state.ends_at + timedelta(days=past.moved_days)
            zone = settings_display(db, row.tenant_id).timezone
            paid_until = f"{until.astimezone(zone):%d %B %Y}"
            break
    raise_notice(
        db,
        row.tenant_id,
        PREPAID_GIVEN_BACK,
        key=f"given_back:{row.id}",
        values={
            "service": _name(contract),
            "reason": reason,
            "paid_until": paid_until,
        },
        audiences={"customer": list(people)},
        now=now,
    )


ON_GIVEN_BACK[:] = [_tell_given_back]


PREPAID_ENDS = NoticeType(
    code="subscriptions.prepaid_ends",
    label="Prepaid service ends soon",
    variables=("service", "ends_on", "amount"),
    audiences=("customer",),
    outside=("customer",),
    channels=("email",),
    still_valid=_paid_no_longer,
    must_check=True,
    warns_of_stop=True,
    types={"ends_on": "date"},
    sample={
        "service": "SVC-000001, paid until 31 January 2027",
        "ends_on": "2027-01-31",
        "amount": "NGN 1,000",
    },
)


def _still_to_stop(db: Session, tenant_id: UUID, key: str) -> str | None:
    """Why the message about money that went back is no longer true; None: send
    it."""
    _, line_key, number, stops_on = key.split(":")
    if stops_shut(db) or not stops_apply(db, tenant_id):
        return "unpaid services aren't stopped"
    history = _asked(db, tenant_id, UUID(line_key))
    if not history:
        return "gone"
    contract = db.get(SubscriptionContract, history[-1].contract_id)
    if contract is None or str(contract.status) not in PREPAID_CHARGED:
        return "not running"
    if history[-1].number != int(number):
        return "paid or asked again"
    zone = settings_display(db, tenant_id).timezone
    if date.fromisoformat(stops_on) < datetime.now(UTC).astimezone(zone).date():
        return "the stop day it names has passed"
    last = history[-1]
    if money_is_there(
        db, tenant_id, contract, last, datetime.now(UTC), last.bounce_needs
    ):
        return "money covers the next period"
    return None


PREPAID_BOUNCED = NoticeType(
    code="subscriptions.prepaid_stop",
    label="A payment did not go through: the prepaid service will stop",
    variables=("service", "stops_on"),
    audiences=("customer",),
    outside=("customer",),
    channels=("email",),
    still_valid=_still_to_stop,
    must_check=True,
    warns_of_stop=True,
    may_opt_out=False,
    types={"stops_on": "date"},
    sample={"service": "SVC-000001", "stops_on": "2027-01-31"},
)


def _may_pay_ahead(db: Session, tenant_id: UUID, account: UUID) -> bool:
    try:
        return not needs_period(db, tenant_id, account, datetime.now(UTC))
    except refusals():  # no terms yet: they may say "ahead"
        return True


class _StopMessageCanGo:
    """Charging is not switched on while prepaid customers couldn't be told
    that a service will stop."""

    def why_not(self, db: Session, tenant_id: UUID) -> str | None:
        if not stops_apply(db, tenant_id):
            return None  # nothing stops, so there is nothing to warn of
        accounts = db.scalars(
            select(SubscriptionContract.billing_account_id)
            .where(
                SubscriptionContract.tenant_id == tenant_id,
                SubscriptionContract.status.in_(PREPAID_CHARGED),
                SubscriptionContract.billing_account_id.is_not(None),
            )
            .distinct()
        ).all()
        if not any(_may_pay_ahead(db, tenant_id, account) for account in accounts):
            return None
        notices = [PREPAID_BOUNCED]
        if not stop_without_warning(db, tenant_id):
            notices.append(PREPAID_ENDS)
        for notice in notices:
            why = cannot_send(db, tenant_id, notice)
            if why is not None:
                return (
                    f'Prepaid customers can\'t be sent "{notice.label}": {why}. '
                    "Set up its sender and text under Messages first."
                )
        return None


STOP_MESSAGE_CAN_GO = _StopMessageCanGo()


def _still_to_go_back(db: Session, tenant_id: UUID, key: str) -> str | None:
    """Why the message about an unpaid change is no longer true; None: send it."""
    _, change_id, back_on = key.split(":")
    change = db.get(SubscriptionPlanChange, UUID(change_id))
    if change is None or change.tenant_id != tenant_id or change.state != "applied":
        return "gone"
    zone = settings_display(db, tenant_id).timezone
    if date.fromisoformat(back_on) < datetime.now(UTC).astimezone(zone).date():
        return "the day it names has passed"
    if bounced_unpaid(db, tenant_id, change) is None:
        return "paid"
    return None


UPGRADE_UNPAID = NoticeType(
    code="subscriptions.upgrade_unpaid",
    label="A change of plan is not paid: the service will go back",
    variables=("service", "plan", "old_plan", "back_on"),
    audiences=("customer",),
    outside=("customer",),
    channels=("email",),
    still_valid=_still_to_go_back,
    must_check=True,
    may_opt_out=False,
    types={"back_on": "date"},
    sample={
        "service": "SVC-000001",
        "plan": "Plan 20",
        "old_plan": "Plan 10",
        "back_on": "2027-01-31",
    },
)


def tell_upgrade_unpaid(
    db: Session,
    tenant_id: UUID,
    contract: Any,
    change: Any,
    bounced: datetime,
    now: datetime,
) -> datetime | None:
    """Raise the message once for this day; when it was handed over."""
    new = db.get(Offer, change.plan_id)
    before = _in_force(_versions(db, tenant_id, contract.id), _aware(change.changed_at))
    line = (
        None
        if before is None
        else _line(db, tenant_id, before.id, change.contract_line_key)
    )
    key = f"upgrade:{change.id}:{change.back_on.isoformat()}"
    people = (
        ()
        if contract.customer_id is None or not _PEOPLE
        else _PEOPLE[0](db, tenant_id, contract.customer_id)
    )
    raise_notice(
        db,
        tenant_id,
        UPGRADE_UNPAID,
        key=key,
        values={
            "service": contract.service_number or contract.description or "",
            "plan": "" if new is None else new.name,
            "old_plan": "" if line is None else line.description or "",
            "back_on": change.back_on,
        },
        audiences={"customer": list(people)},
        now=now,
    )
    # who is not reached is listed to staff as for a stop
    row = SimpleNamespace(
        bounce_asked_at=bounced, contract_line_key=change.id, number=0
    )
    return _handed(
        db,
        tenant_id,
        UPGRADE_UNPAID.code,
        key,
        change.back_told_at,
        contract,
        row,
        now,
        # no service stops here: collections' setting still decides
        anyway=True,
    )


PREPAID_UNREACHED = NoticeType(
    code="subscriptions.prepaid_stop_not_reached",
    label="A customer whose payment bounced has not been reached",
    variables=("service",),
    audiences=("staff",),
    outside=(),
    channels=("email",),
    sample={"service": "SVC-000001"},
)


def _not_reached(
    db: Session, tenant_id: UUID, contract: Any, row: Any, now: datetime
) -> None:
    """After the set days without the customer being reached, staff are told
    once; a person decides ("What waits for me")."""
    days = int(str(_value(db, tenant_id, UNREACHED_DAYS)))
    asked = row.bounce_asked_at
    if asked is None or now - _aware(asked) < timedelta(days=days):
        return
    named = tuple(
        role.strip()
        for role in str(_value(db, tenant_id, UNREACHED_ROLES) or "").split(",")
        if role.strip()
    )
    named = named or tuple(str(UNREACHED_ROLES.default).split(","))
    if not _anybody_in(db, tenant_id, named):
        named = (*named, "admin")  # nobody told is the fault this repairs
    raise_notice(
        db,
        tenant_id,
        PREPAID_UNREACHED,
        key=f"unreached:{row.contract_line_key}:{row.number}",
        values={"service": contract.service_number or contract.description or ""},
        roles=named,
    )


def _anybody_in(db: Session, tenant_id: UUID, roles: tuple[str, ...]) -> bool:
    return (
        db.scalar(
            select(Party.id)
            .join(
                PartyRoleGrant,
                (PartyRoleGrant.party_id == Party.id)
                & (PartyRoleGrant.tenant_id == Party.tenant_id),
            )
            .join(
                Role,
                (Role.id == PartyRoleGrant.role_id)
                & (Role.tenant_id == PartyRoleGrant.tenant_id),
            )
            .where(
                Party.tenant_id == tenant_id,
                Party.is_active.is_(True),
                Role.slug.in_(roles),
            )
            .limit(1)
        )
        is not None
    )


def _value(db: Session, tenant_id: UUID, spec: Any) -> Any:
    return resolve_value(db, spec.domain, spec.key, tenant_id=tenant_id)


def _aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def tell_bounced_stop(
    db: Session,
    tenant_id: UUID,
    contract: Any,
    row: Any,
    stops_on: date,
    now: datetime,
) -> datetime | None:
    """Raise the message once for this stop day; when it was handed over, or
    ``NOBODY_REACHED``."""
    if stops_shut(db):
        return None  # shut in code: nobody is warned, and nothing waits out
    if row.bounce_asked_at is None:
        row.bounce_asked_at = now
    decided = row.bounce_decided_at
    # a press from before this bounce, on a service that only waited, says nothing
    if decided is not None and _aware(decided) >= _aware(row.bounce_asked_at):
        return _aware(decided)  # a person let the stop go on
    key = f"bounce:{row.contract_line_key}:{row.number}:{stops_on.isoformat()}"
    people = (
        ()
        if contract.customer_id is None or not _PEOPLE
        else _PEOPLE[0](db, tenant_id, contract.customer_id)
    )
    raise_notice(
        db,
        tenant_id,
        PREPAID_BOUNCED,
        key=key,
        values={
            "service": contract.service_number or contract.description or "",
            "stops_on": stops_on,
        },
        audiences={"customer": list(people)},
        stops_on=stops_on,
        now=now,
    )
    handed = _handed(
        db, tenant_id, PREPAID_BOUNCED.code, key, row.bounce_told_at, contract, row, now
    )
    if handed is None and _nobody_reached(db, tenant_id, row, now):
        return NOBODY_REACHED
    return handed


def _nobody_reached(db: Session, tenant_id: UUID, row: Any, now: datetime) -> bool:
    days = int(
        str(
            resolve_value(
                db,
                SettingDomain("money_flows_service_stops"),
                "unreached_stop_days",
                tenant_id=tenant_id,
                default=0,
            )
            or 0
        )
    )
    if days < 1:
        return False  # only a person
    first = notice_unreached_since(
        db,
        tenant_id,
        PREPAID_BOUNCED.code,
        f"bounce:{row.contract_line_key}:{row.number}:",
    )
    return first is not None and full_days_since(_aware(first), days, now)


def _handed(
    db: Session,
    tenant_id: UUID,
    code: str,
    key: str,
    told: datetime | None,
    contract: Any,
    row: Any,
    now: datetime,
    *,
    anyway: bool = False,
) -> datetime | None:
    """When the warning was handed over; None: not yet, and after a while the
    staff are told. ``anyway``: collections' "stop whom no warning reaches"."""
    state = notice_state(db, tenant_id, code, key)
    if state in ("accepted", "delivered"):
        return notice_accepted_at(db, tenant_id, code, key) or told or now
    # collections' setting; off at the start, and off where it isn't there
    if (
        anyway
        and state != "unknown"
        and resolve_value(
            db,
            SettingDomain("collections"),
            "chasing.stop_when_not_reached",
            tenant_id=tenant_id,
            default=False,
        )
    ):
        return told or now
    _not_reached(db, tenant_id, contract, row, now)
    return None


def _due(db: Session, tenant_id: UUID, now: datetime, days: int) -> list[Any]:
    """(contract, what it takes next) for those whose paid time ends within
    ``days``: one for each service and day, however many lines it has."""
    today = now.astimezone(settings_display(db, tenant_id).timezone).date()
    found = []
    for contract in _renewing(db, tenant_id, now):
        if never_stopped_for_money(db, tenant_id, contract.id):
            continue
        taken = next_taken(db, tenant_id, contract)
        if taken is not None and today < taken[0] <= today + timedelta(days=days):
            found.append((contract, taken))
    return found


def _keep_told(
    db: Session,
    tenant_id: UUID,
    ending: Sequence[tuple[UUID, date]],
    key: str,
) -> None:
    """The message on each period whose end it names, with that day: what a stop
    of the next one asks about. A period that ends on another day isn't named.
    A later message about another service doesn't move the day of the first; one
    that came to nothing, or named another day, is replaced."""
    named = dict(ending)
    zone = settings_display(db, tenant_id).timezone
    lines = db.execute(
        select(
            SubscriptionLineCharge.contract_id,
            SubscriptionLineCharge.contract_line_key,
        )
        .where(
            SubscriptionLineCharge.tenant_id == tenant_id,
            SubscriptionLineCharge.contract_id.in_(named),
        )
        .distinct()
    ).all()
    for contract_id, line_key in lines:
        history = _asked(db, tenant_id, line_key)
        if not history:
            continue
        row = history[-1]
        state = line_state(db, tenant_id, row)
        if state is None or state.state == "waiting":
            continue  # no end of a paid time is named
        if state.ends_at is None:
            continue
        until = state.ends_at + timedelta(days=row.moved_days)
        day = until.astimezone(zone).date()
        if day != named[contract_id]:
            continue  # this line's own end is not the day the message names
        if (
            row.end_told_key is None
            or row.end_told_on != day
            or notice_state(db, tenant_id, PREPAID_ENDS.code, row.end_told_key)
            in ("rejected", "failed", "suppressed", "unknown")
        ):
            row.end_told_key, row.end_told_on = key, day


def warn_prepaid(sessions: Any, scope: object, context: Any) -> JobOutcome:
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    if running_job() is None:
        raise RuntimeError("this run is started by the job runner only")
    now = datetime.now(UTC)
    warned = unknown = 0
    with sessions.transaction() as db:
        days = resolve(db, PREPAID_WARN_DAYS, tenant_id=tenant_id)
        # with stops off "to keep your service running" isn't true
        if stops_shut(db) or not stops_apply(db, tenant_id):
            return JobOutcome(counters={"warned": 0, "no_recipient": 0})
        today = now.astimezone(settings_display(db, tenant_id).timezone).date()
        accounts = {
            (contract.billing_account_id, contract.customer_id)
            for contract, _ in _due(db, tenant_id, now, days)
        }
    # one message for each account and customer, with one amount, each saved
    # with the periods it names
    for account, customer in sorted(accounts, key=str):
        with sessions.transaction() as db:
            said = _played(
                db, tenant_id, now, account, customer, today + timedelta(days=days)
            )
            values = None if said is None else _warning(said)
            if values is None:
                continue
            # read again up to the last day named, as the check before sending
            last = max(until for _, until in said.services if until)
            said = _played(db, tenant_id, now, account, customer, last)
            values = None if said is None else _warning(said)
            if values is None:
                continue
            # Keyed by the last day named: a message more only when a later
            # service comes into view, or after one was withdrawn as out of date.
            base = _key("prepaid", account, last, customer)
            if standing(db, tenant_id, PREPAID_ENDS.code, base):
                continue
            people = () if customer is None else _PEOPLE[0](db, tenant_id, customer)
            if not people:
                unknown += 1
            key = f"{base}:{_warning_print(values)}"
            # The stop list is kept by the notices module when nobody is reached.
            warned += raise_notice(
                db,
                tenant_id,
                PREPAID_ENDS,
                key=key,
                values=values,
                audiences={"customer": list(people)},
                stops_on=values["ends_on"],
                now=now,
            )
            _keep_told(db, tenant_id, said.ending, key)
    return JobOutcome(counters={"warned": warned, "no_recipient": unknown})


def _stopped(
    db: Session,
    tenant_id: UUID,
    now: datetime,
    account: UUID,
    customer: UUID | None,
) -> _Said | None:
    """What needs money to go on, with everything the amount holds; None: nothing
    is off. One reading for the job and the check before sending."""
    today = now.astimezone(settings_display(db, tenant_id).timezone).date()
    days = resolve(db, PREPAID_WARN_DAYS, tenant_id=tenant_id)
    said = _played(db, tenant_id, now, account, customer, today + timedelta(days=days))
    if said is None or all(until for _, until in said.services):
        return None
    return said


def _stopped_print(said: _Said) -> str:
    return _print(_listed(sorted(said.services, key=str)), said.amount)


def _still_stopped(db: Session, tenant_id: UUID, key: str) -> str | None:
    about = _about(key)
    if about is None:
        return "not running"
    account, _, customer = about
    said = _stopped(db, tenant_id, datetime.now(UTC), account, customer)
    if said is None:
        return "paid, ended or covered"
    if key.split(":")[4:] != [_stopped_print(said)]:
        return "what it says has changed"
    return None


def _renewed_print(names: Sequence[str], ends_on: date) -> str:
    return _print(_listed([(name, ends_on) for name in sorted(names)]))


def _still_renewed(db: Session, tenant_id: UUID, key: str) -> str | None:
    """Why the message is no longer what it would say now; None: send it."""
    about = _about(key)
    if about is None:
        return "no longer so"
    account, ends_on, customer = about
    try:
        ended_on = date.fromisoformat(key.split(":")[0].partition(".")[2])
    except ValueError:
        return "no longer so"
    days = int(
        str(
            resolve_value(
                db,
                PREPAID_AFTER_DAYS.domain,
                PREPAID_AFTER_DAYS.key,
                tenant_id=tenant_id,
            )
        )
    )
    names = [
        _name(contract)
        for contract, on, until in _after_due(db, tenant_id, datetime.now(UTC), days)
        if contract.billing_account_id == account
        and contract.customer_id == customer
        and (on, until) == (ended_on, ends_on)
    ]
    if not names:
        return "no longer so"
    if key.split(":")[4:] != [_renewed_print(names, ends_on)]:
        return "what it says has changed"
    return None


PREPAID_STOPPED = NoticeType(
    code="subscriptions.prepaid_stopped",
    label="Prepaid service needs money to go on",
    variables=("service", "amount", "running"),
    audiences=("customer",),
    outside=("customer",),
    channels=("email",),
    still_valid=_still_stopped,
    must_check=True,
    sample={
        "service": "SVC-000001, waiting for money",
        "amount": "NGN 1,000",
        "running": "SVC-000002, paid until 28 February 2027",
    },
)
PREPAID_RENEWED = NoticeType(
    code="subscriptions.prepaid_renewed",
    label="Prepaid service renewed",
    variables=("service",),
    audiences=("customer",),
    outside=("customer",),
    channels=("email",),
    still_valid=_still_renewed,
    must_check=True,
    sample={"service": "SVC-000001, paid until 28 February 2027"},
)


def _after_due(db: Session, tenant_id: UUID, now: datetime, days: int) -> list[Any]:
    """(contract, the earlier paid time's end, the newest paid time's end or None
    while a charge waits), for those whose paid time ended within ``days``."""
    zone = settings_display(db, tenant_id).timezone
    today = now.astimezone(zone).date()
    found = []
    for contract in _renewing(db, tenant_id, now):
        lines = db.scalars(
            select(SubscriptionLineCharge.contract_line_key)
            .where(
                SubscriptionLineCharge.tenant_id == tenant_id,
                SubscriptionLineCharge.contract_id == contract.id,
            )
            .distinct()
        ).all()
        ended: list[date] = []
        until_next: list[date] = []
        waiting = False
        for line_key in lines:
            history = _asked(db, tenant_id, line_key)
            if (
                len(history) < 2
                or history[-1].period_index is not None
                or said_row(history[-1])  # handed over: nothing paid here ended
            ):
                continue
            line = _line(db, tenant_id, history[-1].contract_version_id, line_key)
            if line is not None and line.add_on:
                continue  # an add-on's own day says nothing about the service
            before = line_state(db, tenant_id, history[-2])
            if before is None or before.ends_at is None:
                continue
            until = before.ends_at + timedelta(days=history[-2].moved_days)
            ended_on = until.astimezone(zone).date()
            if until > now:
                continue
            state = line_state(db, tenant_id, history[-1])
            waits = state is not None and state.state == "waiting"
            paid = None
            if waits:
                # after a bounce the period before ended long before the new
                # one began to wait: count from the stop day given, which is
                # kept on the bounced period
                stop = history[-2].bounce_stop_on
                if stop is not None:
                    ended_on = max(ended_on, stop)
            elif (
                state is not None
                and state.state == "paid"
                and state.ends_at is not None
            ):
                paid = state.ends_at + timedelta(days=history[-1].moved_days)
            else:
                continue
            if ended_on < today - timedelta(days=days):
                continue
            if paid is None:
                waiting = True
            else:
                until_next.append(paid.astimezone(zone).date())
            ended.append(ended_on)
        if ended:
            found.append((contract, max(ended), None if waiting else min(until_next)))
    return found


def _switched_on(db: Session, tenant_id: UUID, spec: Any) -> datetime | None:
    """Since when a number-of-days setting has stood above 0; None: not known."""
    changes = db.execute(
        select(DomainSettingHistory)
        .where(
            or_(
                DomainSettingHistory.tenant_id == tenant_id,
                DomainSettingHistory.tenant_id.is_(None),
            ),
            DomainSettingHistory.domain == spec.domain,
            DomainSettingHistory.key == spec.key,
        )
        .order_by(DomainSettingHistory.changed_at.desc())
    ).scalars()
    since = None
    for change in changes:
        if change.value_after in (None, "0"):
            break
        since = change.changed_at
    if since is None:
        since = db.scalar(
            select(func.min(DomainSetting.updated_at)).where(
                or_(
                    DomainSetting.tenant_id == tenant_id,
                    DomainSetting.tenant_id.is_(None),
                ),
                DomainSetting.domain == spec.domain,
                DomainSetting.key == spec.key,
            )
        )
    return since


def tell_prepaid_after(sessions: Any, scope: object, context: Any) -> JobOutcome:
    """After the renewal day: it renewed, or it needs money to go on."""
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    if running_job() is None:
        raise RuntimeError("this run is started by the job runner only")
    now = datetime.now(UTC)
    told, unknown = 0, 0
    with sessions.transaction() as db:
        days = int(
            str(
                resolve_value(
                    db,
                    PREPAID_AFTER_DAYS.domain,
                    PREPAID_AFTER_DAYS.key,
                    tenant_id=tenant_id,
                )
            )
        )
        if days == 0:
            return JobOutcome(counters={"told": 0, "no_recipient": 0})
        if not _PEOPLE:
            raise RuntimeError(
                "subscriptions: call bind_customer_people(people) when the "
                "application is composed"
            )
        zone = settings_display(db, tenant_id).timezone
        since = _switched_on(db, tenant_id, PREPAID_AFTER_DAYS)
        if since is None:  # nobody can say since when: nothing is told
            return JobOutcome(counters={"told": 0, "no_recipient": 0})
        if since.tzinfo is None:
            since = since.replace(tzinfo=UTC)
        from_day = since.astimezone(zone).date()
        #: (account, customer) -> (name, the day it ended, the new end or None)
        groups: dict[tuple[UUID, UUID | None], list[Any]] = {}
        for contract, ended_on, ends_on in _after_due(db, tenant_id, now, days):
            if ended_on < from_day:
                continue  # it ended before anybody switched this on
            place = (contract.billing_account_id, contract.customer_id)
            groups.setdefault(place, []).append((_name(contract), ended_on, ends_on))
        for (account, customer), found in sorted(groups.items(), key=str):
            # Renewed: one message for those that ended on one day and now run
            # to one day, so the same news is never told twice.
            renewed: dict[tuple[date, date], list[str]] = {}
            stopped: list[date] = []
            for name, ended_on, ends_on in found:
                if ends_on is None:
                    stopped.append(ended_on)
                else:
                    renewed.setdefault((ended_on, ends_on), []).append(name)
            said = None
            if stopped:
                said = _stopped(db, tenant_id, now, account, customer)
            messages: list[tuple[NoticeType, str, dict[str, Any]]] = []
            if said is not None:
                # by the newest stopped day
                base = _key("stopped", account, max(stopped), customer)
                if not standing(db, tenant_id, PREPAID_STOPPED.code, base):
                    running = [
                        (name, until) for name, _, until in found if until is not None
                    ]
                    messages.append(
                        (
                            PREPAID_STOPPED,
                            f"{base}:{_stopped_print(said)}",
                            {
                                "service": _listed(said.services),
                                "amount": said.amount,
                                "running": _listed(running) or "none renewed",
                            },
                        )
                    )
            else:
                for (ended_on, ends_on), names in sorted(renewed.items()):
                    base = _key(f"renewed.{ended_on}", account, ends_on, customer)
                    if standing(db, tenant_id, PREPAID_RENEWED.code, base):
                        continue
                    messages.append(
                        (
                            PREPAID_RENEWED,
                            f"{base}:{_renewed_print(names, ends_on)}",
                            {
                                "service": _listed(
                                    [(name, ends_on) for name in sorted(names)]
                                )
                            },
                        )
                    )
            if not messages:
                continue
            people = () if customer is None else _PEOPLE[0](db, tenant_id, customer)
            if not people:
                unknown += 1
            for notice, key, values in messages:
                told += raise_notice(
                    db,
                    tenant_id,
                    notice,
                    key=key,
                    values=values,
                    audiences={"customer": list(people)},
                    now=now,
                )
    return JobOutcome(counters={"told": told, "no_recipient": unknown})


def _discount_stands(db: Session, tenant_id: UUID, key: str) -> str | None:
    """Why the announcement is no longer true; None: send it."""
    _, line_key, number = key.split(":")
    history = _asked(db, tenant_id, UUID(line_key))
    if not history:
        return "gone"
    contract = db.get(SubscriptionContract, history[-1].contract_id)
    if contract is None or str(contract.status) in ENDED:
        return "not running"
    return None if history[-1].number == int(number) else "already charged again"


DISCOUNT_ENDS = NoticeType(
    # the price goes up after it
    may_opt_out=False,
    code="subscriptions.discount_ends",
    label="Discount ends soon",
    variables=("service", "ends_on", "price"),
    audiences=("customer",),
    outside=("customer",),
    channels=("email",),
    still_valid=_discount_stands,
    must_check=True,
    types={"ends_on": "date"},
    sample={"service": "SVC-000001", "ends_on": "2027-01-31", "price": "NGN 10.00"},
)


def _discounts_ending(
    db: Session, tenant_id: UUID, now: datetime, days: int
) -> list[tuple[Any, Any, Any, date]]:
    """(contract, line, line charge, the day the last discounted period ends)."""
    zone = settings_display(db, tenant_id).timezone
    today = now.astimezone(zone).date()
    found = []
    for contract in db.scalars(
        select(SubscriptionContract).where(
            SubscriptionContract.tenant_id == tenant_id,
            SubscriptionContract.status.in_((*PREPAID_CHARGED, *POSTPAID_CHARGED)),
        )
    ).all():
        lines = db.scalars(
            select(SubscriptionLineCharge.contract_line_key)
            .where(
                SubscriptionLineCharge.tenant_id == tenant_id,
                SubscriptionLineCharge.contract_id == contract.id,
            )
            .distinct()
        ).all()
        for line_key in lines:
            history = _asked(db, tenant_id, line_key)
            asked = history[-1]
            if not asked.discounted:
                continue
            line = _line(db, tenant_id, asked.contract_version_id, line_key)
            if line is None or (
                line.discount_periods is None and line.discount_until is None
            ):
                continue
            state = line_state(db, tenant_id, asked)
            if asked.period_index is not None:
                until = asked.ends_at
            elif state is not None and state.ends_at is not None:
                until = state.ends_at + timedelta(days=asked.moved_days)
            else:
                continue
            if until is None:
                continue
            ends_on = until.astimezone(zone).date()
            if _discounted(db, tenant_id, line, history, ends_on):
                continue  # the period that begins then is discounted too
            if today < ends_on <= today + timedelta(days=days):
                found.append((contract, line, asked, ends_on))
    return found


def warn_discount_end(sessions: Any, scope: object, context: Any) -> JobOutcome:
    """The ordinary price is announced before the discount's periods are over."""
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    if running_job() is None:
        raise RuntimeError("this run is started by the job runner only")
    now = datetime.now(UTC)
    told = 0
    with sessions.transaction() as db:
        days = int(
            str(
                resolve_value(
                    db,
                    DISCOUNT_NOTICE_DAYS.domain,
                    DISCOUNT_NOTICE_DAYS.key,
                    tenant_id=tenant_id,
                )
            )
        )
        if days == 0:
            return JobOutcome(counters={"told": 0})
        if not _PEOPLE:
            raise RuntimeError(
                "subscriptions: call bind_customer_people(people) when the "
                "application is composed"
            )
        for contract, line, asked, ends_on in _discounts_ending(
            db, tenant_id, now, days
        ):
            people = (
                ()
                if contract.customer_id is None
                else _PEOPLE[0](db, tenant_id, contract.customer_id)
            )
            price = (line.unit_price * line.quantity).quantize(
                Decimal(1).scaleb(-line.scale), rounding=DEFAULT_ROUNDING
            )
            told += raise_notice(
                db,
                tenant_id,
                DISCOUNT_ENDS,
                key=f"discount:{asked.contract_line_key}:{asked.number}",
                values={
                    "service": contract.service_number or contract.description or "",
                    "ends_on": ends_on,
                    "price": f"{line.currency} {price}",
                },
                audiences={"customer": list(people)},
                now=now,
            )
    return JobOutcome(counters={"told": told})


__all__ = [
    "DISCOUNT_ENDS",
    "PREPAID_BOUNCED",
    "PREPAID_ENDS",
    "PREPAID_UNREACHED",
    "bind_customer_people",
    "tell_bounced_stop",
    "warn_discount_end",
    "warn_prepaid",
]
