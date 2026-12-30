"""Journals and orders from a file are taken back only as untouched drafts, by
their own ending step (E81, money). Not run."""

from __future__ import annotations

import uuid
from datetime import datetime
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from dotmac_accounting import hand_journals
from dotmac_accounting.contracts import JournalStatus
from dotmac_imports import definitions, undo
from dotmac_imports.contracts import FieldDeclarationError, FieldSet, FieldSpec
from dotmac_imports.kinds import ImportKind, KindContext
from dotmac_imports.take_back import Judged, TakeBack
from dotmac_kernel import doctype_resource
from dotmac_kernel.taken_back import TakenBack, ended_by_step, switched_off
from dotmac_procurement import old_orders, ports
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

_TENANT = uuid.uuid4()
_SAVE = datetime(2026, 1, 1, 9, 0, 0)


class _Base(DeclarativeBase):
    pass


class _Document(_Base):
    __tablename__ = "zz_documents"
    __kind__ = SimpleNamespace(read="zz.document.read", title="number")

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid(), primary_key=True)
    status: Mapped[str] = mapped_column(sa.String(20))


def _money(take_back: TakeBack) -> ImportKind:
    nothing = lambda *a: []  # noqa: E731
    return ImportKind(
        code="zz.money",
        name="Money",
        permission="zz.money.import",
        fields=FieldSet((FieldSpec("name", label="Name"),)),
        check=nothing,
        write=nothing,
        identity=nothing,
        exists=nothing,
        money=True,
        take_back=take_back,
    )


def test_money_takes_back_drafts_and_nothing_else() -> None:
    nothing = lambda *a: []  # noqa: E731
    with pytest.raises(FieldDeclarationError, match="drafts"):
        _money(TakeBack("Closed", "", nothing, nothing))
    drafts = TakeBack("Voided", "", nothing, nothing, drafts_only=True)
    assert _money(drafts).take_back is drafts
    # an owner who says no draft gives a money record no take-back at all
    resource = SimpleNamespace(taken_back=switched_off("On its page."))
    assert definitions._take_back(resource, True) is None


@pytest.mark.parametrize(
    ("said", "draft"),
    [
        ({}, True),
        ({"status": JournalStatus.SUBMITTED}, False),
        ({"status": JournalStatus.POSTED}, False),
        ({"posted_at": _SAVE}, False),
        ({"approved_at": _SAVE}, False),
        ({"source_owner": "billing"}, False),
    ],
)
def test_what_a_draft_journal_is(said, draft) -> None:
    journal = SimpleNamespace(
        **{
            "status": JournalStatus.DRAFT,
            "source_owner": "accounting",
            "posted_at": None,
            "approved_at": None,
            **said,
        }
    )
    assert hand_journals.JOURNAL_TAKEN_BACK.draft(journal) is draft
    assert hand_journals.JOURNAL_TAKEN_BACK.step == "void"


@pytest.mark.parametrize(
    ("status", "draft"),
    [("draft", True), ("pending_approval", False), ("approved", False)],
)
def test_what_a_draft_order_is(status, draft) -> None:
    assert old_orders.ORDER_TAKEN_BACK.draft(SimpleNamespace(status=status)) is draft
    assert old_orders.ORDER_TAKEN_BACK.step == "cancel"


@pytest.mark.parametrize("named", [(), ("bill BILL-12",)])
def test_an_order_is_held_by_what_its_owners_name(monkeypatch, named) -> None:
    monkeypatch.setattr(ports, "holders", lambda *a: named)
    ctx = SimpleNamespace(db=None, tenant_id=_TENANT)

    said = old_orders.ORDER_TAKEN_BACK.stands(ctx, uuid.uuid4())

    assert said == ("Already used (bill BILL-12)." if named else "")


@pytest.mark.parametrize("second", [True, False])
def test_a_second_approver_for_voiding_is_said(monkeypatch, second) -> None:
    monkeypatch.setattr(hand_journals, "resolve", lambda *a, **k: second)
    ctx = SimpleNamespace(db=None, tenant_id=_TENANT)

    said = hand_journals.void_stands(ctx, uuid.uuid4())

    assert ("Somebody else must approve" in said) is second


@pytest.mark.parametrize(("columns", "box"), [((), "why"), (("why",), "why_now")])
def test_the_ending_step_is_the_owners_with_the_reason_and_version(
    monkeypatch, columns, box
) -> None:
    asked = []
    monkeypatch.setattr(
        doctype_resource,
        "send",
        lambda ctx, item, code, record, given, version, *, key: asked.append(
            (code, given, version)
        ),
    )
    spec = SimpleNamespace(version=SimpleNamespace(read=lambda ctx, record: "7"))
    item = SimpleNamespace(
        kind=SimpleNamespace(declared=SimpleNamespace(spec=spec)),
        model=SimpleNamespace(__table__=SimpleNamespace(columns=columns)),
    )
    said = ended_by_step(
        "void", "Voided", "", done=lambda row: False, draft=lambda row: True
    )

    said.back(SimpleNamespace(), item, uuid.uuid4(), "key", "Wrong file")

    assert asked == [("void", {box: "Wrong file"}, "7")]


def _judge(monkeypatch, *, status="draft", may=True, files=False, held=""):
    engine = sa.create_engine("sqlite://")
    _Base.metadata.create_all(engine)
    db = Session(engine)
    record = uuid.uuid4()
    db.add(_Document(id=record, status=status))
    db.flush()
    spec = SimpleNamespace(
        action=lambda code: SimpleNamespace(permission="zz.document.void"),
        version=SimpleNamespace(read=lambda ctx, one: "3"),
    )
    resource = SimpleNamespace(
        code="zz.document",
        model=_Document,
        lines=(),
        kind=SimpleNamespace(declared=SimpleNamespace(spec=spec)),
        reader=SimpleNamespace(
            records=lambda ctx, ids: {one: {"number": "D-1"} for one in ids}
        ),
        taken_back=TakenBack(
            "Voided",
            "",
            lambda row: row.status == "void",
            lambda *a: None,
            stands=lambda ctx, one: held,
            draft=lambda row: row.status == "draft",
            step="void",
        ),
    )
    ctx = SimpleNamespace(can=lambda right: may or right.endswith(".read"))
    monkeypatch.setattr(definitions, "api_context", lambda *a, **k: ctx)
    monkeypatch.setattr(definitions, "record_type", lambda table: "zz")
    monkeypatch.setattr(definitions, "_used", lambda *a, **k: {})
    monkeypatch.setattr(definitions, "_used_by_lines", lambda *a: {})
    monkeypatch.setattr(definitions, "_changed", lambda *a: frozenset())
    monkeypatch.setattr(definitions, "_files", lambda *a: files)
    real = db.get
    monkeypatch.setattr(
        db, "get", lambda model, key: real(model, key) if model is _Document else 1
    )
    context = KindContext(db, _TENANT, uuid.uuid4(), uuid.uuid4(), "", "")
    take = definitions._take_back(resource, True)
    assert take is not None and take.drafts_only and take.hold is not None
    (found,) = take.judge(context, {"ids": [str(record)]}, _SAVE)
    return found


def test_an_untouched_draft_goes_with_the_version_seen(monkeypatch) -> None:
    found = _judge(monkeypatch)
    assert (found.why, found.version) == ("", "3")


@pytest.mark.parametrize(
    ("said", "why"),
    [
        ({"status": "approved"}, "no longer a draft"),
        ({"status": "void"}, "Already voided"),
        ({"may": False}, "may not"),
        ({"files": True}, "files"),
        ({"held": "Already used (bill BILL-12)."}, "BILL-12"),
    ],
)
def test_what_keeps_a_document(monkeypatch, said, why) -> None:
    assert why in _judge(monkeypatch, **said).why


def test_what_points_at_a_line_holds_the_record(monkeypatch) -> None:
    metadata = sa.MetaData()
    lines = sa.Table(
        "zz_lines",
        metadata,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid()),
        sa.Column("document_id", sa.Uuid()),
    )
    receipts = sa.Table(
        "zz_receipt_lines",
        metadata,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid()),
        sa.Column("order_line", sa.Uuid()),
    )
    engine = sa.create_engine("sqlite://")
    metadata.create_all(engine)
    db = Session(engine)
    document, line = uuid.uuid4(), uuid.uuid4()
    db.execute(lines.insert().values(id=line, tenant_id=_TENANT, document_id=document))
    db.execute(
        receipts.insert().values(id=uuid.uuid4(), tenant_id=_TENANT, order_line=line)
    )
    monkeypatch.setattr(
        definitions, "_referring", lambda model: [(receipts, receipts.c.order_line)]
    )
    model = SimpleNamespace(
        __table__=lines, __kind__=SimpleNamespace(parent="document_id")
    )

    found = definitions._used_by_lines(
        db, _TENANT, [document], _SAVE, (SimpleNamespace(model=model),)
    )

    assert found == {document: ["zz receipt lines"]}


def test_the_worker_locks_before_it_judges() -> None:
    order: list[str] = []
    record = uuid.uuid4()
    row = SimpleNamespace(
        result={"ids": [str(record)]}, created_at=_SAVE, taken_back=None
    )

    def judge(context, result, since):
        order.append("judge")
        return [Judged(record, "D-1")]

    take = TakeBack(
        "Voided",
        "",
        judge,
        lambda *a: None,
        drafts_only=True,
        hold=lambda context, ids: order.append("hold"),
    )
    db = SimpleNamespace(scalars=lambda query: [row])
    context = KindContext(db, _TENANT, uuid.uuid4(), uuid.uuid4(), "", "")
    run = SimpleNamespace(tenant_id=_TENANT, id=uuid.uuid4())

    undo._judged(context, run, SimpleNamespace(take_back=take), True)

    assert order == ["hold", "judge"]


def test_a_document_changed_since_the_press_stays(monkeypatch) -> None:
    record = uuid.uuid4()
    row = SimpleNamespace(
        result={"ids": [str(record)]},
        left_why=None,
        taken_back=None,
        seen={str(record): "3"},
    )
    ended: list[object] = []
    take = TakeBack("Voided", "", lambda *a: [], lambda *a: ended.append(a))
    run = SimpleNamespace(
        id=uuid.uuid4(),
        tenant_id=_TENANT,
        undo_asked_at=_SAVE,
        undo_reason="Wrong file",
        undone_at=None,
        taken_back=None,
    )
    db = SimpleNamespace(flush=lambda: None)
    monkeypatch.setattr(
        undo, "_found", lambda *a, **k: (run, SimpleNamespace(take_back=take))
    )
    monkeypatch.setattr(undo, "_context", lambda *a: SimpleNamespace(db=db))
    monkeypatch.setattr(
        undo, "_judged", lambda *a: ([Judged(record, "D-1", "", "4")], [row])
    )
    monkeypatch.setattr(undo, "write_audit_event", lambda *a, **k: None)

    undo.carry_out(db, SimpleNamespace(person_id=uuid.uuid4()), run_id=run.id)

    assert not ended and row.left_why == "It changed since you looked."
