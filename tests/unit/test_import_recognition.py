"""D-584: what says a row of a file is a record already there."""

from __future__ import annotations

from types import SimpleNamespace

import sqlalchemy as sa
from dotmac_imports import recognition
from dotmac_imports.kinds import ImportRecord

_SAID = SimpleNamespace(same_record=(), a_party=False)


def _table(name: str, *extra: sa.SchemaItem) -> sa.Table:
    return sa.Table(
        name,
        sa.MetaData(),
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("tenant_id", sa.Uuid),
        sa.Column("parent_id", sa.Uuid),
        sa.Column("code", sa.String),
        sa.Column("name", sa.String),
        sa.UniqueConstraint("tenant_id", "id"),
        *extra,
    )


def _record(row: int = 2, **said: str) -> ImportRecord:
    return ImportRecord(rows=(said,), row_numbers=(row,))


def test_the_one_rule_of_the_table_is_what_recognises() -> None:
    table = _table("one", sa.UniqueConstraint("tenant_id", "parent_id", "code"))
    key = recognition.key_of(_SAID, table, frozenset({"parent_id", "code"}))
    assert key == (("parent_id", "parent_id"), ("code", "code"))


def test_two_rules_or_a_column_the_file_lacks_recognise_nothing() -> None:
    two = _table(
        "two",
        sa.UniqueConstraint("tenant_id", "code"),
        sa.UniqueConstraint("tenant_id", "name"),
    )
    one = _table("lack", sa.UniqueConstraint("tenant_id", "parent_id", "code"))
    assert recognition.key_of(_SAID, two, frozenset({"code", "name"})) == ()
    assert recognition.key_of(_SAID, one, frozenset({"code"})) == ()


def test_the_definition_chooses_between_two_rules() -> None:
    said = SimpleNamespace(same_record=("code",), a_party=False)
    table = _table(
        "said",
        sa.UniqueConstraint("tenant_id", "code"),
        sa.UniqueConstraint("tenant_id", "name"),
    )
    assert recognition.key_of(said, table, frozenset({"code"})) == (("code", "code"),)


def test_a_name_alone_never_counts_for_a_person_or_company() -> None:
    said = SimpleNamespace(same_record=(), a_party=True)
    table = _table("party", sa.UniqueConstraint("tenant_id", "name"))
    assert recognition.key_of(said, table, frozenset({"name"})) == ()


def test_a_supplier_number_is_the_same_however_it_is_typed() -> None:
    by = recognition.Recognition(
        resource=None,  # type: ignore[arg-type]
        data=None,  # type: ignore[arg-type]
        key=(("supplier", "supplier"), ("supplier_number", "supplier_number")),
        look=(),
        loose=frozenset({"supplier_number"}),
        optional=True,
        changes=False,
        said="",
    )
    first = by.identity(_record(supplier="a", supplier_number="INV-001"))
    assert first == by.identity(_record(supplier="A", supplier_number="inv 001"))


def test_a_row_without_the_rule_is_told_apart_by_its_place() -> None:
    by = recognition.Recognition(
        resource=None,  # type: ignore[arg-type]
        data=None,  # type: ignore[arg-type]
        key=(("code", "code"),),
        look=("name",),
        loose=frozenset(),
        optional=True,
        changes=True,
        said="Code",
    )
    assert by.identity(_record(3, code="", name="x")) == "row:3"


def test_a_record_there_is_changed_only_when_the_row_is_named() -> None:
    by = recognition.Recognition(
        resource=None,  # type: ignore[arg-type]
        data=None,  # type: ignore[arg-type]
        key=(("code", "code"),),
        look=("name",),
        loose=frozenset(),
        optional=True,
        changes=True,
        said="Code",
    )
    named = SimpleNamespace(choices={recognition.NAMED: "3, 5"})
    assert by.named(named, _record(3, code="a"))  # type: ignore[arg-type]
    assert not by.named(named, _record(4, code="b"))  # type: ignore[arg-type]
    silent = SimpleNamespace(choices={})
    assert not by.named(silent, _record(3, code="a"))  # type: ignore[arg-type]


def _plain() -> recognition.Recognition:
    return recognition.Recognition(
        resource=None,  # type: ignore[arg-type]
        data=None,  # type: ignore[arg-type]
        key=(("code", "code"),),
        look=("name",),
        loose=frozenset(),
        optional=True,
        changes=False,
        said="Code",
    )


def test_an_empty_field_of_the_rule_offers_the_word_every_row_is_new() -> None:
    offered = {c.name for c in _plain().choices}
    assert offered == {recognition.EVERY_NEW, recognition.NAMED}


def test_equal_rows_wait_until_the_later_is_named() -> None:
    by = _plain()
    first, second = _record(2, code="", name="x"), _record(3, code="", name="X ")
    assert by.twin(first) == by.twin(second)
    silent = SimpleNamespace(choices={})
    waits = by.asks_twin(silent, second, 2)  # type: ignore[arg-type]
    assert waits is not None and "row 2" in waits.message
    named = SimpleNamespace(choices={recognition.NAMED: "3"})
    assert by.asks_twin(named, second, 2) is None  # type: ignore[arg-type]


def test_a_date_and_time_that_cannot_be_read_is_not_compared() -> None:
    held = sa.Column("at", sa.DateTime(timezone=True))
    assert recognition._equals(held, "2027-01-02T08:00:00") is None
