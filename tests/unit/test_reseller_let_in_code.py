"""Letting a reseller's person in asks the presser's own code, and is refused
without it (D-788). Written new, not run."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel import list_action
from dotmac_kernel.lists import ACTION_WORDS, ActionRefused, ActionSpec
from dotmac_reseller_management.letting_in import LET_IN


def test_let_in_is_refused_without_the_own_code() -> None:
    assert LET_IN.spec["confirm_self"] is True
    # as the record's list makes it
    press = ActionSpec(
        LET_IN.code,
        LET_IN.label,
        LET_IN.rights,
        LET_IN.command,
        confirm=LET_IN.spec["confirm"],
        confirm_self=LET_IN.spec["confirm_self"],
    )
    target = SimpleNamespace(action=press, record_id=str(uuid4()))
    ctx = SimpleNamespace(actor_id=str(uuid4()))

    with pytest.raises(ActionRefused) as said:
        list_action._call_command(ctx, target, {}, None, None)

    assert said.value.word == ACTION_WORDS["own_code_needed"]
