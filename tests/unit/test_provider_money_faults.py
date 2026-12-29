"""The money side of a provider's answer, with the faults planted. Billing and
the integrator are stood in for; Payments is real."""

from __future__ import annotations

import contextlib
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from dotmac_integration.payment_state import UNKNOWN
from dotmac_integration.payments import ReferenceAnswer
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_money_flows import provider_money as road
from dotmac_payments import accounts, models, provider, reports
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.unit.test_payments_provider_answers import (  # noqa: F401
    NGN,
    SCOPE,
    SUM,
    TENANT,
    db,
)

ACCOUNT = uuid.uuid4()
OTHER = uuid.uuid4()
CONNECTION = uuid.uuid4()


class _Sessions:
    def __init__(self, session: Session) -> None:
        self.session = session

    @contextlib.contextmanager
    def transaction(self) -> Iterator[Session]:
        yield self.session


class _World:
    def __init__(self) -> None:
        self.answer: ReferenceAnswer | None = None
        self.mode: bool | None = True
        self.asked: list[uuid.UUID] = []
        self.unused: list[dict[str, Any]] = []
        self.queued: list[uuid.UUID] = []
        self.accounts: tuple[tuple[uuid.UUID, str], ...] = ((ACCOUNT, "NGN"),)
        self.production = True
        #: One merchant account: the connections, their keys and which are on.
        self.connections = [(CONNECTION, "PAYSTACK", True, "Made up")]
        self.marks = {CONNECTION: "first-keys", OTHER: "other-keys"}
        self.on = {CONNECTION, OTHER}
        #: the connection chosen for payments now
        self.chosen: Any = None

    def says(self, **more: Any) -> None:
        given: dict[str, Any] = {
            "paid": True,
            "amount": SUM.amount,
            "currency": "NGN",
            "reference": "a1",
            "live": True,
            "paid_at": datetime.now(UTC),
        }
        given.update(more)
        self.answer = ReferenceAnswer(**given)


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch, db: Session) -> Iterator[_World]:  # noqa: F811
    world = _World()

    def ask(sessions, tenant, reference, *, connection_id):
        world.asked.append(connection_id)
        return world.answer

    stands_in = {
        "ask_reference": ask,
        "connection_facts": lambda db, **kw: ("PAYSTACK", world.mode),
        "company_zone": lambda db, tenant: ZoneInfo("Africa/Lagos"),
        "resolve": lambda db, spec, **kw: 7,
        "_account_of": lambda db, tenant, ask: ACCOUNT,
        "accounts_of_same_holder": lambda db, **kw: world.accounts,
        "receive_unused": lambda db, **kw: world.unused.append(kw),
        "queue_settle": lambda db, **kw: world.queued.append(kw["confirmation_id"]),
        "in_production": lambda: True,
        "paid_twice_days": lambda db, tenant: 7,
        "account_mark": lambda db, **kw: world.marks[kw["connection_id"]],
        "payment_connections": lambda db, **kw: world.connections,
        "connection_on": lambda db, **kw: kw["connection_id"] in world.on,
        "payment_connection": lambda db, **kw: world.chosen,
    }
    for name, value in stands_in.items():
        monkeypatch.setattr(road, name, value)
    provider.open_provider_ask(
        db,
        scope=SCOPE,
        reference="a1",
        payer_reference=f"account:{ACCOUNT}",
        target_reference=f"invoice:{uuid.uuid4()}",
        pays_document=True,
        provider="PAYSTACK",
        channel="ONLINE",
        amount=SUM,
        connection_id=CONNECTION,
        live=True,
    )
    yield world


def _take(db: Session, **claimed: Any) -> str:  # noqa: F811
    return road.take_payment(
        _Sessions(db), TENANT, road.AskArgs(reference="a1", **claimed)
    )


def _kinds(db: Session) -> list[str]:  # noqa: F811
    return sorted(db.scalars(select(models.ProviderReport.kind)))


def test_the_connection_that_started_it_is_asked(db, world) -> None:  # noqa: F811
    world.says()
    assert _take(db) == "paid"
    assert world.asked == [CONNECTION]
    assert len(world.queued) == 1


@pytest.mark.parametrize(
    "answer_live,connection_live", [(False, True), (True, False), (None, True)]
)
def test_live_and_test_that_disagree_book_nothing(
    db,  # noqa: F811
    world,
    answer_live,
    connection_live,
) -> None:
    world.says(live=answer_live)
    world.mode = connection_live
    assert _take(db) == "wrong_mode"
    assert not world.queued and not world.unused
    assert _kinds(db) == ["test_money" if answer_live is False else "wrong_mode"]


def test_an_answer_for_another_reference_is_not_ours(db, world) -> None:  # noqa: F811
    world.says(reference="other")
    assert _take(db, said_amount=SUM.amount, said_currency="NGN") == "not_ours"
    assert not world.queued
    assert _kinds(db) == ["not_confirmed"]


def test_an_answer_without_a_day_is_asked_again(db, world) -> None:  # noqa: F811
    world.says(paid_at=None)
    with pytest.raises(road.ProviderNotAnswering):
        _take(db)


def test_late_money_is_kept_unused_on_the_day_paid(db, world) -> None:  # noqa: F811
    paid = datetime.now(UTC).replace(hour=23, minute=30) + timedelta(days=30)
    world.says(paid_at=paid)
    assert _take(db) == "unused"
    kept = world.unused[0]
    assert kept["billing_account_id"] == ACCOUNT
    # the provider's day, told in the company's time
    assert kept["at"].date() == paid.date() + timedelta(days=1)
    assert _kinds(db) == ["late_payment"]


def test_another_currency_goes_to_that_account_or_to_finance(db, world) -> None:  # noqa: F811
    world.says(currency="USD")
    assert _take(db) == "for_finance"
    assert not world.unused
    db.query(models.ProviderReport).delete()
    world.accounts = ((ACCOUNT, "NGN"), (OTHER, "USD"))
    assert _take(db) == "unused"
    assert world.unused[0]["billing_account_id"] == OTHER
    assert _take(db) == "already"
    assert len(world.unused) == 1


@pytest.mark.parametrize("closed", [False, True], ids=["both open", "one closed"])
def test_several_accounts_in_that_currency(
    db,  # noqa: F811
    world,
    monkeypatch: pytest.MonkeyPatch,
    closed: bool,
) -> None:
    """D-1236: money is kept only where exactly one account is meant."""
    third = uuid.uuid4()
    monkeypatch.setattr(
        road,
        "account_is_closed",
        lambda db, tenant, account: closed and account == third,
    )
    world.accounts = ((ACCOUNT, "NGN"), (OTHER, "USD"), (third, "USD"))
    world.says(currency="USD")
    if closed:
        assert _take(db) == "unused"
        assert world.unused[0]["billing_account_id"] == OTHER
    else:
        assert _take(db) == "for_finance"
        assert not world.unused and not world.queued


def test_an_unknown_reference_that_claims_money_is_reported(db, world) -> None:  # noqa: F811
    args = road.AskArgs(reference="nobody", said_amount=Decimal(5), said_currency="NGN")
    assert road.take_payment(_Sessions(db), TENANT, args) == "unknown_reference"
    assert _kinds(db) == ["unknown_reference"]


def test_a_settling_that_gave_up_shows(db, world, monkeypatch) -> None:  # noqa: F811
    cash = SimpleNamespace(confirmed=SUM)
    monkeypatch.setattr(
        road,
        "get_confirmed_cash_v1",
        stand_in(road.get_confirmed_cash_v1, lambda db, **kw: cash),
    )
    road._say_unsettled(
        db,
        TENANT,
        road.SettleArgs(confirmation_id=uuid.uuid4(), intent_reference="a1"),
        "ConnectionError",
        None,
    )
    assert _kinds(db) == ["settle_failed"]


def test_a_provider_never_answering_is_said_on_the_last_day(db, world) -> None:  # noqa: F811
    now = datetime.now(UTC)
    road._never_answered(db, TENANT, "a1", now)
    assert _kinds(db) == []
    road._never_answered(db, TENANT, "a1", now + timedelta(days=6, hours=1))
    assert _kinds(db) == ["never_answered"]


def test_a_notice_whose_provider_could_not_be_asked_is_kept(db, world) -> None:  # noqa: F811
    road.ask_failed(
        db,
        SimpleNamespace(
            args={
                "reference": "a1",
                "said_amount": "5",
                "said_currency": NGN.code,
                "said_provider": "PAYSTACK",
            }
        ),
        SimpleNamespace(tenant_id=TENANT),
    )
    assert _kinds(db) == ["could_not_ask"]


def test_amount_differs_names_the_account_it_goes_to(db, world) -> None:  # noqa: F811
    world.says(amount=Decimal("1.00"))
    assert _take(db) == "paid"
    row = db.scalars(select(models.ProviderReport)).one()
    assert (row.kind, row.billing_account_id) == ("amount_differs", ACCOUNT)


def test_a_failed_last_try_is_said_even_after_an_answer(db, world) -> None:  # noqa: F811
    provider.note_asked(db, scope=SCOPE, reference="a1", answered=True)
    later = datetime.now(UTC) + timedelta(days=6, hours=1)
    road._never_answered(db, TENANT, "a1", later, "BillingRuleViolation")
    row = db.scalars(select(models.ProviderReport)).one()
    assert (row.kind, row.other_reference) == (
        "never_answered",
        "BillingRuleViolation",
    )


def test_asking_again_ends_the_report_on_not_paid(db, world) -> None:  # noqa: F811
    road._never_answered(
        db, TENANT, "a1", datetime.now(UTC) + timedelta(days=6, hours=1)
    )
    row = db.scalars(select(models.ProviderReport)).one()
    world.answer = None
    road.ask_again(
        _Sessions(db),
        road.AgainArgs(report_id=row.id, actor="staff", why="look"),
        SimpleNamespace(tenant_id=TENANT),
    )
    assert (row.outcome, bool(row.closed_at)) == ("not_paid", True)


@pytest.mark.parametrize("state", ["settled", "unapplied"])
def test_settle_again_ends_once_the_money_is_on_the_account(
    db,  # noqa: F811
    world,
    monkeypatch,
    state,
) -> None:
    monkeypatch.setattr(road, "_may", lambda ctx, code: None)
    monkeypatch.setattr(road, "settle_ports", lambda: None)
    monkeypatch.setattr(
        road,
        "settle_again",
        stand_in(
            road.settle_again,
            lambda db, **kw: SimpleNamespace(
                state=SimpleNamespace(value=state), billing_account_id=ACCOUNT
            ),
        ),
    )
    said = provider_said("settle_failed", str(uuid.uuid4()))
    road.record_provider_report(db, scope=SCOPE, said=said)
    row = db.scalars(select(models.ProviderReport)).one()
    ctx = SimpleNamespace(db=db, tenant_id=TENANT, actor_id="staff")
    road.Ledger().try_again(ctx, row.id, "again")
    assert (row.outcome, row.billing_account_id) == ("done", ACCOUNT)


def provider_said(kind: str, other: str) -> Any:
    return road.ProviderSaid(
        "k", kind, "PAYSTACK", "a1", SUM.amount, "NGN", None, other
    )


# -- the provider's own list (D-1368) -----------------------------------------


def _line(status: str = "success", reference: str = "a1", **payload: Any) -> Any:
    return SimpleNamespace(
        tenant_id=TENANT,
        installation_id=CONNECTION,
        provider_event_id=f"{reference}:{status}",
        payload={
            "observation_kind": "capture",
            "provider_status": status,
            "merchant_reference": reference,
            "amount": {"amount": str(SUM.amount), "currency": "NGN"},
            **payload,
        },
    )


@pytest.fixture
def asked(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    given: list[Any] = []
    monkeypatch.setattr(road, "apply_notice", lambda _db, record: given.append(record))
    return given


def test_a_listed_payment_not_yet_here_is_asked_by_reference(
    db,  # noqa: F811
    world,
    asked,
) -> None:
    road.apply_listed(db, _line())
    assert len(asked) == 1


@pytest.mark.parametrize("status", ["abandoned", "failed", "ongoing"])
def test_an_unfinished_line_does_nothing(db, world, asked, status) -> None:  # noqa: F811
    road.apply_listed(db, _line(status))
    assert not asked
    assert _kinds(db) == []


def test_a_listed_payment_already_recorded_is_not_asked_again(
    db,  # noqa: F811
    world,
    asked,
) -> None:
    world.says()
    assert _take(db) == "paid"
    road.apply_listed(db, _line())
    assert not asked
    assert _kinds(db) == []


def test_a_payment_recorded_and_no_connection_known_is_already(
    db,  # noqa: F811
    world,
) -> None:
    """D-1393: placed by a person, then asked: not "no connection"."""
    world.says()
    assert _take(db) == "paid"
    ask = db.scalar(select(models.PaymentIntent))
    ask.connection_id = None
    db.flush()
    assert _take(db) == "already"


def test_money_a_person_placed_said_again_is_already(db, world) -> None:  # noqa: F811
    """C3 of the 188th: placed on a customer, then the signed call comes."""
    provider.keep_confirmation(
        db,
        scope=SCOPE,
        reference="placed",
        payer_reference=f"account:{ACCOUNT}",
        provider="PAYSTACK",
        amount=SUM,
        paid_at=datetime.now(UTC),
        connection_id=CONNECTION,
        live=True,
    )
    world.says(reference="placed")
    said = road.AskArgs(reference="placed")
    assert road.take_payment(_Sessions(db), TENANT, said) == "already"
    assert _kinds(db) == []
    assert not world.queued and not world.unused


def test_test_money_on_a_production_app_does_nothing(db, world, asked) -> None:  # noqa: F811
    world.mode = False
    road.apply_listed(db, _line())
    assert not asked and _kinds(db) == []


def test_money_taken_back_is_reported_once(db, world, asked) -> None:  # noqa: F811
    world.says()
    assert _take(db) == "paid"
    road.apply_listed(db, _line("reversed"))
    road.apply_listed(db, _line("reversed"))
    assert _kinds(db) == ["refund"]
    assert not asked


def test_a_reversal_before_its_payment_is_known_is_kept(
    db,  # noqa: F811
    world,
    asked,
) -> None:
    """D-2061, point 6: 150 taken back that isn't here yet: a report."""
    road.apply_listed(db, _line("reversed"))
    road.apply_listed(db, _line("reversed"))
    assert _kinds(db) == ["refund"]


def test_the_call_of_a_listed_refund_leaves_one_open_report(
    db,  # noqa: F811
    world,
    asked,
) -> None:
    world.says()
    assert _take(db) == "paid"
    road.apply_listed(db, _line("reversed"))
    notice = road.payment_notice(
        _line(
            "success",
            observation_kind="refund",
            amount={"amount": "150.00", "currency": "NGN"},
        )
    )
    road._take_refund(db, TENANT, notice, {}, "PAYSTACK", CONNECTION)
    open_ones = db.scalars(
        select(models.ProviderReport.outcome).where(
            models.ProviderReport.closed_at.is_(None)
        )
    ).all()
    assert len(open_ones) == 1
    assert "reported_again" in db.scalars(select(models.ProviderReport.outcome)).all()


def test_the_call_of_a_part_leaves_the_listed_report_open(
    db,  # noqa: F811
    world,
    asked,
) -> None:
    world.says()
    assert _take(db) == "paid"
    road.apply_listed(db, _line("reversed"))
    notice = road.payment_notice(
        _line(
            "success",
            observation_kind="refund",
            amount={"amount": "50.00", "currency": "NGN"},
        )
    )
    road._take_refund(db, TENANT, notice, {}, "PAYSTACK", CONNECTION)
    open_ones = db.scalars(
        select(models.ProviderReport.amount).where(
            models.ProviderReport.closed_at.is_(None)
        )
    ).all()
    # a part doesn't close another's evidence
    assert sorted(open_ones) == [Decimal("50.00"), SUM.amount]


def _refunded(db: Session) -> None:  # noqa: F811
    """A refund made on the provider's own page: no note of ours in it."""
    notice = road.payment_notice(_line("success", observation_kind="refund"))
    road._take_refund(db, TENANT, notice, {}, "PAYSTACK", CONNECTION)


def test_a_refund_without_our_note_is_told_once(db, world) -> None:  # noqa: F811
    world.says()
    assert _take(db) == "paid"
    _refunded(db)
    _refunded(db)
    assert _kinds(db) == ["refund"]


def test_the_call_first_and_the_list_after_leave_one_report(
    db,  # noqa: F811
    world,
    asked,
) -> None:
    world.says()
    assert _take(db) == "paid"
    _refunded(db)
    road.apply_listed(db, _line("reversed"))
    assert _kinds(db) == ["refund"]


@pytest.mark.parametrize(
    "old_connection,old_reference,names",
    [
        (None, "another", 2),  # kept before connections, of another payment
        (OTHER, "a1", 2),  # another merchant account's
        (None, "a1", 1),  # kept before connections, of this payment
        (CONNECTION, "a1", 1),  # this account's own
    ],
)
def test_an_old_report_under_the_bare_id_hides_no_other_account(
    db,  # noqa: F811
    world,
    old_connection,
    old_reference,
    names,
) -> None:
    """Codex, finding 10: merchants A and B may each have an RF-1."""
    world.says()
    assert _take(db) == "paid"
    reports.record_provider_report(
        db,
        scope=SCOPE,
        said=reports.ProviderSaid(
            "refund:RF-1",
            "refund",
            "PAYSTACK",
            old_reference,
            SUM.amount,
            "NGN",
            connection_id=old_connection,
        ),
    )
    notice = road.payment_notice(_line("success", observation_kind="refund"))
    road._take_refund(
        db,
        TENANT,
        notice,
        {"provider_refund_reference": "RF-1"},
        "PAYSTACK",
        CONNECTION,
    )
    assert _kinds(db) == ["refund"] * names


# -- one merchant account per provider (D-2061) --------------------------------


def test_a_second_connection_books_nothing_until_it_is_said(db, world) -> None:  # noqa: F811
    """Point 2: 10,000 of an unanswered connection is a report, never booked."""
    world.says()
    assert _take(db) == "paid"
    world.connections.append((OTHER, "PAYSTACK", True, "Made up"))
    world.answer = None
    said = {"said_amount": SUM.amount, "said_currency": "NGN", "connection_id": OTHER}
    assert _take(db, **said) == "waits_account"
    assert _kinds(db) == ["another_account"]
    assert len(world.queued) == 1


def test_a_payment_on_our_own_ask_is_booked_while_it_is_unanswered(db, world) -> None:  # noqa: F811
    """Point 2: at night, at the upgrade, two connections there already."""
    world.connections.append((OTHER, "PAYSTACK", True, "Made up"))
    world.says()
    assert _take(db) == "paid"
    assert _kinds(db) == []


def test_a_new_key_holds_the_old_asks_money_until_it_is_said(db, world) -> None:  # noqa: F811
    road.merchant_account(db, TENANT, CONNECTION)
    ask = db.scalar(select(models.PaymentIntent))
    ask.account_mark = "first-keys"
    db.flush()
    world.marks[CONNECTION] = "new-keys"
    world.says()
    assert _take(db) == "waits_account"
    assert _kinds(db) == ["another_account"]
    assert not world.queued


def test_two_accounts_one_reference_nobody_asked_for(db, world) -> None:  # noqa: F811
    """A says REF 10,000, B says REF 7,000: two reports, not one."""
    world.connections.append((OTHER, "PAYSTACK", True, "Made up"))
    road.merchant_account(db, TENANT, CONNECTION)
    for connection, amount in ((CONNECTION, SUM.amount), (OTHER, Decimal("70.00"))):
        said = road.AskArgs(
            reference="nobody",
            said_amount=amount,
            said_currency="NGN",
            said_provider="PAYSTACK",
            connection_id=connection,
        )
        assert road.take_payment(_Sessions(db), TENANT, said) == "unknown_reference"
    assert _kinds(db) == ["unknown_reference", "unknown_reference"]


def _new_key(db: Session, world: _World) -> None:  # noqa: F811
    """The same account, a second connection, said so by a person."""
    road.merchant_account(db, TENANT, CONNECTION)
    world.connections.append((OTHER, "PAYSTACK", True, "Made up"))
    road.merchant_account(db, TENANT, OTHER)
    row = db.scalar(
        select(models.ProviderAccount).where(
            models.ProviderAccount.connection_id == OTHER
        )
    )
    accounts.answer_account(
        db, scope=SCOPE, account_id=row.id, answer="same", actor="staff", why="rekeyed"
    )


def _refund_by(db: Session, connection: uuid.UUID, kind: str = "refund") -> None:  # noqa: F811
    notice = road.payment_notice(
        _line(
            "success" if kind == "refund" else "failed",
            observation_kind=kind,
            amount={"amount": "40.00", "currency": "NGN"},
        )
    )
    road._take_refund(
        db,
        TENANT,
        notice,
        {"provider_refund_reference": "RF-1"},
        "PAYSTACK",
        connection,
    )


def test_one_refund_through_the_old_key_and_the_new(db, world) -> None:  # noqa: F811
    """Point 3: "processed" through one, "failed" through the other, is one."""
    world.says()
    assert _take(db) == "paid"
    _new_key(db, world)
    _refund_by(db, CONNECTION)
    _refund_by(db, OTHER, "refund_failed")
    names = db.scalars(
        select(models.PaymentCashOutcome.outcome_reference).order_by(
            models.PaymentCashOutcome.outcome_reference
        )
    ).all()
    assert names == ["RF-1", "RF-1:failed"]


def test_a_refund_of_an_unanswered_connection_is_only_reported(db, world) -> None:  # noqa: F811
    world.says()
    assert _take(db) == "paid"
    world.connections.append((OTHER, "PAYSTACK", True, "Made up"))
    _refund_by(db, OTHER)
    assert db.scalars(select(models.PaymentCashOutcome)).all() == []
    assert _kinds(db) == ["refund"]


def test_an_open_ask_is_asked_through_any_connection_of_the_account(
    db,  # noqa: F811
    world,
    monkeypatch,
) -> None:
    """Point 4: 10,000 paid under the old key, the ask's own switched off."""
    _new_key(db, world)

    def ask(sessions, tenant, reference, *, connection_id):
        world.asked.append(connection_id)
        if connection_id == CONNECTION:
            raise road.ProviderNotAnswering("switched off")
        return world.answer

    monkeypatch.setattr(road, "ask_reference", ask)
    world.says()
    assert _take(db) == "paid"
    assert world.asked == [CONNECTION, OTHER]
    assert len(world.queued) == 1


def test_nothing_is_known_where_the_asks_own_could_not_be_asked(
    db,  # noqa: F811
    world,
    monkeypatch,
) -> None:
    _new_key(db, world)

    def ask(sessions, tenant, reference, *, connection_id):
        if connection_id == CONNECTION:
            raise road.ProviderNotAnswering("switched off")
        return None

    monkeypatch.setattr(road, "ask_reference", ask)
    with pytest.raises(road.ProviderNotAnswering):
        _take(db)


def test_a_wrong_yes_is_a_report_never_already(db, world, monkeypatch) -> None:  # noqa: F811
    """Point 5: one reference, two payment ids. Booked once; the other shows."""
    _new_key(db, world)

    def ask(sessions, tenant, reference, *, connection_id):
        world.says(provider_reference="111" if connection_id == CONNECTION else "222")
        return world.answer

    monkeypatch.setattr(road, "ask_reference", ask)
    assert _take(db) == "paid"
    said = {"said_amount": SUM.amount, "said_currency": "NGN", "connection_id": OTHER}
    assert _take(db, **said) == "another_payment"
    assert _kinds(db) == ["another_account"]
    assert len(world.queued) == 1
    # the same payment said again is not one more
    assert _take(db) == "already"


def test_our_reference_in_place_of_an_id_is_no_id(db, world) -> None:  # noqa: F811
    world.says(provider_reference="a1")
    assert _take(db) == "paid"
    assert db.scalars(select(models.ProviderPaymentId)).all() == []


def test_old_money_without_an_account_belongs_to_the_one_account(db, world) -> None:  # noqa: F811
    """Point 7: paid before connections were kept, refunded through a new key."""
    world.says()
    assert _take(db) == "paid"
    ask = db.scalar(select(models.PaymentIntent))
    ask.connection_id = None
    db.flush()
    _new_key(db, world)
    _refund_by(db, OTHER)
    said = db.scalars(select(models.PaymentCashOutcome.outcome_reference)).all()
    assert said == ["RF-1"]


def test_an_answer_that_came_while_the_provider_was_asked_holds(
    db,  # noqa: F811
    world,
    monkeypatch,
) -> None:
    """Point 8: looked at again in the save that books."""
    road.merchant_account(db, TENANT, CONNECTION)

    def ask(sessions, tenant, reference, *, connection_id):
        row = db.scalar(select(models.ProviderAccount))
        accounts.answer_account(
            db,
            scope=SCOPE,
            account_id=row.id,
            answer="another",
            actor="staff",
            why="not ours",
        )
        return world.answer

    monkeypatch.setattr(road, "ask_reference", ask)
    world.says()
    assert _take(db) == "waits_account"
    assert not world.queued


def test_a_second_payment_of_an_unanswered_connection_beside_a_placed_one(
    db,  # noqa: F811
    world,
) -> None:
    """10,000 placed by hand (no connection), then another connection claims it."""
    world.says()
    assert _take(db) == "paid"
    db.scalar(select(models.PaymentIntent)).connection_id = None
    db.flush()
    world.connections.append((OTHER, "PAYSTACK", True, "Made up"))
    said = {"said_amount": SUM.amount, "said_currency": "NGN", "connection_id": OTHER}
    assert _take(db, **said) == "waits_account"
    assert _kinds(db) == ["another_account"]


class _Cut(Exception):
    pass


class _CutAfterBooking(_Sessions):
    """No save is begun once the money is on the account."""

    @contextlib.contextmanager
    def transaction(self) -> Iterator[Session]:
        if self.session.scalars(select(models.PaymentConfirmation)).all():
            raise _Cut
        yield self.session


def test_a_booked_payment_is_not_left_not_known(db, world) -> None:  # noqa: F811
    """D-2137: the doubt ends in the save that books, not in a later one."""
    provider.note_provider_state(db, scope=SCOPE, reference="a1", state=UNKNOWN)
    road._note_unknown(db, TENANT, "a1")
    assert _kinds(db) == ["not_known"]
    world.says()
    with contextlib.suppress(_Cut):
        road.take_payment(_CutAfterBooking(db), TENANT, road.AskArgs(reference="a1"))
    assert len(db.scalars(select(models.PaymentConfirmation)).all()) == 1
    assert db.scalar(select(models.PaymentIntent)).provider_state == "paid"
    report = db.scalars(select(models.ProviderReport)).one()
    assert report.outcome == "booked_to_customer"


def test_the_yes_and_one_run_end_what_waited(db, world, monkeypatch) -> None:  # noqa: F811
    """C2: 10,000 booked, the list tells it through the unanswered connection."""
    monkeypatch.setattr(road, "outside_paused", lambda db: False)
    monkeypatch.setattr(road, "job_time", lambda context: datetime.now(UTC))
    world.says()
    assert _take(db) == "paid"
    world.connections.append((OTHER, "PAYSTACK", True, "Made up"))
    said = {"said_amount": SUM.amount, "said_currency": "NGN", "connection_id": OTHER}
    assert _take(db, **said) == "waits_account"
    question = db.scalar(
        select(models.ProviderAccount).where(
            models.ProviderAccount.connection_id == OTHER
        )
    )
    accounts.answer_account(
        db,
        scope=SCOPE,
        account_id=question.id,
        answer=accounts.SAME,
        actor="staff",
        why="same account",
    )
    road.ask_unreported(_Sessions(db), None, SimpleNamespace(tenant_id=TENANT))
    report = db.scalars(select(models.ProviderReport)).one()
    assert report.outcome == "same_payment"
    assert len(world.queued) == 1


def test_the_chosen_connection_is_the_account_beside_a_switched_off_one(
    db,  # noqa: F811
    world,
) -> None:
    """C4: two that can take payments at the upgrade, one switched off."""
    world.connections.append((OTHER, "PAYSTACK", True, "Made up"))
    world.chosen = SimpleNamespace(connection_id=CONNECTION, provider="PAYSTACK")
    assert road.merchant_account(db, TENANT, CONNECTION) == "same"
    assert road.merchant_account(db, TENANT, OTHER) == ""


def test_a_reversal_of_money_not_here_names_no_account(db, world) -> None:  # noqa: F811
    road.apply_listed(db, _line("reversed"))
    report = db.scalars(select(models.ProviderReport)).one()
    assert (report.kind, report.billing_account_id) == ("refund", None)


def test_the_same_unknown_money_is_not_reported_twice_after_the_yes(db, world) -> None:  # noqa: F811
    world.connections.append((OTHER, "PAYSTACK", True, "Made up"))
    road.merchant_account(db, TENANT, CONNECTION)
    args = road.AskArgs(
        reference="nobody",
        said_amount=SUM.amount,
        said_currency="NGN",
        said_provider="PAYSTACK",
        connection_id=OTHER,
    )
    assert road.take_payment(_Sessions(db), TENANT, args) == "unknown_reference"
    question = db.scalar(
        select(models.ProviderAccount).where(
            models.ProviderAccount.connection_id == OTHER
        )
    )
    accounts.answer_account(
        db,
        scope=SCOPE,
        account_id=question.id,
        answer=accounts.SAME,
        actor="staff",
        why="same account",
    )
    assert road.take_payment(_Sessions(db), TENANT, args) == "unknown_reference"
    assert _kinds(db) == ["unknown_reference"]


def _in_doubt_and_not_there_before(db, mark: str | None) -> None:  # noqa: F811
    provider.note_provider_state(db, scope=SCOPE, reference="a1", state=UNKNOWN)
    intent = db.scalar(select(models.PaymentIntent))
    intent.not_there_at = datetime.now(UTC) - timedelta(days=8)
    intent.account_mark = mark
    db.flush()


@pytest.mark.parametrize(
    "mark,state", [("first-keys", "not_there"), ("other-keys", "unknown")]
)
def test_the_second_not_there_counts_from_the_key_asked_with(
    db,  # noqa: F811
    world,
    mark: str,
    state: str,
) -> None:
    _in_doubt_and_not_there_before(db, mark)
    _take(db)
    assert db.scalar(select(models.PaymentIntent)).provider_state == state


def test_what_was_said_while_it_was_asked_stands(db, world, monkeypatch) -> None:  # noqa: F811
    """A person says "not taken" between the question and the save: it stays
    "failed", and the answer read earlier changes nothing."""
    _in_doubt_and_not_there_before(db, "first-keys")

    def ask(sessions, tenant, reference, *, connection_id):
        provider.note_provider_state(db, scope=SCOPE, reference="a1", state="failed")
        return None

    monkeypatch.setattr(road, "ask_reference", stand_in(road.ask_reference, ask))
    _take(db)
    assert db.scalar(select(models.PaymentIntent)).provider_state == "failed"
