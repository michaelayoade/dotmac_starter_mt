"""D-2008: two asking at once for a visit from one outage get one visit and one
refusal. Needs PostgreSQL: the second waits for the outage's row. Not run."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.testing.commands import tenant_session, together
from dotmac_kernel.testing.kind_conformance import World
from dotmac_network_assurance import commands, definitions, visit_link
from dotmac_work_orders.models import WorkOrder
from sqlalchemy import create_engine, select

from tests.test_every_kind import database, world  # noqa: F401


def test_two_asking_at_once_make_one_visit(
    world: World,  # noqa: F811
    database: dict[str, str],  # noqa: F811
) -> None:
    engine = create_engine(database["app"])
    tenant = world.organisation

    def said(db) -> SimpleNamespace:  # type: ignore[no-untyped-def]
        return SimpleNamespace(
            db=db, tenant_id=tenant, actor_id=str(uuid4()), now=datetime.now(UTC)
        )

    try:
        with tenant_session(engine, tenant) as db:
            outage = commands.declare(
                db,
                tenant_id=tenant,
                record_id=uuid4(),
                summary="No service in the area",
                severity="critical",
                affected="",
                actor_ref=str(uuid4()),
                now=datetime.now(UTC),
            )

        def ask() -> None:
            with tenant_session(engine, tenant) as db:
                visit_link._Visits().open(said(db), "visit", outage, "")

        one, two, waited = together(ask, ask, at="visit_numbered", of=visit_link)
        assert waited, "the second did not wait for the first"
        assert one.error is None, one.error
        assert isinstance(two.error, ActionRefused), two.error
        assert two.error.word == definitions.VISIT_STANDS
        with tenant_session(engine, tenant) as db:
            number = f"outage-{outage.hex[:16]}"
            made = db.scalars(
                select(WorkOrder.public_id).where(
                    WorkOrder.tenant_id == tenant,
                    WorkOrder.public_id.startswith(number),
                )
            ).all()
            assert made == [number]
    finally:
        engine.dispose()
