"""A lower recount gives money back: a credit note through billing, never a
changed invoice. Every credit needs a person's press, and the press gives
billing's credit note in the same save. A credit note is what is due back in all
on the invoice line less what standing credit notes took off it, so parts given
one at a time add up to the whole. An amount never charged is only asked for
less."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_billing import (
    BillingPorts,
    CreditInvoice,
    billing_commands,
    credit_note_voided,
    get_billed_charge,
    line_credit_split,
    line_still_carries,
)
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import Command, Key, lock_together, run_command
from dotmac_kernel.lists import ListContext
from dotmac_kernel.money import Money
from dotmac_money_flows import (
    RatedChargeKeyV1,
    charge_ports,
    charge_state,
    charge_stopped,
)
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_usage_rating.definitions import APPROVE
from dotmac_usage_rating.models import (
    CreditState,
    RatedUsageObligation,
    UsageAllowance,
    UsageCredit,
)

SOURCE_SYSTEM: Final = "usage_rating"
SOURCE_KIND: Final = "usage_rating.extra_use"
_SIX: Final = Decimal("0.000001")


#: The credits that have taken something off what was rated.
_GIVEN: Final = (CreditState.credited, CreditState.not_charged)


def key_of(obligation_id: UUID) -> RatedChargeKeyV1:
    return RatedChargeKeyV1(SOURCE_SYSTEM, SOURCE_KIND, str(obligation_id), "1")


def _credited(
    db: Session,
    tenant_id: UUID,
    where: Any,
    states: tuple[CreditState, ...],
) -> Decimal:
    """A credit whose own credit note was voided counts as not given."""
    total = db.scalar(
        select(func.coalesce(func.sum(UsageCredit.gigabytes), 0)).where(
            UsageCredit.tenant_id == tenant_id,
            UsageCredit.state.in_(states),
            UsageCredit.id.not_in(
                voided(db, tenant_id, where) if CreditState.credited in states else []
            ),
            where,
        )
    )
    return Decimal(total or 0).quantize(_SIX)


def voided(db: Session, tenant_id: UUID, where: Any) -> list[UUID]:
    """The given credits whose own credit note was voided since."""
    found = []
    for credit_id, obligation_id in db.execute(
        select(UsageCredit.id, UsageCredit.obligation_id).where(
            UsageCredit.tenant_id == tenant_id,
            UsageCredit.state == CreditState.credited,
            where,
        )
    ).all():
        billed = _billed(db, tenant_id, obligation_id)
        if (
            billed is not None
            and billed.invoice_id is not None
            and credit_note_voided(
                db,
                scope=TenantScope(tenant_id),
                invoice_id=billed.invoice_id,
                source_ref=f"usage_credit:{credit_id}",
            )
        ):
            found.append(credit_id)
    return found


def not_charged(db: Session, tenant_id: UUID, obligation_id: UUID) -> Decimal:
    """The part of a rated amount that is never to be asked for."""
    total = db.scalar(
        select(func.coalesce(func.sum(UsageCredit.price), 0)).where(
            UsageCredit.tenant_id == tenant_id,
            UsageCredit.obligation_id == obligation_id,
            UsageCredit.state == CreditState.not_charged,
        )
    )
    return Decimal(total or 0)


def not_asked(db: Session, tenant_id: UUID, obligation_id: UUID) -> Decimal:
    """The gigabytes of a rated amount that are never to be asked for."""
    total = db.scalar(
        select(func.coalesce(func.sum(UsageCredit.gigabytes), 0)).where(
            UsageCredit.tenant_id == tenant_id,
            UsageCredit.obligation_id == obligation_id,
            UsageCredit.state == CreditState.not_charged,
        )
    )
    return Decimal(total or 0).quantize(_SIX)


@dataclass(frozen=True, slots=True)
class Lower:
    #: ``None``: go on and rate what is above ``already``.
    answer: str | None
    already: Decimal = Decimal(0)


def settled_at(
    db: Session, tenant_id: UUID, service_id: UUID, first: date, rated: Decimal
) -> Decimal:
    """Gigabytes the month stands at: rated, less what was given back."""
    mine = (UsageCredit.service_id == service_id) & (UsageCredit.period_start == first)
    return rated - _credited(db, tenant_id, mine, _GIVEN)


def differs(
    db: Session,
    *,
    tenant_id: UUID,
    service_id: UUID,
    first: date,
    rated: Decimal,
    extra: Decimal,
) -> bool:
    """Whether what is counted is another amount than what the month settled at.
    A credit a person refused is not a difference."""
    mine = (UsageCredit.service_id == service_id) & (UsageCredit.period_start == first)
    settled = settled_at(db, tenant_id, service_id, first, rated)
    if extra >= settled:
        return extra > settled
    return settled - extra > _credited(db, tenant_id, mine, (CreditState.refused,))


def give_back(
    db: Session,
    *,
    tenant_id: UUID,
    service_id: UUID,
    customer_id: UUID,
    first: date,
    rated: Decimal,
    extra: Decimal,
    now: datetime,
    said_by: str | None = None,
) -> Lower:
    """Set the credits of one month against what is now counted. ``said_by``:
    a person presses now, so the waiting credits are made afresh and the caller
    gives them in this save, from the count the person was shown. A waiting
    credit that still says the right amount otherwise stays; a stale one is
    withdrawn and raised again. What a person refused is not raised again."""
    mine = (UsageCredit.service_id == service_id) & (UsageCredit.period_start == first)
    waiting_rows = db.scalars(
        select(UsageCredit)
        .where(
            UsageCredit.tenant_id == tenant_id,
            mine,
            UsageCredit.state == CreditState.waiting,
        )
        .with_for_update()
    ).all()
    settled = rated - _credited(db, tenant_id, mine, _GIVEN)
    refused = _credited(db, tenant_id, mine, (CreditState.refused,))
    left = Decimal(0) if extra >= settled else settled - extra - refused
    if (
        said_by is None
        and left > 0
        and left == sum((row.gigabytes for row in waiting_rows), Decimal(0))
    ):
        return Lower("needs_credit")
    for row in waiting_rows:
        row.state = CreditState.withdrawn
    db.flush()
    if extra >= settled:
        return Lower(None, settled)
    if left <= 0:
        return Lower("nothing")
    waiting = False
    for obligation, part in _parts(db, tenant_id, service_id, first, left):
        price = (obligation.net_amount * part / obligation.quantity).quantize(
            _SIX, rounding=ROUND_HALF_UP
        )
        if charge_state(db, tenant_id, key_of(obligation.id)) is None:
            state = CreditState.not_charged
        else:
            state = CreditState.waiting
        waiting = waiting or state == CreditState.waiting
        db.add(
            UsageCredit(
                id=uuid4(),
                tenant_id=tenant_id,
                service_id=service_id,
                customer_id=customer_id,
                period_start=first,
                obligation_id=obligation.id,
                gigabytes=part,
                price=price,
                currency=obligation.currency,
                state=state,
                raised_at=now,
                # one never charged is decided here; the others when given
                decided_by=said_by if state == CreditState.not_charged else None,
            )
        )
    db.flush()
    return Lower("needs_credit" if waiting else "credited")


def _parts(
    db: Session,
    tenant_id: UUID,
    service_id: UUID,
    first: date,
    left: Decimal,
    *,
    withdrawn: bool = False,
) -> list[tuple[RatedUsageObligation, Decimal]]:
    """``left`` gigabytes over the month's rated amounts, newest first.
    ``withdrawn``: waiting credits are about to be withdrawn, so hold nothing."""
    taken = _GIVEN if withdrawn else (*_GIVEN, CreditState.waiting)
    found = []
    for obligation in db.scalars(
        select(RatedUsageObligation)
        .where(
            RatedUsageObligation.tenant_id == tenant_id,
            RatedUsageObligation.usage_reference.like(
                f"{service_id}:{first.isoformat()}:%"
            ),
        )
        .order_by(RatedUsageObligation.usage_reference.desc())
    ).all():
        if left <= 0:
            break
        open_ = obligation.quantity - _credited(
            db, tenant_id, UsageCredit.obligation_id == obligation.id, taken
        )
        part = min(left, open_)
        if part > 0:
            found.append((obligation, part))
            left -= part
    return found


def _billed(db: Session, tenant_id: UUID, obligation_id: UUID) -> Any:
    key = key_of(obligation_id)
    return get_billed_charge(
        db,
        scope=TenantScope(tenant_id),
        source_system=key.source_system,
        source_kind=key.source_kind,
        source_fact_id=key.source_fact_id,
        source_fact_version=key.source_fact_version,
    )


def _due(billed: Any, gigabytes: Decimal, asked: Decimal) -> Decimal:
    """What is due back in all for ``gigabytes`` of the ``asked`` ones invoiced:
    rounded down, so never more than due, and the whole line at the end."""
    total = billed.total_amount
    if gigabytes >= asked:
        return total.amount
    return (total.amount * gigabytes / asked).quantize(
        Decimal(1).scaleb(-total.currency.minor_units), rounding=ROUND_DOWN
    )


def _given(db: Session, tenant_id: UUID, billed: Any) -> Decimal:
    """What standing credit notes, a person's own too, took off the line."""
    return billed.total_amount.amount - line_still_carries(
        db,
        scope=TenantScope(tenant_id),
        invoice_id=billed.invoice_id,
        line_id=billed.line_id,
    )


def _owing(
    db: Session,
    tenant_id: UUID,
    obligation: RatedUsageObligation,
    billed: Any,
    more: Decimal,
) -> tuple[Decimal, Decimal]:
    """``(off the line already, still to give)`` once ``more`` gigabytes are
    given too."""
    # the invoice was made without what is never asked: the part is of the rest
    asked = obligation.quantity - not_asked(db, tenant_id, obligation.id)
    earlier = _credited(
        db,
        tenant_id,
        UsageCredit.obligation_id == obligation.id,
        (CreditState.credited,),
    )
    given = _given(db, tenant_id, billed)
    return given, max(Decimal(0), _due(billed, earlier + more, asked) - given)


@dataclass(frozen=True, slots=True)
class Shown:
    """What one credit would come to, for the page before the press."""

    gigabytes: Decimal
    invoice: str
    #: Credit notes that already took something off the line, with VAT.
    before: Decimal | None = None
    net: Decimal | None = None
    vat: Decimal | None = None
    currency: str = ""
    #: Not invoiced yet: its month is pressed again once it is.
    later: bool = False


def shown(
    db: Session,
    tenant_id: UUID,
    obligation: RatedUsageObligation,
    gigabytes: Decimal,
) -> Shown:
    if charge_state(db, tenant_id, key_of(obligation.id)) is None:
        return Shown(gigabytes, "not invoiced: not asked for, no credit note")
    billed = _billed(db, tenant_id, obligation.id)
    if billed is None or billed.invoice_id is None:
        if _to_be_invoiced(db, tenant_id, key_of(obligation.id)):
            return Shown(gigabytes, "not invoiced yet", later=True)
        return Shown(gigabytes, "never invoiced: no credit note")
    name = str(billed.invoice_number or billed.invoice_id)
    currency = billed.total_amount.currency
    if billed.voided:
        return Shown(gigabytes, f"{name}: voided, no credit note")
    given, part = _owing(db, tenant_id, obligation, billed, gigabytes)
    net = vat = Decimal(0)
    if part > 0:
        found = line_credit_split(
            db,
            scope=TenantScope(tenant_id),
            invoice_id=billed.invoice_id,
            line_id=billed.line_id,
            total=Money.of(part, currency),
        )
        net, vat = found.pre_tax.amount, found.tax.amount
    return Shown(gigabytes, name, given, net, vat, currency.code)


def would_credit(
    db: Session,
    tenant_id: UUID,
    service_id: UUID,
    first: date,
    stands: Decimal,
    counted: Decimal,
) -> list[Shown]:
    """What a press on the month's difference would credit, before it."""
    mine = (UsageCredit.service_id == service_id) & (UsageCredit.period_start == first)
    refused = _credited(db, tenant_id, mine, (CreditState.refused,))
    left = Decimal(0) if counted >= stands else stands - counted - refused
    return [
        shown(db, tenant_id, obligation, part)
        for obligation, part in _parts(
            db, tenant_id, service_id, first, left, withdrawn=True
        )
    ]


def still_due(
    db: Session,
    tenant_id: UUID,
    service_id: UUID,
    first: date,
    stands: Decimal,
    counted: Decimal,
) -> bool:
    """Whether the month's waiting credits are together what is due back now."""
    mine = (UsageCredit.service_id == service_id) & (UsageCredit.period_start == first)
    refused = _credited(db, tenant_id, mine, (CreditState.refused,))
    waiting = _credited(db, tenant_id, mine, (CreditState.waiting,))
    return stands - counted - refused == waiting


def _to_be_invoiced(db: Session, tenant_id: UUID, key: RatedChargeKeyV1) -> bool:
    """Whether a charge with no invoice can still get one."""
    answer = charge_state(db, tenant_id, key)
    return (
        answer is not None
        and answer.state not in ("withdrawn", "taken_back")
        and not charge_stopped(db, tenant_id, key)
    )


def _credit_note() -> Command:
    """Billing's own command. The right asked is the approver's: the person's
    yes is what makes the note."""
    command = billing_commands(
        # a credit note is numbered like the documents money flows issues
        BillingPorts(numbering=charge_ports().numbering)
    )["billing.invoice.credit"]
    return replace(command, permission=APPROVE)


def hold(ctx: ListContext, service_id: UUID) -> None:
    """Lock everything a service's recount credits depend on, before anything is
    worked out: its allowances, its waiting credits, its rated amounts, then
    billing's account and invoice, in billing's order."""
    db = ctx.db
    mine = f"{service_id}:%"
    rows: list[Any] = []
    for model, where in (
        (UsageAllowance, UsageAllowance.service_id == service_id),
        (
            UsageCredit,
            (UsageCredit.service_id == service_id)
            & (UsageCredit.state == CreditState.waiting),
        ),
        (RatedUsageObligation, RatedUsageObligation.usage_reference.like(mine)),
    ):
        rows = list(  # the last kept are the rated amounts
            db.scalars(
                select(model)
                .where(model.tenant_id == ctx.tenant_id, where)
                .order_by(model.id)
                .with_for_update()
            )
        )
    invoices = {}
    for obligation in rows:
        billed = _billed(db, ctx.tenant_id, obligation.id)
        if billed is not None and billed.invoice_id is not None:
            invoices[billed.invoice_id] = billed.total_amount
    if not invoices:
        return
    command = _credit_note()
    lock_together(
        ctx,
        [
            (
                command,
                CreditInvoice(
                    invoice_id=invoice_id,
                    total=total,
                    occurred_at=ctx.now,
                    source_ref="",
                    reason="",
                    actor_ref=ctx.actor_id,
                ),
                Key("form", f"lock:{invoice_id}"),
            )
            for invoice_id, total in invoices.items()
        ],
    )


class NotInvoiced(Exception):
    """The charge stands and has no invoice yet."""


def give(ctx: ListContext, credit: UsageCredit) -> None:
    """One credit a person saw, once (D-1232), in this save and behind `hold`. On
    an invoice that stands: billing's own credit note, dated today. No invoice
    that ever will be (voided, withdrawn, stopped): nothing was kept, so nothing
    is owed back, and the amount is never asked."""
    db = ctx.db
    obligation = db.get(RatedUsageObligation, credit.obligation_id)
    assert obligation is not None  # the credit's own foreign key
    billed = _billed(db, ctx.tenant_id, credit.obligation_id)
    credit.decided_by = ctx.actor_id
    if billed is None or billed.invoice_id is None:
        if _to_be_invoiced(db, ctx.tenant_id, key_of(credit.obligation_id)):
            raise NotInvoiced
        credit.state = CreditState.not_charged
    elif billed.voided:
        credit.state = CreditState.not_charged
    else:
        _, part = _owing(db, ctx.tenant_id, obligation, billed, credit.gigabytes)
        if part > 0:
            run_command(
                ctx,
                _credit_note(),
                CreditInvoice(
                    invoice_id=billed.invoice_id,
                    total=Money.of(part, billed.total_amount.currency),
                    occurred_at=ctx.now,
                    source_ref=f"usage_credit:{credit.id}",
                    reason="Use was recounted lower",
                    actor_ref=ctx.actor_id,
                    line_id=billed.line_id,
                ),
                Key("form", f"usage_credit:{credit.id}"),
            )
        credit.state = CreditState.credited
    db.flush()


__all__ = [
    "Lower",
    "NotInvoiced",
    "Shown",
    "differs",
    "give",
    "give_back",
    "hold",
    "settled_at",
    "still_due",
    "key_of",
    "not_charged",
    "shown",
    "voided",
    "would_credit",
]
