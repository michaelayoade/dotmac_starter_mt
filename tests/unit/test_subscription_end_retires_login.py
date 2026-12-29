"""D-423: the end of a subscription ends its service, and the end of a service
retires its own login. A pause or a debt never does."""

from contextlib import nullcontext
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_customers.manifest import module as customers
from dotmac_network_access import services_partner
from dotmac_network_access.manifest import module as network_access
from dotmac_services import jobs, ports
from dotmac_services.contracts import CauseKind, ServiceStatus
from dotmac_services.manifest import module as services
from dotmac_services.rules import status_of, subscription_causes
from dotmac_subscriptions.manifest import module as subscriptions


@pytest.mark.parametrize("status", ["paused", "suspended", "blocked", "disabled"])
def test_a_pause_or_a_stop_is_no_end(status: str) -> None:
    said = subscription_causes(status, frozenset({"invoice_overdue", "staff"}))
    assert CauseKind.END not in said.values()
    assert (
        status_of(
            started=True, ended=False, open_causes=said.values(), overridden=False
        )
        is not ServiceStatus.TERMINATED
    )


@pytest.mark.parametrize("status", ["cancelled", "expired"])
def test_an_ended_subscription_ends_its_service(status: str) -> None:
    said = subscription_causes(status, frozenset())
    assert said == {"ended": CauseKind.END}


def test_only_a_return_of_the_same_customer_brings_a_login_back(
    monkeypatch,
) -> None:
    drafted: list[str] = []
    asked: list[list[str]] = []

    def revive(db, *, tenant_id, service_ref, former_refs):
        asked.append(list(former_refs))
        return object() if former_refs else None

    monkeypatch.setattr(services_partner, "wanted", lambda *a: True)
    monkeypatch.setattr(services_partner, "revive", revive)
    monkeypatch.setattr(services_partner, "login_name", lambda *a: "n-1")
    monkeypatch.setattr(
        services_partner,
        "draft_login",
        lambda db, **given: drafted.append(given["name"]),
    )
    db = SimpleNamespace(scalar=lambda query: None)
    said = {"number": "S-1", "kind": "internet", "customer_id": uuid4()}
    partner = services_partner.ForServices()
    partner.made(db, uuid4(), service_ref="new", former_refs=["old"], **said)
    assert drafted == []
    partner.made(db, uuid4(), service_ref="other", former_refs=[], **said)
    assert drafted == ["n-1"] and asked == [["old"], []]


def test_every_app_gets_the_links_from_the_modules_themselves() -> None:
    def points(module) -> set[str]:
        return {found.point for found in module.contributions}

    assert "services.logins" in points(network_access)
    assert "services.subscriptions" in points(subscriptions)
    assert "network_access.login_changed" in points(services)
    assert "network_access.customer_numbers" in points(customers)


def test_the_run_makes_a_service_for_each_subscription_without_one(
    monkeypatch,
) -> None:
    subscription = uuid4()
    made: list[object] = []
    source = SimpleNamespace(
        without_service=lambda db, tenant_id: () if made else (subscription,),
        running_already=lambda db, tenant_id: (),
        facts=lambda db, tenant_id, found: found,
    )
    monkeypatch.setattr(ports, "subscriptions", lambda: source)
    monkeypatch.setattr(jobs, "_served", lambda db, tenant_id: set())
    monkeypatch.setattr(
        jobs,
        "create_from_subscription",
        lambda db, *, tenant_id, facts: made.append(facts),
    )
    sessions = SimpleNamespace(transaction=lambda: nullcontext(None))
    jobs._for_new_subscriptions(sessions, uuid4())
    jobs._for_new_subscriptions(sessions, uuid4())
    assert made == [subscription]
