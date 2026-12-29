"""A record kind declared in its class: table, keys, rights and refusals."""

from __future__ import annotations

import enum
from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_kernel import doctype
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    KindError,
    Record,
    check_kinds,
    choice,
    kind,
    kind_of,
    kind_permissions,
    link,
    moved_by_facts,
    none,
    running,
    text,
)
from dotmac_kernel.places import Place
from sqlalchemy.orm import Mapped


@pytest.fixture(autouse=True)
def _forget_probes() -> Iterator[None]:
    before = {cls for _, cls in doctype._KINDS.values()}
    yield
    for cls in [c for _, c in doctype._KINDS.values() if c not in before]:
        doctype.forget(cls)


def _kind(code: str, **changed: object):
    said: dict = {
        "read": f"{code}.read",
        "change": f"{code}.change",
        "lifecycle": none("active or not"),
        "sees": EVERYONE_WITH_THE_RIGHT,
    }
    said.update(changed)
    return kind(code, code.title(), **said)


def test_place_gets_its_table_keys_and_index_from_the_class() -> None:
    table = Place.__table__
    assert {"id", "tenant_id", "created_at", "updated_at"} <= set(table.columns.keys())
    uniques = {
        tuple(c.name for c in u.columns)
        for u in table.constraints
        if type(u).__name__ == "UniqueConstraint"
    }
    assert ("tenant_id", "id") in uniques
    links = {
        tuple(c.name for c in f.columns): f.ondelete
        for f in table.foreign_key_constraints
    }
    assert links[("tenant_id", "parent")] == "RESTRICT"
    assert links[("tenant_id", "replaced_by")] == "RESTRICT"
    assert ("tenant_id", "parent") in {
        tuple(c.name for c in i.columns) for i in table.indexes
    }


def test_the_kind_gives_the_rights() -> None:
    codes = {p.code for p in kind_permissions()}
    assert {"place.read", "place.change"} <= codes


def test_two_kinds_of_one_name_stop_the_app() -> None:
    with pytest.raises(KindError, match="place"):

        class Other(Record):
            __tablename__ = "probe_other_places"
            __kind__ = _kind("place")


def test_a_former_name_cannot_be_taken_again() -> None:
    with pytest.raises(KindError, match="town"):

        class Town(Record):
            __tablename__ = "probe_towns"
            __kind__ = _kind("probe_town", former=("town",))

        class Again(Record):
            __tablename__ = "probe_towns_again"
            __kind__ = _kind("town")


def test_a_fields_former_name_is_not_used_again_in_the_kind() -> None:
    with pytest.raises(KindError, match="title"):

        class Named(Record):
            __tablename__ = "probe_named"
            __kind__ = _kind("probe_named")
            name: Mapped[str] = text("Name", 40, former=("title",))
            title: Mapped[str | None] = text("Title", 40)


def test_one_table_has_one_owner() -> None:
    with pytest.raises(KindError, match="places"):

        class Twice(Record):
            __tablename__ = "places"
            __kind__ = _kind("probe_twice")


def test_a_link_that_names_nothing_stops_the_start() -> None:
    class Loose(Record):
        __tablename__ = "probe_loose"
        __kind__ = _kind("probe_loose")
        owner: Mapped[UUID | None] = link("no_such_kind", "Owner")

    with pytest.raises(KindError, match="no_such_kind"):
        check_kinds()
    doctype.forget(Loose)
    check_kinds()


class _Slip(enum.StrEnum):
    OPEN = "open"
    DONE = "done"


def _moved(*states: str):
    return moved_by_facts(
        "status",
        "follows the facts",
        start="open",
        moves={"open": ("done",)},
        movers={"done": ("zz.facts:done",)},
        running=states,
    )


@pytest.mark.parametrize(
    ("name", "lifecycle"),
    [
        ("steps_none", running("status", "opne")),
        ("facts", _moved("opne")),
    ],
)
def test_a_mistyped_running_status_is_refused(name: str, lifecycle: object) -> None:
    with pytest.raises(KindError, match="opne"):

        class Slip(Record):
            __tablename__ = f"probe_slips_{name}"
            __kind__ = _kind(f"probe_slip_{name}", lifecycle=lifecycle)
            status: Mapped[str] = choice("Status", _Slip)


def test_a_running_status_the_column_names_is_taken() -> None:
    class Slip(Record):
        __tablename__ = "probe_slips_right"
        __kind__ = _kind("probe_slip_right", lifecycle=running("status", "open"))
        status: Mapped[str] = choice("Status", _Slip)


def test_a_kind_says_why_it_has_no_lifecycle() -> None:
    with pytest.raises(KindError):
        none("")


def test_kind_of_a_table() -> None:
    assert kind_of(Place.__table__).code == "place"
