# ruff: noqa: F811
"""D-1146 on real PostgreSQL: the list and the search box find a customer by
phone number and e-mail address, through Party's reader, and only for who may
read a contact way."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from dotmac_customers import commands
from dotmac_customers.contracts import OpenPersonAccount
from dotmac_customers.ports import (
    CustomerPorts,
    install_customer_ports,
    reset_customer_ports,
)
from dotmac_customers.presentation import CUSTOMER_KIND_SPEC
from dotmac_customers.screens import search_customers
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.phone_numbers import COUNTRY_CODE
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_party.directory import CLAIMED
from dotmac_party.models import PartyContactPoint
from dotmac_party.reader import WAYS_READ, ContactReader
from dotmac_ui.entities import EntityTable
from dotmac_ui.previews import PreviewViewer
from sqlalchemy import select

from tests.test_customers_isolation import migrated_customers  # noqa: F401
from tests.test_customers_list_pg import PERMS, READER, World, world  # noqa: F401

MAY = PERMS | {WAYS_READ}
PHONE, EMAIL = "08031234567", "ada.obi@example.com"


@pytest.fixture
def held(world: World) -> Iterator[tuple[World, str]]:
    reset_customer_ports()
    install_customer_ports(
        CustomerPorts(
            entities=EntityTable([CUSTOMER_KIND_SPEC]),
            next_number=lambda db, scope, key: "C-90001",
            relations=lambda db, scope, account_id, viewer: (),
            contacts=ContactReader(),
        )
    )
    session = world.session("a")
    upsert_by_key(
        session,
        COUNTRY_CODE.domain,
        COUNTRY_CODE.key,
        "234",
        tenant_id=world.tenants["a"],
    )
    made = commands.open_customer(
        session,
        scope=TenantScope(world.tenants["a"]),
        actor_party_id=world.actors["a"].id,
        command=OpenPersonAccount("Ada", "Obi", None, None, phone=PHONE, email=EMAIL),
    )
    session.commit()
    session.close()
    yield world, str(made.account.id)


def _listed(world: World, words: str, perms: frozenset[str] = MAY) -> list[str]:
    ctx = world.ctx(world.session("a"), "a", perms)
    query = world.query(search=words)
    rows = READER.page(ctx, query)
    assert READER.count(ctx, query) == len(rows)
    return [row["id"] for row in rows]


@pytest.mark.parametrize(
    "words",
    [PHONE, "0803 123 4567", "+234 803 123 4567", "2348031234567", EMAIL.upper()],
)
def test_the_list_finds_by_number_and_address(
    held: tuple[World, str], words: str
) -> None:
    world, account = held
    assert _listed(world, words) == [account]


def test_the_phone_fills_in_for_who_may_read_it(held: tuple[World, str]) -> None:
    world, account = held
    ctx = world.ctx(world.session("a"), "a", MAY)
    assert READER.records(ctx, [account])[account]["phone"].endswith("8031234567")
    without = world.ctx(world.session("a"), "a", PERMS)
    assert READER.records(without, [account])[account]["phone"] == ""


def test_without_the_right_nothing_is_found_by_a_contact(
    held: tuple[World, str],
) -> None:
    world, _account = held
    assert _listed(world, PHONE, PERMS) == []
    assert _listed(world, EMAIL, PERMS) == []


def test_the_search_box_asks_the_same_right(held: tuple[World, str]) -> None:
    world, account = held
    session = world.session("a")
    scope = TenantScope(world.tenants["a"])

    def hits(rights: frozenset[str]) -> list[str]:
        viewer = PreviewViewer(
            principal_id=str(world.actors["a"].id), holds=rights.__contains__
        )
        found = search_customers(session, "0803 123 4567", 5, viewer, scope=scope)
        return [hit.link.id for hit in found]

    assert hits(MAY) == [account]
    assert hits(PERMS) == []


@pytest.mark.parametrize("change", ["claimed", "ended"])
def test_a_claimed_or_ended_way_is_not_searched(
    held: tuple[World, str], change: str
) -> None:
    world, account = held
    session = world.session("a")
    point = session.scalars(
        select(PartyContactPoint).where(PartyContactPoint.channel_type == "email")
    ).one()
    if change == "claimed":
        point.verification_status = CLAIMED
    else:
        point.is_active = False
    session.commit()
    assert _listed(world, EMAIL) == []
    assert _listed(world, PHONE) == [account]


def test_another_organisation_never_finds_it(held: tuple[World, str]) -> None:
    world, _account = held
    ctx = world.ctx(world.session("b"), "b", MAY)
    assert READER.page(ctx, world.query(search=PHONE)) == []
