"""Pay is set up: components, a structure and who is on it, a tax by bands, the
person's tax number, and a first run that works the tax out from them.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_kernel.doctype_resource import write_secret
from dotmac_kernel.testing.kind_conformance import World
from dotmac_payroll.models import PayrollCalculation
from dotmac_people import payroll_facts
from sqlalchemy import select

from tests.scenarios.books import open_books
from tests.scenarios.journey import Held, kind, make
from tests.scenarios.pay_forms import (
    SETUP_PAY,
    agree,
    assign,
    component,
    structure,
)
from tests.scenarios.people import Cast, reached_at
from tests.scenarios.roles import HR, PAY_MAKER, SETUP
from tests.scenarios.test_new_employee import _ACCOUNTS, _account, _last_day


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E56")
def test_pay_is_set_up_and_a_run_uses_it(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    first = datetime.now(UTC).date().replace(day=1)
    person = cast.person("newcomer")
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
    with cast.staff("setup", SETUP) as ctx:
        for name, (code, group) in _ACCOUNTS.items():
            held.ids[name] = str(_account(ctx, held, name, code, group))
        held.ids["tax_owed"] = str(_account(ctx, held, "tax_owed", "2310", "owed"))

    # the person, with their tax number
    with cast.staff("hr", HR) as ctx:
        make(
            ctx,
            held,
            f"{key}:employee",
            "employee",
            "employee",
            given={
                "contact": reached_at(ctx, person),
                "use_them": "on",
                "joined_on": first.isoformat(),
            },
        )
    with cast.staff("hr", HR) as ctx:
        item = kind("employee")
        write_secret(
            ctx,
            item,
            held.ids["employee"],
            "tax_secret_sealed",
            "TIN-0000001",
            item.kind.declared.spec.version.read(ctx, held.ids["employee"]),
        )
        said = payroll_facts.person_numbers(
            ctx.db, ctx.tenant_id, str(person), frozenset({"tax_number"})
        )
        assert said["tax_number"] == "TIN-0000001"

    # what is paid and taken, and the tax by bands
    component(cast, held, key, "BASIC", "earning", expense=_ACCOUNTS["salaries"][0])
    component(cast, held, key, "PAYE", "deduction", owed="2310", owed_to="tax-office")
    with cast.staff("payroll", SETUP_PAY) as ctx:
        make(
            ctx,
            held,
            f"{key}:rate",
            "rate",
            "pay_rate",
            given={
                "code": "PAYE",
                "from_day": first.isoformat(),
                "method": "bands",
                "percent": "",
                "base_codes": "",
                "less_codes": "",
                "periods_a_year": "1",
                "takes_reliefs": "false",
                "is_tax": "true",
            },
        )
    # nothing up to 40000, a tenth above
    for n, (up_to, percent) in enumerate((("40000", "0"), ("", "10")), 1):
        with cast.staff("payroll", SETUP_PAY) as ctx:
            make(
                ctx,
                held,
                f"{key}:band:{n}",
                f"band{n}",
                "pay_rate_band",
                given={
                    "rate_code": "PAYE",
                    "from_day": first.isoformat(),
                    "up_to": up_to,
                    "percent": percent,
                },
            )
    with cast.staff("payroll", SETUP_PAY) as ctx:
        make(
            ctx,
            held,
            f"{key}:source",
            "source",
            "component_source",
            given={"component_code": "PAYE", "source": "rate", "rate_code": "PAYE"},
        )

    # the structure, the person on it and their agreed pay
    structure(
        cast,
        held,
        key,
        first,
        _ACCOUNTS["salaries_owed"][0],
        "BASIC",
        ("PAYE", False),
    )
    assign(cast, held, key, person, first)
    agree(cast, held, key, person, "BASIC", "100000.00", first)

    with cast.staff("pay officer", PAY_MAKER) as ctx:
        make(
            ctx,
            held,
            f"{key}:run",
            "run",
            "payroll_run",
            given={
                "run_name": f"Salaries {held.run[:8]}",
                "first_day_paid": first.isoformat(),
                "last_day_paid": _last_day(first).isoformat(),
                "pay_currency": "NGN",
            },
        )
    with cast.staff("pay officer", PAY_MAKER) as ctx:
        (line,) = ctx.db.scalars(
            select(PayrollCalculation).where(
                PayrollCalculation.run_id == UUID(held.ids["run"])
            )
        ).all()
        # by hand: 60000.00 of 100000.00 is above the band, a tenth is 6000.00
        assert line.net_amount == Decimal("94000.00"), line.net_amount
