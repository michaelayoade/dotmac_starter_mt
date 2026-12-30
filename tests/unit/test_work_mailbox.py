"""A joiner's work mailbox as People keeps it (new from the rules). The mail
server and the integrator are stood in for."""

from __future__ import annotations

import inspect
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest

pytest.importorskip("dotmac_integration")

from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.messaging.models import OutboxEvent
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_people import mailbox, mailbox_link, staff_forms, work
from dotmac_people.models import WorkMailbox
from dotmac_people.records import Ending
from dotmac_people.service import LEFT
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.unit.test_people_leave import _staff, _tenant, db  # noqa: F401


def _today() -> date:
    """The day of a company that has set no time zone: world time."""
    return datetime.now(UTC).date()


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """What was asked of the integrator, and what it answers."""
    said = SimpleNamespace(sent=[], answer={}, withdrawn=[], on=True, taken=False)

    def send(_db, row, _connection, operation, **_how):
        said.sent.append((operation, row.address))
        return f"{len(said.sent)}"

    def outcome(_db, _row, ref):
        return said.answer.get(ref, ("waiting", ""))

    for name, value in (
        ("_send", send),
        ("_outcome", outcome),
        ("_withdraw", lambda _db, _row, ref: said.withdrawn.append(ref)),
        ("_connection", lambda *args: ("Mail", "example.test")),
        ("_on", lambda *args: said.on),
        ("_anothers", lambda *args: said.taken),
        ("_tell", lambda *args: None),
        ("_write_address", lambda *args: None),
        ("end_links", lambda *args, **kwargs: None),
    ):
        monkeypatch.setattr(mailbox_link, name, value)
    monkeypatch.setattr(
        mailbox, "note", stand_in(mailbox.note, lambda *args, **kwargs: None)
    )
    monkeypatch.setattr(
        mailbox, "end_links", stand_in(mailbox.end_links, lambda *args, **kwargs: None)
    )
    monkeypatch.setattr(work, "day_of", lambda _db, tenant: _today())
    monkeypatch.setattr(work, "_roads", lambda: ())
    monkeypatch.setattr(work, "start_list", lambda *args: None)
    return said


def _asked(db: Session, address: str = "test.person@example.test"):  # noqa: F811
    tenant = _tenant(db)
    employee, _ = _staff(db, tenant)
    row = WorkMailbox(
        tenant_id=tenant.id,
        employee_id=employee.id,
        address=address,
        state="asked",
        since=datetime.now(UTC),
    )
    db.add(row)
    db.flush()
    return tenant, employee, row


def _run(db: Session, row: WorkMailbox) -> None:  # noqa: F811
    mailbox_link.advance(db, row, datetime.now(UTC))


def test_only_the_servers_answer_makes_it_ours(db: Session, server) -> None:  # noqa: F811
    _, _, row = _asked(db)
    _run(db, row)
    _run(db, row)
    assert server.sent == [("make", row.address)]
    assert row.state == "asked" and row.box_made is False
    server.answer["1"] = ("done", "")
    _run(db, row)
    assert row.state == "made" and row.box_made is True


def test_an_address_that_exists_asks_for_another(db: Session, server) -> None:  # noqa: F811
    _, _, row = _asked(db)
    _run(db, row)
    server.answer["1"] = ("refused", "address_taken")
    _run(db, row)
    assert (row.state, row.address, row.box_made) == ("choose", None, False)
    assert "already in use on the mail server" in mailbox.line(row)


def test_another_persons_address_is_not_asked_of_the_server(
    db: Session,  # noqa: F811
    server,
) -> None:
    _, _, row = _asked(db)
    server.taken = True
    _run(db, row)
    assert row.state == "choose" and server.sent == []


def test_a_server_that_fails_is_tried_again_by_itself(
    db: Session,  # noqa: F811
    server,
) -> None:
    _, _, row = _asked(db)
    _run(db, row)
    server.answer["1"] = ("unknown", "answer_lost")
    _run(db, row)
    _run(db, row)  # waits an hour
    assert len(server.sent) == 1 and row.state == "asked"
    row.try_after = datetime.now(UTC) - timedelta(seconds=1)
    _run(db, row)
    assert len(server.sent) == 2


def test_access_ends_on_the_last_day_and_the_box_closes_after(
    db: Session,  # noqa: F811
    server,
) -> None:
    tenant, employee, row = _asked(db)
    row.state, row.box_made = "made", True
    work.end_employment(
        db,
        tenant_id=tenant.id,
        actor=uuid4(),
        employee_id=employee.id,
        last_day=_today(),
        how=Ending.RESIGNED,
        reason="made up",
    )
    work.close_due(db, tenant_id=tenant.id, on=_today() + timedelta(days=1))
    told = db.scalars(select(OutboxEvent).where(OutboxEvent.event_type == LEFT)).all()
    assert [e.payload["employee_id"] for e in told] == [str(employee.id)]
    # switched off: making stops, closing doesn't
    server.on = False
    mailbox_link.heard_left(told[0], db)
    _run(db, row)
    assert server.sent == [("suspend", row.address)]
    server.answer["1"] = ("done", "")
    _run(db, row)
    assert row.state == "closed"


def test_a_make_still_running_is_withdrawn_before_the_box_is_closed(
    db: Session,  # noqa: F811
    server,
) -> None:
    _, _, row = _asked(db)
    _run(db, row)
    mailbox_link._ask_to_close(db, row)
    _run(db, row)
    assert server.withdrawn == ["1"] and [s for s, _ in server.sent] == ["make"]
    server.answer["1"] = ("unknown", "answer_lost")
    _run(db, row)
    _run(db, row)
    assert server.sent[-1][0] == "suspend"


def test_a_box_that_is_not_ours_is_left_for_a_person(
    db: Session,  # noqa: F811
    server,
) -> None:
    _, _, row = _asked(db)
    row.state, row.box_made = "closing", True
    _run(db, row)
    server.answer["1"] = ("refused", "not_ours")
    _run(db, row)
    assert row.state == "not_closed"
    assert "do it on the mail server" in mailbox.line(row)


def test_no_link_again_once_a_password_was_set_here(
    db: Session,  # noqa: F811
    server,
) -> None:
    tenant, employee, row = _asked(db)
    row.state, row.box_made, row.link = "made", True, "set"
    db.flush()
    ctx = SimpleNamespace(db=db, tenant_id=tenant.id, actor_id=str(uuid4()))
    with pytest.raises(ConflictError, match="set from here once"):
        mailbox.send_link(ctx, str(employee.id), {})
    assert mailbox_link._may_set(db, tenant.id, employee.id) is None


def test_the_link_goes_to_no_address_the_employer_keeps() -> None:
    contacts = [
        ("ada@example.test", ""),
        ("work@other.test", "employer"),
        ("ada@home.test", ""),
    ]
    assert (
        mailbox_link.private_of(None, contacts, "example.test", "") == "ada@home.test"
    )
    two = [*contacts, ("ada@second.test", "")]
    assert mailbox_link.private_of(None, two, "example.test", "") == ""


@pytest.mark.parametrize(
    ("pattern", "made"),
    [("first.last", "zoe.obi"), ("flast", "zobi"), ("first", "zoe")],
)
def test_the_address_pattern(pattern: str, made: str) -> None:
    assert mailbox_link.slug("Zo\u00eb", "Obi", pattern) == made


@pytest.fixture
def post(monkeypatch: pytest.MonkeyPatch, server) -> SimpleNamespace:
    """The private contacts on record, and where links were sent."""
    said = SimpleNamespace(contacts=[], to=[])
    held = SimpleNamespace(hours=24)

    real = inspect.signature(mailbox_link.create_dispatch)

    def dispatch(*args, **how):
        real.bind(*args, **how)
        said.to.append(how["address"])

    for name, value in (
        ("_emails", lambda *args: [(one, "") for one in said.contacts]),
        ("resolve", lambda _db, spec, **how: spec.default),
        ("_base", lambda *args: "https://staff.example.test"),
        ("make_link", lambda *args, **how: "/link#made-up"),
        ("create_dispatch", dispatch),
        ("_PURPOSE", held),
    ):
        monkeypatch.setattr(mailbox_link, name, value)
    return said


def _made(db: Session, private: str):  # noqa: F811
    tenant, employee, row = _asked(db)
    row.state, row.box_made = "made", True
    row.private_address, row.asked_by = private, uuid4()
    db.flush()
    return tenant, employee, row


def test_by_itself_the_link_goes_only_to_the_address_of_hiring(
    db: Session,  # noqa: F811
    server,
    post,
) -> None:
    tenant, employee, row = _made(db, "ada@home.test")
    post.contacts = ["other@home.test"]
    _run(db, row)
    assert post.to == [] and "link again" in mailbox.line(row)
    ctx = SimpleNamespace(db=db, tenant_id=tenant.id, actor_id=str(uuid4()))
    mailbox.send_link(ctx, str(employee.id), {})
    _run(db, row)
    assert post.to == ["other@home.test"]
    # a change now ends the link that is out: the kernel asks for this address
    post.contacts = ["third@home.test"]
    assert mailbox_link._held(db, tenant.id, employee.id) is None


def test_hired_with_no_private_address_nothing_goes_by_itself(
    db: Session,  # noqa: F811
    server,
    post,
) -> None:
    _, _, row = _made(db, "")
    post.contacts = ["added.later@home.test"]
    _run(db, row)
    assert post.to == [] and "link again" in mailbox.line(row)


def test_their_own_mailbox_ticked_needs_its_address() -> None:
    with pytest.raises(ConflictError, match="Type the work e-mail"):
        staff_forms.hire(None, uuid4(), {"their_mailbox": "on", "work_email": " "})


def test_each_message_has_a_text_for_each_of_its_channels() -> None:
    shipped = {text.key for text in mailbox.TEXTS}
    for notice in (mailbox.CHOOSE_NOTICE, mailbox.STILL_OPEN_NOTICE):
        assert notice.channels == ("email", "screen")
        assert {f"{notice.code}:{c}" for c in notice.channels} <= shipped
