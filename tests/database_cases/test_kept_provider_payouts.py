"""D-2505 in billing's own lists: a provider's payout, and our loss at a provider,
taken back while Accounting is off. Written, never run.

Their records are their own kept orders, in no table of the keeper. Real: billing's
commands, the ledger, the button. Stand-in: the keeper bound while Accounting is
off. The payout is one of money paid back only (10,000), which needs no payments.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from dotmac_accounting.models import JournalEntry
from dotmac_billing.daily_total import make_daily_totals
from dotmac_billing.payout_bookings import BookPayout, UnbookPayout
from dotmac_billing.provider_losses import BookProviderLoss, TakeBackProviderLoss
from dotmac_kernel import booking
from dotmac_kernel.display import company_day
from dotmac_kernel.testing.commands import planted
from sqlalchemy import func, select

from tests.database_cases.kept_books import Company, last_month
from tests.database_cases.shared import needs
from tests.scenarios.books import use_for
from tests.scenarios.people import Cast, balance
from tests.scenarios.selling import billing


@pytest.fixture(autouse=True)
def composed() -> None:
    needs("accounting", "billing")


class Provider(Company):
    """A bank named GTB, the provider's own account and the cost of a loss."""

    def __init__(self, cast: Cast) -> None:
        super().__init__(cast)
        with cast.staff(self.admin, frozenset()) as ctx:
            for account, role, part, value in (
                ("own:bank", "cash", "destination", "GTB"),
                ("own:travel", "provider_loss", "source", ""),
            ):
                use_for(
                    ctx, self.held, f"{self.key}:{role}", account, role, part, value
                )

    @contextmanager
    def _away(self, off: bool) -> Iterator[None]:
        road = planted(booking, "_ledger", booking.OrderKeeper())
        with road if off else nullcontext():
            yield

    def payout(self, day: date, *, off: bool = True) -> UUID:
        value = BookPayout(
            payout_id=uuid4(),
            provider_type="paystack",
            reference="PO-1",
            currency="NGN",
            paid_on=day,
            net=Decimal("10000"),
            lines=(),
            taken_off=Decimal(0),
            bank_ref="GTB",
            actor_ref="made up",
            brought_back=Decimal("10000"),
        )
        return self._ask("billing.payout.book", value, off=off)

    def payout_back(self, made: UUID, day: date, *, off: bool = True) -> None:
        self._ask("billing.payout.unbook", UnbookPayout(made, day, "made up"), off=off)

    def loss(self, *, off: bool = True) -> UUID:
        value = BookProviderLoss(
            uuid4(), "paystack", "REF-1", "NGN", Decimal("4000"), "made up"
        )
        return self._ask("billing.provider_loss.book", value, off=off)

    def loss_back(self, made: UUID, *, off: bool = True) -> None:
        with self.cast.staff(self.admin, frozenset()) as ctx:
            today = company_day(ctx.db, ctx.tenant_id, ctx.now)
        value = TakeBackProviderLoss(made, today, "made up")
        self._ask("billing.provider_loss.take_back", value, off=off)

    def _ask(self, name: str, value: object, *, off: bool) -> UUID:
        with (
            self.cast.staff(self.admin, frozenset()) as ctx,
            self._away(off),
        ):
            return billing(ctx, name, value, f"{self.key}:{uuid4()}")

    def stood(self) -> tuple[int, int, int]:
        """(the bank, the provider, the cost) in thousands."""
        names = ("own:bank", "account:cash", "own:travel")
        with self.cast.staff(self.admin, frozenset()) as ctx:
            bank, provider, cost = (
                int(balance(ctx, self.held.ids[name]) / 1000) for name in names
            )
        return bank, provider, cost

    def lists(self) -> tuple[list[tuple[str, bool]], list[str]]:
        """What `kept_not_sent` gives as (part, here), and the kinds in
        `ended_before_sent`."""
        with self.cast.staff(self.admin, frozenset()) as ctx:
            return (
                [
                    (o.part, o.here)
                    for o in booking.kept_not_sent(ctx.db, ctx.tenant_id)
                ],
                sorted(
                    o.kind for o in booking.ended_before_sent(ctx.db, ctx.tenant_id)
                ),
            )

    def booked(self, made: UUID) -> list[date]:
        """The posting days of the record's own entries and their reversals."""
        with self.cast.staff(self.admin, frozenset()) as ctx:
            own = select(JournalEntry.id).where(
                JournalEntry.tenant_id == ctx.tenant_id,
                JournalEntry.source_document_id == str(made),
            )
            return sorted(
                ctx.db.scalars(
                    select(JournalEntry.posting_date).where(
                        JournalEntry.tenant_id == ctx.tenant_id,
                        JournalEntry.id.in_(own)
                        | JournalEntry.reverses_journal_id.in_(own),
                    )
                )
            )


@pytest.fixture
def provider(cast: Cast) -> Provider:
    return Provider(cast)


def test_taken_back_before_the_press_both_have_both_entries(
    provider: Provider,
) -> None:
    made = provider.payout(last_month(10))
    provider.payout_back(made, last_month(12))
    lost = provider.loss()
    provider.loss_back(lost)
    assert provider.lists() == ([], ["payout", "provider_loss"])
    # an application without books tells nobody of either
    with provider.cast.staff(provider.admin, frozenset()) as ctx, provider._away(True):
        assert make_daily_totals(ctx.db, ctx.tenant_id, datetime.now(UTC)) == 0
    provider.press()
    assert provider.booked(made) == [last_month(10), last_month(12)]
    assert len(provider.booked(lost)) == 2
    assert provider.stood() == (0, 0, 0)
    assert provider.lists() == ([], [])
    provider.press()
    assert len(provider.booked(made)) == 2


def test_a_payout_the_opening_balances_hold(provider: Provider) -> None:
    """Paid out on the 10th, balances of the 10th, taken back on the 12th."""
    made = provider.payout(last_month(10))
    provider.payout_back(made, last_month(12))
    provider.opening(last_month(10), bank=10, retained=-10)
    provider.press()
    with provider.cast.staff(provider.admin, frozenset()) as ctx:
        kinds = ctx.db.scalars(
            select(JournalEntry.source_document_kind).where(
                JournalEntry.tenant_id == ctx.tenant_id,
                JournalEntry.source_document_id == str(made),
            )
        ).all()
    assert kinds == ["payout_opening_back"]
    assert provider.stood() == (0, 10, 0)
    assert provider.lists() == ([], [])


def test_taken_back_after_it_was_left_to_the_opening_is_in_no_total(
    provider: Provider,
) -> None:
    """The balances of the 10th hold the payout; Accounting is off again as it is
    taken back. The other application never heard of the payout: it is told
    nothing, and the taking back waits for these books."""
    made = provider.payout(last_month(10))
    provider.opening(last_month(10), bank=10, retained=-10)
    provider.press()
    assert provider.booked(made) == []
    assert provider.lists() == ([], [])
    provider.payout_back(made, last_month(12))
    assert provider.lists() == ([("end", True)], [])
    with provider.cast.staff(provider.admin, frozenset()) as ctx, provider._away(True):
        assert make_daily_totals(ctx.db, ctx.tenant_id, datetime.now(UTC)) == 0
    provider.press()
    assert provider.booked(made) == [last_month(12)]
    assert provider.stood() == (0, 10, 0)
    assert provider.lists() == ([], [])


@pytest.mark.parametrize("which", ["payout", "loss"])
def test_booked_here_and_taken_back_while_the_books_were_away(
    provider: Provider, which: str
) -> None:
    if which == "payout":
        made = provider.payout(last_month(10), off=False)
        assert provider.stood() == (10, -10, 0)
        provider.payout_back(made, last_month(12))
    else:
        made = provider.loss(off=False)
        assert provider.stood() == (0, -4, 4)
        provider.loss_back(made)
    # for these books only: never in a total
    assert provider.lists() == ([("end", True)], [])
    provider.press()
    assert len(provider.booked(made)) == 2
    assert provider.stood() == (0, 0, 0)
    assert provider.lists() == ([], [])


def test_taken_back_with_accounting_on_waits_nowhere(provider: Provider) -> None:
    made = provider.payout(last_month(10), off=False)
    provider.payout_back(made, last_month(12), off=False)
    lost = provider.loss(off=False)
    provider.loss_back(lost, off=False)
    assert provider.lists() == ([], [])
    # nor once the books are away again
    with provider._away(True):
        assert provider.lists() == ([], [])
    assert provider.stood() == (0, 0, 0)


def test_booked_by_a_press_and_taken_back_after_it(provider: Provider) -> None:
    """The press marked it as sent and as held here; taken back with Accounting on
    its entry is reversed at once, and it is on no list for ever."""
    made = provider.payout(last_month(10))
    provider.press()
    assert provider.stood() == (10, -10, 0)
    provider.payout_back(made, last_month(12), off=False)
    assert provider.stood() == (0, 0, 0)
    assert provider.lists() == ([], [])
    with provider.cast.staff(provider.admin, frozenset()) as ctx:
        entries = ctx.db.scalar(
            select(func.count())
            .select_from(JournalEntry)
            .where(JournalEntry.tenant_id == ctx.tenant_id)
        )
    assert entries == 2
