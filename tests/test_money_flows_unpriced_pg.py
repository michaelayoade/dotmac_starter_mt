"""A prepaid charge that nothing can price (D-1615): no new warning and no new
stop, and a stopped service runs again once the money covers the price without
its tax. Made-up figures. The refusal comes from the charge port itself; the
run of the stops and the money run are the real ones.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_billing import DocumentsRefused
from dotmac_billing.money_back import give_money_back
from dotmac_kernel.app_health import NOT_WORKING, UNKNOWN, HealthContext
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_money_flows import (
    AccountCreditChangedV1,
    FundedChargeRefused,
    FundedChargeStepFailed,
    charging,
    charging_switch,
    funded_charge,
    health,
    on_account_credit_changed,
    pay_back,
    service_access,
    service_stops_link,
    waiting,
)
from dotmac_money_flows.events import SERVICE_PAID, SERVICE_UNPAID, STOP_PLANNED
from dotmac_money_flows.invoice_setup import WaitingCharge
from dotmac_money_flows.models import FundedChargeInstance
from dotmac_money_flows.service_stops import mark_of
from sqlalchemy import func, select, update

from tests import test_billing_isolation as b
from tests.money_flows_fixtures import (
    BASE,
    FakeChargeSource,
    assembly_start,
    deposit,
    make_funded_ports,
    new_scope,
    scratch_database,
    seed_account,
    seed_default_terms,
    session,
    unrestricted,
)
from tests.past_the_orm import write_past_the_orm


class Unpriced(FakeChargeSource):
    """A source that can't price the facts in ``broken``."""

    may_withhold = False

    def __init__(self) -> None:
        super().__init__()
        self.broken: dict[str, str] = {}  # fact -> the code of the refusal
        self.bare: dict[str, str] = {}  # fact -> the price without tax
        self.unreadable: set[str] = set()  # its source is switched off
        self.no_invoice: set[str] = set()  # something of the company is missing

    def _readable(self, key) -> None:
        if key.source_fact_id in self.unreadable:
            raise FundedChargeRefused("charge_source_unknown")

    def issue_command(self, db, *, scope, key, issue_at):
        if key.source_fact_id in self.no_invoice:
            raise DocumentsRefused("company_tax_number_missing", "Set the number.")
        return super().issue_command(db, scope=scope, key=key, issue_at=issue_at)

    def read(self, db, *, scope, key):
        self._readable(key)
        if code := self.broken.get(key.source_fact_id):
            raise DocumentsRefused(code, "Set the VAT rate.")
        return super().read(db, scope=scope, key=key)

    def dated(self, db, *, scope, key):
        self._readable(key)
        charge = self.charges.get(key)
        said = self.bare.get(key.source_fact_id)
        if charge is None or said is None:
            return charge
        return replace(charge, total=b._money(said))


@pytest.fixture(scope="module")
def scratch():
    with scratch_database() as urls:
        yield urls


class World:
    """One account, with the stops link's followers and nobody else's."""

    def __init__(self, scratch, monkeypatch) -> None:
        self.scratch = scratch
        self.scope = new_scope(scratch)
        with session(scratch, self.scope) as db:
            seed_default_terms(db, self.scope)
            self.account = seed_account(db, self.scope).id
            db.commit()
        self.source = Unpriced()
        self.ports = make_funded_ports(self.source)
        self.sent: list[tuple[str, bool, int]] = []  # (service, off, version)
        self.warned: list[str] = []
        self.without_warning = False
        self.day = 0
        self.start = datetime.now(UTC)
        monkeypatch.setattr(charging, "charge_ports", lambda: self.ports)
        told = {
            SERVICE_UNPAID: (service_stops_link.on_unpaid,),
            SERVICE_PAID: (service_stops_link.on_paid,),
            STOP_PLANNED: (lambda db, t, ref, *a: self.warned.append(ref),),
        }
        for module in (funded_charge, service_stops_link):
            monkeypatch.setattr(module, "followers", lambda on: told.get(on, ()))

        def sent(db, tenant_id, **said):
            self.sent.append(
                (said["service_reference"], said["active"], said["source_version"])
            )

        def free_from(db, tenant_id, ref, *, stops_on, since, now, **said):
            if self.without_warning:
                return now
            if stops_on is None:
                return None
            midnight = datetime(stops_on.year, stops_on.month, stops_on.day, tzinfo=UTC)
            return midnight - timedelta(hours=1)  # the company's midnight

        # this scratch database isn't the kit's copy
        monkeypatch.setattr(charging_switch, "PROVEN", True)  # the lock: its own cases
        link = service_stops_link
        monkeypatch.setattr(link, "send", sent)
        monkeypatch.setattr(link, "free_from", free_from)
        monkeypatch.setattr(link, "reaches_real_people", lambda *a: None)
        monkeypatch.setattr(
            link, "stops_without_warning", lambda *a: self.without_warning
        )

    @contextmanager
    def session(self):
        with session(self.scratch, self.scope) as db:
            yield db
            db.commit()

    def charge(self, fact: str, *, service: str | None = None, **said):
        said.setdefault("total", "40.00")
        key = self.source.add(
            self.scope,
            self.account,
            fact,
            service_ref=f"service:{service or fact}",
            **said,
        )
        self.source.bare[fact] = "37.00"
        assembly_start(self.scratch, self.scope, key, self.ports)
        return key

    def price(self, key, total: str) -> None:
        self.source.charges[key] = replace(
            self.source.charges[key], total=b._money(total)
        )

    def pay(self, amount: str):
        return deposit(self.scratch, self.scope, self.account, amount)

    def money_run(self) -> None:
        with self.session() as db:
            on_account_credit_changed(
                db,
                scope=self.scope,
                request=AccountCreditChangedV1(self.account, None),
                ports=self.ports,
            )

    def stops_run(self, days: int = 1) -> None:
        """The run of the stops, once a day."""
        context = SimpleNamespace(tenant_id=self.scope.tenant_id)
        for _ in range(days):
            context.scheduled_for = self.start + timedelta(days=self.day)
            service_stops_link.catch_up(
                SimpleNamespace(transaction=self.session), None, context
            )
            self.day += 1

    def stop(self) -> None:
        """Notice given on the first run, the stop on its day."""
        self.stops_run(4)

    def off(self, service: str) -> bool:
        with self.session() as db:
            ref = f"service:{service}"
            return service_access(db, self.scope.tenant_id, ref)[0]

    def told(self, service: str) -> bool:
        with self.session() as db:
            mark = mark_of(db, self.scope.tenant_id, f"service:{service}")
            return mark is not None and mark.told

    def row(self, key) -> FundedChargeInstance:
        with self.session() as db:
            return db.scalar(
                select(FundedChargeInstance).where(
                    FundedChargeInstance.charge_ref == funded_charge.charge_ref_for(key)
                )
            )

    def said(self, service: str) -> list[tuple[bool, int]]:
        ref = f"service:{service}"
        return [(off, version) for to, off, version in self.sent if to == ref]


@pytest.fixture
def world(scratch, monkeypatch) -> World:
    return World(scratch, monkeypatch)


def _break(world, *facts: str, code: str = "tax_rule_missing") -> None:
    world.source.broken.update(dict.fromkeys(facts, code))


def _repair(world) -> None:
    world.source.broken.clear()


def _columns(world, key) -> dict:
    row = world.row(key)
    return {
        c.name: getattr(row, c.name) for c in FundedChargeInstance.__table__.columns
    }


def test_1_a_given_notice_passes_without_a_stop_and_is_given_again(world) -> None:
    world.charge("one")
    world.stops_run()
    assert world.warned == ["service:one"]
    _break(world, "one")
    world.stops_run(5)
    assert (world.said("one"), world.warned) == ([], ["service:one"])
    _repair(world)
    world.stops_run()
    assert (world.said("one"), len(world.warned)) == ([], 2)
    world.stops_run(3)
    assert [off for off, _ in world.said("one")] == [True]


def test_2_with_the_money_there_a_stops_run_first_stops_nothing(world) -> None:
    key = world.charge("one")
    world.stops_run()
    _break(world, "one")
    world.pay("40.00")
    world.money_run()
    world.stops_run(3)
    _repair(world)
    world.stops_run()
    assert world.said("one") == []
    world.money_run()
    assert world.row(key).state == "discharged"
    assert len(world.source.issues) == 1
    world.stops_run(5)
    assert [off for off, _ in world.said("one")] == [False]


@pytest.mark.parametrize(("total", "left"), [("45.00", "40.00"), ("30.00", "10.00")])
def test_3_repaired_at_another_rate(world, total, left) -> None:
    key = world.charge("one")
    _break(world, "one")
    world.pay("40.00")
    world.money_run()
    _repair(world)
    world.price(key, total)
    world.money_run()
    world.stops_run(4)
    assert (
        unrestricted(world.scratch, world.scope, world.account) == b._money(left).amount
    )
    assert [off for off, _ in world.said("one")] == [total == "45.00"]


@pytest.mark.parametrize(("paid", "on"), [("37.00", True), ("36.99", False)])
def test_4_a_stopped_service_runs_again_for_the_price_without_tax(
    world, paid, on
) -> None:
    key = world.charge("one")
    world.stop()
    _break(world, "one")
    world.pay(paid)
    before = _columns(world, key)
    world.money_run()
    assert [off for off, _ in world.said("one")] == ([True, False] if on else [True])
    after = _columns(world, key)
    assert after.pop("version") == before.pop("version") + (2 if on else 0)
    after.pop("updated_at"), before.pop("updated_at")
    assert after == before
    assert world.row(key).paid_from is None
    assert world.source.issues == []
    assert not world.told("one") if on else world.told("one")
    if on:
        world.pay("3.00")
        _repair(world)
        world.money_run()
        world.money_run()
        assert world.row(key).state == "discharged"
        assert len(world.source.issues) == 1


def test_5_short_after_the_repair_a_notice_and_a_stop_services_accepts(world) -> None:
    world.charge("one")
    world.stop()
    _break(world, "one")
    world.pay("37.00")
    world.money_run()
    _repair(world)
    world.money_run()
    world.stops_run(4)
    said = world.said("one")
    assert [off for off, _ in said] == [True, False, True]
    versions = [version for _, version in said]
    assert versions == sorted(set(versions))
    world.pay("3.00")
    world.money_run()
    assert world.said("one")[-1][0] is False
    assert world.said("one")[-1][1] > versions[-1]
    assert not world.off("one")


def test_6_money_for_one_of_two_stopped_services(world) -> None:
    world.charge("one")
    world.charge("two")
    world.stop()
    _break(world, "one", "two")
    world.pay("37.00")
    world.money_run()
    assert [off for off, _ in world.said("one")] == [True, False]
    assert [off for off, _ in world.said("two")] == [True]


def test_7_one_charge_that_can_be_priced_keeps_the_ordinary_stop(world) -> None:
    world.charge("one", service="x")
    world.charge("two", service="x")
    _break(world, "one")
    world.stop()
    assert [off for off, _ in world.said("x")] == [True]


def test_8_a_bounce_while_it_cant_be_priced(world) -> None:
    world.charge("one")
    world.stop()
    _break(world, "one")
    cash = world.pay("37.00")
    world.money_run()
    with world.session() as db:
        give_money_back(
            db,
            scope=world.scope,
            settlement_id=cash.settlement_id,
            amount=b._money("37.00"),
            occurred_at=BASE,
            source_ref=str(uuid4()),
            reason="the bank took it back",
            actor_ref="person",
            numbering=b.NUMBERING,
            never_came_in=True,
        )
    world.stops_run(5)
    assert [off for off, _ in world.said("one")] == [True, False]
    notices = len(world.warned)
    _repair(world)
    world.stops_run()
    assert len(world.warned) == notices + 1


@pytest.mark.parametrize(("paid", "on"), [("18.50", True), ("18.49", False)])
def test_9_a_total_that_differs_and_the_share_of_a_running_period(
    world, paid, on
) -> None:
    world.charge(
        "one",
        period_starts_at=BASE - timedelta(days=15),
        period_ends_at=BASE + timedelta(days=15),
    )
    world.stop()
    _break(world, "one", code="total_differs")
    world.stops_run(4)
    assert [off for off, _ in world.said("one")] == [True]
    world.pay(paid)
    world.money_run()
    assert [off for off, _ in world.said("one")] == ([True, False] if on else [True])


def test_10_the_accounts_other_reads_and_services_go_on(world) -> None:
    world.charge("one")
    world.charge("two")
    _break(world, "one")
    world.stop()
    assert world.said("one") == []
    assert [off for off, _ in world.said("two")] == [True]
    with world.session() as db:
        found = funded_charge.waiting_in_order(
            db, world.scope.tenant_id, world.account, BASE
        )
        assert [due is None for _, due, _, _ in found] == [True, False]
        context = SimpleNamespace(
            db=db, tenant_id=world.scope.tenant_id, now=datetime.now(UTC)
        )
        with pytest.raises(ActionRefused) as refused:
            pay_back._asked(context, world.account, {})
        assert refused.value.word == pay_back._UNPRICED


def test_11_the_line_is_urgent_after_the_days_and_goes(world, monkeypatch) -> None:
    """A period that was never asked: listed, with no charge row."""
    broken = [True]

    def price_of(db, scope, charge):
        if broken[0]:
            raise DocumentsRefused("tax_rule_missing", "Set the VAT rate.")

    monkeypatch.setattr(
        charging,
        "charge_of",
        stand_in(charging.charge_of, lambda *a: SimpleNamespace()),
    )
    monkeypatch.setattr(charging, "price_of", price_of)
    key = SimpleNamespace(
        source_system="subscriptions",
        source_kind="recurring_charge_occurrence",
        source_fact_id="never-asked",
        source_fact_version="1",
    )
    tenant = world.scope.tenant_id

    def lines():
        with world.session() as db:
            return health.UNPRICED.read(HealthContext(None, db, tenant))

    with world.session() as db:
        waiting.keep(
            db,
            tenant,
            key,
            world.account,
            DocumentsRefused("tax_rule_missing", "Set the VAT rate."),
        )
    (line,) = lines()
    assert (line.name, line.state) == ("Set the VAT rate.", UNKNOWN)
    with world.session() as db:
        write_past_the_orm(
            db,
            update(WaitingCharge)
            .where(WaitingCharge.tenant_id == tenant)
            .values(since=func.now() - timedelta(days=3)),
        )
    (line,) = lines()
    assert line.state == NOT_WORKING
    broken[0] = False
    (line,) = lines()
    assert line.value == "None"


def test_12_two_runs_at_once_and_a_repeat(world) -> None:
    key = world.charge("one")
    world.stop()
    _break(world, "one")
    world.pay("40.00")

    def at_once():
        # the outer session keeps the permissions installed for both threads
        with world.session(), ThreadPoolExecutor(2) as pool:
            for run in [pool.submit(world.money_run) for _ in range(2)]:
                run.result()

    at_once()
    world.money_run()
    assert [off for off, _ in world.said("one")] == [True, False]
    _repair(world)
    at_once()
    world.money_run()
    assert world.row(key).state == "discharged"
    assert len(world.source.issues) == 1


def test_13_chosen_without_warning(world) -> None:
    key = world.charge("one")
    world.without_warning = True
    _break(world, "one")
    world.pay("40.00")
    world.money_run()
    world.stops_run(3)
    _repair(world)
    world.stops_run()
    assert world.said("one") == []
    world.money_run()
    assert world.row(key).state == "discharged"
    world.stops_run(2)
    assert [off for off, _ in world.said("one")] == [False]


def test_a_held_payment_bounces_while_the_source_is_off(world) -> None:
    world.source.no_invoice.add("one")
    cash = world.pay("40.00")
    key = world.charge("one")
    assert world.row(key).paid_from is not None
    world.source.unreadable.add("one")
    with world.session() as db:
        give_money_back(
            db,
            scope=world.scope,
            settlement_id=cash.settlement_id,
            amount=b._money("40.00"),
            occurred_at=BASE,
            source_ref=str(uuid4()),
            reason="the bank took it back",
            actor_ref="person",
            numbering=b.NUMBERING,
            never_came_in=True,
        )
    assert world.row(key).paid_from is None


def test_one_unreadable_charge_leaves_the_others_their_notice(world) -> None:
    for fact in ("one", "two", "three"):
        world.charge(fact)
    world.source.unreadable.add("two")
    world.day = 3  # their marks are interrupted: all are looked at anew
    world.stops_run()
    assert {"service:one", "service:three"} <= set(world.warned)


def test_an_unreadable_charge_on_the_account_is_still_set_apart(world) -> None:
    world.charge("one")
    two = world.charge("two")
    world.stop()
    _break(world, "one")
    world.source.unreadable.add("two")
    world.pay("37.00")
    with pytest.raises(FundedChargeStepFailed) as failed:
        world.money_run()
    assert failed.value.instance_id == world.row(two).id
    assert [off for off, _ in world.said("one")] == [True]


def test_the_line_prices_one_charge_a_reason_and_twenty_reasons(
    world, monkeypatch
) -> None:
    priced: list[str] = []

    def price_of(db, scope, charge):
        priced.append(charge.fact)
        raise DocumentsRefused("tax_rule_missing", "Set the VAT rate.")

    monkeypatch.setattr(
        charging,
        "charge_of",
        lambda db, t, key: SimpleNamespace(fact=key.source_fact_id),
    )
    monkeypatch.setattr(charging, "price_of", price_of)
    tenant = world.scope.tenant_id

    def keep(db, fact: str, reason: str) -> None:
        key = SimpleNamespace(
            source_system="subscriptions",
            source_kind="recurring_charge_occurrence",
            source_fact_id=fact,
            source_fact_version="1",
        )
        refused = DocumentsRefused("tax_rule_missing", reason)
        waiting.keep(db, tenant, key, world.account, refused)

    def lines():
        with world.session() as db:
            return health.UNPRICED.read(HealthContext(None, db, tenant))

    with world.session() as db:
        for number in range(500):
            keep(db, f"many-{number}", f"reason {number % 3}")
    assert len(lines()) == 3
    assert len(priced) == 3

    with world.session() as db:
        for number in range(3, 21):
            keep(db, f"more-{number}", f"reason {number}")
    priced.clear()
    found = lines()
    assert len(priced) == 20
    assert [line.name for line in found][-1] == "Other reasons"
    assert found[-1].value.startswith("1 waiting for 1 more reasons")


@pytest.mark.parametrize(
    ("answers", "listed"),
    [
        (["unreadable"], True),
        (["gone", "refused"], True),
        (["gone", "priced"], False),
        (["gone"] * 5 + ["refused"], False),
        (["unreadable", "priced"], False),
        (["unreadable", "refused"], True),
        (["over", "refused"], True),
    ],
)
def test_a_reason_is_judged_by_a_charge_that_is_still_asked(
    world, monkeypatch, answers, listed
) -> None:
    said = {f"charge-{number}": answer for number, answer in enumerate(answers)}

    def charge_of(db, tenant_id, key):
        answer = said[key.source_fact_id]
        if answer == "unreadable":
            raise FundedChargeRefused("charge_source_unknown")
        return None if answer == "gone" else SimpleNamespace(answer=answer)

    def price_of(db, scope, charge):
        if charge.answer == "over":
            raise DocumentsRefused("period_over", "The period is over.")
        if charge.answer == "refused":
            raise DocumentsRefused("tax_rule_missing", "Set the VAT rate.")

    monkeypatch.setattr(charging, "charge_of", charge_of)
    monkeypatch.setattr(charging, "price_of", price_of)
    tenant = world.scope.tenant_id
    # one save each: the order of asking is the order of listing
    for fact in said:
        key = SimpleNamespace(
            source_system="subscriptions",
            source_kind="recurring_charge_occurrence",
            source_fact_id=fact,
            source_fact_version="1",
        )
        with world.session() as db:
            refused = DocumentsRefused("tax_rule_missing", "Set the VAT rate.")
            waiting.keep(db, tenant, key, world.account, refused)
    with world.session() as db:
        (line,) = health.UNPRICED.read(HealthContext(None, db, tenant))
    assert (line.value != "None") is listed
