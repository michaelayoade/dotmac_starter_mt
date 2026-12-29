"""D-904: two people at once on a provider's payout. Written, never run.

What must stand in the tables:
- money given back once is netted off one payout only, though two that take it
  off are recorded at the same moment: one is booked, the other is saved and
  says why it waits;
- one payout booked by two people at once has one booking;
- a payout booked while somebody takes it back, in either order, never leaves
  a booking standing for a payout that is gone.

Modules: payments, billing, money flows, banking, accounting.
Stand-ins: the provider (its payments are received through billing's own
command, its chargeback told to payments' own commands).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_banking.commands import (
    BookLine,
    accept_match,
    book_and_match,
    standing_observation,
)
from dotmac_banking.contracts import MatchInput
from dotmac_banking.models import BankStatementLine
from dotmac_billing.contracts import AcceptSettlementV1, SettlementFundingLane
from dotmac_billing.models import PayoutBooking
from dotmac_kernel import role_rights
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import Key
from dotmac_kernel.money import Money, currency
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_money_flows.payouts import book_payout, record_payout, withdraw_payout
from dotmac_payments import Payout, PayoutLine, record_provider_payout
from dotmac_payments.contracts import (
    CashOutcomeKind,
    ConfirmationSource,
    ObserveCashOutcome,
    OpenPaymentIntent,
    PaymentPurpose,
    RecordConfirmation,
)
from dotmac_payments.models import PaymentConfirmation, ProviderPayout
from dotmac_payments.money_checks import CHECKS, PAYOUT_WITHIN_DAYS
from dotmac_payments.provider import take_provider_refund
from dotmac_payments.refunds import observe_cash_outcome
from dotmac_payments.service import open_payment_intent, record_confirmation
from sqlalchemy import select

from tests.database_cases.shared import Press, at_once, every_right, needs
from tests.scenarios.books import open_account, open_books
from tests.scenarios.journey import Held, make
from tests.scenarios.people import Cast, _grant, balance
from tests.scenarios.selling import _account, _customer, billing
from tests.scenarios.statement_file import statement_loaded

PAID = Decimal("10000.00")
BACK = Decimal("1500.00")
#: The merchant account the case's payments are held through.
CONNECTION = UUID("5f0c1d5e-0000-4000-8000-000000000001")


@pytest.fixture(autouse=True)
def composed() -> None:
    needs("payments", "billing", "money_flows", "banking", "accounting")


def _naira(amount: Decimal) -> Money:
    return Money(amount, currency("NGN"))


@dataclass
class Made:
    cast: Cast
    held: Held
    admin: str
    other: str
    bank: UUID
    #: All a Super administrator holds: a command asks what the press gives.
    rights: frozenset[str]


def _company(cast: Cast) -> Made:
    """Two Super administrators, books, a customer and a bank account."""
    admin = every_right(cast)
    cast.person(admin)
    other = "second administrator"
    person = cast.person(other)
    held = Held()
    key = f"case:{held.run}"
    with cast.staff(admin, frozenset()) as ctx:
        _grant(
            ctx.db,
            ctx.tenant_id,
            person,
            role_rights.super_role(ctx.db, ctx.tenant_id),
        )
        rights = role_rights.held_codes(ctx.db, ctx.tenant_id, person)
    with cast.staff(admin, rights) as ctx:
        open_books(ctx, held, f"{key}:books")
        cash = open_account(ctx, held, "bank", "asset")
    with cast.staff(admin, rights) as ctx:
        make(
            ctx,
            held,
            f"{key}:bank",
            "bank",
            "bank_account",
            given={"currency_code": "NGN", "cash_account_ref": cash},
        )
        _customer(ctx, held, f"{key}:customer")
        _account(ctx, held, f"{key}:account")
    return Made(cast, held, admin, other, UUID(held.ids["bank"]), rights)


def _paid(made: Made, reference: str) -> None:
    """A payment the provider holds for the company."""
    with made.cast.staff(made.admin, made.rights) as ctx:
        billing(
            ctx,
            "billing.payment.receive",
            AcceptSettlementV1(
                scope=TenantScope(ctx.tenant_id),
                billing_account_id=UUID(made.held.ids["account_of_customer"]),
                source_system="payments:PAYSTACK",
                source_settlement_key=reference,
                source_version="1",
                amount=_naira(PAID),
                occurred_at=ctx.now,
                observed_at=ctx.now,
                confirmation_evidence="provider_settled",
                funding_lane=SettlementFundingLane.AVAILABLE_CREDIT,
            ),
            f"case:{made.held.run}:{reference}",
        )


def _given_back(made: Made, amount: Decimal) -> None:
    """The provider took this much back (a chargeback)."""
    reference = f"case-{made.held.run[:10]}-back"
    with made.cast.staff(made.admin, made.rights) as ctx:
        scope = TenantScope(ctx.tenant_id)
        intent = open_payment_intent(
            ctx.db,
            scope=scope,
            command=OpenPaymentIntent(
                payer_reference=made.held.ids["account_of_customer"],
                purpose=PaymentPurpose.ACCOUNT_CREDIT_DEPOSIT,
                requested=_naira(PAID),
                reference=reference,
                provider_type="PAYSTACK",
                channel="CARD",
            ),
        )
        confirmed = record_confirmation(
            ctx.db,
            scope=scope,
            command=RecordConfirmation(
                intent_id=intent.id,
                source=ConfirmationSource.PROVIDER_RECONCILIATION,
                external_reference=reference,
                confirmed=_naira(PAID),
            ),
        )
        observe_cash_outcome(
            ctx.db,
            scope=scope,
            command=ObserveCashOutcome(
                confirmation_id=confirmed.id,
                kind=CashOutcomeKind.CHARGEBACK,
                amount=_naira(amount),
                provider_type="PAYSTACK",
                outcome_reference=f"{reference}-cb",
            ),
        )


def _refunded_on_the_page(made: Made, reference: str, amount: Decimal) -> None:
    """A refund made at the provider: its call carries no note of ours."""
    with made.cast.staff(made.admin, made.rights) as ctx:
        scope = TenantScope(ctx.tenant_id)
        intent = open_payment_intent(
            ctx.db,
            scope=scope,
            command=OpenPaymentIntent(
                payer_reference=made.held.ids["account_of_customer"],
                purpose=PaymentPurpose.ACCOUNT_CREDIT_DEPOSIT,
                requested=_naira(PAID),
                reference=reference,
                provider_type="PAYSTACK",
                channel="CARD",
            ),
        )
        intent.connection_id = CONNECTION
        record_confirmation(
            ctx.db,
            scope=scope,
            command=RecordConfirmation(
                intent_id=intent.id,
                source=ConfirmationSource.PROVIDER_RECONCILIATION,
                external_reference=reference,
                confirmed=_naira(PAID),
            ),
        )
        take_provider_refund(
            ctx.db,
            scope=scope,
            reference=reference,
            failed=False,
            amount=amount,
            currency_code="NGN",
            outcome_reference=f"{reference}-rf",
            refund_reference=None,
            provider="PAYSTACK",
            connection_id=CONNECTION,
        )


def _payout(reference: str, paid: str, taken_off: Decimal = Decimal(0)) -> Payout:
    return Payout(
        "PAYSTACK",
        reference,
        "NGN",
        PAID - taken_off - Decimal("50.00"),
        datetime.now(UTC).date(),
        (PayoutLine(paid, PAID),),
        taken_off,
    )


def _bookings(made: Made) -> list[tuple[str, str]]:
    """(payout's reference, booking's state), and no standing one is orphaned."""
    with made.cast.staff(made.admin, made.rights) as ctx:
        found = ctx.db.execute(
            select(
                ProviderPayout.payout_reference,
                PayoutBooking.status,
                ProviderPayout.withdrawn_at,
            )
            .join(
                PayoutBooking,
                (PayoutBooking.tenant_id == ProviderPayout.tenant_id)
                & (PayoutBooking.payout_id == ProviderPayout.id),
            )
            .where(ProviderPayout.tenant_id == ctx.tenant_id)
        ).all()
    assert not [
        f for f in found if f.status == "booked" and f.withdrawn_at is not None
    ], found
    return sorted((f.payout_reference, f.status) for f in found)


def test_money_given_back_is_netted_off_one_payout(cast: Cast) -> None:
    made = _company(cast)
    _paid(made, "pay-a")
    _paid(made, "pay-b")
    _given_back(made, BACK)

    def recording(reference: str, paid: str):  # type: ignore[no-untyped-def]
        return lambda ctx: record_payout(
            ctx, _payout(reference, paid, BACK), bank_account_id=made.bank
        )

    first, second, waited = at_once(
        cast,
        Press(made.admin, made.rights, recording("out-a", "pay-a")),
        Press(made.other, made.rights, recording("out-b", "pay-b")),
    )
    assert waited, "the two never met: nothing is proven"
    assert first.error is None and second.error is None, (first, second)
    assert _bookings(made) == [("out-a", "booked")]
    with cast.staff(made.admin, made.rights) as ctx:
        why = ctx.db.scalars(
            select(ProviderPayout.not_booked_why).where(
                ProviderPayout.tenant_id == ctx.tenant_id,
                ProviderPayout.payout_reference == "out-b",
            )
        ).one()
    assert "more is taken off" in why


def _why(made: Made, reference: str) -> str:
    with made.cast.staff(made.admin, made.rights) as ctx:
        return ctx.db.scalars(
            select(ProviderPayout.not_booked_why).where(
                ProviderPayout.tenant_id == ctx.tenant_id,
                ProviderPayout.payout_reference == reference,
            )
        ).one()


def test_a_refund_made_on_the_providers_page_is_netted_off_once(cast: Cast) -> None:
    """D-1932."""
    made = _company(cast)
    _paid(made, "pay-a")
    _paid(made, "pay-b")
    reference = f"case-{made.held.run[:10]}-page"
    _refunded_on_the_page(made, reference, BACK)

    for payout, paid in (("out-a", "pay-a"), ("out-b", "pay-b")):
        with cast.staff(made.admin, made.rights) as ctx:
            record_payout(ctx, _payout(payout, paid, BACK), bank_account_id=made.bank)

    assert _bookings(made) == [("out-a", "booked")]
    assert "more is taken off" in _why(made, "out-b")


def test_a_payment_given_back_in_full_is_not_waited_for(cast: Cast) -> None:
    """D-1943: given back in part it still is."""
    made = _company(cast)
    [check] = [c for c in CHECKS if c.code == "payments.payment_not_paid_out"]
    whole, part = (f"case-{made.held.run[:10]}-{n}" for n in ("whole", "part"))
    _paid(made, "pay-a")
    with cast.staff(made.admin, made.rights) as ctx:
        record_payout(ctx, _payout("out-a", "pay-a"), bank_account_id=made.bank)
    _refunded_on_the_page(made, whole, PAID)
    _refunded_on_the_page(made, part, BACK)
    with cast.staff(made.admin, made.rights) as ctx:
        upsert_by_key(
            ctx.db,
            PAYOUT_WITHIN_DAYS.domain,
            PAYOUT_WITHIN_DAYS.key,
            "0",
            tenant_id=ctx.tenant_id,
        )
        waited = {
            ctx.db.get(PaymentConfirmation, UUID(row.record)).external_reference
            for row in check.find(ctx.db, ctx.tenant_id)
        }

    assert waited == {part}


def test_what_was_taken_off_is_not_kept_by_the_provider(cast: Cast) -> None:
    """A payout of 100,000 less 10,000 given back: 1,500 kept is not too much,
    10,000 kept beside it still is."""
    made = _company(cast)
    [check] = [c for c in CHECKS if c.code == "payments.payout_keeps_too_much"]
    with cast.staff(made.admin, made.rights) as ctx:
        scope = TenantScope(ctx.tenant_id)
        ids = [
            record_provider_payout(
                ctx.db,
                scope=scope,
                payout=Payout(
                    "PAYSTACK",
                    reference,
                    "NGN",
                    Decimal(net),
                    datetime.now(UTC).date(),
                    (PayoutLine(f"{reference}-1", Decimal(100_000)),),
                    Decimal(10_000),
                ),
            )
            for reference, net in (("out-fee", "88500"), ("out-kept", "80000"))
        ]
        found = check.find(ctx.db, ctx.tenant_id)

    assert [(row.record, row.amount) for row in found] == [
        (str(ids[1]), Decimal(10_000))
    ]


def _waiting(made: Made) -> UUID:
    """A payout saved with no bank account said: not booked yet."""
    _paid(made, "pay-a")
    with made.cast.staff(made.admin, made.rights) as ctx:
        payout = record_payout(ctx, _payout("out-a", "pay-a"))
    assert _bookings(made) == []
    return payout


def test_two_people_book_one_payout_at_once(cast: Cast) -> None:
    made = _company(cast)
    payout = _waiting(made)

    def work(ctx):  # type: ignore[no-untyped-def]
        book_payout(ctx, payout, bank_account_id=made.bank)

    first, second, waited = at_once(
        cast,
        Press(made.admin, made.rights, work),
        Press(made.other, made.rights, work),
    )
    assert waited, "the two never met: nothing is proven"
    assert first.error is None and second.error is None, (first, second)
    assert _bookings(made) == [("out-a", "booked")]


@pytest.mark.parametrize("first_is", ["book", "take_back"])
def test_booked_while_taken_back(cast: Cast, first_is: str) -> None:
    made = _company(cast)
    payout = _waiting(made)

    def booking(ctx):  # type: ignore[no-untyped-def]
        book_payout(ctx, payout, bank_account_id=made.bank)

    def taking_back(ctx):  # type: ignore[no-untyped-def]
        withdraw_payout(ctx, payout, "Typed wrongly")

    order = [booking, taking_back] if first_is == "book" else [taking_back, booking]
    first, second, waited = at_once(
        cast,
        Press(made.admin, made.rights, order[0]),
        Press(made.other, made.rights, order[1]),
    )
    assert waited, "the two never met: nothing is proven"
    assert first.error is None, first
    if first_is == "book":
        assert second.error is None, second
        assert _bookings(made) == [("out-a", "unbooked")]
    else:
        assert second.error is not None and "not standing" in str(second.error)
        assert _bookings(made) == []


# -- two true payouts of one amount (D-2122). Written, never run.

SENT = Decimal("9850.00")


def _sent(reference: str, paid: str) -> Payout:
    today = datetime.now(UTC).date()
    lines = (PayoutLine(paid, PAID),)
    return Payout("PAYSTACK", reference, "NGN", SENT, today, lines)


def _lines(made: Made, *bank_ids: str) -> list[UUID]:
    """One statement with a credit of the sum for each id."""
    today = datetime.now(UTC).date()
    statement_loaded(
        made.cast,
        made.bank,
        f"S-{made.held.run[:8]}",
        [(today, each, "PAYSTACK payout", SENT) for each in bank_ids],
        opening=Decimal("0.00"),
        closing=SENT * len(bank_ids),
    )
    with made.cast.staff(made.admin, made.rights) as ctx:
        found = {
            line.external_ref: line.id
            for line in ctx.db.scalars(
                select(BankStatementLine).where(
                    BankStatementLine.tenant_id == ctx.tenant_id
                )
            )
        }
    return [found[each] for each in bank_ids]


def _record(made: Made, reference: str, paid: str) -> UUID:
    _paid(made, paid)
    with made.cast.staff(made.admin, made.rights) as ctx:
        return record_payout(ctx, _sent(reference, paid), bank_account_id=made.bank)


def _matched(made: Made, payout: UUID, line: UUID) -> None:
    with made.cast.staff(made.admin, made.rights) as ctx:
        entry = standing_observation(ctx.db, ctx.tenant_id, f"payments.payout:{payout}")
        assert entry is not None
        accept_match(
            ctx,
            MatchInput(line, ((entry, _naira(SENT)),)),
            key=Key("form", f"case:{made.held.run}:match:{line}"),
        )


def _booked_by_hand(made: Made, line: UUID) -> None:
    with made.cast.staff(made.admin, made.rights) as ctx:
        other = open_account(ctx, made.held, "other money", "liability")
        book_and_match(
            ctx,
            BookLine(line, None, reason="by hand", ledger_account=other),
            key=Key("form", f"case:{made.held.run}:hand:{line}"),
        )


def _in_the_bank(made: Made) -> Decimal:
    with made.cast.staff(made.admin, made.rights) as ctx:
        return balance(ctx, made.held.ids["own:bank"])


def test_two_true_payouts_of_one_amount_are_both_booked(cast: Cast) -> None:
    made = _company(cast)
    first_line, _ = _lines(made, "b-1", "b-2")
    first = _record(made, "out-a", "pay-a")
    _matched(made, first, first_line)
    _record(made, "out-b", "pay-b")
    assert _bookings(made) == [("out-a", "booked"), ("out-b", "booked")]
    assert _in_the_bank(made) == 2 * SENT


def test_a_second_payout_is_booked_once_matched_with_its_own_line(cast: Cast) -> None:
    made = _company(cast)
    first_line, second_line = _lines(made, "b-1", "b-2")
    _booked_by_hand(made, first_line)
    second = _record(made, "out-b", "pay-b")
    assert _bookings(made) == []
    assert "match this payout with its own line" in _why(made, "out-b")
    _matched(made, second, second_line)
    with made.cast.staff(made.admin, made.rights) as ctx:
        book_payout(ctx, second, bank_account_id=made.bank)
    assert _bookings(made) == [("out-b", "booked")]
    assert _in_the_bank(made) == 2 * SENT


def test_a_payout_whose_only_line_was_booked_by_hand_is_refused(cast: Cast) -> None:
    made = _company(cast)
    (line,) = _lines(made, "b-1")
    _booked_by_hand(made, line)
    payout = _record(made, "out-a", "pay-a")
    with made.cast.staff(made.admin, made.rights) as ctx:
        book_payout(ctx, payout, bank_account_id=made.bank)
    assert _bookings(made) == []
    assert "already accounted for" in _why(made, "out-a")
    assert _in_the_bank(made) == SENT  # the hand booking only
