"""A customer says from their portal that they paid by bank transfer and sends
their proof; staff match it to the bank line, and refuse one that no line
holds. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_banking.models import BankStatementLine
from dotmac_billing.models import BillingAccount
from dotmac_customers.models import CustomerAccount
from dotmac_files.own import staff_links
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import select

from tests.scenarios.bank_offered import line_arrives, offer_the_bank
from tests.scenarios.invoiced import TOTAL, invoiced
from tests.scenarios.journey import Held, act, kind
from tests.scenarios.people import Cast, balance
from tests.scenarios.portal_person import press_with_file
from tests.scenarios.queued import money_settles
from tests.scenarios.roles import FINANCE, SLIP_DESK, of
from tests.scenarios.test_transfer_proof import invoice_of

PROOF = b"%PDF-1.4\\n% a made-up transfer slip\\nstartxref\\n0\\n%%EOF\\n"


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J36")
def test_a_customer_sends_proof_of_a_transfer(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    invoiced(cast, held, key, "postpaid")
    bank = offer_the_bank(cast, held, key)
    reference = f"PAY-{held.run[:10]}"
    invoices = kind("billing_invoice").code
    slips = kind("transfer_slip").model
    with cast.staff("finance", FINANCE) as ctx:
        party = ctx.db.get(CustomerAccount, UUID(held.ids["customer"])).party_id
        invoice = invoice_of(ctx, held)
        today = ctx.now.date().isoformat()

    def says_paid(code: str, record: UUID, said: str, amount: str) -> None:
        with cast.outside("customer", party) as ctx:
            made = press_with_file(
                ctx,
                code,
                record,
                "pay_by_transfer",
                "proof",
                PROOF,
                set_amount_sent=amount,
                set_reference=said,
                set_sent_from="Made-up Bank",
                set_sent_on=today,
            )
            assert made.status_code == 303, bytes(made.body).decode()

    says_paid(invoices, invoice, reference, TOTAL)
    with cast.staff("cashier", of(SLIP_DESK)) as ctx:
        slip = ctx.db.scalars(select(slips)).one()
        held.ids["slip"] = str(slip.id)
        kept = [file for file, _, staffs in staff_links(ctx, invoices, invoice)]
        assert [str(file) for file in kept] == [slip.document_reference], (
            "the proof is not the file the customer sent"
        )
    line = line_arrives(cast, held, key, bank, reference, TOTAL)
    with cast.staff("cashier", of(SLIP_DESK)) as ctx:
        act(
            ctx,
            held,
            f"{key}:approve",
            "slip",
            "transfer_slip",
            "approve",
            values={"line": str(line)},
        )
    money_settles(cast)
    with cast.staff("finance", FINANCE) as ctx:
        assert ctx.db.get(BankStatementLine, line).is_matched, "the line is left open"
        assert balance(ctx, held.ids["account:receivable"]) == 0, "still owing"
        assert balance(ctx, held.ids["account:cash"]) == Decimal(TOTAL)

    # a second claim, for money added to the account, that the bank doesn't have
    with cast.staff("finance", FINANCE) as ctx:
        account = ctx.db.get(BillingAccount, UUID(held.ids["account_of_customer"]))
        code = kind("billing_account").code
    says_paid(code, account.id, "not-on-the-statement", TOTAL)
    with cast.staff("cashier", of(SLIP_DESK)) as ctx:
        held.ids["second"] = str(
            ctx.db.scalars(select(slips.id).where(slips.id != slip.id)).one()
        )
        act(
            ctx,
            held,
            f"{key}:reject",
            "second",
            "transfer_slip",
            "reject",
            values={"why": "No such payment"},
        )
    with cast.staff("finance", FINANCE) as ctx:
        row = ctx.db.get(slips, UUID(held.ids["second"]))
        assert str(row.status).lower().endswith("rejected"), row.status
        assert balance(ctx, held.ids["account:cash"]) == Decimal(TOTAL), "booked"
