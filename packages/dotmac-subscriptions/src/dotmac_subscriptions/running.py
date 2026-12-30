"""A company's running services, loaded from a file when it moves in.

Each row makes one subscription that already runs: made, started and, where it
says so, paused by the subscription's own actions, and handed over to charging
here by `handover.say` from the first day nobody else charged. It tells no
customer, asks and books no money, makes no order and no service record, and so
no command to equipment. Charging stays where it is: rows are refused once it
was ever switched on.

Two days per service: the first day not billed and the first day not paid.
Paid ahead, asking starts at the first day not paid (a period billed and not
paid waits as an uncovered charge, never a debt). Billed after use, at the
later of the two: billed days are the old system's, on its invoice."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Final
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from dotmac_customers import account_id_by_number
from dotmac_kernel.audit_record import write_fields
from dotmac_kernel.automation_port import scheduled_rules
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import Key
from dotmac_kernel.display import company_day, settings_display
from dotmac_kernel.exceptions import DomainError
from dotmac_kernel.list_action import ActionRefused
from dotmac_kernel.lists import ListContext
from dotmac_kernel.record_actions import carry_out
from dotmac_kernel.record_numbers import give_numbers
from dotmac_kernel.settings_resolver import resolve_value
from sqlalchemy import or_, select

from dotmac_subscriptions.actions import _registry, _timer, open_of
from dotmac_subscriptions.charges import company_midnight
from dotmac_subscriptions.commands import (
    ContractLineInput,
    RecordSubscriptionContractVersionCommand,
)
from dotmac_subscriptions.errors import SubscriptionError
from dotmac_subscriptions.handover import (
    LAST_DAY,
    Day,
    Said,
    by_reference,
    first_period,
    say,
)
from dotmac_subscriptions.models import (
    Offer,
    OfferVersion,
    OfferVersionPrice,
    SubscriptionContract,
    SubscriptionContractLine,
    SubscriptionContractVersion,
    SubscriptionHandoverLine,
)
from dotmac_subscriptions.money import (
    accounts_of,
    charged_here,
    first_charging_from,
    made_here,
    needs_period,
    prepaid_period_differs,
    refusals,
)
from dotmac_subscriptions.pages import CHARGE_MODEL, _cadence, _money
from dotmac_subscriptions.rows import RUNNING_SOURCE
from dotmac_subscriptions.service import _stored_utc, record_contract_version
from dotmac_subscriptions.settings import (
    END_NOTICE_DAYS,
    SOLD_BILLED,
    SOLD_INVOICE_EVERY,
)
from dotmac_subscriptions.speeds import lacks_speeds
from dotmac_subscriptions.statuses import PriceSource

ON: Final = "on"
PAUSED: Final = "paused"
_WHY: Final = "Loaded when the company moved in"


#: The record kind of a service, as a rule names it.
_KIND: Final = "subscription"


class Refused(Exception):
    """A row that is not taken, in words."""


@dataclass(frozen=True)
class Service:
    reference: str
    customer_number: str
    plan: str
    price: Decimal
    currency: str
    tax_category: str
    includes_tax: bool
    running_since: date
    billed_until: date
    paid_until: date
    paused: bool
    every: str = ""
    billed: str = ""
    description: str = ""
    price_agreed: bool = True


def _day(said: str, label: str) -> date:
    try:
        return date.fromisoformat(said)
    except ValueError:
        raise Refused(f"Say the day: {label}") from None


def read(values: Mapping[str, Any]) -> Service:
    def given(name: str) -> str:
        return str(values.get(name, "") or "").strip()

    try:
        price = Decimal(given("price"))
    except InvalidOperation:
        raise Refused("Say the agreed price") from None
    return Service(
        reference=given("reference"),
        customer_number=given("account_number"),
        plan=given("plan"),
        price=price,
        currency=given("currency").upper(),
        tax_category=given("tax_category"),
        includes_tax=given("includes_tax").lower() in ("true", "yes", "1"),
        running_since=_day(given("running_since"), "running since"),
        billed_until=_day(given("billed_until"), "first day not billed"),
        paid_until=_day(given("paid_until"), "first day not paid"),
        paused=given("state").lower() == PAUSED,
        every=given("invoice_every"),
        billed=given("billed").lower(),
        description=given("description"),
        # only a said no: anything else keeps the price
        price_agreed=given("price_agreed").lower() not in ("false", "no", "0"),
    )


def source_id(tenant_id: UUID, reference: str) -> UUID:
    """Their reference is history and never our id: it only says which row this
    was, so that the same file makes nothing twice."""
    return uuid5(NAMESPACE_URL, f"{RUNNING_SOURCE}:{tenant_id}:{reference}")


def existing(ctx: ListContext, reference: str) -> Any:
    return ctx.db.scalars(
        select(SubscriptionContract).where(
            SubscriptionContract.tenant_id == ctx.tenant_id,
            SubscriptionContract.source_code == RUNNING_SOURCE,
            SubscriptionContract.source_id == source_id(ctx.tenant_id, reference),
        )
    ).one_or_none()


def differs(ctx: ListContext, contract: Any, said: Service) -> bool:
    """A reference loaded before that now says something else."""
    kept = by_reference(ctx.db, ctx.tenant_id, f"moved:{said.reference}"[:120])
    last = None
    if kept is not None:
        last = ctx.db.scalar(
            select(SubscriptionHandoverLine.last_day).where(
                SubscriptionHandoverLine.tenant_id == ctx.tenant_id,
                SubscriptionHandoverLine.handover_id == kept.id,
                SubscriptionHandoverLine.part == "line",
            )
        )
    days = {said.paid_until, max(said.billed_until, said.paid_until)}
    line = ctx.db.scalars(
        select(SubscriptionContractLine)
        .join(
            SubscriptionContractVersion,
            SubscriptionContractVersion.id
            == SubscriptionContractLine.contract_version_id,
        )
        .where(
            SubscriptionContractVersion.tenant_id == ctx.tenant_id,
            SubscriptionContractVersion.contract_id == contract.id,
        )
        .order_by(SubscriptionContractVersion.version)
        .limit(1)
    ).one_or_none()
    return (
        line is None
        or contract.customer_id != _customer(ctx, said.customer_number)
        or _billed_otherwise(ctx, line, said)
        or Decimal(line.unit_price) != said.price
        # a plan's own price has nothing agreed about it
        or (
            line.price_source != PriceSource.plan_version
            and (line.price_source == PriceSource.agreed) != said.price_agreed
        )
        or line.currency != said.currency
        or line.tax_category != said.tax_category
        or line.price_includes_tax != said.includes_tax
        or _code_of(ctx, line.product_link_ref) != said.plan
        # loaded paused: the handover said a pause was in the day
        or (kept is not None and kept.pause_included is True) != said.paused
        or contract.started_on != said.running_since
        or last is None
        or last + timedelta(days=1) not in days
    )


def _billed_otherwise(ctx: ListContext, line: Any, said: Service) -> bool:
    """How often and before or after use, only where the file says it."""
    if not said.every and not said.billed:
        return False
    version = ctx.db.get(SubscriptionContractVersion, line.contract_version_id)
    every = f"{version.invoice_interval_unit}:{version.invoice_interval_count}"
    return bool(
        (said.every and said.every != every)
        or (said.billed and said.billed != version.collection_timing)
    )


def _code_of(ctx: ListContext, plan_id: str | None) -> str | None:
    return ctx.db.scalar(
        select(Offer.code).where(
            Offer.tenant_id == ctx.tenant_id, Offer.id == UUID(str(plan_id))
        )
    )


def _customer(ctx: ListContext, number: str) -> UUID:
    found = account_id_by_number(ctx.db, ctx.tenant_id, number)
    if found is None:
        raise Refused("No customer with this number")
    return found


def _plan(ctx: ListContext, said: Service) -> Any:
    plan = ctx.db.scalars(
        select(Offer).where(
            Offer.tenant_id == ctx.tenant_id,
            Offer.code == said.plan,
            Offer.status == "published",
        )
    ).one_or_none()
    if plan is None or plan.is_add_on:
        raise Refused("No plan on sale with this code")
    return plan


def _terms(
    ctx: ListContext, plan: Any, said: Service, first: datetime
) -> tuple[Any, Any]:
    """(version, its price in the currency): the newest version that was on sale
    by the first day charged here, which the terms must reach back to."""
    until = min(ctx.now, first)
    version = ctx.db.scalars(
        select(OfferVersion)
        .where(
            OfferVersion.tenant_id == ctx.tenant_id,
            OfferVersion.offer_id == plan.id,
            OfferVersion.state == "published",
            OfferVersion.effective_from <= until,
            or_(
                OfferVersion.effective_until.is_(None),
                OfferVersion.effective_until > until,
            ),
        )
        .order_by(OfferVersion.version.desc())
        .limit(1)
    ).one_or_none()
    if version is None:
        raise Refused(
            "The plan was not on sale yet on the first day to be charged: give "
            "it a version on sale from that day or earlier"
        )
    if lacks_speeds(ctx.db, ctx.tenant_id, plan, version):
        raise Refused("The plan says no speeds")
    prices = list(
        ctx.db.scalars(
            select(OfferVersionPrice)
            .where(
                OfferVersionPrice.tenant_id == ctx.tenant_id,
                OfferVersionPrice.offer_version_id == version.id,
                OfferVersionPrice.currency == said.currency,
            )
            .order_by(OfferVersionPrice.price_key)
        )
    )
    if version.pricing_mode == "catalog_price":
        # such a plan has its own price only: another one is not the agreed one
        prices = [p for p in prices if Decimal(p.amount) == said.price]
        if not prices:
            raise Refused(
                "This plan is sold at its own price only, and the agreed price "
                "differs: use a plan with prices agreed by contract"
            )
    if not prices:
        raise Refused("The plan has no price in this currency")
    return version, prices[0]


def _setting(ctx: ListContext, spec: Any) -> str:
    return str(resolve_value(ctx.db, spec.domain, spec.key, tenant_id=ctx.tenant_id))


def bring_in(ctx: ListContext, said: Service) -> tuple[UUID, date, bool]:
    """Make the service; (its id, the first day charged here, paid ahead).
    Raises `Refused`; the caller's savepoint takes back what was written."""
    try:
        return _bring_in(ctx, said)
    except (ActionRefused, DomainError, SubscriptionError) as refused:
        word = getattr(refused, "word", None)
        raise Refused(
            word.default
            if word
            else str(getattr(refused, "message", None) or refused)[:400]
        ) from None


def _named(said: Service) -> str:
    """The old number stays where people read it: the description is cut where
    255 is too short, never the number."""
    if not said.description:
        return f"Old number {said.reference}"[:255]
    number = f" (old number {said.reference})"
    return said.description[: max(255 - len(number), 0)] + number[:255]


def _price_source(at_plan_price: bool, said: Service) -> PriceSource:
    if at_plan_price:
        return PriceSource.plan_version
    return PriceSource.agreed if said.price_agreed else PriceSource.carried_over


def _bring_in(ctx: ListContext, said: Service) -> tuple[UUID, date, bool]:
    db, tenant_id = ctx.db, ctx.tenant_id
    if not charged_here():
        raise Refused("Nothing is charged in this application")
    if first_charging_from(db, tenant_id) is not None:
        raise Refused(
            "Charging was switched on: running services can't be loaded any more"
        )
    if clocked := scheduled_rules(db, tenant_id, (_KIND,)):
        # a name is said only to who may read services or automations
        seen = [
            rule.name
            for rule in clocked
            if ctx.can("subscriptions.subscription.read")
            or (rule.right and ctx.can(rule.right))
        ]
        named = ", ".join(seen) or f"{len(clocked)} on records you don't see"
        raise Refused(
            f"Switch off these scheduled automations on subscriptions first: "
            f"{named[:300]}. Loading must send nothing to a customer"
        )
    today = company_day(db, tenant_id, ctx.now)
    if said.price <= 0:
        raise Refused("The agreed price must be above nought")
    if not said.tax_category:
        raise Refused("Say the VAT category")
    if said.running_since > today:
        raise Refused("It is not running yet")
    if min(said.billed_until, said.paid_until) < said.running_since:
        raise Refused("Billed and paid up to can't be before it was running")
    customer = _customer(ctx, said.customer_number)
    plan = _plan(ctx, said)
    held = [
        account
        for account, code in accounts_of(db, tenant_id, customer)
        if code == said.currency
    ]
    usable = open_of(db, tenant_id, held)
    if usable is None or len(usable) != 1:
        raise Refused("Give the customer one open billing account in this currency")
    account = usable[0]
    try:
        prepaid = not needs_period(db, tenant_id, account, ctx.now)
    except refusals():
        raise Refused("Set the billing account's terms first") from None
    billed = said.billed or ("advance" if prepaid else _setting(ctx, SOLD_BILLED))
    if billed not in ("advance", "arrears") or (prepaid and billed != "advance"):
        raise Refused("A customer who pays ahead is billed before use")
    every = said.every or _setting(ctx, SOLD_INVOICE_EVERY)
    zone = settings_display(db, tenant_id).timezone.key
    try:
        cadence = _cadence(every, billed, zone)
    except ValueError:
        raise Refused("Invoice every: say it as month:1, month:3 or year:1") from None
    if (
        prepaid
        and not plan.never_stopped
        and prepaid_period_differs(
            db,
            tenant_id,
            account,
            cadence.invoice_interval_unit.value,
            cadence.invoice_interval_count,
            ctx.now,
        )
    ):
        raise Refused("The account pays ahead for another length of time")
    first = said.paid_until if prepaid else max(said.billed_until, said.paid_until)
    version, price = _terms(ctx, plan, said, company_midnight(db, tenant_id, first))
    # periods count from the day it began to run, or from the plan version's
    # own first day where that is later (terms can't be older than their plan)
    starts_at = max(
        company_midnight(db, tenant_id, said.running_since),
        _stored_utc(version.effective_from),
    )
    record_id = uuid4()
    at_plan_price = version.pricing_mode == "catalog_price"
    contract = SubscriptionContract(
        id=record_id,
        tenant_id=tenant_id,
        source_code=RUNNING_SOURCE,
        source_id=source_id(tenant_id, said.reference),
        **made_here(),
        customer_id=customer,
        billing_account_id=account,
        description=_named(said),
        # paid where it came from: never asked here
        setup_price=None,
        notice_days=(
            plan.notice_days
            if plan.notice_days is not None
            else int(_setting(ctx, END_NOTICE_DAYS))
        ),
    )
    db.add(contract)
    db.flush()
    numbers = give_numbers(
        db,
        tenant_id,
        SubscriptionContract.__table__,  # type: ignore[arg-type]
        record_id,
    )
    write_fields(SubscriptionContract, contract, numbers)
    record_contract_version(
        db,
        RecordSubscriptionContractVersionCommand(
            scope=TenantScope(tenant_id),
            contract_id=record_id,
            source_code=RUNNING_SOURCE,
            source_id=contract.source_id,
            source_version=1,
            starts_at=starts_at,
            ends_at=None,
            currency=price.currency,
            cadence=cadence,
            lines=(
                ContractLineInput(
                    contract_line_key=None,
                    charge_model_code=price.charge_model_code or CHARGE_MODEL,
                    source_code=RUNNING_SOURCE,
                    source_id=contract.source_id,
                    source_version=1,
                    description=plan.name,
                    product_link_ref=str(plan.id),
                    quantity=Decimal(1),
                    unit_price=_money(said.price, price.currency),
                    offer_version_id=version.id,
                    offer_version=version.version,
                    price_key=price.price_key if at_plan_price else None,
                    price_source=_price_source(at_plan_price, said),
                    tax_category=said.tax_category,
                    price_includes_tax=said.includes_tax,
                ),
            ),
            actor=ctx.actor_id,
            reason="moved in",
            recorded_at=ctx.now,
            command_id=uuid4(),
            correlation_id=uuid4(),
            idempotency_key=f"moved-in:{record_id}",
        ),
        registry=_registry(),
        timer=_timer(),
    )
    # it has run since then: said before "activate", which keeps it
    contract.started_on = said.running_since
    contract.count_rule = None
    if not prepaid:
        # whole periods from the first day nobody billed: the invoice day stays
        contract.counts_from = company_midnight(db, tenant_id, first)
    db.flush()
    carry_out(
        ctx,
        SubscriptionContract,
        "activate",
        record_id,
        key=Key("job", f"moved-in:{record_id}"),
    )
    if said.paused:
        carry_out(
            ctx,
            SubscriptionContract,
            "pause",
            record_id,
            key=Key("job", f"moved-in-pause:{record_id}"),
            reason=_WHY,
        )
    say(
        ctx,
        record_id,
        Said(
            answer=LAST_DAY,
            why=_WHY,
            day=Day(first - timedelta(days=1)),
            reference=f"moved:{said.reference}"[:120],
            pause_included=True if said.paused else None,
            # a paused service is owed nothing for the days it stands still
            carried=not said.paused,
        ),
    )
    return record_id, first, prepaid


def _words(
    ctx: ListContext, record_id: UUID, first: date, prepaid: bool, includes_tax: bool
) -> str:
    db, tenant_id = ctx.db, ctx.tenant_id
    contract = db.get(SubscriptionContract, record_id)
    key = db.scalar(
        select(SubscriptionContractLine.contract_line_key)
        .join(
            SubscriptionContractVersion,
            SubscriptionContractVersion.id
            == SubscriptionContractLine.contract_version_id,
        )
        .where(SubscriptionContractVersion.contract_id == record_id)
        .limit(1)
    )
    found = first_period(db, tenant_id, contract, key, first, 0)
    if isinstance(found, str):
        raise Refused(f"The first amount can't be worked out: {found}")
    amount, starts, ends = found
    last = company_day(db, tenant_id, ends - timedelta(seconds=1))
    way = "paid ahead" if prepaid else "billed after use"
    vat = "VAT included" if includes_tax else "before VAT"
    if contract.status == "paused":
        then = (
            "charged from the day it runs again"
            if prepaid
            else "billed after use; days before charging wait for your answer"
        )
        return f"Paused: {amount} {vat} for a period, {way}; {then}"
    return (
        f"First period {company_day(db, tenant_id, starts):%d %B %Y} to "
        f"{last:%d %B %Y}, {amount} {vat}, {way}; asked only once charging is "
        "switched on"
    )


def tried(ctx: ListContext, said: Service) -> str:
    """Make it, say what its first period comes to, and take it all back. What
    the load would refuse is refused here in the same words."""
    savepoint = ctx.db.begin_nested()
    try:
        record_id, first, prepaid = bring_in(ctx, said)
        return _words(ctx, record_id, first, prepaid, said.includes_tax)
    finally:
        savepoint.rollback()


__all__ = [
    "ON",
    "PAUSED",
    "Refused",
    "Service",
    "bring_in",
    "differs",
    "existing",
    "read",
    "source_id",
    "tried",
]
