"""The Customer record on real PostgreSQL: it is a coherent declaration, one
loader path serves it, and its history is the audit trail read back, for this
tenant and this customer only."""

from __future__ import annotations

import uuid
from dataclasses import replace

import pytest
from dotmac_customers import commands
from dotmac_customers.contracts import AccountStatus, OpenPersonAccount
from dotmac_customers.lists import CATALOGUE, LIST_SPEC
from dotmac_customers.manifest import module
from dotmac_customers.records import (
    CUSTOMER_RECORD,
    FACTS_CATALOGUE,
    customer_entries,
    find_customers,
)
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.lists import validate_lists
from dotmac_kernel.permissions import PermissionCatalogue
from dotmac_kernel.records import RecordRegistry, RecordSpecError, validate_records
from dotmac_kernel.wording import WordingRegistry

from tests.test_customers_isolation import migrated_customers  # noqa: F401
from tests.test_customers_list_pg import World, world  # noqa: F401


def _registry() -> RecordRegistry:
    declared = replace(
        module,
        records=(CUSTOMER_RECORD,),
        column_catalogues=(CATALOGUE, FACTS_CATALOGUE),
    )
    ms = (declared,)
    permissions = PermissionCatalogue.from_manifests(ms)
    catalogues = WordingRegistry.from_manifests(ms).catalogue_map()
    lists = validate_lists(ms, permissions=permissions, catalogues=catalogues)
    return validate_records(
        ms, lists=lists, permissions=permissions, catalogues=catalogues
    )


def test_the_customer_record_is_a_coherent_declaration() -> None:
    registry = _registry()
    assert registry.kinds() == ("customer",)
    assert registry.left_out == ()
    preview = [c for c in FACTS_CATALOGUE.columns if c.priority == 1]
    assert 1 <= len(preview) <= 8
    # long text never reaches a preview, and the page title is not optional
    assert next(c for c in FACTS_CATALOGUE.columns if c.key == "notes").priority == 3
    assert next(c for c in FACTS_CATALOGUE.columns if c.key == "name").required


def test_a_misspelt_title_stops_the_start() -> None:
    bad = replace(CUSTOMER_RECORD, title="nme")
    declared = replace(
        module, records=(bad,), column_catalogues=(CATALOGUE, FACTS_CATALOGUE)
    )
    ms = (declared,)
    permissions = PermissionCatalogue.from_manifests(ms)
    catalogues = WordingRegistry.from_manifests(ms).catalogue_map()
    lists = validate_lists(ms, permissions=permissions, catalogues=catalogues)
    with pytest.raises(RecordSpecError):
        validate_records(
            ms, lists=lists, permissions=permissions, catalogues=catalogues
        )


def test_the_record_loads_through_the_list_reader_for_its_own_tenant(
    world: World,  # noqa: F811
) -> None:
    registry = _registry()
    session = world.session("a")
    ctx = world.ctx(session, "a")
    mine = str(world.ids["a"][0])
    found = registry.load(ctx, "customer", mine)
    assert found is not None and found["id"] == mine
    assert found["version"] == LIST_SPEC.version.read(ctx, mine)
    theirs = str(world.ids["b"][0])
    assert registry.load(ctx, "customer", theirs) is None
    assert registry.load(ctx, "customer", "not-a-uuid") is None
    assert (
        registry.load(world.ctx(session, "a", perms=frozenset()), "customer", mine)
        is None
    )
    session.close()


def test_the_history_reads_back_what_the_commands_wrote(world: World) -> None:  # noqa: F811
    session = world.session("a")
    ctx = world.ctx(session, "a")
    scope = TenantScope(ctx.tenant_id)
    target = world.ids["a"][1]
    actor = world.actors["a"].id
    commands.change_customer_status(
        session,
        scope=scope,
        actor_party_id=actor,
        account_id=target,
        target=AccountStatus.ACTIVE,
    )
    session.commit()  # each change is its own request, so its own time
    commands.update_customer_profile(
        session,
        scope=scope,
        actor_party_id=actor,
        account_id=target,
        segment="VIP",
        notes="private words about the customer",
    )
    session.commit()
    entries = customer_entries(ctx, str(target), limit=10, offset=0)
    badges = [e.badge for e in entries]
    assert badges == ["Profile updated", "Status changed", "Customer opened"]
    assert [e.when for e in entries] == sorted((e.when for e in entries), reverse=True)
    status = entries[1]
    assert "Prospect" in status.text and "Active" in status.text
    # the notes themselves never enter the history, only that they changed
    assert "private words" not in " ".join(e.text for e in entries)
    assert "Notes changed" in entries[0].text
    # paged
    assert [e.badge for e in customer_entries(ctx, str(target), limit=1, offset=1)] == [
        "Status changed"
    ]
    session.close()


def test_the_history_is_this_customers_and_this_tenants_and_needs_read(
    world: World,  # noqa: F811
) -> None:
    session = world.session("a")
    ctx = world.ctx(session, "a")
    first, second = str(world.ids["a"][0]), str(world.ids["a"][1])
    assert len(customer_entries(ctx, first, limit=10, offset=0)) == 1
    assert customer_entries(ctx, str(world.ids["b"][0]), limit=10, offset=0) == ()
    assert customer_entries(ctx, str(uuid.uuid4()), limit=10, offset=0) == ()
    assert customer_entries(ctx, "nope", limit=10, offset=0) == ()
    nobody = world.ctx(session, "a", perms=frozenset())
    assert customer_entries(nobody, second, limit=10, offset=0) == ()
    session.close()


def test_search_finds_by_number_and_name_and_only_for_a_reader(world: World) -> None:  # noqa: F811
    session = world.session("a")
    ctx = world.ctx(session, "a")
    hits = find_customers(ctx, "a03", 5)
    assert [h.label for h in hits] == ["a03 Person"] and hits[0].kind == "customer"
    assert find_customers(ctx, "b00", 5) == ()  # another tenant's customer
    assert find_customers(world.ctx(session, "a", perms=frozenset()), "a03", 5) == ()
    session.close()


def test_opening_a_customer_says_its_number(world: World) -> None:  # noqa: F811
    session = world.session("a")
    ctx = world.ctx(session, "a")
    opened = commands.open_customer(
        session,
        scope=TenantScope(ctx.tenant_id),
        actor_party_id=world.actors["a"].id,
        command=OpenPersonAccount(first_name="Numbered", last_name="Person"),
    ).account
    session.commit()
    (entry,) = customer_entries(ctx, str(opened.id), limit=10, offset=0)
    assert opened.account_number and entry.text == opened.account_number
    session.close()
