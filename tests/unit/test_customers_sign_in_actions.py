"""The sign-in actions on a customer."""

from __future__ import annotations

from dotmac_customers import commands, lists
from dotmac_customers.manifest import module
from dotmac_customers.records import HISTORY_WORDS


def test_both_ask_the_sign_in_right_and_are_in_the_history() -> None:
    for action in (lists.END_SESSIONS, lists.WITHDRAW_SIGN_IN):
        assert action in lists.ACTIONS
        assert action.confirm is not None
    right = next(p for p in module.permissions if p.code == lists.SIGN_IN)
    assert right.default_roles == ("admin",)
    assert commands.AUDIT_SIGN_IN in commands.AUDIT_ACTIONS
    assert commands.AUDIT_SIGN_IN in HISTORY_WORDS
