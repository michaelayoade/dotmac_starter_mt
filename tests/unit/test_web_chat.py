"""Website chat: what a visitor is refused. In-memory SQLite, so nothing here
proves row policies, the recycle bin or the counting across processes."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
from dotmac_inbox import (
    Direction,
    Message,
)
from dotmac_inbox.models import ChatRating, Conversation, WebChat, WebChatName
from dotmac_inbox.screens import channels, commands
from dotmac_inbox.webchat import answers, chats, names, ports, ratings, settings
from dotmac_inbox.webchat import bin as chat_bin
from dotmac_integration import visitors
from dotmac_integration.visitors import VisitorCall, VisitorRefused
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.middleware.rate_limit import AccountAttemptUnavailable
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.testing.stand_ins import stand_in
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session

from tests.record_app_key import record_app_key

NOW = datetime(2031, 3, 3, 12, tzinfo=UTC)


@pytest.fixture
def db() -> Iterator[Session]:
    engine = create_engine("sqlite://")

    @event.listens_for(engine, "connect")
    def attach(connection: Any, _record: Any) -> None:
        connection.execute("ATTACH DATABASE ':memory:' AS mod_inbox")

    for model in (
        Tenant,
        Party,
        Conversation,
        Message,
        WebChat,
        ChatRating,
        WebChatName,
    ):
        model.__table__.create(engine)
    record_app_key(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


@pytest.fixture(autouse=True)
def choices(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    """The settings at their starting values, unless a test says otherwise."""
    said: dict[str, Any] = {}
    channels.register()
    ports.install_door(visitors)
    monkeypatch.setattr(
        settings,
        "chosen",
        lambda db, tenant, spec: said.get(spec.key, spec.default),
    )
    monkeypatch.setattr(chats, "hours", lambda db, tenant, now: (True, None))
    for module in (commands, answers):
        monkeypatch.setattr(
            module, "chat_off", lambda db, tenant: bool(said.get("off"))
        )
    monkeypatch.setattr(
        ratings, "company_zone", lambda db, tenant: ZoneInfo("Africa/Lagos")
    )
    yield said
    ports.install_mailer(None)
    ports.install_team_names(None)
    ports.install_door(None)


def test_without_a_door_no_visitor_is_served() -> None:
    ports.install_door(None)
    with pytest.raises(RuntimeError, match="door is composed"):
        chats.serve(None, _call("nothing"))


TENANT = uuid4()


def _call(
    action: str,
    said: dict[str, Any] | None = None,
    *,
    key: str = "",
    now: datetime = NOW,
    over: str = "",
    method: str = "POST",
) -> VisitorCall:
    return VisitorCall(
        tenant_id=TENANT,
        connection_id=uuid4(),
        action=action,
        method=method,
        key=key,
        body=json.dumps(said or {}).encode(),
        now=now,
        count=lambda name, tries, seconds: bool(over) and name.startswith(over),
    )


def _ask(db: Session, *args: Any, **kwargs: Any) -> dict[str, Any]:
    return dict(chats.serve(db, _call(*args, **kwargs)).data)


def _start(db: Session, text: str = "Hello") -> str:
    return str(_ask(db, "start", {"message": text, "name": "Visitor"})["key"])


def _state(db: Session, key: str, **kwargs: Any) -> dict[str, Any]:
    return _ask(db, "state", key=key, method="GET", **kwargs)


def _refused(db: Session, *args: Any, **kwargs: Any) -> tuple[int, str]:
    with pytest.raises(VisitorRefused) as caught:
        chats.serve(db, _call(*args, **kwargs))
    return caught.value.status, caught.value.code


def _conversation(db: Session, key: str) -> Conversation:
    chat = db.scalar(select(WebChat).where(WebChat.key_digest == chats.digest(key)))
    assert chat is not None
    found = db.get(Conversation, chat.conversation_id)
    assert found is not None
    return found


def test_a_key_opens_its_own_chat_and_no_note(db: Session) -> None:
    mine, theirs = _start(db, "mine"), _start(db, "theirs")
    row = _conversation(db, mine)
    commands._write(
        db,
        TENANT,
        row,
        Direction.INTERNAL,
        "not for them",
        ref="note",
        author=None,
        at=NOW,
    )
    said = [m["text"] for m in _state(db, mine)["chat"]["messages"]]
    assert said == ["mine"]
    assert [m["text"] for m in _state(db, theirs)["chat"]["messages"]] == ["theirs"]


@pytest.mark.parametrize("key", ["", "not-a-key"])
def test_without_the_key_there_is_no_chat(db: Session, key: str) -> None:
    _start(db)
    assert _state(db, key)["chat"] is None
    assert _refused(db, "message", {"text": "x"}, key=key) == (401, "no_chat")


def test_an_old_key_is_no_key(db: Session) -> None:
    key = _start(db)
    later = NOW + timedelta(days=31)
    assert _state(db, key, now=later)["chat"] is None
    assert _refused(db, "message", {"text": "x"}, key=key, now=later)[0] == 401


def test_the_key_is_not_kept(db: Session) -> None:
    key = _start(db)
    chat = db.scalar(select(WebChat))
    assert chat is not None and key not in (chat.key_digest, chat.said_name)


@pytest.mark.parametrize("how", ["resolved", "blocked"])
def test_a_closed_or_blocked_chat_takes_nothing(db: Session, how: str) -> None:
    key = _start(db)
    if how == "resolved":
        _conversation(db, key).status = "resolved"
    else:
        chat = db.scalar(select(WebChat))
        assert chat is not None
        chat.blocked_at = NOW
    db.flush()
    assert _refused(db, "message", {"text": "x"}, key=key) == (409, "closed")
    assert _state(db, key)["chat"]["status"] == "closed"


@pytest.mark.parametrize("counted", ["chat:", "say:"])
def test_too_many_messages_are_refused(db: Session, counted: str) -> None:
    key = _start(db)
    assert _refused(db, "message", {"text": "x"}, key=key, over=counted) == (
        429,
        "too_many",
    )


def test_too_many_new_chats_from_one_address(db: Session) -> None:
    assert _refused(db, "start", {"message": "x"}, over="new:")[0] == 429


def test_nothing_is_taken_when_it_cannot_be_counted(db: Session) -> None:
    def broken(name: str, tries: int, seconds: int) -> bool:
        raise AccountAttemptUnavailable("no counter")

    call = _call("start", {"message": "x"})
    object.__setattr__(call, "count", broken)
    with pytest.raises(AccountAttemptUnavailable):
        chats.serve(db, call)
    assert db.scalar(select(Message)) is None


def test_a_message_over_the_length_is_refused(db: Session) -> None:
    assert _refused(db, "start", {"message": "x" * 2001}) == (400, "too_long")


def test_markup_stays_text_and_the_window_writes_text_only(db: Session) -> None:
    markup = "<script>alert(1)</script><img src=x onerror=alert(2)>"
    key = _start(db, markup)
    assert _state(db, key)["chat"]["messages"][0]["text"] == markup
    script = chats.__file__.rsplit("/", 1)[0] + "/widget.js"
    with open(script, encoding="utf-8") as found:
        source = found.read()
    for unsafe in ("innerHTML", "outerHTML", "insertAdjacentHTML", "eval("):
        assert unsafe not in source


def _codes(db: Session) -> list[str]:
    sent: list[str] = []
    ports.install_mailer(lambda *args: (sent.append(args[7]), True)[1])
    return sent


def test_the_answer_to_a_code_request_says_nothing_of_the_address(
    db: Session,
) -> None:
    _codes(db)
    key = _start(db)
    one = _ask(db, "code", {"address": "known@example.com"}, key=key)
    two = _ask(db, "code", {"address": "nobody@example.com"}, key=key)
    assert one == two == {"sent": True}


@pytest.mark.parametrize("why", ["expired", "used up"])
def test_an_old_or_tried_out_code_confirms_nothing(db: Session, why: str) -> None:
    sent = _codes(db)
    key = _start(db)
    _ask(db, "code", {"address": "a@example.com"}, key=key)
    right = sent[-1]
    wrong = "000000" if right != "000000" else "000001"
    now = NOW
    if why == "expired":
        now = NOW + timedelta(minutes=11)
    else:
        for _ in range(5):
            assert _ask(db, "confirm", {"code": wrong}, key=key) == {"confirmed": False}
    assert _ask(db, "confirm", {"code": right}, key=key, now=now) == {
        "confirmed": False
    }


def test_another_chats_code_confirms_nothing(db: Session) -> None:
    sent = _codes(db)
    mine, theirs = _start(db), _start(db)
    _ask(db, "code", {"address": "a@example.com"}, key=theirs)
    assert _ask(db, "confirm", {"code": sent[-1]}, key=mine) == {"confirmed": False}


def test_a_phone_number_is_confirmed_only_where_switched_on(
    db: Session, choices: dict[str, Any]
) -> None:
    _codes(db)
    key = _start(db)
    said = {"address": "+10005550100"}
    assert _refused(db, "code", said, key=key) == (400, "not_an_address")
    choices[settings.PHONE_CODES.key] = True
    assert _ask(db, "code", said, key=key) == {"sent": True}


def test_files_are_off(db: Session) -> None:
    key = _start(db)
    assert _refused(db, "file", key=key) == (404, "not_found")


def test_a_full_name_is_shown_only_where_allowed(
    db: Session, choices: dict[str, Any]
) -> None:
    person: UUID = uuid4()
    db.add(
        Party(
            id=person,
            tenant_id=TENANT,
            party_type="person",
            display_name="Ada Example",
        )
    )
    db.flush()
    with pytest.raises(names.NameRefused):
        names.choose(db, TENANT, person, "  ada   EXAMPLE ")
    assert names.shown(db, TENANT, uuid4(), [person]) == {person: "Support team"}
    names.choose(db, TENANT, person, "Ada")
    assert names.shown(db, TENANT, uuid4(), [person]) == {person: "Ada"}
    choices[settings.FULL_NAMES.key] = True
    names.choose(db, TENANT, person, "Ada Example")
    assert names.shown(db, TENANT, uuid4(), [person]) == {person: "Ada Example"}
    # chosen while allowed, and not shown once they are not
    choices[settings.FULL_NAMES.key] = False
    assert names.shown(db, TENANT, uuid4(), [person]) == {person: "Support team"}


@pytest.mark.parametrize("counted", ["read:{address}", "read:"])
def test_too_many_reads_are_refused(db: Session, counted: str) -> None:
    key = _start(db)
    with pytest.raises(VisitorRefused) as refused:
        chats.serve(db, _call("state", key=key, over=counted, method="GET"))
    assert refused.value.status == 429


def test_a_chat_is_rated_once_after_it_ends(db: Session) -> None:
    key = _start(db)
    assert _refused(db, "rate", {"score": 4}, key=key) == (409, "not_yet")
    conversation = db.scalar(select(Conversation))
    assert conversation is not None
    conversation.status = "resolved"
    db.flush()
    _ask(db, "rate", {"score": 4}, key=key)
    _ask(db, "rate", {"score": 1}, key=key)
    given = db.scalars(select(ChatRating)).all()
    assert [(row.score, row.week.weekday()) for row in given] == [(4, 0)]


def test_the_week_is_the_companys(db: Session) -> None:
    # Sunday 23:30 UTC is already Monday where the company is.
    late = datetime(2031, 3, 9, 23, 30, tzinfo=UTC)
    key = _start(db)
    conversation = db.scalar(select(Conversation))
    assert conversation is not None
    conversation.status = "resolved"
    db.flush()
    _ask(db, "rate", {"score": 5, "comment": "good"}, key=key, now=late)
    given = db.scalars(select(ChatRating)).one()
    assert given.week.isoformat() == "2031-03-10"
    assert ratings.comments(db, TenantScope(TENANT), [given.id], None) == {
        given.id: "good"
    }


def test_the_figures_stay_and_the_link_goes_with_the_chat(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = _start(db)
    conversation = db.scalar(select(Conversation))
    assert conversation is not None
    conversation.status = "resolved"
    db.flush()
    _ask(db, "rate", {"score": 2}, key=key)
    monkeypatch.setattr(chat_bin, "_links", stand_in(chat_bin._links, lambda *args: []))
    monkeypatch.setattr(
        chat_bin, "marked_rows", lambda scope, model, entry: select(Conversation)
    )
    chat_bin.WEB_CHAT.remove(db, TenantScope(TENANT), uuid4())
    db.flush()
    given = db.scalars(select(ChatRating)).one()
    assert (given.score, given.conversation_id) == (2, None)


def test_forgetting_ends_the_key(db: Session) -> None:
    key = _start(db)
    assert _ask(db, "forget", key=key) == {"forgotten": True}
    assert _refused(db, "message", {"text": "again"}, key=key) == (401, "no_chat")


def test_a_read_writes_seen_once_a_minute(db: Session) -> None:
    key = _start(db)
    chat = db.scalar(select(WebChat))
    assert chat is not None
    _state(db, key, now=NOW + timedelta(seconds=30))
    assert chats.aware(chat.seen_at) == NOW
    _state(db, key, now=NOW + timedelta(seconds=61))
    assert chats.aware(chat.seen_at) == NOW + timedelta(seconds=61)


def test_a_confirmed_chat_confirms_no_second_address(db: Session) -> None:
    key = _start(db)
    chat = db.scalar(select(WebChat))
    assert chat is not None
    chat.confirmed_address, chat.confirmed_form = "a@example.com", "email"
    db.flush()
    ports.install_mailer(lambda *args: True)
    answer = _ask(db, "code", {"address": "thief@example.org"}, key=key)
    assert answer == {"sent": False}
    assert _ask(db, "confirm", {"code": "000000"}, key=key) == {"confirmed": False}
    assert chat.confirmed_address == "a@example.com"
    notes = db.scalars(select(Message).where(Message.direction == "internal")).all()
    assert len(notes) == 1
    assert "note" not in str(_state(db, key))


def test_a_right_code_gives_a_new_key_and_ten_wrong_end_it(db: Session) -> None:
    sent: list[str] = []
    ports.install_mailer(lambda *args: sent.append(args[7]) is None)
    key = _start(db)
    _ask(db, "code", {"address": "a@example.com"}, key=key)
    answer = _ask(db, "confirm", {"code": sent[-1]}, key=key)
    assert answer["confirmed"] is True and answer["key"] != key
    assert _refused(db, "message", {"text": "old"}, key=key) == (401, "no_chat")

    other = _start(db)
    chat = db.scalar(select(WebChat).where(WebChat.key_digest == chats.digest(other)))
    assert chat is not None
    chat.code_wrong = 9
    _ask(db, "code", {"address": "b@example.com"}, key=other)
    wrong = "000000" if sent[-1] != "000000" else "000001"
    _ask(db, "confirm", {"code": wrong}, key=other)
    assert _ask(db, "confirm", {"code": sent[-1]}, key=other) == {"confirmed": False}
    assert _ask(db, "code", {"address": "b@example.com"}, key=other) == {"sent": False}


def test_switched_off_staff_cannot_answer_and_nothing_is_mailed(
    db: Session, choices: dict[str, Any]
) -> None:
    _start(db)
    conversation = db.scalar(select(Conversation))
    assert conversation is not None
    assert commands.why_not(db, TENANT, conversation, NOW) is None
    choices["off"] = True
    assert commands.why_not(db, TENANT, conversation, NOW) == "chat_off"
    ports.install_mailer(lambda *args: True)
    assert answers.mail_unseen(db, TENANT, NOW + timedelta(hours=1)) == 0


@pytest.mark.parametrize("theirs", [True, False])
def test_a_linked_chat_is_mailed_only_to_the_customers_address(
    db: Session, monkeypatch: pytest.MonkeyPatch, theirs: bool
) -> None:
    _start(db)
    conversation = db.scalar(select(Conversation))
    chat = db.scalar(select(WebChat))
    assert conversation is not None and chat is not None
    chat.confirmed_address, chat.confirmed_form = "a@example.com", "email"
    port = SimpleNamespace(has_contact=lambda *args: theirs)
    monkeypatch.setattr(answers.ports_of_inbox, "customer_port", lambda: port)
    assert answers.mailable(db, TENANT, conversation, chat)
    conversation.customer_id = uuid4()
    assert answers.mailable(db, TENANT, conversation, chat) is theirs
