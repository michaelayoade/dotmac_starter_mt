"""What an outage's page says of its tickets and of the visits made through
them."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.contributions import ContributionRegistry, install_contributions
from dotmac_network_assurance import definitions, ticket_link, ticket_visits
from dotmac_network_assurance.manifest import module as assurance
from dotmac_ticketing.screens import tickets
from sqlalchemy.dialects import sqlite


def _asked(monkeypatch, *, may: bool) -> dict:
    one, two = uuid4(), uuid4()
    partner = SimpleNamespace(
        target=SimpleNamespace(
            right=ticket_visits.VISITS_READ,
            count=lambda db, tenant, ids: {one: 2, two: 0},
        )
    )
    monkeypatch.setattr(definitions, "active_contributions", lambda point: [partner])
    viewer = SimpleNamespace(holds=lambda right: may)
    scope = SimpleNamespace(tenant_id=uuid4())
    said = definitions._visits_through_tickets(None, scope, [one, two], viewer)
    return {"one": said.get(one), "two": said.get(two)}


def test_visits_are_counted_only_for_who_may_read_visits(monkeypatch) -> None:
    assert _asked(monkeypatch, may=True) == {"one": 2, "two": 0}
    assert _asked(monkeypatch, may=False) == {"one": None, "two": None}


def test_without_a_counter_nothing_is_said() -> None:
    install_contributions(ContributionRegistry([assurance]))
    viewer = SimpleNamespace(holds=lambda right: True)
    scope = SimpleNamespace(tenant_id=uuid4())
    assert definitions._visits_through_tickets(None, scope, [uuid4()], viewer) == {}


def test_the_tickets_shown_are_those_that_carry_this_outage() -> None:
    scope = SimpleNamespace(tenant_id=uuid4())
    asked = tickets._of_outage(scope, str(uuid4())).compile(dialect=sqlite.dialect())
    assert "ticket_links" in str(asked) and "outage" in asked.params.values()
    with pytest.raises(ValueError, match="UUID"):
        tickets._of_outage(scope, "not-an-outage")


def test_the_outage_page_lists_tickets_by_that_filter() -> None:
    (relation,) = ticket_link.module.relations
    assert (relation.of, relation.list_code, relation.filter) == (
        "incident",
        "ticketing.ticket",
        "outage",
    )
