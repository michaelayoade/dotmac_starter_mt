"""What ``query_dataset`` refuses at declaration."""

from __future__ import annotations

import enum
from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4

import pytest
import sqlalchemy as sa
from dotmac_kernel import dataset_query
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.config import settings, validate_settings
from dotmac_kernel.dataset_query import (
    ListReading,
    QueryRefused,
    ReaderNotConfigured,
    all_records,
    allow_row_function,
    asc,
    enum_choices,
    equals,
    field,
    join,
    one_of,
    read_list,
    search,
)
from dotmac_kernel.datasets import (
    ColumnType,
    Dataset,
    DatasetPage,
    DatasetQuery,
    SourceColumn,
    SourceFilter,
    Viewer,
)
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import (
    REAL,
    Float,
    String,
    all_,
    any_,
    cast,
    func,
    literal_column,
    select,
    text,
)
from sqlalchemy.orm import aliased

from tests.dataset_query_demo import (
    ALL,
    BY_NAME,
    FIELDS,
    OWNED,
    TAX,
    Group,
    Supplier,
    dataset,
)


def test_a_declaration_gives_an_ordinary_dataset() -> None:
    assert BY_NAME.order == ("name", "id") and BY_NAME.key == "id"
    assert BY_NAME.dated and BY_NAME.sees_all is None
    assert OWNED.sees_all == ALL
    assert [item.name for item in BY_NAME.columns] == [f.column.name for f in FIELDS]
    filters = {item.name: item for item in BY_NAME.filters}
    assert filters["status"].values == ("open", "closed", "joined_before_today")
    assert filters["kind"].type == ColumnType.CHOICE
    # A search asks no field's right: it leaves out what a person may not see.
    assert filters["tax_search"].permission is None
    assert BY_NAME.filter_rights("tax_search") == ()


@pytest.mark.parametrize(
    "rights",
    [
        {"every_reader_sees_all": False},
        {"every_reader_sees_all": False, "sees_all": ALL},
        {"every_reader_sees_all": False, "own": lambda viewer: None},
        {"sees_all": ALL, "own": lambda viewer: None},
    ],
)
def test_who_sees_what_is_said_one_way(rights) -> None:
    with pytest.raises(ValueError, match="who sees what"):
        dataset(**rights)


@pytest.mark.parametrize(
    "on",
    [
        Group.tenant_id == Supplier.tenant_id,
        Group.id == Group.id,
        (Group.id == Supplier.group_id) | (Group.tenant_id == Supplier.tenant_id),
        Group.id > Supplier.group_id,
    ],
)
def test_a_join_that_could_repeat_records_is_refused(on) -> None:
    with pytest.raises(ValueError, match="unique key"):
        dataset(joins=(join(Group, on),))


def test_a_narrower_join_and_a_join_to_an_alias_are_taken() -> None:
    other = aliased(Group)
    dataset(
        joins=(
            join(Group, (Group.id == Supplier.group_id) & (Group.title != "x")),
            join(other, other.id == Supplier.group_id),
        )
    )


def test_a_field_of_a_table_that_is_not_joined_is_refused() -> None:
    with pytest.raises(ValueError, match="not joined"):
        dataset(joins=())


@pytest.mark.parametrize(
    "changes, words",
    [
        ({"key": "name"}, "unique"),
        ({"key": "group_name"}, "unique"),
        ({"key": "nothing"}, "one of the fields"),
        ({"order": (asc("tax"),)}, "kept by permission"),
        ({"order": (asc("nothing"),)}, "distinct fields"),
        ({"order": (asc("id"), asc("name"))}, "key last"),
        ({"period": Supplier.name}, "period"),
        ({"fields": (*FIELDS, field("code", Supplier.code))}, "twice"),
        ({"filters": (search("search", "joined"),)}, "not text"),
        ({"filters": (search("search", "kind"),)}, "not text"),
        ({"filters": (search("search"),)}, "names its fields"),
        ({"filters": (equals("nothing"),)}, "reads no field"),
        ({"filters": (one_of("status"),)}, "lists no values"),
    ],
)
def test_a_declaration_that_does_not_hold_is_refused(changes, words) -> None:
    with pytest.raises(ValueError, match=words):
        dataset(**changes)


@pytest.mark.parametrize("period", [Supplier.seen, Supplier.joined])
def test_a_period_reads_no_field_kept_by_permission(period) -> None:
    kept = {"seen", "joined"}
    fields = [item for item in FIELDS if item.column.name not in kept]
    fields += [
        field("seen", Supplier.seen, "Seen", ColumnType.DATETIME, permission="demo.x"),
        field(
            "joined", Supplier.joined, "Joined", ColumnType.DATE, permission="demo.x"
        ),
    ]
    with pytest.raises(ValueError, match="period would read"):
        dataset(fields=tuple(fields), filters=(), period=period)


def test_a_filter_with_listed_values_takes_no_other() -> None:
    assert BY_NAME.filter_refusal("status", "open") == ""
    assert "not one of its values" in BY_NAME.filter_refusal("status", "archived")
    with pytest.raises(ValueError, match="distinct values"):
        SourceFilter("status", values=("a", "a"), reads=())


@pytest.mark.parametrize(
    "on",
    [
        Group.id == any_(Supplier.groups),
        any_(Supplier.groups) == Group.id,
        Group.id == all_(Supplier.groups),
        (Group.id == Supplier.group_id) & (Group.id == any_(Supplier.groups)),
        (Group.id == Supplier.group_id) & text("true"),
        Group.id == literal_column("demo.supplier.group_id"),
        Group.id == func.unnest(Supplier.groups),
    ],
)
def test_a_join_on_any_all_or_written_sql_is_refused(on) -> None:
    with pytest.raises(ValueError, match="join|SQL"):
        dataset(joins=(join(Group, on),))


@pytest.mark.parametrize(
    "expression",
    [
        text("demo.supplier.tax"),
        literal_column("demo.supplier.tax"),
        func.coalesce(literal_column("demo.supplier.tax"), ""),
        func.unnest(Supplier.groups),
    ],
)
def test_a_field_of_written_sql_or_many_rows_is_refused(expression) -> None:
    with pytest.raises(ValueError, match="SQL"):
        dataset(fields=(*FIELDS, field("odd", expression)), filters=())


@pytest.mark.parametrize("condition", [text("true"), literal_column("true")])
def test_a_fixed_condition_of_written_sql_is_refused(condition) -> None:
    with pytest.raises(ValueError, match="SQL"):
        dataset(filters=(one_of("odd", yes=condition),))


@pytest.mark.parametrize("kind", [REAL(), Float(precision=24)])
def test_single_precision_cannot_be_ordered_by(kind) -> None:
    real = field("real", cast(Supplier.amount, kind), type=ColumnType.DECIMAL)
    with pytest.raises(ValueError, match="single precision"):
        dataset(fields=(*FIELDS, real), order=(asc("real"),))


def test_what_a_filter_reads_is_declared() -> None:
    filters = {item.name: item for item in BY_NAME.filters}
    assert filters["search"].reads == ("code", "name")
    assert filters["tax_search"].reads == ("name", "tax")
    assert filters["group"].reads == ("group_name",)
    assert filters["taxed"].reads == ("tax",)
    assert set(filters["status"].reads) == {"state", "joined"}


def test_a_value_is_recorded_only_if_no_field_read_is_private() -> None:
    # A public name, a private field behind it.
    named = dataset(filters=(search("name", "name", "tax"),))
    assert not named.filter_recorded("name")
    assert not BY_NAME.filter_recorded("tax_search")
    assert BY_NAME.filter_recorded("kind")
    computed = field("shout", func.upper(Supplier.tax, type_=String))
    with pytest.raises(ValueError, match="which is protected"):
        dataset(fields=(*FIELDS, computed), filters=(equals("code", "shout"),))


def test_an_app_reader_states_what_its_filter_reads() -> None:
    def made(*filters: SourceFilter) -> Dataset:
        return Dataset(
            "app.things",
            "Things",
            (SourceColumn("name"), SourceColumn("bvn", private=True)),
            "demo.read",
            BY_NAME.reader,
            filters=filters,
        )

    assert made(SourceFilter("name", reads=())).filter_recorded("name")
    assert not made(SourceFilter("name", reads=("name", "bvn"))).filter_recorded("name")
    assert not made(SourceFilter("q", recorded=True, reads=("bvn",))).filter_recorded(
        "q"
    )
    with pytest.raises(ValueError, match="reads"):
        made(SourceFilter("name", reads=("nothing",)))


def _paged() -> tuple[TenantScope, DatasetQuery]:
    return TenantScope(uuid4()), DatasetQuery(
        Viewer(uuid4(), ALL.__contains__, "staff"), ("code",), {}, "a.b", 2
    )


@pytest.mark.parametrize("secret", ["", "   ", "dev-insecure-change-me"])
def test_no_cursor_is_signed_without_a_secret(monkeypatch, secret) -> None:
    monkeypatch.setattr(settings, "session_hash_secret", secret)
    with pytest.raises(QueryRefused, match="SESSION_HASH_SECRET"):
        BY_NAME.reader.count(None, *_paged())


@pytest.mark.parametrize("secret", ["", "   ", "dev-insecure-change-me"])
def test_production_does_not_start_without_a_session_secret(secret) -> None:
    named = settings.model_copy(
        update={
            "session_hash_secret": secret,
            "jwt_secret": "j" * 40,
            "csrf_secret": "c" * 40,
            "environment": "production",
        }
    )
    assert "SESSION_HASH_SECRET must be set in production" in validate_settings(named)


@pytest.mark.parametrize(
    "expression",
    [
        func.any(Supplier.groups),
        func.some(Supplier.groups),
        func.jsonb_path_query(Supplier.name, "$[*]"),
        func.pg_catalog.lower(Supplier.name),
        func.to_json(Supplier.__table__.table_valued()),
    ],
)
def test_only_a_listed_function_stands_in_a_field(expression) -> None:
    with pytest.raises(ValueError, match="one value per row"):
        dataset(fields=(*FIELDS, field("odd", expression)), filters=())


@pytest.mark.parametrize(
    "condition",
    [Group.id == func.any(Supplier.groups), Group.id == func.some(Supplier.groups)],
)
def test_no_unlisted_function_joins_or_filters(condition) -> None:
    with pytest.raises(ValueError, match="one value per row"):
        dataset(joins=(join(Group, condition),))
    with pytest.raises(ValueError, match="one value per row"):
        dataset(filters=(one_of("odd", yes=condition),))
    with pytest.raises(ValueError, match="one value per row"):
        dataset(filters=(one_of("odd", yes=lambda day: condition),))


def test_an_app_lists_another_function_in_one_place(monkeypatch) -> None:
    monkeypatch.setattr(dataset_query, "_added", set())
    shout = field("odd", func.initcap(Supplier.name, type_=String))
    with pytest.raises(ValueError, match="'initcap'"):
        dataset(fields=(*FIELDS, shout), filters=())
    dataset_query.allow_row_function("initcap")
    dataset(fields=(*FIELDS, shout), filters=())


@pytest.mark.parametrize(
    "expression",
    [
        sa.column("tax"),
        sa.table("supplier", sa.column("tax")).c.tax,
        select(Supplier.tax).subquery().c.tax,
        select(Supplier.tax).cte().c.tax,
        Supplier.__table__.table_valued(),
        cast(Supplier.__table__.table_valued(), String),
        Supplier.code.op("|| tax ||")(""),
    ],
)
def test_what_reads_a_field_that_cannot_be_seen_is_refused(expression) -> None:
    with pytest.raises(ValueError, match="SQL"):
        dataset(fields=(*FIELDS, field("odd", expression)), filters=())


@pytest.mark.parametrize(
    "condition",
    [
        sa.column("tax") == "x",
        sa.exists(select(sa.literal(1)).select_from(sa.table("supplier"))),
        text("tax = 'x'"),
    ],
)
def test_a_condition_that_reads_an_unseen_field_is_refused(condition) -> None:
    with pytest.raises(ValueError, match="SQL"):
        dataset(filters=(one_of("odd", yes=condition),))
    with pytest.raises(ValueError, match="SQL"):
        dataset(filters=(one_of("odd", yes=lambda day: condition),))


def test_a_hand_written_filter_says_what_it_reads() -> None:
    with pytest.raises(TypeError, match="reads"):
        SourceFilter("name")


@pytest.mark.parametrize("secret", ["", "   ", "dev-insecure-change-me"])
def test_the_first_read_refuses_without_a_secret(monkeypatch, secret) -> None:
    monkeypatch.setattr(settings, "session_hash_secret", secret)
    scope, query = TenantScope(uuid4()), _paged()[1]
    with pytest.raises(QueryRefused, match="SESSION_HASH_SECRET") as found:
        BY_NAME.reader.count(None, scope, replace(query, after=None))
    assert "insecure" not in str(found.value)


@pytest.mark.parametrize(
    "name",
    [
        "any",
        "all",
        "some",
        "unnest",
        "generate_series",
        "jsonb_path_query",
        "regexp_matches",
        "sum",
        "array_agg",
        "row_number",
        "count",
        "min",
        "max",
    ],
)
def test_only_a_plain_row_function_can_be_listed(monkeypatch, name) -> None:
    monkeypatch.setattr(dataset_query, "_added", set())
    with pytest.raises(ValueError, match=f"'{name}'"):
        allow_row_function(name)
    assert not dataset_query._added


HIDDEN = {
    "upper": func.upper(Supplier.tax, type_=String),
    "cast": cast(Supplier.tax, String),
    "joined_text": Supplier.name + Supplier.tax,
    "case": sa.case((Supplier.tax == "x", "yes"), else_="no"),
    "nested": func.coalesce(func.lower(cast(Supplier.tax, String)), Supplier.name),
}


@pytest.mark.parametrize("name", HIDDEN)
def test_a_computed_field_may_not_read_a_protected_column(name) -> None:
    with pytest.raises(ValueError, match="supplier.tax, which is protected"):
        dataset(fields=(*FIELDS, field(name, HIDDEN[name])), filters=())


def test_a_column_is_protected_one_way_only() -> None:
    with pytest.raises(ValueError, match="protected in two ways"):
        dataset(fields=(*FIELDS, field("again", Supplier.tax)))


@pytest.mark.parametrize(
    ("expression", "column"),
    [
        (Supplier.contact["phone"].astext, "contact"),
        (func.upper(Supplier.contact["x"].astext, type_=String), "contact"),
        (Supplier.name + cast(Supplier.owner_id, String), "owner_id"),
    ],
)
def test_a_column_that_no_field_declares_is_refused_by_name(expression, column) -> None:
    fields = tuple(f for f in FIELDS if f.column.name not in ("contact", "email"))
    words = rf"'odd' reads demo\.\w+\.{column or ''}"
    with pytest.raises(ValueError, match=words):
        dataset(fields=(*fields, field("odd", expression)), filters=(), protections=())


@pytest.mark.parametrize(
    "on",
    [
        (Group.id == Supplier.group_id) & (Group.title == Supplier.tax),
        (Group.id == Supplier.group_id) & (Group.title > Supplier.tax),
    ],
)
def test_a_join_on_a_protected_column_is_refused(on) -> None:
    with pytest.raises(ValueError, match="join.*supplier.tax"):
        dataset(joins=(join(Group, on),))
    other = aliased(Supplier)
    with pytest.raises(ValueError, match="join.*supplier.tax"):
        dataset(
            joins=(
                join(Group, Group.id == Supplier.group_id),
                join(other, other.code == Supplier.tax),
            )
        )


def test_the_key_is_not_computed_on_when_it_is_private() -> None:
    computed = field("key_text", cast(Supplier.id, String))
    with pytest.raises(ValueError, match="supplier.id, which is protected"):
        dataset(fields=(*FIELDS, computed), filters=())


UNOFFERED = tuple(f for f in FIELDS if f.column.name not in ("contact", "email"))


@pytest.mark.parametrize("marks", [{"private": True}, {"private": False}])
def test_a_column_can_be_declared_without_being_offered(marks) -> None:
    hidden = dataset_query.protect(Supplier.contact, **marks)
    email = next(f for f in FIELDS if f.column.name == "email")
    given = {"fields": (*UNOFFERED, email), "filters": (), "protections": (hidden,)}
    if marks["private"]:
        assert "contact" not in [c.name for c in dataset(**given).columns]
    else:
        # ``email`` is private: over an open column that would protect nothing.
        with pytest.raises(ValueError, match="protect the column"):
            dataset(**given)


def test_a_protection_names_one_column() -> None:
    with pytest.raises(ValueError, match="one column"):
        dataset_query.protect(Supplier.contact["email"].astext, private=True)


def test_a_fixed_choice_over_a_private_column_is_not_recorded() -> None:
    made = dataset(
        fields=UNOFFERED,
        protections=(dataset_query.protect(Supplier.contact, private=True),),
        filters=(one_of("state", yes=Supplier.contact.is_not(None)),),
    )
    assert not made.filter_recorded("state")


PEEK = select(sa.literal(1)).where(Group.id == Supplier.group_id)


@pytest.mark.parametrize(
    "condition",
    [
        sa.exists(PEEK.prefix_with("(SELECT tax) ,")),
        sa.exists(PEEK.suffix_with("UNION SELECT 1")),
        sa.exists(PEEK.with_hint(Group, "hint")),
        sa.exists(PEEK.with_statement_hint("hint")),
        sa.extract("year from tax), extract(year", Supplier.joined) == 2026,
    ],
)
def test_text_put_into_a_query_is_refused(condition) -> None:
    with pytest.raises(ValueError, match="SQL"):
        dataset(filters=(one_of("odd", yes=condition),))


@pytest.mark.parametrize(
    "expression",
    [
        func.count(Supplier.code),
        func.min(Supplier.code),
        func.max(Supplier.code),
        func.sum(Supplier.amount),
        select(aliased(Group).title).limit(1).scalar_subquery(),
        sa.exists(PEEK),
    ],
)
def test_no_total_or_free_subquery_stands_in_a_field(expression) -> None:
    with pytest.raises(ValueError, match="SQL"):
        dataset(fields=(*FIELDS, field("odd", expression)), filters=())


def _marked(marks: dict[str, object], **changes: object) -> Dataset:
    """The demo list with ``contact`` protected and ``email`` marked the same."""
    email = field("email", Supplier.contact["email"].astext, **marks)
    given: dict[str, object] = {
        "fields": (*UNOFFERED, email),
        "filters": (),
        "protections": (dataset_query.protect(Supplier.contact, **marks),),
    }
    given.update(changes)
    return dataset(**given)


MARKS = [{"private": True}, {"private": True, "permission": TAX}]


@pytest.mark.parametrize("marks", MARKS)
def test_a_computed_field_with_the_column_s_own_marks_reads_it(marks) -> None:
    email = next(c for c in _marked(marks).columns if c.name == "email")
    assert (email.private, email.permission) == (True, marks.get("permission"))


@pytest.mark.parametrize("marks", MARKS)
def test_a_public_twin_of_a_protected_column_is_refused(marks) -> None:
    email = field("email", Supplier.contact["email"].astext, **marks)
    twin = field("twin", Supplier.contact["email"].astext)
    with pytest.raises(ValueError, match="'twin' reads demo.supplier.contact"):
        _marked(marks, fields=(*UNOFFERED, email, twin))


def test_a_fixed_condition_over_a_kept_column_needs_its_permission(monkeypatch) -> None:
    monkeypatch.setattr(settings, "session_hash_secret", "made-up-test-secret")
    marks: dict[str, object] = {"private": True, "permission": TAX}
    made = _marked(
        marks,
        filters=(one_of("mail", yes=Supplier.contact.is_not(None)),),
    )
    assert not made.filter_recorded("mail")
    assert made.filter_rights("mail") == (TAX,)
    asked = DatasetQuery(
        Viewer(uuid4(), lambda code: code != TAX, "staff"),
        ("code",),
        {"mail": "yes"},
        None,
        10,
    )
    with pytest.raises(QueryRefused, match="needs a permission"):
        made.reader.filtered_query(TenantScope(uuid4()), asked)


def test_a_join_on_a_kept_column_is_still_refused() -> None:
    on = (Group.id == Supplier.group_id) & (
        Group.title == Supplier.contact["group"].astext
    )
    with pytest.raises(ValueError, match="join.*supplier.contact"):
        _marked({"private": True, "permission": TAX}, joins=(join(Group, on),))


@pytest.mark.parametrize(
    "marks",
    [
        {"private": True},
        {"permission": TAX},
    ],
)
def test_a_marked_field_over_open_columns_is_refused(marks) -> None:
    odd = field("odd", func.upper(Supplier.name, type_=String), **marks)
    with pytest.raises(ValueError, match="protect the column"):
        dataset(fields=(*FIELDS, odd), filters=())


@pytest.mark.parametrize(
    "marks",
    [{}, {"private": True}, {"permission": TAX}, {"permission": "demo.other"}],
)
def test_a_computed_field_with_other_marks_is_refused(marks) -> None:
    odd = field("odd", func.upper(Supplier.tax, type_=String), **marks)
    with pytest.raises(ValueError, match="'odd' reads demo.supplier.tax, which is"):
        dataset(fields=(*FIELDS, odd), filters=())


def test_two_permissions_are_never_mixed() -> None:
    both = field(
        "both",
        Supplier.tax + cast(Supplier.contact, String),
        permission=TAX,
        private=True,
    )
    other = dataset_query.protect(
        Supplier.contact, private=True, permission="demo.other"
    )
    with pytest.raises(ValueError, match="supplier.contact, which is protected"):
        dataset(fields=(*UNOFFERED, both), filters=(), protections=(other,))


GROUP_HIDDEN = dataset_query.protect(Supplier.group_id, private=True)
CONTACT_OPEN = dataset_query.protect(Supplier.contact, private=True)


def _grouped(**changes: object) -> Dataset:
    given: dict[str, object] = {
        "fields": UNOFFERED,
        "filters": (),
        "protections": (GROUP_HIDDEN, CONTACT_OPEN),
    }
    given.update(changes)
    return dataset(**given)


def test_a_private_column_may_be_joined_on() -> None:
    made = _grouped(filters=(equals("group_name"),))
    assert made.filter_recorded("group_name")  # the title, not the private id


def test_what_a_join_equates_with_a_private_column_is_private_too() -> None:
    with pytest.raises(ValueError, match="demo.grp.id.*join"):
        _grouped(fields=(*UNOFFERED, field("group_key", Group.id)))
    made = _grouped(
        fields=(*UNOFFERED, field("group_key", Group.id, private=True)),
        filters=(equals("group_key"),),
    )
    assert not made.filter_recorded("group_key")
    computed = field("key_text", cast(Group.id, String))
    with pytest.raises(ValueError, match="demo.grp.id"):
        _grouped(fields=(*UNOFFERED, computed))
    fixed = _grouped(filters=(one_of("grouped", yes=Group.id.is_not(None)),))
    assert not fixed.filter_recorded("grouped")


# --- what a list page asks of a reader ---------------------------------------


class _Kinds(enum.Enum):
    CASH = "CASH"
    BANK = "BANK"


class _ListReader:
    key = "id"

    def __init__(self, refuses: tuple[str, ...] = ()) -> None:
        self.refuses, self.asked = refuses, []

    def count(self, db, scope, query) -> int:
        self.asked.append(query)
        return len({"known", "also"} & set(query.ids)) if query.ids else 2

    def page(self, db, scope, query) -> DatasetPage:
        if query.after in self.refuses:
            raise QueryRefused("not this list's cursor")
        if query.after == "unset":
            raise ReaderNotConfigured("no secret")
        return DatasetPage([{"kind": "CASH"}], "n3xt")


def _listed(reader: _ListReader) -> SimpleNamespace:
    column = SimpleNamespace(
        name="kind",
        type=ColumnType.CHOICE,
        choices=enum_choices("a.kind", _Kinds),
        permission=None,
        uses=None,
    )
    return SimpleNamespace(
        columns=(column,), reader=reader, permission="a.read", key="id"
    )


def _read(reader: _ListReader, filters=None, **asked) -> ListReading:
    viewer = Viewer(uuid4(), lambda _code: True, "staff")
    return read_list(
        _listed(reader), None, None, viewer, filters or {}, limit=25, **asked
    )


def test_enum_choices_say_each_value_with_its_message_id() -> None:
    assert enum_choices("a.kind", _Kinds) == (
        ("CASH", LocalizedText("a.kind.cash", "CASH")),
        ("BANK", LocalizedText("a.kind.bank", "BANK")),
    )


def test_a_list_leaves_out_empty_and_unknown_choices() -> None:
    reader = _ListReader()
    read = _read(reader, {"kind": "NONSUCH", "search": "", "name": "a"})
    assert read.filters == {"name": "a"}
    assert {tuple(q.filters) for q in reader.asked} == {("name",)}
    assert _read(_ListReader(), {"kind": "BANK"}).filters == {"kind": "BANK"}


def test_a_refused_page_link_starts_the_list_again() -> None:
    read = _read(_ListReader(refuses=("old",)), after="old")
    assert (read.after, read.total, read.following) == (None, 2, "n3xt")
    with pytest.raises(QueryRefused):
        _read(_ListReader(refuses=(None,)))
    with pytest.raises(ReaderNotConfigured):
        _read(_ListReader(), after="unset")


def test_page_links_keep_the_filters_and_say_no_fixed_one() -> None:
    read = _read(_ListReader(), {"kind": "BANK", "status": "active"}, after="p2")
    first, following, sizes = read.links("/x", (10, 50), fixed=("status",))
    assert first == "/x?kind=BANK&limit=25"
    assert following == "/x?kind=BANK&limit=25&after=n3xt"
    assert sizes == [(10, "/x?kind=BANK&limit=10"), (50, "/x?kind=BANK&limit=50")]
    assert _read(_ListReader()).links("/x", ())[0] is None


def test_chosen_ids_are_checked_with_the_viewers_own_reader() -> None:
    viewer = Viewer(uuid4(), lambda _code: True, "staff")
    reader = _ListReader()
    data = _listed(reader)
    assert all_records(data, None, None, viewer, ("known",))
    assert not all_records(data, None, None, viewer, ("other",))
    assert not all_records(data, None, None, viewer, ())
    assert len(reader.asked) == 2


def test_without_the_datas_right_nothing_is_read() -> None:
    nobody = Viewer(uuid4(), lambda _code: False, "staff")
    reader = _ListReader()
    with pytest.raises(QueryRefused, match="permission"):
        read_list(_listed(reader), None, None, nobody, {}, limit=25)
    for ids in (("known",), ()):
        with pytest.raises(QueryRefused, match="permission"):
            all_records(_listed(reader), None, None, nobody, ids)
    assert not reader.asked


@pytest.mark.parametrize("limit", [0, -1])
def test_a_list_of_no_rows_or_less_is_refused(limit) -> None:
    reader = _ListReader()
    viewer = Viewer(uuid4(), lambda _code: True, "staff")
    with pytest.raises(QueryRefused, match="at least one"):
        read_list(_listed(reader), None, None, viewer, {}, limit=limit)
    assert not reader.asked


def test_one_good_id_among_wrong_ones_does_not_count() -> None:
    viewer = Viewer(uuid4(), lambda _code: True, "staff")
    data = _listed(_ListReader())
    assert all_records(data, None, None, viewer, ("known", "also", "known"))
    assert not all_records(data, None, None, viewer, ("known", "other"))


def test_chosen_ids_are_checked_within_the_lists_filters() -> None:
    viewer = Viewer(uuid4(), lambda _code: True, "staff")
    reader = _ListReader()
    asked = {"kind": "BANK", "search": ""}
    assert all_records(_listed(reader), None, None, viewer, ("known",), asked)
    assert reader.asked[0].filters == {"kind": "BANK"}


@pytest.mark.parametrize(
    "condition",
    [
        Supplier.group_id.is_not(None),
        lambda today: Supplier.group_id.is_not(None),
    ],
)
def test_a_fixed_condition_on_an_undeclared_column_is_refused(condition) -> None:
    with pytest.raises(ValueError, match="supplier.group_id, which no field declares"):
        dataset(filters=(one_of("odd", yes=condition),))
