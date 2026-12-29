"""A charge paid for while something its invoice needs is missing (D-407).

The money is held for that charge, the day is fixed and the service stays on.
The books say nothing was invoiced until it is. Made-up figures.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from dotmac_billing import DocumentsRefused, holds
from dotmac_billing import models as billing_models
from dotmac_billing.errors import BillingRuleViolation
from dotmac_billing.money_back import give_money_back
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_money_flows import (
    AccountTermsChangedV1,
    SettledFundsV1,
    charging,
    funded_charge,
    reevaluate_account_terms,
    retry_funded_charge,
    service_access,
)
from dotmac_money_flows.models import FundedChargeInstance
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from tests import test_billing_isolation as b
from tests.money_flows_fixtures import (
    BASE,
    FakeChargeSource,
    assembly_settled,
    assembly_start,
    deposit,
    end_for_terms,
    make_funded_ports,
    new_scope,
    scratch_database,
    seed_account,
    seed_customer_terms,
    seed_default_terms,
    session,
    unrestricted,
)


class Unready(FakeChargeSource):
    """A source whose invoices lack something until ``missing`` is cleared."""

    may_withhold = False

    def __init__(self) -> None:
        super().__init__()
        self.missing: str | None = "company_tax_number_missing"
        self.unpriced = False

    def issue_command(self, db, *, scope, key, issue_at):
        if self.missing:
            self.issues.append((key, issue_at))
            raise DocumentsRefused(self.missing, "Set the tax number.")
        return super().issue_command(db, scope=scope, key=key, issue_at=issue_at)

    def read(self, db, *, scope, key):
        if self.unpriced:
            raise DocumentsRefused("tax_rule_missing", "Set the VAT rate.")
        return super().read(db, scope=scope, key=key)

    def dated(self, db, *, scope, key):
        return self.charges.get(key)


@pytest.fixture(scope="module")
def scratch():
    with scratch_database() as urls:
        yield urls


class World:
    def __init__(self, scratch, monkeypatch) -> None:
        self.scratch = scratch
        self.scope = new_scope(scratch)
        with session(scratch, self.scope) as db:
            seed_default_terms(db, self.scope)
            self.account = seed_account(db, self.scope).id
            db.commit()
        self.source = Unready()
        self.ports = make_funded_ports(self.source)
        # try_paid and hold_let_go build their ports from what is composed
        monkeypatch.setattr(charging, "charge_ports", lambda: self.ports)

    def session(self):
        return session(self.scratch, self.scope)

    def pay(self, amount: str):
        return deposit(self.scratch, self.scope, self.account, amount)

    def charge(self, fact: str, total: str = "40.00", due_at=BASE):
        key = self.source.add(
            self.scope,
            self.account,
            fact,
            total=total,
            due_at=due_at,
            service_ref=f"service:{fact}",
        )
        assembly_start(self.scratch, self.scope, key, self.ports)
        return key

    def row(self, key) -> FundedChargeInstance:
        with self.session() as db:
            return db.scalar(
                select(FundedChargeInstance).where(
                    FundedChargeInstance.charge_ref == funded_charge.charge_ref_for(key)
                )
            )

    def off(self, fact: str) -> bool:
        with self.session() as db:
            return service_access(db, self.scope.tenant_id, f"service:{fact}")[0]

    def holds(self) -> list:
        with self.session() as db:
            return list(holds.open_holds(db, self.scope, self.account))

    def try_again(self, key) -> None:
        with self.session() as db:
            funded_charge.try_paid(db, self.scope.tenant_id, key)
            db.commit()

    def bounce(self, settlement_id, amount: str) -> None:
        with self.session() as db:
            give_money_back(
                db,
                scope=self.scope,
                settlement_id=settlement_id,
                amount=b._money(amount),
                occurred_at=BASE,
                source_ref=str(uuid4()),
                reason="the bank took it back",
                actor_ref="person",
                numbering=b.NUMBERING,
                never_came_in=True,
            )
            db.commit()

    def needs_a_look(self, key) -> None:
        """The source's invoice no longer says what the charge says."""
        self.source.missing = None
        self.source.mutators[key] = lambda command: replace(
            command,
            obligation=replace(command.obligation, source_fact_id="another"),
        )
        self.try_again(key)


@pytest.fixture
def world(scratch, monkeypatch) -> World:
    return World(scratch, monkeypatch)


def test_two_charges_and_money_for_one(world) -> None:
    world.pay("40.00")
    first = world.charge("one")
    second = world.charge("two")

    assert world.row(first).paid_from == BASE
    assert world.row(first).state == "pending"
    assert not world.off("one")
    assert world.row(second).paid_from is None
    assert world.off("two")
    assert unrestricted(world.scratch, world.scope, world.account) == 0
    assert [Decimal(hold.amount) for hold in world.holds()] == [Decimal("40")]


def test_a_second_payment_while_the_first_charge_waits(world) -> None:
    world.pay("40.00")
    first = world.charge("one")
    second = world.charge("two")

    more = world.pay("40.00")
    assembly_settled(
        world.scratch,
        world.scope,
        SettledFundsV1(world.account, more.settlement_id),
        world.ports,
    )

    assert world.row(first).paid_from == BASE
    assert world.row(second).paid_from is not None
    assert not world.off("two")
    assert sum(Decimal(hold.amount) for hold in world.holds()) == Decimal("80")


def test_held_money_is_not_paid_back(world) -> None:
    cash = world.pay("40.00")
    world.charge("one")

    with world.session() as db, pytest.raises(BillingRuleViolation) as caught:
        give_money_back(
            db,
            scope=world.scope,
            settlement_id=cash.settlement_id,
            amount=b._money("40.00"),
            occurred_at=BASE,
            source_ref=str(uuid4()),
            reason="asked back",
            actor_ref="person",
            numbering=b.NUMBERING,
            unused_only=True,
        )
    assert caught.value.code == "money_held"


def test_the_invoice_made_later_keeps_the_day_it_was_paid(world) -> None:
    world.pay("40.00")
    key = world.charge("one")

    world.source.missing = None
    world.try_again(key)

    row = world.row(key)
    assert row.state == "discharged"
    assert row.paid_from == BASE
    assert world.source.issues[-1] == (key, BASE)
    assert world.holds() == []
    with world.session() as db:
        hold = db.get(billing_models.FundingHold, row.hold_id)
        assert hold.ended_how == holds.USED
        assert hold.document_id == row.document_id


def test_a_bounced_payment_takes_the_hold_and_the_service_off(world) -> None:
    cash = world.pay("40.00")
    key = world.charge("one")

    world.bounce(cash.settlement_id, "40.00")

    row = world.row(key)
    assert (row.state, row.paid_from, row.hold_id) == ("pending", None, None)
    assert world.off("one")
    assert world.holds() == []


def test_a_bounce_covered_by_other_money_lets_nothing_go(world) -> None:
    world.pay("40.00")
    key = world.charge("one")
    other = world.pay("40.00")

    world.bounce(other.settlement_id, "40.00")

    assert world.row(key).paid_from == BASE
    assert not world.off("one")
    assert len(world.holds()) == 1


def test_at_a_bounce_the_latest_paid_is_let_go_first(world) -> None:
    first_cash = world.pay("40.00")
    world.pay("40.00")
    early = world.charge("early")
    late = world.charge("late", due_at=BASE + timedelta(hours=1))

    world.bounce(first_cash.settlement_id, "40.00")

    assert world.row(early).paid_from == BASE
    assert world.row(late).paid_from is None
    assert world.off("late") and not world.off("early")


def test_a_charge_that_needs_a_look_keeps_its_money(world) -> None:
    world.pay("40.00")
    key = world.charge("one")
    hold_id = world.row(key).hold_id

    world.needs_a_look(key)

    row = world.row(key)
    assert row.state == "attention_required"
    assert (row.paid_from, row.hold_id) == (BASE, hold_id)
    assert not world.off("one")
    assert unrestricted(world.scratch, world.scope, world.account) == 0
    other = world.charge("two")
    assert world.row(other).paid_from is None


def test_try_again_after_the_look_gives_the_first_day(world) -> None:
    world.pay("40.00")
    key = world.charge("one")
    world.needs_a_look(key)
    del world.source.mutators[key]
    row = world.row(key)

    with world.session() as db:
        retry_funded_charge(
            db,
            scope=world.scope,
            instance_id=row.id,
            expected_version=row.version,
            actor_ref="person",
            ports=world.ports,
        )
        db.commit()

    assert world.row(key).state == "discharged"
    assert world.source.issues[-1] == (key, BASE)


def test_a_change_of_terms_does_not_judge_a_paid_charge_again(world) -> None:
    world.pay("40.00")
    key = world.charge("one")
    changed = BASE + timedelta(hours=1)
    with world.session() as db:
        seed_customer_terms(
            db,
            world.scope,
            world.account,
            contract_type="postpaid",
            effective_from=changed,
        )
        outcomes = reevaluate_account_terms(
            db,
            scope=world.scope,
            request=AccountTermsChangedV1(world.account, changed),
            ports=world.ports,
        )
        db.commit()

    assert outcomes == ()
    assert world.row(key).paid_from == BASE
    assert len(world.holds()) == 1


def test_all_of_the_charge_is_held_or_nothing(world, monkeypatch) -> None:
    world.pay("40.00")
    monkeypatch.setattr(
        funded_charge, "_fits", stand_in(funded_charge._fits, lambda *a, **k: True)
    )
    monkeypatch.setattr(
        funded_charge,
        "money_for",
        stand_in(funded_charge.money_for, lambda *a, **k: Decimal("39.99")),
    )

    key = world.charge("one")

    assert world.row(key).paid_from is None
    assert world.holds() == []
    assert world.off("one")


def test_the_period_of_a_paid_charge_needs_no_tax_rate(world) -> None:
    world.pay("40.00")
    key = world.charge("one")
    world.source.unpriced = True
    row = world.row(key)

    with world.session() as db:
        period = funded_charge.paid_period(db, world.scope.tenant_id, row, world.ports)

    assert period == (BASE, end_for_terms(BASE, "monthly"))


def test_a_hold_released_by_itself_is_told_to_the_charge(world) -> None:
    world.pay("40.00")
    key = world.charge("one")
    hold_id = world.row(key).hold_id

    with world.session() as db:
        holds.release_hold(
            db,
            world.scope,
            holds.ReleaseHeldMoney(billing_account_id=world.account, hold_id=hold_id),
        )
        db.commit()

    row = world.row(key)
    assert (row.paid_from, row.hold_id) == (None, None)
    assert world.off("one")
    assert unrestricted(world.scratch, world.scope, world.account) == Decimal("40")


def _update(world: World, key, said: str) -> None:
    with world.session() as db:
        db.execute(
            text(
                f"UPDATE mod_mflows.funded_charge_instances SET {said},"
                " version = version + 1 WHERE charge_ref = :ref"
            ),
            {"ref": funded_charge.charge_ref_for(key)},
        )


@pytest.mark.parametrize(
    "said",
    [
        "paid_from = NULL",
        "hold_id = NULL",
        "paid_from = paid_from + interval '1 day'",
        "state = 'withdrawn'",
    ],
    ids=["no-day", "no-hold", "another-day", "withdrawn-keeping-both"],
)
def test_the_database_refuses_half_a_payment(world, said) -> None:
    world.pay("40.00")
    key = world.charge("one")

    with pytest.raises(DBAPIError):
        _update(world, key, said)


def test_the_database_keeps_what_a_discharged_charge_was_paid_from(world) -> None:
    world.pay("40.00")
    key = world.charge("one")
    world.source.missing = None
    world.try_again(key)

    with pytest.raises(DBAPIError):
        _update(world, key, "paid_from = NULL, hold_id = NULL")
