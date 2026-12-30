"""``query_dataset`` on PostgreSQL, read as the application's login, two
organisations in the same tables."""

from __future__ import annotations

import base64
import csv
import io
import json
import secrets
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from dotmac_kernel import (
    audit_actions,
    dataset_export,
    dataset_query,
    list_export,
    setting_domains,
    source_applications,
)
from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.config import settings
from dotmac_kernel.dataset_export import export_dataset
from dotmac_kernel.dataset_query import (
    QueryRefused,
    all_records,
    asc,
    desc,
    equals,
    one_of,
    query_dataset,
    read_list,
    search,
)
from dotmac_kernel.datasets import Dataset, DatasetQuery, SourceColumn, Viewer
from dotmac_kernel.list_export import ExportRefused
from dotmac_kernel.lists import ListContext
from dotmac_kernel.session_runtime import DatabaseRuntime
from dotmac_kernel.tabular import Sheet
from dotmac_settings_admin.manifest import module as settings_admin
from sqlalchemy import (
    create_engine,
    event,
    literal_column,
    select,
    text,
)
from sqlalchemy.orm import Session

from tests.dataset_query_demo import (
    ALL,
    BY_NAME,
    BY_NAME_BACKWARDS,
    OWNED,
    READ,
    TAKE,
    TAX,
    Base,
    Group,
    Kind,
    Supplier,
    dataset,
    declaration,
)
from tests.test_durable_timers_isolation import _make_tenant
from tests.test_reporting_export_task_pg import urls
from tests.unit import test_lists_contract as lists_base
from tests.unit.test_export_road import CATALOGUE

__all__ = ["urls"]

ME = uuid.uuid4()
LAGOS = timezone(timedelta(hours=1))
BY_NAME_FILTERS = declaration()["filters"]
# Ties and empty names, so that page borders fall inside both.
NAMES = ["b", None, "a", "b", None, "c", "b", None, "a"]


@dataclass
class World:
    runtime: DatabaseRuntime
    admin_url: str
    tenant: uuid.UUID
    other: uuid.UUID
    ids: list[uuid.UUID]
    rows: list[Supplier]


def _supplier(tenant: uuid.UUID, code: str, name: str | None, **more) -> Supplier:
    given = {"state": "open", "kind": Kind.VENDOR}
    given.update(more)
    return Supplier(id=uuid.uuid4(), tenant_id=tenant, code=code, name=name, **given)


def _add(admin_url: str, *rows: object) -> None:
    engine = create_engine(admin_url)
    with Session(engine, expire_on_commit=False) as db:
        db.add_all(rows)
        db.commit()
    engine.dispose()


@pytest.fixture
def world(urls, monkeypatch) -> Iterator[World]:
    admin_url, app_url = urls
    # Cursors are signed; a default or empty secret is refused.
    monkeypatch.setattr(settings, "session_hash_secret", secrets.token_urlsafe(48))
    monkeypatch.setattr(source_applications, "_host_application", "test_host")
    monkeypatch.setattr(
        setting_domains,
        "_active_registry",
        setting_domains.SettingDomainRegistry.from_manifests([settings_admin]),
    )
    monkeypatch.setattr(
        audit_actions,
        "_active_registry",
        audit_actions.AuditActionRegistry.from_manifests([settings_admin]),
    )
    admin = create_engine(admin_url)
    with admin.begin() as connection:
        connection.execute(text("CREATE SCHEMA demo"))
        connection.execute(text("GRANT USAGE ON SCHEMA demo TO app_user"))
        Base.metadata.create_all(connection)
        for table in ("demo.grp", "demo.supplier"):
            connection.execute(text(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY"))
            connection.execute(
                text(
                    f"CREATE POLICY own_tenant ON {table} "
                    "USING (tenant_id = public.app_current_tenant_id())"
                )
            )
            connection.execute(text(f"GRANT SELECT ON {table} TO app_user"))
    admin.dispose()
    tenant, other = _make_tenant(admin_url), _make_tenant(admin_url)
    group = Group(id=uuid.uuid4(), tenant_id=tenant, title="Made Group")
    theirs = Group(id=uuid.uuid4(), tenant_id=other, title="Their Group")
    _add(admin_url, group, theirs)
    rows = [
        _supplier(tenant, f"S-{number}", name, group_id=group.id)
        for number, name in enumerate(NAMES)
    ]
    # No group, and a group row security hides: both stay listed.
    rows[0].group_id = None
    rows[1].group_id = theirs.id
    rows[0].owner_id = ME
    rows[0].tax = "TIN-1"
    rows[0].contact = {"email": "made@example.test"}
    rows[2].state = "archived"
    rows[3].kind = Kind.AGENT
    # Half past midnight in Lagos is still the day before in UTC.
    rows[4].seen = datetime(2026, 2, 1, 0, 30, tzinfo=LAGOS)
    rows[5].seen = datetime(2026, 1, 1, 0, 30, tzinfo=LAGOS)
    rows[6].joined = date(2000, 1, 1)
    rows[7].joined = date(2999, 1, 1)
    rows[8].joined = date(2000, 1, 1)
    rows[8].state = "closed"
    # A tie, and two moments a microsecond apart.
    early = datetime(2020, 3, 1, 12, 0, 0, 123456, tzinfo=LAGOS)
    rows[6].seen = rows[7].seen = early
    rows[8].seen = early + timedelta(microseconds=1)
    for number, amount in enumerate(("2.5", None, "10", "2.500001", "2.5", "-1")):
        rows[number].amount = None if amount is None else Decimal(amount)
    for number, active in enumerate((True, False, None, True, False, True)):
        rows[number].active = active
    _add(admin_url, *rows, _supplier(other, "O-1", "a", tax="TIN-1"))
    engine = create_engine(app_url)
    yield World(
        DatabaseRuntime(engine=engine),
        admin_url,
        tenant,
        other,
        [row.id for row in rows],
        rows,
    )
    engine.dispose()


def _query(*columns: str, holds=(READ,), limit=2, **given) -> DatasetQuery:
    given.setdefault("filters", {})
    return DatasetQuery(
        Viewer(ME, set(holds).__contains__, "staff"),
        columns or ("id", "name"),
        after=None,
        limit=limit,
        **given,
    )


def _ask(world: World, work, engine=None, tenant=None):
    runtime = DatabaseRuntime(engine=engine) if engine else world.runtime
    tenant = tenant or world.tenant
    with Session(runtime.engine) as db, runtime.tenant_scope(db, tenant):
        return work(db, TenantScope(tenant))


def _pages(world: World, data: Dataset, query: DatasetQuery, between=None):
    rows: list[dict] = []
    after = None
    for number in range(100):
        page = _ask(
            world,
            lambda db, scope, after=after: data.reader.page(
                db, scope, replace(query, after=after)
            ),
        )
        assert len(page.rows) <= query.limit
        rows += [dict(row) for row in page.rows]
        if page.next is None:
            return rows
        after = page.next
        if number == 0 and between:
            between()
    raise AssertionError("the pages do not end")


def _count(world: World, data: Dataset, query: DatasetQuery) -> int:
    return _ask(world, lambda db, scope: data.reader.count(db, scope, query))


def _expected(world: World, backwards: bool) -> list[str]:
    given = list(zip(NAMES, map(str, world.ids), strict=True))
    named = sorted((row for row in given if row[0] is not None), key=lambda r: r[1])
    named.sort(key=lambda row: row[0], reverse=backwards)
    return [key for _, key in named] + sorted(key for n, key in given if n is None)


@pytest.mark.parametrize(
    "data, backwards", [(BY_NAME, False), (BY_NAME_BACKWARDS, True)]
)
@pytest.mark.parametrize("size", [1, 2, 3, 4])
def test_ties_and_empty_values_across_page_borders(
    world, data, backwards, size
) -> None:
    rows = _pages(world, data, _query(limit=size))
    assert [row["id"] for row in rows] == _expected(world, backwards)
    assert _count(world, data, _query()) == len(NAMES)


def test_the_organisation_is_the_scopes_even_past_row_security(world) -> None:
    owner = create_engine(world.admin_url)
    for engine in (None, owner):
        found = _ask(
            world,
            lambda db, scope: BY_NAME.reader.page(db, scope, _query(limit=50)),
            engine,
        )
        assert sorted(row["id"] for row in found.rows) == sorted(map(str, world.ids))
    owner.dispose()


def test_rows_added_while_reading_move_nothing(world) -> None:
    def more() -> None:
        _add(
            world.admin_url,
            _supplier(world.tenant, "N-1", "0"),
            _supplier(world.tenant, "N-2", "z"),
        )

    rows = [row["id"] for row in _pages(world, BY_NAME, _query(), between=more)]
    assert len(set(rows)) == len(rows)
    assert [key for key in rows if uuid.UUID(key) in world.ids] == _expected(
        world, False
    )
    # The one added behind the reader is not met; the one ahead is.
    assert len(rows) == len(NAMES) + 1


def test_a_missing_related_record_drops_and_repeats_nothing(world) -> None:
    rows = _pages(world, BY_NAME, _query("id", "group_name"))
    groups = {row["id"]: row["group_name"] for row in rows}
    assert len(rows) == len(groups) == len(NAMES)
    assert groups[str(world.ids[0])] is None and groups[str(world.ids[1])] is None
    assert groups[str(world.ids[2])] == "Made Group"
    # Without the joined field the same records answer.
    assert len(_pages(world, BY_NAME, _query("id"))) == len(NAMES)


def test_only_the_columns_asked_for_are_read(world) -> None:
    query = _query("code", "kind", "email", "namesakes", ids=(str(world.ids[0]),))
    (row,) = _pages(world, BY_NAME, query)
    assert row == {
        "code": "S-0",
        "kind": "vendor",
        "email": "made@example.test",
        "namesakes": 1,
    }
    sent: list[str] = []

    def keep(conn, cursor, statement, parameters, context, executemany) -> None:
        if "demo.supplier" in statement:
            sent.append(statement)

    event.listen(world.runtime.engine, "before_cursor_execute", keep)
    try:
        _pages(world, BY_NAME, _query("code", limit=50))
    finally:
        event.remove(world.runtime.engine, "before_cursor_execute", keep)
    (statement,) = sent
    asked = " ".join(statement.split()).split(" FROM ")[0]
    # The column asked for, and the two the order needs. Nothing else.
    assert asked == (
        "SELECT demo.supplier.code AS code, demo.supplier.name AS _order_0, "
        "demo.supplier.id AS _order_1"
    )


@pytest.mark.parametrize(
    "filters, numbers",
    [
        ({"status": "open"}, {0, 1, 3, 4, 5, 6, 7}),
        ({"status": "closed"}, {8}),
        ({"status": "joined_before_today"}, {6, 8}),
        ({"kind": "agent"}, {3}),
        ({"group": "Made Group"}, {2, 3, 4, 5, 6, 7, 8}),
        ({"search": "S-3"}, {3}),
        ({"search": "a", "status": "closed"}, {8}),
    ],
)
def test_filters(world, filters, numbers) -> None:
    rows = _pages(world, BY_NAME, _query("code", filters=filters))
    assert {int(row["code"][2:]) for row in rows} == numbers
    assert _count(world, BY_NAME, _query(filters=filters)) == len(numbers)
    keys = _ask(
        world,
        lambda db, scope: db.execute(
            BY_NAME.reader.filtered_query(scope, _query(filters=filters))
        ).all(),
    )
    assert len(keys) == len(numbers)


def test_an_unlisted_value_is_shown_and_refused_as_a_filter(world) -> None:
    rows = _pages(world, BY_NAME, _query("state", ids=(str(world.ids[2]),)))
    assert rows == [{"state": "archived"}]
    for filters in ({"status": "archived"}, {"nothing": "x"}, {"kind": "other"}):
        with pytest.raises(QueryRefused):
            _count(world, BY_NAME, _query(filters=filters))


def test_a_search_takes_wildcards_literally(world) -> None:
    _add(
        world.admin_url,
        _supplier(world.tenant, "W-1", "50% off"),
        _supplier(world.tenant, "W-2", "500 off"),
        _supplier(world.tenant, "W_3", "x"),
    )
    for words, codes in (("50%", ["W-1"]), ("W_", ["W_3"]), ("\\", [])):
        found = _pages(world, BY_NAME, _query("code", filters={"search": words}))
        assert [row["code"] for row in found] == codes, words


def test_a_permission_keeps_a_field_from_search_and_filter(world) -> None:
    filters = {"taxed": "yes"}
    with pytest.raises(QueryRefused, match="permission"):
        _count(world, BY_NAME, _query(filters=filters))
    assert _count(world, BY_NAME, _query(filters=filters, holds=(READ, TAX))) == 1
    with pytest.raises(QueryRefused, match="permission"):
        _pages(world, BY_NAME, _query("tax"))


def test_a_private_field_is_left_out_of_a_search_without_its_right(world) -> None:
    """``tax`` is private with a right of its own: without it the search finds
    what it would find if no record held the words."""
    words = {"tax_search": "TIN-1"}
    assert _count(world, BY_NAME, _query(filters=words)) == 0
    assert _count(world, BY_NAME, _query(filters=words, holds=(READ, TAX))) == 1
    short = {"tax_search": "TIN"}
    assert _count(world, BY_NAME, _query(filters=short, holds=(READ, TAX))) == 0


def test_the_period_counts_days_of_the_zone(world) -> None:
    january = _query(
        "code",
        period_start=date(2026, 1, 1),
        period_end=date(2026, 1, 31),
        zone=LAGOS,
    )
    assert _pages(world, BY_NAME, january) == [{"code": "S-5"}]
    # The same days counted in UTC: each of the two is a day earlier there.
    assert _pages(world, BY_NAME, replace(january, zone=UTC)) == [{"code": "S-4"}]
    onwards = replace(january, period_start=date(2026, 2, 1), period_end=date.max)
    assert _pages(world, BY_NAME, onwards) == [{"code": "S-4"}]


def test_a_viewer_without_sees_all_gets_their_own(world) -> None:
    assert _count(world, OWNED, _query()) == 1
    assert _count(world, OWNED, _query(holds=(READ, ALL))) == len(NAMES)
    others = _query(ids=(str(world.ids[1]),))
    assert _count(world, OWNED, others) == 0
    with pytest.raises(QueryRefused, match="nothing says"):
        unsaid = dataset(
            every_reader_sees_all=False, sees_all=ALL, own=lambda viewer: None
        )
        _count(world, unsaid, _query())


_VALUES = {
    "joined": lambda row: row.joined,
    "seen": lambda row: row.seen,
    "amount": lambda row: row.amount,
    "active": lambda row: row.active,
    "kind": lambda row: list(Kind).index(row.kind),
    "namesakes": lambda row: len(row.name or ""),
}


@pytest.mark.parametrize("backwards", [False, True])
@pytest.mark.parametrize("name", sorted(_VALUES))
def test_a_cursor_carries_each_type_of_value(world, name, backwards) -> None:
    data = dataset(order=((desc if backwards else asc)(name),))
    given = sorted(world.rows, key=lambda row: str(row.id))
    valued = [row for row in given if _VALUES[name](row) is not None]
    valued.sort(key=_VALUES[name], reverse=backwards)
    expected = valued + [row for row in given if _VALUES[name](row) is None]
    for size in (1, 2):
        found = _pages(world, data, _query("id", limit=size))
        assert [row["id"] for row in found] == [str(row.id) for row in expected]


_BASE = {
    "filters": {"status": "open"},
    "period_start": date(2000, 1, 1),
    "period_end": date(2030, 1, 1),
    "zone": LAGOS,
}


def _body(cursor: str) -> dict:
    part = cursor.split(".")[0]
    return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))


def _b64(body: object) -> str:
    return base64.urlsafe_b64encode(json.dumps(body).encode()).decode().rstrip("=")


def _first_cursor(world: World, query: DatasetQuery) -> str:
    cursor = _ask(world, lambda db, scope: BY_NAME.reader.page(db, scope, query).next)
    assert cursor is not None
    return cursor


def _refused(world, query, data=BY_NAME, tenant=None) -> None:
    with pytest.raises(QueryRefused, match="cursor"):
        _ask(
            world,
            lambda db, scope: data.reader.page(db, scope, query),
            tenant=tenant,
        )


@pytest.mark.parametrize(
    "changed",
    [
        {"filters": {}},
        {"filters": {"status": "closed"}},
        {"ids": "some"},
        {"period_start": date(2001, 1, 1)},
        {"period_end": date(2029, 1, 1)},
        {"zone": UTC},
        {"viewer": Viewer(uuid.uuid4(), {READ}.__contains__, "staff")},
    ],
    ids=["no-filter", "filter", "ids", "start", "end", "zone", "person"],
)
def test_a_cursor_belongs_to_its_question(world, changed) -> None:
    query = _query(limit=1, **_BASE)
    asked = replace(query, after=_first_cursor(world, query))
    # The same question takes it.
    _ask(world, lambda db, scope: BY_NAME.reader.page(db, scope, asked))
    if changed.get("ids") == "some":
        changed = {"ids": tuple(map(str, world.ids[3:]))}
    _refused(world, replace(asked, **changed))


def test_a_cursor_belongs_to_its_data_order_and_organisation(world) -> None:
    query = _query(limit=1)
    asked = replace(query, after=_first_cursor(world, query))
    _refused(world, asked, data=dataset(code="demo.others"))
    _refused(world, asked, data=BY_NAME_BACKWARDS)
    _refused(world, asked, tenant=world.other)
    _refused(world, replace(query, after="made up"))


@contextmanager
def _export_context(world: World):
    with (
        Session(world.runtime.engine) as db,
        world.runtime.tenant_scope(db, world.tenant),
    ):
        ctx = ListContext(
            db=db,
            tenant_id=world.tenant,
            actor=None,
            actor_id=str(uuid.uuid4()),
            now=datetime.now(UTC),
            permissions=frozenset({READ, TAKE}),
            audience="staff",
        )

        @contextmanager
        def snapshot():
            with world.runtime.readonly_session() as reading:
                with world.runtime.tenant_scope(reading, world.tenant):
                    yield reading

        yield ctx, snapshot


def _export(ctx, snapshot, data, filters):
    return export_dataset(
        ctx,
        data,
        file_type="csv",
        person_id=ME,
        audience="staff",
        snapshot=snapshot,
        fields=["code", "name"],
        filters=filters,
    )


def _audit(ctx) -> str:
    events = ctx.db.scalars(
        select(AuditEvent).where(AuditEvent.tenant_id == ctx.tenant_id)
    ).all()
    assert events
    return json.dumps([item.details for item in events])


def test_the_export_takes_the_same_records_and_no_cursor(world, monkeypatch) -> None:
    filters = {"status": "open"}
    shown = _pages(world, BY_NAME, _query("code", filters=filters))
    monkeypatch.setattr(dataset_export, "_PAGE", 2)
    cursors: list[str] = []
    reader = type(BY_NAME.reader)
    page = reader.page

    def watched(self, db, scope, query):
        found = page(self, db, scope, query)
        if found.next:
            cursors.append(found.next)
        return found

    monkeypatch.setattr(reader, "page", watched)
    with _export_context(world) as (ctx, snapshot):
        result = _export(ctx, snapshot, BY_NAME, filters)
        audit = _audit(ctx)
        ctx.db.commit()
    assert len(cursors) > 1
    text_out = result.body.decode()
    lines = list(csv.reader(io.StringIO(text_out, newline="")))
    assert [line[0] for line in lines[1:]] == [row["code"] for row in shown]
    for cursor in cursors:
        binding = _body(cursor)["q"]
        for left in (text_out, audit, result.filename):
            assert cursor not in left and binding not in left


def test_the_export_gate_says_why_a_value_is_refused(world) -> None:
    with _export_context(world) as (ctx, snapshot):
        with pytest.raises(ExportRefused, match="not one of its values"):
            _export(ctx, snapshot, BY_NAME, {"status": "archived"})
        assert _audit(ctx)


@pytest.mark.parametrize(
    ("name", "given", "searched"),
    [
        ("search", {"search": "Quill"}, True),
        # A search named like a field keeps its words out all the same.
        ("name", {"name": "Quill"}, True),
        ("search", {"search": "   "}, False),
        ("search", {"status": "open"}, False),
    ],
)
def test_the_audit_line_says_a_search_was_used_and_not_its_words(
    world, name, given, searched
) -> None:
    filters = declaration()["filters"]
    data = query_dataset(
        **declaration(filters=(search(name, "code", "name"), *filters[1:]))
    )
    with _export_context(world) as (ctx, snapshot):
        _export(ctx, snapshot, data, given)
        audit = _audit(ctx)
        ctx.db.commit()
    line = json.loads(audit)[-1]
    assert line["searched"] is searched
    assert "Quill" not in audit


def _forged(cursor: str, **changes: object) -> str:
    """The body changed, the signature kept."""
    return f"{_b64({**_body(cursor), **changes})}.{cursor.split('.')[1]}"


@pytest.mark.parametrize(
    "forge",
    [
        lambda c: _forged(c, p=[["s", "zzz"], _body(c)["p"][1]]),
        lambda c: _forged(c, q="0" * 64),
        lambda c: _forged(c, m="2020-01-01T00:00:00+00:00"),
        lambda c: _forged(c, e=4_000_000_000),
        lambda c: c.split(".")[0],
        lambda c: c[:-1] + ("0" if c[-1] != "0" else "1"),
        lambda c: c + ".x",
        lambda c: "\u00e9." + c.split(".")[1],
        lambda c: _b64("[" * 20_000) + "." + c.split(".")[1],
        lambda c: "[" * 100_000,
        lambda c: "a" * 2_000_000,
    ],
    ids=[
        "position",
        "question",
        "moment",
        "expiry",
        "unsigned",
        "mac",
        "extra",
        "not-ascii",
        "nested",
        "nested-plain",
        "large",
    ],
)
def test_a_changed_cursor_is_refused_in_one_way(world, forge) -> None:
    query = _query(limit=1)
    cursor = _first_cursor(world, query)
    with pytest.raises(QueryRefused) as refused:
        _ask(
            world,
            lambda db, scope: BY_NAME.reader.page(
                db, scope, replace(query, after=forge(cursor))
            ),
        )
    assert str(refused.value) == "the cursor no longer holds: start the list again"


def test_an_old_cursor_is_refused(world, monkeypatch) -> None:
    monkeypatch.setattr(dataset_query, "_CURSOR_SECONDS", -1)
    query = _query(limit=1)
    cursor = _first_cursor(world, query)
    _refused(world, replace(query, after=cursor))


def _joins_at(world: World, *numbers_and_days) -> None:
    owner = create_engine(world.admin_url)
    with owner.begin() as connection:
        for number, day in numbers_and_days:
            connection.execute(
                text("UPDATE demo.supplier SET joined = :day WHERE code = :code"),
                {"day": day, "code": f"S-{number}"},
            )
    owner.dispose()


# 23:59:59 and 00:00:01 in Lagos, around the end of 14 March.
_BEFORE = datetime(2026, 3, 14, 23, 59, 59, tzinfo=LAGOS)
_AFTER = datetime(2026, 3, 15, 0, 0, 1, tzinfo=LAGOS)


class _Clock(datetime):
    now_is = _BEFORE

    @classmethod
    def now(cls, tz=None):
        return cls.now_is.astimezone(tz)


def test_today_is_fixed_once_for_count_pages_and_screen(world, monkeypatch) -> None:
    # Joined on the 14th: before today only once the 15th has begun.
    _joins_at(world, (0, date(2026, 3, 14)), (1, date(2026, 3, 14)))
    monkeypatch.setattr(dataset_query, "datetime", _Clock)
    _Clock.now_is = _BEFORE
    asked = {"filters": {"status": "joined_before_today"}, "zone": LAGOS}
    query = _query("code", limit=1, moment=_BEFORE, **asked)
    expected = _count(world, BY_NAME, query)

    def midnight() -> None:
        _Clock.now_is = _AFTER

    rows = _pages(world, BY_NAME, query, between=midnight)
    assert len(rows) == expected == 2
    assert _count(world, BY_NAME, query) == 2
    # A screen builds a new question for every request: the cursor holds the day.
    _Clock.now_is = _BEFORE
    first = _ask(
        world,
        lambda db, scope: BY_NAME.reader.page(
            db, scope, _query("code", limit=1, moment=_BEFORE, **asked)
        ),
    )
    later = _query("code", limit=50, moment=_AFTER, **asked)
    rest = _ask(
        world,
        lambda db, scope: BY_NAME.reader.page(
            db, scope, replace(later, after=first.next)
        ),
    )
    assert len(first.rows) + len(rest.rows) == 2
    assert _count(world, BY_NAME, replace(later, after=first.next)) == 2
    assert _count(world, BY_NAME, later) == 4


def test_a_value_the_code_does_not_know_is_shown_and_the_rest_stays(world) -> None:
    owner = create_engine(world.admin_url, isolation_level="AUTOCOMMIT")
    with owner.connect() as connection:
        connection.execute(text("ALTER TYPE demo.kind ADD VALUE 'RESELLER'"))
        connection.execute(
            text("UPDATE demo.supplier SET kind = 'RESELLER' WHERE code = 'S-5'")
        )
    owner.dispose()
    rows = _pages(world, BY_NAME, _query("code", "kind", limit=2))
    kinds = {row["code"]: row["kind"] for row in rows}
    assert len(rows) == len(NAMES)
    assert kinds["S-5"] == "RESELLER" and kinds["S-3"] == "agent"
    assert kinds["S-0"] == "vendor"
    by_kind = dataset(order=(asc("kind"),))
    found = _pages(world, by_kind, _query("code", "kind", limit=1))
    assert [row["kind"] for row in found][-2:] == ["agent", "RESELLER"]


@pytest.mark.parametrize(
    "changed",
    [
        {"viewer": Viewer(None, {READ}.__contains__, "staff")},
        {"filters": {"search": "a\x00"}},
        {"filters": {"group": "a\x00"}},
        {"ids": ("a\x00",)},
        {"filters": {"length": "9" * 400}},
        {"filters": {"length": str(2**63)}},
        {"filters": {"sum": "1e1000000"}},
    ],
    ids=["no-person", "nul", "nul-equals", "nul-id", "long", "int64", "exponent"],
)
def test_no_person_nul_and_huge_numbers_are_refused(world, changed) -> None:
    data = dataset(
        filters=(
            *BY_NAME_FILTERS,
            equals("length", "namesakes"),
            equals("sum", "amount"),
        )
    )
    query = replace(_query(), **changed)
    for work in (
        lambda db, scope: data.reader.count(db, scope, query),
        lambda db, scope: data.reader.page(db, scope, query),
    ):
        with pytest.raises(QueryRefused):
            _ask(world, work)


def test_the_gate_names_a_refused_value(world) -> None:
    data = dataset(filters=(equals("kind"), equals("namesakes")))
    for name, value in (("kind", "a\x00"), ("namesakes", str(2**63))):
        with _export_context(world) as (ctx, snapshot):
            with pytest.raises(ExportRefused, match=f"filter '{name}'"):
                _export(ctx, snapshot, data, {name: value})


@pytest.mark.parametrize("condition", [text("true"), literal_column("true")])
def test_an_own_condition_of_written_sql_is_refused(world, condition) -> None:
    data = dataset(
        every_reader_sees_all=False, sees_all=ALL, own=lambda viewer: condition
    )
    with pytest.raises(QueryRefused, match="SQL"):
        _count(world, data, _query())


def test_a_dated_condition_of_written_sql_is_refused(world) -> None:
    with pytest.raises(QueryRefused, match="SQL"):
        dataset(filters=(one_of("odd", yes=lambda today: text("true")),))


def test_a_condition_that_turns_bad_on_another_day_is_refused(world) -> None:
    def later(today: date):
        return text("true") if today.year > 2000 else Supplier.state == "open"

    data = dataset(filters=(one_of("odd", yes=later),))
    with pytest.raises(QueryRefused, match="SQL"):
        _count(world, data, _query(filters={"odd": "yes"}))


def test_a_condition_that_reads_an_undeclared_column_on_another_day_is_refused(
    world,
) -> None:
    def later(today: date):
        if today.year > 2000:
            return Supplier.group_id.is_not(None)
        return Supplier.state == "open"

    data = dataset(filters=(one_of("odd", yes=later),))
    with pytest.raises(QueryRefused, match="no field declares"):
        _count(world, data, _query(filters={"odd": "yes"}))


def test_a_removed_last_record_under_a_private_order_starts_again(world) -> None:
    by_email = dataset(order=(asc("email"),))

    def page(**given):
        query = replace(_query("code", "id", limit=1), **given)
        return _ask(world, lambda db, s: by_email.reader.page(db, s, query))

    first = page()
    admin = create_engine(world.admin_url)
    with admin.begin() as connection:
        connection.execute(
            text("DELETE FROM demo.supplier WHERE id = :id"),
            {"id": first.rows[0]["id"]},
        )
    admin.dispose()
    with pytest.raises(QueryRefused, match="the cursor no longer holds"):
        page(after=first.next)


@pytest.mark.parametrize("road", ["list", "workbook"])
def test_a_nul_filter_value_of_an_ordinary_export_is_recorded_by_name(
    world, road
) -> None:
    spec = lists_base._spec(reader=lists_base.FakeReader([]))
    name = spec.filters[0].key
    with _export_context(world) as (ctx, _snapshot):
        ctx = replace(ctx, permissions=lists_base.ALL_PERMS)
        if road == "list":
            list_export.export_list(
                ctx,
                spec,
                {},
                catalogue=CATALOGUE,
                columns=lists_base._cols("number"),
                filters={name: "a\x00"},
            )
        else:
            list_export.export_workbook(
                ctx,
                [Sheet([SourceColumn("number")], [], name="S")],
                code="demo.sheet",
                read="ticket.read",
                permission="ticket.export",
                filename="x",
                filters={name: "a\x00"},
            )
        audit = _audit(ctx)
        ctx.db.commit()
    assert json.loads(audit)[-1]["filters"] == {name: ""}


@pytest.mark.parametrize("road", ["list", "export"])
def test_without_a_secret_a_list_of_one_page_is_refused_too(
    world, monkeypatch, road
) -> None:
    monkeypatch.setattr(settings, "session_hash_secret", "")
    with pytest.raises(
        QueryRefused if road == "list" else ExportRefused, match="SESSION_HASH_SECRET"
    ):
        if road == "list":
            query = _query(limit=50)
            _ask(world, lambda db, scope: BY_NAME.reader.page(db, scope, query))
        else:
            with _export_context(world) as (ctx, snapshot):
                _export(ctx, snapshot, BY_NAME, {})


def test_a_column_the_viewer_may_not_see_is_left_out_and_the_rest_read(world) -> None:
    def ask(holds):
        viewer = Viewer(ME, set(holds).__contains__, "staff")
        return _ask(
            world,
            lambda db, scope: read_list(BY_NAME, db, scope, viewer, {}, limit=50),
        )

    found = ask((READ,))
    assert found.rows and "tax" not in found.columns
    assert all(set(row) == set(found.columns) for row in found.rows)
    assert "tax" in ask((READ, TAX)).columns
    with pytest.raises(QueryRefused, match="permission"):
        ask((TAX,))
    with _export_context(world) as (ctx, snapshot):
        made = export_dataset(
            ctx,
            BY_NAME,
            file_type="csv",
            person_id=ME,
            audience="staff",
            snapshot=snapshot,
            fields=found.columns,
        )
        ctx.db.commit()
    assert "TIN" not in made.body.decode()


def test_a_private_sort_value_is_not_in_the_cursor(world) -> None:
    _add(
        world.admin_url,
        *(
            _supplier(world.tenant, f"M-{n}", "m", contact={"email": f"m{n}@x.test"})
            for n in range(3)
        ),
    )
    by_email = dataset(order=(asc("email"),))
    expected = _pages(world, by_email, _query("code", limit=50))
    first = _ask(
        world,
        lambda db, s: by_email.reader.page(db, s, _query("code", "email", limit=1)),
    )
    assert first.rows[0]["email"] == "m0@x.test"
    assert "x.test" not in json.dumps(_body(first.next))
    for size in (1, 2, 3):
        assert _pages(world, by_email, _query("code", limit=size)) == expected


def test_a_refused_value_is_not_written_into_the_audit_line(world) -> None:
    with _export_context(world) as (ctx, snapshot):
        for given in ({"status": "Quill"}, {"kind": "Quill"}):
            with pytest.raises(ExportRefused):
                _export(ctx, snapshot, BY_NAME, given)
        audit = _audit(ctx)
        ctx.db.commit()
    assert "Quill" not in audit


@pytest.mark.parametrize("given", [("nonsense",), (None,)])
def test_a_malformed_id_is_refused_clearly(world, given) -> None:
    with pytest.raises(QueryRefused, match="not a record id"):
        _count(world, BY_NAME, _query(ids=given))


def test_a_page_of_no_rows_is_refused(world) -> None:
    with pytest.raises(QueryRefused, match="at least one"):
        _ask(world, lambda db, s: BY_NAME.reader.page(db, s, _query(limit=0)))


def test_chosen_ids_all_have_to_be_the_viewers_records(world) -> None:
    viewer = Viewer(ME, {READ}.__contains__, "staff")

    def chosen(*ids, **filters):
        return _ask(
            world,
            lambda db, s: all_records(BY_NAME, db, s, viewer, ids, filters),
        )

    first, third = str(world.ids[0]), str(world.ids[2])
    assert chosen(first, third)
    assert not chosen(first, str(uuid.uuid4()))
    assert not chosen(first, third, status="open")
    with pytest.raises(QueryRefused, match="permission"):
        chosen(first, taxed="yes")
    with pytest.raises(QueryRefused, match="not a record id"):
        chosen("nonsense")


def _by_email_page(world, person=ME, **given):
    by_email = dataset(order=(asc("email"),))
    query = replace(_query("code", "id", limit=1), **given)
    query = replace(query, viewer=Viewer(person, {READ}.__contains__, "staff"))
    return _ask(world, lambda db, s: by_email.reader.page(db, s, query))


def _emails(world, *values: str) -> None:
    _add(
        world.admin_url,
        *(
            _supplier(world.tenant, f"E-{n}", "e", contact={"email": value})
            for n, value in enumerate(values)
        ),
    )


@pytest.mark.parametrize(
    "new", ["z@x.test", None, "a@x.test"], ids=["up", "emptied", "down"]
)
def test_a_changed_private_sort_value_starts_the_list_again(world, new) -> None:
    # Skipped or repeated records would not be seen by anybody.
    _emails(world, "b@x.test", "c@x.test", "d@x.test")
    first = _by_email_page(world)
    admin = create_engine(world.admin_url)
    with admin.begin() as connection:
        connection.execute(
            text("UPDATE demo.supplier SET contact = :c WHERE id = :id"),
            {"c": json.dumps({"email": new} if new else {}), "id": first.rows[0]["id"]},
        )
    admin.dispose()
    with pytest.raises(QueryRefused, match="start the list again"):
        _by_email_page(world, after=first.next)


def test_a_cursors_fingerprint_is_of_one_person_and_one_record(world) -> None:
    _emails(world, "b@x.test", "b@x.test")
    first = _by_email_page(world)
    second = _by_email_page(world, after=first.next)
    theirs = _by_email_page(world, person=uuid.uuid4())
    assert first.rows[0]["id"] == theirs.rows[0]["id"]
    marks = [_body(page.next)["p"][0] for page in (first, second, theirs)]
    assert len({json.dumps(mark) for mark in marks}) == 3
    assert "x.test" not in json.dumps(marks)
