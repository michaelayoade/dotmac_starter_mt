"""D-2144, D-2145: the four commands under no account, through `run_command`, and
each asked by two at once. PostgreSQL. Made-up figures; rights are tested
elsewhere, here everyone may. Written with the change; not run."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from dotmac_billing import BillingError, models, service
from dotmac_billing.account_terms import RecordDefaultTermsV1
from dotmac_billing.money_commands import (
    BillingPorts,
    OpenAccount,
    billing_commands,
)
from dotmac_billing.payout_bookings import BookPayout, UnbookPayout
from dotmac_kernel import booking
from dotmac_kernel import commands as road
from dotmac_kernel.audit_record import set_audit_actor
from dotmac_kernel.commands import ALREADY_DONE, DONE, Answer, Key, run_command
from dotmac_kernel.lists import STAFF, ListContext
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_payments import money_checks  # noqa: F401 (declares what a fee may be)
from sqlalchemy import func, select

from tests import test_billing_isolation as billing
from tests.money_flows_fixtures import BASE, new_scope, scratch_database

ACTOR = str(uuid4())
PORTS = BillingPorts(
    numbering=billing.NUMBERING,
    confirmation_evidence=frozenset({"provider_settled"}),
)


@pytest.fixture(scope="module")
def scratch():
    with scratch_database() as urls:
        yield urls


#: What was handed to the books, by document: `OrderKeeper` keeps nothing of
#: billing's, which has a list of its own.
BOOKED: dict[UUID, booking.Entry] = {}


class _Keeps(booking.OrderKeeper):
    def book(self, db, *, document_id, entry, **_):
        BOOKED[document_id] = entry
        return None

    def reverse(self, db, **_):
        return None


@pytest.fixture(autouse=True)
def everyone_may_and_books_are_kept(monkeypatch):
    monkeypatch.setattr(road, "_permitted", lambda *args: True)
    booking.bind_ledger(_Keeps())
    yield
    booking.bind_ledger(None)


def _session(scratch, scope):
    # no job: taking a booking back is a person's
    return billing._session(scratch[1], scope)


def _ask(db, scope, name: str, value: object, key: str) -> Answer:
    set_audit_actor(db, actor_type="user", actor_id=ACTOR)
    ctx = ListContext(
        db=db,
        tenant_id=scope.tenant_id,
        actor=None,
        actor_id=ACTOR,
        now=BASE,
        audience=STAFF,
    )
    return run_command(ctx, billing_commands(PORTS)[name], value, Key("form", key))


def _once(scratch, scope, name: str, value: object, key: str) -> Answer:
    with _session(scratch, scope) as db:
        made = _ask(db, scope, name, value, key)
        db.commit()
    return made


def _two_at_once(
    scratch, scope, first: tuple[str, object], second: tuple[str, object]
) -> tuple[object, object]:
    """The first asks and holds its save; the second asks meanwhile, must wait,
    and goes on once the first has saved. Each answer, or what refused it."""
    holding, go = threading.Event(), threading.Event()
    said: dict[int, object] = {}

    def ask(number: int, name: str, value: object) -> None:
        try:
            with _session(scratch, scope) as db:
                said[number] = _ask(db, scope, name, value, f"two-{number}")
                if number == 1:
                    holding.set()
                    go.wait(timeout=20)
                db.commit()
        except Exception as error:  # shown by the assertions
            said[number] = error
            holding.set()

    one = threading.Thread(target=ask, args=(1, *first))
    two = threading.Thread(target=ask, args=(2, *second))
    one.start()
    assert holding.wait(timeout=20)
    two.start()
    two.join(timeout=1)
    waited = two.is_alive()
    go.set()
    one.join(timeout=30)
    two.join(timeout=30)
    assert waited, ("the two never met: nothing is proven", said)
    return said[1], said[2]


def _count(scratch, scope, model) -> int:
    with _session(scratch, scope) as db:
        return db.scalar(
            select(func.count())
            .select_from(model)
            .where(model.tenant_id == scope.tenant_id)
        )


# ── Opening an account ───────────────────────────────────────────────────────


def _account() -> OpenAccount:
    return OpenAccount(f"ref-{uuid4()}", "NGN", 2, holder_name="A Name")


def test_an_account_is_opened_and_takes_money(scratch) -> None:
    scope = new_scope(scratch)
    made = _once(scratch, scope, "billing.account.create", _account(), "a")
    assert made.outcome == DONE
    paid = billing._settlement_command(
        made.record_id, scope=scope, source_key="p", amount="10000.00"
    )
    _once(scratch, scope, "billing.payment.receive", paid, "b")
    with _session(scratch, scope) as db:
        row = db.get(models.ConfirmedSettlement, _settlement_id(db, scope, "p"))
        assert (row.billing_account_id, row.amount) == (
            made.record_id,
            Decimal("10000.00"),
        )


def test_one_account_opened_by_two_at_once(scratch) -> None:
    scope, value = new_scope(scratch), _account()
    ask = ("billing.account.create", value)
    one, two = _two_at_once(scratch, scope, ask, ask)
    assert one.record_id == two.record_id, (one, two)
    assert _count(scratch, scope, models.BillingAccount) == 1


# ── Default terms ────────────────────────────────────────────────────────────


def _terms(scope) -> RecordDefaultTermsV1:
    return RecordDefaultTermsV1(
        scope=scope,
        effective_from=BASE + timedelta(days=36500),
        contract_type="postpaid",
        period="monthly",
        postpaid_billing_timing="period_end",
        postpaid_grace=timedelta(days=3),
        payment_days=14,
        actor_ref=ACTOR,
        reason="made up",
    )


def test_default_terms_are_recorded(scratch) -> None:
    scope = new_scope(scratch)
    value = _terms(scope)
    made = _once(scratch, scope, "billing.terms.record_default", value, "a")
    with _session(scratch, scope) as db:
        row = db.get(models.BillingTermsDefaultsVersion, made.record_id)
        assert (row.postpaid_grace, row.payment_days) == (timedelta(days=3), 14)


def test_the_same_default_terms_by_two_at_once_are_one_version(scratch) -> None:
    scope = new_scope(scratch)
    ask = ("billing.terms.record_default", _terms(scope))
    one, two = _two_at_once(scratch, scope, ask, ask)
    assert one.outcome == DONE, one
    assert isinstance(two, BillingError) and "already recorded" in str(two), two
    assert _count(scratch, scope, models.BillingTermsDefaultsVersion) == 1


# ── A payout, booked and taken back ──────────────────────────────────────────


def _settlement_id(db, scope, key: str) -> UUID:
    row = models.ConfirmedSettlement
    return db.scalars(
        select(row.id).where(
            row.tenant_id == scope.tenant_id, row.source_settlement_key == key
        )
    ).one()


def _waiting_payout(scratch) -> tuple[object, BookPayout]:
    """A payment of 100,000 the provider holds, and its payout: 1,500 netted off,
    1,500 kept, 97,000 to the bank."""
    scope = new_scope(scratch)
    with _session(scratch, scope) as db:
        upsert_by_key(
            db, SettingDomain.display, "currency", "NGN", tenant_id=scope.tenant_id
        )
        account = service.create_billing_account(
            db,
            scope=scope,
            external_account_ref=f"ref-{uuid4()}",
            currency="NGN",
            minor_units=2,
        )
        service.accept_settlement(
            db,
            scope=scope,
            command=replace(
                billing._settlement_command(
                    account.id, scope=scope, source_key="P-1", amount="100000.00"
                ),
                source_system="payments:paystack",
            ),
            accepted_confirmation_evidence=PORTS.confirmation_evidence,
        )
        db.commit()
    return scope, BookPayout(
        payout_id=uuid4(),
        provider_type="paystack",
        reference="PO-1",
        currency="NGN",
        paid_on=date(2026, 3, 10),
        net=Decimal("97000.00"),
        lines=(("P-1", Decimal("100000.00")),),
        taken_off=Decimal("1500.00"),
        bank_ref="GTB",
        actor_ref=ACTOR,
    )


def _booked(scratch, scope) -> list[tuple[str, Decimal, Decimal, Decimal]]:
    row = models.PayoutBooking
    with _session(scratch, scope) as db:
        return [
            (b.status, b.net, b.fee, b.taken_off)
            for b in db.scalars(select(row).where(row.tenant_id == scope.tenant_id))
        ]


FIGURES = (Decimal("97000.00"), Decimal("1500.00"), Decimal("1500.00"))


def test_a_payout_is_booked_and_taken_back(scratch) -> None:
    scope, value = _waiting_payout(scratch)
    made = _once(scratch, scope, "billing.payout.book", value, "a")
    assert made.outcome == DONE and made.in_books
    assert _booked(scratch, scope) == [("booked", *FIGURES)]
    debit = sum(line.debit for line in BOOKED[made.record_id].lines)
    assert debit == Decimal("98500")
    back = UnbookPayout(made.record_id, date(2026, 3, 11), "typed wrongly")
    taken = _once(scratch, scope, "billing.payout.unbook", back, "b")
    assert (taken.outcome, taken.in_books) == (DONE, False)
    assert _booked(scratch, scope) == [("unbooked", *FIGURES)]


def test_one_payout_booked_by_two_at_once(scratch) -> None:
    scope, value = _waiting_payout(scratch)
    ask = ("billing.payout.book", value)
    one, two = _two_at_once(scratch, scope, ask, ask)
    assert one.outcome == DONE, one
    assert isinstance(two, BillingError) and "already booked" in str(two), two
    assert _booked(scratch, scope) == [("booked", *FIGURES)]


def test_one_booking_taken_back_by_two_at_once(scratch) -> None:
    scope, value = _waiting_payout(scratch)
    made = _once(scratch, scope, "billing.payout.book", value, "a")
    ask = (
        "billing.payout.unbook",
        UnbookPayout(made.record_id, date(2026, 3, 11), "typed wrongly"),
    )
    one, two = _two_at_once(scratch, scope, ask, ask)
    assert (one.outcome, two.outcome) == (DONE, ALREADY_DONE), (one, two)


def test_booked_again_while_taken_back_is_refused_then_books(scratch) -> None:
    scope, value = _waiting_payout(scratch)
    made = _once(scratch, scope, "billing.payout.book", value, "a")
    back = UnbookPayout(made.record_id, date(2026, 3, 11), "typed wrongly")
    holding, go = threading.Event(), threading.Event()

    def take_back(then: Callable[[], None]) -> None:
        with _session(scratch, scope) as db:
            _ask(db, scope, "billing.payout.unbook", back, "b")
            then()
            db.commit()

    one = threading.Thread(
        target=take_back, args=(lambda: (holding.set(), go.wait(timeout=20)),)
    )
    one.start()
    assert holding.wait(timeout=20)
    # it reads the booking as it was saved: never a second one standing
    with pytest.raises(BillingError, match="already booked"):
        _once(scratch, scope, "billing.payout.book", value, "c")
    go.set()
    one.join(timeout=30)
    assert _once(scratch, scope, "billing.payout.book", value, "d").outcome == DONE
    assert sorted(b[0] for b in _booked(scratch, scope)) == ["booked", "unbooked"]
