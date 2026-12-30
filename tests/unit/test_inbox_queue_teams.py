"""A queue may name a team, where a module that keeps teams is on (written, not
run)."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

from dotmac_inbox_operations.contracts import MemberKind
from dotmac_inbox_operations.screens import members
from dotmac_workforce import groups


def _db(team):
    return SimpleNamespace(
        execute=lambda q: [(MemberKind.TEAM, team)],
        scalar=lambda q: uuid4(),
    )


def test_a_member_of_a_named_team_may_claim_and_nobody_else(monkeypatch) -> None:
    person, team = uuid4(), uuid4()
    keeper = SimpleNamespace(members=lambda db, t, named: [person])
    monkeypatch.setattr(members, "_teams", lambda: (keeper,))
    assert members.open_to(_db(team), uuid4(), uuid4(), person)
    assert not members.open_to(_db(team), uuid4(), uuid4(), uuid4())


def test_with_nobody_who_keeps_teams_a_team_lets_nobody_in(monkeypatch) -> None:
    monkeypatch.setattr(members, "_teams", lambda: ())
    assert not members.open_to(_db(uuid4()), uuid4(), uuid4(), uuid4())


def test_an_ended_team_has_nobody() -> None:
    tenant = uuid4()
    ended = SimpleNamespace(tenant_id=tenant, active=False)
    db = SimpleNamespace(get=lambda model, key: ended)
    assert groups.team(db, tenant, uuid4()) == []
