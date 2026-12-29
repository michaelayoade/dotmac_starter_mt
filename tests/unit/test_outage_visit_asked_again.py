"""D-2008: a visit is asked for from an outage one at a time. While one stands,
or once the outage is over, asking is refused; after it ended, asking makes a
new draft. Not run."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.idempotency_models import IdempotencyRecord
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.models import Tenant
from dotmac_kernel.testing.harness import create_test_engine
from dotmac_network_assurance import commands, definitions, visit_link
from dotmac_network_assurance.models import (
    Impact,
    Incident,
    IncidentEvent,
    MaintenanceWindow,
    NotificationEvidence,
)
from dotmac_work_orders.models import WorkOrder, WorkOrderEvent
from dotmac_work_orders.schemas import CreateWorkOrder
from dotmac_work_orders.service import create_work_order
from sqlalchemy import select
from sqlalchemy.orm import Session

NOW = datetime(2026, 5, 1, 12, 0, tzinfo=UTC)


@pytest.fixture
def ctx() -> Iterator[SimpleNamespace]:
    models = (
        Tenant,
        AuditEvent,
        IdempotencyRecord,
        Incident,
        IncidentEvent,
        Impact,
        MaintenanceWindow,
        NotificationEvidence,
        WorkOrder,
        WorkOrderEvent,
    )
    engine = create_test_engine(tables=[m.__table__ for m in models])
    with Session(engine, expire_on_commit=False) as session:
        yield SimpleNamespace(
            db=session, tenant_id=uuid4(), actor_id=str(uuid4()), now=NOW
        )


def _declared(ctx: SimpleNamespace) -> UUID:
    return commands.declare(
        ctx.db,
        tenant_id=ctx.tenant_id,
        record_id=uuid4(),
        summary="No service in the north",
        severity="major",
        affected="",
        actor_ref=ctx.actor_id,
        now=NOW,
    )


def _ask(ctx: SimpleNamespace, outage: UUID) -> None:
    visit_link._Visits().open(ctx, "visit", outage, "")


def _visits(ctx: SimpleNamespace) -> dict[str, WorkOrder]:
    return {row.public_id: row for row in ctx.db.scalars(select(WorkOrder))}


def _lines(ctx: SimpleNamespace) -> int:
    return len(
        ctx.db.scalars(
            select(AuditEvent).where(AuditEvent.action == definitions.VISIT_ASKED)
        ).all()
    )


def _ends(ctx: SimpleNamespace, number: str, status: str) -> None:
    _visits(ctx)[number].status = status
    ctx.db.flush()


def _refused(ctx: SimpleNamespace, outage: UUID, word: object) -> None:
    with pytest.raises(ActionRefused) as said:
        _ask(ctx, outage)
    assert said.value.word == word


def test_while_one_stands_asking_is_refused(ctx) -> None:
    outage = _declared(ctx)
    _ask(ctx, outage)
    _refused(ctx, outage, definitions.VISIT_STANDS)
    assert list(_visits(ctx)) == [f"outage-{outage.hex[:16]}"]
    assert _lines(ctx) == 1


@pytest.mark.parametrize("ended", ["canceled", "completed", "approved"])
def test_after_it_ended_asking_makes_a_new_draft(ctx, ended: str) -> None:
    outage = _declared(ctx)
    base = f"outage-{outage.hex[:16]}"
    _ask(ctx, outage)
    _ends(ctx, base, ended)
    _ask(ctx, outage)
    visits = _visits(ctx)
    assert sorted(visits) == [base, f"{base}-2"]
    assert visits[base].status == ended, "the first one was touched"
    assert visits[f"{base}-2"].status == "draft"
    _ends(ctx, f"{base}-2", "canceled")
    _ask(ctx, outage)
    assert sorted(_visits(ctx)) == [base, f"{base}-2", f"{base}-3"]
    assert _lines(ctx) == 3


def test_a_visit_from_before_asks_were_noted(ctx) -> None:
    outage = _declared(ctx)
    base = f"outage-{outage.hex[:16]}"
    create_work_order(
        ctx.db,
        tenant_id=ctx.tenant_id,
        command=CreateWorkOrder(
            public_id=base,
            title="The words of then",
            status="draft",
            priority="high",
            work_type="outage",
            idempotency_key=f"outage:{outage}",
        ),
    )
    _refused(ctx, outage, definitions.VISIT_STANDS)
    assert _lines(ctx) == 0, "nobody is written down for another's ask"
    _ends(ctx, base, "canceled")
    _ask(ctx, outage)
    assert sorted(_visits(ctx)) == [base, f"{base}-2"]


def test_a_solved_outage_takes_no_visit(ctx) -> None:
    outage = _declared(ctx)
    commands.solve(
        ctx.db,
        tenant_id=ctx.tenant_id,
        incident_id=outage,
        what="fixed",
        actor_ref=ctx.actor_id,
        now=NOW,
    )
    _refused(ctx, outage, definitions.VISIT_OVER)
    assert _visits(ctx) == {}


def test_an_outage_joined_into_another_takes_no_visit(ctx) -> None:
    outage, other = _declared(ctx), _declared(ctx)
    commands.join_into(
        ctx.db,
        tenant_id=ctx.tenant_id,
        incident_id=outage,
        target_id=other,
        actor_ref=ctx.actor_id,
        now=NOW,
    )
    _refused(ctx, outage, definitions.VISIT_OVER)
    assert _visits(ctx) == {}
