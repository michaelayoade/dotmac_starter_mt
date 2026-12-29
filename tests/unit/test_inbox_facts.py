"""What the inbox keeps as it happens: the advert, every status move, a
person's first answer, and the waiting reply's step (written, not run)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_inbox import Direction, Status, facts
from dotmac_inbox.models import (
    Conversation,
    ConversationMove,
    ConversationReadState,
    LaterReply,
    Message,
    MessageTransportRef,
)
from dotmac_inbox.screens import channels, commands, conversations, ports
from dotmac_inbox.screens import manifest as _wired  # noqa: F401  (binds the steps)
from dotmac_inbox.screens.definitions import LaterStatus
from dotmac_inbox.screens.receive import advert_of, receive
from dotmac_kernel import channels as listed
from dotmac_kernel import record_actions
from dotmac_kernel.commands import Key
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.models import Base, Tenant
from dotmac_kernel.testing.stand_ins import stand_in
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

_NOW = datetime(2031, 3, 3, 12, tzinfo=UTC)


@pytest.fixture
def db(monkeypatch) -> Iterator[Session]:
    channels.register()
    monkeypatch.setattr(ports, "customer_port", lambda: None)
    monkeypatch.setattr(listed, "connections", lambda db, tenant_id: [])
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_inbox": None}},
    )
    Base.metadata.create_all(
        engine,
        tables=[
            model.__table__
            for model in (
                Tenant,
                Conversation,
                ConversationMove,
                ConversationReadState,
                Message,
                MessageTransportRef,
            )
        ],
    )
    with Session(engine) as session:
        yield session


def _came_in(db, tenant_id, ref, *, advert="", at=_NOW) -> Conversation:
    return receive(
        db,
        tenant_id=tenant_id,
        channel="email",
        account_scope="support@example.test",
        contact="a@example.test",
        body="Hello",
        event_ref=ref,
        occurred_at=at,
        advert_ref=advert,
    )


def test_the_first_advert_is_kept_and_offered(db) -> None:
    tenant = uuid4()
    row = _came_in(db, tenant, "1", advert="ad-1")
    _came_in(db, tenant, "2", advert="ad-2")
    assert advert_of(db, tenant, str(row.id)) == "ad-1"
    assert advert_of(db, uuid4(), str(row.id)) == ""
    assert advert_of(db, tenant, "not an id") == ""


def test_each_move_is_kept_with_who_made_it(db) -> None:
    tenant, person = uuid4(), uuid4()
    row = _came_in(db, tenant, "1")
    ctx = SimpleNamespace(
        db=db,
        tenant_id=tenant,
        actor=SimpleNamespace(id=person),
        actor_id=str(person),
        now=_NOW,
    )
    commands._move(Status.RESOLVED)(
        ctx,
        row.id,
        key=Key("form", "resolve"),
        reason="",
        day=date(2031, 3, 3),
        values={},
    )
    _came_in(db, tenant, "2", at=_NOW + timedelta(hours=1))
    moves = db.scalars(select(ConversationMove).order_by(ConversationMove.moved_at))
    assert [(m.from_status, m.to_status, m.person_id, m.cause) for m in moves] == [
        ("open", "resolved", person, "person"),
        ("resolved", "open", None, "customer"),
    ]


def test_what_a_rule_sent_is_not_the_first_answer(db, monkeypatch) -> None:
    # what was written has gone: its delivery says sent
    monkeypatch.setattr(
        facts,
        "find_dispatch_by_key",
        stand_in(
            facts.find_dispatch_by_key,
            lambda *a: SimpleNamespace(status="sent", terminal_at=None),
        ),
    )
    tenant, person = uuid4(), uuid4()
    row = _came_in(db, tenant, "1")
    for hours, author in ((1, None), (3, person)):
        commands._write(
            db,
            tenant,
            row,
            Direction.OUTBOUND,
            "Answer",
            ref=str(uuid4()),
            author=author,
            at=_NOW + timedelta(hours=hours),
        )
    ((_, asked, answered),) = conversations._times(
        db, SimpleNamespace(tenant_id=tenant), [row.id]
    )
    assert answered.replace(tzinfo=UTC) - asked.replace(tzinfo=UTC) == timedelta(
        hours=3
    )


@pytest.mark.parametrize(
    ("code", "status"), [("sent", LaterStatus.SENT), ("not_sent", LaterStatus.NOT_SENT)]
)
def test_the_waiting_reply_really_goes(code, status) -> None:
    """The bound step, not a copy: it has refused every call before."""
    step = record_actions._OWN[(LaterReply, code)].run
    row = SimpleNamespace(status=LaterStatus.WAITING.value)
    ctx = SimpleNamespace(
        db=SimpleNamespace(get=lambda *a, **k: row, flush=lambda: None),
        actor_id="inbox.due",
        now=_NOW,
    )
    asked = {"reason": "", "day": None, "values": {}}
    with pytest.raises(ActionRefused):
        step(ctx, uuid4(), key=Key("form", "x"), **asked)
    step(ctx, uuid4(), key=Key("job", "x"), **asked)
    assert row.status == status.value


def test_a_send_that_failed_is_no_answer_in_the_list(db, monkeypatch) -> None:
    monkeypatch.setattr(
        facts,
        "find_dispatch_by_key",
        stand_in(
            facts.find_dispatch_by_key,
            lambda *a: SimpleNamespace(status="failed", terminal_at=None),
        ),
    )
    tenant, person = uuid4(), uuid4()
    row = _came_in(db, tenant, "1")
    commands._write(
        db,
        tenant,
        row,
        Direction.OUTBOUND,
        "Answer",
        ref=str(uuid4()),
        author=person,
        at=_NOW + timedelta(hours=1),
    )
    ((_, _, answered),) = conversations._times(
        db, SimpleNamespace(tenant_id=tenant), [row.id]
    )
    assert answered is None
