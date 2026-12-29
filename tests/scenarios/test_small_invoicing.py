"""The small invoicing application (FC01): billing, customers, numbering and
papers, with no Money Flows, no Payments, no Banking and no ledger.

The reference transaction (``reference_road``) for a customer who pays after
use, on the small application. The application is the composed one with every module
outside FC01 switched off; who is hired, and the company's own details, are set
up before that.

By hand: 100,000 less 40,000 is 60,000; reversed, 100,000 again; a credit of
10,000 leaves 90,000. With VAT at 7.5% in a price of 100,000: 6,976.74.
Beside it, one module added at a time: Imports for the file road of the same
reference, Banking for a named account, Payments for "online". Banking and
Payments together are not walked. Two at once: its own file.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from dotmac_billing import money_buttons, service
from dotmac_billing.by_hand import unused_money
from dotmac_billing.invoice_draft import NOT_COVERED
from dotmac_billing.invoice_setup import (
    SETUP_CHANGE,
    SETUP_READ,
    InvoicePayment,
)
from dotmac_billing.models import (
    BillingAccount,
    BillingDocument,
    ConfirmedSettlement,
)
from dotmac_billing.payment_import import PAYMENT_KIND
from dotmac_connector_paystack.checkout import PaystackCheckoutConnector
from dotmac_customers.models import CustomerAccount
from dotmac_imports import RowRejected
from dotmac_imports.kinds import ImportRecord, KindContext
from dotmac_integration import checks, connector_source, payments, tasks
from dotmac_integration.discovery import ConnectorRegistry
from dotmac_kernel.action_preview import PreviewAsked, asking
from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import install_contributions, loaded_modules
from dotmac_kernel.list_action import (
    ActionForbidden,
    ActionNotFound,
    run_action,
)
from dotmac_kernel.lists import ActionRefused, FieldErrors, ListContext
from dotmac_kernel.testing.commands import planted
from dotmac_kernel.testing.kind_conformance import World
from dotmac_money_flows.provider_money import INTENT_CAPABILITY
from dotmac_template_studio.models import NoticeMessage
from sqlalchemy import select

from app.example.main import app as web
from tests.composition_declared import SMALL
from tests.scenarios.bank_offered import offer_the_bank
from tests.scenarios.books import open_books_hired
from tests.scenarios.invoiced import _tax
from tests.scenarios.journey import Held, act, broken_off, kind, make
from tests.scenarios.people import FIRST_ADMINISTRATOR, Cast, balance
from tests.scenarios.reference_road import (
    CLERK,
    HEAD,
    company_and_clerk,
    credit,
    credit_note,
    customer_after_use,
    draft,
    invoice_of,
    issue,
    outstanding,
    receipts,
    receive,
    reverse,
    said,
    way_to_pay,
)
from tests.scenarios.roles import SETUP
from tests.scenarios.test_online_payment import _API_KEY, _connect

CONFIGURATION = "FC01"

#: What stays on in every small application, and what FC01 pulls in.
_STAYS = frozenset(
    {
        "audit_history",
        "brand_profiles",
        "comms_operations",
        "company_calendar",
        "custom_fields",
        "durable_timers",
        "example_issued",
        "files",
        "licensing",
        "parties",
        "party",
        "place",
        "rbac",
        "records",
        "reference_settings",
        "region",
        "settings_admin",
        "staff_workspace",
        "tenants",
        "web",
    }
)
_FC01 = frozenset(SMALL["FC01-invoicing"]) | _STAYS
#: Never on in these walks unless a walk adds it.
_NOT_HERE = ("money_flows", "payments", "banking", "accounting", "tax", "imports")


@contextmanager
def small(*added: str) -> Iterator[None]:
    """FC01, with ``added``: every other module switched off, links with them."""
    registry = web.state.module_registry
    released = frozenset(web.state.assembly_spec.disabled_modules)
    keep = _FC01 | set(added)
    off = {
        m.code
        for m in registry.startup_order()
        if m.code not in keep and not getattr(m, "joins", ())
    }
    install_contributions(registry.contributions, released | off)
    try:
        running = loaded_modules().codes
        assert not running & (set(_NOT_HERE) - set(added))
        yield
    finally:
        install_contributions(registry.contributions, released)


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _press(
    ctx: ListContext,
    code: str,
    action: str,
    record_id: str,
    values: dict[str, str],
    key: str,
) -> None:
    """The action's own road, without the walk's look at what the form draws: for
    a press that must be refused."""
    spec = kind(code).kind.declared.spec
    version = spec.version
    seen = (
        None
        if version is None or version.read is None
        else version.read(ctx, record_id)
    )
    run_action(ctx, spec, action, record_id, values, seen, key=key)


def _refused(call) -> str:  # type: ignore[no-untyped-def]
    """The press's one refusal, by its code."""
    with pytest.raises(ActionRefused) as got:
        call()
    return got.value.reason


def _sentence(call) -> str:  # type: ignore[no-untyped-def]
    """The press's one refusal in its owner's sentence."""
    with pytest.raises(ActionRefused) as got:
        call()
    assert got.value.reason == "lists.refused.said"
    assert got.value.word is not None
    return got.value.word.default


_REFERENCE_USED = "billing.money.reference_used"
_NO_WAY = "billing.invoice_draft.payment_instructions_unset"
_ALREADY = "A payment with this reference is already in: 40,000.00 NGN, "


def _history(cast: Cast, **named: str) -> list[tuple[str, str]]:
    """Sorted (what was done, on which record) of the lines of the money
    commands and buttons; a record not in ``named`` is "another"."""
    names = {value: name for name, value in named.items()}
    commands = (
        "billing.invoice.issue",
        "billing.invoice.credit",
        "billing.payment.receive",
        "billing.payment.spread",
        "billing.payment.bounce",
    )
    with cast.acting(*HEAD) as ctx:
        rows = ctx.db.execute(
            select(AuditEvent.action, AuditEvent.details, AuditEvent.entity_id).where(
                AuditEvent.tenant_id == ctx.tenant_id,
                AuditEvent.action.in_((*commands, "list.action")),
            )
        ).all()
    found = []
    for action, details, record in rows:
        if action == "list.action":
            action = (details or {}).get("action")
            if action not in ("record_payment", "bounced", "credit"):
                continue
        found.append((action, names.get(record, "another")))
    return sorted(found)


_ISSUED = [("billing.invoice.issue", "invoice")]
_PAID = [
    *_ISSUED,
    ("billing.payment.receive", "payment"),
    ("billing.payment.spread", "another"),
    ("record_payment", "account"),
]
_BACK = [*_PAID, ("billing.payment.bounce", "another"), ("bounced", "payment")]
_CREDITED = [*_BACK, ("billing.invoice.credit", "invoice"), ("credit", "invoice")]


def _paid_in(cast: Cast) -> list[tuple[str, str, Decimal, str]]:
    """(road, reference, amount, currency) of every payment."""
    seen = ConfirmedSettlement
    with cast.acting(*CLERK) as ctx:
        rows = ctx.db.execute(
            select(
                seen.source_system,
                seen.source_settlement_key,
                seen.amount,
                seen.currency,
            )
            .where(seen.tenant_id == ctx.tenant_id)
            .order_by(seen.source_settlement_key)
        ).all()
    return [tuple(row) for row in rows]


def _money_held(cast: Cast, held: Held) -> tuple[Decimal, Decimal]:
    """(unused money, owed) on the customer's account."""
    with cast.acting(*CLERK) as ctx:
        scope = TenantScope(ctx.tenant_id)
        account = ctx.db.get(BillingAccount, UUID(held.ids["account_of_customer"]))
        owed = service.rebuild_receivable_position(
            ctx.db,
            scope=scope,
            billing_account_id=account.id,
            currency=account.currency,
            minor_units=account.minor_units,
        ).collectible_receivable
        return unused_money(ctx.db, scope, account), owed


def _method(cast: Cast, invoice_id: str) -> str:
    with cast.acting(*CLERK) as ctx:
        row = ctx.db.get(BillingDocument, UUID(invoice_id))
        return row.payment_instructions["method_code"]


def _way(cast: Cast, held: Held) -> tuple[object, ...]:
    """What the way to pay holds, and how many times its change was noted."""
    with cast.acting(*HEAD) as ctx:
        row = ctx.db.get(InvoicePayment, UUID(held.ids["way_to_pay"]))
        noted = ctx.db.scalars(
            select(AuditEvent.id).where(
                AuditEvent.tenant_id == ctx.tenant_id,
                AuditEvent.action == "billing.payment_details.changed",
            )
        ).all()
        return (
            row.account_code,
            row.cash,
            row.bank_name,
            row.account_name,
            row.account_number,
            len(noted),
        )


def _cash(cast: Cast, held: Held, key: str) -> None:
    with cast.acting(*HEAD) as ctx:
        act(
            ctx,
            held,
            key,
            "way_to_pay",
            "invoice_payment",
            "pay_in_cash",
            values={"why": "Cash from now"},
        )


def _ready(cast: Cast, held: Held, key: str) -> None:
    """A customer who pays after use, VAT said to be none, bank details typed."""
    customer_after_use(cast, held, key)
    with cast.acting(*HEAD) as ctx:
        said(ctx, "billing", "company_charges_vat", "false")
    way_to_pay(cast, held, key)


def test_the_reference_transaction_with_vat(cast: Cast) -> None:
    """His step 4: an invoice of 100,000 including tax, Tax beside FC01.

    VAT 7.5% inside 100,000: 6,976.74, net 93,023.26. VAT is owed from the
    invoice, so the receipt, the repeat and the reversal move none of it; the
    credit of 10,000 takes 697.67 VAT and 9,302.33 net back.
    """
    held = Held()
    key = f"walk:{held.run}"
    company_and_clerk(cast)
    with small("tax"):
        customer_after_use(cast, held, key)
        with cast.acting(*HEAD) as ctx:
            _tax(ctx, held, key, inclusive=True)
        way_to_pay(cast, held, key)
        draft(cast, held, key, with_vat=True)
        invoice = issue(cast, held, key)
        number, total, vat = invoice_of(cast, invoice)
        assert (total, vat) == (Decimal("100000.00"), Decimal("6976.74"))
        assert total - vat == Decimal("93023.26")
        assert outstanding(cast, invoice) == 100000

        account = held.ids["account_of_customer"]
        assert _history(cast, invoice=invoice, account=account) == _ISSUED

        payment = receive(cast, held, f"{key}:pay", number, "BANK-1")
        names = {"invoice": invoice, "account": account, "payment": payment}
        assert outstanding(cast, invoice) == Decimal("60000.00")
        assert _history(cast, **names) == sorted(_PAID)
        # the same press with its own key again: the first answer, nothing new
        assert receive(cast, held, f"{key}:pay", number, "BANK-1") == payment
        # a fresh press with the same bank reference
        assert (
            _refused(lambda: receive(cast, held, f"{key}:pay-again", number, "BANK-1"))
            == _REFERENCE_USED
        )
        assert outstanding(cast, invoice) == Decimal("60000.00")
        assert _paid_in(cast) == [("by_hand", "BANK-1", Decimal("40000.00"), "NGN")]
        assert _history(cast, **names) == sorted(_PAID)
        assert invoice_of(cast, invoice)[2] == Decimal("6976.74")

        reverse(cast, f"{key}:reverse", payment)
        assert outstanding(cast, invoice) == Decimal("100000.00")
        assert invoice_of(cast, invoice)[2] == Decimal("6976.74")
        assert _history(cast, **names) == sorted(_BACK)

        credit(cast, HEAD, f"{key}:credit", invoice)
        assert outstanding(cast, invoice) == Decimal("90000.00")
        assert _history(cast, **names) == sorted(_CREDITED)
        total, vat = credit_note(cast, invoice)
        assert (total, vat) == (Decimal("10000.00"), Decimal("697.67"))
        assert total - vat == Decimal("9302.33")


def test_the_reference_transaction_with_vat_switched_off(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    company_and_clerk(cast)
    with small():
        customer_after_use(cast, held, key)
        # VAT not answered: never silently without tax
        draft(cast, held, key, "refused")
        assert (
            _refused(lambda: issue(cast, held, key, "refused"))
            == "billing.invoice_draft.no_tax"
        )
        with cast.acting(*HEAD) as ctx:
            said(ctx, "billing", "company_charges_vat", "false")
        held.sent.clear()
        draft(cast, held, key)
        # no way to pay: nothing says "online" where no Payments runs
        assert _refused(lambda: issue(cast, held, key)) == _NO_WAY
        way_to_pay(cast, held, key)
        with cast.acting(*HEAD) as ctx:
            changed = ctx.db.scalars(
                select(AuditEvent).where(
                    AuditEvent.tenant_id == ctx.tenant_id,
                    AuditEvent.action == "billing.payment_details.changed",
                )
            ).one()
            assert changed.details["new"] == "6789", "a full number in the history"
        held.sent.clear()
        invoice = issue(cast, held, key)
        number, total, vat = invoice_of(cast, invoice)
        assert (total, vat) == (Decimal(100000), Decimal(0))
        with cast.acting(*CLERK) as ctx:
            paid = ctx.db.get(BillingDocument, UUID(invoice)).payment_instructions
            assert paid["method_code"] == "bank_transfer"
            assert paid["account_reference"] == "0123456789"
        assert outstanding(cast, invoice) == 100000

        payment = receive(cast, held, f"{key}:pay", number, "BANK-1")
        names = {
            "invoice": invoice,
            "account": held.ids["account_of_customer"],
            "payment": payment,
        }
        assert outstanding(cast, invoice) == Decimal("60000.00")
        assert receive(cast, held, f"{key}:pay", number, "BANK-1") == payment
        assert (
            _refused(lambda: receive(cast, held, f"{key}:pay-again", number, "BANK-1"))
            == _REFERENCE_USED
        )
        assert outstanding(cast, invoice) == Decimal("60000.00")
        assert receipts(cast) == 1
        assert _history(cast, **names) == sorted(_PAID)

        reverse(cast, f"{key}:reverse", payment)
        assert outstanding(cast, invoice) == Decimal("100000.00")
        assert _history(cast, **names) == sorted(_BACK)

        credit(cast, HEAD, f"{key}:credit", invoice)
        assert outstanding(cast, invoice) == Decimal("90000.00")
        assert credit_note(cast, invoice) == (Decimal("10000.00"), Decimal("0.00"))
        assert _history(cast, **names) == sorted(_CREDITED)


def test_who_may_not_and_what_is_missing(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    company_and_clerk(cast)
    with small():
        _ready(cast, held, key)
        draft(cast, held, key)
        invoice = issue(cast, held, key)
        number, _, _ = invoice_of(cast, invoice)
        draft(cast, held, key, "second")
        stored = _way(cast, held)
        typed = {
            "new_bank": "Another Bank",
            "new_name": "Somebody",
            "new_number": "9999999999",
            "why": "Mine now",
        }
        money = {
            "amount": "40000",
            "paid_on": datetime.now(UTC).date().isoformat(),
            "reference": "BANK-9",
            "paid_into": "not known",
            "invoice_number": number,
        }
        record = held.ids["way_to_pay"]
        account = held.ids["account_of_customer"]
        for who, kind_code, action, record_id, values in (
            (
                CLERK,
                "billing_invoice",
                "credit",
                invoice,
                {"amount": "10000", "why": "Not mine to give"},
            ),
            (CLERK, "invoice_payment", "pay_in_cash", record, {"why": "Mine now"}),
            (CLERK, "invoice_payment", "set_bank_details", record, typed),
            (
                CLERK,
                "invoice_payment",
                "choose_account",
                record,
                {"new_account": "main", "why": "Mine now"},
            ),
            # staff without any billing right
            (None, "invoice_draft", "issue", held.ids["second"], {}),
            (None, "billing_account", "record_payment", account, money),
        ):
            signed = (
                cast.acting(*who)
                if who
                else cast.staff("nobody", frozenset({"customers.read"}))
            )
            with pytest.raises(ActionForbidden) as refused, signed as ctx:
                _press(ctx, kind_code, action, record_id, values, f"{key}:{action}")
            assert str(refused.value) == action
        assert _way(cast, held) == stored

        with pytest.raises(FieldErrors) as missing, cast.acting(*CLERK) as ctx:
            _press(
                ctx,
                "billing_account",
                "record_payment",
                account,
                {name: said for name, said in money.items() if name != "reference"},
                f"{key}:no-reference",
            )
        assert set(missing.value.errors) == {"reference"}
        assert outstanding(cast, invoice) == 100000
        assert receipts(cast) == 0


def test_an_interrupted_receipt_leaves_nothing(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    company_and_clerk(cast)
    with small():
        _ready(cast, held, key)
        draft(cast, held, key)
        invoice = issue(cast, held, key)
        number, _, _ = invoice_of(cast, invoice)
        with broken_off(money_buttons, "receive_by_hand", lambda args, kwargs: True):
            receive(cast, held, f"{key}:pay", number, "BANK-1")
        assert outstanding(cast, invoice) == 60000
        assert receipts(cast) == 1


def test_another_installation_is_not_known(
    cast: Cast, world: World, database: dict[str, str]
) -> None:
    held, theirs = Held(), Held()
    company_and_clerk(cast)
    other = Cast(
        replace(
            world,
            organisation=world.other_organisation,
            other_organisation=world.organisation,
        ),
        database,
    )
    try:
        company_and_clerk(other)
        with small():
            _ready(other, theirs, f"walk:{theirs.run}")
            draft(other, theirs, f"walk:{theirs.run}")
            their_invoice = issue(other, theirs, f"walk:{theirs.run}")
            with cast.acting(*HEAD) as ctx:
                assert ctx.db.get(BillingDocument, UUID(their_invoice)) is None
            with pytest.raises(ActionNotFound), cast.acting(*HEAD) as ctx:
                run_action(
                    ctx,
                    kind("billing_invoice").kind.declared.spec,
                    "credit",
                    their_invoice,
                    {"amount": "10000", "why": "Not ours"},
                    "1",
                    key=f"walk:{held.run}:credit",
                )
            assert outstanding(other, their_invoice) == 100000
    finally:
        other.close()


def test_the_same_with_a_local_ledger(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    company_and_clerk(cast)
    open_books_hired(cast, held, f"{key}:books")
    with small("accounting"):
        _ready(cast, held, key)
        draft(cast, held, key)
        invoice = issue(cast, held, key)
        number, _, _ = invoice_of(cast, invoice)
        receive(cast, held, f"{key}:pay", number, "BANK-1")
        assert outstanding(cast, invoice) == 60000
        with cast.staff("finance", frozenset({"accounting.journal.read"})) as ctx:
            assert balance(ctx, held.ids["account:receivable"]) == 60000


def test_money_flows_added_later_keeps_the_draft_and_the_numbers(
    cast: Cast,
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    company_and_clerk(cast)
    with small():
        _ready(cast, held, key)
        draft(cast, held, key, "first")
        first = issue(cast, held, key, "first")
        draft(cast, held, key)
        draft_id = held.ids["draft"]
        number_before, _, _ = invoice_of(cast, first)
    with small("money_flows", "payments"):
        invoice = issue(cast, held, key)
        number, total, _ = invoice_of(cast, invoice)
        assert held.ids["draft"] == draft_id and total == 100000
        # the same series goes on: no number twice and none left out
        prefix, _, last = number_before.rpartition("-")
        assert number.rpartition("-")[0] == prefix
        assert int(number.rpartition("-")[2]) == int(last) + 1
        assert invoice_of(cast, first)[0] == number_before


def test_typed_bank_details_are_saved_and_a_changed_answer_saves_nothing(
    cast: Cast,
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    company_and_clerk(cast)
    with small():
        way_to_pay(cast, held, f"{key}:first")
        spec = kind("invoice_payment").kind.declared.spec
        record = held.ids["way_to_pay"]

        def press(number: str, seal: str, again: str) -> None:
            with cast.acting(*HEAD) as ctx, asking(seal):
                run_action(
                    ctx,
                    spec,
                    "set_bank_details",
                    record,
                    {
                        "new_bank": "Made-up Bank",
                        "new_name": "Made-up Company",
                        "new_number": number,
                        "why": "A new account",
                    },
                    "1",
                    key=f"{key}:{again}",
                )

        def stored() -> str | None:
            with cast.acting(*HEAD) as ctx:
                row = ctx.db.get(InvoicePayment, UUID(record))
                assert row is not None
                return row.account_number

        assert stored() == "0123456789"
        with pytest.raises(PreviewAsked) as shown:
            press("2222222222", "", "shown")
        seal = shown.value.preview.seal
        press("2222222222", seal, "saved")
        assert stored() == "2222222222"
        # the answer shown says "from 2222222222": what was seen before is old
        with pytest.raises(PreviewAsked) as stale:
            press("2222222222", seal, "stale")
        assert stale.value.differs
        assert stored() == "2222222222"


def test_where_customers_pay_changes_by_one_road(cast: Cast) -> None:
    """Said to be cash only after the answer was shown, the history naming old
    and new; who may only set up invoices changes nothing of it."""
    held = Held()
    key = f"walk:{held.run}"
    company_and_clerk(cast)
    with small():
        way_to_pay(cast, held, key)
        record = held.ids["way_to_pay"]
        setup_only = frozenset({SETUP_READ, SETUP_CHANGE})
        with (
            pytest.raises(ActionForbidden, match=r"^pay_in_cash$"),
            cast.staff("setup", setup_only) as ctx,
        ):
            _press(ctx, "invoice_payment", "pay_in_cash", record, {"why": "x"}, "a")
        with (
            pytest.raises(ActionNotFound, match=r"^change$"),
            cast.acting(*HEAD) as ctx,
        ):
            _press(ctx, "invoice_payment", "change", record, {}, f"{key}:change")
        # no module offers accounts: none can be named
        with (
            pytest.raises(ActionForbidden, match=r"^choose_account$"),
            cast.acting(*HEAD) as ctx,
        ):
            _press(
                ctx,
                "invoice_payment",
                "choose_account",
                record,
                {"new_account": "main", "why": "x"},
                f"{key}:choose",
            )

        def press(seal: str, again: str) -> None:
            with cast.acting(*HEAD) as ctx, asking(seal):
                _press(
                    ctx,
                    "invoice_payment",
                    "pay_in_cash",
                    record,
                    {"why": "Cash from now"},
                    f"{key}:{again}",
                )

        with pytest.raises(PreviewAsked) as shown:
            press("", "cash-shown")
        press(shown.value.preview.seal, "cash")
        with cast.acting(*HEAD) as ctx:
            row = ctx.db.get(InvoicePayment, UUID(record))
            assert row is not None
            assert row.cash and row.account_number is None
            said_so = ctx.db.scalars(
                select(AuditEvent).where(
                    AuditEvent.tenant_id == ctx.tenant_id,
                    AuditEvent.action == "billing.payment_details.changed",
                )
            ).all()
            assert sorted((e.details["old"], e.details["new"]) for e in said_so) == [
                ("", "6789"),
                ("6789", "cash"),
            ]


def test_customer_service_does_not_open_ways_to_pay(cast: Cast) -> None:
    company_and_clerk(cast)
    for who in (("care", "agent"), ("care lead", "supervisor")):
        with small(), cast.acting(*who) as ctx:
            assert not ctx.can(SETUP_READ)


def test_online_is_said_only_where_a_payment_can_be_made(cast: Cast) -> None:
    """Payments and Money Flows run and no provider is connected: after use the
    invoice is refused, not sent out saying "online"."""
    held = Held()
    key = f"walk:{held.run}"
    company_and_clerk(cast)
    with small("money_flows", "payments"):
        customer_after_use(cast, held, key)
        with cast.acting(*HEAD) as ctx:
            said(ctx, "billing", "company_charges_vat", "false")
            make(
                ctx,
                held,
                f"{key}:way",
                "way_to_pay",
                "invoice_payment",
                given={"currency_code": "NGN"},
            )
        draft(cast, held, key)
        assert _refused(lambda: issue(cast, held, key)) == _NO_WAY


def test_the_administrators_are_told_where_customers_now_pay(cast: Cast) -> None:
    """Everybody who holds the right, on the screen and by e-mail; the message
    says the end of the number and never the whole of it."""
    held = Held()
    key = f"walk:{held.run}"
    company_and_clerk(cast)
    with small():
        way_to_pay(cast, held, key)
        with cast.acting(*HEAD) as ctx:
            sent = ctx.db.scalars(
                select(NoticeMessage).where(
                    NoticeMessage.tenant_id == ctx.tenant_id,
                    NoticeMessage.notice_code == "billing.payment_details_changed",
                )
            ).all()
            told = {
                cast.person(name)
                for name in (HEAD[0], "administrator", FIRST_ADMINISTRATOR)
            }
            for channel in ("screen", "email"):
                found = [m.party_id for m in sent if m.channel == channel]
                assert sorted(found) == sorted(told), channel
            body = next(m.body for m in sent if m.channel == "screen")
            assert "Before: none; now: 6789." in body
            assert "Reason: Where customers pay us." in body
            assert "0123456789" not in body


def test_a_customer_who_pays_ahead_is_never_in_debt(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    company_and_clerk(cast)
    with small():
        customer_after_use(cast, held, key, contract="prepaid")
        with cast.acting(*HEAD) as ctx:
            said(ctx, "billing", "company_charges_vat", "false")
        draft(cast, held, key)
        uncovered = NOT_COVERED.message_id
        assert _refused(lambda: issue(cast, held, key)) == uncovered
        assert _money_held(cast, held) == (Decimal(0), Decimal(0))

        receive(cast, held, f"{key}:part", "", "AHEAD-1")
        assert _money_held(cast, held) == (Decimal("40000.00"), Decimal(0))
        assert _refused(lambda: issue(cast, held, key)) == uncovered
        assert _money_held(cast, held) == (Decimal("40000.00"), Decimal(0))

        receive(cast, held, f"{key}:rest", "", "AHEAD-2", "60000")
        invoice = issue(cast, held, key)
        assert outstanding(cast, invoice) == 0
        assert _method(cast, invoice) == "balance"
        assert _money_held(cast, held) == (Decimal(0), Decimal(0))


def test_a_receipt_larger_than_the_invoice_keeps_the_rest(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    company_and_clerk(cast)
    with small():
        _ready(cast, held, key)
        draft(cast, held, key)
        invoice = issue(cast, held, key)
        number, _, _ = invoice_of(cast, invoice)
        receive(cast, held, f"{key}:pay", number, "BANK-1", "150000")
        assert outstanding(cast, invoice) == 0
        assert _money_held(cast, held) == (Decimal("50000.00"), Decimal(0))
        assert _paid_in(cast) == [("by_hand", "BANK-1", Decimal("150000.00"), "NGN")]


def _file_row(cast: Cast, held: Held, run: UUID, **given: str) -> None:
    """One row of a payments file, by the write the import engine calls."""
    with cast.acting(*CLERK) as ctx:
        number = ctx.db.scalar(
            select(CustomerAccount.account_number)
            .join(BillingAccount, BillingAccount.customer_id == CustomerAccount.id)
            .where(BillingAccount.id == UUID(held.ids["account_of_customer"]))
        )
        row = {
            "account_number": number,
            "date": datetime.now(UTC).date().isoformat(),
            **given,
        }
        PAYMENT_KIND.write(
            KindContext(
                db=ctx.db,
                tenant_id=ctx.tenant_id,
                actor_id=UUID(ctx.actor_id),
                run_id=run,
                destination="",
                sheet="",
                choices={},
            ),
            ImportRecord(rows=(row,), row_numbers=(1,)),
        )


@pytest.mark.parametrize("first", ["typed", "imported"])
def test_one_reference_with_another_amount_stops_the_second(
    cast: Cast, first: str
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    company_and_clerk(cast)
    with small("imports"):
        _ready(cast, held, key)
        run = uuid4()
        there = {"amount": "45000", "reference": "BANK-1"}
        if first == "typed":
            receive(cast, held, f"{key}:pay", "", "BANK-1")
            with pytest.raises(RowRejected) as refused:
                _file_row(cast, held, run, **there)
            sentence = refused.value.issue.message
        else:
            _file_row(cast, held, run, amount="40000", reference="BANK-1")
            sentence = _sentence(
                lambda: receive(cast, held, f"{key}:pay", "", "BANK-1", "45000")
            )
        assert sentence.startswith(_ALREADY), sentence
        assert receipts(cast) == 1
        assert _money_held(cast, held) == (Decimal("40000.00"), Decimal(0))

        # said to be another payment, with a reason: it goes through
        why = {"another_payment": "A second transfer"}
        if first == "typed":
            _file_row(cast, held, run, **there, **why)
        else:
            receive(cast, held, f"{key}:other", "", "BANK-1", "45000", said=why)
        assert receipts(cast) == 2
        assert _money_held(cast, held) == (Decimal("85000.00"), Decimal(0))


def test_the_bank_account_is_chosen_and_changed(cast: Cast) -> None:
    """With Banking beside: an account of the company is named, then cash, then
    none. An invoice keeps what it said the day it was issued."""
    held = Held()
    key = f"walk:{held.run}"
    company_and_clerk(cast)
    with small("banking"):
        customer_after_use(cast, held, key)
        with cast.acting(*HEAD) as ctx:
            said(ctx, "billing", "company_charges_vat", "false")
        held.ids["account:cash"] = ""  # no ledger here
        bank = offer_the_bank(cast, held, f"{key}:bank")
        with cast.acting(*HEAD) as ctx:
            code = ctx.db.get(kind("bank_account").model, bank).account_code
            make(
                ctx,
                held,
                f"{key}:way",
                "way_to_pay",
                "invoice_payment",
                given={"currency_code": "NGN"},
            )

        def choose(account: str, again: str) -> None:
            with cast.acting(*HEAD) as ctx:
                act(
                    ctx,
                    held,
                    f"{key}:{again}",
                    "way_to_pay",
                    "invoice_payment",
                    "choose_account",
                    values={"new_account": account, "why": "Where to pay"},
                )

        choose(code, "choose")
        assert _way(cast, held) == (code, False, None, None, None, 1)
        with (
            pytest.raises(ActionForbidden, match=r"^choose_account$"),
            cast.acting(*CLERK) as ctx,
        ):
            _press(
                ctx,
                "invoice_payment",
                "choose_account",
                held.ids["way_to_pay"],
                {"new_account": "", "why": "Mine now"},
                f"{key}:clerk",
            )
        with (
            pytest.raises(ActionForbidden, match=r"^set_bank_details$"),
            cast.acting(*HEAD) as ctx,
        ):
            _press(
                ctx,
                "invoice_payment",
                "set_bank_details",
                held.ids["way_to_pay"],
                {},
                f"{key}:typed",
            )
        assert _way(cast, held) == (code, False, None, None, None, 1)

        draft(cast, held, key, "first")
        first = issue(cast, held, key, "first")
        with cast.acting(*CLERK) as ctx:
            paid = ctx.db.get(BillingDocument, UUID(first)).payment_instructions
            assert paid["method_code"] == "bank_transfer"
            assert paid["account_reference"] == "0000000001"

        _cash(cast, held, f"{key}:cash")
        assert _way(cast, held) == (None, True, None, None, None, 2)
        draft(cast, held, key, "second")
        assert _method(cast, issue(cast, held, key, "second")) == "cash"

        choose("", "none")
        assert _way(cast, held) == (None, False, None, None, None, 3)
        draft(cast, held, key, "third")
        assert _refused(lambda: issue(cast, held, key, "third")) == _NO_WAY
        assert _method(cast, first) == "bank_transfer"


def test_online_is_said_once_a_connection_takes_payments(cast: Cast) -> None:
    """Payments, Money Flows and a connected provider: "online" once customers
    may pay that way, and cash said by a person goes before it. Nothing is
    asked of the provider."""
    held = Held()
    key = f"walk:{held.run}"
    company_and_clerk(cast)
    registry = ConnectorRegistry((PaystackCheckoutConnector(),))

    def installed() -> ConnectorRegistry:
        return registry

    connector_source.install_connector_source(installed)
    try:
        with (
            small("money_flows", "payments", "integration"),
            planted(tasks, "discover", installed),
            planted(connector_source, "discover", installed),
        ):
            customer_after_use(cast, held, key)
            with cast.staff("setup", SETUP) as ctx:
                me = UUID(ctx.actor_id)
                checkout, _ = _connect(
                    ctx,
                    registry,
                    "paystack_checkout",
                    given={"mode": "live"},
                    passwords={"api_secret_key": _API_KEY},
                    wanted=(INTENT_CAPABILITY, payments.REFERENCE_STATUS),
                )
                checks.set_answers(
                    ctx.db,
                    checkout,
                    offered=[INTENT_CAPABILITY],
                    chosen=[INTENT_CAPABILITY],
                    actor_party_id=me,
                )
            with cast.acting(*HEAD) as ctx:
                said(ctx, "billing", "company_charges_vat", "false")
                said(ctx, "money_flows", "customers_pay_in_portal", "false")
                make(
                    ctx,
                    held,
                    f"{key}:way",
                    "way_to_pay",
                    "invoice_payment",
                    given={"currency_code": "NGN"},
                )
            draft(cast, held, key)
            # connected, and customers may not pay that way yet
            assert _refused(lambda: issue(cast, held, key)) == _NO_WAY
            with cast.acting(*HEAD) as ctx:
                said(ctx, "money_flows", "customers_pay_in_portal", "true")
            assert _method(cast, issue(cast, held, key)) == "online"
            _cash(cast, held, f"{key}:cash")
            draft(cast, held, key, "second")
            assert _method(cast, issue(cast, held, key, "second")) == "cash"
    finally:
        connector_source.install_connector_source(None)
