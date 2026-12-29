"""A request shows its price first, is agreed to that price, and is carried out
once, not while the service waits for something."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import dotmac_customers.models  # noqa: F401  the table a request points to
import pytest
from dotmac_kernel.lists import STAFF, ActionRefused
from dotmac_kernel.models import Tenant
from dotmac_kernel.settings_models import DomainSetting
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_service_changes import (
    charged,
    events,
    fee,
    jobs,
    models,
    ports,
    requests,
)
from dotmac_service_changes.contracts import ServiceChangeStatus
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

TENANT = uuid.uuid4()
CUSTOMER = uuid.uuid4()
SERVICE = uuid.uuid4()
NOW = datetime(2026, 12, 1, tzinfo=UTC)
LATER = NOW + timedelta(days=30)
ADDRESS = str(uuid.uuid4())
_FEE = fee.Fee(Decimal("5.00"), "NGN", "standard", False)


class _Services:
    def __init__(self) -> None:
        self.held = ""
        self.owner = CUSTOMER
        self.problem = ""
        self.elsewhere = False
        self.subscription = None
        self.moved: list[str] = []
        self.held_addresses: list[uuid.UUID] = []
        self.holds = 0

    def service_of(self, db, tenant_id, customer_id, said):
        return (SERVICE, "Home") if customer_id == CUSTOMER else None

    def subscription_of(self, db, tenant_id, service_id):
        return self.subscription

    def hold_subscription(self, db, tenant_id, service_id):
        pass

    def charged_elsewhere(self, db, tenant_id, service_id, *, hold=False):
        self.holds += hold
        return self.elsewhere

    def owner_of(self, db, tenant_id, service_id):
        return self.owner

    def held_because(self, db, tenant_id, service_id):
        return self.held

    def is_at(self, db, tenant_id, service_id, address_id):
        return False

    def hold(self, db, tenant_id, service_id, holder, new_site):
        if holder not in self.held_addresses:
            self.held_addresses.append(holder)
        return ""

    def free(self, db, tenant_id, holder):
        if holder in self.held_addresses:
            self.held_addresses.remove(holder)

    def people(self, db, tenant_id, customer_id):
        return []

    def label_of(self, db, tenant_id, service_id):
        return "Home"

    def connection(self, db, tenant_id, service_id):
        return None, None

    def address_after(self, db, tenant_id, service_id, new_site):
        return ""

    def place_of(self, db, tenant_id, customer_id, address_id):
        return "new place" if address_id == ADDRESS else None

    def move(self, db, tenant_id, service_id, **asked):
        self.moved.append(asked["address"])
        return self.problem


class _Plans:
    def __init__(self) -> None:
        self.said = "From the next period: NGN 20.00 (now NGN 10.00)."
        self.possible = True
        self.gone = False
        self.beyond = ""
        self.needs_person = ""
        self.changed: list[uuid.UUID] = []

    def quote(self, db, tenant_id, subscription_id, **asked):
        return self.said, LATER

    def lapsed(self, db, tenant_id, request_id):
        return self.gone

    def can_change(self):
        return self.possible

    def limit(self, db, tenant_id, subscription_id, plan_code):
        return self.beyond

    def closed(self, db, tenant_id, subscription_id, plan_code):
        return ""

    def person(self, db, tenant_id, subscription_id, money):
        return self.needs_person

    def change(self, db, tenant_id, request_id, **asked):
        self.changed.append(request_id)
        return ""


@dataclass
class _Sides:
    services: _Services
    plans: _Plans


@pytest.fixture
def port(monkeypatch: pytest.MonkeyPatch) -> _Sides:
    monkeypatch.setattr(requests, "resolve_value", lambda *a, **k: "next_period")
    monkeypatch.setattr(
        requests, "money_asks", stand_in(requests.money_asks, lambda *a: "overdue")
    )
    sides = _Sides(_Services(), _Plans())
    monkeypatch.setattr(ports, "services_side", lambda: sides.services)
    monkeypatch.setattr(ports, "plans_side", lambda: sides.plans)
    monkeypatch.setattr(
        requests, "move_fee", stand_in(requests.move_fee, lambda *a: None)
    )
    return sides


@pytest.fixture
def ctx(port: _Sides) -> Iterator[SimpleNamespace]:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={
            "schema_translate_map": {
                "mod_servicechanges": None,
                "mod_customers": None,
            }
        },
    )
    DomainSetting.__table__.create(engine)  # the company's zone
    Tenant.__table__.create(engine)
    for name in models.TENANT_TABLES:
        models.metadata_table(name).create(engine)
    with Session(engine) as db:
        db.add(Tenant(id=TENANT, slug="a", name="A"))
        db.flush()
        yield SimpleNamespace(
            db=db, tenant_id=TENANT, now=NOW, actor_id="person:1", audience=STAFF
        )
    engine.dispose()


def _ask(ctx: SimpleNamespace, **values: object) -> models.ServiceChangeRequest:
    record_id = uuid.uuid4()
    given = {"customer_id": CUSTOMER, "requested_offer_reference": "fast", **values}
    requests.ask(ctx, record_id, given)
    return ctx.db.get(models.ServiceChangeRequest, record_id)


def _confirm(ctx: SimpleNamespace, row: models.ServiceChangeRequest, agreed: str):
    return requests.confirm(
        ctx,
        row.id,
        key=None,
        reason="",
        day=None,
        values={"agreed": agreed},
    )


def _visit_done(ctx: SimpleNamespace, request_id: uuid.UUID) -> None:
    said = {"change_request_id": str(request_id), "old_device": "left"}
    events.visit_done(SimpleNamespace(tenant_id=TENANT, payload=said), ctx.db)


def test_asking_shows_the_price_and_changes_nothing(ctx, port) -> None:
    row = _ask(ctx)
    assert row.price_said == f"{port.plans.said} All amounts are without tax."
    assert row.status == ServiceChangeStatus.PENDING
    assert port.plans.changed == []


@pytest.mark.parametrize(
    "values",
    [
        {"requested_offer_reference": ""},
        {"new_address": ADDRESS},
        {"requested_offer_reference": "", "new_address": "someone-else"},
        {"customer_id": uuid.uuid4()},
        {"customer_id": None},
    ],
)
def test_a_request_that_names_no_single_change_of_theirs_is_refused(
    ctx, values
) -> None:
    with pytest.raises(ActionRefused):
        _ask(ctx, **values)


def test_one_open_request_for_a_service(ctx) -> None:
    _ask(ctx)
    with pytest.raises(ActionRefused):
        _ask(ctx)


def test_a_price_that_moved_is_shown_again_before_it_counts(ctx, port) -> None:
    row = _ask(ctx)
    first = row.price_said
    port.plans.said = "From the next period: NGN 30.00 (now NGN 10.00)."
    with pytest.raises(ActionRefused):
        _confirm(ctx, row, first)
    assert (row.status, row.price_said) == (ServiceChangeStatus.PENDING, first)
    requests.reprice(ctx.db, row, ctx.now)
    assert row.price_said.startswith(port.plans.said)
    with pytest.raises(ActionRefused):
        _confirm(ctx, row, first)
    _confirm(ctx, row, row.price_said)
    assert row.status == ServiceChangeStatus.APPROVED


def test_a_plan_change_is_not_agreed_while_none_can_be_made(ctx, port) -> None:
    port.plans.possible = False
    row = _ask(ctx)
    with pytest.raises(ActionRefused):
        _confirm(ctx, row, row.price_said)
    assert row.status == ServiceChangeStatus.PENDING


def test_a_held_service_waits_and_is_carried_out_afterwards(ctx, port) -> None:
    row = _ask(ctx)
    _confirm(ctx, row, row.price_said)
    port.services.held = "Waiting: payment due"
    requests.carry(ctx.db, row, actor_ref="job:changes", now=LATER)
    assert row.status == ServiceChangeStatus.APPROVED
    assert row.stands == port.services.held
    assert port.plans.changed == []
    port.services.held = ""
    requests.carry(ctx.db, row, actor_ref="job:changes", now=LATER)
    assert (row.status, row.stands) == (ServiceChangeStatus.APPLIED, None)


def test_a_half_done_change_says_where_it_stands_and_is_asked_again(ctx, port) -> None:
    row = _ask(ctx, requested_offer_reference="", new_address=ADDRESS)
    assert row.price_said == "No change in price."
    assert row.effective_from.replace(tzinfo=UTC) == NOW
    _confirm(ctx, row, row.price_said)
    requests.carry(ctx.db, row, actor_ref="job:changes", now=LATER)
    assert port.services.moved == []  # its own visit is not done
    _visit_done(ctx, uuid.uuid4())
    assert row.visit_done_at is None
    _visit_done(ctx, row.id)
    port.services.problem = "Waiting: no free address range at the new place"
    requests.carry(ctx.db, row, actor_ref="job:changes", now=LATER)
    assert row.stands == port.services.problem
    port.services.problem = ""
    requests.carry(ctx.db, row, actor_ref="job:changes", now=LATER)
    assert port.services.moved == [ADDRESS, ADDRESS]
    assert row.status == ServiceChangeStatus.APPLIED


class _Sessions:
    def __init__(self, db: Session) -> None:
        self.db = db

    @contextmanager
    def transaction(self) -> Iterator[Session]:
        yield self.db


def test_the_job_carries_out_only_what_is_due(ctx, port, monkeypatch) -> None:
    row = _ask(ctx)
    _confirm(ctx, row, row.price_said)
    monkeypatch.setattr(jobs, "running_job", lambda: "job:changes")
    context = SimpleNamespace(tenant_id=TENANT)
    row.effective_from = datetime.now(UTC) + timedelta(days=1)
    jobs.carry_changes(_Sessions(ctx.db), None, context)
    assert port.plans.changed == []
    row.effective_from = datetime.now(UTC) - timedelta(days=1)
    jobs.carry_changes(_Sessions(ctx.db), None, context)
    assert port.plans.changed == [row.id]
    jobs.carry_changes(_Sessions(ctx.db), None, context)
    assert port.plans.changed == [row.id]


def test_a_customers_picked_plan_names_the_service_too(ctx, port) -> None:
    ctx.audience = "customer"
    with pytest.raises(ActionRefused):
        _ask(ctx, requested_offer_reference="fast")  # a typed code is no pick
    row = _ask(ctx, requested_offer_reference=f"{SERVICE} fast")
    assert (row.requested_offer_reference, row.service_id) == ("fast", SERVICE)


def test_a_plan_the_customer_may_not_choose_is_refused(ctx, port) -> None:
    port.plans.closed = lambda *asked: "This plan isn't offered to this customer."
    ctx.audience = "customer"
    with pytest.raises(ActionRefused):
        _ask(ctx, requested_offer_reference=f"{SERVICE} fast")
    ctx.audience = STAFF
    assert _ask(ctx).requested_offer_reference == "fast"


def test_beyond_a_limit_a_customer_is_refused_and_staff_say_why(ctx, port) -> None:
    port.plans.beyond = "Another family."
    ctx.audience = "customer"
    with pytest.raises(ActionRefused):
        _ask(ctx, requested_offer_reference=f"{SERVICE} fast")
    ctx.audience = STAFF
    row = _ask(ctx)
    with pytest.raises(ActionRefused):
        _confirm(ctx, row, row.price_said)
    requests.confirm_outside(
        ctx,
        row.id,
        key=None,
        reason="asked for it",
        day=None,
        values={"agreed": row.price_said},
    )
    assert (row.status, row.rationale) == (
        ServiceChangeStatus.APPROVED,
        "asked for it",
    )


def test_a_move_fee_is_in_the_price_and_kept_when_agreed(
    ctx, port, monkeypatch
) -> None:
    monkeypatch.setattr(
        requests, "move_fee", stand_in(requests.move_fee, lambda *a: _FEE)
    )
    row = _ask(ctx, requested_offer_reference="", new_address=ADDRESS)
    assert "NGN 5.00" in row.price_said
    _confirm(ctx, row, row.price_said)
    assert (row.move_fee, row.move_fee_currency) == (Decimal("5.00"), "NGN")


def test_an_agreed_move_with_a_fee_holds_the_handover_of_its_service(
    ctx, port, monkeypatch
) -> None:
    # D-1269: agreed and not carried out, then carried out and asked
    monkeypatch.setattr(
        requests, "move_fee", stand_in(requests.move_fee, lambda *a: _FEE)
    )
    port.services.subscription = uuid.uuid4()
    row = _ask(ctx, requested_offer_reference="", new_address=ADDRESS)
    _confirm(ctx, row, row.price_said)
    monkeypatch.setattr(
        charged, "open_charges", stand_in(charged.open_charges, lambda *a: [])
    )
    fees = charged._OpenFees()

    (said,) = fees.open(ctx.db, TENANT, port.services.subscription, NOW)
    assert said == "A move with a fee is agreed: carry it out or cancel it first."
    # another subscription's handover is not held by it
    assert fees.open(ctx.db, TENANT, uuid.uuid4(), NOW) == []

    row.status = ServiceChangeStatus.APPLIED
    asked = charged.fee_key(row.id)
    monkeypatch.setattr(
        charged, "open_charges", stand_in(charged.open_charges, lambda *a: [asked])
    )
    monkeypatch.setattr(charged, "standing_charges", lambda db, tenant, keys: keys)
    (said,) = fees.open(ctx.db, TENANT, port.services.subscription, NOW)
    assert said.startswith("A moving fee is asked and not finished")
    # stopped or paid, it holds nothing
    monkeypatch.setattr(charged, "standing_charges", lambda db, tenant, keys: [])
    assert fees.open(ctx.db, TENANT, port.services.subscription, NOW) == []


def test_a_move_asked_where_the_service_is_charged_elsewhere_has_no_fee_here(
    ctx, port, monkeypatch
) -> None:
    # D-1269: said on the price, so nothing is dropped unsaid
    monkeypatch.setattr(
        requests, "move_fee", stand_in(requests.move_fee, lambda *a: _FEE)
    )
    port.services.elsewhere = True
    row = _ask(ctx, requested_offer_reference="", new_address=ADDRESS)
    assert row.price_said.startswith(requests.FEE_THERE)
    assert "NGN" not in row.price_said
    _confirm(ctx, row, row.price_said)
    assert row.move_fee is None


def test_a_move_priced_before_a_handover_is_not_agreed_at_that_price(
    ctx, port, monkeypatch
) -> None:
    # D-1295: held while it is agreed, and asked again
    monkeypatch.setattr(
        requests, "move_fee", stand_in(requests.move_fee, lambda *a: _FEE)
    )
    row = _ask(ctx, requested_offer_reference="", new_address=ADDRESS)
    assert port.services.holds == 0
    port.services.elsewhere = True
    with pytest.raises(ActionRefused) as refused:
        _confirm(ctx, row, row.price_said)
    assert refused.value.word == requests.PRICE_MOVED
    assert port.services.holds == 1
    assert (row.status, row.move_fee) == (ServiceChangeStatus.PENDING, None)


def test_a_move_with_a_fee_waits_while_nobody_can_be_charged(
    ctx, port, monkeypatch
) -> None:
    monkeypatch.setattr(
        requests, "move_fee", stand_in(requests.move_fee, lambda *a: _FEE)
    )
    monkeypatch.setattr(
        requests, "payer_of", stand_in(requests.payer_of, lambda *a: None)
    )
    row = _ask(ctx, requested_offer_reference="", new_address=ADDRESS)
    _confirm(ctx, row, row.price_said)
    requests.carry(ctx.db, row, actor_ref="job:changes", now=LATER)
    assert row.status == ServiceChangeStatus.APPROVED
    assert port.services.moved == []


def test_a_move_that_holds_an_address_asks_what_serves_the_new_place(
    ctx, port, monkeypatch
) -> None:
    monkeypatch.setattr(
        port.services,
        "address_after",
        lambda db, tenant, service, site: None if site is None else "A stays.",
    )
    with pytest.raises(ActionRefused):
        _ask(ctx, requested_offer_reference="", new_address=ADDRESS)
    row = _ask(
        ctx,
        requested_offer_reference="",
        new_address=ADDRESS,
        served_site=str(uuid.uuid4()),
    )
    assert "A stays." in row.price_said


def test_a_typed_address_is_a_proposal_that_staff_replace(ctx, port) -> None:
    ctx.audience = "customer"
    sent = _ask(ctx, requested_offer_reference="", proposed_address="9 Test Road")
    assert sent.target_address_id is None
    assert sent.price_said == requests.AWAITS.default
    with pytest.raises(ActionRefused):
        _confirm(ctx, sent, sent.price_said)
    with pytest.raises(ActionRefused):
        _ask(ctx)
    ctx.audience = STAFF
    made = _ask(ctx, requested_offer_reference="", new_address=ADDRESS)
    assert sent.status == ServiceChangeStatus.CANCELLED
    assert str(made.target_address_id) == ADDRESS


def test_a_customer_cannot_say_what_serves_them_so_staff_complete_it(
    ctx, port, monkeypatch
) -> None:
    monkeypatch.setattr(port.services, "address_after", lambda *a: None)
    ctx.audience = "customer"
    row = _ask(ctx, requested_offer_reference="", target_address_id=ADDRESS)
    assert row.price_said == requests.AWAITS.default


def test_a_move_to_where_the_service_is_is_refused(ctx, port, monkeypatch) -> None:
    monkeypatch.setattr(port.services, "is_at", lambda *a: True)
    with pytest.raises(ActionRefused):
        _ask(ctx, requested_offer_reference="", new_address=ADDRESS)


def test_a_fee_in_another_currency_is_refused_at_the_price(
    ctx, port, monkeypatch
) -> None:
    monkeypatch.setattr(
        requests, "move_fee", stand_in(requests.move_fee, lambda *a: _FEE)
    )
    monkeypatch.setattr(
        requests,
        "payer_of",
        stand_in(requests.payer_of, lambda *a: fee.Payer(uuid.uuid4(), "USD")),
    )
    with pytest.raises(ActionRefused):
        _ask(ctx, requested_offer_reference="", new_address=ADDRESS)


def test_an_agreed_move_can_be_withdrawn_and_is_not_carried(ctx, port) -> None:
    said = models.ServiceChangeRequest.__kind__.lifecycle.actions
    cancel = next(step for step in said if step.code == "cancel")
    assert "APPROVED" in cancel.from_states
    row = _ask(ctx, requested_offer_reference="", new_address=ADDRESS)
    _confirm(ctx, row, row.price_said)
    _visit_done(ctx, row.id)
    with pytest.raises(ActionRefused):
        requests.cancel(ctx, row.id, key=None, reason="", day=None, values={})
    row.visit_done_at = None
    requests.cancel(ctx, row.id, key=None, reason="", day=None, values={})
    assert row.status == ServiceChangeStatus.CANCELLED
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(jobs, "running_job", lambda: "job:changes")
        jobs.carry_changes(_Sessions(ctx.db), None, SimpleNamespace(tenant_id=TENANT))
    assert port.services.moved == []


def test_an_agreed_move_holds_its_new_address_until_withdrawn_or_failed(
    ctx, port, monkeypatch
) -> None:
    monkeypatch.setattr(port.services, "address_after", lambda *a: "A goes.")
    row = _ask(
        ctx,
        requested_offer_reference="",
        new_address=ADDRESS,
        served_site=str(uuid.uuid4()),
    )
    assert port.services.held_addresses == []
    _confirm(ctx, row, row.price_said)
    assert port.services.held_addresses == [row.id]
    monkeypatch.setattr(
        ports, "visit_failed", stand_in(ports.visit_failed, lambda *a: True)
    )
    requests.keep_hold(ctx.db, row)
    assert port.services.held_addresses == []
    monkeypatch.setattr(
        ports, "visit_failed", stand_in(ports.visit_failed, lambda *a: False)
    )
    requests.keep_hold(ctx.db, row)
    assert port.services.held_addresses == [row.id]
    row.status = ServiceChangeStatus.CANCELLED
    requests.keep_hold(ctx.db, row)
    assert port.services.held_addresses == []


def test_a_move_and_a_plan_change_are_open_together(ctx) -> None:
    _ask(ctx)
    _ask(ctx, requested_offer_reference="", new_address=ADDRESS)
    with pytest.raises(ActionRefused):
        _ask(ctx, requested_offer_reference="", new_address=ADDRESS)


def test_a_lapsed_upgrade_ends_by_itself_and_is_said(ctx, port, monkeypatch) -> None:
    said: list[str] = []
    monkeypatch.setattr(
        ports, "tell", lambda db, row, what, when=None: said.append(what)
    )
    row = _ask(ctx)
    _confirm(ctx, row, row.price_said)
    port.plans.gone = True
    requests.carry(ctx.db, row, actor_ref="job:changes", now=LATER)
    assert row.status == ServiceChangeStatus.CANCELLED
    assert said == ["agreed", "refused"]


def test_installed_on_completes_a_move_only_without_visits(
    ctx, port, monkeypatch
) -> None:
    row = _ask(ctx, requested_offer_reference="", new_address=ADDRESS)
    _confirm(ctx, row, row.price_said)

    def say(day: str):
        return requests.installed_on(
            ctx,
            row.id,
            key=None,
            reason="",
            day=None,
            values={"installed_day": day},
        )

    with pytest.raises(ActionRefused):
        say("2027-01-01")  # not yet
    monkeypatch.setattr(ports, "visit_maker", lambda: lambda *a: "")
    with pytest.raises(ActionRefused):
        say("2026-11-30")  # its visit completes it
    monkeypatch.setattr(ports, "visit_maker", lambda: None)
    say("2026-11-30")
    assert row.visit_done_at is not None


def test_a_visit_of_a_move_not_yet_agreed_does_not_count(ctx, port) -> None:
    row = _ask(ctx, requested_offer_reference="", new_address=ADDRESS)
    _visit_done(ctx, row.id)
    assert row.visit_done_at is None


def test_the_currency_is_checked_again_when_the_move_is_carried(
    ctx, port, monkeypatch
) -> None:
    monkeypatch.setattr(
        requests, "move_fee", stand_in(requests.move_fee, lambda *a: _FEE)
    )
    monkeypatch.setattr(
        requests, "payer_of", stand_in(requests.payer_of, lambda *a: None)
    )
    row = _ask(ctx, requested_offer_reference="", new_address=ADDRESS)
    _confirm(ctx, row, row.price_said)
    _visit_done(ctx, row.id)
    monkeypatch.setattr(
        requests,
        "payer_of",
        stand_in(requests.payer_of, lambda *a: fee.Payer(uuid.uuid4(), "USD")),
    )
    requests.carry(ctx.db, row, actor_ref="job:changes", now=LATER)
    assert row.status == ServiceChangeStatus.APPROVED
    assert port.services.moved == []


def test_beyond_a_limit_a_customer_asks_for_staff_only_when_switched_on(
    ctx, port, monkeypatch
) -> None:
    port.plans.beyond = "The plan is of another family."
    ctx.audience = "customer"
    monkeypatch.setattr(
        requests, "asks_beyond", stand_in(requests.asks_beyond, lambda *a: False)
    )
    with pytest.raises(ActionRefused):
        _ask(ctx, requested_offer_reference=f"{SERVICE} fast", customer_id=CUSTOMER)
    monkeypatch.setattr(
        requests, "asks_beyond", stand_in(requests.asks_beyond, lambda *a: True)
    )
    row = _ask(ctx, requested_offer_reference=f"{SERVICE} fast")
    assert row.price_said.startswith(requests.TEAM_DECIDES)
    # the customer cannot agree it themselves
    with pytest.raises(ActionRefused):
        _confirm(ctx, row, row.price_said)
    assert row.status == ServiceChangeStatus.PENDING
    ctx.audience = STAFF
    requests.confirm_outside(
        ctx,
        row.id,
        key=None,
        reason="agreed by the desk",
        day=None,
        values={"agreed": row.price_said},
    )
    # allowed, and still the owner's to agree
    assert row.status == ServiceChangeStatus.PENDING
    assert not row.price_said.startswith(requests.TEAM_DECIDES)
    ctx.audience = "customer"
    _confirm(ctx, row, row.price_said)
    assert row.status == ServiceChangeStatus.APPROVED


def test_an_agreed_price_or_money_to_pay_goes_to_staff_whatever_the_limits(
    ctx, port, monkeypatch
) -> None:
    port.plans.needs_person = "You have an amount to pay."
    monkeypatch.setattr(
        requests, "asks_beyond", stand_in(requests.asks_beyond, lambda *a: False)
    )
    ctx.audience = "customer"
    row = _ask(ctx, requested_offer_reference=f"{SERVICE} fast", customer_id=CUSTOMER)
    assert row.price_said.startswith(requests.TEAM_DECIDES)
    with pytest.raises(ActionRefused):
        _confirm(ctx, row, row.price_said)
    assert row.status == ServiceChangeStatus.PENDING


def test_money_to_pay_arising_after_asking_sends_it_to_staff(
    ctx, port, monkeypatch
) -> None:
    monkeypatch.setattr(
        requests, "asks_beyond", stand_in(requests.asks_beyond, lambda *a: False)
    )
    ctx.audience = "customer"
    row = _ask(ctx, requested_offer_reference=f"{SERVICE} fast", customer_id=CUSTOMER)
    assert not row.price_said.startswith(requests.TEAM_DECIDES)
    port.plans.needs_person = "You have an amount to pay."
    _confirm(ctx, row, row.price_said)  # not stuck, and nothing agreed
    assert row.status == ServiceChangeStatus.PENDING
    assert row.price_said.startswith(requests.TEAM_DECIDES)
    assert port.plans.changed == []
    with pytest.raises(ActionRefused):
        _confirm(ctx, row, row.price_said)


def test_todays_price_can_be_read_on_a_request_for_staff(
    ctx, port, monkeypatch
) -> None:
    port.plans.beyond = "The plan is of another family."
    monkeypatch.setattr(
        requests, "asks_beyond", stand_in(requests.asks_beyond, lambda *a: True)
    )
    ctx.audience = "customer"
    row = _ask(ctx, requested_offer_reference=f"{SERVICE} fast")
    first = row.price_said
    port.plans.said = "From the next period: NGN 30.00 (now NGN 10.00)."
    requests.reprice(ctx.db, row, ctx.now)
    assert row.price_said != first
    assert row.price_said.startswith(requests.TEAM_DECIDES)


class _AddOns:
    def __init__(self) -> None:
        self.said = "Static address: NGN 5 each period, without tax, from 1 January."
        self.added: list[tuple[str, str]] = []

    def quote(self, db, tenant_id, subscription_id, code, now):
        return self.said if code == "static" else None

    def add(self, db, tenant_id, request_id, subscription_id, code, **asked):
        self.added.append((code, asked["agreed"]))
        return ""


def test_an_add_on_is_shown_agreed_and_added_once(ctx, port, monkeypatch) -> None:
    side = _AddOns()
    monkeypatch.setattr(
        ports, "add_ons_side", stand_in(ports.add_ons_side, lambda *a: side)
    )
    port.services.subscription_of = lambda *a: uuid.uuid4()
    ctx.audience = "customer"
    row = _ask(ctx, requested_offer_reference=f"{SERVICE} +static")
    assert row.price_said == side.said
    assert side.added == []
    _confirm(ctx, row, row.price_said)
    assert row.status == ServiceChangeStatus.APPROVED
    requests.carry(ctx.db, row, actor_ref="job", now=NOW)
    assert row.status == ServiceChangeStatus.APPLIED
    assert side.added == [("static", side.said)]
    assert port.plans.changed == []


def test_an_add_on_is_refused_while_switched_off_and_to_staff(
    ctx, port, monkeypatch
) -> None:
    port.services.subscription_of = lambda *a: uuid.uuid4()
    monkeypatch.setattr(
        ports, "add_ons_side", stand_in(ports.add_ons_side, lambda *a: None)
    )
    ctx.audience = "customer"
    with pytest.raises(ActionRefused):
        _ask(ctx, requested_offer_reference=f"{SERVICE} +static")
    monkeypatch.setattr(
        ports, "add_ons_side", stand_in(ports.add_ons_side, lambda *a: _AddOns())
    )
    ctx.audience = STAFF
    with pytest.raises(ActionRefused):
        _ask(ctx, requested_offer_reference="+static")


def test_without_charging_a_set_fee_is_refused_not_given_away(monkeypatch):
    monkeypatch.setattr(fee, "_ASKER", [])
    monkeypatch.setattr(
        fee,
        "resolve_value",
        lambda db, domain, key, **_: "5.00" if key == fee.MOVE_FEE.key else "NGN",
    )
    with pytest.raises(fee.FeeNotSet):
        fee.move_fee(None, uuid.uuid4())


def test_an_agreed_fee_nothing_can_charge_waits_and_says_so(
    ctx, port, monkeypatch
) -> None:
    monkeypatch.setattr(
        requests, "move_fee", stand_in(requests.move_fee, lambda *a: _FEE)
    )
    row = _ask(ctx, requested_offer_reference="", new_address=ADDRESS)
    _confirm(ctx, row, row.price_said)
    monkeypatch.setattr(fee, "_ASKER", [])
    requests.carry(ctx.db, row, actor_ref="job:changes", now=LATER)
    assert row.status == ServiceChangeStatus.APPROVED
    assert row.stands == "Waiting: the agreed fee can't be charged here"
    assert port.services.moved == []


def test_a_move_is_done_the_day_its_visit_finished(monkeypatch) -> None:
    finished = NOW - timedelta(days=1)
    request = uuid.uuid4()
    visits = SimpleNamespace(done=lambda *a: {request: ("left", finished)})
    monkeypatch.setattr(
        events, "active_contributions", lambda _p: (SimpleNamespace(target=visits),)
    )
    assert events._finished(None, TENANT, request) == finished
