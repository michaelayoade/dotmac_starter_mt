"""D-2509: books without the Tax module take a daily total with VAT. It is kept, the
account is named on the account's page from the code the total carries, and "Book
again" books it. The composed application with Tax switched off before the books are
set up; the sender is a stand-in, as in the daily total walk. Written new, not run.

By hand: a sale of 1,000.00 with VAT of 7.5%, 75.00: 1,075.00 owed by customers.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from dotmac_accounting.models import RefusedBooking
from dotmac_accounting.totals_flow import TotalArgs, book_total, queue_total
from dotmac_kernel.audit_record import job_run
from dotmac_kernel.lists import ActionRefused, FieldErrors
from dotmac_kernel.testing.commands import tenant_session
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import select

from tests.scenarios.books import open_account, open_books
from tests.scenarios.journey import Held, act, carry_out
from tests.scenarios.people import Cast, balance
from tests.scenarios.providers import switched_off
from tests.scenarios.roles import JOURNAL_POSTER, SETUP

_READER = frozenset({"accounting.account.read"})
_VAT = "role|billing|output_tax_settled|tax_code_id"


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    with switched_off("tax"):
        yield made
    made.close()


@pytest.mark.journey("E11")
def test_the_vat_of_a_total_is_booked_without_tax(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
        open_account(ctx, held, "vat_due", "owed")
    day = datetime.now(UTC).date().isoformat()
    document = str(uuid4())
    keys = [["tax_code_id", "VAT"], ["document_issued_on", day]]
    content: dict[str, object] = {
        "number": 1,
        "owner": "billing",
        "document": ["daily_total", document],
        "members": ["one"],
        "day": day,
        "currency": "NGN",
        "lines": [
            ["role:receivable", "1075.00", "0", [], []],
            ["role:revenue", "0", "1000.00", [], [["revenue_class", "services"]]],
            ["role:output_tax_unsettled", "0", "75.00", [], keys],
        ],
    }

    def use(code: str, press: str) -> None:
        with cast.staff("setup", SETUP) as ctx:
            act(
                ctx,
                held,
                f"{key}:{press}",
                "own:vat_due",
                "account",
                "use_for",
                values={"use": f"{_VAT}{code}", "value": "", "why": ""},
            )

    def books(receivable: str, revenue: str, vat: str) -> list[UUID]:
        """The three balances, and the lines that are not booked."""
        with cast.staff("accounts", _READER) as ctx:
            found = [
                balance(ctx, held.ids[name])
                for name in ("account:receivable", "account:revenue", "own:vat_due")
            ]
            assert found == [Decimal(receivable), Decimal(revenue), Decimal(vat)]
            return list(
                ctx.db.scalars(
                    select(RefusedBooking.id).where(
                        RefusedBooking.tenant_id == ctx.tenant_id,
                        RefusedBooking.settled_at.is_(None),
                    )
                )
            )

    with pytest.raises((ActionRefused, FieldErrors)):
        use("|VAT", "too early")  # nothing has come yet
    record = SimpleNamespace(
        tenant_id=cast.organisation,
        installation_id=uuid4(),
        payload={"id": document, "record": content},
    )
    with cast.staff("integrator", frozenset()) as ctx:
        queue_total(ctx.db, record)
    with (
        job_run("accounting:book_daily_total"),
        tenant_session(cast.engine, cast.organisation) as db,
    ):
        book_total(
            db,
            TotalArgs(content=content),
            SimpleNamespace(tenant_id=cast.organisation),
        )
    (line,) = books("0", "0", "0")

    for code, press in (("|OTHER", "another"), ("", "typed")):
        with pytest.raises((ActionRefused, FieldErrors)):
            use(code, press)
    use("|VAT", "right")
    assert books("0", "0", "0") == [line]
    with cast.staff("poster", JOURNAL_POSTER) as ctx:
        carry_out(ctx, RefusedBooking, "book_again", line, key=f"{key}:again")
    assert books("1075.00", "-1000.00", "-75.00") == []
