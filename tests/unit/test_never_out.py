"""Records marked never to go outward: the start names each road that would
still give one out, and the roads that read lists leave it out. Not run."""

from __future__ import annotations

import inspect
from types import SimpleNamespace
from uuid import uuid4

import pytest
import sqlalchemy as sa
from dotmac_kernel import (
    _in_use,
    doctype,
    doctype_resource,
    history_rights,
    never_out,
    recycle_bin,
)
from dotmac_kernel.never_out import check_never_out, roads_out
from dotmac_kernel.report_declarations import ReportDefinition, ReportShape
from sqlalchemy.orm import Session


def _list(code: str, never_out: bool) -> SimpleNamespace:
    return SimpleNamespace(
        code=code,
        never_out=never_out,
        table="",
        reaches=(),
        related=(),
        columns=(),
        filters=(),
    )


def test_a_report_and_a_message_over_a_marked_list_are_named() -> None:
    marked = _list("made.case", True)
    notice = SimpleNamespace(code="made.case_waits", hides_recipient=False, about="")
    report = ReportDefinition("made.cases", "Cases", ReportShape("made.case"))
    assert roads_out({}, (marked,), (notice, report)) == [
        "made.case: the message list names who made.case_waits told",
        "made.case: the source of report made.cases",
    ]


def test_another_list_that_names_it_is_named() -> None:
    marked = _list("made.case", True)
    other = _list("made.person", False)
    other.columns = (SimpleNamespace(record="made.case"),)  # type: ignore[attr-defined]
    assert roads_out({}, (marked, other), ()) == [
        "made.case: read by the list made.person"
    ]


def test_reports_leave_a_marked_list_out(monkeypatch: pytest.MonkeyPatch) -> None:
    from dotmac_reporting import datasets

    marked, plain = _list("made.case", True), _list("made.thing", False)
    monkeypatch.setattr(datasets, "installed_datasets", lambda: (marked, plain))
    assert datasets.datasets() == (plain,)
    assert datasets.find_dataset("made.case") is None


def _kind(code: str, never_out: str = "", link: str = "") -> tuple[object, object]:
    columns = [sa.Column("id", sa.Uuid(), primary_key=True)]
    if link:
        columns.append(
            sa.Column(
                f"{link}_id",
                sa.Uuid(),
                info=doctype._info("Linked", None, (), link=link),
            )
        )
    table = sa.Table(f"{code}s", sa.MetaData(), *columns)
    return (
        SimpleNamespace(code=code, never_out=never_out, parents=()),
        SimpleNamespace(__table__=table),
    )


def test_a_link_from_another_record_is_named() -> None:
    kinds = {
        "cases": _kind("case", never_out="private"),
        "things": _kind("thing", link="case"),
    }
    assert roads_out(kinds, (), ()) == ["case: listed and chosen from thing"]
    # the marked record may link to an ordinary one
    other = {
        "cases": _kind("case", never_out="private", link="thing"),
        "things": _kind("thing"),
    }
    assert roads_out(other, (), ()) == []


def _linked() -> tuple[sa.Table, sa.Table]:
    meta = sa.MetaData()
    person = sa.Table("persons", meta, sa.Column("id", sa.Uuid(), primary_key=True))
    case = sa.Table(
        "cases",
        meta,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("person_id", sa.Uuid(), sa.ForeignKey("persons.id")),
    )
    return person, case


def test_a_refusal_and_a_preview_say_other_records(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    person, case = _linked()
    marked = SimpleNamespace(
        code="case", never_out="private", plural="Cases", bin_lets_go=False
    )
    monkeypatch.setattr(
        doctype, "kind_of", lambda table: marked if table is case else None
    )
    monkeypatch.setattr(
        recycle_bin, "load", lambda path: SimpleNamespace(__table__=person)
    )
    engine = sa.create_engine("sqlite://")
    person.metadata.create_all(engine)
    who = uuid4()
    spec = SimpleNamespace(models=("made:Person",), children=())
    with Session(engine) as db:
        db.execute(person.insert().values(id=who))
        db.execute(case.insert().values(id=uuid4(), person_id=who))
        assert _in_use.used_by(db, None, {person: [who]}) == {"other records"}
        lines = recycle_bin.pointing_at(db, uuid4(), spec, who)  # type: ignore[arg-type]
    # no kind and no count: only the marker, which makes the ordinary sentence
    assert lines == (recycle_bin.HIDDEN_REASON,)


def test_history_of_a_marked_record_follows_its_rule(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Who is no super administrator reads a line only where the record's rule
    shows the record; a super administrator reads every line."""
    monkeypatch.setattr(history_rights, "_UNNAMED", {})
    monkeypatch.setattr(
        history_rights, "_condition", lambda reader, name, rid: sa.false()
    )
    kind, rid = sa.literal("case"), sa.literal("1")
    engine = sa.create_engine("sqlite://")
    with engine.connect() as db:
        for everything, seen in ((False, None), (True, 1)):
            reader = SimpleNamespace(everything=everything, hidden={}, tenant_id=None)
            said = history_rights.history_readable(reader, kind, rid, ("case",))  # type: ignore[arg-type]
            assert db.execute(sa.select(sa.literal(1)).where(said)).scalar() == seen


def test_a_hand_made_list_of_a_module_is_seen(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    kinds = {"cases": _kind("case", never_out="private")}
    monkeypatch.setattr(never_out, "kinds_by_table", lambda: kinds)
    monkeypatch.setattr(doctype_resource, "all_resources", lambda: ())
    hand_made = _list("made.every_case", False)
    hand_made.table = "cases"
    module = SimpleNamespace(datasets=(hand_made,), contributions=())
    with pytest.raises(doctype.KindError, match=r"made\.every_case"):
        check_never_out((module,))


def test_papers_of_a_marked_record_need_their_own_rule() -> None:
    marked = _list("made.case", True)
    papers = SimpleNamespace(code="made.case", right="made.read", visible=None)
    assert roads_out({}, (marked,), (papers,)) == [
        "made.case: its papers are listed by the right alone"
    ]
    papers.visible = lambda db, tenant, person: None
    assert roads_out({}, (marked,), (papers,)) == []


def test_a_removed_marked_record_is_read_by_a_super_administrator_only() -> None:
    said = inspect.getsource(history_rights._condition)
    assert "reader.sees_gone and not marked" in said
    assert "reader.sees_gone and not kind.never_out" in said
