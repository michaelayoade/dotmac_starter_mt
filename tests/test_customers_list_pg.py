# ruff: noqa: E501
"""The Customers list declarations on real PostgreSQL: one reader, tenant
isolation, the governed status commands and the stale-status refusal."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from dotmac_customers import commands
from dotmac_customers.contracts import AccountStatus, OpenPersonAccount
from dotmac_customers.lists import CATALOGUE, LIST_SPEC
from dotmac_customers.manifest import module
from dotmac_customers.ports import (
    CustomerPorts,
    install_customer_ports,
    reset_customer_ports,
)
from dotmac_customers.presentation import CUSTOMER_KIND_SPEC
from dotmac_kernel.audit_actions import AuditActionRegistry, install_audit_actions
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.list_action import ActionNotFound, run_action
from dotmac_kernel.lists import (
    ActionRefused,
    ListContext,
    RecordChanged,
    counted_seal,
)
from dotmac_kernel.models import Party, PartyPerson, PartyType, Tenant
from dotmac_kernel.permissions import PermissionCatalogue, install_permissions
from dotmac_kernel.wording import WordingRegistry
from dotmac_staff_workspace.list_runtime import list_definition
from dotmac_ui.entities import EntityTable
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from tests.test_customers_isolation import migrated_customers  # noqa: F401

READER = LIST_SPEC.reader
PERMS = frozenset({"customers.read", "customers.manage", "customers.export"})


class World:
    def __init__(self, admin, app_engine, tenants, actors):
        self.admin, self.app_engine = admin, app_engine
        self.tenants, self.actors = tenants, actors
        self.ids: dict[str, list[uuid.UUID]] = {"a": [], "b": []}

    def session(self, tenant: str) -> Session:
        session = Session(self.app_engine, expire_on_commit=False)
        session.execute(
            text("SELECT set_config('app.current_tenant', :t, false)"),
            {"t": str(self.tenants[tenant])},
        )
        return session

    def ctx(self, session: Session, tenant: str, perms=PERMS) -> ListContext:
        actor = self.actors[tenant]
        return ListContext(
            db=session,
            tenant_id=self.tenants[tenant],
            actor=actor,
            actor_id=str(actor.id),
            now=datetime.now(UTC),
            permissions=frozenset(perms),
            audience="staff",
        )

    def query(self, **kwargs):
        definition = list_definition(LIST_SPEC, CATALOGUE, lambda t: t.default)
        search = kwargs.pop("search", None)
        kwargs.setdefault("filters", {})
        return definition.build_query(search=search, **kwargs)


@pytest.fixture
def world(migrated_customers, kept_catalogues: None) -> Iterator[World]:  # noqa: F811
    admin_url, app_url = migrated_customers
    admin_engine, app_engine = create_engine(admin_url), create_engine(app_url)
    admin = Session(admin_engine, expire_on_commit=False)
    tenants, actors = {}, {}
    for name in ("a", "b"):
        tenant = Tenant(
            id=uuid.uuid4(), slug=f"{name}-{uuid.uuid4().hex[:6]}", name=name
        )
        admin.add(tenant)
        admin.flush()
        party = Party(
            tenant_id=tenant.id,
            party_type=PartyType.person,
            display_name=f"staff {name}",
            email=f"staff.{name}@example.com",
        )
        admin.add(party)
        admin.flush()
        admin.add(PartyPerson(party_id=party.id, first_name="staff", last_name=name))
        tenants[name], actors[name] = tenant.id, party
    admin.commit()
    install_permissions(PermissionCatalogue.from_manifests([module]))
    install_audit_actions(AuditActionRegistry.from_manifests([module]))
    WordingRegistry.from_manifests([module])  # the declarations are coherent
    numbers = iter(range(1, 10_000))
    install_customer_ports(
        CustomerPorts(
            entities=EntityTable([CUSTOMER_KIND_SPEC]),
            next_number=lambda db, scope, key: f"C-{next(numbers):05d}",
            relations=lambda db, scope, account_id, viewer: (),
        )
    )
    built = World(admin, app_engine, tenants, actors)
    for name, count in (("a", 12), ("b", 3)):
        session = built.session(name)
        for n in range(count):
            result = commands.open_customer(
                session,
                scope=TenantScope(tenants[name]),
                actor_party_id=actors[name].id,
                command=OpenPersonAccount(
                    f"{name}{n:02d}", "Person", "home" if n % 2 else "biz", None
                ),
            )
            built.ids[name].append(result.account.id)
        session.commit()
        session.close()
    try:
        yield built
    finally:
        reset_customer_ports()
        install_permissions(PermissionCatalogue([]))
        admin.close()
        app_engine.dispose()
        admin_engine.dispose()


def test_one_reader_the_page_the_count_the_ids_and_the_rows_agree(world: World) -> None:
    session = world.session("a")
    ctx = world.ctx(session, "a")
    query = world.query()
    assert READER.count(ctx, query) == 12
    page = READER.page(ctx, query)
    assert len(page) == 12
    assert set(READER.ids(ctx, query, limit=100)) == {r["id"] for r in page}
    assert len(READER.rows(ctx, query, limit=100)) == 12
    # newest first is the default direction of the date sort
    assert [r["created_at"] for r in page] == sorted(
        (r["created_at"] for r in page), reverse=True
    )
    session.close()


def test_filters_search_and_sort_apply_to_every_method(world: World) -> None:
    session = world.session("a")
    ctx = world.ctx(session, "a")
    searched = world.query(search="a03")
    assert READER.count(ctx, searched) == 1
    assert [r["name"]["label"] for r in READER.page(ctx, searched)] == ["a03 Person"]
    by_name = world.query(sort_by="name", sort_dir="asc")
    names = [r["name"]["label"] for r in READER.rows(ctx, by_name, limit=100)]
    assert names == sorted(names, key=str.lower)
    segment = world.query(filters={"segment": "home"})
    assert READER.count(ctx, segment) == len(READER.ids(ctx, segment, limit=100)) == 6
    session.close()


def test_another_tenants_customers_are_absent_everywhere(world: World) -> None:
    session = world.session("a")
    ctx = world.ctx(session, "a")
    theirs = [str(i) for i in world.ids["b"]]
    assert READER.records(ctx, theirs) == {}
    assert set(READER.ids(ctx, world.query(), limit=100)).isdisjoint(theirs)
    session.close()
    other = world.session("b")
    assert READER.count(world.ctx(other, "b"), world.query()) == 3
    other.close()


def test_a_status_action_is_governed_audited_and_refuses_a_stale_status(
    world: World,
) -> None:
    session = world.session("a")
    target = str(world.ids["a"][0])
    record = READER.records(world.ctx(session, "a"), [target])[target]
    version = record["version"]
    actions = {a.code: a for a in LIST_SPEC.actions}
    assert actions["active"].applies(record) and actions["closed"].applies(record)
    assert not actions["suspended"].applies(record)  # a prospect is not suspended
    run_action(
        world.ctx(session, "a"), LIST_SPEC, "active", target, {}, version, key="k1"
    )
    session.commit()
    after = READER.records(world.ctx(session, "a"), [target])[target]
    assert after["status_code"] == AccountStatus.ACTIVE.value
    assert after["version"] != version and len(after["version"]) == 16
    with pytest.raises(RecordChanged):  # the person still saw the old customer
        run_action(
            world.ctx(session, "a"),
            LIST_SPEC,
            "suspended",
            target,
            {},
            version,
            key="k2",
        )
    for gone in (str(uuid.uuid4()), "not-a-uuid"):
        with pytest.raises(ActionNotFound):
            run_action(
                world.ctx(session, "a"),
                LIST_SPEC,
                "suspended",
                gone,
                {},
                version,
                key="k3",
            )
    session.commit()
    audit = world.admin.execute(
        text(
            "SELECT count(*) FROM audit_events WHERE tenant_id=:t AND action LIKE 'customers.%status%'"
        ),
        {"t": world.tenants["a"]},
    ).scalar_one()
    assert audit == 1
    session.close()


def test_an_action_cannot_reach_another_tenants_customer(world: World) -> None:
    session = world.session("a")
    theirs = str(world.ids["b"][0])
    with pytest.raises(ActionRefused):
        {a.code: a for a in LIST_SPEC.actions}["active"].command(
            world.ctx(session, "a"), theirs, {}, "new"
        )
    session.close()


def test_one_version_serves_the_list_the_form_and_the_lock(world: World) -> None:
    """The list row, the edit form's version and the locked read are one value;
    editing the profile changes it, so a status action sent from the old list
    is shown as changed."""
    from dotmac_customers import commands as customer_commands
    from dotmac_kernel.cache import TenantScope

    session = world.session("a")
    ctx = world.ctx(session, "a")
    target = str(world.ids["a"][0])
    scope = TenantScope(ctx.tenant_id)
    shown = READER.records(ctx, [target])[target]["version"]
    form = customer_commands.read_customer_version(
        session, scope=scope, account_id=uuid.UUID(target)
    )
    assert shown == form == LIST_SPEC.version.read(ctx, target)
    customer_commands.update_customer_profile(
        session,
        scope=scope,
        actor_party_id=world.actors["a"].id,
        account_id=uuid.UUID(target),
        segment=None,
        notes="called twice",
    )
    session.commit()
    assert READER.records(ctx, [target])[target]["version"] != shown
    with pytest.raises(RecordChanged):  # a status button from the old list
        run_action(ctx, LIST_SPEC, "active", target, {}, shown, key="stale-1")
    session.close()


def test_a_refusal_reaches_a_person_as_a_declared_word(world: World) -> None:
    session = world.session("a")
    ctx = world.ctx(session, "a")
    target = str(world.ids["a"][0])
    version = READER.records(ctx, [target])[target]["version"]
    action = {a.code: a for a in LIST_SPEC.actions}["closed"]
    record = READER.records(ctx, [target])[target]
    run_action(
        ctx,
        LIST_SPEC,
        "closed",
        target,
        {"reason": "left"},
        version,
        key="c1",
        counted=counted_seal(ctx, "closed", target, action.counts(ctx, record)),
    )
    session.commit()
    ctx = world.ctx(session, "a")
    version = READER.records(ctx, [target])[target]["version"]
    with pytest.raises(ActionRefused) as refused:
        run_action(
            ctx,
            LIST_SPEC,
            "edit",
            target,
            {"display_name": "Other name"},
            version,
            key="e1",
        )
    assert refused.value.word.default == "A closed account cannot be renamed"
    assert refused.value.word in action.refusals
    session.close()
