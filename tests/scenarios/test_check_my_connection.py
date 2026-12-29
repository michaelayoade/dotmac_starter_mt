"""Check my connection: the desk asks what is on record for a line, and, once the
company allows it, the customer reads the same in plain words on the service's
page in their portal. Nothing is asked of equipment. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_customers.models import CustomerAccount
from dotmac_kernel.action_preview import work_out
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from dotmac_services.pages import _connection_now

from tests.scenarios.internet_service import internet_service
from tests.scenarios.journey import Held, kind
from tests.scenarios.people import Cast, pressable
from tests.scenarios.portal_person import page_of
from tests.scenarios.roles import SERVICE_DESK, SETUP

PLAIN = "Check my connection"


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J31")
def test_the_line_is_checked_by_the_desk_and_by_the_customer(cast: Cast) -> None:
    held = Held()
    service = internet_service(cast, held, f"walk:{held.run}")
    code = kind("service").code
    with cast.staff("service desk", SERVICE_DESK) as ctx:
        party = ctx.db.get(CustomerAccount, UUID(held.ids["customer"])).party_id
        assert "check_connection" in pressable(ctx, "service", service)
        answer = work_out(ctx, _connection_now, str(service), {})
        assert answer.rows, "the desk is told nothing"

    with cast.outside("customer", party) as ctx:
        assert PLAIN not in page_of(ctx, code, service), "shown before allowed"
    with cast.staff("setup", SETUP) as ctx:
        upsert_by_key(
            ctx.db,
            SettingDomain("services"),
            "connection.show_customer",
            "true",
            tenant_id=ctx.tenant_id,
        )
    with cast.outside("customer", party) as ctx:
        page = page_of(ctx, code, service)
        assert PLAIN in page, "allowed, and not shown"
