"""P6: a connection that went quiet is listed as off, and its customer is told
once, only after an administrator switched the message on. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from dotmac_customers.models import CustomerAccount
from dotmac_customers.offline import CustomerOffline
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from dotmac_network_access.contracts import RecordAccounting
from dotmac_network_access.service import record_accounting
from dotmac_template_studio.models import NoticeMessage
from sqlalchemy import select

from tests.scenarios.journey import Held, act, carry_out, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import NETWORK, SERVICE_DESK
from tests.scenarios.running import paying_customer


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("P6")
def test_a_customer_who_went_offline_is_listed_and_told(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    service = paying_customer(cast, held, key)
    with cast.staff("customer care", {"customers.read", "customers.manage"}) as ctx:
        carry_out(
            ctx,
            CustomerAccount,
            "activate",
            UUID(held.ids["customer"]),
            key=f"{key}:on",
        )
    with cast.staff("service desk", SERVICE_DESK) as ctx:
        act(
            ctx,
            held,
            f"{key}:installed",
            "service",
            "service",
            "installed",
            values={"why": "Installed by our technician"},
        )
    username = f"walk-{held.run[:8]}"
    with cast.staff("network", NETWORK) as ctx:
        make(
            ctx,
            held,
            f"{key}:login",
            "login",
            "access_login",
            given={"service_ref": str(service), "username": username},
        )

    # what the access server reports, the one outside connection
    now = datetime.now(UTC)
    gone = now - timedelta(days=2)

    def said(subject: str, number: str, kind: str, at: datetime) -> None:
        with cast.staff("collector", frozenset()) as ctx:
            record_accounting(
                ctx.db,
                tenant_id=ctx.tenant_id,
                command=RecordAccounting(
                    subject,
                    "nas-a",
                    f"{held.run[:8]}-{number}",
                    kind,
                    10,
                    20,
                    60,
                    "walk",
                    at,
                    f"{held.run}:{number}:{kind}",
                ),
            )

    said(username, "gone", "start", gone - timedelta(hours=1))
    said(username, "gone", "stop", gone)
    # somebody else still on: the server is heard, so silence means off
    said("another-login", "on", "start", now)

    def told() -> list[tuple[str, str]]:
        with cast.staff("care reading", {"customers.read"}) as ctx:
            return [
                (row.dedupe_key, row.channel)
                for row in ctx.db.scalars(
                    select(NoticeMessage).where(
                        NoticeMessage.tenant_id == ctx.tenant_id,
                        NoticeMessage.notice_code == "customers.offline",
                    )
                )
            ]

    cast.run_job("customers", "customers.offline")
    with cast.staff("agent", {"customers.read", "customers.offline.read"}) as ctx:
        (off,) = ctx.db.scalars(
            select(CustomerOffline).where(CustomerOffline.tenant_id == ctx.tenant_id)
        ).all()
        assert off.service_id == service, "another service is listed"
        assert str(off.account_id) == held.ids["customer"]
        assert abs(off.since - gone) < timedelta(seconds=1)
    assert not told(), "sent while the message is switched off"

    with cast.staff("administrator", {"customers.read"}) as ctx:
        upsert_by_key(
            ctx.db,
            "customers",
            "offline_message_on",
            "true",
            tenant_id=ctx.tenant_id,
        )
    cast.run_job("customers", "customers.offline")
    first = told()
    assert first, "the customer is not told"
    cast.run_job("customers", "customers.offline")
    assert told() == first, "told again within the same period"
