"""What a visit must be, from its definition. Not yet run."""

from __future__ import annotations

from dotmac_kernel.doctype import kind_named
from dotmac_work_orders.manifest import READY_EVENT, module


def _visit():  # type: ignore[no-untyped-def]
    found = kind_named("visit")
    assert found is not None
    return found[0]


def _installer():  # type: ignore[no-untyped-def]
    return next(s for s in _visit().shown if s.audience == "installer")


def _action(code: str):  # type: ignore[no-untyped-def]
    return next(a for a in _visit().lifecycle.actions if a.code == code)


def test_a_visit_is_planned_done_or_not_done_with_its_reason() -> None:
    assert _action("plan").to == "scheduled"
    assert _action("complete").to == "completed"
    assert _action("not_done").to == "canceled" and _action("not_done").reason


def test_an_installer_sees_their_own_visits_and_no_money() -> None:
    shown = _installer()
    assert shown.audience == "installer" and shown.account == "installer_id"
    hidden = {"earning_amount", "earning_currency", "warehouse_id", "service_ref"}
    assert not hidden & set(shown.fields)
    assert not {"approve", "approve_earning", "plan"} & set(shown.actions)
    assert not shown.changes and not shown.files


def test_material_and_the_amount_have_rights_of_their_own() -> None:
    rights = {spec.code for spec in module.permissions}
    assert _action("approve").right in rights
    assert _action("approve_earning").right in rights
    assert _action("approve_earning").right != _action("plan").right


def test_a_finished_installation_only_says_it_is_ready() -> None:
    assert READY_EVENT in module.outbox_event_types


def test_moving_a_planned_visit_asks_a_reason_and_the_new_time() -> None:
    move = _action("move")
    assert move.reason and "scheduled_start" in move.sets
    assert "in_progress" not in move.from_states
    shown = _installer()
    assert "move" not in shown.actions and "customer_id" not in shown.fields
