"""Records of another application that their owner here refused in a sentence.

They are tried again by themselves until they are given up. Shown on the connection's
page (``failed``), and asked by the module that waits for them, which then says why one
isn't there. What the record holds is not told, only what its flow calls it.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.orm import Session

from dotmac_integration.flows import FlowSpec, declared_flows
from dotmac_integration.planes import bindings, receipts

logger = logging.getLogger(__name__)

#: The code of a receipt whose ``error_detail`` is its owner's own sentence.
REFUSED: Final = "refused"
_STATES: Final = ("retryable", "dead_letter")
_LONGEST: Final = 120


@dataclass(frozen=True, slots=True)
class RefusedRecord:
    connection_id: UUID
    #: As its flow calls it: "total billing NGN #7".
    name: str
    #: The owner's sentence.
    why: str


def called(flow: FlowSpec | None, payload: Mapping[str, object] | None) -> str:
    """What the flow calls this record; "": it can't be told from what is kept."""
    if flow is None or flow.names is None:
        return ""
    try:
        return flow.names(payload or {})[:_LONGEST]
    except Exception:  # a record may be anything: it is shown without a name
        logger.warning("no name for a record of %s", flow.code)
        return ""


def refused_records(db: Session, tenant_id: UUID, resource: str) -> list[RefusedRecord]:
    """The refused ones of the lists called ``resource``, oldest first. One without a
    name is left out: nobody could tell which it is."""
    flows = {
        flow.capability_id: flow
        for flow in declared_flows()
        if flow.resource == resource and flow.names is not None
    }
    if not flows:
        return []
    table, bound = receipts(tenant_id), bindings(tenant_id)
    rows = db.execute(
        sa.select(
            table.installation_id,
            bound.capability_id,
            table.payload_json,
            table.error_detail,
        )
        .join(bound, bound.id == table.capability_binding_id)
        .where(
            table.tenant_id == tenant_id,
            table.state.in_(_STATES),
            table.error_code == REFUSED,
            table.job_key == resource,
            bound.capability_id.in_(sorted(flows)),
        )
        .order_by(table.received_at, table.id)
    )
    return [
        RefusedRecord(connection_id, name, str(why or ""))
        for connection_id, capability_id, payload, why in rows
        if (name := called(flows[capability_id], payload))
    ]


__all__ = ["REFUSED", "RefusedRecord", "called", "refused_records"]
