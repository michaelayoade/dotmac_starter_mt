"""Files staff add on a record's page and send with an answer. Not run."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

from dotmac_inbox.screens import commands as inbox
from dotmac_inbox.screens.conversations import CONVERSATIONS
from dotmac_inbox.screens.standing import MAIL_FILE_MB
from dotmac_ticketing.screens import files
from dotmac_ticketing.screens.tickets import TICKETS


def _questions(listed: object, code: str) -> set[str]:
    action = next(a for a in listed.kind.declared.spec.actions if a.code == code)
    return {field.name for field in action.fields}


def test_an_answer_and_a_note_may_take_a_waiting_file() -> None:
    for code in ("comment", "note"):
        assert "with_file" in _questions(TICKETS, code)
    for code in ("reply", "note"):
        assert "with_file" in _questions(CONVERSATIONS, code)


def test_files_waiting_on_a_ticket_count_as_the_tickets_own() -> None:
    # the page files under the kind's full name (D-403)
    assert files.PAGE_RECORD == TICKETS.kind.declared.spec.code
    assert inbox.PAGE_RECORD == CONVERSATIONS.kind.declared.spec.code


def test_only_a_small_file_on_email_goes_inside_the_reply(monkeypatch) -> None:
    monkeypatch.setattr(
        inbox,
        "active_attachment_resolvers",
        lambda: SimpleNamespace(resolver_for=lambda kind: None),
    )
    monkeypatch.setattr(inbox, "resolve_value", lambda *_: MAIL_FILE_MB.default)
    mail = SimpleNamespace(channel="email")
    big = MAIL_FILE_MB.default * 1024 * 1024
    assert inbox._mail_takes(None, uuid4(), mail, big)
    assert not inbox._mail_takes(None, uuid4(), mail, big + 1)
    chat = SimpleNamespace(channel="webchat")
    assert not inbox._mail_takes(None, uuid4(), chat, 1)
