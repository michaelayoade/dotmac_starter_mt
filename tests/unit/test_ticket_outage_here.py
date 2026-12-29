"""Staff who may see outages learn on the ticket that there is one; a customer
reads only the words meant for them (written, not run)."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

from dotmac_services import outages

_AT = datetime(2026, 1, 2, 3, 4, tzinfo=UTC)


def _hit(monkeypatch, customer, said=None):
    row = SimpleNamespace(started_at=_AT, summary="Fibre cut", said=said)
    monkeypatch.setattr(
        outages, "now_for", lambda db, t, asked: [row] if asked == customer else []
    )


def test_nothing_is_said_to_who_may_not_see_outages() -> None:
    held = outages.SAID.for_staff(None, uuid4(), {uuid4()}, lambda right: False)
    assert held == {}


def test_the_oldest_outage_is_said_to_staff_with_its_time(monkeypatch) -> None:
    hit, fine = uuid4(), uuid4()
    _hit(monkeypatch, hit)
    found = outages.SAID.for_staff(None, uuid4(), {hit, fine}, lambda right: True)
    assert found == {hit: "2026-01-02 03:04: Fibre cut"}


def test_a_customer_never_reads_what_staff_wrote(monkeypatch) -> None:
    hit = uuid4()
    _hit(monkeypatch, hit)
    found = outages.SAID.for_customer(None, uuid4(), {hit})
    assert found == [(_AT, "A fault is known on your service")]
    _hit(monkeypatch, hit, said="Back by noon")
    assert outages.SAID.for_customer(None, uuid4(), {hit}) == [(_AT, "Back by noon")]
