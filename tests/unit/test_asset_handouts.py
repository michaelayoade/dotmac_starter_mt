"""A hand-out is answered by its holder; ending an employment waits only if set."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

from dotmac_assets import actions
from dotmac_kernel import doctype
from dotmac_people.settings import WAIT_FOR_RETURN


def test_only_the_holder_answers() -> None:
    handout = SimpleNamespace(holder_id=uuid4())
    locked = SimpleNamespace(actor_id=uuid4())

    assert actions._not_theirs(locked, handout)


def test_staff_see_their_own_and_answer_and_nothing_more() -> None:
    assert doctype.OWN_KINDS["assets.asset_handout"] == "holder_id"
    assert doctype.OWN_ACTIONS["assets.asset_handout"] == {
        "received",
        "not_received",
    }


def test_leaving_does_not_wait_at_the_start() -> None:
    assert WAIT_FOR_RETURN.default is False
