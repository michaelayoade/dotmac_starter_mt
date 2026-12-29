"""The customer's own money buttons and the desk's "Take one part back", each
pressed on its page: what is saved, what the page answers, and what the same
press again does. Written new, not run.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from dotmac_billing.models import BillingAccount, BillingDocument
from dotmac_billing.pay_for_others import PaymentForOthers, PaymentForOthersLine
from dotmac_customers.models import CustomerAccount
from dotmac_customers.pays_for import CHANGE, READ, READ_PAYING, SWITCH
from dotmac_kernel.exceptions import NotFoundError
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from dotmac_kernel.testing.money_checks import company_rows, money_schemas
from dotmac_payments.models import PaymentAsk
from sqlalchemy import func, select

from tests.scenarios import journey, portal_person
from tests.scenarios.bank_offered import offer_the_bank
from tests.scenarios.invoiced import TOTAL, invoiced
from tests.scenarios.journey import Held, act, broken_off, kind, make
from tests.scenarios.people import Cast, balance
from tests.scenarios.portal_asks import ADDRESS
from tests.scenarios.portal_person import press
from tests.scenarios.roles import FINANCE
from tests.scenarios.selling import _pay
from tests.scenarios.test_transfer_proof import invoice_of

PROOF = b"%PDF-1.4\n% a made-up transfer slip\nstartxref\n0\n%%EOF\n"
_CLERK = ("money clerk", "receivables_clerk")
_DESK = frozenset({"customers.read", "customers.manage", READ, CHANGE, READ_PAYING})


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _portal_takes_money(cast: Cast, held: Held) -> UUID:
    """The company lets customers pay here; gives the customer's person."""
    with cast.staff("finance", FINANCE) as ctx:
        upsert_by_key(
            ctx.db,
            SettingDomain("money_flows"),
            "customers_pay_in_portal",
            "true",
            tenant_id=ctx.tenant_id,
        )
        customer = ctx.db.get(CustomerAccount, UUID(held.ids["customer"]))
        party: UUID = customer.party_id
        return party


@pytest.mark.journey("J36")
def test_unused_money_is_used_from_the_portal(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    invoiced(cast, held, key, "postpaid")
    held.ids["pay_amount"] = "200.00"
    with cast.acting(*_CLERK) as ctx:
        _pay(ctx, held, f"{key}:first")
    with cast.staff("finance", FINANCE) as ctx:
        # the payment pays nothing by itself: 200.00 lies unused
        assert balance(ctx, held.ids["account:receivable"]) == Decimal(TOTAL)
        invoice = json.dumps([str(invoice_of(ctx, held))])  # one box ticked
    party = _portal_takes_money(cast, held)
    code = kind("billing_account").code
    account = UUID(held.ids["account_of_customer"])

    with cast.outside("customer", party) as ctx:
        shown = bytes(
            press(ctx, code, account, "use_unused", set_invoices=invoice).body
        ).decode()
    assert "Used NGN: 107.50" in shown, shown
    seal = re.search(r'name="_seal" value="([^"]+)"', shown)
    assert seal is not None, shown
    with cast.outside("customer", party) as ctx:
        with broken_off(portal_person, "press", lambda args, kwargs: True):
            done = portal_person.press(
                ctx, code, account, "use_unused", set_invoices=invoice, _seal=seal[1]
            )
        assert done.status_code == 303, bytes(done.body).decode()
    with cast.staff("finance", FINANCE) as ctx:
        assert balance(ctx, held.ids["account:receivable"]) == 0, "still owing"
    # the same page sent again: refused in words, and nothing more is used
    with cast.outside("customer", party) as ctx:
        again = press(
            ctx, code, account, "use_unused", set_invoices=invoice, _seal=seal[1]
        )
        assert again.status_code == 200
    with cast.staff("finance", FINANCE) as ctx:
        assert balance(ctx, held.ids["account:receivable"]) == 0


@pytest.mark.parametrize(
    ("record", "button", "given"),
    [
        ("billing_invoice", "pay", {}),
        ("billing_account", "add_money", {"set_amount": TOTAL}),
        ("billing_account", "pay", {"set_invoices": "the invoice"}),
    ],
)
def test_no_payment_is_asked_where_the_company_takes_none(
    cast: Cast, record: str, button: str, given: dict[str, str]
) -> None:
    """Switched off: the press is refused and nothing is asked of a provider."""
    held = Held()
    invoiced(cast, held, f"walk:{held.run}", "postpaid")
    with cast.staff("finance", FINANCE) as ctx:
        party = ctx.db.get(CustomerAccount, UUID(held.ids["customer"])).party_id
        invoice = invoice_of(ctx, held)
    one = {
        "billing_invoice": invoice,
        "billing_account": UUID(held.ids["account_of_customer"]),
    }[record]
    if "set_invoices" in given:
        given = {"set_invoices": json.dumps([str(invoice)])}
    # with an address, or that is what the press is refused for
    with cast.outside("customer", party, ADDRESS) as ctx:
        said = press(ctx, kind(record).code, one, button, **given)
    page = bytes(said.body).decode()
    assert said.status_code == 409, page
    assert "Adding money is not offered" in page, page
    with cast.staff("finance", FINANCE) as ctx:
        assert ctx.db.scalar(select(func.count()).select_from(PaymentAsk)) == 0


def test_nobody_pays_with_or_for_another_customers_account(cast: Cast) -> None:
    """Each money button on another customer's account or invoice, and another's
    invoice ticked on one's own: refused, and no row of any money module is
    changed. Both have an open invoice of 107.50 and 200.00 unused."""
    mine, theirs = Held(), Held()
    key = f"walk:{mine.run}"
    invoiced(cast, mine, key, "postpaid")
    invoiced(cast, theirs, f"{key}:theirs", "postpaid", beside=mine)
    for one in (mine, theirs):
        one.ids["pay_amount"] = "200.00"
        with cast.acting(*_CLERK) as ctx:
            _pay(ctx, one, f"{key}:{one.run}:unused")
    offer_the_bank(cast, mine, key)
    me = _portal_takes_money(cast, mine)
    account_kind, invoice_kind = (
        kind("billing_account").code,
        kind("billing_invoice").code,
    )
    own = UUID(mine.ids["account_of_customer"])
    other = UUID(theirs.ids["account_of_customer"])
    with cast.staff("finance", FINANCE) as ctx:
        today = ctx.now.date().isoformat()
        my_invoice, invoice = invoice_of(ctx, mine), invoice_of(ctx, theirs)
        number = ctx.db.get(BillingDocument, invoice).document_number
    ticked = json.dumps([str(invoice)])
    slip = {
        "set_amount_sent": TOTAL,
        "set_reference": "PAY-1",
        "set_sent_from": "Made-up Bank",
        "set_sent_on": today,
    }

    def money_rows() -> dict[str, str]:
        with cast.staff("finance", FINANCE) as ctx:
            found = company_rows(ctx.db, ctx.tenant_id)
        kept = (*money_schemas(), "mod_files")
        return {k: v for k, v in found.items() if k.split(".")[0] in kept}

    def sends(code: str, record: UUID, button: str, given: dict[str, str]) -> Any:
        with cast.outside("customer", me, ADDRESS) as ctx:
            if button == "pay_by_transfer":
                return portal_person.press_with_file(
                    ctx, code, record, button, "proof", PROOF, **given
                )
            return press(ctx, code, record, button, **given)

    before = money_rows()
    assert before, "no money row was read"
    # on what is another's: as if it were not there
    for code, record, button, given in (
        (invoice_kind, invoice, "pay", {}),
        (invoice_kind, invoice, "pay_by_transfer", slip),
        (account_kind, other, "pay", {"set_invoices": ticked}),
        (account_kind, other, "add_money", {"set_amount": TOTAL}),
        (account_kind, other, "use_unused", {"set_invoices": ticked}),
        (account_kind, other, "pay_by_transfer", slip),
    ):
        with pytest.raises(NotFoundError):
            sends(code, record, button, given)
        assert money_rows() == before, f"{button} on another's {code} changed money"
    # on one's own account, with another's invoice ticked, alone and beside one's own
    both = json.dumps([str(my_invoice), str(invoice)])
    choose, shown = "Choose one of the offered values", "This is not possible now"
    for button, given, words in (
        ("pay", {"set_invoices": ticked}, choose),
        ("pay", {"set_invoices": both}, choose),
        # what it would do is worked out first, then the press itself
        ("use_unused", {"set_invoices": ticked}, shown),
        ("use_unused", {"set_invoices": both}, shown),
        ("use_unused", {"set_invoices": both, "_seal": "made-up"}, choose),
        ("pay_by_transfer", {**slip, "set_for_invoices": ticked}, choose),
    ):
        said = sends(account_kind, own, button, given)
        page = bytes(said.body).decode()
        assert said.status_code == 409, page
        assert words in page, page
        assert number not in page, "another's invoice is named"
        assert money_rows() == before, f"{button} with another's invoice changed money"


@pytest.mark.journey("J36")
def test_the_same_transfer_sent_twice_keeps_one_proof(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    invoiced(cast, held, key, "postpaid")
    offer_the_bank(cast, held, key)
    party = _portal_takes_money(cast, held)
    with cast.staff("finance", FINANCE) as ctx:
        invoice, today = invoice_of(ctx, held), ctx.now.date().isoformat()

    def sends(amount: str) -> Any:
        with cast.outside("customer", party) as ctx:
            return portal_person.press_with_file(
                ctx,
                kind("billing_invoice").code,
                invoice,
                "pay_by_transfer",
                "proof",
                PROOF,
                token="one-page",
                set_amount_sent=amount,
                set_reference="PAY-1",
                set_sent_from="Made-up Bank",
                set_sent_on=today,
            )

    with broken_off(portal_person, "press_with_file", lambda args, kwargs: True):
        first = sends(TOTAL)
    assert first.status_code == 303, bytes(first.body).decode()
    assert sends(TOTAL).status_code == 200, "the second said it was new"
    # the same press with another amount is another request: refused in words
    other = sends("1.00")
    page = bytes(other.body).decode()
    assert other.status_code == 409, "taken as a new one"
    assert "already sent with other answers. Open the page again." in page, page
    slips = kind("transfer_slip").model
    with cast.staff("finance", FINANCE) as ctx:
        assert ctx.db.scalar(select(func.count()).select_from(slips)) == 1


@pytest.mark.journey("J36")
def test_one_part_of_a_payment_for_others_is_taken_back(cast: Cast) -> None:
    """The payer's 107.50 pays another customer's invoice, and goes back."""
    theirs, payer = Held(), Held()
    key = f"walk:{theirs.run}"
    invoiced(cast, theirs, key, "postpaid")
    invoiced(cast, payer, f"{key}:payer", "postpaid", charged=False, beside=theirs)
    payer.ids["pay_amount"] = TOTAL
    with cast.acting(*_CLERK) as ctx:
        _pay(ctx, payer, f"{key}:money")
    cast.switch_on(SWITCH)
    with cast.staff("finance", FINANCE) as ctx:
        invoice = str(invoice_of(ctx, theirs))
    with cast.staff("desk", _DESK) as ctx:
        given = {
            "payer_id": payer.ids["customer"],
            "customer_id": theirs.ids["customer"],
        }
        make(ctx, payer, f"{key}:agreement", "agreement", "pays_for", given=given)
        act(
            ctx,
            payer,
            f"{key}:agree",
            "agreement",
            "pays_for",
            "agree",
            values={"how": "On the phone"},
        )
    with cast.acting(*_CLERK) as ctx:
        make(
            ctx,
            payer,
            f"{key}:list",
            "list",
            "payment_for_others",
            given={
                "billing_account_id": payer.ids["account_of_customer"],
                "note": "Walk",
            },
        )
        make(
            ctx,
            payer,
            f"{key}:line",
            "line",
            "payment_for_others_line",
            given={
                "list_id": payer.ids["list"],
                "invoice_id": invoice,
                "amount": TOTAL,
            },
        )
        act(ctx, payer, f"{key}:hold", "list", "payment_for_others", "hold")
    cast.run_job("billing", "pay_for_others")
    with cast.staff("finance", FINANCE) as ctx:
        assert balance(ctx, theirs.ids["account:receivable"]) == 0, "not paid"

    with cast.acting(*_CLERK) as ctx:
        with broken_off(
            journey, "carry_out", lambda args, kwargs: True, refused=(ActionRefused,)
        ):
            journey.carry_out(
                ctx,
                PaymentForOthers,
                "take_back",
                UUID(payer.ids["list"]),
                key=f"{key}:back",
                values={"line_number": "1"},
                reason="Paid twice",
            )
    # another press: that part is no longer paid
    with cast.acting(*_CLERK) as ctx, pytest.raises(ActionRefused):
        journey.carry_out(
            ctx,
            PaymentForOthers,
            "take_back",
            UUID(payer.ids["list"]),
            key=f"{key}:back-again",
            values={"line_number": "1"},
            reason="Paid twice",
        )
    with cast.staff("finance", FINANCE) as ctx:
        line = ctx.db.get(PaymentForOthersLine, UUID(payer.ids["line"]))
        assert str(line.state) == "taken_back" and line.why == "Paid twice"
        assert balance(ctx, theirs.ids["account:receivable"]) == Decimal(TOTAL)
        assert ctx.db.get(BillingDocument, UUID(invoice)).lifecycle == "issued"
        assert ctx.db.get(BillingAccount, UUID(payer.ids["account_of_customer"]))
