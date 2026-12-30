"""Asking, agreeing and carrying out a change. A price is shown first; a price
that moved is shown again and agreed again. Nothing is carried out before its
day, or while the service is held or not paid."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_kernel.audit_record import acting
from dotmac_kernel.commands import Answer
from dotmac_kernel.display import company_day, company_zone
from dotmac_kernel.lists import STAFF, ActionRefused, ListContext
from dotmac_kernel.settings_resolver import resolve_value
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_service_changes import ports
from dotmac_service_changes.contracts import ServiceChangeStatus, ServiceChangeType
from dotmac_service_changes.fee import (
    Fee,
    FeeNotSet,
    ask_fee,
    can_ask,
    move_fee,
    payer_of,
)
from dotmac_service_changes.models import ServiceChangeRequest
from dotmac_service_changes.picks import TEAM_DECIDES, areas, asks_beyond, money_asks
from dotmac_service_changes.prices import price_words
from dotmac_service_changes.settings import AT_ONCE, HOLD_DAYS, STARTS


def _word(key: str, default: str) -> LocalizedText:
    return LocalizedText(f"service_changes.{key}", default)


NO_CHANGE: Final = _word("refused", "That change can't be made for this service")
ONE_OPEN: Final = _word("open", "This service already has an open request")
PRICE_MOVED: Final = _word(
    "price_moved", "The price has changed: ask for today's price first"
)
NOT_YET: Final = _word("not_yet", "A change of plan can't be agreed here yet")
NEEDS_SITE: Final = _word("needs_site", "Say what serves the new place")
NEEDS_REASON: Final = _word("needs_reason", "This change is agreed with a reason")
ALREADY_THERE: Final = _word("there", "The service is at that address already")
OTHER_CURRENCY: Final = _word(
    "other_currency", "The fee for moving is in another currency than the account"
)
NO_ADDRESS: Final = _word("no_address", "No free address at the new place")
VISIT_OPEN: Final = _word("visit_open", "This move already has a visit")
NEEDS_DAY: Final = _word("needs_day", "Give the day it was installed, not a later one")
ALREADY_INSTALLED: Final = _word(
    "installed", "The move is installed already: it can't be withdrawn"
)
#: A move that staff still have to complete: nothing can be agreed yet.
AWAITS: Final = _word(
    "awaits", "We will confirm the address and the price before you agree"
)
#: Said instead of a price where another system charges the service (D-1269).
FEE_THERE: Final = "The fee for moving is asked where the service is charged."
#: Said on every price until the tax on it can be worked out before an invoice.
WITHOUT_TAX: Final = "All amounts are without tax."
_OPEN: Final = (ServiceChangeStatus.PENDING, ServiceChangeStatus.APPROVED)


def _said(quote: str, beyond: str, asked: bool) -> str:
    """The price as the request says it; ``asked``: a customer sent it for staff
    to decide."""
    first = f"{TEAM_DECIDES} " if asked else ""
    return f"{first}{quote} {beyond}".strip()[:255]


def _moved_by(db: Session, action: str, cause: str) -> Any:
    """A status that follows from a cause, not from a press."""
    from dotmac_service_changes.manifest import module  # it imports this module

    return acting(db, module, ServiceChangeRequest, action, cause=cause)


def _fee(db: Session, tenant_id: UUID) -> Fee | None:
    try:
        return move_fee(db, tenant_id)
    except FeeNotSet:
        raise ActionRefused(NO_CHANGE) from None


def _quote(
    db: Session,
    tenant_id: UUID,
    service_id: UUID,
    plan: str | None,
    now: datetime,
    new_site: UUID | None = None,
) -> ports.Quote:
    services, plans = ports.services_side(), ports.plans_side()
    if services is not None and _add_on_of(plan):
        side = ports.add_ons_side(db, tenant_id)
        held = services.subscription_of(db, tenant_id, service_id)
        said = None
        if side is not None and held is not None:
            said = side.quote(db, tenant_id, held, _add_on_of(plan), now)
        if said is None:
            raise ActionRefused(NO_CHANGE)
        # written ahead when agreed, so the request is carried at once
        return ports.Quote(said, now)
    if services is None or (plan is not None and plans is None):
        raise ActionRefused(NO_CHANGE)
    found = None
    if plans is not None and plan is not None:
        said = resolve_value(db, STARTS.domain, STARTS.key, tenant_id=tenant_id)
        found = plans.quote(
            db,
            tenant_id,
            services.subscription_of(db, tenant_id, service_id),
            plan_code=plan,
            now=now,
            at_once=str(said or "").strip() == AT_ONCE,
            words=price_words,
        )
    if plan is None:
        fee = _fee(db, tenant_id)
        said = "No change in price."
        if fee is not None and services.charged_elsewhere(db, tenant_id, service_id):
            said = FEE_THERE
        elif fee is not None:
            payer = payer_of(db, tenant_id, service_id)
            if payer is not None and payer.currency != fee.currency:
                raise ActionRefused(OTHER_CURRENCY)
            taxed = "Tax included." if fee.includes_tax else WITHOUT_TAX
            said = (
                f"Fee for moving: {fee.currency} {fee.amount}, once, when the move "
                f"is done. {taxed}"
            )
        after = services.address_after(db, tenant_id, service_id, new_site)
        if after is None:
            raise ActionRefused(NEEDS_SITE)
        said = f"{said} {after}".strip()
        # a move is carried when its visit is done, not at the next period
        return ports.Quote(said, now)
    if found is None:
        raise ActionRefused(NO_CHANGE)
    return ports.Quote(f"{found[0]} {WITHOUT_TAX}", found[1])


def _add_on_of(plan: str | None) -> str:
    """The add-on's code where the request asks for one (``+CODE``), else ""."""
    return plan[1:] if plan and plan.startswith("+") else ""


def _closed(db: Any, tenant_id: UUID, service_id: UUID, plan: str | None) -> str:
    """Asked again when it is saved: a plan the customer may not choose."""
    services, plans = ports.services_side(), ports.plans_side()
    if plan is None or _add_on_of(plan) or services is None or plans is None:
        return ""
    held = services.subscription_of(db, tenant_id, service_id)
    return "" if held is None else plans.closed(db, tenant_id, held, plan)


def _beyond(db: Session, tenant_id: UUID, service_id: UUID, plan: str | None) -> str:
    """The limit of the portal a change of plan goes beyond, or ""."""
    services, plans = ports.services_side(), ports.plans_side()
    if plan is None or _add_on_of(plan) or services is None or plans is None:
        return ""
    held = services.subscription_of(db, tenant_id, service_id)
    return plans.limit(db, tenant_id, held, plan)


#: Said on a move whose new address was not confirmed as served.
NOT_SERVED = "Coverage at the new address is not confirmed."


def _served(said: str | None) -> bool:
    """A "yes", or nobody to ask: the same rule as a new sale."""
    return said is None or said == "yes"


def _person(db: Session, tenant_id: UUID, service_id: UUID, plan: str | None) -> str:
    """Why staff decide a plan change the customer asks for, or ""."""
    services, plans = ports.services_side(), ports.plans_side()
    if plan is None or _add_on_of(plan) or services is None or plans is None:
        return ""
    held = services.subscription_of(db, tenant_id, service_id)
    return plans.person(db, tenant_id, held, money_asks(db, tenant_id))


def hold_ends(db: Session, row: ServiceChangeRequest) -> datetime | None:
    """The agreement's day and the days set (unreadable, 30); None before a move
    is agreed. Addresses kept for it are held until then."""
    said = resolve_value(db, HOLD_DAYS.domain, HOLD_DAYS.key, tenant_id=row.tenant_id)
    text = str(said or "").strip()
    days = int(text) if text.isdigit() else 30
    agreed = row.decided_at
    if agreed is None:
        return None
    if agreed.tzinfo is None:
        agreed = agreed.replace(tzinfo=UTC)
    return agreed + timedelta(days=days)


def _still_held(db: Session, row: ServiceChangeRequest, now: datetime) -> bool:
    ends = hold_ends(db, row)
    return ends is None or now < ends


def keep_hold(
    db: Session, row: ServiceChangeRequest, now: datetime | None = None
) -> str:
    """An agreed move holds its new address until it is carried out; withdrawn,
    or its visit failed for good, the address is free again. Safe to repeat."""
    services = ports.services_side()
    service_id, new_site = row.service_id, row.new_site
    if services is None or service_id is None or new_site is None:
        return ""
    if row.status == ServiceChangeStatus.APPLIED:
        return ""
    if (
        row.status == ServiceChangeStatus.APPROVED
        and not ports.visit_failed(db, row.tenant_id, row.id)
        and _still_held(db, row, now or datetime.now(UTC))
    ):
        return services.hold(db, row.tenant_id, service_id, row.id, new_site)
    services.free(db, row.tenant_id, row.id)
    if row.status != ServiceChangeStatus.APPROVED:
        row.new_site = None  # withdrawn: nothing more to watch
    return ""


def ask(ctx: Any, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    """A new request, with its price. Nothing changes until it is agreed."""
    services = ports.services_side()
    customer = values.get("customer_id")
    plan = str(values.get("requested_offer_reference") or "").strip() or None
    said = str(values.get("service_said") or "").strip()
    if ctx.audience != STAFF and plan is not None:
        # a plan is picked for one service: both come in the one choice
        of, _, plan = plan.partition(" ")
        if not plan or (said and said != of):
            raise ActionRefused(NO_CHANGE)
        said = of
    # an address is chosen from the customer's own; a typed one is only a proposal
    chosen = str(
        values.get("new_address") or values.get("target_address_id") or ""
    ).strip()
    typed = "" if chosen else str(values.get("proposed_address") or "").strip()
    address = None
    if chosen and services is not None and customer:
        address = services.place_of(ctx.db, ctx.tenant_id, UUID(str(customer)), chosen)
        if address is None:
            raise ActionRefused(NO_CHANGE)
    moving = bool(chosen or typed)
    # staff add an add-on on the subscription itself
    if ctx.audience == STAFF and _add_on_of(plan):
        raise ActionRefused(NO_CHANGE)
    # a new plan or a new address, not both and not neither
    if services is None or not customer or (plan is None) != moving:
        raise ActionRefused(NO_CHANGE)
    customer_id = UUID(str(customer))
    named = values.get("service_id") if ctx.audience == STAFF else None
    if named:
        served = (
            UUID(str(named)),
            services.label_of(ctx.db, ctx.tenant_id, UUID(str(named))),
        )
    else:
        served = services.service_of(ctx.db, ctx.tenant_id, customer_id, said)
    if served is None:
        raise ActionRefused(NO_CHANGE)
    service_id, label = served
    if chosen and services.is_at(ctx.db, ctx.tenant_id, service_id, chosen):
        raise ActionRefused(ALREADY_THERE)
    kind = ServiceChangeType.PLAN_CHANGE if plan else ServiceChangeType.RELOCATION
    if _add_on_of(plan):
        kind = ServiceChangeType.ADD_ON
    open_one = ctx.db.scalar(
        select(ServiceChangeRequest)
        .where(
            ServiceChangeRequest.tenant_id == ctx.tenant_id,
            ServiceChangeRequest.service_id == service_id,
            ServiceChangeRequest.change_type == kind,
            ServiceChangeRequest.status.in_(_OPEN),
        )
        .with_for_update()
    )
    if open_one is not None:
        # staff completing what the customer sent replaces it
        if ctx.audience != STAFF or open_one.price_said != AWAITS.default:
            raise ActionRefused(ONE_OPEN)
        with _moved_by(ctx.db, "cancel", "replaced"):
            open_one.status = ServiceChangeStatus.CANCELLED
    site = str(values.get("served_site") or "").strip()
    new_site = UUID(site) if site and address else None
    area = str(values.get("proposed_area_id") or "").strip() if typed else ""
    if area and area not in dict(areas(ctx.db, ctx.tenant_id)):
        raise ActionRefused(NO_CHANGE)
    # a typed street without its area waits for staff: no coverage, plan or visit
    incomplete = bool(typed and not area) or (
        ctx.audience != STAFF
        and moving
        and services.address_after(ctx.db, ctx.tenant_id, service_id, None) is None
    )
    covered = None
    person = ""
    if incomplete:
        quote, beyond = ports.Quote(AWAITS.default, ctx.now), ""
    else:
        if moving:
            covered = ports.coverage(
                ctx.db,
                ctx.tenant_id,
                UUID(chosen) if address else None,
                area or None,
            )
        quote = _quote(ctx.db, ctx.tenant_id, service_id, plan, ctx.now, new_site)
        beyond = _beyond(ctx.db, ctx.tenant_id, service_id, plan)
    # what the rules don't allow is refused, or sent to staff where that is on;
    # an agreed price or money to pay always goes to staff
    if ctx.audience != STAFF:
        if beyond and not asks_beyond(ctx.db, ctx.tenant_id):
            raise ActionRefused(NO_CHANGE)
        if not incomplete:
            person = _person(ctx.db, ctx.tenant_id, service_id, plan)
    beyond = beyond or person
    # an address not confirmed as served goes to a person, whatever the limits
    if not _served(covered):
        beyond = f"{beyond} {NOT_SERVED}".strip()
    for_staff = bool(beyond) and ctx.audience != STAFF
    if ctx.audience != STAFF and _closed(ctx.db, ctx.tenant_id, service_id, plan):
        raise ActionRefused(NO_CHANGE)
    ctx.db.add(
        ServiceChangeRequest(
            id=record_id,
            tenant_id=ctx.tenant_id,
            subject_reference=str(service_id),
            confirmation_key=f"request:{record_id}",
            change_type=kind,
            status=ServiceChangeStatus.PENDING,
            customer_id=customer_id,
            service_id=service_id,
            label=label[:160],
            # a picked service is kept by its name, not its id
            service_said=(label if said == str(service_id) else said)[:160] or None,
            requested_offer_reference=plan,
            target_location_reference=address,
            target_address_id=UUID(chosen) if address else None,
            proposed_address=typed[:200] or None,
            proposed_area_id=area or None,
            new_site=new_site,
            price_said=_said(quote.said, beyond, for_staff),
            coverage_said=covered,
            requested_at=ctx.now,
            effective_from=quote.starts_at,
        )
    )
    ctx.db.flush()
    if incomplete and ctx.audience != STAFF:
        ports.tell(ctx.db, ctx.db.get(ServiceChangeRequest, record_id), "proposal")
    elif for_staff:
        ports.tell(ctx.db, ctx.db.get(ServiceChangeRequest, record_id), "decide")
    return record_id


def _limit_of(db: Session, row: ServiceChangeRequest, outsider: bool = False) -> str:
    """Why a reason is needed to agree it. A customer's own press, and a request
    they sent for staff to decide, also ask whether a person must see it."""
    if row.service_id is None:
        return ""
    plan = row.requested_offer_reference
    found = _beyond(db, row.tenant_id, row.service_id, plan)
    if not found and (outsider or (row.price_said or "").startswith(TEAM_DECIDES)):
        found = _person(db, row.tenant_id, row.service_id, plan)
    unserved = "" if _served(row.coverage_said) else NOT_SERVED
    return " ".join(part for part in (found, unserved) if part)


def _allowed(row: ServiceChangeRequest) -> bool:
    """Staff have allowed a change beyond a limit; the owner has yet to agree."""
    return row.status == ServiceChangeStatus.PENDING and bool(row.rationale)


def _asked(row: ServiceChangeRequest) -> bool:
    return (row.price_said or "").startswith(TEAM_DECIDES)


def _goes_to_staff(db: Session, row: ServiceChangeRequest) -> bool:
    """Whether a customer's press on a change that now needs a reason sends it
    to staff: something arose since they asked (an invoice fell due)."""
    if _asked(row) or row.service_id is None:
        return False
    plan = row.requested_offer_reference
    if _beyond(db, row.tenant_id, row.service_id, plan):
        return asks_beyond(db, row.tenant_id)
    return True


def confirmable(
    ctx: ListContext, record_id: UUID, plain: Callable[[], str | None]
) -> str | None:
    """Not offered for a change of plan until one can be carried out, nor for one
    that needs a reason."""
    row = ctx.db.get(ServiceChangeRequest, record_id)
    plans = ports.plans_side()
    if row is not None and row.price_said == AWAITS.default:
        return AWAITS.default
    if row is not None and row.change_type in (
        ServiceChangeType.PLAN_CHANGE,
        ServiceChangeType.RELOCATION,
    ):
        if row.change_type == ServiceChangeType.PLAN_CHANGE and (
            plans is None or not plans.can_change()
        ):
            return NOT_YET.default
        outsider = ctx.audience != STAFF
        if not _allowed(row) and _limit_of(ctx.db, row, outsider):
            if outsider and _goes_to_staff(ctx.db, row):
                return plain()
            return TEAM_DECIDES if _asked(row) else NEEDS_REASON.default
    return plain()


def confirmable_outside(
    ctx: ListContext, record_id: UUID, plain: Callable[[], str | None]
) -> str | None:
    """Offered only where the change goes beyond a limit of the portal."""
    row = ctx.db.get(ServiceChangeRequest, record_id)
    plans = ports.plans_side()
    if row is None or (
        row.change_type != ServiceChangeType.RELOCATION
        and (plans is None or not plans.can_change())
    ):
        return NOT_YET.default
    open_one = not _allowed(row) and _limit_of(ctx.db, row)
    return plain() if open_one else NO_CHANGE.default


def reprice(db: Session, row: ServiceChangeRequest, now: datetime) -> None:
    """Today's price on the request, to be read before it is agreed."""
    if row.price_said == AWAITS.default or row.service_id is None:
        raise ActionRefused(AWAITS)
    quote = _quote(
        db,
        row.tenant_id,
        row.service_id,
        row.requested_offer_reference,
        now,
        row.new_site,
    )
    asked = (row.price_said or "").startswith(TEAM_DECIDES)
    limit = "" if _allowed(row) else _limit_of(db, row)
    row.price_said = _said(quote.said, limit, asked)
    row.effective_from = quote.starts_at


def set_area(db: Session, row: ServiceChangeRequest, area: str, now: datetime) -> None:
    """Staff say which area a typed address is in; only then is it priced."""
    if row.price_said != AWAITS.default or not row.proposed_address:
        raise ActionRefused(NO_CHANGE)
    if row.service_id is None or area not in dict(areas(db, row.tenant_id)):
        raise ActionRefused(NO_CHANGE)
    row.proposed_area_id = area
    quote = _quote(db, row.tenant_id, row.service_id, None, now, row.new_site)
    row.coverage_said = ports.coverage(db, row.tenant_id, None, area)
    row.price_said = _said(quote.said, _limit_of(db, row), False)
    row.effective_from = quote.starts_at


def _hold_subscription(db: Session, tenant_id: UUID, record_id: UUID) -> None:
    service_id = db.scalar(
        select(ServiceChangeRequest.service_id).where(
            ServiceChangeRequest.tenant_id == tenant_id,
            ServiceChangeRequest.id == record_id,
        )
    )
    if service_id is not None and (services := ports.services_side()) is not None:
        services.hold_subscription(db, tenant_id, service_id)


def hold_first(ctx: ListContext, record_id: UUID) -> None:
    """The subscription of the request's service is held until the save, before
    anything locks the request. One order: subscription, service, change request;
    a take-over goes the same way (D-1319)."""
    _hold_subscription(ctx.db, ctx.tenant_id, record_id)


def _subscription_first(
    db: Session, tenant_id: UUID, record_id: UUID
) -> ServiceChangeRequest | None:
    """The request, locked after its service's subscription (D-1319)."""
    _hold_subscription(db, tenant_id, record_id)
    return db.get(
        ServiceChangeRequest, record_id, with_for_update=True, populate_existing=True
    )


def confirm(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: object,
    reason: str,
    day: object,
    values: Mapping[str, Any],
) -> Answer:
    """Agree to what is shown. Refused where the price has moved since."""
    _subscription_first(ctx.db, ctx.tenant_id, record_id)
    return _agree(ctx, record_id, values, outside="")


def confirm_outside(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: object,
    reason: str,
    day: object,
    values: Mapping[str, Any],
) -> Answer:
    """Staff agree beyond a limit of the portal, and say why. Where the customer
    sent it, this only allows it: the owner agrees today's price."""
    if ctx.audience != STAFF or not reason.strip():
        raise ActionRefused(NEEDS_REASON)
    row = _subscription_first(ctx.db, ctx.tenant_id, record_id)
    if row is not None and (row.price_said or "").startswith(TEAM_DECIDES):
        return _allow(ctx, row, reason.strip())
    return _agree(ctx, record_id, values, outside=reason.strip())


def _allow(ctx: ListContext, row: ServiceChangeRequest, reason: str) -> Answer:
    plans = ports.plans_side()
    if row.status != ServiceChangeStatus.PENDING or row.service_id is None:
        raise ActionRefused(NO_CHANGE)
    if row.change_type == ServiceChangeType.PLAN_CHANGE and (
        plans is None or not plans.can_change()
    ):
        raise ActionRefused(NOT_YET)
    quote = _quote(
        ctx.db,
        ctx.tenant_id,
        row.service_id,
        row.requested_offer_reference,
        ctx.now,
        row.new_site,
    )
    row.rationale = reason
    row.price_said = _said(quote.said, "", False)
    row.effective_from = quote.starts_at
    ctx.db.flush()
    ports.tell(ctx.db, row, "allowed")
    return Answer("done", row.id, ctx.actor_id, ctx.now, row.status.value)


def _to_staff(ctx: ListContext, row: ServiceChangeRequest, why: str) -> Answer:
    """Nothing is agreed: the open request becomes one for staff to decide."""
    assert row.service_id is not None
    quote = _quote(
        ctx.db,
        ctx.tenant_id,
        row.service_id,
        row.requested_offer_reference,
        ctx.now,
        row.new_site,
    )
    row.price_said = _said(quote.said, why, True)
    row.effective_from = quote.starts_at
    ctx.db.flush()
    ports.tell(ctx.db, row, "decide")
    return Answer("done", row.id, ctx.actor_id, ctx.now, row.status.value)


def _keep_address(ctx: ListContext, row: ServiceChangeRequest) -> None:
    """A typed address becomes one of the customer's, unchecked, when the move
    to it is agreed."""
    if row.target_address_id is not None or not row.proposed_address:
        return
    keeper = ports.address_keeper()
    if keeper is None or row.proposed_area_id is None or row.customer_id is None:
        raise ActionRefused(NO_CHANGE)
    row.target_address_id, row.target_location_reference = keeper(
        ctx.db,
        ctx.tenant_id,
        row.customer_id,
        area_id=UUID(row.proposed_area_id),
        street=row.proposed_address,
        actor=UUID(ctx.actor_id),
    )


def _agree(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any], *, outside: str
) -> Answer:
    row = ctx.db.get(ServiceChangeRequest, record_id, with_for_update=True)
    if (
        row is None
        or row.status != ServiceChangeStatus.PENDING
        or row.service_id is None
    ):
        raise ActionRefused(NO_CHANGE)
    if row.price_said == AWAITS.default:
        raise ActionRefused(AWAITS)
    plans = ports.plans_side()
    if row.change_type == ServiceChangeType.PLAN_CHANGE and (
        plans is None or not plans.can_change()
    ):
        raise ActionRefused(NOT_YET)
    services = ports.services_side()
    if (
        row.target_address_id is not None
        and services is not None
        and services.is_at(
            ctx.db, ctx.tenant_id, row.service_id, str(row.target_address_id)
        )
    ):
        raise ActionRefused(ALREADY_THERE)
    fee = None
    if row.change_type == ServiceChangeType.RELOCATION:
        fee = _fee(ctx.db, ctx.tenant_id)
        # Held before the price is worked out, until the save: a handover of the
        # service waits for this, or has been said and is seen here (D-1295).
        # Charged elsewhere: the fee is theirs, as the price on the page says.
        if (
            fee is not None
            and services is not None
            and services.charged_elsewhere(
                ctx.db, ctx.tenant_id, row.service_id, hold=True
            )
        ):
            fee = None
    allowed = _allowed(row)
    beyond = "" if allowed else _limit_of(ctx.db, row, ctx.audience != STAFF)
    if beyond and not outside:
        if ctx.audience == STAFF or not _goes_to_staff(ctx.db, row):
            raise ActionRefused(NEEDS_REASON)
        return _to_staff(ctx, row, beyond)
    quote = _quote(
        ctx.db,
        ctx.tenant_id,
        row.service_id,
        row.requested_offer_reference,
        ctx.now,
        row.new_site,
    )
    asked = (row.price_said or "").startswith(TEAM_DECIDES)
    price = _said(quote.said, beyond, asked)
    # nothing is agreed at a price that was not on the page
    if price != row.price_said or values.get("agreed") != row.price_said:
        raise ActionRefused(PRICE_MOVED)
    if row.change_type == ServiceChangeType.RELOCATION:
        _keep_address(ctx, row)
    row.status = ServiceChangeStatus.APPROVED
    side = ports.services_side()
    if row.requested_offer_reference is None and side is not None:
        row.old_device_ref, row.old_vlan = side.connection(
            ctx.db, ctx.tenant_id, row.service_id
        )
    row.decided_at = ctx.now
    row.decided_by = ctx.actor_id[:160]
    row.rationale = outside or (row.rationale if allowed else None)
    if row.change_type == ServiceChangeType.RELOCATION:
        row.move_fee = None if fee is None else fee.amount
        row.move_fee_currency = None if fee is None else fee.currency
        row.move_fee_tax = None if fee is None else fee.tax_category
        row.move_fee_includes_tax = None if fee is None else fee.includes_tax
    row.effective_from = quote.starts_at
    if keep_hold(ctx.db, row):
        raise ActionRefused(NO_ADDRESS)
    ctx.db.flush()
    if row.status == ServiceChangeStatus.APPROVED:
        ports.tell(ctx.db, row, "agreed")
        if row.requested_offer_reference is None and ports.visit_maker():
            ports.tell(ctx.db, row, "visit_needed")
    return Answer("done", record_id, ctx.actor_id, ctx.now, row.status.value)


def carry(
    db: Session, row: ServiceChangeRequest, *, actor_ref: str, now: datetime
) -> None:
    """One agreed request whose day has come."""
    services, plans = ports.services_side(), ports.plans_side()
    service_id = row.service_id
    if services is None or service_id is None or row.decided_at is None:
        return
    owner = services.owner_of(db, row.tenant_id, service_id)
    moving = row.requested_offer_reference is None
    cause = said = ""
    if row.customer_id is not None and owner not in (None, row.customer_id):
        # taken over since it was asked: what one customer asked is not done
        # to the next one's service, and they are not charged for it
        cause, said = "holder_changed", "The service is another customer's now"
    elif not moving and plans is not None and plans.lapsed(db, row.tenant_id, row.id):
        cause, said = "payment_lapsed", "The difference was not paid in time"
    if cause:
        with _moved_by(db, "cancel", cause):
            row.status = ServiceChangeStatus.CANCELLED
            row.stands = said
            row.settled_at = now
        if cause == "holder_changed":
            services.free(db, row.tenant_id, row.id)
        else:
            ports.tell(db, row, "refused")
        return
    problem = services.held_because(db, row.tenant_id, service_id)
    # asked before anything is moved: nothing is given away, and it says why
    if not problem and row.move_fee and not can_ask():
        problem = "Waiting: the agreed fee can't be charged here"
    if not problem and row.move_fee:
        payer = payer_of(db, row.tenant_id, service_id)
        if payer is None:
            problem = "Waiting: nobody to charge the fee for moving to"
        elif payer.currency != row.move_fee_currency:
            # there may have been nobody to ask when the price was said
            problem = f"Waiting: {OTHER_CURRENCY.default}"
    if not problem and moving and row.visit_done_at is None:
        problem = "Waiting: the visit for this move has to be done"
    if not problem and moving:
        problem = services.move(
            db,
            row.tenant_id,
            service_id,
            address=str(row.target_address_id or ""),
            new_site=row.new_site,
            confirmed_at=row.decided_at,
            was_device=row.old_device_ref,
            was_vlan=row.old_vlan,
            old_device=row.old_device,
            holder=row.id,
            actor_ref=actor_ref,
            now=now,
        )
    elif not problem and row.change_type == ServiceChangeType.ADD_ON:
        side = ports.add_ons_side(db, row.tenant_id)
        problem = (
            "Waiting: add-ons can't be added here now"
            if side is None
            else side.add(
                db,
                row.tenant_id,
                row.id,
                services.subscription_of(db, row.tenant_id, service_id),
                _add_on_of(row.requested_offer_reference),
                agreed=row.price_said or "",
                actor_ref=actor_ref,
                now=now,
            )
        )
    elif not problem:
        problem = (
            "Waiting: the plan can't be changed here yet"
            if plans is None
            else plans.change(
                db,
                row.tenant_id,
                row.id,
                subscription_id=services.subscription_of(db, row.tenant_id, service_id),
                plan_code=row.requested_offer_reference,
                confirmed_at=row.decided_at,
                actor_ref=actor_ref,
                now=now,
                reason=row.rationale or "",
            )
        )
    row.stands = problem[:255] or None
    if not problem:
        with _moved_by(db, "apply", "day_came"):
            row.status = ServiceChangeStatus.APPLIED
            row.settled_at = now
        ask_fee(db, row, actor_ref=actor_ref, now=now)
    if not problem:  # the service is called by its new plan from here on
        row.label = services.label_of(db, row.tenant_id, service_id)
    db.flush()
    if not problem:
        ports.tell(db, row, "done")


__all__ = [
    "NEEDS_REASON",
    "NOT_YET",
    "NO_CHANGE",
    "ONE_OPEN",
    "WITHOUT_TAX",
    "ask",
    "carry",
    "confirm",
    "confirm_outside",
    "confirmable",
    "confirmable_outside",
    "hold_first",
    "reprice",
]


def _agreed_move(ctx: ListContext, record_id: UUID) -> ServiceChangeRequest:
    row = ctx.db.get(ServiceChangeRequest, record_id, with_for_update=True)
    if (
        row is None
        or row.status != ServiceChangeStatus.APPROVED
        or row.requested_offer_reference is not None
    ):
        raise ActionRefused(NO_CHANGE)
    return row


def refuse(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: object,
    reason: str,
    day: object,
    values: Mapping[str, Any],
) -> Answer:
    row = ctx.db.get(ServiceChangeRequest, record_id, with_for_update=True)
    if row is None or row.status != ServiceChangeStatus.PENDING:
        raise ActionRefused(NO_CHANGE)
    if not reason.strip():
        raise ActionRefused(NEEDS_REASON)
    row.status = ServiceChangeStatus.REJECTED
    row.rationale = reason.strip()
    row.settled_at = ctx.now
    ctx.db.flush()
    ports.tell(ctx.db, row, "refused")
    return Answer("done", record_id, ctx.actor_id, ctx.now, row.status.value)


def make_move_visit(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: object,
    reason: str,
    day: object,
    values: Mapping[str, Any],
) -> Answer:
    row = _agreed_move(ctx, record_id)
    maker = ports.visit_maker()
    if maker is None or maker(ctx.db, row, ctx.now):
        raise ActionRefused(VISIT_OPEN)
    return Answer("done", record_id, ctx.actor_id, ctx.now, row.status.value)


def installed_on(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: object,
    reason: str,
    day: object,
    values: Mapping[str, Any],
) -> Answer:
    """Where there are no visits, staff say the day it was installed."""
    row = _agreed_move(ctx, record_id)
    said = str(values.get("installed_day") or "")
    try:
        on = date.fromisoformat(said)
    except ValueError:
        raise ActionRefused(NEEDS_DAY) from None
    if ports.visit_maker() is not None or on > company_day(
        ctx.db, ctx.tenant_id, ctx.now
    ):
        raise ActionRefused(NEEDS_DAY)
    row.visit_done_at = datetime.combine(
        on, time(), tzinfo=company_zone(ctx.db, ctx.tenant_id)
    )
    ctx.db.flush()
    return Answer("done", record_id, ctx.actor_id, ctx.now, row.status.value)


def visit_offered(
    ctx: ListContext, record_id: UUID, plain: Callable[[], str | None]
) -> str | None:
    row = ctx.db.get(ServiceChangeRequest, record_id)
    moving = row is not None and row.requested_offer_reference is None
    return plain() if moving and ports.visit_maker() else NO_CHANGE.default


def day_offered(
    ctx: ListContext, record_id: UUID, plain: Callable[[], str | None]
) -> str | None:
    row = ctx.db.get(ServiceChangeRequest, record_id)
    moving = row is not None and row.requested_offer_reference is None
    return plain() if moving and ports.visit_maker() is None else NO_CHANGE.default


def request_move(
    ctx: ListContext, service_id: UUID, customer_id: UUID, address: str, site: str
) -> UUID:
    """Staff's "Move" on a service: the same request as any other move."""
    record_id = uuid4()
    return ask(
        ctx,
        record_id,
        {
            "customer_id": customer_id,
            "service_id": service_id,
            "new_address": address,
            "served_site": site,
        },
    )


def cancel(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: object,
    reason: str,
    day: object,
    values: Mapping[str, Any],
) -> Answer:
    """Withdrawn: nothing is charged and a held address is free. Not once the
    visit of the move is done."""
    row = ctx.db.get(ServiceChangeRequest, record_id, with_for_update=True)
    if row is None or row.status not in _OPEN:
        raise ActionRefused(NO_CHANGE)
    if row.visit_done_at is not None:
        raise ActionRefused(ALREADY_INSTALLED)
    row.status = ServiceChangeStatus.CANCELLED
    row.settled_at = ctx.now
    keep_hold(ctx.db, row, ctx.now)
    ctx.db.flush()
    return Answer("done", record_id, ctx.actor_id, ctx.now, row.status.value)


def cancellable(
    ctx: ListContext, record_id: UUID, plain: Callable[[], str | None]
) -> str | None:
    row = ctx.db.get(ServiceChangeRequest, record_id)
    if row is not None and row.visit_done_at is not None:
        return ALREADY_INSTALLED.default
    return plain()
