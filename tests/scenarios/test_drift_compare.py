"""A list copied from another application is compared with it: the other side is
asked for its summary of the period and the answer says same or different.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import UUID

import dotmac_kernel.settings_crypto as sc
import pytest
from dotmac_connector_app_feed.client import KEY_BINDING
from dotmac_connector_app_feed.plugin import (
    KEYS_CAPABILITY,
    PLUGIN,
    SUMMARY_CAPABILITY,
)
from dotmac_integration import checks, copying, flows
from dotmac_integration.differences import DIFFERENCES_LIST, ask_where_differs
from dotmac_integration.discovery import ConnectorRegistry
from dotmac_integration.spi import QueryResult, QueryStatus
from dotmac_kernel.resource_api import digest_pairs
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import select

from tests.scenarios.people import Cast
from tests.scenarios.roles import SETUP
from tests.scenarios.test_online_payment import _connect
from tests.test_integration_organisation_pg import _activate, _key


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    key = _key("ak-drift")  # a made-up app key, to seal the read key
    sc.install_app_keys([key])
    _activate(database["super"], key.key_id)
    yield made
    sc.clear_app_keys()
    made.close()


def _answer(count: int) -> dict[str, object]:
    now = datetime.now(UTC)
    return {
        "settled": True,
        "from": (now - timedelta(days=1)).isoformat(),
        "to": now.isoformat(),
        "count": count,
        "digest": digest_pairs([])[1],
    }


@pytest.mark.journey("J82")
def test_a_copied_list_is_compared_with_its_source(cast: Cast) -> None:
    registry = ConnectorRegistry((PLUGIN,))
    given = {
        "address": "192.0.2.10",
        "port": "443",
        "source_application": "made_up_app",
    }
    [flow] = [f for f in flows.flows_of("app_feed", given) if f.code == "daily_totals"]
    with cast.staff("setup", SETUP) as ctx:
        connection, _ = _connect(
            ctx,
            registry,
            "app_feed",
            given=given,
            passwords={KEY_BINDING: "made-up-read-" + "key"},
            wanted=(SUMMARY_CAPABILITY, KEYS_CAPABILITY),
        )
        checks.set_answers(
            ctx.db,
            connection,
            offered=[SUMMARY_CAPABILITY],
            chosen=[SUMMARY_CAPABILITY],
            actor_party_id=UUID(ctx.actor_id),
        )

    # nothing was copied here: none there is the same, one there is a difference
    for count, tone in ((0, "positive"), (1, "warning")):
        with cast.staff("setup", SETUP) as ctx:
            copying.compare(ctx.db, connection, flow, actor_party_id=UUID(ctx.actor_id))
            assert copying.comparison(ctx.db, connection, flow)["label"] == "Comparing"
            asked = ctx.db.scalar(
                select(checks.TenantValueCheck.id).where(
                    checks.TenantValueCheck.tenant_id == ctx.tenant_id,
                    checks.TenantValueCheck.status == checks.WAITING,
                )
            )
            assert checks.take(ctx.db, ctx.tenant_id, asked) is not None
            checks.finish(
                ctx.db,
                ctx.tenant_id,
                asked,
                QueryResult(QueryStatus.SUCCEEDED, _answer(count)),
                expected_name="",
            )
            found = copying.comparison(ctx.db, connection, flow)
            assert found is not None and found["tone"] == tone, found
    # the difference is named record by record
    record = {"id": "theirs-1", "version": 1, "deleted": False}
    with cast.staff("setup", SETUP) as ctx:
        assert ask_where_differs(ctx.db, ctx.tenant_id) == 1
        asked = ctx.db.scalar(
            select(checks.TenantValueCheck.id).where(
                checks.TenantValueCheck.tenant_id == ctx.tenant_id,
                checks.TenantValueCheck.status == checks.WAITING,
            )
        )
        assert checks.take(ctx.db, ctx.tenant_id, asked) is not None
        answer = {"resource": flow.resource, "records": [record], "complete": True}
        checks.finish(
            ctx.db,
            ctx.tenant_id,
            asked,
            QueryResult(QueryStatus.SUCCEEDED, answer),
            expected_name="",
        )
        [row] = DIFFERENCES_LIST.reader.rows(ctx, None, limit=10)
        assert (row["record"], row["what"]) == ("theirs-1", "Not here")
