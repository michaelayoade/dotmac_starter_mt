"""Suppliers between applications: what may travel, and what arriving does."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

from dotmac_payables import supplier_feed, supplier_share
from dotmac_payables.records import OfferStanding


class Db:
    def __init__(self, held=None):
        self.held, self.added = held, []

    def scalar(self, _statement):
        return self.held

    def add(self, row):
        self.added.append(row)


def _record(**sent):
    return SimpleNamespace(
        tenant_id=uuid4(),
        installation_id=uuid4(),
        payload={"id": "a1", "record": sent},
    )


def test_only_name_email_and_phone_travel():
    row = SimpleNamespace(name="N", email="n@example.test", phone=None)

    assert set(supplier_share._said(row)) == {"name", "email", "phone"}
    assert supplier_share.DECLARATION.contact_fields == {"email", "phone"}


def test_a_new_one_is_only_an_offer():
    db = Db()

    supplier_feed.take(db, _record(name="N", email="n@example.test"))

    assert [(o.other_id, o.name, o.email) for o in db.added] == [
        ("a1", "N", "n@example.test")
    ]


def test_a_change_after_acceptance_waits_for_a_person():
    held = SimpleNamespace(
        name="N", email=None, phone=None, standing=OfferStanding.ACCEPTED
    )

    supplier_feed.take(Db(held), _record(name="New name"))

    assert (held.name, held.standing) == ("New name", OfferStanding.CHANGED)


def test_the_same_again_changes_nothing():
    held = SimpleNamespace(
        name="N", email=None, phone=None, standing=OfferStanding.ACCEPTED
    )

    supplier_feed.take(Db(held), _record(name="N"))

    assert held.standing == OfferStanding.ACCEPTED
