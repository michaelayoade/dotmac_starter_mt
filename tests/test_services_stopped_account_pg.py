"""PostgreSQL cases for D-563: an account's stop holds a service made on it or
moved to it, paying lifts it, and two stopped accounts hold by two causes of
their own. Subscriptions and who stops accounts are stand-ins. Not run.

The last two cases take the application's own order of reports, not the file's
stand-in for it."""

# ruff: noqa: F811
from __future__ import annotations

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from dotmac_customers.models import CustomerAccount
from dotmac_services import events, ports, running
from dotmac_services.contracts import (
    CauseKind,
    CauseSource,
    ServiceStatus,
    SubscriptionFacts,
)
from dotmac_services.models import ServiceCause
from sqlalchemy import create_engine, select, text

from app.example.service_wiring import _report_order
from tests.test_collections_isolation import _tenant_session
from tests.test_services_isolation import migrated  # noqa: F401  (fixture)

NOW = datetime(2027, 3, 20, 10, tzinfo=UTC)


class _Stops:
    """Who is stopped, and the version last said of each account."""

    def __init__(self) -> None:
        self.said: dict[uuid.UUID, tuple[bool, int]] = {}

    def standing(self, _db, _tenant, account, *, keep=False):
        held, version = self.said.get(account, (False, 0))
        return version if held else None

    def ended(self, _db, _tenant, account):
        held, version = self.said.get(account, (True, 0))
        return None if held else version


class _Subscriptions:
    def __init__(self, facts: SubscriptionFacts) -> None:
        self.row = facts
        self.accounts: dict[uuid.UUID, tuple[uuid.UUID, ...]] = {}

    def facts(self, _db, _tenant, _subscription):
        return self.row

    def on_account(self, _db, _tenant, account):
        return self.accounts.get(account, ())


def _order(seen, held, version, active):
    if seen is None or version > seen:
        return "apply"
    if version < seen:
        return "stale"
    return "same" if held == active else "conflict"


def _say(db, tenant, account, *, active, version):
    events.collections_hold(
        SimpleNamespace(
            tenant_id=tenant,
            payload={
                "subject_ref": f"billing-account:{account}",
                "active": active,
                "source_version": version,
            },
        ),
        db,
    )


def _open(db, service_id):
    return sorted(
        db.scalars(
            select(ServiceCause.source_ref).where(
                ServiceCause.service_id == service_id,
                ServiceCause.source == CauseSource.COLLECTIONS,
                ServiceCause.lifted_at.is_(None),
            )
        )
    )


@pytest.fixture
def world(migrated, monkeypatch):
    admin_url, app_url = migrated
    tenant, customer = uuid.uuid4(), uuid.uuid4()
    first, second = uuid.uuid4(), uuid.uuid4()
    admin = create_engine(admin_url)
    with admin.begin() as connection:
        connection.execute(
            text("INSERT INTO public.tenants (id, slug, name) VALUES (:id, 's', 's')"),
            {"id": tenant},
        )
    admin.dispose()
    stops = _Stops()
    facts = SubscriptionFacts(
        subscription_id=uuid.uuid4(),
        customer_id=customer,
        status="active",
        causes=frozenset(),
        billing_account_id=first,
        specification_ref="spec",
        label="made up",
    )
    kept = _Subscriptions(facts)
    monkeypatch.setattr(ports, "account_stop", lambda: stops)
    monkeypatch.setattr(ports, "subscriptions", lambda: kept)
    monkeypatch.setattr(ports, "report_order", lambda: _order)
    monkeypatch.setattr(ports, "logins", lambda: None)
    with _tenant_session(app_url, tenant) as db:
        db.add(
            CustomerAccount(
                id=customer,
                tenant_id=tenant,
                account_number="C-1",
                display_name="Made Up",
            )
        )
        db.flush()
        yield SimpleNamespace(
            db=db,
            tenant=tenant,
            first=first,
            second=second,
            stops=stops,
            subscriptions=kept,
            facts=facts,
        )


def _made(world):
    return running.create_from_subscription(
        world.db, tenant_id=world.tenant, facts=world.facts
    )


def _ref(account):
    return f"hold:billing-account:{account}"


def test_made_on_a_stopped_account_and_paid(world):
    world.stops.said[world.first] = (True, 3)
    row = _made(world)
    assert _open(world.db, row.id) == [_ref(world.first)]
    world.subscriptions.accounts[world.first] = (world.facts.subscription_id,)
    world.stops.said[world.first] = (False, 4)
    _say(world.db, world.tenant, world.first, active=False, version=4)
    assert _open(world.db, row.id) == []
    assert row.status != ServiceStatus.SUSPENDED


def test_moved_between_two_stopped_accounts(world):
    row = _made(world)
    for account, version in ((world.first, 3), (world.second, 5)):
        world.stops.said[account] = (True, version)
        running.follow_account_hold(world.db, row, account, actor_ref="run", now=NOW)
    assert _open(world.db, row.id) == sorted([_ref(world.first), _ref(world.second)])
    # the first is paid and the release was not heard: the run lifts that one
    world.stops.said[world.first] = (False, 6)
    running.lift_ended_holds(world.db, row, actor_ref="run", now=NOW)
    assert _open(world.db, row.id) == [_ref(world.second)]
    # the old saying, heard late, does not put it back
    _say(world.db, world.tenant, world.first, active=True, version=3)
    assert _open(world.db, row.id) == [_ref(world.second)]


def _kept(db, service_id):
    return len(
        db.scalars(
            select(ServiceCause.id).where(ServiceCause.service_id == service_id)
        ).all()
    )


def test_late_and_repeated_reports(world, monkeypatch):
    """A newer report wins, an older one heard late changes nothing (also when
    there was nothing to lift), a repeat counts once, and one version saying two
    things is refused."""
    monkeypatch.setattr(ports, "report_order", lambda: _report_order)
    row = _made(world)
    world.subscriptions.accounts[world.first] = (world.facts.subscription_id,)

    def say(active, version):
        _say(world.db, world.tenant, world.first, active=active, version=version)

    say(False, 4)  # paid, before "not paid" was heard
    say(True, 3)
    assert _open(world.db, row.id) == []
    say(True, 5)
    assert _open(world.db, row.id) == [_ref(world.first)]
    rows = _kept(world.db, row.id)
    say(True, 5)
    assert _open(world.db, row.id) == [_ref(world.first)]
    assert _kept(world.db, row.id) == rows
    with pytest.raises(events.TwoAnswers):
        say(False, 5)
    assert _open(world.db, row.id) == [_ref(world.first)]
    say(False, 6)
    assert _open(world.db, row.id) == []


def test_a_carried_cause_is_lifted_and_a_staff_hold_stays(world, monkeypatch):
    """What sap_0004 carried over has no version: the source's first report
    lifts it, and paying never lifts what staff hold."""
    monkeypatch.setattr(ports, "report_order", lambda: _report_order)
    row = _made(world)
    world.subscriptions.accounts[world.first] = (world.facts.subscription_id,)
    for kind, source, ref in (
        (CauseKind.NOT_PAID, CauseSource.COLLECTIONS, "carried:collections"),
        (CauseKind.HOLD, CauseSource.STAFF, "site-visit"),
    ):
        running.raise_cause(
            world.db,
            tenant_id=world.tenant,
            service_id=row.id,
            kind=kind,
            source=source,
            source_ref=ref,
            actor_ref="migration:sap_0004",
            now=NOW,
        )
    _say(world.db, world.tenant, world.first, active=False, version=1)
    assert _open(world.db, row.id) == []
    assert [
        cause.source_ref
        for cause in running.open_causes(world.db, world.tenant, row.id)
    ] == ["site-visit"]
