"""Tickets opened before an outage was declared are offered, and only the ones a
person names are linked (D-954). Not run."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

from dotmac_network_assurance import ticket_link


def _ticket(number: str) -> SimpleNamespace:
    return SimpleNamespace(id=uuid4(), number=number, title="Line down", version=1)


def _link(monkeypatch, numbers):
    offered = [_ticket("T-1"), _ticket("T-2")]
    linked: list[object] = []
    monkeypatch.setattr(ticket_link, "earlier_tickets", lambda *a: offered)
    monkeypatch.setattr(
        ticket_link.links, "add_link", lambda db, **k: linked.append(k["ticket_id"])
    )
    ctx = SimpleNamespace(
        db=None, tenant_id=uuid4(), actor=SimpleNamespace(id=uuid4()), can=None
    )
    done = ticket_link._Tickets().link_earlier(ctx, uuid4(), numbers)
    return done, linked, offered


def test_only_the_ones_named_are_linked(monkeypatch) -> None:
    done, linked, offered = _link(monkeypatch, ["t-2"])
    assert done and linked == [offered[1].id]


def test_a_number_not_offered_links_nothing(monkeypatch) -> None:
    done, linked, _ = _link(monkeypatch, ["T-1", "T-9"])
    assert not done and linked == []


def test_no_number_links_nothing(monkeypatch) -> None:
    done, linked, _ = _link(monkeypatch, [])
    assert not done and linked == []
