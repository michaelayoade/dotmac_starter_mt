"""The other application says in which department somebody works; it is kept and
shown, and gives nothing. Written new, not run."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from uuid import uuid4

from dotmac_staff_workspace.staff_feed import feed


class _Db:
    def __init__(self, offer=None):  # type: ignore[no-untyped-def]
        self.offer, self.added = offer, []

    def scalar(self, *_):  # type: ignore[no-untyped-def]
        return self.offer

    def add(self, row):  # type: ignore[no-untyped-def]
        self.added.append(row)


def _record(version: int, **sent):  # type: ignore[no-untyped-def]
    said = {"name": "Ada Obi", "standing": "employed", "period": None, **sent}
    return SimpleNamespace(
        tenant_id=uuid4(),
        installation_id=uuid4(),
        payload={"id": "7", "version": version, "record": said},
    )


def test_a_new_offer_keeps_the_department() -> None:
    db = _Db()
    feed.take(db, _record(1, department="Field work"))
    assert db.added[0].department == "Field work"


def test_a_source_that_says_none_changes_nothing() -> None:
    offer = SimpleNamespace(
        sent_version=1,
        department="Field work",
        user_party_id=uuid4(),
        standing="employed",
        acted_for=None,
        last_day=date(2026, 1, 1),
    )
    feed.take(_Db(offer), _record(2))
    assert offer.department == "Field work"
    feed.take(_Db(offer), _record(3, department="Support"))
    assert offer.department == "Support"
