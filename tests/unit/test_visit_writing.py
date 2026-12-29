"""The technician writes to the customer of their own visit (J4). Not yet run."""

from types import SimpleNamespace
from uuid import uuid4

import pytest
import sqlalchemy as sa
from dotmac_inbox.models import VISIT_REF, Message, answers_them
from dotmac_inbox.screens import visit_writing
from dotmac_kernel.commands import Key
from dotmac_kernel.exceptions import ConflictError, ForbiddenError
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_work_orders import wiring

ME, TENANT = uuid4(), uuid4()


def _visit(**changed: object) -> SimpleNamespace:
    row = SimpleNamespace(
        id=uuid4(),
        tenant_id=TENANT,
        installer_id=ME,
        status="scheduled",
        customer_id=uuid4(),
        ticket_id=None,
        contact_phone=None,
    )
    vars(row).update(changed)
    return row


def _press(row: SimpleNamespace, *, may: bool = True) -> None:
    ctx = SimpleNamespace(
        can=lambda right: may,
        db=SimpleNamespace(get=lambda *a, **k: row),
        tenant_id=TENANT,
        actor=SimpleNamespace(id=ME),
        actor_id=str(ME),
        now=None,
    )
    wiring._write_customer(
        ctx,
        row.id,
        key=Key("form", "one"),
        reason="",
        day=None,
        values={"message": "I arrive at ten"},
    )


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    went: list[object] = []
    road = SimpleNamespace(write=lambda *args: went.append(args) or True)
    monkeypatch.setattr(wiring, "writing_road", lambda: road)
    monkeypatch.setattr(wiring, "write_audit_event", lambda *a, **k: None)
    return went


def test_without_the_right_nothing_goes(sent: list[object]) -> None:
    with pytest.raises(ForbiddenError):
        _press(_visit(), may=False)
    assert not sent


@pytest.mark.parametrize(
    "changed", [{"installer_id": uuid4()}, {"status": "completed"}]
)
def test_only_their_own_open_visit(
    sent: list[object], changed: dict[str, object]
) -> None:
    with pytest.raises(ConflictError):
        _press(_visit(**changed))
    assert not sent


def test_their_message_is_no_answer() -> None:
    statement = sa.select(Message.id).where(answers_them())
    said = str(statement.compile(compile_kwargs={"literal_binds": True}))
    assert VISIT_REF in said


def test_the_technicians_name_stands_before_the_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    found = SimpleNamespace(id=uuid4())
    who = SimpleNamespace(tenant_id=TENANT, display_name="Ada Test")
    db = SimpleNamespace(
        get=lambda model, *a, **k: who if model.__name__ == "Party" else found
    )
    went: list[tuple[str, str]] = []
    monkeypatch.setattr(
        visit_writing,
        "_accounts",
        stand_in(visit_writing._accounts, lambda *a: [uuid4()]),
    )
    monkeypatch.setattr(
        visit_writing, "_found", stand_in(visit_writing._found, lambda *a: found)
    )
    monkeypatch.setattr(
        visit_writing.commands,
        "said_already",
        stand_in(visit_writing.commands.said_already, lambda *a: False),
    )
    monkeypatch.setattr(
        visit_writing.commands,
        "send_reply",
        lambda db, tenant, row, body, *, ref, author, at: went.append((body, ref)),
    )
    assert visit_writing.write(db, TENANT, uuid4(), None, "At ten", "v:1", ME, None)
    assert went == [("Ada Test: At ten", f"{VISIT_REF}v:1")]


def test_a_number_is_the_same_however_it_was_written() -> None:
    assert visit_writing._number("0700 000 0001") == visit_writing._number(
        "+999 700 000 0001"
    )
    assert visit_writing._number("12") == ""


def test_a_conversation_knows_the_visits_it_was_written_from() -> None:
    said = str(
        sa.select(sa.column("id")).where(
            visit_writing.written(TENANT, uuid4(), sa.column("id"))
        )
    )
    assert "supplied_message_ref" in said
