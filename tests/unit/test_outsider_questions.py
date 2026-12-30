"""D-1797: anyone but staff reads what is given to them without naming a road.

The questions are built, never sent."""

from __future__ import annotations

import base64
import json
from collections.abc import Iterator
from dataclasses import replace
from typing import Any
from uuid import uuid4

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.config import settings
from dotmac_kernel.contributions import ContributionRegistry, install_contributions
from dotmac_kernel.dataset_query import (
    DatasetQuery,
    QueryRefused,
    asc,
    field,
    query_dataset,
)
from dotmac_kernel.datasets import ShownTo, Use, Viewer, install_accounts
from dotmac_kernel.web_surfaces import CUSTOMER, STAFF
from sqlalchemy import Column, MetaData, String, Table, Uuid, select, true
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import DeclarativeBase


class _Base(DeclarativeBase):
    metadata = MetaData()


class Case(_Base):
    __table__ = Table(
        "asked_cases",
        _Base.metadata,
        Column("id", Uuid, primary_key=True),
        Column("tenant_id", Uuid),
        Column("account_id", Uuid),
        Column("holder_id", Uuid),
        Column("subject", String),
        Column("opened", String),
        Column("memo", String),
        Column("area", String),
    )


ACCOUNTS = Table("asked_accounts", _Base.metadata, Column("id", Uuid))
_SHOWN = Use.LIST | Use.SORT


@pytest.fixture(autouse=True)
def _installed(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(settings, "session_hash_secret", "unit-test-" * 4)
    install_contributions(ContributionRegistry([]))
    install_accounts({CUSTOMER: lambda person: select(ACCOUNTS.c.id)})
    yield
    install_accounts({})


def _cases(*title: str) -> Any:
    table = Case.__table__
    return query_dataset(
        code="demo.cases",
        label="Cases",
        permission="demo.case.read",
        model=Case,
        organisation=table.c.tenant_id,
        key="id",
        every_reader_sees_all=True,
        fields=(
            field("id", table.c.id, "Id"),
            field("subject", table.c.subject, "Subject", uses=_SHOWN, to={CUSTOMER}),
            field("opened", table.c.opened, "Opened", uses=_SHOWN),
            field("memo", table.c.memo, "Memo", uses=Use.PAGE, to={CUSTOMER}),
            field("area", table.c.area, "Area", uses=_SHOWN),
        ),
        order=(asc("opened"),),
        title=title or None,
        shown_to=(ShownTo(CUSTOMER, "portal.case.read", table.c.account_id),),
    )


def _query(audience: str, *columns: str, road: Use | None = None) -> DatasetQuery:
    viewer = Viewer(uuid4(), lambda code: True, audience)
    return DatasetQuery(viewer, ("id", *columns), {}, None, 1, road=road)


def _built(query: DatasetQuery) -> str:
    reader = _cases().reader
    return str(reader._ordered(TenantScope(uuid4()), query, reader.order))


def test_the_portals_question_is_built() -> None:
    said = _built(_query(CUSTOMER, "subject"))
    asked, _, ordered = said.partition("ORDER BY")
    assert "account_id IN" in asked and "opened" in ordered
    assert "opened" not in asked


@pytest.mark.parametrize("road", [None, Use.LIST])
def test_a_field_not_given_stays_refused(road: Use | None) -> None:
    with pytest.raises(QueryRefused, match="opened"):
        _built(_query(CUSTOMER, "opened", road=road))


def test_a_road_that_is_named_still_holds_anyone() -> None:
    _built(_query(CUSTOMER, "memo"))
    with pytest.raises(QueryRefused, match="not marked"):
        _built(_query(CUSTOMER, "memo", road=Use.LIST))


def test_staff_name_their_road() -> None:
    with pytest.raises(QueryRefused, match="not marked"):
        _built(_query(STAFF, "subject"))


class _Page:
    """A session that answers two rows, so that a cursor is made."""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows

    def execute(self, statement: Any) -> Any:
        statement.compile(dialect=postgresql.dialect())
        return self

    def mappings(self) -> Any:
        return self

    def all(self) -> list[dict[str, Any]]:
        return self.rows

    def get_bind(self) -> Any:
        return type("Bind", (), {"dialect": postgresql.dialect()})()


@pytest.mark.parametrize("road", [None, Use.LIST])
def test_a_cursor_holds_no_value_of_a_field_not_given(road: Use | None) -> None:
    rows = [
        {
            "id": uuid4(),
            "subject": word,
            "_order_0": "secret-day",
            "_order_1": uuid4(),
        }
        for word in ("one", "two")
    ]
    page = _cases().reader.page(
        _Page(rows), TenantScope(uuid4()), _query(CUSTOMER, "subject", road=road)
    )
    assert page.next
    body = page.next.partition(".")[0]
    said = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    assert "secret-day" not in json.dumps(said)
    assert said["p"][0][0] == "k"


def test_no_other_order_by_a_field_not_given() -> None:
    reader = _cases().reader
    scope = TenantScope(uuid4())
    asked = _query(CUSTOMER, "subject")
    reader.screen(_Page([]), scope, asked, order=(asc("opened"),), offset=0)
    with pytest.raises(QueryRefused, match="area"):
        reader.screen(_Page([]), scope, asked, order=(asc("area"),), offset=0)


def test_an_outsiders_record_is_named_by_what_they_are_given() -> None:
    """D-1848: a title may hold a field that stays with staff."""
    reader = _cases("subject", "area").reader
    assert reader.named_for(_query(CUSTOMER).viewer) == ("subject",)
    assert reader.named_for(_query(STAFF).viewer) == ("subject", "area")


def test_their_search_by_name_looks_in_those_words_only() -> None:
    reader = _cases("subject", "area").reader
    asked = replace(_query(CUSTOMER, "subject"), titled="words")
    found = str(reader.filtered_query(TenantScope(uuid4()), asked))
    assert "subject" in found and "area" not in found


def test_with_no_word_given_there_is_no_search_by_name() -> None:
    asked = replace(_query(CUSTOMER, "subject"), titled="words")
    with pytest.raises(QueryRefused, match="area"):
        _cases("area").reader.filtered_query(TenantScope(uuid4()), asked)


def _under_a_parent(holder: str) -> Any:
    """The demo data seen through a parent, theirs by the column ``holder``."""
    table = Case.__table__
    reader = _cases().reader
    reader.shown_to = (ShownTo(CUSTOMER, "portal.case.read", table.c[holder]),)
    # a parent nobody establishes: asked, it leaves no row
    reader.seen = (("account_id", "demo.accounts"),)
    return reader


def _statement(reader: Any, asked: DatasetQuery) -> str:
    return str(reader.filtered_query(TenantScope(uuid4()), asked))


def test_a_holder_who_is_not_the_parent_decides_alone() -> None:
    """D-1891: the request open for a person on a visit is theirs by holding it."""
    said = _statement(_under_a_parent("holder_id"), _query(CUSTOMER, "subject"))
    assert "holder_id IN" in said and "false" not in said


def test_where_the_holder_is_the_parent_the_parent_is_still_asked() -> None:
    said = _statement(_under_a_parent("account_id"), _query(CUSTOMER, "subject"))
    assert "false" in said


def test_under_a_record_the_parent_is_still_asked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reader = _under_a_parent("holder_id")
    monkeypatch.setattr(reader, "_under", lambda query: true())
    asked = replace(_query(CUSTOMER, "subject"), under=uuid4())
    assert "false" in _statement(reader, asked)


def test_staff_are_asked_the_parent() -> None:
    said = _statement(_under_a_parent("holder_id"), _query(STAFF))
    assert "false" in said
