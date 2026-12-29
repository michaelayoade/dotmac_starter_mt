"""Retiring asks its own right, and nobody does it to themselves."""

from __future__ import annotations

from uuid import uuid4

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_party import contracts, directory, lists


@pytest.mark.parametrize("command", [directory.retire, directory.bring_back])
def test_the_right_to_merge_does_not_retire(command) -> None:
    with pytest.raises(contracts.PartyChangeRefused):
        command(
            None,  # type: ignore[arg-type]
            scope=TenantScope(uuid4()),
            can=lambda right: right == directory.MERGE_RIGHT,
            actor=uuid4(),
            party_id=uuid4(),
        )


@pytest.mark.parametrize("command", [directory.retire, directory.bring_back])
def test_never_oneself(command) -> None:
    me = uuid4()
    with pytest.raises(contracts.PartyRetireRefused) as refused:
        command(
            None,  # type: ignore[arg-type]
            scope=TenantScope(uuid4()),
            can=lambda _right: True,
            actor=me,
            party_id=me,
        )
    assert refused.value.why == contracts.NOT_YOURSELF


def test_both_actions_ask_the_new_right() -> None:
    asked = {a.code: a.permission for a in lists.PEOPLE.declared.spec.actions}
    assert asked["retire"] == asked["bring_back"] == directory.RETIRE_RIGHT
