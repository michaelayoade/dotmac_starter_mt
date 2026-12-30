"""Who is shown a line of history (`dotmac_kernel.history_rights`): the rule's
cases over probe tables. Which kinds and records a person sees is put in by the
test; how the data objects answer that is their own."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from dotmac_kernel import dataset_query, doctype, history_rights
from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.audit_record import _parents
from dotmac_kernel.history_rights import (
    HistoryReader,
    ask_together,
    history_changes,
    history_readable,
    may_read,
)
from dotmac_kernel.testing.stand_ins import stand_in
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

TENANT = uuid.UUID(int=10)
SEEN, UNSEEN, GONE = (uuid.UUID(int=n) for n in (1, 2, 3))
LINE, ORPHAN, OTHERS = (uuid.UUID(int=n) for n in (4, 5, 6))
CUSTOMER = uuid.UUID(int=7)

_META = sa.MetaData()


def _table(name: str, *more: sa.Column) -> sa.Table:
    return sa.Table(
        name,
        _META,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid()),
        *more,
    )


CASES = _table("probe_case", sa.Column("customer_id", sa.Uuid()))
LINES = _table("probe_line", sa.Column("case_id", sa.Uuid()))
CUSTOMERS = _table("probe_customer")
_KINDS = {
    name: (SimpleNamespace(code=name, read=f"{name}.read"), table)
    for name, table in (
        ("probe_case", CASES),
        ("probe_line", LINES),
        ("probe_customer", CUSTOMERS),
    )
}


@pytest.fixture
def db() -> Iterator[Session]:
    engine = sa.create_engine("sqlite://", poolclass=StaticPool)
    AuditEvent.__table__.create(engine)
    _META.create_all(engine)
    with Session(engine) as session:
        session.execute(
            CASES.insert(),
            [
                {"id": SEEN, "tenant_id": TENANT, "customer_id": CUSTOMER},
                {"id": UNSEEN, "tenant_id": TENANT, "customer_id": None},
            ],
        )
        session.execute(CUSTOMERS.insert(), [{"id": CUSTOMER, "tenant_id": TENANT}])
        for record_type, record_id, details in (
            ("probe_case", SEEN, {}),
            ("probe_case", UNSEEN, {}),
            ("probe_case", GONE, {}),
            ("probe_line", LINE, {"parents": {"case_id": {"id": str(SEEN)}}}),
            ("probe_line", ORPHAN, {}),
            ("probe_line", OTHERS, {"parents": {"case_id": {"id": str(UNSEEN)}}}),
        ):
            session.add(
                AuditEvent(
                    tenant_id=TENANT,
                    actor_type="user",
                    actor_id="p",
                    action="record.deleted",
                    entity_type=record_type,
                    entity_id=str(record_id),
                    occurred_at=datetime(2026, 1, 1, tzinfo=UTC),
                    details={"changes": [], **details},
                )
            )
        session.flush()
        yield session


@pytest.fixture(autouse=True)
def _probes(monkeypatch) -> None:
    """A person who sees case SEEN and no customer."""

    def seen(reader: HistoryReader, code: str) -> list[sa.Select]:
        ids = {"probe_case": [SEEN]}.get(code)
        if ids is None or not reader.viewer.holds(f"{code}.read"):
            return []
        return [sa.select(CASES.c.id).where(CASES.c.id.in_(ids))]

    monkeypatch.setattr(
        history_rights,
        "_found",
        lambda record_type: [_KINDS[record_type]] if record_type in _KINDS else [],
    )
    monkeypatch.setattr(history_rights, "_seen", seen)
    monkeypatch.setattr(history_rights, "_off", lambda schema: False)
    monkeypatch.setattr(
        history_rights,
        "_is_super",
        stand_in(history_rights._is_super, lambda *a: False),
    )
    monkeypatch.setattr(
        history_rights, "_hidden", stand_in(history_rights._hidden, lambda *a: {})
    )
    monkeypatch.setattr(
        dataset_query, "_listing", lambda code: None if code == "probe_line" else True
    )
    monkeypatch.setattr(
        doctype,
        "seen_through",
        lambda table: (("case_id", "probe_case"),) if table is LINES else (),
    )
    monkeypatch.setattr(doctype, "kind_named", _KINDS.get)


def _reader(db: Session, *rights: str, gone: bool = False) -> HistoryReader:
    viewer = SimpleNamespace(person_id=TENANT, holds=lambda code: code in rights)
    return HistoryReader(db, TENANT, viewer, gone)


ALL = ("probe_case.read", "probe_line.read", "probe_customer.read")


def _lines(reader: HistoryReader) -> set[tuple[str, str]]:
    """What a list, its count and its search would be made of."""
    found = reader.db.execute(
        sa.select(AuditEvent.entity_type, AuditEvent.entity_id).where(
            history_readable(
                reader, AuditEvent.entity_type, AuditEvent.entity_id, _KINDS
            )
        )
    )
    return {(row.entity_type, row.entity_id) for row in found}


def _case(record_id: uuid.UUID) -> tuple[str, str]:
    return "probe_case", str(record_id)


def test_the_right_to_the_kind_is_not_the_right_to_the_record(db) -> None:
    reader = _reader(db, "probe_case.read")
    assert _lines(reader) == {_case(SEEN)}
    assert not may_read(reader, "probe_case", str(UNSEEN))


def test_a_record_that_is_there_and_not_seen_is_never_gone(db) -> None:
    reader = _reader(db, "probe_case.read", gone=True)
    assert _lines(reader) == {_case(SEEN), _case(GONE)}


@pytest.mark.parametrize(
    ("rights", "gone"), [(("probe_case.read",), False), ((), True)]
)
def test_a_removed_record_needs_both_rights(db, rights, gone) -> None:
    assert not may_read(_reader(db, *rights, gone=gone), "probe_case", str(GONE))


def test_a_removed_part_follows_its_parent(db) -> None:
    reader = _reader(db, "probe_case.read", "probe_line.read", gone=True)
    parts = {line for line in _lines(reader) if line[0] == "probe_line"}
    assert parts == {("probe_line", str(LINE))}


def test_a_super_administrator_is_shown_every_line(db, monkeypatch) -> None:
    hidden = {"probe_case": {str(SEEN)}}
    monkeypatch.setattr(
        history_rights, "_hidden", stand_in(history_rights._hidden, lambda *a: hidden)
    )
    ordinary = _reader(db, *ALL, gone=True)
    assert _case(SEEN) not in _lines(ordinary)
    assert str(ORPHAN) not in {line[1] for line in _lines(ordinary)}

    monkeypatch.setattr(
        history_rights, "_is_super", stand_in(history_rights._is_super, lambda *a: True)
    )
    everything = {line[1] for line in _lines(_reader(db, gone=True))}
    assert {str(SEEN), str(UNSEEN), str(ORPHAN), str(OTHERS)} <= everything


def test_a_super_administrator_is_shown_the_ids_a_line_names(db, monkeypatch) -> None:
    monkeypatch.setattr(
        history_rights, "_is_super", stand_in(history_rights._is_super, lambda *a: True)
    )
    changes = [{"field": "customer_id", "old": None, "new": str(CUSTOMER)}]
    kept, shown = history_changes(_reader(db), "probe_case", changes)
    assert kept == changes
    assert [value for _, value in shown] == [str(CUSTOMER)]


def test_a_reference_the_person_cant_read_is_only_said_changed(db) -> None:
    reader = _reader(db, "probe_case.read")
    CASES.c.customer_id.info.clear()
    changes = [{"field": "customer_id", "old": None, "new": str(CUSTOMER)}]
    kept, shown = history_changes(reader, "probe_case", changes)
    assert kept == [{"field": "customer_id", "private": True}]
    assert shown == []


def test_a_module_that_isnt_running_gives_nothing(db, monkeypatch) -> None:
    monkeypatch.setattr(history_rights, "_off", lambda schema: True)
    assert _lines(_reader(db, *ALL, gone=True)) == set()

    # a super administrator is still shown the lines, and no value in them
    monkeypatch.setattr(
        history_rights, "_is_super", stand_in(history_rights._is_super, lambda *a: True)
    )
    everything = {line[1] for line in _lines(_reader(db, gone=True))}
    assert {str(SEEN), str(UNSEEN), str(ORPHAN), str(OTHERS)} <= everything
    assert history_rights.declared_as("probe_case")[1] is True


def test_a_row_without_a_name_has_no_line_for_anybody(db, monkeypatch) -> None:
    monkeypatch.setattr(history_rights, "_UNNAMED", {})
    history_rights.history_unnamed(
        CASES,
        named=lambda tenant_id: sa.select(CASES.c.id).where(CASES.c.id == SEEN),
        also=("probe_case",),
    )
    for super_ in (False, True):
        monkeypatch.setattr(
            history_rights,
            "_is_super",
            stand_in(history_rights._is_super, lambda *a, is_=super_: is_),
        )
        reader = _reader(db, *ALL, gone=True)
        assert may_read(reader, "probe_case", str(SEEN))
        # the removed one too: nothing says any longer that it was named
        for one in (UNSEEN, GONE):
            assert not may_read(reader, "probe_case", str(one))


def test_nothing_of_a_type_nothing_declares_is_a_value(db, monkeypatch) -> None:
    monkeypatch.setattr(history_rights, "_found", lambda record_type: [])
    assert history_rights.declared_as("calendar") == ("calendar", True)


def test_the_removal_of_a_part_names_its_parents() -> None:
    row = {"case_id": SEEN}
    assert _parents(LINES, row) == {
        "parents": {"case_id": {"kind": "probe_case", "id": str(SEEN)}}
    }
    assert _parents(CASES, row) == {}


def test_a_page_of_references_is_asked_once_for_each_type(db) -> None:
    alone = _reader(db, "probe_case.read")
    pairs = [("probe_case", str(one)) for one in (SEEN, UNSEEN, GONE)]
    expected = [may_read(alone, *pair) for pair in pairs]

    together = _reader(db, "probe_case.read")
    asked: list[str] = []
    sa.event.listen(
        db.get_bind(),
        "before_cursor_execute",
        lambda c, u, text, *a: asked.append(text),
    )
    ask_together(together, pairs)
    assert [may_read(together, *pair) for pair in pairs] == expected
    assert len(asked) == 1
