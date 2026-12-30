"""A loan to a member of staff: they ask for it, it is agreed and paid out, and
the next month's salary run takes the first instalment; they read what is left
and payroll reads it in the reports.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.doctype_resource import create_own
from dotmac_kernel.report_declarations import ReportShape, Total
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.signed_in import STAFF
from dotmac_kernel.testing.kind_conformance import World
from dotmac_payroll import settings as payroll_settings
from dotmac_reporting.access import Viewer
from dotmac_reporting.figures import run_report

from tests.scenarios.books import (
    ACCOUNTANT,
    HEAD,
    open_account,
    open_books_hired,
    open_year,
    use_for,
)
from tests.scenarios.hired_staff import (
    ADMINISTRATOR,
    HR_MANAGER,
    employed,
    own_address,
)
from tests.scenarios.journey import Held, act, carry_out, kind, make
from tests.scenarios.pay_forms import (
    OFFICER,
    agree,
    assign,
    component,
    structure,
)
from tests.scenarios.people import Cast, balance, sees
from tests.scenarios.test_new_employee import _ACCOUNTS, _last_day

__all__ = ["own_address"]


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E59")
def test_a_loan_is_asked_paid_out_and_taken_from_pay(
    cast: Cast, own_address: None
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    first = datetime.now(UTC).date().replace(day=1)
    #: the month the first instalment is taken
    following = (first + timedelta(days=32)).replace(day=1)
    borrower = employed(
        cast,
        held,
        key,
        "borrower",
        who="second borrower",
        joined_on=first.isoformat(),
    )
    open_books_hired(cast, held, f"{key}:books")
    with cast.acting(*HEAD) as ctx:
        # the instalment's run is of next month
        open_year(ctx, held, following.year, f"{key}:next")
    with cast.acting(*ACCOUNTANT) as ctx:
        for name, (code, group) in _ACCOUNTS.items():
            open_account(ctx, held, name, group, code)
        open_account(ctx, held, "loan_owed", "owed", "2320")
        owed = open_account(ctx, held, "staff_loans", "asset")
        cash = open_account(ctx, held, "loan_cash", "asset")
    with cast.acting(*HEAD) as ctx:
        for role, account in (
            ("staff_loans", "staff_loans"),
            ("loan_paid_from", "loan_cash"),
            ("loan_repaid_into", "loan_cash"),
        ):
            use_for(
                ctx,
                held,
                f"{key}:use:{role}",
                f"own:{account}",
                role,
                "",
                of="payroll",
            )
    with cast.acting(*ADMINISTRATOR) as ctx:
        for spec, value in (
            (payroll_settings.OWN_LOAN_MOST, "5000"),
            (payroll_settings.SECOND_PERSON, "false"),
        ):
            upsert_by_key(
                ctx.db,
                payroll_settings.DOMAIN,
                spec.key,
                value,
                tenant_id=ctx.tenant_id,
            )

    # pay that takes loan instalments
    component(cast, held, key, "BASIC", "earning", expense=_ACCOUNTS["salaries"][0])
    component(cast, held, key, "LOAN", "deduction", owed="2320", owed_to="employer")
    with cast.acting(*OFFICER) as ctx:
        make(
            ctx,
            held,
            f"{key}:source",
            "source",
            "component_source",
            given={"component_code": "LOAN", "source": "loans", "rate_code": ""},
        )
    structure(
        cast,
        held,
        key,
        first,
        _ACCOUNTS["salaries_owed"][0],
        "BASIC",
        ("LOAN", True),
    )
    assign(cast, held, key, borrower, first)
    agree(cast, held, key, borrower, "BASIC", "100000.00", first)

    # the person asks
    with cast.outside("own", borrower) as ctx:
        held.ids["loan"] = str(
            create_own(
                ctx,
                kind("staff_loan"),
                {"purpose": "A made-up need", "principal": "1000", "months": "2"},
                f"{key}:ask",
            )
        )

    def step(who: tuple[str, str], name: str, suffix: str, **values: str) -> None:
        with cast.acting(*who) as ctx:
            act(
                ctx,
                held,
                f"{key}:{suffix}",
                "loan",
                "staff_loan",
                name,
                values=values,
            )

    step(HR_MANAGER, "approve", "approve")
    with cast.acting(*HEAD) as ctx:
        day = ctx.now.date().isoformat()
    step(HEAD, "pay_out", "out", paid_on=day, reference="walk-out")
    with cast.acting(*HEAD) as ctx:
        # by hand: 1000.00 owed by the person, paid from the cash account
        assert balance(ctx, owed) == Decimal("1000.00")
        assert balance(ctx, cash) == Decimal("-1000.00")

    # next month's run takes half
    with cast.acting(*OFFICER) as ctx:
        make(
            ctx,
            held,
            f"{key}:run",
            "run",
            "payroll_run",
            given={
                "run_name": f"Salaries {held.run[:8]}",
                "first_day_paid": following.isoformat(),
                "last_day_paid": _last_day(following).isoformat(),
                "pay_currency": "NGN",
            },
        )
    for name, who in (("approve", HR_MANAGER), ("post", OFFICER)):
        with cast.acting(*who) as ctx:
            carry_out(
                ctx,
                kind("payroll_run").model,
                name,
                UUID(held.ids["run"]),
                key=f"{key}:{name}",
            )
    with cast.acting(*HEAD) as ctx:
        assert balance(ctx, owed) == Decimal("500.00"), "no instalment was taken"
    with cast.outside("own", borrower) as ctx:
        sees(ctx, "staff_loan", held.ids["loan"])

    # and the reports show what was taken from pay
    with cast.acting("payroll reader", "payroll") as ctx:
        viewer = Viewer(UUID(ctx.actor_id), ctx.can, STAFF)
        figures = run_report(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            viewer=viewer,
            shape=ReportShape(
                "payroll.deduction_lines",
                group_by=("component_name",),
                totals=(Total("amount"),),
            ),
            now=datetime.now(UTC),
            period=(following, _last_day(following)),
        )
        taken = {row[0]: Decimal(row[-1]) for row in figures.rows}
        assert taken["LOAN"] == Decimal("500.00"), figures.rows
