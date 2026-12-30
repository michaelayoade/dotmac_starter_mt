"""'This is …' on a conversation: party's own join, or the address added. Not
run."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_inbox.screens import same_contact
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.testing.stand_ins import stand_in


@pytest.fixture
def world(monkeypatch):
    tenant = uuid4()
    keep = SimpleNamespace(id=uuid4(), display_name="Known Person")
    other = SimpleNamespace(id=uuid4(), display_name="Second Person")
    row = SimpleNamespace(tenant_id=tenant, channel="email", contact="a@example.com")
    made = SimpleNamespace(
        keep=keep, other=other, holders=[other.id], seen={keep.id, other.id}, done=[]
    )
    parties = {keep.id: keep, other.id: other}
    made.ctx = SimpleNamespace(
        tenant_id=tenant,
        can=lambda _: True,
        actor=SimpleNamespace(id=uuid4()),
        key=None,
        now=None,
        db=SimpleNamespace(
            get=lambda model, key: parties.get(key, row), flush=lambda: None
        ),
    )
    monkeypatch.setattr(same_contact, "visible_parties", lambda *a: made.seen)
    monkeypatch.setattr(same_contact, "through_any", lambda *a: "through")
    monkeypatch.setattr(
        same_contact,
        "_holders",
        stand_in(same_contact._holders, lambda *a: made.holders),
    )
    monkeypatch.setattr(
        same_contact,
        "_only_a_sender",
        stand_in(same_contact._only_a_sender, lambda *a: None),
    )
    monkeypatch.setattr(
        same_contact,
        "_moving",
        stand_in(same_contact._moving, lambda *a: [["Records", "1"]]),
    )
    monkeypatch.setattr(
        same_contact,
        "mark_claimed",
        lambda db, tenant, party: made.done.append(("claimed", party)),
    )
    monkeypatch.setattr(
        same_contact.commands,
        "locked",
        stand_in(same_contact.commands.locked, lambda *a: row),
    )
    monkeypatch.setattr(
        same_contact.commands,
        "_write",
        stand_in(same_contact.commands._write, lambda *a, **k: None),
    )
    monkeypatch.setattr(
        same_contact, "confirm_worked", lambda: made.done.append("shown")
    )
    monkeypatch.setattr(
        same_contact,
        "merge",
        lambda db, **k: made.done.append(("merge", k["keep_id"], k["drop_id"])),
    )
    monkeypatch.setattr(
        same_contact,
        "add_contact_value",
        lambda db, **k: made.done.append(
            ("add", k["party_id"], k["value"], k["claimed"])
        ),
    )
    return made


def _values(world) -> dict[str, str]:
    return {"who": str(world.keep.id), "why": "the same person"}


def test_a_second_person_with_the_address_is_joined_after_the_preview(world) -> None:
    said = same_contact.preview(world.ctx, str(uuid4()), _values(world))
    assert ("Records", "1") in said.rows
    assert ("Into", world.keep.display_name) in said.rows
    same_contact.same_contact(world.ctx, uuid4(), _values(world))
    assert world.done == [
        "shown",
        ("claimed", world.other.id),
        ("merge", world.keep.id, world.other.id),
    ]


def test_an_address_nobody_has_goes_to_the_one_picked(world) -> None:
    world.holders = []
    same_contact.same_contact(world.ctx, uuid4(), _values(world))
    assert world.done == ["shown", ("add", world.keep.id, "a@example.com", True)]


@pytest.mark.parametrize(
    ("holders", "seen", "why"),
    [
        ("several", "both", "several"),
        ("keep", "both", "already"),
        ("other", "neither", "unseen"),
    ],
)
def test_nothing_is_guessed(world, holders, seen, why) -> None:
    world.holders = {
        "several": [world.other.id, uuid4()],
        "keep": [world.keep.id],
        "other": [world.other.id],
    }[holders]
    if seen == "neither":
        world.seen = set()
    with pytest.raises(ActionRefused) as refused:
        same_contact.same_contact(world.ctx, uuid4(), _values(world))
    assert refused.value.word == same_contact.REFUSED[why]
    assert world.done == []
