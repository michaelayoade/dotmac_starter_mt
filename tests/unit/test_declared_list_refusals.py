"""What a declaration may not say: private fields as sort, filter, search or tab,
and a relationship that is not declared all the way (no database)."""

# ruff: noqa: E501
from __future__ import annotations

import uuid

import pytest
from dotmac_kernel import list_of
from dotmac_kernel.dataset_query import (
    asc,
    counted,
    equals,
    field,
    query_dataset,
    related,
    search,
    through,
)
from dotmac_kernel.datasets import ColumnType
from dotmac_kernel.lists import FilterSpec, ListSpecError, TabSpec
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy import ForeignKey, Index
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class _Base(DeclarativeBase):
    pass


class Site(_Base):
    __tablename__ = "r_sites"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[uuid.UUID]


class Person(_Base):
    __tablename__ = "r_people"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[uuid.UUID]
    name: Mapped[str]
    phone: Mapped[str]
    home_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("r_sites.id"))
    __table_args__ = (
        Index("ix_people_name", "tenant_id", "name"),
        Index("ix_people_phone", "tenant_id", "phone"),
    )


class Visit(_Base):
    __tablename__ = "r_visits"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[uuid.UUID]
    person_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("r_people.id"))
    site_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("r_sites.id"))
    note: Mapped[str]


def _f(name, expression, **options):
    return field(name, expression, name, label_id=f"r.{name}", **options)


def _data(*filters, order=("name",), phone_private=True, counts=(), more=()):
    return query_dataset(
        code="r.people",
        label="People",
        permission="r.read",
        model=Person,
        organisation=Person.tenant_id,
        key="id",
        every_reader_sees_all=True,
        order=tuple(asc(name) for name in order),
        fields=(
            _f("id", Person.id),
            _f("name", Person.name),
            _f("phone", Person.phone, private=phone_private),
            *more,
        ),
        filters=filters,
        counts=counts,
    )


def _list(data, **more):
    asked = {"title": T("r.t", "T"), "route": "r", "columns": ("name", "phone")}
    return list_of.list_of(data, **{**asked, **more})


OPTIONS = (("a", T("r.a", "A")),)


@pytest.mark.parametrize(
    ("filters", "order", "more"),
    [
        ((), ("name",), {"sortable": ("phone",)}),
        ((), ("name",), {"sort": "phone"}),
        ((), ("phone",), {"sort": "name"}),
        ((), ("name", "phone"), {}),
        ((equals("phone"),), ("name",), {"filters": ("phone",)}),
        (
            (equals("contact", "phone"),),
            ("name",),
            {"filters": (FilterSpec("contact", T("r.c", "C")),)},
        ),
        ((search("search", "name", "phone"),), ("name",), {}),
        (
            (equals("phone"),),
            ("name",),
            {"tabs": (TabSpec("x", T("r.x", "X"), {"phone": "1"}),)},
        ),
        ((equals("phone"),), ("name",), {"tabs": ("phone",)}),
    ],
)
def test_a_private_field_is_no_key_to_ask_by(filters, order, more) -> None:
    data = _data(*filters, order=order)
    with pytest.raises(ListSpecError, match="private"):
        _list(data, **more)


def test_the_same_declarations_stand_when_the_field_is_not_private() -> None:
    data = _data(
        equals("phone"), search("search", "name", "phone"), phone_private=False
    )
    _list(data, sortable=("phone",), filters=(FilterSpec("phone", T("r.p", "P")),))


def test_a_private_key_says_nothing_and_stands() -> None:
    data = query_dataset(
        code="r.people",
        label="People",
        permission="r.read",
        model=Person,
        organisation=Person.tenant_id,
        key="id",
        every_reader_sees_all=True,
        order=(asc("name"),),
        fields=(_f("id", Person.id, private=True), _f("name", Person.name)),
    )
    _list(data, columns=("name",))


def _visits(**more):
    asked = {"organisation": Visit.tenant_id, "permission": "r.visits", **more}
    return through(Person.id, Visit.person_id, **asked)


def _step(here, there, organisation=Visit.tenant_id, permission="r.v"):
    return through(here, there, organisation=organisation, permission=permission)


@pytest.mark.parametrize(
    ("relation", "words"),
    [
        (lambda: related("x", end=Person.home_id), "one or two"),
        (
            lambda: related("x", _visits(), _visits(), _visits(), end=Visit.site_id),
            "one or two",
        ),
        (
            lambda: related("x", _step(Person.name, Visit.note), end=Visit.site_id),
            "no foreign key",
        ),
        (
            lambda: related("x", _step(Visit.id, Visit.person_id), end=Visit.site_id),
            "starts at a column",
        ),
        (
            lambda: related(
                "x",
                _step(Person.id, Visit.person_id, organisation=Site.tenant_id),
                end=Visit.site_id,
            ),
            "organisation",
        ),
        (
            lambda: related(
                "x",
                _step(Person.id, Visit.person_id, permission=""),
                end=Visit.site_id,
            ),
            "right",
        ),
        (
            lambda: related("x", _visits(where=Person.name == "a"), end=Visit.site_id),
            "step's table",
        ),
        (lambda: related("x", _visits(), end=Visit.note), "reference column"),
        (lambda: related("x", _visits(), end=Person.home_id), "reference column"),
        (
            lambda: related("name", _visits(), end=Visit.site_id),
            "a field and a relation",
        ),
        (lambda: related("own_x", _visits(), end=Visit.site_id), "reserved"),
    ],
)
def test_a_relationship_is_declared_all_the_way_or_refused(relation, words) -> None:
    with pytest.raises(ValueError, match=words):
        _data(relation())


def _seen(**more):
    return _data(related("seen", _visits(), end=Visit.site_id, **more))


def test_a_relation_filter_without_an_index_states_a_row_limit() -> None:
    data = _seen(record="r.sites")
    asked = {
        "filters": (FilterSpec("seen", T("r.s", "S")),),
        "columns": ("name",),
    }
    with pytest.raises(ListSpecError, match=r"no index .*\['seen'\]"):
        _list(data, **asked)
    _list(data, unindexed_rows=100, **asked)


def test_a_relation_filter_takes_its_choices_from_record_and_its_own_rights() -> None:
    data = _seen(record="r.sites", permission="r.sites")
    assert data.filter_rights("seen") == ("r.visits", "r.sites")
    words = FilterSpec("seen", T("r.s", "S"))
    with pytest.raises(ListSpecError, match="names no record="):
        _list(_seen(), filters=(words,), unindexed_rows=1)
    by_hand = FilterSpec("seen", T("r.s", "S"), options=OPTIONS)
    with pytest.raises(ListSpecError, match="no options"):
        _list(data, filters=(by_hand,), unindexed_rows=1)
    other = FilterSpec("seen", T("r.s", "S"), permission="r.other")
    with pytest.raises(ListSpecError, match="another right"):
        _list(data, filters=(other,), unindexed_rows=1)


def test_a_count_is_never_sorted_on() -> None:
    visits = counted(
        "visits",
        "Visits",
        via=Visit.person_id,
        organisation=Visit.tenant_id,
        permission="r.visits",
        label_id="r.v",
    )
    data = _data(counts=(visits,))
    assert [c.type for c in data.columns if c.name == "visits"] == [ColumnType.INTEGER]
    with pytest.raises(ListSpecError, match="not sorted"):
        _list(data, columns=("name", "visits"), sortable=("visits",))


@pytest.mark.parametrize(
    "wrong",
    [
        {"via": Visit.site_id},
        {"organisation": Site.tenant_id},
        {"permission": ""},
        {"where": Person.name == "a"},
    ],
)
def test_a_count_of_something_else_is_refused(wrong) -> None:
    asked = {
        "via": Visit.person_id,
        "organisation": Visit.tenant_id,
        "permission": "r.visits",
        **wrong,
    }
    with pytest.raises(ValueError):
        _data(counts=(counted("visits", "Visits", **asked),))
