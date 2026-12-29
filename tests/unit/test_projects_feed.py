"""A project from another application stays an offer until a person takes it,
and its list carries no people, customer or money."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.exceptions import ConflictError
from dotmac_projects import project_feed, project_offers, project_share
from dotmac_projects.models import Project
from dotmac_projects.project_offers import OfferStanding
from sqlalchemy.orm import make_transient_to_detached


def _db(found):
    added: list = []
    return SimpleNamespace(scalar=lambda _: found, add=added.append), added


def _record(**sent):
    return SimpleNamespace(
        tenant_id=uuid4(),
        installation_id=uuid4(),
        payload={"id": "7", "record": {"name": "Mast", "number": "P-1", **sent}},
    )


def test_a_new_one_waits() -> None:
    db, added = _db(None)
    project_feed.take(db, _record(due_on="2030-02-01"))
    assert added[0].due_on == date(2030, 2, 1) and added[0].project_id is None


def test_a_change_to_an_accepted_one_waits_for_a_person() -> None:
    offer = SimpleNamespace(
        number="P-1",
        name="Old",
        status=None,
        starts_on=None,
        due_on=None,
        completed_on=None,
        standing=OfferStanding.ACCEPTED,
    )
    project_feed.take(_db(offer)[0], _record())
    assert offer.name == "Mast" and offer.standing == OfferStanding.CHANGED


def test_the_list_says_nothing_else() -> None:
    assert project_share._FIELDS == {
        "number",
        "name",
        "status",
        "starts_on",
        "due_on",
        "completed_on",
    }


def test_what_is_received_is_not_changed_by_hand(monkeypatch) -> None:
    project = Project(id=uuid4(), tenant_id=uuid4(), name="Mast")
    make_transient_to_detached(project)
    project.name = "Changed by hand"
    monkeypatch.setattr(project_offers, "received", lambda *_: True)
    session = SimpleNamespace(info={}, dirty=[project])
    with pytest.raises(ConflictError):
        project_offers._one_writer(session, None, None)


def test_what_this_application_adds_stays_its_own(monkeypatch) -> None:
    project = Project(id=uuid4(), tenant_id=uuid4(), name="Mast")
    make_transient_to_detached(project)
    project.description = "Our own words"
    monkeypatch.setattr(project_offers, "received", lambda *_: True)
    session = SimpleNamespace(info={}, dirty=[project])
    project_offers._one_writer(session, None, None)
