"""What staff do on a conversation is on its own page, by declared actions."""

from __future__ import annotations

from dotmac_inbox.screens.conversations import CONVERSATIONS
from dotmac_inbox_operations.screens.manifest import module


def test_to_a_team_and_make_a_ticket_are_buttons_of_the_record() -> None:
    declared = {a.code: a for a in CONVERSATIONS.kind.declared.spec.actions}
    for code in ("to_team", "make_ticket"):
        assert not declared[code].more


def test_claim_help_and_sign_off_are_put_on_the_conversation() -> None:
    buttons = {b.key: b for b in module.record_buttons}
    assert {"claim", "ask_for_help", "sign_off"} <= set(buttons)
    assert {b.of for b in buttons.values()} == {"conversation"}
    for key in ("claim", "ask_for_help"):
        assert (buttons[key].action, buttons[key].filter) == ("create", "conversation")
    # signing off is the person's own availability, not the conversation's
    assert buttons["sign_off"].permission == "inbox_operations.presence.self"
