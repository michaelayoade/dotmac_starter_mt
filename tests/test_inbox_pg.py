"""Arriving messages on a database: one conversation per contact and channel, an
unknown sender stays unlinked, the same event is saved once."""

from __future__ import annotations

import importlib
from datetime import UTC, datetime
from types import SimpleNamespace

from dotmac_inbox import Message
from dotmac_inbox.screens.incoming import apply
from dotmac_inbox.screens.receive import receive
from sqlalchemy import func, select
from sqlalchemy.orm import Session


def _arrive(db: Session, tenant, event: str, contact: str = "who@example.org"):
    return receive(
        db,
        tenant_id=tenant.id,
        channel="email",
        account_scope="help@example.net",
        contact=contact,
        body="Hello",
        event_ref=event,
        occurred_at=datetime(2031, 1, 2, tzinfo=UTC),
    )


def _messages(db: Session, conversation_id) -> int:
    return db.scalar(
        select(func.count())
        .select_from(Message)
        .where(Message.conversation_id == conversation_id)
    )


def test_an_unknown_sender_waits_to_be_linked(admin_session: Session, tenant_a) -> None:
    first = _arrive(admin_session, tenant_a, "e-1")
    assert first.customer_id is None
    assert first.status == "open"


def test_one_conversation_per_contact_and_an_event_is_saved_once(
    admin_session: Session, tenant_a
) -> None:
    first = _arrive(admin_session, tenant_a, "e-1")
    again = _arrive(admin_session, tenant_a, "e-1")
    later = _arrive(admin_session, tenant_a, "e-2")
    other = _arrive(admin_session, tenant_a, "e-3", "else@example.org")
    assert first.id == again.id == later.id != other.id
    assert _messages(admin_session, first.id) == 2


def test_the_integrators_event_is_saved_once_and_others_save_nothing(
    admin_session: Session, tenant_a
) -> None:
    record = SimpleNamespace(
        tenant_id=tenant_a.id,
        provider_event_id="wa-1",
        payload={
            "channel": "whatsapp",
            "provider_account_scope": "number-1",
            "message": {
                "contact_address": "15550100",
                "body": "<b>Hi</b>",
                "attachments": [{}],
            },
        },
    )
    apply(admin_session, record)
    apply(admin_session, record)
    apply(admin_session, SimpleNamespace(**{**vars(record), "payload": {}}))
    (row,) = admin_session.scalars(select(Message)).all()
    assert row.body == "<b>Hi</b>\n[attachment]"  # kept as it came, escaped on show


def test_the_word_stop_alone_is_told_and_in_a_sentence_it_is_not(
    admin_session: Session, tenant_a, monkeypatch
) -> None:
    told: list[tuple] = []
    road = importlib.import_module("dotmac_inbox.screens.receive")
    monkeypatch.setattr(road, "_told", lambda: (lambda *a: told.append(a),))
    for event, body in (("s-1", " Stop "), ("s-2", "Stop it please")):
        receive(
            admin_session,
            tenant_id=tenant_a.id,
            channel="whatsapp",
            account_scope="number-1",
            contact="15550100",
            body=body,
            event_ref=event,
            occurred_at=datetime(2031, 1, 2, tzinfo=UTC),
        )
    assert [(a[2], a[3], a[4]) for a in told] == [("whatsapp", "15550100", "s-1")]
