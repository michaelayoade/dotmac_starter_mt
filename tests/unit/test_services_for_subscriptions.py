"""A subscription whose plan gives a service gets its waiting service."""

from __future__ import annotations

import uuid
from contextlib import nullcontext
from types import SimpleNamespace

import pytest
from dotmac_services import jobs, ports

TENANT, SUBSCRIPTION = uuid.uuid4(), uuid.uuid4()


class _Subscriptions:
    def __init__(self, waiting: tuple[uuid.UUID, ...]) -> None:
        self.waiting = waiting

    def without_service(self, _db, _tenant):
        return self.waiting

    def running_already(self, _db, _tenant):
        return ()

    def facts(self, _db, _tenant, subscription_id):
        return SimpleNamespace(subscription_id=subscription_id)


@pytest.mark.parametrize("waiting", [(), (SUBSCRIPTION,)])
def test_what_needs_a_service_gets_one(
    monkeypatch: pytest.MonkeyPatch, waiting: tuple[uuid.UUID, ...]
) -> None:
    source, made = _Subscriptions(waiting), []
    monkeypatch.setattr(ports, "subscriptions", lambda: source)
    monkeypatch.setattr(jobs, "_served", lambda db, tenant_id: set())
    monkeypatch.setattr(
        jobs,
        "create_from_subscription",
        lambda _db, **given: made.append(given["facts"].subscription_id),
    )
    sessions = SimpleNamespace(transaction=lambda: nullcontext(object()))
    jobs._for_new_subscriptions(sessions, TENANT)
    assert made == list(waiting)


def test_one_that_cannot_be_made_does_not_stop_the_next(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broken, fine = uuid.uuid4(), uuid.uuid4()
    source, made = _Subscriptions((broken, fine)), []

    def create(_db, *, tenant_id, facts):
        if facts.subscription_id == broken:
            raise RuntimeError("its plan is half set up")
        made.append(facts.subscription_id)

    monkeypatch.setattr(ports, "subscriptions", lambda: source)
    monkeypatch.setattr(jobs, "_served", lambda db, tenant_id: set())
    monkeypatch.setattr(jobs, "create_from_subscription", create)
    sessions = SimpleNamespace(transaction=lambda: nullcontext(object()))
    assert jobs._for_new_subscriptions(sessions, TENANT) == ["RuntimeError"]
    assert made == [fine]
