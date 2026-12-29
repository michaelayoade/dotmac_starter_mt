"""Conversations as declared: rights, statuses by actions, and what a customer
is never shown."""

from __future__ import annotations

from dotmac_inbox.lifecycle import Status, validate_transition
from dotmac_inbox.screens.channels import portal_sorts
from dotmac_inbox.screens.conversations import CONVERSATIONS, MESSAGES
from dotmac_inbox.screens.definitions import MOVES
from dotmac_inbox.screens.manifest import module
from dotmac_inbox.screens.record_files import RECORD_FILES, REPLY_FILES
from dotmac_kernel import channels as channel_list
from dotmac_kernel.web_surfaces import CUSTOMER
from dotmac_surveys.screens.manifest import SURVEYS

ACTIONS = {a.code: a for a in CONVERSATIONS.kind.declared.spec.actions}


def test_every_action_asks_the_work_right_and_reading_the_read_right() -> None:
    assert CONVERSATIONS.kind.declared.spec.read == "inbox.read"
    assert {a.permission for a in ACTIONS.values()} == {"inbox.work"}
    staff = {p.code: set(p.default_roles) for p in module.permissions}
    assert staff["inbox.work"] == {"agent", "supervisor", "admin"}


def test_every_status_move_is_one_the_lifecycle_allows() -> None:
    for code, (target, _label, from_states) in MOVES.items():
        assert code in ACTIONS
        for status in from_states:
            assert validate_transition(Status(status), target) is target


def test_a_customer_sees_the_summary_and_never_an_internal_note() -> None:
    (shown,) = MESSAGES.model.__kind__.shown
    assert shown.audience == CUSTOMER
    assert shown.only == (("direction", ("inbound", "outbound")),)
    (mine,) = CONVERSATIONS.data.shown_to
    assert mine.account is not None
    given = {c.name for c in CONVERSATIONS.data.columns if CUSTOMER in c.to}
    assert given == {"subject", "channel", "status", "last_message_at"}


def test_a_conversation_starts_by_hand_and_nothing_is_changed_by_form() -> None:
    codes = {a.code for a in CONVERSATIONS.kind.declared.spec.actions}
    assert "create" in codes and "change" not in codes
    said = {a.code for a in MESSAGES.kind.declared.spec.actions}
    assert not said & {"create", "change"}


def test_what_staff_wrote_by_hand_is_never_the_customers_to_see() -> None:
    (shown,) = CONVERSATIONS.model.__kind__.shown
    assert "manual" not in dict(shown.only)["channel"]


def test_working_fields_are_open_until_resolved_and_the_sender_never() -> None:
    life = CONVERSATIONS.model.__kind__.lifecycle
    for status in ("open", "pending", "snoozed"):
        assert life.is_open("priority", status)
    assert not life.is_open("priority", "resolved")
    for name in ("customer_id", "channel", "contact"):
        assert not life.is_open(name, "pending"), name


def test_a_published_survey_keeps_its_questions() -> None:
    life = SURVEYS.model.__kind__.lifecycle
    for status in ("active", "paused"):
        assert life.is_open("description", status)
        assert not life.is_open("questions", status)
    assert not life.is_open("description", "closed")


def test_a_customers_files_go_by_the_road_for_outsiders() -> None:
    use = REPLY_FILES.use
    assert use.check_content and use.tenant_only
    assert RECORD_FILES.record_type == "inbox.message"
    assert {"files", "party", "records"} == set(module.dependencies)


def test_writing_first_is_its_own_right_with_the_same_holders() -> None:
    staff = {p.code: set(p.default_roles) for p in module.permissions}
    assert staff["inbox.write_first"] == staff["inbox.work"]


def test_a_channel_that_comes_later_shows_in_the_portal_too(monkeypatch) -> None:
    for code, portal in (("later", True), ("unfit", False)):
        monkeypatch.setitem(
            channel_list._DECLARED,
            code,
            channel_list.Channel(code, code, portal=portal),
        )
    shown = portal_sorts()
    assert "later" in shown and "email" in shown
    assert "unfit" not in shown and "manual" not in shown
