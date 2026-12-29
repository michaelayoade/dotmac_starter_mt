"""The small Sub of the reference transaction, one process per phase:

    python -m tests.scenarios.reference_sub <make|phase> <state.json> [port file]

It is `staff_invoicing` as it stands (staff, customers, billing, tax,
numbering); with ``REFERENCE_SUB_BOOKS`` set, the same with Accounting added
(`reference_sub_books`). The presses are `reference_road`'s and `selling`'s.

Invoice 100,000 holding VAT at 7.5%: 93,023.26 net and 6,976.74 VAT. Receipt
40,000: 60,000 open. Reversed: 100,000 open. Unused money is 0 all the way.
``_money_is`` holds what Billing says to the books after each of them, and the
tax register. The invoice and the receipt are of the first day and in its night's
total; the reversal is of the next day, and in a later night's. Written new, not
run.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from datetime import UTC, datetime
from datetime import time as clock
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest
from dotmac_billing.models import ConfirmedSettlement
from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.audit_record import job_run
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.jobs import JobOutcome, resolve_job_handler
from dotmac_kernel.list_action import ActionForbidden
from dotmac_kernel.lists import ActionRefused, FieldErrors, ListContext
from dotmac_kernel.resource_api import DEFAULT_SETTLE_HORIZON, RESTORE_HEADER
from dotmac_kernel.testing.commands import tenant_session
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from tests.scenarios import staff_road as road
from tests.scenarios.journey import Held, broken_off
from tests.scenarios.reference_app import (
    ADMIN,
    Company,
    State,
    amounts,
    balances,
    confirm_after_restore,
    days,
    hire,
    history,
    month_start,
    move_in,
    register,
    set_on_page,
    vat_from_here,
)
from tests.scenarios.reference_road import (
    CLERK,
    HEAD,
    REFERENCE_USED,
    draft,
    invoice_of,
    issue,
    outstanding,
    pressed_bare,
    receipt_broken_off,
    receipts,
    receive,
    reverse,
    way_to_pay,
)

READ_RIGHT = "billing.daily_total.read"


@contextmanager
def forbidden(action: str) -> Iterator[None]:
    """The block's press is refused for want of the right to ``action``."""
    with pytest.raises(ActionForbidden) as refused:
        yield
    assert str(refused.value) == action, refused.value


def _assembly() -> str:
    name = "reference_sub_books" if os.environ.get("REFERENCE_SUB_BOOKS") else ""
    return f"tests.scenarios.{name or 'staff_invoicing'}"


def _app() -> Any:
    import importlib

    return importlib.import_module(_assembly()).main()


def _figures(sub: Company, held: Held, invoice: str, *records: str) -> tuple:
    """(outstanding, VAT, unused money, all history lines of these records)."""
    from dotmac_billing.by_hand import unused_money
    from dotmac_billing.models import BillingAccount

    with sub.acting(*ADMIN) as ctx:
        account = ctx.db.get(BillingAccount, UUID(held.ids["account_of_customer"]))
        unused = unused_money(ctx.db, TenantScope(ctx.tenant_id), account)
        lines = ctx.db.scalar(
            select(func.count())
            .select_from(AuditEvent)
            .where(
                AuditEvent.tenant_id == ctx.tenant_id,
                AuditEvent.entity_id.in_([invoice, *records]),
            )
        )
    return outstanding(sub, invoice), invoice_of(sub, invoice)[2], unused, lines


_SOLD = {"revenue": "-93023.26", "output_tax_settled": "-6976.74"}
#: Outstanding -> what Billing has said to the books, by role, debit less credit.
SAYS = {
    "100000": amounts(receivable="100000", **_SOLD),
    "60000": amounts(receivable="60000", cash="40000", **_SOLD),
}


def told(sub: Company) -> dict[str, Decimal]:
    """What Billing has said to the books so far, by role, debit less credit and
    without what is at nought: its orders not yet in a daily total (one taken
    back counts the other way) and its totals."""
    from dotmac_billing.models import DailyTotalMade
    from dotmac_kernel.booking import kept_not_sent

    sums: dict[str, Decimal] = {}

    def add(name: str, amount: Decimal) -> None:
        role = name.removeprefix("role:")
        sums[role] = sums.get(role, Decimal(0)) + amount

    with tenant_session(sub.engine, sub.organisation) as db:
        for order in kept_not_sent(db, sub.organisation):
            sign = -1 if order.part == "end" else 1
            for name, debit, credit, *_ in order.entry["lines"]:
                add(name, sign * (Decimal(debit) - Decimal(credit)))
        for content in db.scalars(select(DailyTotalMade.content)):
            for name, debit, credit, *_ in content["lines"]:
                add(name, Decimal(debit) - Decimal(credit))
    return {role: amount for role, amount in sums.items() if amount}


def _money_is(sub: Company, open_: str) -> None:
    """Receivable, cash, revenue and VAT as said to the books, and the invoice's
    VAT once in the tax register, whatever became of the money."""
    found = told(sub)
    assert found == SAYS[open_], (open_, found)
    assert register(sub) == (Decimal("6976.74"), 1), register(sub)


#: The lines of the money commands and buttons after each step (see ``history``).
ISSUED = [("billing.invoice.issue", "invoice")]
RECEIVED = [
    ("billing.payment.receive", "payment"),
    ("billing.payment.spread", "another"),
]
PAID = sorted([*ISSUED, *RECEIVED, ("record_payment", "account")])
REVERSED = [("billing.payment.bounce", "another"), ("bounced", "payment")]
BACK = sorted([*PAID, *REVERSED])


def _lines(sub: Company, held: Held, invoice: str, payment: str = "") -> list:
    named = {"invoice": invoice, "account": held.ids["account_of_customer"]}
    if payment:
        named["payment"] = payment
    return history(sub, **named)


Registers = Callable[[Company, TestClient, Held, str], None]


def by_screen(sub: Company, admin: TestClient, held: Held, key: str) -> None:
    """The list's "New customer", with its address, by the clerk."""
    from tests.scenarios.selling import _customer

    with sub.acting(*CLERK) as ctx:
        _customer(ctx, held, f"{key}:customer", area=held.ids["area"])


def _clerk_may(sub: Company, admin: TestClient, right: str) -> None:
    """A right the pack doesn't give the clerk, given to the role on its page."""
    here = sub.here
    role = here.role("receivables_clerk")
    given = here.press(
        admin,
        f"{road.RIGHTS}/form/give/{role}:{right}",
        own=road.ADMIN,
        reason="The clerk registers customers",
    )
    assert given.status_code == 303, f"{right} was not given"


def customer(
    sub: Company,
    admin: TestClient,
    held: Held,
    key: str,
    how: Registers = by_screen,
) -> None:
    """Step 3: the clerk registers the customer (``how``) and opens the
    account."""
    from tests.scenarios.selling import _account, _tax, _terms, an_area

    here = sub.here
    _clerk_may(sub, admin, "customers.manage")
    held.ids["contract_type"] = "postpaid"
    set_on_page(
        here,
        admin,
        "billing.money",
        "The books take the daily totals",
        {"billing.daily_totals_on": "on"},
    )
    vat_from_here(here, admin)
    with sub.acting(*ADMIN) as ctx:
        an_area(ctx, held, key)
        _tax(ctx, held, key, since=month_start(), inclusive=True)
    with sub.acting(*HEAD) as ctx:
        _terms(ctx, held, f"{key}:terms")
    how(sub, admin, held, key)
    with sub.acting(*CLERK) as ctx:
        _account(ctx, held, f"{key}:account")


def _customers(sub: Company) -> list[tuple]:
    """(id, name, number) of every customer."""
    from dotmac_customers.models import CustomerAccount

    with sub.acting(*ADMIN) as ctx:
        return [
            tuple(row)
            for row in ctx.db.execute(
                select(
                    CustomerAccount.id,
                    CustomerAccount.display_name,
                    CustomerAccount.account_number,
                ).where(CustomerAccount.tenant_id == ctx.tenant_id)
            ).all()
        ]


#: Why a checked file with one bad row is not imported.
ONE_BAD_ROW = r"has 1 failed row\(s\)"


@contextmanager
def _no_right_to_load() -> Iterator[None]:
    from dotmac_imports.contracts import ImportRefused

    with pytest.raises(ImportRefused) as refused:
        yield
    assert refused.value.code == "right_missing", refused.value


def from_file(sub: Company, admin: TestClient, held: Held, key: str) -> None:
    """Variation 8: the customer and its address come in by a file, sent by the
    clerk once the administrator has given that right: a new company gives it to
    nobody."""
    from dotmac_customers import points
    from dotmac_customers.models import CustomerAddress
    from dotmac_imports import pages
    from dotmac_imports.contracts import PromotionRefused

    from tests.scenarios import reference_files

    name = f"Made-up Customer {held.run[:8]}"
    row = {
        "kind": "company",
        "customer_category": "business",
        "name": name,
        "email": f"customer-{held.run[:8]}@example.test",
        "address_use": sorted(points.by_code(points.ADDRESS_USES_POINT))[0],
        # the area's name as `an_area` gives it
        "address_area": f"Made-up area {held.run[:6]}",
        "address_street": "2 Made-up Road",
    }
    clerk = reference_files.Loading(sub, road.CLERK)
    code, new = reference_files.CUSTOMERS, {"every_row_new": "yes"}
    with _no_right_to_load():
        reference_files.Loading(sub, road.OUTSIDER).tried(code, [row], **new)
    with _no_right_to_load():
        clerk.tried(code, [row], **new)
    _clerk_may(sub, admin, "customers.import")
    assert _customers(sub) == []

    bad = clerk.tried(code, [{**row, "customer_category": ""}], **new)
    assert clerk.figures(bad) == (0, 1, 0), clerk.figures(bad)
    (said_why,) = clerk.reasons(bad)
    assert "a value is required" in said_why, said_why
    with pytest.raises(PromotionRefused, match=ONE_BAD_ROW):
        clerk.ask(pages.import_checked, bad)
    assert _customers(sub) == []

    good = clerk.tried(code, [row], **new)
    assert clerk.figures(good) == (1, 0, 0), clerk.figures(good)
    assert _customers(sub) == [], "the preview saved something"
    clerk.load(good)
    ((made, held_name, number),) = _customers(sub)
    assert held_name == name
    again = clerk.tried(code, [row], **new)
    assert clerk.figures(again) == (0, 0, 1), clerk.figures(again)
    clerk.load(again)
    assert _customers(sub) == [(made, name, number)]

    held.ids["customer"] = str(made)
    with sub.acting(*ADMIN) as ctx:
        addresses = ctx.db.execute(
            select(CustomerAddress.account_id, CustomerAddress.street).where(
                CustomerAddress.tenant_id == ctx.tenant_id
            )
        ).all()
    assert addresses == [(made, "2 Made-up Road")]


def invoiced(sub: Company, held: Held, key: str) -> tuple[str, str]:
    """Step 4: (id, number) of the invoice of 100,000, issued by the clerk."""
    way_to_pay(sub, held, key)
    sub.now = days()[0]
    draft(sub, held, key, with_vat=True)
    invoice = issue(sub, held, key)
    _money_is(sub, "100000")
    number, total, vat = invoice_of(sub, invoice)
    assert (total, vat) == (Decimal("100000.00"), Decimal("6976.74"))
    assert total - vat == Decimal("93023.26")
    return invoice, number


def _expect(found: tuple, open_: str) -> None:
    assert found[:3] == (Decimal(open_), Decimal("6976.74"), 0), found


def steps_four_to_seven(sub: Company, held: Held, key: str) -> None:
    assert (told(sub), register(sub)) == ({}, (0, 0)), "something before the sale"
    invoice, number = invoiced(sub, held, key)
    _expect(_figures(sub, held, invoice), "100000")
    assert receipts(sub) == 0
    assert _lines(sub, held, invoice) == ISSUED

    payment = receive(sub, held, f"{key}:pay", number, "BANK-1")
    paid = _figures(sub, held, invoice, payment)
    _expect(paid, "60000")
    _money_is(sub, "60000")
    assert receipts(sub) == 1
    assert _lines(sub, held, invoice, payment) == PAID

    # step 6: the same submission again, then a fresh press, same bank reference
    assert receive(sub, held, f"{key}:pay", number, "BANK-1") == payment
    assert _figures(sub, held, invoice, payment) == paid
    with pytest.raises(ActionRefused) as refused:
        receive(sub, held, f"{key}:pay-again", number, "BANK-1")
    assert refused.value.reason == REFERENCE_USED
    assert _figures(sub, held, invoice, payment) == paid
    _money_is(sub, "60000")
    assert receipts(sub) == 1
    assert _lines(sub, held, invoice, payment) == PAID

    first_night(sub)
    sub.now = days()[1]
    reverse(sub, f"{key}:reverse", payment)
    back = _figures(sub, held, invoice, payment)
    _expect(back, "100000")
    _money_is(sub, "100000")
    assert receipts(sub) == 1
    assert _lines(sub, held, invoice, payment) == BACK
    held.ids["invoice"], held.ids["payment"] = invoice, payment


def total_up(
    sub: Company,
    night: datetime,
    made: list[int],
    *,
    figures: list[int] | None = None,
    owed: str = "",
    vat: str = "6976.74",
) -> None:
    """The sender's own job as it is declared, in one snapshot as the worker runs
    it, started ``night``: totals ``made`` so far, and control figures, one a
    night (as many as the totals unless said). The same night again makes no
    more. The last figure says ``owed`` and ``vat``."""
    from dotmac_billing.models import ControlFigureMade, DailyTotalMade
    from dotmac_billing.papers import module_with_papers as billing
    from dotmac_kernel.session_runtime import resolve_database_runtime

    (spec,) = (one for one in billing.jobs if one.code == "daily_total")
    assert spec.snapshot, "the job no longer asks for one moment"
    run = resolve_job_handler(spec)
    for _ in range(2):
        with (
            job_run(f"billing.{spec.code}"),
            resolve_database_runtime().snapshot_session(sub.organisation) as db,
        ):
            done = run(
                db,
                TenantScope(sub.organisation),
                SimpleNamespace(tenant_id=sub.organisation, started_at=night),
            )
        assert isinstance(done, JobOutcome)
        assert done.counters["control_figures_failed"] == 0, done.counters
    with tenant_session(sub.engine, sub.organisation) as db:
        for row, wanted in (
            (DailyTotalMade, made),
            (ControlFigureMade, made if figures is None else figures),
        ):
            numbers = list(db.scalars(select(row.number).order_by(row.number)))
            assert numbers == wanted, (row.__name__, numbers)
        last = db.scalar(
            select(ControlFigureMade.content)
            .order_by(ControlFigureMade.number.desc())
            .limit(1)
        )
    assert last is not None
    says = Decimal(owed or ("60000" if made == [1] else "100000"))
    # [currency, what is owed, not yet in a total, on account]
    assert [
        (money, *(Decimal(one) for one in amounts_))
        for money, *amounts_ in last["owed"]
    ] == [("NGN", says, 0, 0)], last["owed"]
    # [currency, kind of key, tax code, VAT, not yet in a total]
    assert [(row[0], Decimal(row[3]), Decimal(row[4])) for row in last["tax"]] == [
        ("NGN", Decimal(vat), 0)
    ], last["tax"]


def first_night(sub: Company) -> None:
    """Three in the morning after the invoice and the receipt."""
    total_up(sub, datetime.combine(days()[1].date(), clock(3), UTC), [1])


def second_night(sub: Company) -> None:
    """This night: the whole month is over. Then the wait until a list gives the
    rows out: it holds back the ones younger than this."""
    total_up(sub, datetime.now(UTC), [1, 2])
    time.sleep(DEFAULT_SETTLE_HORIZON.total_seconds() + 5)


# -- the phases ---------------------------------------------------------------


def story(sub: Company, admin: TestClient, held: Held, state: State) -> None:
    key = f"walk:{held.run}"
    customer(sub, admin, held, key)
    rights_are(sub)
    one_party(sub, held)
    assert [str(one) for one, *_ in _customers(sub)] == [held.ids["customer"]]
    steps_four_to_seven(sub, held, key)
    second_night(sub)
    state["read_key"] = road.made_key(sub.here, admin, road.ADMIN, right=READ_RIGHT)


#: The rights the clerk's role holds here: the standard pack's, and the one the
#: administrator adds so that the clerk can register a customer.
CLERK_RIGHTS: frozenset[str] = frozenset(
    """
billing.account.close billing.account.create billing.account.read
billing.account.reopen billing.earmark.hold billing.earmark.use billing.invoice.draft
billing.invoice.issue billing.invoice.read billing.invoice_draft.read
billing.invoice_line.read billing.invoice_setup.read billing.opening_late_item.record
billing.pay_back.ask billing.pay_back.cancel billing.pay_link.make
billing.payment.for_others billing.payment.read billing.payment.receive
billing.payment.spread billing.payment_for_others.read billing.report.read
billing.tax.record billing.terms.record customers.paying_for.read
customers.pays_for.change customers.pays_for.read customers.portal_role.read
customers.read customers.settings.read party.company_contact.read
party.contact_point.read party.identity.read party.party.read party.settings.read
customers.manage
""".split()
)


def rights_are(sub: Company) -> None:
    """Step 2: what the clerk's role gives, compared whole."""
    from dotmac_kernel import role_rights

    with sub.acting(*ADMIN) as ctx:
        found = role_rights.codes_of_roles(ctx.db, ctx.tenant_id, {"receivables_clerk"})
    assert set(found) == CLERK_RIGHTS, (
        sorted(set(found) - CLERK_RIGHTS),
        sorted(CLERK_RIGHTS - set(found)),
    )


def one_party(sub: Company, held: Held) -> None:
    """Step 3: one party record stands for the customer."""
    from dotmac_customers.models import CustomerAccount
    from dotmac_kernel.models import Party

    with sub.acting(*ADMIN) as ctx:
        (name, party_id) = ctx.db.execute(
            select(CustomerAccount.display_name, CustomerAccount.party_id).where(
                CustomerAccount.tenant_id == ctx.tenant_id
            )
        ).one()
        assert ctx.db.scalars(
            select(Party.id).where(
                Party.tenant_id == ctx.tenant_id, Party.display_name == name
            )
        ).all() == [party_id]


def switch_off(sub: Company, held: Held, state: State) -> None:
    """Variation 5: Template Studio (no other module needs it) switched off, as
    the platform's Modules page saves it; every later process starts without it.
    The page itself is the platform operator's and is not driven."""
    from dotmac_kernel import module_choice
    from dotmac_kernel.session_runtime import resolve_database_runtime
    from dotmac_kernel.settings_resolver import upsert_by_key

    with resolve_database_runtime().platform_session() as db:
        setting = module_choice.MODULES_OFF
        upsert_by_key(
            db,
            module_choice.DOMAIN,
            setting.key,
            "template_studio",
            tenant_id=None,
        )
        db.commit()
    state["off"] = "template_studio"


def interrupted_issue_and_reversal(
    sub: Company, admin: TestClient, held: Held, state: State
) -> None:
    """Variation 4, at steps 4 and 7: each save broken off after every write
    leaves nothing; the same press again gives it once, and is not refused: the
    first answer is given again."""
    from dotmac_billing import invoice_draft_issue, money_buttons
    from dotmac_billing.invoice_draft import InvoiceDraft

    key = f"walk:{held.run}"
    customer(sub, admin, held, key)
    way_to_pay(sub, held, key)
    sub.now = days()[0]
    draft(sub, held, key, with_vat=True)
    with broken_off(invoice_draft_issue, "issue", lambda args, kwargs: True):
        invoice = issue(sub, held, key)
    with sub.acting(*ADMIN) as ctx:
        made = ctx.db.scalars(
            select(InvoiceDraft.invoice_id).where(
                InvoiceDraft.tenant_id == ctx.tenant_id
            )
        ).all()
    assert [str(one) for one in made] == [invoice]
    number, total, _ = invoice_of(sub, invoice)
    assert (total, outstanding(sub, invoice)) == (100000, 100000)
    _money_is(sub, "100000")
    assert _lines(sub, held, invoice) == ISSUED

    payment = receive(sub, held, f"{key}:pay", number, "BANK-1")
    sub.now = days()[1]
    with broken_off(
        money_buttons,
        "_run",
        lambda args, kwargs: args[1] == "billing.payment.bounce",
    ):
        reverse(sub, f"{key}:reverse", payment)
    _expect(_figures(sub, held, invoice, payment), "100000")
    _money_is(sub, "100000")
    assert receipts(sub) == 1
    assert _lines(sub, held, invoice, payment) == BACK


def before_backup(sub: Company, admin: TestClient, held: Held, state: State) -> None:
    """Variation 7 of the Sub, what the backup holds: the receipt, the first
    day's total, the read key."""
    key = f"walk:{held.run}"
    customer(sub, admin, held, key)
    invoice, number = invoiced(sub, held, key)
    payment = receive(sub, held, f"{key}:pay", number, "BANK-1")
    held.ids["invoice"], held.ids["payment"] = invoice, payment
    first_night(sub)
    state["read_key"] = road.made_key(sub.here, admin, road.ADMIN, right=READ_RIGHT)


def reverse_and_total(sub: Company, held: Held, state: State) -> None:
    """The bank sends the money back and the day is told. Run before the loss
    and again on the database that was put back."""
    invoice, payment = held.ids["invoice"], held.ids["payment"]
    _expect(_figures(sub, held, invoice, payment), "60000")
    _money_is(sub, "60000")
    sub.now = days()[1]
    reverse(sub, f"walk:{held.run}:reverse", payment)
    _expect(_figures(sub, held, invoice, payment), "100000")
    _money_is(sub, "100000")
    second_night(sub)


def says_its_restore(sub: Company, admin: TestClient, held: Held, state: State) -> None:
    """What a reader of the daily totals receives carries the restore mark, so
    that it learns of a restore. By the list's own address, with a read key."""
    key = road.made_key(sub.here, admin, road.ADMIN, right=READ_RIGHT)
    answer = sub.here.browser().get(
        "/api/v1/daily_totals/changes", headers={"X-Api-Key": key}
    )
    assert answer.status_code == 200, answer.status_code
    assert answer.headers.get(RESTORE_HEADER), "the list carries no restore mark"


def late_sale_and_receipt(sub: Company, held: Held, state: State) -> None:
    """After the books closed the month: a second invoice of 100,000 on the day
    of the first, and 30,000 received for it the next day, so that each is in a
    total of its own. By hand: owed 100,000 (the first, its receipt taken back)
    + 100,000 - 30,000 = 170,000; cash 30,000; revenue and VAT twice."""
    key = f"walk:{held.run}:late"
    sub.now = days()[0]
    draft(sub, held, key, "late", with_vat=True)
    invoice = issue(sub, held, key, "late")
    number, total, vat = invoice_of(sub, invoice)
    assert (total, vat) == (Decimal("100000.00"), Decimal("6976.74"))
    sub.now = days()[1]
    # a payment bounced on this account: one typed by hand says why it counts
    why = {"why": "Seen on the bank's own statement"}
    receive(sub, held, f"{key}:pay", number, "BANK-2", "30000", why)
    assert outstanding(sub, invoice) == 70000
    assert outstanding(sub, held.ids["invoice"]) == 100000
    assert receipts(sub) == 2
    found = told(sub)
    assert found == amounts(
        receivable="170000",
        cash="30000",
        revenue="-186046.52",
        output_tax_settled="-13953.48",
    ), found
    assert register(sub) == (Decimal("13953.48"), 2), register(sub)
    total_up(
        sub,
        datetime.now(UTC),
        [1, 2, 3, 4],
        figures=[1, 2, 3],
        owed="170000",
        vat="13953.48",
    )
    time.sleep(DEFAULT_SETTLE_HORIZON.total_seconds() + 5)


def confirm_restore(sub: Company, held: Held, state: State) -> None:
    confirm_after_restore(state["backup_at"])


def unauthorised(sub: Company, admin: TestClient, held: Held, state: State) -> None:
    """Variation 1, at steps 4, 5 and 7: who was given nothing does nothing, and
    the clerk doesn't take money back."""
    from tests.scenarios import reference_road
    from tests.scenarios.selling import _customer

    key = f"walk:{held.run}"
    customer(sub, admin, held, key)
    way_to_pay(sub, held, key)
    sub.now = days()[0]
    draft(sub, held, key, with_vat=True)
    hire(sub.here, admin, road.OUTSIDER)
    with forbidden("create"), sub.person(road.OUTSIDER) as ctx:
        _customer(ctx, held, f"{key}:nobody-customer", area=held.ids["area"])
    assert len(_customers(sub)) == 1

    class _Nobody:
        def acting(self, name: str, role: str) -> AbstractContextManager[ListContext]:
            return sub.person(road.OUTSIDER)

    with forbidden("issue"):
        issue(_Nobody(), held, f"{key}:nobody")
    assert history(sub) == [], "something was issued or paid"
    invoice = issue(sub, held, key)
    number = invoice_of(sub, invoice)[0]
    with forbidden("record_payment"):
        receive(_Nobody(), held, f"{key}:nobody-pay", number, "BANK-1")
    assert (receipts(sub), outstanding(sub, invoice)) == (0, 100000)
    _money_is(sub, "100000")
    assert _lines(sub, held, invoice) == ISSUED
    payment = receive(sub, held, f"{key}:pay", number, "BANK-1")
    with forbidden("bounced"), sub.acting(*CLERK) as ctx:
        reference_road.carry_out(
            ctx,
            reference_road.ConfirmedSettlement,
            "bounced",
            UUID(payment),
            key=f"{key}:clerk-reverse",
            values={"why": "Not mine to do"},
        )
    assert (receipts(sub), outstanding(sub, invoice)) == (1, 60000)
    _money_is(sub, "60000")
    assert _lines(sub, held, invoice, payment) == PAID


def missing_field(sub: Company, admin: TestClient, held: Held, state: State) -> None:
    """Variation 3: an invoice without a line (compulsory at issue) at step 4,
    a receipt without its bank reference at step 5, a reversal without its
    reason at step 7."""
    from dotmac_billing.invoice_draft import InvoiceDraft

    from tests.scenarios.journey import make

    key = f"walk:{held.run}"
    customer(sub, admin, held, key)
    invoice, number = invoiced(sub, held, key)
    before = _figures(sub, held, invoice)
    with sub.acting(*CLERK) as ctx:
        empty = make(
            ctx,
            held,
            f"{key}:empty",
            "empty",
            "invoice_draft",
            given={
                "billing_account_id": held.ids["account_of_customer"],
                "note": "Nothing on it",
                "invoice_date": "",
                "due_date": "",
                "series_code": "",
            },
            lines={"invoice_draft_line": []},
        )
    with pytest.raises(ActionRefused):
        issue(sub, held, key, "empty")
    with sub.acting(*ADMIN) as ctx:
        row = ctx.db.get(InvoiceDraft, UUID(empty))
        assert (str(row.status), row.invoice_id) == ("draft", None)
    assert _figures(sub, held, invoice) == before
    with pytest.raises(FieldErrors) as missing, sub.acting(*CLERK) as ctx:
        pressed_bare(
            ctx,
            "billing_account",
            "record_payment",
            held.ids["account_of_customer"],
            {
                "amount": "40000",
                "paid_on": ctx.now.date().isoformat(),
                "reference": "",
                "paid_into": "not known",
                "invoice_number": number,
            },
            key=f"{key}:pay",
        )
    assert set(missing.value.errors) == {"reference"}, missing.value.errors
    assert receipts(sub) == 0
    assert _figures(sub, held, invoice) == before
    _money_is(sub, "100000")
    assert _lines(sub, held, invoice) == ISSUED

    from dotmac_kernel.doctype import kind_of

    payment = receive(sub, held, f"{key}:pay-said", number, "BANK-1")
    paid = _figures(sub, held, invoice, payment)
    payments = kind_of(ConfirmedSettlement.__table__)
    assert payments is not None
    with pytest.raises(FieldErrors) as refused, sub.acting(*HEAD) as ctx:
        pressed_bare(
            ctx,
            payments.code,
            "bounced",
            payment,
            {"why": ""},
            key=f"{key}:no-reason",
        )
    assert set(refused.value.errors) == {"why"}, refused.value.errors
    assert _figures(sub, held, invoice, payment) == paid
    _money_is(sub, "60000")
    assert _lines(sub, held, invoice, payment) == PAID


def interrupted_receipt(
    sub: Company, admin: TestClient, held: Held, state: State
) -> None:
    """Variation 4a, at step 5: broken off after every write of the receipt's
    save, nothing is left; the press made again books it once."""
    key = f"walk:{held.run}"
    customer(sub, admin, held, key)
    invoice, number = invoiced(sub, held, key)
    with receipt_broken_off():
        payment = receive(sub, held, f"{key}:pay", number, "BANK-1")
    assert receipts(sub) == 1
    _expect(_figures(sub, held, invoice, payment), "60000")
    _money_is(sub, "60000")
    assert _lines(sub, held, invoice, payment) == PAID


def more_figures(sub: Company, admin: TestClient, held: Held, state: State) -> None:
    """Accounting added later, first half: the story up to the receipt, without
    books."""
    key = f"walk:{held.run}"
    customer(sub, admin, held, key)
    invoice, number = invoiced(sub, held, key)
    payment = receive(sub, held, f"{key}:pay", number, "BANK-1")
    _expect(_figures(sub, held, invoice, payment), "60000")
    held.ids["invoice"], held.ids["payment"] = invoice, payment
    held.ids["history"] = str(_figures(sub, held, invoice, payment)[3])
    # the administrator stays signed in over the upgrade
    state["cookies"] = dict(admin.cookies)


def accounting_added(sub: Company, held: Held, state: State) -> None:
    """Variation 6, second half, the same database upgraded. Nothing of Billing
    moves and nothing is booked by itself: the pack is applied again (the new
    module's rights), the books are opened, and "Book what was kept" on the
    month books the invoice and the receipt, once. Then the next sale and the
    reversal. By hand: the next sale adds 100,000 receivable, 93,023.26 revenue
    and 6,976.74 VAT; the reversal puts 40,000 back on the receivable and takes
    the cash away."""
    from dotmac_accounting.models import FiscalPeriod, JournalEntry, RefusedBooking

    from tests.scenarios.books import (
        ACCOUNTANT,
        book_sale_vat,
        open_account,
        open_books_hired,
    )
    from tests.scenarios.journey import carry_out

    invoice, payment = held.ids["invoice"], held.ids["payment"]
    before = _figures(sub, held, invoice, payment)
    _expect(before, "60000")
    assert before[3] == int(held.ids["history"])

    def entries() -> list:
        with sub.acting(*ADMIN) as ctx:
            return sorted(
                ctx.db.scalars(
                    select(JournalEntry.number).where(
                        JournalEntry.tenant_id == ctx.tenant_id
                    )
                ).all()
            )

    assert entries() == []
    here = sub.here
    admin = here.browser(state["cookies"])
    pack = "/admin/access/role-pack"
    applied = here.send(
        admin,
        here.open(admin, pack),
        pack,
        pressing="Apply",
        own_code=here.code(road.ADMIN),
    )
    assert applied.status_code == 303, "the pack was not applied again"
    key = f"walk:{held.run}"
    open_books_hired(sub, held, f"{key}:books")
    with sub.acting(*ACCOUNTANT) as ctx:
        open_account(ctx, held, "vat_due", "owed")
    with sub.acting(*HEAD) as ctx:
        book_sale_vat(ctx, held, "std", f"{key}:books")
    assert (entries(), balances(sub)) == ([], {}), "opening the books booked something"
    assert _figures(sub, held, invoice, payment) == before

    first = days()[0].date()
    with sub.acting(*HEAD) as ctx:
        month = ctx.db.scalars(
            select(FiscalPeriod.id).where(
                FiscalPeriod.tenant_id == ctx.tenant_id,
                FiscalPeriod.start_date <= first,
                FiscalPeriod.end_date >= first,
            )
        ).one()

    def book_what_was_kept(times: str) -> None:
        with sub.acting(*HEAD) as ctx:
            carry_out(
                ctx,
                FiscalPeriod,
                "book_kept",
                month,
                key=f"{key}:kept:{times}",
                values={"first_day": first.replace(day=1).isoformat()},
            )

    book_what_was_kept("once")
    kept = amounts(
        receivable="60000", cash="40000", revenue="-93023.26", vat_due="-6976.74"
    )
    assert balances(sub) == kept, balances(sub)
    booked = entries()
    book_what_was_kept("twice")
    assert (entries(), balances(sub)) == (booked, kept), "booked twice"
    assert _figures(sub, held, invoice, payment)[:3] == before[:3]

    sub.now = days()[1]
    draft(sub, held, key, "draft2", with_vat=True)
    second = issue(sub, held, key, "draft2")
    sold = amounts(
        receivable="160000", cash="40000", revenue="-186046.52", vat_due="-13953.48"
    )
    assert balances(sub) == sold, balances(sub)

    reverse(sub, f"{key}:reverse", payment)
    _expect(_figures(sub, held, invoice, payment), "100000")
    assert outstanding(sub, second) == 100000
    back = amounts(receivable="200000", revenue="-186046.52", vat_due="-13953.48")
    assert balances(sub) == back, balances(sub)

    # the month closed: nothing left unbooked, nothing moved by closing
    booked = entries()
    sub.now = None  # the month is over
    with sub.acting(*HEAD) as ctx:
        carry_out(ctx, FiscalPeriod, "close", month, key=f"{key}:close")
    with sub.acting(*ADMIN) as ctx:
        status = str(ctx.db.get(FiscalPeriod, month).status)
        kept_back = ctx.db.scalars(
            select(RefusedBooking.reason).where(
                RefusedBooking.tenant_id == ctx.tenant_id,
                RefusedBooking.settled_at.is_(None),
            )
        ).all()
    assert status.endswith("SOFT_CLOSED"), status
    assert not kept_back, kept_back
    assert (entries(), balances(sub)) == (booked, back)


def files(sub: Company, admin: TestClient, held: Held, state: State) -> None:
    """Variation 8: the customer and the receipt come in from files; customer,
    invoice and receipt go out by the lists' own export; reversed, and the rest
    of the story goes on with the imported records."""
    from dotmac_customers.models import CustomerAccount
    from dotmac_imports import pages
    from dotmac_imports.contracts import PromotionRefused

    from tests.scenarios import reference_files

    key = f"walk:{held.run}"
    hire(sub.here, admin, road.OUTSIDER)
    customer(sub, admin, held, key, how=from_file)
    invoice, number = invoiced(sub, held, key)
    clerk = reference_files.Loading(sub, road.CLERK)
    with sub.acting(*ADMIN) as ctx:
        held_by = ctx.db.get(CustomerAccount, UUID(held.ids["customer"]))
        row = {
            "account_number": held_by.account_number,
            "date": days()[0].date().isoformat(),
            "amount": "40000",
            "reference": "BANK-1",
            "invoice_number": number,
        }
    issued = _figures(sub, held, invoice)

    def nothing_came_in() -> None:
        assert receipts(sub) == 0
        assert _figures(sub, held, invoice) == issued
        assert _lines(sub, held, invoice) == ISSUED

    # the right: who was given nothing sends no file
    with _no_right_to_load():
        reference_files.Loading(sub, road.OUTSIDER).tried(
            reference_files.PAYMENTS, [row]
        )
    nothing_came_in()

    # a row without a compulsory field: said at the preview, nothing is left
    for name, reason in (
        ("reference", '"Reference" is blank'),
        ("amount", "a value is required"),
    ):
        bad = clerk.tried(reference_files.PAYMENTS, [{**row, name: ""}])
        assert clerk.figures(bad) == (0, 1, 0), (name, clerk.figures(bad))
        (said_why,) = clerk.reasons(bad)
        assert reason in said_why, (name, said_why)
        with pytest.raises(PromotionRefused, match=ONE_BAD_ROW):
            clerk.ask(pages.import_checked, bad)
        nothing_came_in()

    # preview, then the run
    good = clerk.tried(reference_files.PAYMENTS, [row])
    assert clerk.figures(good) == (1, 0, 0), clerk.figures(good)
    nothing_came_in()
    clerk.load(good)
    with sub.acting(*ADMIN) as ctx:
        payment = str(
            ctx.db.scalars(
                select(ConfirmedSettlement.id).where(
                    ConfirmedSettlement.tenant_id == ctx.tenant_id,
                    ConfirmedSettlement.source_settlement_key == "BANK-1",
                )
            ).one()
        )
    paid = _figures(sub, held, invoice, payment)
    _expect(paid, "60000")
    _money_is(sub, "60000")
    imported = sorted([*ISSUED, *RECEIVED])
    assert receipts(sub) == 1
    assert _lines(sub, held, invoice, payment) == imported

    # the same file again changes nothing
    again = clerk.tried(reference_files.PAYMENTS, [row])
    assert clerk.figures(again) == (0, 0, 1), clerk.figures(again)
    clerk.load(again)
    assert receipts(sub) == 1
    assert _figures(sub, held, invoice, payment) == paid
    assert _lines(sub, held, invoice, payment) == imported

    # out again, with the amounts the screen shows
    ((_, name, account_number),) = _customers(sub)
    (out_customer,) = reference_files.downloaded(admin, "customers.list")
    assert (out_customer["Name"], out_customer["Account number"]) == (
        name,
        account_number,
    )

    def invoice_out(paid_: str, owing: str) -> None:
        (out,) = reference_files.downloaded(admin, "billing.invoice")
        assert (out["Number"], out["Currency"]) == (number, "NGN")
        money = reference_files.money
        assert (money(out["Total"]), money(out["Paid"])) == (100000, money(paid_))
        assert money(out["Still to pay"]) == outstanding(sub, invoice) == money(owing)

    invoice_out("40000", "60000")
    (out,) = reference_files.downloaded(admin, "billing.payment")
    assert (out["Reference"], out["Currency"]) == ("BANK-1", "NGN")
    assert reference_files.money(out["Amount"]) == 40000

    first_night(sub)
    sub.now = days()[1]
    reverse(sub, f"{key}:reverse", payment)
    _expect(_figures(sub, held, invoice, payment), "100000")
    assert _lines(sub, held, invoice, payment) == sorted([*imported, *REVERSED])
    _money_is(sub, "100000")
    invoice_out("0", "100000")
    second_night(sub)
    state["read_key"] = road.made_key(sub.here, admin, road.ADMIN, right=READ_RIGHT)


PHASES = {
    one.__name__: one
    for one in (
        story,
        files,
        interrupted_issue_and_reversal,
        before_backup,
        says_its_restore,
        unauthorised,
        missing_field,
        interrupted_receipt,
        more_figures,
    )
}


#: On an installation that is there already; nobody signs in first.
LATER = {
    one.__name__: one
    for one in (
        switch_off,
        reverse_and_total,
        late_sale_and_receipt,
        confirm_restore,
        accounting_added,
    )
}


class _Dropping:
    """The application, whose next answer to a list is lost on the way where the
    flag file is there: the list was read and sent, the answer never arrives."""

    def __init__(self, app: Any, flag: Path) -> None:
        self.app, self.flag = app, flag

    async def __call__(self, scope: Any, receive_: Any, send: Any) -> None:
        if scope["type"] != "http" or not self.flag.exists():
            return await self.app(scope, receive_, send)
        self.flag.unlink()

        async def lost(message: Any) -> None:
            if message["type"] == "http.response.body":
                raise ConnectionError("the answer is lost")
            await send(message)

        await self.app(scope, receive_, lost)


def serve(port_file: Path) -> None:
    """The application on this computer, until the input closes."""
    import uvicorn

    server = uvicorn.Server(
        uvicorn.Config(
            _Dropping(_app(), port_file.with_suffix(".drop")),
            host="127.0.0.1",
            port=int(os.environ.get("REFERENCE_PORT", "0")),
            log_level="warning",
        )
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        assert thread.is_alive(), "the application did not start"
        time.sleep(0.05)
    port = server.servers[0].sockets[0].getsockname()[1]
    port_file.write_text(str(port))
    sys.stdin.read()
    server.should_exit = True
    thread.join(10)


def main(phase: str, path: str, port_file: str = "") -> None:
    if phase == "serve":
        return serve(Path(port_file))
    file = Path(path)
    state: State = (
        json.loads(file.read_text())
        if file.exists()
        else {"seconds": {}, "recovery": {}, "ids": {}}
    )
    if phase == "make":
        state["link"] = road.first_administrator(f"{_assembly()}:assembly")
    else:
        here = road.Installation(state, _app())
        held = Held(ids=state["ids"])
        state.setdefault("run", held.run)
        held.run = state["run"]
        if off := state.get("off"):
            from dotmac_kernel import module_choice

            assert module_choice.applied_off() == {off}
        try:
            if phase in LATER:
                LATER[phase](Company(here), held, state)
            else:
                admin, sub = move_in(
                    here,
                    state["link"],
                    ("receivables_clerk", "head_of_finance")
                    + (("accountant",) if phase == "more_figures" else ()),
                )
                PHASES[phase](sub, admin, held, state)
        finally:
            here.running.__exit__(None, None, None)
    file.write_text(json.dumps(state))


if __name__ == "__main__":
    main(*sys.argv[1:])
