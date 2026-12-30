"""A ticket to a team, one's own comment, one recipient, claim and sign off."""

from __future__ import annotations

from dotmac_campaigns.contracts import RecipientStopReason
from dotmac_inbox_operations.screens.manifest import module as operations
from dotmac_ticketing.screens.tickets import COMMENTS, TICKETS


def _actions(item) -> set[str]:  # noqa: ANN001
    return {one.code for one in item.kind.declared.spec.actions}


def test_a_ticket_can_be_given_to_a_team() -> None:
    assert "to_team" in _actions(TICKETS)


def test_ones_own_comment_can_be_changed_and_taken_back() -> None:
    assert {"edit_own", "remove_own"} <= _actions(COMMENTS)


def test_staff_stop_is_its_own_reason() -> None:
    assert RecipientStopReason.STAFF.value == "staff"


def test_claiming_and_asking_for_help_have_read_rights_for_who_may_do_them() -> None:
    given = {p.code: tuple(p.default_roles) for p in operations.permissions}
    for read, act in (("held", "claim"), ("escalation", "escalate")):
        assert (
            given[f"inbox_operations.{read}.read"]
            == given[f"inbox_operations.conversation.{act}"]
        )
