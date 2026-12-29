"""A customer's internet service as a sale makes it: the plan is of a family
that needs a service of its kind, so ordering the service drafts its login by
itself. Where the walks about use, addresses and the fibre behind a customer
start. Written new, not run.
"""

from __future__ import annotations

from uuid import UUID

from dotmac_kernel.lists import ListContext
from dotmac_network_access.models import AccessLogin
from sqlalchemy import select

from tests.scenarios.books import open_books
from tests.scenarios.invoiced import company_and_area
from tests.scenarios.journey import Held, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import FRONT, OFFICE, SETUP
from tests.scenarios.selling import (
    PRICE,
    _account,
    _activate,
    _customer_at,
    _subscribe,
    _tax_code,
    _terms,
)
from tests.scenarios.service_of import make_service


def _internet_plan(ctx: ListContext, held: Held, key: str, **ticked: str) -> None:
    make(
        ctx,
        held,
        f"{key}:family",
        "family",
        "plan_family",
        given={
            "code": f"net-{held.run[:8]}",
            "name": f"Made-up internet {held.run[:8]}",
            "service_kind": "internet",
        },
    )
    make(
        ctx,
        held,
        key,
        "plan",
        "plan",
        given={
            "name": f"Made-up plan {held.run[:8]}",
            "code": f"plan-{held.run[:8]}",
            "family_id": held.ids["family"],
            "price_is": "catalog_price",
            "amount": PRICE,
            "currency": "NGN",
            "down_kbps": "20000",
            "up_kbps": "10000",
            "on_sale_from": ctx.now.date().isoformat(),
        }
        | ticked,
    )


def internet_service(cast: Cast, held: Held, key: str) -> UUID:
    """The service's id, its subscription running; ``held`` keeps the plan."""
    steps = (
        ("books", SETUP, open_books),
        ("terms", SETUP, _terms),
        ("plan", SETUP | {"subscriptions.plan_family.write"}, _internet_plan),
        ("tax", SETUP, _tax_code),
        ("customer", FRONT, _customer_at),
        ("account", OFFICE, _account),
    )
    for name, rights, step in steps:
        if name == "customer":
            company_and_area(cast, held, f"{key}:company")
        with cast.staff(f"walk {name}", rights) as ctx:
            step(ctx, held, f"{key}:{name}")
    return another_service(cast, held, key)


def another_service(cast: Cast, held: Held, key: str) -> UUID:
    """One more subscription of the same customer and plan, and its service."""
    for name in ("subscription", "service"):
        held.ids.pop(name, None)
        held.sent.pop(name, None)
    for name, step in (("subscribe", _subscribe), ("activate", _activate)):
        with cast.staff(f"walk {name}", OFFICE) as ctx:
            step(ctx, held, f"{key}:{name}")
    return make_service(cast, held, key)


def login_of(ctx: ListContext, service: object) -> AccessLogin:
    return ctx.db.scalars(
        select(AccessLogin).where(
            AccessLogin.tenant_id == ctx.tenant_id,
            AccessLogin.service_ref == str(service),
        )
    ).one()
