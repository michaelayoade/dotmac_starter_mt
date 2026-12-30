"""An alert that climbs while nobody answers: who is told, and after how long,
is set as the escalation page saves it; a laptop is reported faulty; the first
is told, then the next; who takes it stops the climbing; the repair ends it.

Who manages policies is switched on in this walk. The passing of hours is a
stand-in: the telling job's own function is told it is later. No mail leaves.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from uuid import UUID

import pytest
from dotmac_assets.models import Asset
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.testing.kind_conformance import World
from dotmac_operational_escalations.contracts import (
    DraftPolicyVersion,
    EscalationStatus,
    Level,
    SavePolicy,
)
from dotmac_operational_escalations.models import EscalationInstance
from dotmac_operational_escalations.service import (
    activate_policy_version,
    draft_policy_version,
    reactivate_policy,
    save_policy,
)
from dotmac_operational_escalations.telling import tell
from dotmac_operational_escalations.web import MANAGE
from sqlalchemy import select

from tests.scenarios.journey import Held, carry_out, make
from tests.scenarios.people import Cast, sees

_ASSETS = frozenset({"assets.asset.read", "assets.asset.change", "assets.asset.use"})
_ANSWER = frozenset(
    {
        "operational_escalations.escalation.read",
        "operational_escalations.escalation.change",
    }
)


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J59")
def test_an_alert_climbs_until_somebody_has_it(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    first, second = cast.person("first answerer"), cast.person("second answerer")
    with cast.staff("setup", frozenset({MANAGE})) as ctx:
        scope = TenantScope(ctx.tenant_id)
        # what the escalation page saves for "Asset: report_faulty"
        policy = save_policy(
            ctx.db,
            scope=scope,
            command=SavePolicy(
                "asset.report_faulty",
                "Asset: report_faulty",
                "asset",
                "report_faulty",
            ),
            expected_version=None,
        )
        version = draft_policy_version(
            ctx.db,
            scope=scope,
            command=DraftPolicyVersion(
                policy_id=policy,
                level=1,
                channels=("notice",),
                unresolved_after_seconds=3600,
                levels=(
                    Level(1, people=(str(first),)),
                    Level(2, people=(str(second),)),
                ),
                repeat_hours=24,
                after_taken=False,
                clock="always",
            ),
        )
        activate_policy_version(ctx.db, scope=scope, version_id=version.id)
        reactivate_policy(ctx.db, scope=scope, policy_id=policy)

    with cast.staff("assets", _ASSETS) as ctx:
        make(
            ctx,
            held,
            f"{key}:asset",
            "asset",
            "asset",
            given={"name": "Made-up laptop", "serial_number": held.run[:10]},
        )
    asset = UUID(held.ids["asset"])
    with cast.staff("assets", _ASSETS) as ctx:
        carry_out(
            ctx, Asset, "report_faulty", asset, key=f"{key}:faulty", reason="Broken"
        )

    def case(ctx) -> EscalationInstance:  # type: ignore[no-untyped-def]
        return ctx.db.scalars(
            select(EscalationInstance)
            .where(
                EscalationInstance.tenant_id == ctx.tenant_id,
                EscalationInstance.subject_reference == str(asset),
            )
            .execution_options(populate_existing=True)
        ).one()

    def after(hours: float) -> dict[str, int]:
        with cast.staff("telling job", frozenset()) as ctx:
            later = ctx.now + timedelta(hours=hours)
            return tell(ctx.db, tenant_id=ctx.tenant_id, now=later)

    assert after(0.5)["told"] == 0, "told before it was due"
    assert after(1.1)["told"] == 1, "nobody told of a case waiting an hour"
    with cast.staff("answerer", _ANSWER) as ctx:
        assert case(ctx).told_level == 1
    assert after(2.1)["told"] == 1, "it did not climb"
    with cast.staff("answerer", _ANSWER) as ctx:
        row = case(ctx)
        assert row.told_level == 2, "the second level was not told"
        held.ids["case"] = str(row.id)
        sees(ctx, "operational_escalation", row.id)
    with cast.staff("answerer", _ANSWER) as ctx:
        carry_out(
            ctx,
            EscalationInstance,
            "take",
            UUID(held.ids["case"]),
            key=f"{key}:take",
        )
    assert after(72)["told"] == 0, "told again although somebody has it"
    with cast.staff("assets", _ASSETS) as ctx:
        carry_out(ctx, Asset, "mark_repaired", asset, key=f"{key}:repaired")
    with cast.staff("answerer", _ANSWER) as ctx:
        assert case(ctx).status == EscalationStatus.CANCELLED, "left waiting"
