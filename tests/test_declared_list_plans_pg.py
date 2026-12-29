"""The Plans-like example against PostgreSQL, with the app's own login: the test
kit, filters through relationships, and counts of related records."""

# ruff: noqa: E501
from __future__ import annotations

import secrets
import uuid
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from functools import partial
from types import SimpleNamespace

import pytest
from dotmac_kernel import contributions, dataset_query, list_of, session_runtime
from dotmac_kernel.audit_actions import AuditActionRegistry, install_audit_actions
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.config import settings
from dotmac_kernel.dataset_export import kernel_export_road
from dotmac_kernel.dataset_query import (
    THIS_ORGANISATION,
    QueryRefused,
    asc,
    equals,
    field,
    install_this_organisation,
    query_dataset,
    search,
)
from dotmac_kernel.datasets import ColumnType, DatasetQuery, Viewer
from dotmac_kernel.lists import FilterRefused, ListContext, figure, read_filters
from dotmac_kernel.session_runtime import DatabaseRuntime
from dotmac_kernel.testing.list_conformance import ListSample, assert_declared_list
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_staff_workspace import list_view
from dotmac_staff_workspace.list_runtime import list_definition
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from tests.plans_list_example import (
    DATA,
    PLAN_DATA,
    PLANS,
    Offer,
    OfferProfile,
    Profile,
    Router,
    Site,
    Subscription,
    statements,
)
from tests.test_attach_modules_pg import (  # noqa: F401
    _restore_process_catalogues,
    database,
)

ALPHA, BETA = uuid.uuid4(), uuid.uuid4()
RIGHTS = frozenset(
    "plans.read plans.export plans.price subscriptions.read network.read sites.read".split()
)


@pytest.fixture
def plans(database, _restore_process_catalogues, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "session_hash_secret", secrets.token_urlsafe(48))
    runtime = DatabaseRuntime.from_urls(database_url=database["app"])
    monkeypatch.setattr(session_runtime, "resolve_database_runtime", lambda: runtime)
    # an app composes the module; here the data is handed to the list directly
    monkeypatch.setattr(list_of, "dataset_for", lambda ctx, code: DATA[code])
    monkeypatch.setattr(list_of, "installed_datasets", lambda: tuple(DATA.values()))
    monkeypatch.setattr(
        contributions, "installed_datasets", lambda: tuple(DATA.values())
    )
    install_audit_actions(AuditActionRegistry.from_manifests(()))
    admin = create_engine(database["super"])
    ids: dict[str, str] = {}
    with Session(admin) as db:
        for slug, tenant in (("alpha", ALPHA), ("beta", BETA)):
            db.execute(
                text(
                    "INSERT INTO tenants (id, name, slug, is_active) VALUES (:id, :s, :s, true)"
                ),
                {"id": tenant, "s": slug},
            )
        for statement in statements():
            db.execute(text(statement))

        def add(key: str, row):
            row.id = uuid.uuid4()
            db.add(row)
            db.flush()
            ids[key] = str(row.id)
            return row.id

        for tenant, mark in ((ALPHA, "a"), (BETA, "b")):
            fast = add(f"{mark}-fast", Profile(tenant_id=tenant, name=f"{mark}-fast"))
            slow = add(f"{mark}-slow", Profile(tenant_id=tenant, name=f"{mark}-slow"))
            north = add(f"{mark}-north", Site(tenant_id=tenant, name=f"{mark}-north"))
            south = add(f"{mark}-south", Site(tenant_id=tenant, name=f"{mark}-south"))
            r1 = add(f"{mark}-r1", Router(tenant_id=tenant, site_id=north))
            r2 = add(f"{mark}-r2", Router(tenant_id=tenant, site_id=north))
            r3 = add(f"{mark}-r3", Router(tenant_id=tenant, site_id=south))
            r0 = add(f"{mark}-r0", Router(tenant_id=tenant, site_id=None))
            offers = {
                n: add(
                    f"{mark}-{n}",
                    Offer(
                        tenant_id=tenant,
                        name=f"{mark}-{n}",
                        status="retired" if n == "four" else "active",
                        price=Decimal(i),
                    ),
                )
                for i, n in enumerate(("one", "two", "three", "four", "five"), 1)
            }
            for offer, profile in (("one", fast), ("two", slow), ("three", fast)):
                add(
                    f"{mark}-p-{offer}",
                    OfferProfile(
                        tenant_id=tenant, offer_id=offers[offer], profile_id=profile
                    ),
                )
            # one: two routers of one site (never twice). two: both sites.
            # three: a router with no site. four: an ended subscription only.
            # five: nobody subscribes.
            for offer, router, status in (
                ("one", r1, "active"),
                ("one", r2, "active"),
                ("one", r1, "active"),
                ("two", r1, "active"),
                ("two", r3, "active"),
                ("three", r0, "active"),
                ("three", None, "active"),
                ("four", r1, "ended"),
            ):
                add(
                    f"{mark}-s-{uuid.uuid4()}",
                    Subscription(
                        tenant_id=tenant,
                        offer_id=offers[offer],
                        router_id=router,
                        status=status,
                    ),
                )
        db.commit()

    @contextmanager
    def context(organisation: uuid.UUID, rights: frozenset[str]):
        person = uuid.uuid4()
        with runtime.session_factory() as db, runtime.tenant_scope(db, organisation):
            yield ListContext(
                db=db,
                tenant_id=organisation,
                actor=SimpleNamespace(id=person),
                actor_id=str(person),
                now=datetime.now(UTC),
                permissions=rights,
                audience="staff",
            )
            db.commit()

    yield SimpleNamespace(context=context, ids=ids, runtime=runtime)
    admin.dispose()
    runtime.engine.dispose()


def _offers(ids, mark: str) -> frozenset[str]:
    return frozenset(
        ids[f"{mark}-{n}"] for n in ("one", "two", "three", "four", "five")
    )


def _sample(plans) -> ListSample:
    ids = plans.ids
    return ListSample(
        organisation=ALPHA,
        ids=_offers(ids, "a"),
        other_organisation=BETA,
        strangers=_offers(ids, "b"),
        values={
            "status": ("active", "retired"),
            "profile": (ids["a-fast"], f"{ids['a-fast']},{ids['a-slow']}", "none"),
            "site": (ids["a-north"], f"{ids['a-north']},{ids['a-south']}", "none"),
        },
        words="a-t",
    )


def test_the_plans_list_passes_the_kit(plans) -> None:
    assert_declared_list(PLANS, PLAN_DATA, context=plans.context, sample=_sample(plans))


def test_a_file_that_is_not_the_list_turns_the_kit_red(plans) -> None:
    def leaking(ctx, data, **asked):
        return kernel_export_road(ctx, data, **{**asked, "filters": {}})

    with pytest.raises(AssertionError, match="the file is not the list"):
        assert_declared_list(
            PLANS, PLAN_DATA, context=plans.context, sample=_sample(plans), road=leaking
        )


def _names(
    plans, filters: dict[str, str], organisation=ALPHA, rights=RIGHTS
) -> list[str]:
    query = SimpleNamespace(
        filters=filters,
        search=None,
        sort_by=None,
        sort_dir="asc",
        per_page=100,
        offset=0,
    )
    with plans.context(organisation, rights) as ctx:
        rows = PLANS.spec.reader.rows(ctx, query, limit=100)
    return [row["name"] for row in rows]


def test_a_relationship_filters_by_a_set_of_references_and_never_repeats_a_record(
    plans,
) -> None:
    ids = plans.ids
    north, south = ids["a-north"], ids["a-south"]
    assert _names(plans, {"site": north}) == ["a-one", "a-two"]
    assert _names(plans, {"site": south}) == ["a-two"]
    assert _names(plans, {"site": f"{north},{south}"}) == ["a-one", "a-two"]
    # no subscription, only an ended one, or a router with no site: never left out
    assert _names(plans, {"site": "none"}) == ["a-five", "a-four", "a-three"]
    assert _names(plans, {"profile": ids["a-fast"]}) == ["a-one", "a-three"]
    assert _names(plans, {"profile": "none"}) == ["a-five", "a-four"]
    assert _names(plans, {"site": north, "profile": ids["a-slow"]}) == ["a-two"]
    # another organisation's reference finds nothing, as a made-up one does
    for stray in (ids["b-north"], str(uuid.uuid4())):
        assert _names(plans, {"site": stray}) == []


def _query(plans, filters, holds=RIGHTS):
    return DatasetQuery(
        Viewer(uuid.uuid4(), holds.__contains__, "staff"),
        ("id", "name"),
        filters,
        None,
        100,
    )


@pytest.mark.parametrize("right", ["subscriptions.read", "network.read", "sites.read"])
def test_a_relationship_needs_every_right_on_its_way(plans, right: str) -> None:
    held = RIGHTS - {right}
    with plans.context(ALPHA, held) as ctx:
        with pytest.raises(QueryRefused, match="permission"):
            PLAN_DATA.reader.count(
                ctx.db,
                SimpleNamespace(tenant_id=ALPHA),
                _query(plans, {"site": "none"}, held),
            )
        offered = PLANS.spec.reader.declared(ctx)[1]
    assert "site" not in [f.key for f in offered]


@pytest.mark.parametrize("value", ["", "x", "none,none", "1", "a'--"])
def test_a_value_that_is_no_reference_is_refused(plans, value: str) -> None:
    with plans.context(ALPHA, RIGHTS) as ctx:
        scope = SimpleNamespace(tenant_id=ALPHA)
        with pytest.raises(QueryRefused):
            PLAN_DATA.reader.count(ctx.db, scope, _query(plans, {"site": value}))


def test_a_filter_takes_five_hundred_references_and_no_more(plans) -> None:
    most = [str(uuid.uuid4()) for _ in range(500)]
    value = ",".join([plans.ids["a-north"], *most[1:]])
    assert PLAN_DATA.filter_refusal("site", value) == ""
    assert PLAN_DATA.filter_refusal("site", ",".join([*most, str(uuid.uuid4())]))
    assert _names(plans, {"site": value}) == ["a-one", "a-two"]
    # the file takes the same set
    query = SimpleNamespace(filters={"site": value}, search=None)
    with plans.context(ALPHA, RIGHTS) as ctx:
        made = PLANS.spec.reader.export(
            ctx,
            query,
            file_type="csv",
            person_id=uuid.UUID(ctx.actor_id),
            columns=None,
            picked=(),
            ids=(),
            road=kernel_export_road,
        )
    assert made.body.decode("utf-8-sig").splitlines()[1:][0].startswith("a-one,")


def test_the_page_takes_offered_values_only_and_none_alone(plans) -> None:
    ids = plans.ids
    with plans.context(ALPHA, RIGHTS) as ctx:
        offered = PLANS.spec.reader.declared(ctx)[1]
        spec = replace(PLANS.spec, filters=offered)
        both = f"{ids['a-north']},{ids['a-south']}"
        assert read_filters(ctx, spec, {"site": both})[0] == {"site": both}
        assert read_filters(ctx, spec, {"site": "none"})[0] == {"site": "none"}
        for wrong in (f"none,{ids['a-north']}", ids["b-north"], f"{ids['a-north']},x"):
            with pytest.raises(FilterRefused):
                read_filters(ctx, spec, {"site": wrong})


def test_subscribers_are_counted_by_their_own_right_and_organisation(plans) -> None:
    query = SimpleNamespace(
        filters={}, search=None, sort_by=None, sort_dir="asc", per_page=100, offset=0
    )
    said: list[str] = []

    def note(conn, cursor, statement, *rest) -> None:
        if "plan_subscriptions" in statement:
            said.append(statement)

    event.listen(Engine, "before_cursor_execute", note)
    try:
        with plans.context(ALPHA, RIGHTS) as ctx:
            rows = PLANS.spec.reader.page(ctx, query)
    finally:
        event.remove(Engine, "before_cursor_execute", note)
    assert {row["name"]: row["subscribers"] for row in rows} == {
        "a-one": 3,
        "a-two": 2,
        "a-three": 2,
        "a-four": 0,
        "a-five": 0,
    }
    assert len(said) == 1  # one grouped statement for the whole page
    with plans.context(ALPHA, RIGHTS - {"subscriptions.read"}) as ctx:
        assert all(
            "subscribers" not in row for row in PLANS.spec.reader.page(ctx, query)
        )


def test_exported_pages_count_each_record(plans) -> None:
    """The data object's own pages, as the file and an API read them."""
    with plans.context(ALPHA, RIGHTS) as ctx:
        asked = replace(
            _query(plans, {}), columns=("id", "name", "subscribers"), limit=2
        )
        scope = SimpleNamespace(tenant_id=ALPHA)
        found: dict[object, object] = {}
        after = None
        while True:
            page = PLAN_DATA.reader.page(ctx.db, scope, replace(asked, after=after))
            found.update({row["name"]: row["subscribers"] for row in page.rows})
            after = page.next
            if after is None:
                break
    assert found == {"a-one": 3, "a-two": 2, "a-three": 2, "a-four": 0, "a-five": 0}


class _Bare(DeclarativeBase):
    pass


class _Single(_Bare):
    __tablename__ = "one_org_things"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    name: Mapped[str]


def test_this_organisation_on_postgres(database, monkeypatch) -> None:  # noqa: F811
    """A table with no organisation column answers the installed one only."""
    monkeypatch.setattr(settings, "session_hash_secret", secrets.token_urlsafe(48))
    monkeypatch.setattr(dataset_query, "_served", None)
    install_this_organisation(ALPHA)
    data = query_dataset(
        code="one.things",
        label="Things",
        permission="one.read",
        model=_Single,
        organisation=THIS_ORGANISATION,
        key="id",
        every_reader_sees_all=True,
        fields=(field("id", _Single.id), field("name", _Single.name)),
    )
    admin = create_engine(database["super"])
    with admin.begin() as db:
        db.execute(text("CREATE TABLE one_org_things (id uuid PRIMARY KEY, name text)"))
        db.execute(
            text("INSERT INTO one_org_things VALUES (:id, 'a')"), {"id": uuid.uuid4()}
        )
    query = DatasetQuery(
        Viewer(uuid.uuid4(), lambda _right: True, "staff"), ("name",), {}, None, 10
    )
    with Session(admin) as db:
        assert data.reader.count(db, TenantScope(ALPHA), query) == 1
        assert [r["name"] for r in data.reader.page(db, TenantScope(ALPHA), query).rows]
        with pytest.raises(QueryRefused, match="organisation"):
            data.reader.count(db, TenantScope(BETA), query)
    admin.dispose()


def test_the_choices_are_the_other_datas_records_with_the_persons_rights(
    plans,
) -> None:
    ids = plans.ids
    with plans.context(ALPHA, RIGHTS) as ctx:
        specs = {f.key: f for f in PLANS.spec.reader.declared(ctx)[1]}
        assert specs["site"].options(ctx) == (
            (ids["a-north"], "a-north"),
            (ids["a-south"], "a-south"),
            ("none", "None"),
        )
    for right in ("sites.read", "network.read"):
        with plans.context(ALPHA, RIGHTS - {right}) as ctx:
            assert "site" not in {f.key for f in PLANS.spec.reader.declared(ctx)[1]}


def test_a_customer_is_not_answered_as_staff_by_any_part_of_the_list(plans) -> None:
    query = SimpleNamespace(
        filters={}, search=None, sort_by=None, sort_dir="asc", per_page=10, offset=0
    )
    reader = PLANS.spec.reader
    with plans.context(ALPHA, RIGHTS) as ctx:
        customer = replace(ctx, audience="customer")
        chosen = [plans.ids["a-one"]]
        asked = {
            "page": lambda: reader.page(customer, query),
            "count": lambda: reader.count(customer, query),
            "rows": lambda: reader.rows(customer, query, limit=10),
            "ids": lambda: reader.ids(customer, query, limit=10),
            "chosen records": lambda: reader.records(customer, chosen),
            "tab counts": lambda: reader.tab_counts(customer, query, [{}]),
        }
        asked.update(
            {
                f"choices of {f.key}": partial(f.options, customer)
                for f in PLANS.spec.filters
                if f.key in ("profile", "site")
            }
        )
        assert len(asked) == 8
        for name, ask in asked.items():
            with pytest.raises(QueryRefused):
                ask()
                pytest.fail(f"a customer was answered: {name}")


LIMITED_SITES = query_dataset(
    code="plans.sites",
    label="Sites",
    permission="sites.read",
    model=Site,
    organisation=Site.tenant_id,
    key="id",
    sees_all="sites.all",
    own=lambda viewer: Site.name == "a-north",
    order=(asc("name"),),
    fields=(
        field("id", Site.id),
        field("name", Site.name, "Name", label_id="plans.f.name"),
    ),
)


def test_a_record_the_person_may_not_see_answers_as_a_made_up_one(
    plans, monkeypatch
) -> None:
    """The reader itself, on every road: files and reports ask it directly."""
    limited = {**DATA, "plans.sites": LIMITED_SITES}
    monkeypatch.setattr(
        contributions, "installed_datasets", lambda: tuple(limited.values())
    )
    ids = plans.ids

    def count(value: str, holds=RIGHTS) -> int:
        with plans.context(ALPHA, holds) as ctx:
            return PLAN_DATA.reader.count(
                ctx.db,
                SimpleNamespace(tenant_id=ALPHA),
                _query(plans, {"site": value}, holds),
            )

    seen = count(ids["a-north"])
    assert seen > 0
    assert count(ids["a-south"]) == count(str(uuid.uuid4())) == 0
    assert count(f"{ids['a-north']},{ids['a-south']}") == seen
    assert count(ids["a-south"], RIGHTS | {"sites.all"}) > 0
    assert "sites.read" in PLAN_DATA.filter_rights("site")


def test_a_choice_past_the_drawn_ones_is_searched_named_and_still_filters(
    plans, monkeypatch
) -> None:
    """Two choices are drawn here, not 500: the third site is found by words,
    and a link to it filters instead of showing every plan."""
    monkeypatch.setattr(list_of, "MOST_IDS", 1)
    ids = plans.ids
    with plans.context(ALPHA, RIGHTS) as ctx:
        specs = {f.key: f for f in PLANS.spec.reader.declared(ctx)[1]}
        choices = specs["site"].options
        assert [v for v, _ in choices(ctx)] == [ids["a-north"], "none"]
        assert choices.more(ctx)
        assert choices.find(ctx, "SOUTH") == ((ids["a-south"], "a-south"),)
        assert choices.named(ctx, [ids["a-south"]]) == ((ids["a-south"], "a-south"),)
        assert choices.named(ctx, [ids["b-north"]]) == ()
        assert choices.named(ctx, ["nonsense"]) == ()
        spec = replace(PLANS.spec, filters=tuple(specs.values()))
        linked = {"site": ids["a-south"]}
        assert read_filters(ctx, spec, linked)[0] == linked
        definition = list_definition(spec, PLANS.catalogue, lambda t: t.default)
        form = list_view.filter_definition(
            spec,
            ctx,
            definition,
            lambda t: t.default,
            search_label="s",
            apply_label="a",
            clear_label="c",
            chosen=linked,
            choices_url=lambda key: f"/choices/{key}",
        )
        control = next(c for c in form.controls if c.key == "site")
        first = next(iter(control.options))
        assert (first.value, first.label) == (ids["a-south"], "a-south")
        assert control.search_url == "/choices/site"
    with plans.context(ALPHA, RIGHTS - {"sites.read"}) as ctx:
        assert choices.find(ctx, "south") == ()


def test_a_relation_filter_counted_as_a_tab_agrees_with_the_filter(plans) -> None:
    """Such a tab is counted on its own; each number stays at its tab's place."""
    tabs = [{}, {"site": plans.ids["a-south"]}, {"profile": "none"}, {}]
    said: list[str] = []

    def note(conn, cursor, statement, *rest) -> None:
        if "FILTER (WHERE" in statement and "plan_subscriptions" in statement:
            said.append(statement)

    event.listen(Engine, "before_cursor_execute", note)
    try:
        with plans.context(ALPHA, RIGHTS) as ctx:
            found = PLANS.spec.reader.tab_counts(
                ctx,
                SimpleNamespace(
                    filters={},
                    search=None,
                    sort_by=None,
                    sort_dir="asc",
                    per_page=25,
                    offset=0,
                ),
                tabs,
            )
    finally:
        event.remove(Engine, "before_cursor_execute", note)
    assert found == [5, 1, 2, 5]
    assert not said  # never one lookup of the related records per row


def test_the_kit_takes_a_private_filter_and_sort_that_have_their_own_right(
    plans, monkeypatch
) -> None:
    data = query_dataset(
        code="plans.private",
        label="Plans",
        permission="plans.read",
        export_permission="plans.export",
        model=Offer,
        organisation=Offer.tenant_id,
        key="id",
        every_reader_sees_all=True,
        order=(asc("name"),),
        fields=(
            field("id", Offer.id),
            field("name", Offer.name, "Name", label_id="plans.f.name"),
            field(
                "price",
                Offer.price,
                "Price",
                ColumnType.MONEY,
                label_id="plans.f.price",
                private=True,
                permission="plans.price",
            ),
        ),
        filters=(search("search", "name"), equals("price")),
    )
    monkeypatch.setitem(DATA, data.code, data)
    declared = list_of.list_of(
        data,
        title=T("p.private", "Plans"),
        route="private",
        columns=("name", "price"),
        sortable=("price",),
        filters=("price",),
        export_permission="plans.export",
        unindexed_rows=100,
    )
    sample = replace(_sample(plans), values={"price": ("1",)})
    assert_declared_list(declared, data, context=plans.context, sample=sample)


def test_a_card_on_records_the_person_may_not_name_is_not_there(
    plans, monkeypatch
) -> None:
    """The filter's rights pass; the right of the records' name is asked too."""
    sites = query_dataset(
        code="plans.sites",
        label="Sites",
        permission="sites.read",
        model=Site,
        organisation=Site.tenant_id,
        key="id",
        every_reader_sees_all=True,
        title="name",
        order=(asc("id"),),
        fields=(
            field("id", Site.id),
            field(
                "name",
                Site.name,
                "Name",
                label_id="plans.f.name",
                permission="sites.name",
            ),
        ),
    )
    monkeypatch.setitem(DATA, "plans.sites", sites)
    card = figure(label=T("p.c.none", "No site"), filters={"site": "none"})
    query = SimpleNamespace(filters={}, search=None)
    for rights, expected in ((RIGHTS, None), (RIGHTS | {"sites.name"}, [("", 3)])):
        with plans.context(ALPHA, rights) as ctx:
            assert PLANS.spec.reader.figure(ctx, query, card) == expected
            counted = None if expected is None else expected[0][1]
            assert PLANS.spec.reader.card_counts(ctx, query, [card]) == [counted]


def test_a_file_with_a_hidden_record_in_its_filter_gets_nothing_of_it(
    plans, monkeypatch
) -> None:
    """A list's file starts from the filters its page parsed, which refuses the
    id. The road a background export takes writes no row for it, as for a
    made-up one."""
    limited = {**DATA, "plans.sites": LIMITED_SITES}
    monkeypatch.setattr(
        contributions, "installed_datasets", lambda: tuple(limited.values())
    )
    monkeypatch.setattr(list_of, "installed_datasets", lambda: tuple(limited.values()))
    monkeypatch.setattr(list_of, "dataset_for", lambda ctx, code: limited[code])
    ids = plans.ids
    hidden = (ids["a-south"], str(uuid.uuid4()))
    with plans.context(ALPHA, RIGHTS) as ctx:
        spec = replace(PLANS.spec, filters=PLANS.spec.reader.declared(ctx)[1])
        for site in hidden:
            with pytest.raises(FilterRefused):
                read_filters(ctx, spec, {"site": site})

    def rows(site: str) -> list[str]:
        with plans.context(ALPHA, RIGHTS) as ctx:
            made = kernel_export_road(
                ctx,
                PLAN_DATA,
                file_type="csv",
                person_id=uuid.UUID(ctx.actor_id),
                filters={"site": site},
                fields=("name",),
            )
        return made.body.decode("utf-8-sig").splitlines()[1:]

    assert rows(ids["a-north"])
    assert [rows(site) for site in hidden] == [[], []]
