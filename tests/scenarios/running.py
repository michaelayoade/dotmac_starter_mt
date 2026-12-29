"""A prepaid customer who has paid for a plan and has its service record: where
the walks about a change to a running service start."""

from __future__ import annotations

from uuid import UUID

from tests.scenarios.books import open_books
from tests.scenarios.charging_pressed import charged_by_run
from tests.scenarios.invoiced import company_and_area
from tests.scenarios.journey import Held
from tests.scenarios.people import Cast
from tests.scenarios.roles import CHARGE, FINANCE, FRONT, OFFICE, SETUP, of
from tests.scenarios.selling import (
    _account,
    _activate,
    _charge,
    _customer_at,
    _pay,
    _plan,
    _subscribe,
    _tax_code,
    _terms,
)
from tests.scenarios.service_of import make_service


def paying_customer(cast: Cast, held: Held, key: str, *, by_run: bool = False) -> UUID:
    """The service's id; ``held`` keeps the customer, account and subscription.
    ``by_run``: charged by the run with charging switched on, as live; the walk
    asks for ``reaches_nobody``."""
    for name, rights, step in (
        ("books", SETUP, open_books),
        ("terms", SETUP, _terms),
        ("plan", SETUP, _plan),
        ("tax", SETUP, _tax_code),
        ("customer", FRONT, _customer_at),
        ("account", OFFICE, _account),
        ("subscribe", OFFICE, _subscribe),
        ("pay", FINANCE, _pay),
        ("activate", OFFICE, _activate),
        *(() if by_run else (("charge", of(CHARGE), _charge),)),
    ):
        if name == "customer":
            company_and_area(cast, held, f"{key}:company")
        with cast.staff(f"walk {name}", rights) as ctx:
            step(ctx, held, f"{key}:{name}")
    if by_run:
        charged_by_run(cast, held, key)
    return make_service(cast, held, key)
