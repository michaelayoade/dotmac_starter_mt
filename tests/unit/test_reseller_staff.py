"""Resellers are set up by declared commands. New tests, unrun."""

from __future__ import annotations

from dotmac_customers.models import CustomerAccount
from dotmac_reseller_management.definitions import (
    ACCOUNT,
    CUSTOMER_LINK,
    MEMBER,
    REQUEST,
)
from dotmac_reseller_management.manifest import module


def _actions(resource: object) -> set[str]:
    return {action.code for action in resource.actions}  # type: ignore[attr-defined]


def test_a_reseller_is_made_changed_and_stopped_without_a_page_of_its_own() -> None:
    assert {"create", "change", "suspend", "activate", "retire"} <= _actions(
        ACCOUNT.kind.declared.spec
    )
    assert "end" in _actions(MEMBER.kind.declared.spec)
    # a person is let in from the reseller, with the sign-in, and no other way
    assert "create" not in _actions(MEMBER.kind.declared.spec)
    assert {"create", "end"} <= _actions(CUSTOMER_LINK.kind.declared.spec)
    assert not module.web_routers


def test_our_own_note_is_never_shown_to_the_reseller() -> None:
    (said,) = REQUEST.model.__kind__.shown
    assert "staff_note" not in said.fields
    assert "reseller_answer" in said.fields
    assert "reseller_answer" not in said.creates


def test_a_reseller_sees_how_to_reach_a_customer_and_no_street() -> None:
    (said,) = CustomerAccount.__kind__.shown
    assert said.fields[3:] == ("reach_phone", "reach_email", "reach_place")
    assert not said.actions and not said.creates
