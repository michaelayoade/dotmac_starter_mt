"""Closing leavers' sign-ins on another application's word. Written, never run.

Rules, and what must stand in the tables:
- more leavers at once than the stop allows are all held, none closed, and
  while anybody is held later leavers are held too, run after run;
- two runs of the job at once close one leaver once;
- a Super administrator is closed like anybody, never the last one;
- D-863: a connection that was replaced says nothing any more; the new one
  closes;
- D-863, OPEN HALF (expected to fail, never counted as passed): a restored
  source counts its versions from a lower number again, under a new restore
  mark, and somebody who leaves then is still closed;
- under the SAME mark a lower version is an old message arriving late: it
  changes nothing and nobody is closed.

Modules: staff workspace (composed with the staff flow), integration, access.
Stand-ins: the other application (its records are handed to the flow's apply,
``feed.take``), and the connection's row, planted without a configuration.
The closing is switched on by its own press.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from dotmac_integration.models import TenantConnectorInstallation
from dotmac_kernel import role_rights
from dotmac_kernel.models import Party, UserCredential
from dotmac_staff_workspace.staff_feed import closing, feed
from dotmac_staff_workspace.staff_feed.records import (
    MANAGE,
    StaffClosing,
    StaffOffer,
)
from sqlalchemy import select

from tests.database_cases.shared import Press, at_once, every_right, needs
from tests.scenarios.journey import Held, act, carry_out, make
from tests.scenarios.people import Cast, _grant

LINKER = frozenset({MANAGE, "staff_workspace.staff_offer.read"})
SWITCHER = frozenset(
    {
        "staff_workspace.staff_closing.read",
        "staff_workspace.staff_closing.change",
    }
)


@pytest.fixture(autouse=True)
def composed() -> None:
    needs("staff_workspace", "integration")


def _connection(cast: Cast, admin: str, state: str = "enabled") -> UUID:
    with cast.staff(admin, frozenset()) as ctx:
        row = TenantConnectorInstallation(
            id=uuid4(),
            tenant_id=ctx.tenant_id,
            connector_key="app_feed",
            connector_version="1",
            spi_range=">=1",
            manifest_digest="0" * 64,
            name=f"made-up-{uuid4().hex[:8]}",
            environment="test",
            state=state,
        )
        ctx.db.add(row)
        ctx.db.flush()
        return row.id


def _company(cast: Cast) -> tuple[str, UUID]:
    """(the Super administrator's name, a connection), closing switched on."""
    admin = every_right(cast)
    _signs_in(cast, admin, cast.person(admin))
    connection = _connection(cast, admin)
    held = Held()
    with cast.staff(admin, SWITCHER) as ctx:
        make(
            ctx,
            held,
            f"case:{held.run}:switch",
            "switch",
            "staff_closing",
            given={"name": "Made-up: on"},
        )
    with cast.staff(admin, SWITCHER) as ctx:
        act(ctx, held, f"case:{held.run}:on", "switch", "staff_closing", "turn_on")
        assert ctx.db.scalars(
            select(StaffClosing.automatic).where(
                StaffClosing.tenant_id == ctx.tenant_id
            )
        ).one()
    return admin, connection


def _signs_in(cast: Cast, admin: str, person: UUID) -> None:
    with cast.staff(admin, frozenset()) as ctx:
        ctx.db.add(
            UserCredential(
                tenant_id=ctx.tenant_id,
                party_id=person,
                password_hash="made-up, matches nothing",
            )
        )


def _staff(cast: Cast, admin: str, name: str) -> UUID:
    person = cast.hired(name, role_rights.STAFF_ROLE)
    _signs_in(cast, admin, person)
    return person


def _super(cast: Cast, admin: str, name: str) -> UUID:
    person = _staff(cast, admin, name)
    with cast.staff(admin, frozenset()) as ctx:
        top = role_rights.super_role(ctx.db, ctx.tenant_id)
        _grant(ctx.db, ctx.tenant_id, person, top)
    return person


def _say(
    cast: Cast,
    admin: str,
    connection: UUID,
    other: str,
    version: int,
    standing: str = "left",
    last_day: date | None = None,
    mark: str = "",
) -> UUID:
    """One record of the other application, as the flow applies it."""
    if standing == "left" and last_day is None:
        last_day = datetime.now(UTC).date() - timedelta(days=2)
    with cast.staff(admin, frozenset()) as ctx:
        feed.take(
            ctx.db,
            SimpleNamespace(
                tenant_id=ctx.tenant_id,
                installation_id=connection,
                payload={
                    **({"restore": mark} if mark else {}),
                    "id": other,
                    "version": version,
                    "record": {
                        "name": f"Made-up {other}",
                        "standing": standing,
                        "period": "2020-01-01",
                        "last_day": last_day.isoformat() if last_day else None,
                    },
                },
            ),
        )
        ctx.db.flush()
        return ctx.db.scalars(
            select(StaffOffer.id).where(
                StaffOffer.tenant_id == ctx.tenant_id,
                StaffOffer.installation_id == connection,
                StaffOffer.other_id == other,
            )
        ).one()


def _link(cast: Cast, presser: str, offer: UUID, person: UUID) -> None:
    """ "It is this user"."""
    with cast.staff(presser, LINKER) as ctx:
        carry_out(
            ctx,
            StaffOffer,
            "link",
            offer,
            key=f"case:link:{offer}",
            values={"user": str(person)},
        )


def _leaver(cast: Cast, admin: str, connection: UUID, name: str) -> UUID:
    person = _staff(cast, admin, name)
    _link(cast, admin, _say(cast, admin, connection, name, 1), person)
    return person


def _run(cast: Cast, admin: str = "", at: datetime | None = None) -> None:
    """The job as its runner starts it. ``at``: the job reads the real clock, so
    a later run is its one command with the time said."""
    if at is None:
        cast.run_job("staff_workspace", "staff_closing")
        return
    with cast.staff(admin, frozenset()) as ctx:
        closing.run(ctx.db, ctx.tenant_id, at)


def _signs_in_still(cast: Cast, admin: str, person: UUID) -> bool:
    with cast.staff(admin, frozenset()) as ctx:
        row = ctx.db.get(Party, person)
        assert row is not None
        return bool(row.is_active)


def _held(cast: Cast, admin: str) -> int:
    with cast.staff(admin, frozenset()) as ctx:
        return len(
            ctx.db.scalars(
                select(StaffOffer.id).where(
                    StaffOffer.tenant_id == ctx.tenant_id,
                    StaffOffer.held_at.is_not(None),
                )
            ).all()
        )


def test_as_many_as_the_stop_allows_are_closed(cast: Cast) -> None:
    admin, connection = _company(cast)
    people = [_leaver(cast, admin, connection, f"agent {n}") for n in range(5)]
    _run(cast)
    assert [_signs_in_still(cast, admin, p) for p in people] == [False] * 5
    assert _held(cast, admin) == 0


def test_too_many_at_once_are_held_and_stay_held(cast: Cast) -> None:
    admin, connection = _company(cast)
    people = [_leaver(cast, admin, connection, f"agent {n}") for n in range(6)]
    _run(cast)
    assert _held(cast, admin) == 6
    # an hour later, and one more leaves
    people.append(_leaver(cast, admin, connection, "agent late"))
    later = datetime.now(UTC) + timedelta(hours=1)
    _run(cast, admin, later)
    assert _held(cast, admin) == 7
    # and after the hours the stop counts over
    _run(cast, admin, later + timedelta(hours=30))
    assert _held(cast, admin) == 7
    assert all(_signs_in_still(cast, admin, p) for p in people), "one was closed"


def test_two_runs_at_once_close_one_leaver_once(cast: Cast) -> None:
    admin, connection = _company(cast)
    person = _leaver(cast, admin, connection, "agent one")
    cast.person("second runner")

    def work(ctx):  # type: ignore[no-untyped-def]
        return closing.run(ctx.db, ctx.tenant_id, datetime.now(UTC))

    first, second, waited = at_once(
        cast,
        Press(admin, frozenset(), work),
        Press("second runner", frozenset(), work),
    )
    assert waited, "the two never met: nothing is proven"
    assert first.error is None and second.error is None, (first, second)
    assert (first.value["closed"], second.value["closed"]) == (1, 0)
    assert not _signs_in_still(cast, admin, person)


def test_the_last_super_administrator_is_never_closed(cast: Cast) -> None:
    admin, connection = _company(cast)
    boss = _super(cast, admin, "agent boss")
    first = cast.person(admin)
    _link(cast, admin, _say(cast, admin, connection, "boss", 1), boss)
    _link(cast, "agent boss", _say(cast, admin, connection, "first", 1), first)
    _run(cast)
    _run(cast, admin, datetime.now(UTC) + timedelta(hours=1))
    standing = [p for p in (first, boss) if _signs_in_still(cast, admin, p)]
    assert len(standing) == 1, "both closed, or neither"
    with cast.staff(admin, frozenset()) as ctx:
        assert role_rights.super_administrators(ctx.db, ctx.tenant_id) == set(standing)


def test_a_replaced_connection_says_nothing_any_more(cast: Cast) -> None:
    """D-863, the half that is repaired."""
    admin, old = _company(cast)
    person = _staff(cast, admin, "agent one")
    said = _say(cast, admin, old, "one", 100, "employed")
    _link(cast, admin, said, person)
    with cast.staff(admin, frozenset()) as ctx:
        ctx.db.get_one(TenantConnectorInstallation, old).state = "retired"
    new = _connection(cast, admin)
    _link(cast, admin, _say(cast, admin, new, "one", 1), person)
    _run(cast)
    assert not _signs_in_still(cast, admin, person), "a real leaver was skipped"


def _leaves_after(cast: Cast, later_mark: str) -> tuple[str, UUID]:
    """Employed at version 100 under mark "a", then "left" at version 3 under
    ``later_mark``; the job runs. (The Super administrator's name, the person.)"""
    admin, connection = _company(cast)
    person = _staff(cast, admin, "agent one")
    said = _say(cast, admin, connection, "one", 100, "employed", mark="a")
    _link(cast, admin, said, person)
    _say(cast, admin, connection, "one", 3, mark=later_mark)
    _run(cast)
    return admin, person


@pytest.mark.xfail(
    strict=True, raises=AssertionError, reason="D-863: a restored source"
)
def test_a_restored_source_still_closes_its_leavers(cast: Cast) -> None:
    """D-863, open. The mark is the other application's restore mark."""
    admin, person = _leaves_after(cast, "b")
    assert not _signs_in_still(cast, admin, person), "a real leaver was skipped"


def test_an_old_message_arriving_late_closes_nobody(cast: Cast) -> None:
    """D-1228: somebody who came back keeps their sign-in."""
    admin, person = _leaves_after(cast, "a")
    assert _signs_in_still(cast, admin, person), "somebody who came back was closed"
