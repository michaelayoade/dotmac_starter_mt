"""A staff answer reaching the customer, and the files that go with it. Not run."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_files import UnsafeFile, own
from dotmac_inbox import ticket_link
from dotmac_inbox.screens import commands as inbox
from dotmac_kernel.lists import ActionRefused
from dotmac_template_studio.notices import NOTICE_POINT
from dotmac_ticketing.screens import notices, ports

_TENANT = uuid4()


def _event(**payload: object) -> SimpleNamespace:
    said = {
        "ticket_id": str(uuid4()),
        "comment_id": str(uuid4()),
        "is_internal": False,
        "author_kind": "staff",
        **payload,
    }
    return SimpleNamespace(tenant_id=_TENANT, payload=said)


@pytest.fixture
def world(monkeypatch):
    """One ticket of one customer, one answer; what was queued is kept."""
    ticket = SimpleNamespace(
        id=uuid4(),
        customer_id=uuid4(),
        opened_by_id=None,
        number="T-1",
        title="No connection",
    )
    comment = SimpleNamespace(
        id=uuid4(), body="It is fixed.", deleted_at=None, is_internal=False
    )
    made = SimpleNamespace(
        ticket=ticket, comment=comment, queued=[], signs=True, on=True, settings={}
    )
    made.db = SimpleNamespace(scalar=lambda _query: comment)
    held = {
        notices.CARRIES.key: "text",
        notices.ANSWER_LINK_TEXT.key: "Sign in:",
        notices.ANSWER_FILE_MB.key: 5,
    }
    made.settings = held
    for name, value in {
        "tickets_by_id": lambda db, scope, ids: {ids[0]: ticket},
        "list_file_links": lambda *a, **k: [],
        "get_rule": lambda *a: SimpleNamespace(enabled=made.on),
        "answer_carrier": lambda: None,
        "_customer_person": lambda *a: uuid4(),
        "load_branding": lambda *a: {"app_url": "https://app.example"},
        "resolve_value": lambda db, domain, key: held[key],
        "someone_signs_in": lambda *a, **k: made.signs,
        "raise_notice": lambda *a, **k: made.queued.append(k),
    }.items():
        monkeypatch.setattr(notices, name, value)
    return made


def test_an_answer_is_mailed_with_its_text(world) -> None:
    notices.answered(_event(), world.db)
    assert world.queued[0]["values"]["answer"] == "It is fixed."


@pytest.mark.parametrize(
    "payload", [{"is_internal": True}, {"author_kind": "customer"}]
)
def test_an_internal_note_and_a_customers_words_are_never_sent(world, payload) -> None:
    notices.answered(_event(**payload), world.db)
    assert world.queued == []


def test_nothing_goes_while_the_message_is_switched_off(world) -> None:
    world.on = False
    notices.answered(_event(), world.db)
    assert world.queued == []


def test_the_conversation_takes_it_and_no_mail_goes(world, monkeypatch) -> None:
    monkeypatch.setattr(notices, "answer_carrier", lambda: lambda *a: True)
    notices.answered(_event(), world.db)
    assert world.queued == []


def test_a_link_goes_only_where_somebody_signs_in(world) -> None:
    world.settings[notices.CARRIES.key] = "link"
    notices.answered(_event(), world.db)
    assert world.queued[0]["values"]["answer"] == "Sign in: https://app.example"
    world.signs = False
    notices.answered(_event(), world.db)
    assert world.queued[1]["values"]["answer"] == "It is fixed."


def test_the_mail_goes_to_the_colleague_who_asked(world) -> None:
    world.ticket.opened_by_id = uuid4()
    notices.answered(_event(), world.db)
    assert world.queued[0]["audiences"]["customer"] == [world.ticket.opened_by_id]


def test_a_ticket_without_a_customer_answers_only_its_requester() -> None:
    ticket = SimpleNamespace(
        requester_email="Ann@Example.com", contact_email=None, contact_phone="+000 1"
    )
    for contact, theirs in (
        ("ann@example.com", True),
        ("other@example.com", False),
        ("0001", True),
        ("", False),
    ):
        row = SimpleNamespace(contact=contact)
        assert ticket_link._requesters(ticket, row) is theirs


def test_every_ticket_message_to_the_customer_is_taken_back() -> None:
    declared = {
        one.entry.code
        for one in notices.module_with_notices.contributions
        if one.point == NOTICE_POINT and "customer" in one.entry.audiences
    }
    assert set(ports.customer_messages()) == declared
    assert notices.ANSWERED.code in declared


@pytest.fixture
def stored(monkeypatch):
    """One staff file hanging on one message of one record type."""
    made = SimpleNamespace(record=uuid4(), file=uuid4(), dispatch=uuid4())
    link = SimpleNamespace(record_type="test.record", record_id=made.record)
    monkeypatch.setitem(
        own._SENDABLE, "test.record", lambda db, t, record, d: d == made.dispatch
    )
    for name, value in {
        "active_links": lambda db, scope, file_id: (
            [link] if file_id == made.file else []
        ),
        "get_file": lambda *a, **k: SimpleNamespace(use_code=own.STAFF_FILES.use.code),
        "verified_read_target": lambda *a, **k: None,
        "upload_provider": lambda *a, **k: None,
        "read_verified": lambda *a, **k: SimpleNamespace(content=b"file"),
        "media_types": lambda *_: (),
    }.items():
        monkeypatch.setattr(own, name, value)
    return made


def _context(ref: str, dispatch) -> SimpleNamespace:
    return SimpleNamespace(
        db=None,
        tenant_id=_TENANT,
        dispatch_id=dispatch,
        ref=SimpleNamespace(ref=ref),
    )


def test_a_message_reads_its_own_file(stored) -> None:
    ref = own.attachment_ref("test.record", stored.record, stored.file)
    assert own.sent_attachment(_context(ref, stored.dispatch)) == b"file"


def test_somebody_elses_number_is_refused(stored) -> None:
    refused = (
        str(stored.file),  # a number alone
        own.attachment_ref("test.record", stored.record, uuid4()),  # another file
        own.attachment_ref("test.record", uuid4(), stored.file),  # another record
        own.attachment_ref("test.other", stored.record, stored.file),
    )
    for ref in refused:
        with pytest.raises(UnsafeFile):
            own.sent_attachment(_context(ref, stored.dispatch))
    with pytest.raises(UnsafeFile):  # another message's sending
        ref = own.attachment_ref("test.record", stored.record, stored.file)
        own.sent_attachment(_context(ref, uuid4()))


def test_staff_are_told_before_a_link_nobody_could_open(monkeypatch) -> None:
    monkeypatch.setattr(inbox, "app_address", lambda *a: "https://x")
    monkeypatch.setattr(
        inbox.ports,
        "customer_port",
        lambda: SimpleNamespace(signs_in=lambda *a: False),
    )
    row = SimpleNamespace(customer_id=uuid4())
    with pytest.raises(ActionRefused) as refused:
        inbox._file_link(None, _TENANT, row)
    assert refused.value.word == inbox.REFUSED["file_no_sign_in"]
