"""A sold line of a plan starts one subscription.

Sales says each line it sold once (`sales.order_line.sold.v1`). A running
service or add-on whose catalogue reference is a plan becomes a contract keyed
by the line, so the same word twice gives one. It waits like any new sale:
nothing is charged before the ordinary start rules. The price, the discount and
how long it holds, and the tax are the line's; a plan sold at its own price is
never given another one, only the line's discount off it.

A plan line nobody could take is kept with the reason, said on the order, and
tried again by the charge run.

Sales is told what became of its lines through `sales.line_work`; its modules
are never imported here.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Final
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import Key
from dotmac_kernel.display import load_display
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.messaging.relay import ClaimedEvent
from dotmac_kernel.places import Place
from dotmac_kernel.record_actions import carry_out
from dotmac_kernel.settings_resolver import resolve_value
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from dotmac_subscriptions.actions import (
    _registry,
    _timer,
    end_unstarted,
    open_of,
    open_subscription,
)
from dotmac_subscriptions.charges import _row_key, line_state, setup_keys
from dotmac_subscriptions.commands import (
    ContractLineInput,
    RecordSubscriptionContractVersionCommand,
)
from dotmac_subscriptions.models import (
    Offer,
    OfferVersion,
    OfferVersionPrice,
    SubscriptionContract,
    SubscriptionContractLine,
    SubscriptionContractVersion,
    SubscriptionLineCharge,
    SubscriptionSoldLine,
)
from dotmac_subscriptions.money import (
    accounts_of,
    charge_state,
    charged_here,
    prepaid_period_differs,
)
from dotmac_subscriptions.open_to import closed_to, open_plans
from dotmac_subscriptions.pages import CHARGE_MODEL, SALE_SOURCE, _cadence, _money
from dotmac_subscriptions.rows import elsewhere, nothing_to_say, paid_ahead_row
from dotmac_subscriptions.settings import (
    SOLD_BILLED,
    SOLD_INVOICE_EVERY,
    SOLD_TAX_CATEGORY,
)
from dotmac_subscriptions.sold_in import refusal
from dotmac_subscriptions.speeds import lacks_speeds
from dotmac_subscriptions.statuses import (
    ENDED,
    CoverageCheck,
    NotCharged,
    PriceSource,
)

LINE_SOLD: Final = "sales.order_line.sold.v1"
LINE_CANCELLED: Final = "sales.order_line.cancelled.v1"
ORDER_CANCELLED: Final = "sales.order.cancelled.v1"
#: Line kinds that run on; an installation is no subscription.
_RECURRING: Final = ("running_service", "add_on")


def sold_every(db: Session, tenant_id: UUID) -> str:
    """How often a sold plan is invoiced, in words: "a month", "every 3
    months". The period is the sale's, not the plan's."""
    unit, count = _setting(db, tenant_id, SOLD_INVOICE_EVERY).split(":")
    return f"a {unit}" if count == "1" else f"every {count} {unit}s"


def _plan(db: Session, tenant_id: UUID, reference: str | None) -> Offer | None:
    """The plan a catalogue reference names: its id or its code."""
    said = (reference or "").strip()
    if not said:
        return None
    try:
        wanted = Offer.id == UUID(said)
    except ValueError:
        wanted = Offer.code == said
    return db.scalar(select(Offer).where(Offer.tenant_id == tenant_id, wanted))


def _published_price(
    db: Session, tenant_id: UUID, plan_id: UUID, currency: str
) -> tuple[OfferVersion, OfferVersionPrice] | None:
    """The one price in that currency of the newest version on sale today: one
    planned for later, or past its last day, is not sold."""
    now = datetime.now(UTC)
    version = db.scalar(
        select(OfferVersion)
        .where(
            OfferVersion.tenant_id == tenant_id,
            OfferVersion.offer_id == plan_id,
            OfferVersion.state == "published",
            OfferVersion.effective_from <= now,
            or_(
                OfferVersion.effective_until.is_(None),
                OfferVersion.effective_until > now,
            ),
        )
        .order_by(OfferVersion.version.desc())
        .limit(1)
    )
    if version is None:
        return None
    prices = db.scalars(
        select(OfferVersionPrice).where(
            OfferVersionPrice.tenant_id == tenant_id,
            OfferVersionPrice.offer_version_id == version.id,
            OfferVersionPrice.currency == currency,
        )
    ).all()
    return (version, prices[0]) if len(prices) == 1 else None


#: How a sold line names the published version whose price was accepted.
PRICE_VERSION: Final = "plan_version:"


def _named_price(
    db: Session,
    tenant_id: UUID,
    plan_id: UUID,
    currency: str,
    payload: Mapping[str, object],
) -> tuple[OfferVersion, OfferVersionPrice] | None:
    """The price of the version the line names, while the line still charges
    exactly it: the accepted price stands though another is on sale by now.
    None: the line names none, or its price was changed since."""
    said = str(payload.get("pricing_snapshot_ref") or "")
    if not said.startswith(PRICE_VERSION):
        return None
    version = db.scalar(
        select(OfferVersion).where(
            OfferVersion.tenant_id == tenant_id,
            OfferVersion.offer_id == plan_id,
            OfferVersion.id == UUID(said.removeprefix(PRICE_VERSION)),
            OfferVersion.state != "draft",
        )
    )
    if version is None:
        return None
    prices = db.scalars(
        select(OfferVersionPrice).where(
            OfferVersionPrice.tenant_id == tenant_id,
            OfferVersionPrice.offer_version_id == version.id,
            OfferVersionPrice.currency == currency,
        )
    ).all()
    if len(prices) != 1:
        return None
    gross = Decimal(str(payload["amount"])) + Decimal(
        str(payload.get("discount") or "0")
    )
    asked = prices[0].amount * prices[0].quantity * Decimal(str(payload["quantity"]))
    return (version, prices[0]) if gross == asked else None


def _agreed_price(
    db: Session,
    tenant_id: UUID,
    plan_id: UUID,
    currency: str,
    day: tuple[datetime, datetime],
    total: Decimal,
    quantity: Decimal,
) -> tuple[OfferVersion, OfferVersionPrice] | None:
    """The version on sale on the agreed ``day`` (its start and end) whose price
    is the line's: the accepted price stands though a newer one is on sale now."""
    versions = db.scalars(
        select(OfferVersion)
        .where(
            OfferVersion.tenant_id == tenant_id,
            OfferVersion.offer_id == plan_id,
            OfferVersion.state == "published",
            OfferVersion.effective_from < day[1],
        )
        .order_by(OfferVersion.version.desc())
    )
    for version in versions:
        prices = db.scalars(
            select(OfferVersionPrice).where(
                OfferVersionPrice.tenant_id == tenant_id,
                OfferVersionPrice.offer_version_id == version.id,
                OfferVersionPrice.currency == currency,
            )
        ).all()
        if len(prices) == 1 and total == prices[0].amount * prices[0].quantity * (
            quantity
        ):
            return version, prices[0]
        since = version.effective_from
        if (since if since.tzinfo else since.replace(tzinfo=UTC)) <= day[0]:
            break  # older ones were not on sale that day
    return None


def _taken(db: Session, tenant_id: UUID, line_id: UUID) -> str | None:
    """The status of the subscription this line started."""
    found = db.scalar(
        select(SubscriptionContract.status).where(
            SubscriptionContract.tenant_id == tenant_id,
            SubscriptionContract.source_code == SALE_SOURCE,
            SubscriptionContract.source_id == line_id,
        )
    )
    return None if found is None else str(found)


def _contract(
    db: Session, tenant_id: UUID, line_id: UUID
) -> SubscriptionContract | None:
    return db.scalar(
        select(SubscriptionContract).where(
            SubscriptionContract.tenant_id == tenant_id,
            SubscriptionContract.source_code == SALE_SOURCE,
            SubscriptionContract.source_id == line_id,
        )
    )


def _setting(db: Session, tenant_id: UUID, spec: Any) -> str:
    return str(resolve_value(db, spec.domain, spec.key, tenant_id=tenant_id) or "")


def _vat(db: Session, tenant_id: UUID, payload: Mapping[str, object]) -> str:
    """The category the order line is billed under; the setting only when the
    line names none. Empty: neither says."""
    return str(payload.get("tax_category") or "") or _setting(
        db, tenant_id, SOLD_TAX_CATEGORY
    )


def start(db: Session, tenant_id: UUID, payload: Mapping[str, object]) -> str | None:
    """Start the subscription of one line. What is returned is why it could not
    be; None: started, or the line is no plan's."""
    if payload.get("line_kind") not in _RECURRING:
        return None
    plan = _plan(db, tenant_id, str(payload.get("catalogue_ref") or ""))
    if plan is None:
        return None
    line_id = UUID(str(payload["line_id"]))
    if _taken(db, tenant_id, line_id) is not None:
        return None
    if not payload.get("customer_id"):
        return "The order names no customer"
    currency = str(payload["currency"])
    found = _named_price(db, tenant_id, plan.id, currency, payload) or _published_price(
        db, tenant_id, plan.id, currency
    )
    if found is None:
        return f"The plan has no single price on sale in {currency}"
    version, price = found
    if plan.is_add_on:
        return "An add-on is added to a subscription, not sold alone"
    if lacks_speeds(db, tenant_id, plan, version):
        return "The plan says no speeds: publish a version with them"
    quantity = Decimal(str(payload["quantity"]))
    agreed = Decimal(str(payload["amount"]))
    discount = Decimal(str(payload.get("discount") or "0"))
    # a line with a discount of the whole price is sold, at nothing for now
    if quantity <= 0 or agreed < 0 or agreed + discount <= 0:
        return "Nothing would be charged for the line"
    category = _vat(db, tenant_id, payload)
    if not category:
        return "No VAT category on the order line or in the settings"
    gross = agreed + discount
    zone = load_display(db, tenant_id).timezone.key
    starts = datetime.combine(
        date.fromisoformat(str(payload["agreed_on"])), time(), ZoneInfo(zone)
    ).astimezone(UTC)
    at_plan_price = version.pricing_mode == "catalog_price"
    if at_plan_price and gross != price.amount * price.quantity * quantity:
        agreed_then = _agreed_price(
            db,
            tenant_id,
            plan.id,
            currency,
            (starts, starts + timedelta(days=1)),
            gross,
            quantity,
        )
        if agreed_then is not None:
            version, price = agreed_then
            at_plan_price = version.pricing_mode == "catalog_price"
            if lacks_speeds(db, tenant_id, plan, version):
                return "The plan said no speeds when the line was agreed"
    if at_plan_price:
        if gross != price.amount * price.quantity * quantity:
            return "The plan is sold at its own price; the line's price differs"
        quantity, each = price.quantity * quantity, price.amount
    else:
        cent = Decimal(1).scaleb(-price.scale)
        each = (gross / quantity).quantize(cent, ROUND_HALF_UP)
        if each * quantity != gross:  # keep the agreed total exactly
            quantity, each = Decimal(1), gross
    periods = payload.get("discount_periods")
    customer = UUID(str(payload["customer_id"]))
    held = [
        account
        for account, code in accounts_of(db, tenant_id, customer)
        if code == currency
    ]
    usable = open_of(db, tenant_id, held)
    if usable is None:
        return "The billing account is closed: reopen it"
    held = usable
    # the account the order was paid or agreed on (D-623)
    named = payload.get("billing_account_id")
    if named:
        held = [one for one in held if str(one) == str(named)] or held
    description = str(payload.get("description") or plan.name)[:255]
    every = _cadence(
        _setting(db, tenant_id, SOLD_INVOICE_EVERY),
        _setting(db, tenant_id, SOLD_BILLED),
        zone,
    )
    if (
        len(held) == 1
        and not plan.never_stopped
        and prepaid_period_differs(
            db,
            tenant_id,
            held[0],
            every.invoice_interval_unit.value,
            every.invoice_interval_count,
            datetime.now(UTC),
        )
    ):
        return "The account pays ahead for another length of time"
    if said := refusal(db, tenant_id, plan.id, None, customer):
        return said
    open_subscription(
        db,
        RecordSubscriptionContractVersionCommand(
            scope=TenantScope(tenant_id),
            contract_id=None,
            source_code=SALE_SOURCE,
            source_id=line_id,
            source_version=1,
            starts_at=starts,
            ends_at=None,
            currency=currency,
            cadence=every,
            lines=(
                ContractLineInput(
                    contract_line_key=None,
                    charge_model_code=CHARGE_MODEL,
                    source_code=SALE_SOURCE,
                    source_id=line_id,
                    source_version=1,
                    description=description,
                    product_link_ref=str(plan.id),
                    quantity=quantity,
                    unit_price=_money(each, currency),
                    offer_version_id=version.id,
                    offer_version=version.version,
                    price_key=price.price_key if at_plan_price else None,
                    price_source=(
                        PriceSource.plan_version
                        if at_plan_price
                        else PriceSource.agreed
                    ),
                    tax_category=category,
                    price_includes_tax=False,
                    discount_amount=discount,
                    discount_periods=(
                        int(str(periods)) if discount and periods else None
                    ),
                ),
            ),
            actor="sales",
            reason="sold",
            recorded_at=datetime.now(UTC),
            command_id=uuid4(),
            correlation_id=uuid4(),
            idempotency_key=f"sold:{line_id}",
        ),
        customer_id=customer,
        billing_account_id=held[0] if len(held) == 1 else None,
        description=description,
        connection_kind=None,
        registry=_registry(),
        timer=_timer(),
    )
    # no one-time price of the plan: what an order charges once is its own line


def _held(db: Session, tenant_id: UUID, line_id: UUID) -> SubscriptionSoldLine | None:
    return db.scalar(
        select(SubscriptionSoldLine).where(
            SubscriptionSoldLine.tenant_id == tenant_id,
            SubscriptionSoldLine.line_id == line_id,
        )
    )


def take(db: Session, tenant_id: UUID, payload: Mapping[str, object]) -> None:
    """Start the subscription of a plan line, or keep why it could not be."""
    if payload.get("line_kind") not in _RECURRING or not _plan(
        db, tenant_id, str(payload.get("catalogue_ref") or "")
    ):
        return
    line_id = UUID(str(payload["line_id"]))
    held = _held(db, tenant_id, line_id)
    if held is not None and held.cancelled:
        return
    why = start(db, tenant_id, payload)
    if held is not None and held.unpaid:  # held before the sale was heard
        _hold_service(db, tenant_id, line_id)
    if held is not None and not held.payload:
        held.order_id = UUID(str(payload["order_id"]))
        held.payload = dict(payload)
    if held is None:
        held = SubscriptionSoldLine(
            tenant_id=tenant_id,
            line_id=line_id,
            order_id=UUID(str(payload["order_id"])),
            payload=dict(payload),
        )
        db.add(held)
    held.why = None if why is None else why[:255]


def _hold_service(db: Session, tenant_id: UUID, line_id: UUID) -> None:
    """Hold the line's service if it hasn't begun: begun or running is left."""
    contract = db.scalar(
        select(SubscriptionContract)
        .where(
            SubscriptionContract.tenant_id == tenant_id,
            SubscriptionContract.source_code == SALE_SOURCE,
            SubscriptionContract.source_id == line_id,
        )
        .with_for_update()
    )
    if (
        contract is None
        or str(contract.status) != "waiting"
        or LINE_WORK.started(db, tenant_id, line_id)
    ):
        return
    contract.held_for_payment = True
    contract.not_charged = NotCharged.waits_for_payment


def lines_left(db: Session, tenant_id: UUID) -> list[dict[str, object]]:
    return [
        dict(payload)
        for payload in db.scalars(
            select(SubscriptionSoldLine.payload)
            .where(
                SubscriptionSoldLine.tenant_id == tenant_id,
                SubscriptionSoldLine.why.is_not(None),
                SubscriptionSoldLine.cancelled.is_(False),
            )
            .order_by(SubscriptionSoldLine.created_at)
        )
    ]


def cancelled_lines(
    db: Session, tenant_id: UUID
) -> list[tuple[UUID, UUID | None, str | None]]:
    """``(line, its subscription, that one's status)`` of each cancelled line."""
    rows = db.execute(
        select(
            SubscriptionSoldLine.line_id,
            SubscriptionContract.id,
            SubscriptionContract.status,
        )
        .outerjoin(
            SubscriptionContract,
            and_(
                SubscriptionContract.tenant_id == SubscriptionSoldLine.tenant_id,
                SubscriptionContract.source_code == SALE_SOURCE,
                SubscriptionContract.source_id == SubscriptionSoldLine.line_id,
            ),
        )
        .where(
            SubscriptionSoldLine.tenant_id == tenant_id,
            SubscriptionSoldLine.cancelled.is_(True),
        )
    )
    return [
        (line_id, contract_id, None if status is None else str(status))
        for line_id, contract_id, status in rows
    ]


def forget_line(db: Session, tenant_id: UUID, line_id: UUID) -> None:
    if (held := _held(db, tenant_id, line_id)) is not None:
        db.delete(held)


def line_sold(event: ClaimedEvent, db: Session) -> None:
    take(db, event.tenant_id, event.payload)


def line_cancelled(event: ClaimedEvent, db: Session) -> None:
    """Marked here, let go by the run: a subscription still waiting is ended."""
    line_id = UUID(str(event.payload["line_id"]))
    held = _held(db, event.tenant_id, line_id)
    if held is None:
        # kept, so that the word of its sale arriving late starts nothing
        held = SubscriptionSoldLine(
            tenant_id=event.tenant_id,
            line_id=line_id,
            order_id=UUID(str(event.payload["order_id"])),
            payload={},
        )
        db.add(held)
    held.cancelled = True


def order_cancelled(event: ClaimedEvent, db: Session) -> None:
    for held in db.scalars(
        select(SubscriptionSoldLine).where(
            SubscriptionSoldLine.tenant_id == event.tenant_id,
            SubscriptionSoldLine.order_id == UUID(str(event.payload["order_id"])),
        )
    ):
        held.cancelled = True


def _stands(db: Session, tenant_id: UUID, row: SubscriptionLineCharge) -> bool:
    """Whether money stands against the charge; unknown counts as yes."""
    state = line_state(db, tenant_id, row)
    return state is None or state.state in ("invoiced", "paid", "needs_a_look")


def _ending_money(db: Session, tenant_id: UUID, contract: Any) -> str:
    """What ending it does with money, said before anybody ends it."""
    # no amount is made here
    if elsewhere(contract):
        return "Unused days are credited where it is charged, not here."
    rows = db.scalars(
        select(SubscriptionLineCharge)
        .where(
            SubscriptionLineCharge.tenant_id == tenant_id,
            SubscriptionLineCharge.contract_id == contract.id,
        )
        .order_by(SubscriptionLineCharge.number)
    ).all()
    version = db.scalar(
        select(SubscriptionContractVersion).where(
            SubscriptionContractVersion.tenant_id == tenant_id,
            SubscriptionContractVersion.contract_id == contract.id,
            SubscriptionContractVersion.state == "effective",
        )
    )
    last = rows[-1] if rows else None
    prepaid = last is not None and paid_ahead_row(db, tenant_id, contract, last)
    if not prepaid and (version is None or version.collection_timing != "advance"):
        return "It is billed up to the last day."
    never_ran = contract.count_rule is not None and contract.started_on is None
    back = never_ran or (
        version is not None
        and db.scalar(
            select(Offer.unused_comes_back)
            .join(OfferVersion, OfferVersion.offer_id == Offer.id)
            .join(
                SubscriptionContractLine,
                SubscriptionContractLine.offer_version_id == OfferVersion.id,
            )
            .where(SubscriptionContractLine.contract_version_id == version.id)
            .limit(1)
        )
    )
    words = (
        "Paid days after the last day are credited."
        if back
        else "Paid days after the last day are not given back."
    )
    if prepaid and last.starts_at is not None:
        state = line_state(db, tenant_id, last)
        if state is not None and state.state == "waiting":
            words = f"{words} The days used and not paid are still asked."
    return words


#: How a quote line names the published version whose price it took (written by
#: sales' "Add a plan").


_NOT_STARTED: Final = (
    "The plan is sold at its own price and the line's differs: "
    "it would not be started. Add it again"
)


class _LineWork:
    """What sales asks of the module that delivers and bills a line."""

    billed_words = "Billed with the subscription"
    #: Who is told ``running``'s words; anybody else that something runs.
    running_right = "subscriptions.subscription.read"

    def coverage_check(
        self, db: Session, tenant_id: UUID, line_kind: str, catalogue_ref: str | None
    ) -> bool | None:
        """What the plan of a sold line says of a coverage check before the order
        goes on; None: nothing (no plan, or the company's rule)."""
        plan = _plan(db, tenant_id, catalogue_ref)
        if plan is None or plan.coverage_check == CoverageCheck.company_rule:
            return None
        return plan.coverage_check == CoverageCheck.needed

    def state(self, db: Session, tenant_id: UUID, line_id: UUID) -> str:
        status = _taken(db, tenant_id, line_id)
        if status is None:
            return ""
        return "open" if status == "waiting" else "done"

    def said(self, db: Session, tenant_id: UUID, line_id: UUID) -> str:
        """What the order says on a line taken here."""
        if elsewhere(_contract(db, tenant_id, line_id)):
            return "Charged elsewhere"
        return self.billed_words

    def first_billed(self, db: Session, tenant_id: UUID, line_id: UUID) -> bool:
        """Its set-up price and first period are invoiced, or it asks for
        nothing: the order's money has nothing more to pay here."""
        contract = _contract(db, tenant_id, line_id)
        if contract is None:
            return False
        if str(contract.status) in ENDED and contract.started_on is None:
            return True
        if elsewhere(contract):
            return True  # another system charges it: nothing more to pay here
        if not charged_here():
            return False  # nothing here says an invoice exists
        keys = [setup_keys(contract)] if contract.setup_price else []
        first = db.scalars(
            select(SubscriptionLineCharge).where(
                SubscriptionLineCharge.tenant_id == tenant_id,
                SubscriptionLineCharge.contract_id == contract.id,
                SubscriptionLineCharge.number == 1,
            )
        ).all()
        if not first:
            return False
        keys += [[_row_key(row)] for row in first if not row.free]
        return all(
            any(
                answer is not None and answer.invoice_id is not None
                for answer in (charge_state(db, tenant_id, key) for key in asked)
            )
            for asked in keys
        )

    def started(self, db: Session, tenant_id: UUID, line_id: UUID) -> bool:
        """Begun once the service has started or money stands against it: a
        charge only asked, and not paid or invoiced, is taken back with the
        line."""
        contract = _contract(db, tenant_id, line_id)
        if contract is None:
            return False
        if contract.started_on is not None:
            return True
        asked = db.scalars(
            select(SubscriptionLineCharge).where(
                SubscriptionLineCharge.tenant_id == tenant_id,
                SubscriptionLineCharge.contract_id == contract.id,
                SubscriptionLineCharge.free.is_(False),
            )
        )
        return any(_stands(db, tenant_id, row) for row in asked)

    def let_go(self, ctx: ListContext, line_id: UUID, right: str) -> None:
        """End the subscription of a line cancelled before it began, in the
        cancel's save. ``right`` is the one the cancel of the line asked: while
        nothing has started or been charged, it is enough."""
        contract = _contract(ctx.db, ctx.tenant_id, line_id)
        if contract is None or str(contract.status) in ENDED:
            return
        if self.started(ctx.db, ctx.tenant_id, line_id):
            raise ConflictError("The service has started.", code="blocked")
        end_unstarted(
            ctx,
            contract.id,
            right,
            "The sold line was cancelled",
            Key("message", f"line_cancelled:{line_id}"),
        )

    def running(self, db: Session, tenant_id: UUID, line_id: UUID) -> str:
        """What still runs under the line, in words; empty: nothing."""
        contract = _contract(db, tenant_id, line_id)
        if contract is None or str(contract.status) in ENDED:
            return ""
        if not self.started(db, tenant_id, line_id):
            return ""
        return (
            f"Subscription {contract.service_number} is running. "
            f"{_ending_money(db, tenant_id, contract)}"
        )

    def end_on(self, ctx: ListContext, line_id: UUID, day: date, reason: str) -> None:
        """End it on a chosen last day, by the same action and under the asker's
        own right to cancel a subscription."""
        contract = _contract(ctx.db, ctx.tenant_id, line_id)
        if contract is None:
            raise ConflictError("No subscription for this line.", code="blocked")
        carry_out(
            ctx,
            SubscriptionContract,
            "end_on",
            contract.id,
            reason=reason,
            values={"last_day": day},
            key=Key("message", f"end_on:{line_id}:{day.isoformat()}"),
        )

    def hold(self, db: Session, tenant_id: UUID, line_id: UUID) -> None:
        """The line's order waits for money again: what hasn't begun waits."""
        row = _held(db, tenant_id, line_id)
        if row is None:  # the sale isn't heard yet, or the line is no plan's
            row = SubscriptionSoldLine(tenant_id=tenant_id, line_id=line_id, payload={})
            db.add(row)
        row.unpaid = True
        _hold_service(db, tenant_id, line_id)
        db.flush()

    def release(self, db: Session, tenant_id: UUID, line_id: UUID) -> None:
        """Paid again: what was held goes on by the ordinary start rules."""
        if (row := _held(db, tenant_id, line_id)) is not None:
            row.unpaid = False
        contract = _contract(db, tenant_id, line_id)
        if contract is not None and contract.held_for_payment:
            contract.held_for_payment = False
            contract.not_charged = nothing_to_say(contract)
        db.flush()

    def heard_on(self, db: Session, tenant_id: UUID, line_id: UUID) -> datetime | None:
        """When this module first heard of the line."""
        row = _held(db, tenant_id, line_id)
        return None if row is None else row.created_at

    def why_not(self, db: Session, tenant_id: UUID, line_id: UUID) -> str:
        return str(
            db.scalar(
                select(SubscriptionSoldLine.why).where(
                    SubscriptionSoldLine.tenant_id == tenant_id,
                    SubscriptionSoldLine.line_id == line_id,
                )
            )
            or ""
        )

    def would_refuse(
        self, db: Session, tenant_id: UUID, payload: Mapping[str, object]
    ) -> str:
        """Why the subscription of this line could not be started now; "": it
        could, or the line is no plan's. Keeps nothing: it is the start itself,
        rolled back."""
        currency = str(payload["currency"])
        plan = _plan(db, tenant_id, str(payload.get("catalogue_ref") or ""))
        if payload.get("line_kind") not in _RECURRING or plan is None:
            return ""
        every = _cadence(
            _setting(db, tenant_id, SOLD_INVOICE_EVERY),
            _setting(db, tenant_id, SOLD_BILLED),
            load_display(db, tenant_id).timezone.key,
        )
        # terms recorded a moment ago start a second later: asked a minute on
        soon = datetime.now(UTC) + timedelta(minutes=1)
        named = payload.get("customer_id")
        customer = None if named is None else UUID(str(named))
        for account, code in accounts_of(db, tenant_id, customer):
            if (
                code == currency
                and not plan.never_stopped
                and prepaid_period_differs(
                    db,
                    tenant_id,
                    account,
                    every.invoice_interval_unit.value,
                    every.invoice_interval_count,
                    soon,
                )
            ):
                return "The account pays ahead for another length of time"
        nested = db.begin_nested()
        try:
            return start(db, tenant_id, payload) or ""
        except (ConflictError, ValueError) as error:
            return str(error)[:200] or "The subscription could not be started"
        finally:
            nested.rollback()

    def offered(
        self, db: Session, tenant_id: UUID, place_id: UUID | None
    ) -> list[tuple[str, str, Decimal, str, str, str, Decimal]]:
        """The plans for sale to anybody at the place, each at the catalogue
        price on sale today: the whole of it (price times quantity), with the
        version it is from and the quantity. A plan whose price is agreed with
        each customer, or that could not be started, is not offered."""
        region = (
            None
            if place_id is None
            else db.scalar(
                select(Place.region_id).where(
                    Place.tenant_id == tenant_id, Place.id == place_id
                )
            )
        )
        every = sold_every(db, tenant_id)
        found = []
        for plan in open_plans(db, tenant_id, None, region_id=region):
            currencies = db.scalars(
                select(OfferVersionPrice.currency)
                .join(
                    OfferVersion,
                    (OfferVersion.tenant_id == OfferVersionPrice.tenant_id)
                    & (OfferVersion.id == OfferVersionPrice.offer_version_id),
                )
                .where(
                    OfferVersion.tenant_id == tenant_id,
                    OfferVersion.offer_id == plan.id,
                )
                .distinct()
                .order_by(OfferVersionPrice.currency)
            )
            for currency in currencies:
                price = _published_price(db, tenant_id, plan.id, currency)
                if price is None:
                    continue
                version, row = price
                amount = row.amount * row.quantity
                if (
                    version.pricing_mode != "catalog_price"
                    or amount <= 0
                    or lacks_speeds(db, tenant_id, plan, version)
                ):
                    continue
                found.append(
                    (
                        str(plan.id),
                        plan.name,
                        amount,
                        currency,
                        every,
                        str(version.id),
                        row.quantity,
                    )
                )
        return found

    def staff_plans(self, db: Session, tenant_id: UUID) -> list[tuple[str, str]]:
        """``(reference, words)`` of every plan staff may put on a quote: on
        sale today and complete. Whom it is open to is asked at the press."""
        found = []
        for plan in db.scalars(
            select(Offer)
            .where(
                Offer.tenant_id == tenant_id,
                Offer.status == "published",
                Offer.is_add_on.is_(False),
            )
            .order_by(Offer.name, Offer.code)
        ):
            currencies = db.scalars(
                select(OfferVersionPrice.currency)
                .join(
                    OfferVersion,
                    (OfferVersion.tenant_id == OfferVersionPrice.tenant_id)
                    & (OfferVersion.id == OfferVersionPrice.offer_version_id),
                )
                .where(
                    OfferVersion.tenant_id == tenant_id,
                    OfferVersion.offer_id == plan.id,
                )
                .distinct()
                .order_by(OfferVersionPrice.currency)
            )
            prices = []
            for currency in currencies:
                price = _published_price(db, tenant_id, plan.id, currency)
                if price is None or lacks_speeds(db, tenant_id, plan, price[0]):
                    continue
                row = price[1]
                prices.append(f"{currency} {row.amount * row.quantity:,.2f}")
            if prices:
                found.append((str(plan.id), f"{plan.name}: {', '.join(prices)}"))
        return found

    def for_line(
        self,
        db: Session,
        tenant_id: UUID,
        reference: str,
        currency: str,
        customer_id: UUID | None,
        place_id: UUID | None,
    ) -> tuple[str, Decimal, str] | None:
        """``(name, price of one before VAT, version)`` of a plan sold to them
        there today in that currency; None: it isn't."""
        plan = _plan(db, tenant_id, reference)
        if plan is None:
            return None
        region = (
            None
            if place_id is None
            else db.scalar(
                select(Place.region_id).where(
                    Place.tenant_id == tenant_id, Place.id == place_id
                )
            )
        )
        if closed_to(
            db, tenant_id, plan, customer_id, region_id=region, by_customer=False
        ):
            return None
        price = _published_price(db, tenant_id, plan.id, currency)
        if price is None or lacks_speeds(db, tenant_id, plan, price[0]):
            return None
        version, row = price
        return plan.name, row.amount * row.quantity, str(version.id)

    def quote_line_note(
        self,
        db: Session,
        tenant_id: UUID,
        reference: str,
        currency: str,
        customer_id: UUID | None,
        place_id: UUID | None,
        priced_from: str,
        unit_price: Decimal,
    ) -> str:
        """What staff should know of a quote's plan line before the customer
        agrees; "": nothing, or the line is no plan's. Changes nothing: the
        quote's price stands until somebody changes it."""
        plan = _plan(db, tenant_id, reference)
        if plan is None:
            return ""
        now = self.for_line(db, tenant_id, reference, currency, customer_id, place_id)
        if now is None:
            return (
                "The plan is not sold to this customer or at this place: "
                "choose another"
            )
        _name, price, version = now
        taken_from = None
        if priced_from.startswith(PRICE_VERSION):
            taken_from = db.scalar(
                select(OfferVersion).where(
                    OfferVersion.tenant_id == tenant_id,
                    OfferVersion.offer_id == plan.id,
                    OfferVersion.id == UUID(priced_from.removeprefix(PRICE_VERSION)),
                )
            )
        then = unit_price
        if taken_from is not None:
            row = db.scalar(
                select(OfferVersionPrice).where(
                    OfferVersionPrice.tenant_id == tenant_id,
                    OfferVersionPrice.offer_version_id == taken_from.id,
                    OfferVersionPrice.currency == currency,
                )
            )
            if row is not None:
                then = row.amount * row.quantity
            if unit_price != then and taken_from.pricing_mode == "catalog_price":
                return _NOT_STARTED
        if taken_from is None and price != unit_price:
            # no version named: it starts at the one on sale, at its own price
            on_sale = db.scalar(
                select(OfferVersion).where(
                    OfferVersion.tenant_id == tenant_id,
                    OfferVersion.id == UUID(version),
                )
            )
            if on_sale is not None and on_sale.pricing_mode == "catalog_price":
                return _NOT_STARTED
        if price != then:
            return (
                "The plan's price has changed since you added it: add it again, "
                "or keep the price of the quote"
            )
        return ""

    def delivery(
        self, db: Session, tenant_id: UUID, line_kind: str, catalogue_ref: str | None
    ) -> str:
        """A plan line is handed over as a subscription."""
        mine = self.bills_itself(db, tenant_id, line_kind, catalogue_ref)
        return "delivers" if mine else ""

    def bills_itself(
        self, db: Session, tenant_id: UUID, line_kind: str, catalogue_ref: str | None
    ) -> bool:
        return (
            line_kind in _RECURRING and _plan(db, tenant_id, catalogue_ref) is not None
        )


LINE_WORK: Final = _LineWork()

__all__ = [
    "LINE_CANCELLED",
    "LINE_SOLD",
    "LINE_WORK",
    "ORDER_CANCELLED",
    "cancelled_lines",
    "forget_line",
    "line_cancelled",
    "line_sold",
    "lines_left",
    "order_cancelled",
    "start",
    "take",
]
