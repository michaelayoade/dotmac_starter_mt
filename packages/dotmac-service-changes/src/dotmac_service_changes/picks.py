"""What a customer picks when asking for a change: their own service, their own
address with its coverage, a plan open to the service with its price. Nothing
is typed, and each is offered again when the request is saved."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from dotmac_kernel.datasets import accounts_of
from dotmac_kernel.lists import ListContext
from dotmac_kernel.places import Level, Place
from dotmac_kernel.settings_resolver import resolve_value
from dotmac_kernel.suggestions import Suggestion
from dotmac_kernel.web_surfaces import CUSTOMER
from sqlalchemy import select
from sqlalchemy.orm import Session, aliased

from dotmac_service_changes import ports
from dotmac_service_changes.prices import price_words
from dotmac_service_changes.settings import (
    ASK_BEYOND,
    AT_ONCE,
    MONEY_ASKS_STAFF,
    STARTS,
)

#: The need under which the customer sends a request (``shown_to(acting=)``).
_NEED = "requests"
#: Said on a change a customer asks for that staff must decide.
TEAM_DECIDES = "Our team decides this one."


def _accounts(ctx: ListContext) -> Any:
    if ctx.audience != CUSTOMER:
        return None
    return accounts_of(ctx.audience, UUID(ctx.actor_id), _NEED)


def _services(ctx: ListContext) -> list[tuple[UUID, str]]:
    side, accounts = ports.services_side(), _accounts(ctx)
    if side is None or accounts is None:
        return []
    return side.own_services(ctx.db, ctx.tenant_id, accounts)


def own_services(ctx: ListContext) -> tuple[tuple[str, str], ...]:
    return tuple((str(key), label) for key, label in _services(ctx))


def own_areas(ctx: ListContext) -> tuple[tuple[str, str], ...]:
    """The areas an address can be in, from the list of places."""
    if _accounts(ctx) is None:
        return ()
    return areas(ctx.db, ctx.tenant_id)


def areas(db: Any, tenant_id: UUID) -> tuple[tuple[str, str], ...]:
    parent = aliased(Place)
    rows = db.execute(
        select(Place.id, Place.name, parent.name)
        .outerjoin(
            parent, (parent.tenant_id == Place.tenant_id) & (parent.id == Place.parent)
        )
        .where(
            Place.tenant_id == tenant_id,
            Place.active.is_(True),
            Place.level.in_((Level.LOCAL_GOVERNMENT, Level.AREA)),
        )
        .order_by(Place.name, parent.name)
    )
    return tuple(
        (str(key), f"{name}, {above}" if above else name) for key, name, above in rows
    )


def area_choices(ctx: ListContext, record_id: UUID) -> list[Suggestion]:
    return [Suggestion(key, words) for key, words in areas(ctx.db, ctx.tenant_id)]


def own_places(ctx: ListContext) -> tuple[tuple[str, str], ...]:
    side, accounts = ports.services_side(), _accounts(ctx)
    if side is None or accounts is None:
        return ()
    return tuple(side.own_places(ctx.db, ctx.tenant_id, accounts))


def money_asks(db: Session, tenant_id: UUID) -> str:
    spec = MONEY_ASKS_STAFF
    said = resolve_value(db, spec.domain, spec.key, tenant_id=tenant_id)
    # unreadable: any invoice still to pay, the careful answer
    return said if said in ("overdue", "never") else "any"


def asks_beyond(db: Any, tenant_id: UUID) -> bool:
    """Whether a customer may send what goes beyond a limit, for staff to decide."""
    spec = ASK_BEYOND
    said = resolve_value(db, spec.domain, spec.key, tenant_id=tenant_id)
    return said is True


def own_plans(ctx: ListContext) -> tuple[tuple[str, str], ...]:
    """``("<service> <plan code>", words)``: the price is the plan side's, said
    before anything is asked."""
    services, plans = ports.services_side(), ports.plans_side()
    if services is None:
        return ()
    add_ons = ports.add_ons_side(ctx.db, ctx.tenant_id)
    if plans is not None and not plans.can_change():
        plans = None
    said = resolve_value(ctx.db, STARTS.domain, STARTS.key, tenant_id=ctx.tenant_id)
    at_once = str(said or "").strip() == AT_ONCE
    beyond = asks_beyond(ctx.db, ctx.tenant_id)
    held = _services(ctx)
    found = []
    for service_id, label in held:
        subscription = services.subscription_of(ctx.db, ctx.tenant_id, service_id)
        if subscription is None:
            continue
        of = f"{label}: " if len(held) > 1 else ""
        if add_ons is not None:
            for code, _ in add_ons.offered(
                ctx.db, ctx.tenant_id, subscription, ctx.now
            ):
                price = add_ons.quote(
                    ctx.db, ctx.tenant_id, subscription, code, ctx.now
                )
                if price is not None:
                    found.append((f"{service_id} +{code}", f"{of}Add {price}"))
        if plans is None:
            continue
        person = plans.person(
            ctx.db, ctx.tenant_id, subscription, money_asks(ctx.db, ctx.tenant_id)
        )
        for code, name in plans.offered(ctx.db, ctx.tenant_id, subscription):
            limited = plans.limit(ctx.db, ctx.tenant_id, subscription, code)
            if limited and not beyond:
                continue
            quote = plans.quote(
                ctx.db,
                ctx.tenant_id,
                subscription,
                plan_code=code,
                now=ctx.now,
                at_once=at_once,
                words=price_words,
            )
            if quote is None:
                continue
            staff = f" {TEAM_DECIDES}" if limited or person else ""
            words = f"{of}{name}. {quote[0]}{staff}"
            found.append((f"{service_id} {code}", words))
    return tuple(found)


__all__ = [
    "TEAM_DECIDES",
    "areas",
    "asks_beyond",
    "own_areas",
    "own_places",
    "own_plans",
    "own_services",
]
