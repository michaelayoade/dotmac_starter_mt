"""Another audience sees only what names it, and only its own records."""

from __future__ import annotations

from uuid import UUID, uuid4

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import ContributionRegistry, install_contributions
from dotmac_kernel.dataset_query import (
    QueryRefused,
    asc,
    asked_by,
    field,
    query_dataset,
)
from dotmac_kernel.datasets import (
    STAFF,
    DatasetQuery,
    ShownTo,
    Viewer,
    install_accounts,
)
from dotmac_kernel.lists import ListSpecError
from dotmac_kernel.record_kind import action
from dotmac_kernel.signed_in import SignedInPerson
from dotmac_kernel.web_surfaces import CUSTOMER, LocalizedText
from sqlalchemy import Column, MetaData, String, Table, Uuid, select
from sqlalchemy.orm import DeclarativeBase


class _Base(DeclarativeBase):
    metadata = MetaData()


class Bill(_Base):
    __table__ = Table(
        "shown_bills",
        _Base.metadata,
        Column("id", Uuid, primary_key=True),
        Column("tenant_id", Uuid),
        Column("account_id", Uuid),
        Column("number", String),
        Column("memo", String),
    )


ACCOUNTS = Table("shown_accounts", _Base.metadata, Column("id", Uuid))


def _bills(**more):
    return query_dataset(
        code="demo.bills",
        label="Bills",
        permission="demo.bill.read",
        model=Bill,
        organisation=Bill.__table__.c.tenant_id,
        key="id",
        every_reader_sees_all=True,
        fields=(
            field("id", Bill.__table__.c.id, "Id"),
            field("number", Bill.__table__.c.number, "Number", to={CUSTOMER}),
            field("memo", Bill.__table__.c.memo, "Memo"),
        ),
        order=(asc("number"),),
        **more,
    )


def _ask(data, audience, columns):
    query = DatasetQuery(
        Viewer(uuid4(), lambda code: True, audience), columns, {}, None, 10
    )
    return data.reader.filtered_query(TenantScope(uuid4()), query)


def test_only_what_names_the_audience_and_only_its_own_records() -> None:
    install_contributions(ContributionRegistry([]))
    shown = _bills(
        shown_to=(ShownTo(CUSTOMER, "portal.bill.read", Bill.__table__.c.account_id),)
    )
    install_accounts({})
    with pytest.raises(QueryRefused, match="whose records"):
        _ask(shown, CUSTOMER, ("id", "number"))
    install_accounts({CUSTOMER: lambda person: select(ACCOUNTS.c.id)})
    assert "account_id IN" in str(_ask(shown, CUSTOMER, ("id", "number")))
    with pytest.raises(QueryRefused, match="memo"):
        _ask(shown, CUSTOMER, ("id", "memo"))
    assert "account_id" not in str(_ask(shown, STAFF, ("id", "memo")))
    install_accounts({})


def test_data_that_names_nobody_refuses_another_audience() -> None:
    with pytest.raises(QueryRefused):
        _ask(_bills_without_names(), CUSTOMER, ("id",))


def _bills_without_names():
    return query_dataset(
        code="demo.private",
        label="Bills",
        permission="demo.bill.read",
        model=Bill,
        organisation=Bill.__table__.c.tenant_id,
        key="id",
        every_reader_sees_all=True,
        fields=(field("id", Bill.__table__.c.id, "Id"),),
        order=(asc("id"),),
    )


def test_everything_is_staffs() -> None:
    with pytest.raises(TypeError):
        SignedInPerson(
            id=uuid4(),
            tenant_id=UUID(int=1),
            display_name="x",
            email=None,
            audience=CUSTOMER,
            permissions=frozenset(),
            all_permissions=True,
        )


def test_a_staff_page_never_lands_where_customers_sign_in() -> None:
    from dotmac_kernel.web_surfaces import (
        TemplateRef,
        WebFacetMount,
        WebSurfaceContribution,
        WebSurfaceError,
        _check_audience,
    )
    from fastapi import APIRouter

    portal = WebFacetMount(
        code="portal",
        url_prefix="/portal",
        shell=TemplateRef("x", "shell.html"),
        accepted_audiences=(CUSTOMER,),
    )
    staff = WebSurfaceContribution(
        code="staff",
        facet="portal",
        routers=(APIRouter(),),
        supported_ui_contract_versions=frozenset({1}),
    )
    with pytest.raises(WebSurfaceError):
        _check_audience("demo", staff, portal)


def test_an_action_not_given_to_an_audience_is_not_there() -> None:
    from dotmac_kernel.doctype import Kind, Shown
    from dotmac_kernel.record_actions import _declared_for

    kind = Kind(
        "seen_kind",
        "Seen",
        "demo.seen.read",
        "demo.seen.change",
        None,  # type: ignore[arg-type]
        "everyone",
        shown=(Shown(CUSTOMER, ("name",), "holder", ("accept",)),),
    )
    assert _declared_for(kind, CUSTOMER) == ("accept",)
    assert _declared_for(kind, "reseller") == ()
    assert kind.audience_right(CUSTOMER, "accept") == "demo.seen.customer.accept"


def test_mine_narrows_to_what_the_module_says_is_the_askers() -> None:
    install_contributions(ContributionRegistry([]))
    data = _bills(
        filters=(
            asked_by("mine", lambda who: Bill.__table__.c.account_id == who.person_id),
        )
    )

    def asked(value: str):
        viewer = Viewer(uuid4(), lambda code: True, STAFF)
        query = DatasetQuery(viewer, ("id",), {"mine": value}, None, 10)
        return data.reader.filtered_query(TenantScope(uuid4()), query)

    assert "account_id =" in str(asked("yes"))
    assert "account_id =" not in str(_ask(data, STAFF, ("id",)))
    with pytest.raises(QueryRefused):
        asked("no")


def test_a_list_action_has_no_record() -> None:
    declared = action(
        "suggest",
        LocalizedText("demo.suggest", "Add the usual"),
        "demo.bill.change",
        lambda ctx, values: uuid4(),
        on="list",
    )
    assert declared.spec["on"] == "list"
    with pytest.raises(ListSpecError):
        action(
            "suggest",
            LocalizedText("demo.suggest", "Add the usual"),
            "demo.bill.change",
            lambda ctx, values: uuid4(),
            on="list",
            bulk=True,
        )


def test_mine_that_looks_things_up_needs_the_askers_session() -> None:
    """Without one the question is refused, never answered with every row."""
    from uuid import uuid4

    from dotmac_kernel.dataset_query import QueryRefused, _asked_reading, asked_by
    from dotmac_kernel.datasets import Viewer

    item = asked_by("mine", lambda who: who.db, reads=True)
    with pytest.raises(QueryRefused):
        _asked_reading(item, Viewer(uuid4(), lambda _: True, "staff"))
