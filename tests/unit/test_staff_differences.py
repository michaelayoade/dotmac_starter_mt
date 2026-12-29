"""Where another application's staff and the users here disagree. Cases written
from the rules of 27 December; the records are stand-ins."""

from __future__ import annotations

from datetime import UTC, date, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_integration import copying
from dotmac_staff_workspace.staff_feed import actions, closing, differences

NOW = datetime(2030, 1, 10, 12, tzinfo=UTC)
TODAY = date(2030, 1, 10)


def _offer(user=None, *, standing="employed", last_day=None, email=None, on=None):
    return SimpleNamespace(
        id=uuid4(),
        installation_id=on,
        user_party_id=user,
        standing=standing,
        last_day=last_day,
        email=email,
        name="Made up",
    )


def _user(*, active=True, email="made.up@example.test"):
    return SimpleNamespace(
        id=uuid4(), display_name="Made up user", is_active=active, email=email
    )


@pytest.fixture
def world(monkeypatch):
    seen = SimpleNamespace(offers=[], users=[], unlinked=[], holds={})
    seen.first, seen.second = uuid4(), uuid4()
    seen.in_use = {seen.first, seen.second}
    seen.whole = {seen.first, seen.second}
    seen.rights = {"staff_workspace.staff_offer.read"}

    def scalars(statement):
        model = statement.column_descriptions[0]["entity"]
        return iter(seen.offers if model is differences.StaffOffer else seen.users)

    replaced = {
        "in_use": lambda *_: seen.in_use,
        "today_of": lambda *_: TODAY,
        "source_of": lambda *_: "made_up_app",
        "known_whole": lambda db, tenant, one: one in seen.whole,
    }
    for name, value in replaced.items():
        monkeypatch.setattr(closing, name, value)
    monkeypatch.setattr(actions, "linked_to_nobody", lambda *_: seen.unlinked)
    monkeypatch.setattr(
        differences.access_holds,
        "current",
        lambda db, tenant, party: seen.holds.get(party),
    )
    ctx = SimpleNamespace(
        db=SimpleNamespace(scalars=scalars),
        tenant_id=uuid4(),
        now=NOW,
        can=lambda code: code in seen.rights,
    )

    def offer(user=None, **how):
        how.setdefault("on", seen.first)
        made = _offer(user.id if user else None, **how)
        seen.offers.append(made)
        if user is not None and user not in seen.users:
            seen.users.append(user)
        return made

    def found():
        return differences.LIST_SPEC.reader.rows(
            ctx, SimpleNamespace(sort_dir="asc"), limit=100
        )

    seen.offer, seen.found = offer, found
    seen.said = lambda: sorted(row["difference"] for row in found())
    return seen


def _words(*kinds):
    return sorted(kind.fallback for kind in kinds)


def test_with_no_offers_the_list_is_empty(world) -> None:
    world.whole = set()
    world.unlinked = [(uuid4(), "Contractor", NOW)]
    assert world.found() == []


def test_a_connection_out_of_use_makes_no_row(world) -> None:
    world.offer(on=uuid4())
    assert world.found() == []


def test_only_the_employed_are_missed_here(world) -> None:
    world.offer()
    world.offer(standing="suspended")
    world.offer(standing="left", last_day=date(2030, 1, 1))
    assert world.said() == _words(differences.NOT_LINKED)


@pytest.mark.parametrize(
    ("last_day", "expected"),
    [
        (date(2030, 1, 9), [differences.STILL_SIGNS_IN]),
        (TODAY, []),
        (None, []),
    ],
)
def test_left_there_waits_for_the_last_day(world, last_day, expected) -> None:
    world.offer(_user(), standing="left", last_day=last_day)
    assert world.said() == _words(*expected)


def test_an_employment_that_goes_on_keeps_them(world) -> None:
    user = _user()
    world.offer(user, standing="left", last_day=date(2030, 1, 1))
    world.offer(user, on=world.second)
    assert world.said() == []


def test_suspended_there_and_still_signing_in(world) -> None:
    user = _user()
    world.offer(user, standing="suspended")
    assert world.said() == _words(differences.SUSPENDED)
    world.holds[user.id] = SimpleNamespace(read_only=False)
    assert world.said() == []


def test_employed_there_with_the_sign_in_off(world) -> None:
    world.offer(_user(active=False))
    assert world.said() == _words(differences.SIGN_IN_OFF)


def test_a_linked_record_gone_from_their_list(world) -> None:
    world.offer(_user(), standing="gone")
    assert world.said() == _words(differences.GONE)


def test_two_addresses_are_shown_beside_each_other(world) -> None:
    world.offer(_user(), email="Made.Up@example.test")
    assert world.found() == []
    other = _user()
    world.offer(other, email="other@example.test")
    ((row),) = world.found()
    assert (row["there"], row["here"]) == ("other@example.test", other.email)


def test_who_does_not_sign_in_as_staff_is_not_named(world) -> None:
    offer = world.offer(_user(), email="other@example.test", standing="gone")
    offer.name = "Their record"
    world.users.clear()
    ((row),) = world.found()
    assert (row["here"], row["person"]["label"]) == ("", "Their record")


def test_nobody_is_unknown_there_until_every_list_is_whole(world) -> None:
    world.unlinked = [(uuid4(), "Contractor", NOW)]
    world.offer(_user())
    world.offer(_user(), on=world.second)
    assert world.said() == _words(differences.UNKNOWN)
    world.whole = {world.first}
    assert world.said() == _words(differences.NOT_WHOLE)


def test_what_their_list_says_of_a_person_asks_the_offer_s_right(world) -> None:
    offer = world.offer(email="other@example.test")
    ((row),) = world.found()
    assert row["person"]["href"].endswith(str(offer.id))
    assert (row["person"]["label"], row["there"]) == ("Made up", offer.email)
    world.rights = set()
    ((row),) = world.found()
    assert row["person"] == {"label": differences.SOMEBODY.fallback, "href": ""}
    assert row["there"] == ""


@pytest.mark.parametrize(
    ("tone", "changed", "agreed"),
    [
        ("positive", None, True),
        ("positive", datetime(2030, 1, 9, tzinfo=UTC), True),
        ("positive", datetime(2030, 1, 11, tzinfo=UTC), False),
        ("warning", None, False),
        ("neutral", None, False),
    ],
)
def test_same_counts_only_after_the_last_change(
    monkeypatch, tone, changed, agreed
) -> None:
    monkeypatch.setattr(copying, "comparison", lambda *_: {"tone": tone})
    monkeypatch.setattr(
        copying, "_last_asked", lambda *_: SimpleNamespace(asked_at=NOW)
    )
    db = SimpleNamespace(
        execute=lambda _: SimpleNamespace(scalar_one_or_none=lambda: changed)
    )
    installation = SimpleNamespace(id=uuid4(), tenant_id=uuid4())
    flow = SimpleNamespace(resource="staff")
    assert copying.agrees(db, installation, flow) is agreed
