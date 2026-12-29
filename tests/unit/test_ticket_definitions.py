"""What a ticket is as a record, and what others are shown of it."""

from __future__ import annotations

from dotmac_kernel.doctype import kind_of
from dotmac_kernel.web_surfaces import CUSTOMER, INSTALLER, RESELLER
from dotmac_ticketing.actions import next_statuses
from dotmac_ticketing.models import TenantTicket
from dotmac_ticketing.screens import definitions


def test_customer_and_reseller_are_shown_the_summary_by_the_customer() -> None:
    declared = kind_of(TenantTicket.__table__)
    assert declared is not None
    assert {s.audience for s in declared.shown} == {CUSTOMER, RESELLER}
    for said in declared.shown:
        assert said.account == "customer_id"
        assert said.actions == () and said.changes == () and not said.files
        for private in ("description", "resolution_text", "assigned_to_id"):
            assert private not in said.fields


def test_an_installer_is_not_named() -> None:
    declared = kind_of(TenantTicket.__table__)
    assert declared is not None
    assert INSTALLER not in {s.audience for s in declared.shown}


def test_every_action_is_a_move_the_lifecycle_allows() -> None:
    declared = kind_of(TenantTicket.__table__)
    assert declared is not None
    assert {a.code for a in declared.lifecycle.actions} == set(definitions.MOVES)
    for step in declared.lifecycle.actions:
        target = definitions.MOVES[step.code][0]
        assert step.to == target.value
        for state in step.from_states:
            assert target in next_statuses(state)
    cancel = next(a for a in declared.lifecycle.actions if a.code == "cancel")
    assert cancel.right == "ticketing.administer"


def test_working_fields_are_open_until_the_ticket_is_closed() -> None:
    declared = kind_of(TenantTicket.__table__)
    assert declared is not None
    life = declared.lifecycle
    for name in definitions.WORKING:
        for status in ("new", "open", "pending", "on_hold", "resolved"):
            assert life.is_open(name, status), (name, status)
        for status in ("closed", "cancelled", "merged"):
            assert not life.is_open(name, status), (name, status)


def test_the_customer_and_the_channel_are_fixed_after_new() -> None:
    declared = kind_of(TenantTicket.__table__)
    assert declared is not None
    for name in ("customer_id", "channel", "number"):
        assert not declared.lifecycle.is_open(name, "open")
