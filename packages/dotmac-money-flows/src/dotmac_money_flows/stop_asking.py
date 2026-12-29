"""Staff stop asking for a waiting charge, with a reason. Only where the charge's
source allows it. Never a write-off: nothing waiting is owed."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import Any

from dotmac_kernel.audit_record import running_job
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.exceptions import ConflictError
from pydantic import BaseModel
from sqlalchemy.orm import Session, object_session

from dotmac_money_flows import funded_charge as flows
from dotmac_money_flows.charging import charge_ports, may_stop

TASK = "money_flows.stop_asking"


class StopArgs(BaseModel):
    charge_ref: str


def press(_locked: Any, record: Any, _act: Any, now: datetime) -> Iterable[Any]:
    from dotmac_durable_timers import enqueue_task

    db = object_session(record)
    assert db is not None
    key = flows.key_for_charge_ref(record.charge_ref)
    if not may_stop(db, record.tenant_id, key):
        raise ConflictError(
            "It is for a service still running: end the service first.",
            code="blocked",
        )
    enqueue_task(
        db,
        tenant_id=record.tenant_id,
        task=TASK,
        args=StopArgs(charge_ref=record.charge_ref),
        dedupe_key=f"{TASK}:{record.id}:{now.isoformat()}",
    )
    return ()


def stop_asking(db: Session, args: StopArgs, context: Any) -> None:
    job = running_job()
    if job is None:
        raise RuntimeError("this runs as a task only")
    flows.stop_funded_charge(
        db,
        scope=TenantScope(context.tenant_id),
        key=flows.key_for_charge_ref(args.charge_ref),
        actor_ref=job,
        ports=charge_ports(),
    )
