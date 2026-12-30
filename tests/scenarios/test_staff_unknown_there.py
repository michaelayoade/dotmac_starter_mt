"""Who signs in here and is unknown at ERP is said only once ERP's whole staff
list is known to be here: after it was read and a comparison says Same.
Written new, not run.

Stood in: ERP. Its list is read over plain HTTP on this computer; its answer to
the comparison (count and fingerprint of what it holds) arrives at the
integrator's edge. Only the secrets keys are made up.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID

import pytest
from dotmac_connector_app_feed.plugin import PLUGIN, SUMMARY_CAPABILITY
from dotmac_integration import checks, copying, lifecycle
from dotmac_integration.discovery import ConnectorRegistry
from dotmac_integration.planes import installations
from dotmac_integration.spi import QueryResult, QueryStatus
from dotmac_kernel import one_time_links
from dotmac_kernel.resource_api import digest_pairs
from dotmac_kernel.testing.kind_conformance import World
from dotmac_staff_workspace.access import people
from dotmac_staff_workspace.signin import service as signin
from dotmac_staff_workspace.staff_feed import differences, feed
from dotmac_staff_workspace.staff_feed.records import StaffOffer
from sqlalchemy import select

from tests.scenarios.access import (
    ADMIN,
    PASSWORD,
    SIGN_IN_PAGE,
    acting_party,
    addressed,
    mail,
)
from tests.scenarios.journey import Held, act
from tests.scenarios.other_app import keeping, sealing
from tests.scenarios.people import Cast
from tests.scenarios.roles import SETUP

#: The pack gives no role the feed's rights: a Super administrator works it.
BOSS = ("first administrator", "staff")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    with sealing(cast=made):
        yield made
    made.close()


@pytest.mark.journey("J69")
def test_who_is_unknown_there_is_said_once_their_list_is_whole(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    worker, email = addressed(cast, "worker", "staff", held.run)
    contractor, _ = addressed(cast, "contractor", "staff", held.run)
    for person in (worker, contractor):
        with mail() as sent, cast.acting(*ADMIN) as ctx:
            tenant, admin = acting_party(ctx)
            people.send_link(
                ctx.db,
                tenant,
                admin,
                person,
                purpose=one_time_links.INVITATION,
                sign_in_url=SIGN_IN_PAGE,
            )
        ((_, link),) = sent
        with cast.staff("the sign-in page", frozenset()) as ctx:
            tenant, _ = acting_party(ctx)
            assert signin.set_password(ctx.db, tenant, link, PASSWORD)

    def differs() -> set[str]:
        """The administrator's list, as the rows' own ids."""
        with cast.acting(*BOSS) as ctx:
            found = differences.LIST_SPEC.reader.rows(
                ctx, SimpleNamespace(sort_dir="asc"), limit=200
            )
        return {row["id"] for row in found}

    started = (datetime.now(UTC) - timedelta(days=400)).date().isoformat()
    theirs_id, version = f"erp-{held.run[:8]}", 1
    with keeping(cast, held, feed.STAFF.resource, feed.STAFF.code) as (theirs, read):
        theirs.publish(
            (
                theirs_id,
                version,
                {
                    "name": "Made-up Worker",
                    "email": email,
                    "department": "Made-up Support",
                    "standing": "employed",
                    "period": started,
                    "last_day": None,
                },
            )
        )
        read()

    with cast.acting(*BOSS) as ctx:
        offer = ctx.db.scalars(
            select(StaffOffer).where(
                StaffOffer.tenant_id == ctx.tenant_id,
                StaffOffer.other_id == theirs_id,
            )
        ).one()
        held.ids["offer"], installation = str(offer.id), offer.installation_id
        act(
            ctx,
            held,
            f"{key}:link",
            "offer",
            "staff_offer",
            "link",
            values={"user": str(worker)},
        )

    not_whole, unknown = f"{installation}:not_whole", f"{contractor}:unknown"
    before = differs()
    assert not_whole in before and unknown not in before, before

    # ERP also answers comparisons, switched on as on the connection's page
    registry = ConnectorRegistry((PLUGIN,))
    with cast.staff("setup", SETUP) as ctx:
        connection = ctx.db.get(installations(ctx.tenant_id), installation)
        binding = lifecycle.add_binding(
            ctx.db,
            connection,
            registry=registry,
            capability_id=SUMMARY_CAPABILITY,
            actor=ctx.actor_id,
        )
        lifecycle.set_binding_enabled(
            ctx.db,
            connection,
            binding,
            registry=registry,
            enabled=True,
            actor=ctx.actor_id,
        )
        checks.set_answers(
            ctx.db,
            connection,
            offered=[SUMMARY_CAPABILITY],
            chosen=[SUMMARY_CAPABILITY],
            actor_party_id=UUID(ctx.actor_id),
        )

    def compared(erp_holds: list[tuple[str, int]]) -> str:
        """ "Compare", and ERP's answer about what it holds; the page's word."""
        with cast.staff("setup", SETUP) as ctx:
            connection = ctx.db.get(installations(ctx.tenant_id), installation)
            copying.compare(
                ctx.db, connection, feed.STAFF, actor_party_id=UUID(ctx.actor_id)
            )
            asked = ctx.db.scalar(
                select(checks.TenantValueCheck.id).where(
                    checks.TenantValueCheck.tenant_id == ctx.tenant_id,
                    checks.TenantValueCheck.status == checks.WAITING,
                )
            )
            assert checks.take(ctx.db, ctx.tenant_id, asked) is not None
            now = datetime.now(UTC)
            count, digest = digest_pairs(erp_holds)
            checks.finish(
                ctx.db,
                ctx.tenant_id,
                asked,
                QueryResult(
                    QueryStatus.SUCCEEDED,
                    {
                        "settled": True,
                        "from": (now - timedelta(days=1)).isoformat(),
                        "to": now.isoformat(),
                        "count": count,
                        "digest": digest,
                    },
                ),
                expected_name="",
            )
            found = copying.comparison(ctx.db, connection, feed.STAFF)
            assert found is not None
            return found["tone"]

    # ERP holds one that never arrived: the list is not whole, nobody is unknown
    one = (theirs_id, version)
    assert compared([one, (f"{theirs_id}-missed", 1)]) == "warning"
    short = differs()
    assert not_whole in short and unknown not in short, short

    # all it holds is here
    assert compared([one]) == "positive"
    whole = differs()
    assert not_whole not in whole and unknown in whole, whole
    assert f"{worker}:unknown" not in whole, "the linked worker is called unknown"
