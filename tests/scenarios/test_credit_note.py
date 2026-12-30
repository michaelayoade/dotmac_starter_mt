"""A credit note: an invoiced and paid customer is credited in full; the income
is taken back and the money is theirs to use again. Where the company sends its
invoices, the customer is mailed the note. Paid back to their bank, the holder's
name is checked first, another name is accepted only by somebody allowed to, and
a transfer the bank returns is held for them again and paid to the right account.

Stand-ins: the mail server (`outgoing_mail`) and the bank's answer about a name
(`name_check`). The bank transfer itself is made by a person outside the
application; "record as sent" and "the bank returned it" say what they did.

Written new, not run.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_billing import papers
from dotmac_billing.models import BillingDocument
from dotmac_customers.commands import open_customer
from dotmac_customers.contracts import OpenPersonAccount
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from dotmac_money_flows import pay_back
from sqlalchemy import select

from tests.scenarios.books import book_pay_back, open_account, open_books
from tests.scenarios.journey import Held, act, carry_out, kind, make
from tests.scenarios.name_check import app_key, name_check
from tests.scenarios.outgoing_mail import mail_server
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import (
    CHARGE,
    CREDIT,
    FINANCE,
    FRONT,
    SETUP,
    TREASURY,
    of,
)
from tests.scenarios.running import paying_customer
from tests.scenarios.selling import (
    PRICE,
    _account,
    _activate,
    _charge,
    _pay,
    _plan,
    _subscribe,
    _tax_code,
    _terms,
)

__all__ = ["app_key"]

#: The pack's role that holds crediting and every pay-back step.
HEAD = ("head of finance", "head_of_finance")

PAY_BACK = frozenset(
    {
        "billing.account.read",
        "billing.pay_back.ask",
        "billing.pay_back.paid",
        "money_flows.pay_back.read",
        "money_flows.pay_back.change",
        "banking.account.read",
    }
)


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _documents(ctx, held: Held) -> list[UUID]:  # type: ignore[no-untyped-def]
    return list(
        ctx.db.scalars(
            select(BillingDocument.id).where(
                BillingDocument.tenant_id == ctx.tenant_id,
                BillingDocument.billing_account_id
                == UUID(held.ids["account_of_customer"]),
            )
        )
    )


def _paid_back_to_the_bank(
    cast: Cast, held: Held, key: str, paid: Decimal = Decimal(PRICE)
) -> None:
    """The customer asks for the credit in money: asked, sent, and the books say
    the money left and nothing is held for them."""
    with cast.staff("setup", SETUP) as ctx:
        for spec, value in (
            (pay_back.ON, "true"),
            (pay_back.NEEDS_NAME_CHECK, "false"),
            (pay_back.CARD_DAYS, "0"),
        ):
            upsert_by_key(ctx.db, spec.domain, spec.key, value, tenant_id=ctx.tenant_id)
        ledger = open_account(ctx, held, "bank", "asset")
        book_pay_back(ctx, held, key)
    with cast.staff("treasury", TREASURY) as ctx:
        given = {"currency_code": "NGN", "cash_account_ref": ledger}
        make(ctx, held, f"{key}:bank", "bank", "bank_account", given=given)
    held.ids["account"] = held.ids["account_of_customer"]
    with cast.staff("finance", PAY_BACK) as ctx:
        act(
            ctx,
            held,
            f"{key}:ask",
            "account",
            "billing_account",
            "pay_credit_back",
            values={
                "amount": "",
                "bank_code": "044",
                "account_number": "0123456789",
                "why": "Leaving",
            },
        )
        request = kind("credit_pay_back").model
        held.ids["request"] = str(ctx.db.scalars(select(request.id)).one())
    with cast.staff("finance", PAY_BACK) as ctx:
        act(
            ctx,
            held,
            f"{key}:sent",
            "request",
            "credit_pay_back",
            "record_sent",
            values={
                "day_sent": ctx.now.date().isoformat(),
                "reference": "walk",
                "paid_from": ledger,  # the paying bank's ledger account
            },
        )
    with cast.staff("finance", FINANCE) as ctx:
        assert balance(ctx, held.ids["account:customer_credit"]) == 0, "still held"
        assert balance(ctx, ledger) == -paid, "the bank did not pay it"
        assert balance(ctx, held.ids["own:to_be_paid_back"]) == 0, "still owed"


@pytest.mark.journey("J40")
def test_an_invoice_is_credited(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    paying_customer(cast, held, key)
    with cast.staff("finance", of(CREDIT)) as ctx:
        (invoice,) = _documents(ctx, held)
        carry_out(
            ctx,
            BillingDocument,
            "credit",
            invoice,
            key=f"{key}:credit",
            values={"line": "", "amount": PRICE, "ticket": "", "why": "Not delivered"},
        )
    with cast.staff("finance", FINANCE) as ctx:
        assert len(_documents(ctx, held)) == 2, "no credit note was made"
        assert balance(ctx, held.ids["account:revenue"]) == 0, "still counted as income"
        assert balance(ctx, held.ids["account:customer_credit"]) == -Decimal(PRICE)
        assert balance(ctx, held.ids["account:cash"]) == Decimal(PRICE)
    _paid_back_to_the_bank(cast, held, key)


@pytest.mark.journey("J40")
def test_the_credit_note_reaches_the_customer(
    cast: Cast, database: dict[str, str]
) -> None:
    held = Held(ids={"contract_type": "postpaid"})
    key = f"walk:{held.run}"
    address = f"credited-{held.run[:8]}@example.com"
    for name, step in (
        ("books", open_books),
        ("terms", _terms),
        ("plan", _plan),
        ("tax", _tax_code),
    ):
        with cast.staff("setup", SETUP) as ctx:
            step(ctx, held, f"{key}:{name}")
    with cast.staff("setup", SETUP) as ctx:
        spec = papers.SEND_WHEN_ISSUED
        upsert_by_key(ctx.db, spec.domain, spec.key, "true", tenant_id=ctx.tenant_id)
    time.sleep(1.1)  # terms start a second after they are recorded
    with cast.staff("front", FRONT) as ctx:
        opened = open_customer(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            actor_party_id=UUID(ctx.actor_id),
            command=OpenPersonAccount(
                "Walk",
                f"Credited {held.run[:8]}",
                confirmed_new=True,
                email=address,
            ),
        )
        held.ids["customer"] = str(opened.account.id)
    for name, step in (
        ("account", _account),
        ("subscribe", _subscribe),
        ("activate", _activate),
    ):
        with cast.staff("front", FRONT) as ctx:
            step(ctx, held, f"{key}:{name}")
    with cast.staff("finance", FINANCE) as ctx:
        _pay(ctx, held, f"{key}:pay")
    with cast.staff("billing run", of(CHARGE)) as ctx:
        _charge(ctx, held, f"{key}:charge")

    with mail_server(cast, database) as mail:
        with cast.acting(*HEAD) as ctx:
            (invoice,) = _documents(ctx, held)
            carry_out(
                ctx,
                BillingDocument,
                "credit",
                invoice,
                key=f"{key}:credit",
                values={"line": "", "amount": "", "ticket": "", "why": "Not used"},
            )
        letters = [one for one in mail.deliver() if one.address == address]
    notes = [one for one in letters if one.subject.startswith("Credit note")]
    assert len(notes) == 1, "the customer was not sent the credit note once"


@pytest.mark.journey("J40")
def test_a_pay_back_is_name_checked_and_a_returned_one_is_paid_again(
    cast: Cast, app_key: None
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    paying_customer(cast, held, key)
    with cast.acting(*HEAD) as ctx:
        (invoice,) = _documents(ctx, held)
        carry_out(
            ctx,
            BillingDocument,
            "credit",
            invoice,
            key=f"{key}:credit",
            values={"line": "", "amount": PRICE, "ticket": "", "why": "Not delivered"},
        )
    with cast.staff("setup", SETUP) as ctx:
        for spec, value in ((pay_back.ON, "true"), (pay_back.CARD_DAYS, "0")):
            upsert_by_key(ctx.db, spec.domain, spec.key, value, tenant_id=ctx.tenant_id)
        ledger = open_account(ctx, held, "bank", "asset")
        book_pay_back(ctx, held, key)
    with cast.staff("treasury", TREASURY) as ctx:
        given = {"currency_code": "NGN", "cash_account_ref": ledger}
        make(ctx, held, f"{key}:bank", "bank", "bank_account", given=given)
    held.ids["account"] = held.ids["account_of_customer"]

    def held_for_them() -> Decimal:
        """Owed to the customer since they asked for it, until the bank pays."""
        with cast.staff("finance", FINANCE) as ctx:
            return balance(ctx, held.ids["own:to_be_paid_back"])

    def paid_by_the_bank() -> Decimal:
        with cast.staff("finance", FINANCE) as ctx:
            return balance(ctx, ledger)

    def press(step: str, once: str, **values: str) -> None:
        with cast.acting(*HEAD) as ctx:
            act(
                ctx,
                held,
                f"{key}:{once}",
                "request",
                "credit_pay_back",
                step,
                values=values,
            )

    def sent(once: str) -> None:
        with cast.acting(*HEAD) as ctx:
            day = ctx.now.date().isoformat()
        press(
            "record_sent",
            once,
            day_sent=day,
            reference=f"walk-{once}",
            paid_from=ledger,
        )

    # the made-up bank says the first number is somebody else's
    holders = {"0123456789": "Somebody Else"}
    with name_check(cast, holders) as answer:
        with cast.acting(*HEAD) as ctx:
            act(
                ctx,
                held,
                f"{key}:ask",
                "account",
                "billing_account",
                "pay_credit_back",
                values={
                    "amount": "",
                    "bank_code": "044",
                    "account_number": "0123456789",
                    "why": "Leaving",
                },
            )
            request = kind("credit_pay_back").model
            row = ctx.db.scalars(select(request)).one()
            held.ids["request"] = str(row.id)
            # the holder billing named: what a bank answers for their own account
            holders["0987654321"] = row.payer_name
        with cast.staff("finance", FINANCE) as ctx:
            credit = balance(ctx, held.ids["account:customer_credit"])
            assert credit == 0, "asked for, and still the customer's credit"
        answer()
        with pytest.raises(ActionRefused):
            sent("unaccepted")
        assert held_for_them() == -Decimal(PRICE), "refused, and money moved"
        press("confirm_name", "accept", why="Their trading name")
        sent("first")
        assert held_for_them() == 0, "sent, and still held"
        assert paid_by_the_bank() == -Decimal(PRICE), "the bank did not pay it"

        press("returned", "returned", why="The account is closed")
        assert held_for_them() == -Decimal(PRICE), "returned, and not held again"
        assert paid_by_the_bank() == 0, "returned, and still counted as paid"

        press("set_account", "right", to_bank="044", account_number="0987654321")
        answer()
        sent("again")
    assert held_for_them() == 0, "paid again, and still held"
    assert paid_by_the_bank() == -Decimal(PRICE), "not paid once"
