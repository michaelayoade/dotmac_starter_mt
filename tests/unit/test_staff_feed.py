"""Closing access on what another application says about its staff. The rules
are taken from the decision of 27 December; the records are stand-ins."""

from __future__ import annotations

from contextlib import nullcontext
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_staff_workspace.staff_feed import actions, closing, feed

NOW = datetime(2030, 1, 10, 12, tzinfo=UTC)
TODAY = date(2030, 1, 10)


def _offer(user, *, standing="left", last_day=date(2030, 1, 9), version=1):
    return SimpleNamespace(
        id=uuid4(),
        tenant_id=None,
        installation_id=uuid4(),
        user_party_id=user,
        standing=standing,
        period=date(2020, 1, 1),
        last_day=last_day,
        sent_version=version,
        acted_for=None,
        acted_at=None,
        held_at=None,
        hold_id=None,
        pause_id=None,
        ended_roles=None,
        linked_by=None,
        name="Made up",
    )


@pytest.fixture
def world(monkeypatch):
    """Offers in memory; what closes, is held and is told is noted."""
    seen = SimpleNamespace(offers=[], closed=[], held=[], told=[], supers=set())
    seen.on = True
    seen.last_super = False
    db = SimpleNamespace(
        scalars=lambda _: iter(seen.offers), get=lambda *_: None, flush=lambda: None
    )

    def leaves(db, tenant, actor, *, party_id, deactivate):
        if party_id in seen.supers and seen.last_super:
            raise ConflictError("the last one")
        seen.closed.append(party_id)
        return party_id in seen.supers

    def held(db, offer, reason, *, source_suspension=False):
        seen.held.append(offer.user_party_id)
        return uuid4()

    replaced = {
        "automatic": lambda *_: seen.on,
        "today_of": lambda db, tenant, now: now.date(),
        "resolve": lambda db, spec, **_: 5 if spec is closing.STOP else 24,
        "has_super_role": lambda db, tenant, user: user in seen.supers,
        "close_leaver": leaves,
        "conflict_savepoint": lambda _: nullcontext(),
        "_signs_in": lambda *_: True,
        "_word_of": lambda *_: None,
        "_hold": held,
        "lift": lambda *_: None,
        "in_use": lambda *_: {o.installation_id for o in seen.offers},
        "offers_of": lambda db, tenant, user, lock=True: [
            o for o in seen.offers if o.user_party_id == user
        ],
        "tell": lambda db, tenant, notice, offer, period: seen.told.append(
            (notice.code, offer.user_party_id)
        ),
    }
    for name, value in replaced.items():
        monkeypatch.setattr(closing, name, value)
    monkeypatch.setattr(
        closing.people,
        "role_slugs",
        stand_in(closing.people.role_slugs, lambda *_: ["finance"]),
    )
    seen.run = lambda now=NOW: closing.run(db, uuid4(), now)
    return seen


def test_nothing_closes_until_it_is_switched_on(world) -> None:
    world.on = False
    world.offers = [_offer(uuid4())]
    assert world.run()["closed"] == 0 and not world.closed


def test_it_closes_after_the_last_day_and_once(world) -> None:
    today = _offer(uuid4(), last_day=TODAY)
    gone = _offer(uuid4())
    world.offers = [today, gone]
    world.run()
    world.run()
    assert world.closed == [gone.user_party_id]


def test_two_employments_close_when_the_last_one_ends(world) -> None:
    user = uuid4()
    other = _offer(user, standing="employed", last_day=None)
    world.offers = [_offer(user), other]
    world.run()
    assert not world.closed
    other.standing, other.last_day = "left", date(2030, 1, 8)
    world.run()
    world.run()
    assert world.closed == [user]


def test_the_stop_reached_in_two_halves(world) -> None:
    first = [_offer(uuid4()) for _ in range(3)]
    world.offers = list(first)
    world.run()
    second = [_offer(uuid4()) for _ in range(4)]
    boss = _offer(uuid4())
    world.supers = {boss.user_party_id}
    world.offers += [*second, boss]
    world.run()
    assert set(world.held) == {o.user_party_id for o in second}
    # while the stop is in force a Super administrator is only named: neither
    # held nor closed
    assert set(world.closed) == {o.user_party_id for o in first}
    assert boss.held_at is not None and boss.hold_id is None
    world.run()
    assert len(world.held) == 4, "held once"


def test_a_super_administrator_s_closing_is_not_counted_for_the_stop(world) -> None:
    bosses = [_offer(uuid4()) for _ in range(2)]
    world.supers = {o.user_party_id for o in bosses}
    world.offers = list(bosses)
    world.run()
    others = [_offer(uuid4()) for _ in range(5)]
    world.offers += others
    world.run()
    assert not world.held
    assert set(world.closed) == {o.user_party_id for o in [*bosses, *others]}


def test_a_suspension_there_holds_a_super_administrator_too(world) -> None:
    boss = _offer(uuid4(), standing="suspended", last_day=None)
    world.offers, world.supers = [boss], {boss.user_party_id}
    world.run()
    assert world.held == [boss.user_party_id] and boss.pause_id is not None


def test_the_last_super_administrator_is_told_and_never_marked(world) -> None:
    boss = _offer(uuid4())
    world.offers, world.supers = [boss], {boss.user_party_id}
    world.last_super = True
    assert world.run()["refused"] == 1
    assert boss.acted_for is None
    assert world.told == [(closing.NOT_CLOSED.code, boss.user_party_id)]


def test_with_no_good_read_a_known_last_day_still_closes(world) -> None:
    # the job reads what is held here: it needs no connection
    known = _offer(uuid4())
    silent = _offer(uuid4(), standing="employed", last_day=None)
    world.offers = [known, silent]
    world.run()
    assert world.closed == [known.user_party_id]


def _take(held, version, period, *, standing="left", last_day="2024-12-31") -> None:
    db = SimpleNamespace(scalar=lambda _: held, add=lambda _: None)
    said = {
        "id": "7",
        "version": version,
        "record": {"standing": standing, "last_day": last_day, "period": period},
    }
    feed.take(
        db,
        SimpleNamespace(tenant_id=uuid4(), installation_id=uuid4(), payload=said),
    )


def test_an_older_message_about_somebody_who_came_back() -> None:
    held = _offer(uuid4(), standing="employed", last_day=None, version=4)
    held.period = date(2025, 1, 1)
    _take(held, 3, "2025-01-01")
    assert (held.standing, held.last_day) == ("employed", None)


@pytest.mark.parametrize("corrected", ["2023-05-01", "2025-05-01"])
def test_a_corrected_start_day_keeps_what_was_answered(corrected) -> None:
    held = _offer(uuid4(), version=4)
    held.period = date(2024, 5, 1)
    held.acted_for = closing.key_of(held)
    _take(held, 5, corrected)
    assert held.period == date.fromisoformat(corrected)
    assert held.acted_for == closing.key_of(held)


@pytest.mark.parametrize("start", ["2030-01-09", "2030-02-01"])
def test_a_start_on_or_after_the_old_last_day_is_asked_again(start) -> None:
    # hired again and gone again between two reads: still "left" on both
    held = _offer(uuid4(), version=4)
    held.acted_for = closing.key_of(held)
    _take(held, 5, start, last_day="2030-03-01")
    assert held.acted_for != closing.key_of(held)


def test_a_newer_message_with_an_earlier_start_day_is_taken() -> None:
    held = _offer(uuid4(), standing="employed", last_day=None, version=4)
    held.period = date(2024, 5, 1)
    _take(held, 5, "2023-05-01")
    assert (held.standing, held.period) == ("left", date(2023, 5, 1))


def test_a_new_employment_after_coming_back_is_not_answered() -> None:
    held = _offer(uuid4(), version=4)
    held.acted_for = closing.key_of(held)
    _take(held, 5, "2025-01-01", standing="employed", last_day=None)
    _take(held, 6, "2025-01-01")
    assert held.acted_for != closing.key_of(held)


def test_a_day_still_to_come_keeps_them_here(world) -> None:
    user = uuid4()
    ended = _offer(user)
    ordered = _offer(user, last_day=date(2030, 3, 1))
    world.offers = [ended, ordered]
    world.run()
    assert not world.closed


def test_a_record_that_vanishes_gives_no_sign_in_back(world) -> None:
    held = _offer(uuid4(), standing="gone")
    held.held_at, held.hold_id = NOW, uuid4()
    world.offers = [held]
    world.run()
    assert held.held_at is not None and held.hold_id is not None


def test_a_corrected_last_day_is_the_same_leaving(world) -> None:
    offer = _offer(uuid4())
    world.offers = [offer]
    world.run()
    offer.last_day = date(2030, 1, 8)
    world.run()
    assert world.closed == [offer.user_party_id]


def test_the_stop_lasts_until_somebody_has_looked(world) -> None:
    waiting = _offer(uuid4())
    waiting.held_at, waiting.hold_id = NOW.replace(year=2029), uuid4()
    late = _offer(uuid4())
    world.offers = [waiting, late]
    world.run()
    assert world.held == [late.user_party_id] and not world.closed


def test_many_suspended_at_once_name_the_super_administrator(world) -> None:
    boss = _offer(uuid4(), standing="suspended", last_day=None)
    rest = [_offer(uuid4(), standing="suspended", last_day=None) for _ in range(5)]
    world.offers, world.supers = [boss, *rest], {boss.user_party_id}
    assert world.run()["named"] == 1
    assert boss.pause_id is None and len(world.held) == 5
    # one run later the five are held already and still count
    assert world.run()["named"] == 1
    assert boss.pause_id is None and len(world.held) == 5


def test_suspensions_keep_counting_however_old_their_holds_are(world) -> None:
    boss = _offer(uuid4(), standing="suspended", last_day=None)
    rest = [_offer(uuid4(), standing="suspended", last_day=None) for _ in range(5)]
    world.offers, world.supers = [boss, *rest], {boss.user_party_id}
    world.run()
    # long after the stop's hours, and nobody has looked
    later = world.run(NOW + timedelta(days=30))
    assert later["named"] == 1 and boss.pause_id is None
    assert world.told[-1] == (closing.SUPER_NAMED.code, boss.user_party_id)


def test_super_administrators_already_closed_spare_the_next(world) -> None:
    first = [_offer(uuid4()) for _ in range(3)]
    world.supers = {o.user_party_id for o in first}
    world.offers = list(first)
    world.run()
    second = [_offer(uuid4()) for _ in range(3)]
    world.supers |= {o.user_party_id for o in second}
    world.offers += second
    assert world.run()["closed"] == 0
    assert set(world.closed) == {o.user_party_id for o in first}
    assert all(o.held_at is not None and o.hold_id is None for o in second)


def test_a_super_administrator_only_named_holds_nobody_else(world) -> None:
    boss = _offer(uuid4())
    boss.held_at = NOW.replace(year=2029)
    other = _offer(uuid4())
    world.supers, world.offers = {boss.user_party_id}, [boss, other]
    world.run()
    assert world.closed == [other.user_party_id] and not world.held


def test_close_all_held_passes_over_whom_it_cannot_close(monkeypatch) -> None:
    mine, last, fine = (_offer(uuid4()) for _ in range(3))
    for offer, name in ((mine, "A"), (last, "B"), (fine, "C")):
        offer.held_at, offer.name = NOW, name
    closed, noted = [], []

    def one(ctx, offer):
        if offer is last:
            raise ActionRefused(actions._NOT_CLOSED)
        closed.append(offer)

    replaced = {
        "_all_held": lambda _: [mine, last, fine],
        "_passed_over": lambda _, o: actions._NOT_YOURS if o is mine else None,
        "_close_one": one,
        "confirm_worked": lambda: None,
        "conflict_savepoint": lambda _: nullcontext(),
        "_recorded": lambda ctx, offer, what, **said: noted.append(offer),
    }
    for name, value in replaced.items():
        monkeypatch.setattr(actions, name, value)
    ctx = SimpleNamespace(db=None)
    actions.close_all_held(ctx, fine.id, {})
    assert closed == [fine] and noted == [mine, last]
