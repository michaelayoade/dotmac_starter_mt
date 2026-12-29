"""'New message': its own right, only addresses that are theirs, the approved
text where the channel asks one (written, not run)."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_inbox.screens import commands, ports
from dotmac_kernel import channels as listed
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_party import addresses, directory
from dotmac_party.models import PartyContactPoint
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

_NOW = datetime(2031, 3, 3, 12, tzinfo=UTC)


def _world(monkeypatch, *, channel="email", held=("a@example.test",), may=True):
    connection = SimpleNamespace(
        id=uuid4(), name="Main", channel=listed.channel(channel)
    )
    made = SimpleNamespace(sent=[], asked=[], connection=connection)
    row = SimpleNamespace(
        id=uuid4(), status="open", customer_id=None, first_message_at=None
    )

    def offered(db, tenant_id, purpose):
        made.asked.append(purpose)
        return [connection]

    monkeypatch.setattr(listed, "offered", offered)
    monkeypatch.setattr(
        listed,
        "person_addresses",
        lambda db, t, party, code: [listed.Held(value) for value in held],
    )
    port = SimpleNamespace(party_of=lambda db, t, customer: uuid4())
    monkeypatch.setattr(ports, "customer_port", lambda: port)
    monkeypatch.setattr(ports, "channel_port", lambda: object())
    monkeypatch.setattr(
        commands,
        "create_conversation",
        stand_in(commands.create_conversation, lambda db, **k: row),
    )
    monkeypatch.setattr(
        commands, "said_already", stand_in(commands.said_already, lambda *a: False)
    )
    monkeypatch.setattr(
        commands,
        "send_reply",
        stand_in(commands.send_reply, lambda *a, **k: made.sent.append(k)),
    )
    monkeypatch.setattr(
        commands,
        "approved_templates",
        lambda db, t, code: [{"name": "hello", "language": "en", "params": 0}],
    )
    made.row = row
    made.ctx = SimpleNamespace(
        db=SimpleNamespace(scalar=lambda query: None),
        tenant_id=uuid4(),
        actor=SimpleNamespace(id=uuid4()),
        key=None,
        now=_NOW,
        can=lambda right: may,
    )
    made.values = {"connection": str(connection.id), "customer": str(uuid4())}
    return made


def test_answering_is_not_writing_first(monkeypatch) -> None:
    world = _world(monkeypatch, may=False)
    assert commands.sending_connections(world.ctx) == []
    with pytest.raises(ActionRefused):
        commands.start(world.ctx, uuid4(), {**world.values, "body": "Hello"})
    assert world.sent == []


def test_a_service_message_asks_no_marketing_yes(monkeypatch) -> None:
    world = _world(monkeypatch)
    commands.start(world.ctx, uuid4(), {**world.values, "body": "Hello"})
    assert world.asked == ["service"]
    assert world.sent[0]["template"] is None
    assert world.row.connection_id == world.connection.id


def test_no_address_of_theirs_means_no_message(monkeypatch) -> None:
    world = _world(monkeypatch, held=())
    with pytest.raises(ActionRefused):
        commands.start(world.ctx, uuid4(), {**world.values, "body": "Hello"})
    assert world.sent == []


def test_a_channel_that_asks_an_approved_text_takes_only_one(monkeypatch) -> None:
    world = _world(monkeypatch, channel="whatsapp", held=("+2000000000",))
    with pytest.raises(ActionRefused):
        commands.start(world.ctx, uuid4(), {**world.values, "body": "Hello"})
    commands.start(world.ctx, uuid4(), {**world.values, "template": "hello/en"})
    assert [sent["template"].name for sent in world.sent] == ["hello"]


def test_another_customers_conversation_is_never_written_into(monkeypatch) -> None:
    world = _world(monkeypatch)
    world.row.customer_id = uuid4()
    with pytest.raises(ActionRefused):
        commands.start(world.ctx, uuid4(), {**world.values, "body": "Hello"})
    assert world.sent == []


def test_an_unlinked_conversation_with_messages_is_linked_first(monkeypatch) -> None:
    world = _world(monkeypatch)
    world.row.first_message_at = _NOW
    ports.customer_port().of_contact = lambda *a, **k: None
    with pytest.raises(ActionRefused):
        commands.start(world.ctx, uuid4(), {**world.values, "body": "Hello"})
    assert world.sent == []


def test_a_text_that_would_not_be_sent_is_refused(monkeypatch) -> None:
    world = _world(monkeypatch, channel="whatsapp", held=("+2000000000",))
    values = {**world.values, "template": "hello/en", "body": "Also this"}
    with pytest.raises(ActionRefused):
        commands.start(world.ctx, uuid4(), values)
    assert world.sent == []


def test_a_finished_conversation_is_opened_again(monkeypatch) -> None:
    world = _world(monkeypatch)
    world.row.status, opened = "resolved", []
    monkeypatch.setattr(commands, "_open_again", lambda ctx, row: opened.append(row))
    commands.start(world.ctx, uuid4(), {**world.values, "body": "Hello"})
    assert opened == [world.row] and world.sent


def test_the_ticket_keeps_the_link(monkeypatch) -> None:
    world = _world(monkeypatch)
    linked = []
    monkeypatch.setattr(
        commands, "_link_ticket", lambda ctx, row, values: linked.append(row)
    )
    values = {**world.values, "body": "Hello", "ticket": str(uuid4())}
    commands.start(world.ctx, uuid4(), values)
    assert linked == [world.row]


def test_a_claimed_address_is_never_written_to(monkeypatch) -> None:
    engine = create_engine("sqlite:///:memory:")
    PartyContactPoint.__table__.create(engine)
    monkeypatch.setattr(directory, "agreed_to_marketing", lambda *a: False)
    tenant, party = uuid4(), uuid4()
    with Session(engine) as db:
        for value, status in (
            ("claimed@example.test", directory.CLAIMED),
            ("own@example.test", "verified"),
        ):
            db.add(
                PartyContactPoint(
                    tenant_id=tenant,
                    party_id=party,
                    channel_type="email",
                    display_value=value,
                    normalized_value=value,
                    verification_status=status,
                    is_active=True,
                )
            )
        db.flush()
        found = addresses._held(db, tenant, party, "email")
    assert [held.value for held in found] == ["own@example.test"]
