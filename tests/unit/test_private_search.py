"""A private field with a right of its own is searched, filtered and sorted by
the holders of that right, and answers nobody else (no database server)."""

# ruff: noqa: E501
from __future__ import annotations

import uuid
from types import SimpleNamespace

import dotmac_ui
import jinja2
import pytest
from dotmac_kernel import list_of as list_of_module
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.config import settings
from dotmac_kernel.dataset_query import (
    OrderBy,
    QueryRefused,
    asc,
    equals,
    field,
    query_dataset,
    search,
)
from dotmac_kernel.datasets import STAFF, DatasetQuery, Viewer
from dotmac_kernel.list_of import list_of
from dotmac_kernel.lists import ListSpecError, TabSpec, read_filters
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_staff_workspace import list_view
from dotmac_staff_workspace.list_runtime import list_definition
from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

ORG, ME = uuid.UUID(int=1), uuid.UUID(int=9)
PHONE, BANK = "08031234567", "0123456789"


class _Base(DeclarativeBase):
    pass


class Customer(_Base):
    __tablename__ = "p_customers"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[uuid.UUID]
    name: Mapped[str]
    phone: Mapped[str]
    bank_account: Mapped[str]
    wifi_pass: Mapped[str]
    notes: Mapped[str]


def _f(name, **options):
    return field(name, getattr(Customer, name), name, label_id=f"p.{name}", **options)


def _data(*extra, order=("name",), filters=None, **more):
    return query_dataset(
        code="p.customers",
        label="Customers",
        permission="p.read",
        model=Customer,
        organisation=Customer.tenant_id,
        key="id",
        every_reader_sees_all=True,
        order=tuple(asc(n) for n in order),
        fields=(
            _f("id"),
            _f("name"),
            _f("phone", private=True, permission="p.contact"),
            _f("bank_account", private=True, permission="p.bank", whole=True),
            *extra,
        ),
        filters=(search("search", "name", "phone", "bank_account"), equals("phone"))
        if filters is None
        else filters,
        **more,
    )


@pytest.fixture(autouse=True)
def secret(monkeypatch):
    monkeypatch.setattr(settings, "session_hash_secret", "a-secret-of-this-file")


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    _Base.metadata.create_all(engine)
    with Session(engine) as session:
        for n, (name, phone, bank) in enumerate(
            (("Ada", PHONE, BANK), ("Ben", "09099999999", "9999999999"))
        ):
            session.add(
                Customer(
                    id=uuid.UUID(int=100 + n),
                    tenant_id=ORG,
                    name=name,
                    phone=phone,
                    bank_account=bank,
                    wifi_pass="x",
                    notes="y",
                )
            )
        session.commit()
        yield session


def _query(*holds, filters=None, after=None, limit=10):
    rights = {"p.read", *holds}
    return DatasetQuery(
        Viewer(ME, rights.__contains__, STAFF),
        ("name",),
        filters or {},
        after,
        limit,
    )


def _found(db, words, *holds) -> list[str]:
    query = _query(*holds, filters={"search": words})
    rows = _data().reader.page(db, TenantScope(ORG), query).rows
    return [row["name"] for row in rows]


@pytest.mark.parametrize("words", [PHONE, PHONE[3:8], BANK, "08000000000"])
def test_without_the_right_a_private_value_answers_as_one_that_does_not_exist(
    db, words
) -> None:
    data, scope = _data(), TenantScope(ORG)
    asked = _query(filters={"search": words})
    assert data.reader.count(db, scope, asked) == 0
    assert data.reader.tab_counts(
        db, scope, _query(filters={"search": words}), [{}]
    ) == [0]
    page = data.reader.page(db, scope, asked)
    assert (list(page.rows), page.next) == ([], None)


def test_without_the_right_the_search_still_reads_the_open_fields(db) -> None:
    assert _found(db, "Ada") == ["Ada"]
    with pytest.raises(QueryRefused, match="permission"):
        _data().reader.count(db, TenantScope(ORG), _query(filters={"phone": PHONE}))
    with pytest.raises(QueryRefused, match="permission"):
        _data().reader.screen(
            db, TenantScope(ORG), _query(), order=(OrderBy("phone"),), offset=0
        )


def test_a_holder_searches_a_part_from_four_characters(db) -> None:
    assert _found(db, PHONE[3:7], "p.contact") == ["Ada"]
    assert _found(db, PHONE[3:6], "p.contact") == []
    assert _found(db, "Ada", "p.contact") == ["Ada"]


def test_a_field_said_to_be_whole_is_matched_in_full_only(db) -> None:
    assert _found(db, BANK, "p.bank") == ["Ada"]
    assert _found(db, f" {BANK} ", "p.bank") == ["Ada"]
    assert _found(db, BANK[:-1], "p.bank") == []


def test_a_page_mark_gives_nothing_once_the_right_is_gone(db) -> None:
    data, scope = _data(), TenantScope(ORG)
    words = {"search": "0803"}
    asked = _query("p.contact", filters=words, limit=1)
    db.add(
        Customer(
            id=uuid.UUID(int=200),
            tenant_id=ORG,
            name="Cyn",
            phone="08039999999",
            bank_account="1",
            wifi_pass="x",
            notes="y",
        )
    )
    db.flush()
    mark = data.reader.page(db, scope, asked).next
    assert mark
    with pytest.raises(QueryRefused):
        data.reader.page(db, scope, _query(filters=words, after=mark, limit=1))


@pytest.mark.parametrize(
    "secret_field",
    [
        lambda: field("wifi_pass", Customer.wifi_pass, private=False),
        lambda: field("harmless_words", Customer.wifi_pass),
        lambda: field("api_key", Customer.notes, private=False),
    ],
    ids=["column", "relabelled", "name"],
)
def test_a_secret_is_read_on_no_road(secret_field) -> None:
    with pytest.raises(ValueError, match="secret"):
        _data(secret_field())


def _list(data, **more):
    asked = {
        "title": T("p.t", "T"),
        "route": "p",
        "columns": ("name", "phone", "bank_account"),
    }
    return list_of(data, unindexed_rows=100, **{**asked, **more})


def test_a_list_takes_a_private_field_that_has_a_right_of_its_own() -> None:
    declared = _list(_data(), sortable=("phone",), filters=("phone",))
    assert [f.key for f in declared.spec.filters] == ["phone"]


@pytest.mark.parametrize(
    ("data", "more"),
    [
        ({"order": ("phone",)}, {}),
        ({}, {"sort": "phone"}),
        ({}, {"sortable": ("bank_account",)}),
        (
            {},
            {
                "filters": ("phone",),
                "tabs": (TabSpec("x", T("p.x", "X"), {"phone": "1"}),),
            },
        ),
    ],
    ids=["fixed-order", "default-sort", "whole-sorted", "tab"],
)
def test_a_private_field_is_never_the_order_everyone_gets_nor_a_tab(data, more) -> None:
    # the data itself refuses the fixed order; the list the others
    with pytest.raises(ValueError, match="private|kept by permission"):
        _list(_data(**data), **more)


@pytest.mark.parametrize("right", [None, "p.read"])
def test_a_private_field_without_a_right_of_its_own_is_refused(right) -> None:
    data = query_dataset(
        code="p.customers",
        label="C",
        permission="p.read",
        model=Customer,
        organisation=Customer.tenant_id,
        key="id",
        every_reader_sees_all=True,
        order=(asc("name"),),
        fields=(_f("id"), _f("name"), _f("phone", private=True, permission=right)),
        filters=(search("search", "name", "phone"),),
    )
    with pytest.raises(ListSpecError, match="private"):
        _list(data, columns=("name", "phone"))


def test_the_file_and_bulk_road_answers_the_same_without_the_right(db) -> None:
    """A list's file and bulk choice are read with ``screen``."""
    for words in (PHONE, "08000000000"):
        page = _data().reader.screen(
            db,
            TenantScope(ORG),
            _query(filters={"search": words}),
            order=(OrderBy("name"),),
            offset=0,
        )
        assert list(page) == []


def test_an_address_from_a_person_with_the_right_is_dropped_without_it() -> None:
    declared = _list(_data(), sortable=("phone",), filters=("phone",))
    (flt,) = declared.spec.filters
    assert flt.permission == "p.contact"
    ctx = SimpleNamespace(can={"p.read"}.__contains__)
    values, problems = read_filters(ctx, declared.spec, {"phone": PHONE}, strict=False)
    assert values == {} and problems


def _kept(**more):
    """``notes`` is kept by a right and not private."""
    return _data(
        _f("notes", permission="p.notes"),
        filters=(search("search", "name", "notes"), equals("notes")),
        **more,
    )


def test_an_ordinary_kept_field_is_left_out_of_a_search(db) -> None:
    data, scope = _kept(), TenantScope(ORG)

    def found(words, *holds) -> int:
        return data.reader.count(db, scope, _query(*holds, filters={"search": words}))

    assert found("y") == 0 and found("nothing-holds-this") == 0
    assert found("y", "p.notes") == 2
    assert found("Ada") == 1  # the open field still answers
    assert data.filter_rights("search") == ()


def test_a_filter_or_sort_on_a_kept_field_stays_refused(db) -> None:
    data, scope = _kept(), TenantScope(ORG)
    with pytest.raises(QueryRefused, match="permission"):
        data.reader.count(db, scope, _query(filters={"notes": "y"}))
    with pytest.raises(QueryRefused, match="permission"):
        data.reader.screen(db, scope, _query(), order=(OrderBy("notes"),), offset=0)


@pytest.mark.parametrize(
    ("holds", "drawn"), [((), False), (("p.notes",), True)], ids=["without", "with"]
)
def test_a_list_has_a_search_box_only_when_a_field_is_left(holds, drawn) -> None:
    data = _data(
        _f("notes", permission="p.notes"), filters=(search("search", "notes"),)
    )
    declared = _list(data)
    can = {"p.read", *holds}.__contains__
    ctx = SimpleNamespace(
        can=can, actor_id=str(ME), tenant_id=ORG, db=None, audience=STAFF
    )
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(list_of_module, "dataset_for", lambda ctx, code: data)
        assert declared.spec.reader.searchable(ctx) is drawn
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(list_of_module, "dataset_for", lambda ctx, code: data)
        definition = list_definition(
            declared.spec, declared.catalogue, lambda text: text.default, can_see=can
        )
        form = list_view.filter_definition(
            declared.spec,
            ctx,
            definition,
            lambda text: text.default,
            search_label="s",
            apply_label="a",
            clear_label="c",
        )
        view = list_view.without_search_box(
            declared.spec,
            ctx,
            form.bind(
                base_url="/p", query=definition.build_query(search="y", filters={})
            ),
        )
        assert any(f.kind == "search" for f in view.fields) is drawn
    env = jinja2.Environment(
        loader=jinja2.FileSystemLoader(str(dotmac_ui.template_dir())), autoescape=True
    )
    html = env.from_string(
        '{% from "dotmac_ui/components/list_toolbar.html" import list_toolbar %}'
        "{{ list_toolbar(view) }}"
    ).render(view=view)
    assert ('type="search"' in html) is drawn
    assert ("data-filter-apply" in html) is drawn
