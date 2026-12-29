"""Given-up events: what can be tried again, and what a decision leaves."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from dotmac_kernel import given_up
from dotmac_kernel.contributions import EventHandlerSpec
from dotmac_kernel.messaging.models import OutboxEvent
from dotmac_kernel.module_absence import NOT_CAUGHT_UP
from dotmac_kernel.settings_models import DomainSetting


class _Module:
    def __init__(self, name: str, *handlers: EventHandlerSpec) -> None:
        self.name = name
        self.event_handlers = handlers


@pytest.fixture(autouse=True)
def listeners(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(given_up, "_LISTENERS", {})
    given_up.install_listeners(
        (
            _Module("plain", EventHandlerSpec("a.b", "plain.h", handler="m:f")),
            _Module(
                "marking",
                EventHandlerSpec("c.d", "marking.h", handler="m:f", dead_letter="m:g"),
            ),
        ),
        object(),
    )
    monkeypatch.setattr(given_up, "_modules", lambda event_type: ("plain",))


def _event(db, tenant_id, kind="a.b", status="dead", error="RuntimeError()"):
    row = OutboxEvent(
        tenant_id=tenant_id,
        event_type=kind,
        payload={},
        status=status,
        attempts=5,
        last_error=error,
    )
    db.add(row)
    db.flush()
    return row


def test_only_the_undecided_are_open(db, tenant_row) -> None:
    open_one = _event(db, tenant_row.id)
    _event(db, tenant_row.id, error="closed: not wanted")
    _event(db, tenant_row.id, error=NOT_CAUGHT_UP)
    _event(db, tenant_row.id, status="pending")
    _event(db, uuid4())
    assert [one.id for one in given_up.found(db, tenant_row.id)] == [open_one.id]
    assert given_up.count(db, tenant_row.id) == 1


@pytest.mark.parametrize(
    ("kind", "error", "why"),
    [
        ("a.b", "RuntimeError()", ""),
        ("a.b", "terminal: nobody knows", given_up.UNKNOWN_OUTCOME),
        ("c.d", "RuntimeError()", given_up.OWN_RECORD),
        ("x.y", "RuntimeError()", given_up.NO_LISTENER),
    ],
)
def test_what_could_do_harm_is_not_run_again(kind, error, why) -> None:
    assert given_up.why_not_again(kind, error) == why


def test_tried_again_the_same_row_waits(db, tenant_row) -> None:
    row = _event(db, tenant_row.id)
    given_up.try_again(db, tenant_row.id, row.id, actor_id="p", reason="mended")
    assert (row.status, row.attempts, row.last_error) == ("pending", 0, None)
    with pytest.raises(given_up.Refused):
        given_up.try_again(db, tenant_row.id, row.id, actor_id="p", reason="again")


def test_a_refused_one_is_left_as_it_was(db, tenant_row) -> None:
    row = _event(db, tenant_row.id, kind="c.d")
    with pytest.raises(given_up.Refused):
        given_up.try_again(db, tenant_row.id, row.id, actor_id="p", reason="mended")
    assert (row.status, row.last_error) == ("dead", "RuntimeError()")


def test_left_keeps_why_and_waits_no_longer(db, tenant_row) -> None:
    row = _event(db, tenant_row.id)
    given_up.leave(db, tenant_row.id, row.id, reason="told by phone")
    assert row.status == "dead"
    assert row.last_error == "closed: told by phone | was: RuntimeError()"
    assert given_up.count(db, tenant_row.id) == 0


def test_a_decision_needs_a_reason(db, tenant_row) -> None:
    row = _event(db, tenant_row.id)
    with pytest.raises(ValueError, match="why"):
        given_up.leave(db, tenant_row.id, row.id, reason="  ")
    assert given_up.count(db, tenant_row.id) == 1


def test_a_platform_event_that_can_never_work_is_not_run_again() -> None:
    why = given_up.platform_why_not_again("x.y", "terminal: never")
    assert why == given_up.UNKNOWN_OUTCOME
    assert given_up.platform_why_not_again("c.d", "") == given_up.OWN_RECORD
    assert given_up.platform_why_not_again("x.y", "RuntimeError()") == ""


def test_a_raw_fault_shows_its_kind_and_place_only() -> None:
    raw = (
        "IntegrityError('(psycopg.errors.UniqueViolation) duplicate key value "
        'violates unique constraint "uq_people_email"\\nDETAIL: Key (email)='
        "(a@example.test) already exists.')"
    )
    assert given_up.shown_fault(raw) == "UniqueViolation, constraint uq_people_email"
    assert given_up.shown_fault("terminal: ValueError('4512')") == (
        "terminal: ValueError"
    )
    assert given_up.shown_fault("terminal: nobody knows") == "terminal: nobody knows"


def test_an_old_one_without_a_record_of_what_ran_is_not_run_again(
    db, tenant_row
) -> None:
    row = _event(db, tenant_row.id)
    row.created_at = datetime.now(UTC) - timedelta(days=400)
    db.flush()
    with pytest.raises(given_up.Refused, match=given_up.TOO_OLD):
        given_up.try_again(db, tenant_row.id, row.id, actor_id="p", reason="mended")


def _old(db, tenant_id, error):
    row = _event(db, tenant_id, error=error)
    row.created_at = datetime.now(UTC) - timedelta(days=400)
    db.flush()
    return row


def test_an_old_one_whose_failed_listener_is_named_is_run_again(db, tenant_row) -> None:
    row = _old(db, tenant_row.id, "HandlerFailed('plain.h: ValueError')")
    given_up.try_again(db, tenant_row.id, row.id, actor_id="p", reason="mended")
    assert row.status == "pending"


def test_one_with_a_listener_neither_recorded_nor_named_is_refused(
    db, tenant_row
) -> None:
    row = _old(db, tenant_row.id, "HandlerFailed('other: ValueError')")
    with pytest.raises(given_up.Refused, match=given_up.TOO_OLD):
        given_up.try_again(db, tenant_row.id, row.id, actor_id="p", reason="mended")


def test_the_names_and_kinds_of_failed_listeners_are_shown() -> None:
    stored = "HandlerFailed('billing.on_paid: ValueError')"
    assert given_up.shown_fault(stored) == stored


def test_nothing_older_than_what_was_removed_is_run_again(
    db, tenant_row, monkeypatch
) -> None:
    monkeypatch.setattr(given_up, "resolve", lambda *a, **k: 3650)
    row = _event(db, tenant_row.id)
    row.created_at = datetime.now(UTC) - timedelta(days=40)
    db.flush()
    given_up.keep_removed_until(db, tenant_row.id, datetime.now(UTC))
    with pytest.raises(given_up.Refused, match=given_up.TOO_OLD):
        given_up.try_again(db, tenant_row.id, row.id, actor_id="p", reason="mended")


def test_how_far_records_are_gone_only_moves_forward(db, tenant_row) -> None:
    newest = datetime.now(UTC)
    given_up.keep_removed_until(db, tenant_row.id, newest)
    given_up.keep_removed_until(db, tenant_row.id, newest - timedelta(days=9))
    assert given_up.removed_until(db, tenant_row.id) == newest


def test_a_new_one_with_a_listener_that_only_waited_is_run_again(
    db, tenant_row
) -> None:
    row = _event(db, tenant_row.id, error="HandlerFailed('other: ValueError')")
    given_up.try_again(db, tenant_row.id, row.id, actor_id="p", reason="mended")
    assert row.status == "pending"


def test_one_made_before_the_setting_changed_is_not_young(db, tenant_row) -> None:
    row = _event(db, tenant_row.id)
    row.created_at = datetime.now(UTC) - timedelta(days=2)
    db.add(
        DomainSetting(
            domain="relay",
            key="completion_retention_days",
            value_type="integer",
            value_text="90",
            updated_at=datetime.now(UTC),
        )
    )
    db.flush()
    with pytest.raises(given_up.Refused, match=given_up.TOO_OLD):
        given_up.try_again(db, tenant_row.id, row.id, actor_id="p", reason="mended")


def test_an_owner_names_the_action_that_makes_a_new_link(monkeypatch) -> None:
    monkeypatch.setattr(given_up, "_NEW_LINK_BY", {})
    given_up.new_link_by("people:x", "Send it again")
    assert given_up._NEW_LINK_BY == {"people:x": "Send it again"}
