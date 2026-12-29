"""Money landing while an order for bought data lapses (D-1852, D-1906).

A real order of 500, its real charge asked and waiting, the real
``settle_orders``: never usable without the invoice, never lapsed with it.
Nothing of the account lock, the charge's state or the month's end is stood in,
only the clock the month's end reads. Made-up figures.
"""

from __future__ import annotations

import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace

import pytest
from dotmac_billing import models as billing_models
from dotmac_billing import module as billing_module
from dotmac_kernel.audit_record import job_run
from dotmac_kernel.permissions import (
    PermissionCatalogue,
    active_permissions,
    install_permissions,
)
from dotmac_money_flows import (
    RatedChargeV1,
    SettledFundsV1,
    SettlementTargetV1,
    SettleState,
    on_settlement_settled,
    settle_confirmation,
)
from dotmac_payments.contracts import PaymentPurpose
from dotmac_usage_rating import charges as usage_charges
from dotmac_usage_rating import jobs as usage_jobs
from dotmac_usage_rating.models import TopUpState, UsageTopUp
from dotmac_usage_rating.periods import Payer
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import make_url

from tests import test_billing_isolation as b
from tests.money_flows_fixtures import (
    _JOBS,
    BASE,
    RecordingTargets,
    assembly_settled,
    assembly_start,
    make_funded_ports,
    make_ports,
    scratch_database,
    seed_payment,
    unrestricted,
)
from tests.past_the_orm import write_past_the_orm
from tests.test_money_flows_paid_waiting_pg import Unready, World


class _IsDatetime(type):
    def __instancecheck__(cls, value) -> bool:
        return isinstance(value, datetime)


class Bought(Unready):
    """The bought data's charge: there while usage rating says it is."""

    def __init__(self) -> None:
        super().__init__()
        self.missing = None

    def read(self, db, *, scope, key):
        if usage_charges.read_bought(db, scope.tenant_id, key) is None:
            return None
        return super().read(db, scope=scope, key=key)


@pytest.fixture(scope="module")
def scratch():
    with scratch_database(with_usage=True) as urls:
        yield urls


class Order:
    def __init__(self, scratch, monkeypatch) -> None:
        self.scratch = scratch
        self.world = World(scratch, monkeypatch)
        self.world.source = Bought()
        self.world.ports = make_funded_ports(self.world.source)
        self.id = uuid.uuid4()
        self.ordered_at = datetime.now(UTC)
        self.now = self.ordered_at
        customer = uuid.uuid4()
        tenant = self.world.scope.tenant_id
        engine = create_engine(scratch[0])
        with engine.begin() as connection:
            write_past_the_orm(
                connection,
                text(
                    "INSERT INTO mod_customers.customer_accounts "
                    "(id, tenant_id, account_number, display_name) "
                    "VALUES (:c, :t, :n, :n)"
                ),
                {"c": customer, "t": tenant, "n": str(customer)[:30]},
            )
            write_past_the_orm(
                connection,
                text(
                    "INSERT INTO mod_usage_rate.usage_top_ups (id, tenant_id, "
                    "service_id, customer_id, period_start, bytes, source_ref, "
                    "price, currency, ordered_at) VALUES (:i, :t, :s, :c, :p, "
                    "1000000000, :r, 500, 'NGN', :at)"
                ),
                {
                    "i": self.id,
                    "t": tenant,
                    "s": uuid.uuid4(),
                    "c": customer,
                    "p": self.ordered_at.date().replace(day=1),
                    "r": str(self.id),
                    "at": self.ordered_at,
                },
            )
        engine.dispose()

        payer = Payer(self.world.account, "standard", False, True)
        payers = SimpleNamespace(payer=lambda *a: payer)
        order = self

        class _Clock(datetime, metaclass=_IsDatetime):
            @classmethod
            def now(cls, tz=None):
                return order.now

        monkeypatch.setattr(usage_charges, "datetime", _Clock)
        monkeypatch.setattr(usage_charges, "payer_port", lambda: payers)
        monkeypatch.setattr(usage_jobs, "payer_port", lambda: payers)
        monkeypatch.setattr(usage_jobs, "running_job", lambda: "job")
        monkeypatch.setattr(usage_jobs, "_from_plans", lambda *a: None)
        monkeypatch.setattr(usage_jobs, "begun_with", lambda *a: None)
        monkeypatch.setattr(
            usage_jobs, "settings_display", lambda *a: SimpleNamespace(timezone=UTC)
        )

        key = usage_charges.bought_key(self.id)
        self.world.source.charges[key] = RatedChargeV1(
            key=key,
            billing_account_id=self.world.account,
            service_ref=None,
            total=b._money("500.00"),
            due_at=BASE,
        )
        self.world.source.evidence[key] = ()
        self.key = key
        assembly_start(scratch, self.world.scope, key, self.world.ports)
        assert self.world.row(key).state == "pending"
        assert self.world.row(key).paid_from is None

    def month_ends(self) -> None:
        self.now = self.ordered_at + timedelta(days=32)

    @contextmanager
    def save(self, pids: list[int]):
        with (
            job_run("fixture.all"),
            b._session(self.scratch[1], self.world.scope) as db,
        ):
            pids.append(db.scalar(text("SELECT pg_backend_pid()")))
            yield db

    def money(self):
        """A payment of 500 the bank confirmed, not yet on the account."""
        with self.world.session() as db:
            payment = seed_payment(
                db,
                self.world.scope,
                purpose=PaymentPurpose.ACCOUNT_CREDIT_DEPOSIT,
                amount="500.00",
                target_reference=f"acct:{self.world.account}",
            )
            db.commit()
        return payment.command()

    def land(self, db, command) -> None:
        targets = RecordingTargets(
            {f"acct:{self.world.account}": SettlementTargetV1(self.world.account)}
        )
        outcome = settle_confirmation(
            db, scope=self.world.scope, command=command, ports=make_ports(targets)
        )
        assert outcome.state is SettleState.SETTLED, outcome
        on_settlement_settled(
            db,
            scope=self.world.scope,
            event=SettledFundsV1(self.world.account, outcome.settlement_id),
            ports=self.world.ports,
        )

    def job(self, pids: list[int], reached: Event | None = None, go=None):
        """The real run; with ``reached``, the order's save is held just before
        it ends."""

        @contextmanager
        def transaction():
            with self.save(pids) as db:
                yield db
                if reached is not None and len(pids) == 2:
                    db.flush()
                    reached.set()
                    assert go.wait(30)
                db.commit()

        outcome = usage_jobs.settle_orders(
            SimpleNamespace(transaction=transaction),
            None,
            SimpleNamespace(tenant_id=self.world.scope.tenant_id),
        )
        assert outcome.counters["failed"] == 0, outcome
        return outcome

    def waits_for_a_lock(self, pids: list[int], place: int) -> None:
        engine = create_engine(
            b._url_for(b._superuser_url(), make_url(self.scratch[0]).database),
            isolation_level="AUTOCOMMIT",
        )
        try:
            with engine.connect() as observer:
                deadline = monotonic() + 15
                while monotonic() < deadline:
                    if len(pids) > place and observer.scalar(
                        text(
                            "SELECT wait_event_type = 'Lock' FROM pg_stat_activity "
                            "WHERE pid = :pid"
                        ),
                        {"pid": pids[place]},
                    ):
                        return
                    sleep(0.01)
        finally:
            engine.dispose()
        pytest.fail("never seen waiting for a lock")

    def state(self) -> TopUpState:
        with self.world.session() as db:
            return db.get(UsageTopUp, self.id).state

    def invoices(self) -> list[Decimal]:
        document = billing_models.BillingDocument
        with self.world.session() as db:
            return list(
                db.scalars(
                    select(document.grand_total).where(
                        document.billing_account_id == self.world.account
                    )
                )
            )

    def free(self) -> Decimal:
        return unrestricted(self.scratch, self.world.scope, self.world.account)


@pytest.fixture
def order(scratch, monkeypatch):
    before = active_permissions()
    install_permissions(PermissionCatalogue.from_manifests([billing_module, _JOBS]))
    try:
        yield Order(scratch, monkeypatch)
    finally:
        install_permissions(before)


def test_paid_in_the_month_and_the_run_after_it(order) -> None:
    command = order.money()
    job_pids: list[int] = []
    with ThreadPoolExecutor(max_workers=1) as pool:
        with order.save([]) as db:
            order.land(db, command)
            order.month_ends()
            running = pool.submit(order.job, job_pids)
            # the second save is the order's: it waits for the account
            order.waits_for_a_lock(job_pids, 1)
            db.commit()
        running.result(timeout=30)

    assert order.state() == TopUpState.usable
    assert order.invoices() == [Decimal("500")]
    assert order.free() == 0


def test_lapsed_first_and_the_money_that_was_waiting_stays(order) -> None:
    command = order.money()
    order.month_ends()
    reached, go = Event(), Event()
    pay_pids: list[int] = []

    def pay() -> None:
        with order.save(pay_pids) as db:
            order.land(db, command)
            db.commit()

    with ThreadPoolExecutor(max_workers=2) as pool:
        try:
            running = pool.submit(order.job, [], reached, go)
            assert reached.wait(30)
            paying = pool.submit(pay)
            order.waits_for_a_lock(pay_pids, 0)
        finally:
            go.set()
        running.result(timeout=30)
        paying.result(timeout=30)

    assert order.state() == TopUpState.lapsed
    assert order.invoices() == []
    assert order.free() == Decimal("500")
    assert order.world.row(order.key).state == "withdrawn"


def test_paid_after_the_month_and_before_the_run(order) -> None:
    order.month_ends()
    paid = order.world.pay("500.00")
    assembly_settled(
        order.scratch,
        order.world.scope,
        SettledFundsV1(order.world.account, paid.settlement_id),
        order.world.ports,
    )
    assert order.world.row(order.key).state == "withdrawn"

    order.job([])

    assert order.state() == TopUpState.lapsed
    assert order.invoices() == []
    assert order.free() == Decimal("500")
