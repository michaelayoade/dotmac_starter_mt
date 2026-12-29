"""Addresses from the range to the router: a fixed address and an IPv6 range are
given to a customer's service and reach the sign-in server, how much of a range
is used is read, an extra block is routed to it, what the daily check finds is
repaired, an address is given by hand and taken back, and ranges come in from a
file.

The ranges are entered on their page, naming a site entered on its page. Two
addresses with no main one are what an earlier system would leave. The sign-in
server is a stand-in. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest
import sqlalchemy as sa
from dotmac_connector_freeradius.database import SqlAlchemyRadiusDb
from dotmac_connector_freeradius.render import (
    Claim,
    RenderConfig,
    render_projection,
)
from dotmac_files import LocalDiskStorageProvider
from dotmac_imports import host, pages, tasks
from dotmac_imports.access import ImportCaller
from dotmac_imports.contracts import ImportMode
from dotmac_imports.kinds import get_kind
from dotmac_imports.models import ImportRun
from dotmac_imports.values import Formats
from dotmac_ipam.contracts import (
    AddressFamily,
    AssignAddress,
    PoolPurpose,
)
from dotmac_ipam.fullness import fullness
from dotmac_ipam.models import IpDifference
from dotmac_ipam.service import assign_address
from dotmac_kernel.audit_record import job_run
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.list_action import ActionForbidden
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.person_now import person_now
from dotmac_kernel.signed_in import STAFF
from dotmac_kernel.testing.commands import planted, tenant_session
from dotmac_kernel.testing.kind_conformance import World
from dotmac_services.models import ServiceInstance
from sqlalchemy import select

from tests.scenarios.equipment import StandIn, on, run, sends_to
from tests.scenarios.internet_service import (
    another_service,
    internet_service,
    login_of,
)
from tests.scenarios.journey import Held, act, carry_out, kind, make
from tests.scenarios.people import Cast, pressable

OPERATOR = ("operator", "network_operator")
ADMIN = ("administrator", "admin")
#: Real grants, read from the database by the import page and by its runner.
BOSS = ("first administrator", "staff")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _range(cast: Cast, held: Held, name: str, cidr: str, family: str) -> None:
    """A range for customers, by the ranges page's own create action (D-594)."""
    with cast.acting(*OPERATOR) as ctx:
        make(
            ctx,
            held,
            f"walk:{held.run}:range:{name}",
            name,
            "ip_range",
            given={
                "name": f"Made-up {name} {held.run[:6]}",
                "cidr": cidr,
                "purpose": PoolPurpose.CUSTOMER.value,
                "ip_version": AddressFamily(family).value,
                "site_ref": held.ids["site"],
                "gateway": "",
                "notes": "",
            },
        )


def _a_stand_in_answers_the_router(said: dict, tmp_path: Path) -> None:
    """The connector writes what is wished into a made-up sign-in database, and
    a stand-in, here only, answers an access request from those rows."""
    engine = sa.create_engine(f"sqlite:///{tmp_path}/radius.db")
    with engine.begin() as connection:
        for statement in _SIGN_IN_TABLES:
            connection.execute(sa.text(statement))
    server = SqlAlchemyRadiusDb(engine)
    attributes = [
        {"key": key, "value": str(value)}
        for key, several in said.items()
        for value in (several if isinstance(several, list) else [several])
    ]
    attributes += [] if "rate_limit" in said else [_SPEED]
    rendered = render_projection(
        {
            "username": "walk@made-up",
            "desired_state": "enabled",
            "policy_code": "active",
            "attributes": attributes,
        },
        config=RenderConfig(),
        cleartext_secret="made-up-password",
    )
    server.apply_projection(
        usernames=["walk@made-up"],
        rendered=rendered,
        lock_key="walk",
        claim=Claim(
            login_id="walk", key="made-up", connection="c1", unmarked_free=True
        ),
    )

    def answer(username: str, password: str) -> dict[str, str] | None:
        check, reply, _ = server.read_projection(username)
        if not any(
            row["attribute"] == "Cleartext-Password" and row["value"] == password
            for row in check
        ):
            return None  # Access-Reject
        return {row["attribute"]: row["value"] for row in reply}

    assert answer("walk@made-up", "another") is None
    accepted = answer("walk@made-up", "made-up-password")
    assert accepted is not None, "the router is refused"
    assert accepted["Framed-IP-Address"] == said["framed_ipv4_address"]
    assert accepted["Delegated-IPv6-Prefix"] == said["delegated_ipv6_prefix"]


_SPEED = {"key": "rate_limit", "value": "10000k/10000k"}
_SIGN_IN_TABLES = (
    "CREATE TABLE radcheck (username TEXT, attribute TEXT, op TEXT, value TEXT)",
    "CREATE TABLE radreply (username TEXT, attribute TEXT, op TEXT, value TEXT)",
    "CREATE TABLE radusergroup (username TEXT, groupname TEXT, priority INTEGER)",
    "CREATE TABLE radacct (radacctid INTEGER PRIMARY KEY, acctsessionid TEXT, "
    "acctuniqueid TEXT, username TEXT, nasipaddress TEXT, acctstarttime TEXT, "
    "acctupdatetime TEXT, acctstoptime TEXT, acctsessiontime INTEGER, "
    "acctinputoctets INTEGER, acctoutputoctets INTEGER, acctterminatecause TEXT)",
    "CREATE TABLE radpostauth (id INTEGER, username TEXT, reply TEXT, "
    "authdate TEXT, nasipaddress TEXT)",
    "CREATE TABLE nas (nasname TEXT, shortname TEXT, secret TEXT)",
    "CREATE TABLE dotmac_login_owner (username TEXT PRIMARY KEY, owner TEXT, "
    "login_id TEXT, row_mac TEXT)",
)


@pytest.mark.journey("J27")
def test_addresses_from_the_range_to_the_router(cast: Cast, tmp_path: Path) -> None:
    held = Held()
    key = f"walk:{held.run}"
    far = StandIn()
    sends_to(cast, held, key, "radius-1")
    service = internet_service(cast, held, key)
    with cast.acting(*OPERATOR) as ctx:
        make(
            ctx,
            held,
            f"{key}:site",
            "site",
            "network_site",
            given={
                "code": f"s-{held.run[:8]}",
                "name": "Made-up mast",
                "site_kind": "pop",
            },
        )
    _range(cast, held, "v4", "198.51.100.0/28", "ipv4")
    _range(cast, held, "v6", "2001:db8:10::/48", "ipv6")

    # both are given to the service, and reach the sign-in server
    # customer service gives no address
    with (
        pytest.raises(ActionForbidden, match=r"^give_address$"),
        cast.acting("agent", "agent") as ctx,
    ):
        carry_out(
            ctx,
            ServiceInstance,
            "give_address",
            service,
            key=f"{key}:agent",
            values={"range": held.ids["v4"]},
        )
    for action, name in (("give_address", "v4"), ("give_prefix", "v6")):
        with cast.acting(*OPERATOR) as ctx:
            carry_out(
                ctx,
                ServiceInstance,
                action,
                service,
                key=f"{key}:{action}",
                values={"range": held.ids[name]},
            )
    with cast.acting(*ADMIN) as ctx:
        row = ctx.db.get(ServiceInstance, service)
        address, prefix = row.fixed_address, row.delegated_range
        assert address and address.startswith("198.51.100."), address
        assert prefix and prefix.startswith("2001:db8:10:"), prefix
        username = login_of(ctx, service).username
        # how much of each range is used: the figure the ranges list shows
        pools = [UUID(held.ids[name]) for name in ("v4", "v6")]
        used = fullness(ctx.db, TenantScope(ctx.tenant_id), pools, None)
        assert all(used[pool].startswith("1 of ") for pool in pools), used

    # an extra block is routed to it: the administrator's, not the operator's
    block = {"holder": str(service), "cidr": "203.0.113.0/29", "metric": "1"}
    # the operator only reads blocks
    with (
        pytest.raises(ActionForbidden, match=r"^create$"),
        cast.acting(*OPERATOR) as ctx,
    ):
        make(ctx, held, f"{key}:refused", "refused", "routed_block", given=block)
    with cast.acting(*ADMIN) as ctx:
        make(ctx, held, f"{key}:block", "block", "routed_block", given=block)
    cast.run_job("services", "run_services")
    run(cast, far)
    sent = far.logins(username)
    assert sent and on(sent[-1]), "nothing reached the sign-in server"
    told = {(one["key"], one["value"]) for one in sent[-1]["attributes"]}
    assert ("framed_ipv4_address", address) in told, told
    assert ("delegated_ipv6_prefix", prefix) in told, told
    assert ("framed_route", "203.0.113.0/29 1") in told, told
    said = dict(told)
    _a_stand_in_answers_the_router(said, tmp_path)

    # the daily check lists what is wrong; a person presses Repair
    second = another_service(cast, held, f"{key}:second")
    customer = UUID(held.ids["customer"])
    with cast.acting(*OPERATOR) as ctx:
        for last in ("9", "10"):
            assign_address(
                ctx.db,
                tenant_id=ctx.tenant_id,
                command=AssignAddress(
                    f"198.51.100.{last}",
                    second,
                    customer,
                    pool_id=UUID(held.ids["v4"]),
                    mark_primary=False,
                ),
            )
    cast.run_job("ipam", "ip_address_differences")
    with cast.acting(*OPERATOR) as ctx:
        (found,) = ctx.db.scalars(select(IpDifference)).all()
        assert found.kind == "primary_ambiguous" and found.repair, found.detail
        held.ids["difference"] = str(found.id)
    # the button asks to change addresses, which the administrator may not
    with (
        pytest.raises(ActionForbidden),
        cast.acting(*ADMIN) as ctx,
    ):
        carry_out(
            ctx,
            IpDifference,
            "repair",
            UUID(held.ids["difference"]),
            key=f"{key}:repair:refused",
        )
    with cast.acting(*OPERATOR) as ctx:
        still = ctx.db.scalars(select(IpDifference.id)).all()
        assert [str(one) for one in still] == [held.ids["difference"]], still
    with cast.acting(*OPERATOR) as ctx:
        carry_out(
            ctx,
            IpDifference,
            "repair",
            UUID(held.ids["difference"]),
            key=f"{key}:repair",
        )
    cast.run_job("ipam", "ip_address_differences")
    with cast.acting(*ADMIN) as ctx:
        assert not ctx.db.scalars(select(IpDifference)).all(), "still wrong"

    # an address taken back on the address list, and not twice
    with cast.acting(*OPERATOR) as ctx:
        addresses = kind("ip_address").model
        held.ids["address"] = str(
            ctx.db.scalars(
                select(addresses.id).where(addresses.address == "198.51.100.10")
            ).one()
        )
        assert "take_back" in pressable(ctx, "ip_address", held.ids["address"])
    with cast.acting(*OPERATOR) as ctx:
        act(
            ctx,
            held,
            f"{key}:back",
            "address",
            "ip_address",
            "take_back",
            values={"why": "Not needed"},
        )
    with (
        pytest.raises(ActionRefused) as said,
        cast.acting(*OPERATOR) as ctx,
    ):
        act(
            ctx,
            held,
            f"{key}:back:twice",
            "address",
            "ip_address",
            "take_back",
            values={"why": "Pressed twice"},
        )
    assert said.value.word.default == "This address is given to nobody."

    # the service's own addresses are taken back together
    with cast.acting(*OPERATOR) as ctx:
        carry_out(
            ctx,
            ServiceInstance,
            "take_address",
            service,
            key=f"{key}:take",
            values={"why": "No longer fixed"},
        )
    cast.run_job("services", "run_services")
    run(cast, far, timedelta(minutes=1))
    told = {one["key"] for one in far.logins(username)[-1]["attributes"]}
    assert not told & {"framed_ipv4_address", "delegated_ipv6_prefix"}, told

    _ranges_from_a_file(cast, held, tmp_path)


def _ranges_from_a_file(cast: Cast, held: Held, tmp_path: Path) -> None:
    """Two ranges sent as a file on the import page: matched, tried, applied."""
    folder = LocalDiskStorageProvider(tmp_path / "files")
    me = cast.hired(*BOSS)
    declared = get_kind(kind("ip_range").code)
    sessions = SimpleNamespace(
        transaction=lambda: tenant_session(cast.engine, cast.organisation)
    )

    def at(ctx: ListContext) -> pages.Person:
        return pages.Person(
            ctx.db,
            host.the_host(),
            ImportCaller(ctx.tenant_id, me, partial(person_now, audience=STAFF)),
            "Made-up importer",
        )

    def worker(run_id: UUID) -> None:
        with job_run("imports.advance"):
            tasks.advance(
                sessions,
                tasks.RunArgs(run_id=run_id),
                SimpleNamespace(tenant_id=cast.organisation),
            )

    names = [f"Made-up {word} {held.run[:6]}" for word in ("east", "west")]
    data = "\n".join(
        (
            "Range name,Block,Use for,Kind",
            f"{names[0]},192.0.2.0/28,management,ipv4",
            f"{names[1]},192.0.2.16/28,management,ipv4",
        )
    )
    pairs = {
        "Range name": "name",
        "Block": "cidr",
        "Use for": "purpose",
        "Kind": "ip_version",
    }
    with planted(host, "application_storage", lambda: folder):
        with cast.acting(*BOSS) as ctx:
            begun = pages.begin(
                at(ctx),
                kind_code=declared.code,
                upload=pages.Upload("ranges.csv", data.encode() + b"\n"),
                mode=ImportMode.ALL_OR_NOTHING.value,
                sheet="",
                heading_row=1,
                formats=Formats("iso", "point"),
                choices={},
            )
        with cast.acting(*BOSS) as ctx:
            trial = pages.match(
                at(ctx), begun.run_id, pairs=pairs, apostrophe=""
            ).run_id
        worker(trial)
        with cast.acting(*BOSS) as ctx:
            run_ = ctx.db.get(ImportRun, trial)
            assert run_.status == "dry_run_ready" and run_.ok_rows == 2, run_.status
        with cast.acting(*BOSS) as ctx:
            applied = pages.import_checked(at(ctx), trial)
        worker(applied)
    with cast.acting(*ADMIN) as ctx:
        ranges = kind("ip_range").model
        taken = ctx.db.scalars(select(ranges.cidr).where(ranges.name.in_(names))).all()
        assert sorted(taken) == ["192.0.2.0/28", "192.0.2.16/28"], taken
