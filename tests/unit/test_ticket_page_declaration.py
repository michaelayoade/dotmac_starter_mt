"""The Ticket page as declared: who may do what, what another audience is shown,
and that a status changes by its actions only."""

from __future__ import annotations

from dotmac_kernel.web_surfaces import CUSTOMER, RESELLER
from dotmac_ticketing.actions import next_statuses
from dotmac_ticketing.screens import definitions
from dotmac_ticketing.screens.manifest import module
from dotmac_ticketing.screens.tickets import CODE, TICKETS

SPEC = TICKETS.kind.declared.spec
ACTIONS = {a.code: a for a in SPEC.actions}

WORK = "ticketing.work"
ADMINISTER = "ticketing.administer"


def test_every_action_asks_its_own_right() -> None:
    asked = {code: a.permission for code, a in ACTIONS.items()}
    assert SPEC.read == "ticketing.read"
    for code in ("take", "comment", "note", "tags", *definitions.MOVES):
        if code != "cancel":
            assert asked[code] == WORK, code
    assert asked["cancel"] == ADMINISTER and asked["assign"] == ADMINISTER
    assert asked["delete"] == "records.bin.delete"


def test_a_status_changes_by_actions_and_by_no_form() -> None:
    for code in ("create", "change"):
        assert "status" not in {f.name for f in ACTIONS[code].fields}
    for code, (target, _label, _right) in definitions.MOVES.items():
        for status in TICKETS.model.__kind__.lifecycle.actions:
            if status.code == code:
                assert all(target in next_statuses(s) for s in status.from_states)
        assert ACTIONS[code].applies_to({"status": "Closed"}) == (
            target in next_statuses("closed")
        )


def test_another_audience_is_shown_the_summary_of_their_own_only() -> None:
    shown = {s.audience: s for s in TICKETS.data.shown_to}
    assert set(shown) == {CUSTOMER, RESELLER}
    assert all(s.account is not None for s in shown.values())
    given = {c.name for c in TICKETS.data.columns if CUSTOMER in c.to}
    assert given == set(definitions.SUMMARY)
    assert "description" not in given


def test_the_customer_is_listed_by_name_where_customers_is_on() -> None:
    columns = {c.name: c for c in TICKETS.data.columns}
    assert columns["customer_id"].record  # shown by name, where on
    assert TICKETS.data.filter_rights("customer") == ("customers.read",)
    assert SPEC.code == CODE and CODE in {one.code for one in module.lists}
