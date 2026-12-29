"""A suspension told by another application holds a Super administrator; a
person who is none still can't, and neither can a job that doesn't say so."""

from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel import access_holds, sessions
from dotmac_kernel.role_rights import RoleRightsRefusal
from dotmac_kernel.testing.stand_ins import stand_in


@pytest.fixture
def world(monkeypatch):
    seen = SimpleNamespace(added=[], last=False)

    def guard(*_):
        raise RoleRightsRefusal("Only a Super administrator may do this to one.")

    def keeping(*_):
        if seen.last:
            raise RoleRightsRefusal("this would leave nobody")
        return nullcontext()

    catalogue = SimpleNamespace(codes=lambda: ["a"])
    monkeypatch.setattr(access_holds, "active_permissions", lambda: catalogue)
    monkeypatch.setattr(access_holds, "require_may_act_on_super", guard)
    monkeypatch.setattr(access_holds, "keeping_an_administrator", keeping)
    monkeypatch.setattr(
        access_holds, "_audit", stand_in(access_holds._audit, lambda *_: None)
    )
    monkeypatch.setattr(sessions, "end_sessions", lambda *_, **__: None)
    seen.place = lambda actor=None, **more: access_holds.place(
        SimpleNamespace(add=seen.added.append),
        tenant_id=uuid4(),
        party_id=uuid4(),
        read_only=False,
        reason="Suspended there",
        actor_party_id=actor,
        **more,
    )
    return seen


def test_the_source_suspension_holds_one(world) -> None:
    world.place(source_suspension=True)
    assert len(world.added) == 1


@pytest.mark.parametrize("actor", [None, uuid4()])
def test_nobody_else_does(world, actor) -> None:
    with pytest.raises(access_holds.HoldRefused):
        world.place(actor, source_suspension=actor is not None)
    assert not world.added


def test_never_the_last_one(world) -> None:
    world.last = True
    with pytest.raises(access_holds.HoldRefused):
        world.place(source_suspension=True)
    assert not world.added
