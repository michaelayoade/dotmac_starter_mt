"""An order's own money pays the order's own charges, on a real database.

An order of a month at 100 (keeps a service on) and an installation at 50.
Money arrives for the order, then the charges are started. Made-up figures.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_billing import earmarks, used_value
from dotmac_billing.money_back import give_money_back
from dotmac_money_flows import (
    LineShare,
    OrderOwed,
    bind_order_facts,
    charging,
    funded_charge,
    order_funds,
    order_port,
)
from dotmac_money_flows.contracts import SettlementTargetV1
from dotmac_money_flows.models import FundedChargeInstance
from dotmac_payments import PaymentPurpose
from sqlalchemy import select

from tests import test_billing_isolation as b
from tests.money_flows_fixtures import (
    BASE,
    FakeChargeSource,
    RecordingTargets,
    assembly_settle,
    assembly_start,
    make_funded_ports,
    make_ports,
    new_scope,
    scratch_database,
    seed_account,
    seed_default_terms,
    seed_payment,
    session,
    unrestricted,
)


@pytest.fixture(scope="module")
def scratch():
    with scratch_database() as urls:
        yield urls


class Orders:
    """The owner of the orders: each line's price, and whether it is kept."""

    def __init__(self, account_id):
        self.account_id = account_id
        self.lines: dict = {}  # line -> (order, price, a service line)
        self.billed: set = set()
        self.cancelled: set = set()

    def owed(self, db, tenant_id, order_id):
        total = sum((p for o, p, _ in self.lines.values() if o == order_id), Decimal(0))
        return OrderOwed("SO", self.account_id, b._money(str(total)), waiting=True)

    def order_of_line(self, db, tenant_id, line_id):
        found = self.lines.get(line_id)
        return None if found is None else found[0]

    def shares(self, db, tenant_id, order_id):
        return tuple(
            LineShare(line, price, service and line not in self.billed)
            for line, (order, price, service) in self.lines.items()
            if order == order_id and order not in self.cancelled
        )

    def draws_no_more(self, db, tenant_id, order_id):
        return order_id in self.cancelled

    def paid(self, *args):
        pass

    def taken_back(self, *args, **kwargs):
        pass


class World:
    def __init__(self, scratch, monkeypatch) -> None:
        self.scratch = scratch
        self.scope = new_scope(scratch)
        with session(scratch, self.scope) as db:
            seed_default_terms(db, self.scope)
            self.account = seed_account(db, self.scope).id
            db.commit()
        self.source = FakeChargeSource()
        self.ports = make_funded_ports(self.source)
        self.orders = Orders(self.account)
        monkeypatch.setattr(charging, "charge_ports", lambda: self.ports)
        monkeypatch.setattr(order_port, "enqueue_task", lambda db, **task: None)
        monkeypatch.setattr(order_funds, "enqueue_task", lambda db, **task: None)
        bind_order_facts(self.orders)

    def order(self) -> tuple:
        order, month, install = uuid4(), uuid4(), uuid4()
        self.orders.lines[month] = (order, Decimal("100"), True)
        self.orders.lines[install] = (order, Decimal("50"), False)
        return order, month, install

    def pays(self, order, amount: str):
        with session(self.scratch, self.scope) as db:
            payment = seed_payment(
                db,
                self.scope,
                purpose=PaymentPurpose.ACCOUNT_CREDIT_DEPOSIT,
                amount=amount,
                target_reference=f"order:{order}",
            )
            db.commit()
        targets = RecordingTargets({f"order:{order}": SettlementTargetV1(self.account)})
        return assembly_settle(
            self.scratch, self.scope, payment.command(), make_ports(targets)
        )

    def charge(self, line, total: str, *, service: str | None = None):
        key = self.source.add(
            self.scope,
            self.account,
            str(uuid4()),
            total=total,
            due_at=BASE,
            service_ref=service,
            sale_line=line,
        )
        assembly_start(self.scratch, self.scope, key, self.ports)
        return key

    def state(self, key) -> str:
        with session(self.scratch, self.scope) as db:
            return db.scalar(
                select(FundedChargeInstance.state).where(
                    FundedChargeInstance.charge_ref == funded_charge.charge_ref_for(key)
                )
            )

    def held(self, order) -> Decimal:
        with session(self.scratch, self.scope) as db:
            claims = earmarks.set_aside_for_target(
                db,
                scope=self.scope,
                source_system="sales",
                source_kind="order",
                source_fact_id=str(order),
            )
        return sum((c.held.amount for c in claims), Decimal(0))

    def free(self) -> Decimal:
        return unrestricted(self.scratch, self.scope, self.account)


@pytest.fixture
def world(scratch, monkeypatch):
    yield World(scratch, monkeypatch)
    bind_order_facts(None)


def test_paid_in_full_pays_both_lines_and_leaves_nothing(world) -> None:
    order, month, install = world.order()
    world.pays(order, "150.00")
    assert world.free() == 0

    first = world.charge(month, "100.00", service="service:new")
    second = world.charge(install, "50.00")

    assert world.state(first) == world.state(second) == "discharged"
    assert world.held(order) == 0 and world.free() == 0


def test_the_installation_does_not_wait_for_another_unpaid_month(world) -> None:
    order, month, install = world.order()
    older = world.charge(None, "70.00", service="service:old")
    world.orders.lines.pop(month)
    world.pays(order, "50.00")

    installed = world.charge(install, "50.00")

    assert world.state(older) == "pending"
    assert world.state(installed) == "discharged"
    assert world.held(order) == 0


def test_a_part_deposit_pays_the_service_first(world) -> None:
    order, month, install = world.order()
    world.pays(order, "120.00")

    second = world.charge(install, "50.00")
    first = world.charge(month, "100.00", service="service:new")

    assert world.state(second) == "pending"
    assert world.state(first) == "discharged"
    assert world.held(order) == Decimal("20")


def test_a_month_that_asks_more_than_its_price_leaves_the_installations(
    world,
) -> None:
    order, month, install = world.order()
    world.pays(order, "150.00")

    first = world.charge(month, "107.00", service="service:new")
    second = world.charge(install, "50.00")

    assert world.state(first) == "pending"  # 7 short, nothing free
    assert world.state(second) == "discharged"
    assert world.held(order) == Decimal("100")


def test_another_orders_money_is_never_drawn(world) -> None:
    order, _, install = world.order()
    other, _, other_install = world.order()
    world.pays(other, "150.00")

    mine = world.charge(install, "50.00")

    assert world.state(mine) == "pending"
    assert world.held(other) == Decimal("150") and world.held(order) == 0


def test_a_payment_that_bounced_before_the_bill_pays_nothing(world) -> None:
    order, _, install = world.order()
    paid = world.pays(order, "50.00")
    with session(world.scratch, world.scope) as db:
        give_money_back(
            db,
            scope=world.scope,
            settlement_id=paid.settlement_id,
            amount=b._money("50.00"),
            occurred_at=BASE,
            source_ref=str(uuid4()),
            reason="the bank took it back",
            actor_ref="person",
            numbering=b.NUMBERING,
            never_came_in=True,
        )
        db.commit()

    mine = world.charge(install, "50.00")

    assert world.state(mine) == "pending"
    assert world.held(order) == 0


def test_what_a_cancelled_order_holds_becomes_free_once(world) -> None:
    order, _, _ = world.order()
    world.pays(order, "150.00")
    world.orders.cancelled.add(order)

    for _ in range(2):
        with session(world.scratch, world.scope) as db:
            order_funds.release_order_money(
                db,
                order_funds.ReleaseOrderMoneyArgs(order_id=order),
                SimpleNamespace(tenant_id=world.scope.tenant_id),
            )
            db.commit()

    assert world.held(order) == 0
    assert world.free() == Decimal("150")


def test_what_the_order_paid_on_an_invoice_is_known_and_only_used_days_are_kept(
    world,
) -> None:
    order, month, _ = world.order()
    world.pays(order, "100.00")
    world.charge(month, "100.00", service="service:new")

    with session(world.scratch, world.scope) as db:
        ((invoice, drawn),) = order_funds.drawn_onto(db, world.scope, order).items()
        at_start = used_value(db, scope=world.scope, document_id=invoice, at=BASE)
        later = used_value(
            db, scope=world.scope, document_id=invoice, at=BASE + timedelta(days=400)
        )

    assert drawn == Decimal("100")
    assert at_start == 0 and later == Decimal("100")


def test_two_one_offs_beside_an_unbilled_service_are_counted_the_rest_once(
    world,
) -> None:
    """D-980. The order holds 100, the service of 50 is not billed yet, two
    one-offs ask 60 each: 50 is there for them, once. 70 is left to pay."""
    order, month, first, second = uuid4(), uuid4(), uuid4(), uuid4()
    world.orders.lines[month] = (order, Decimal("50"), True)
    world.orders.lines[first] = (order, Decimal("60"), False)
    world.orders.lines[second] = (order, Decimal("60"), False)
    world.pays(order, "100.00")
    # their charges are of running services, so what is not paid back counts them
    world.charge(first, "60.00", service="service:one")
    world.charge(second, "60.00", service="service:two")

    with session(world.scratch, world.scope) as db:
        left = funded_charge.still_to_pay(
            db, world.scope.tenant_id, world.account, BASE
        )

    assert left == Decimal("70")
