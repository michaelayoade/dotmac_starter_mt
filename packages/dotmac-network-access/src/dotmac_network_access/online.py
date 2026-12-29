"""Who is signed in, over every connection that reports.

Any connection that has a session running says it is, unless another has a true
stop of surely the same one: its own start within the tolerance, not below it,
and not before its last report. In doubt it stays online until quiet."""

from __future__ import annotations

from typing import Any

from sqlalchemy import exists, extract, func
from sqlalchemy.orm import aliased

from dotmac_network_access.contracts import SessionState
from dotmac_network_access.models import AccessSession


def stopped_elsewhere(near_seconds: int) -> Any:
    """A condition on ``AccessSession``: another connection has its stop."""
    other = aliased(AccessSession)
    return exists().where(
        other.tenant_id == AccessSession.tenant_id,
        other.nas_ref == AccessSession.nas_ref,
        other.session_ref == AccessSession.session_ref,
        other.subject_ref == AccessSession.subject_ref,
        other.connection_ref != AccessSession.connection_ref,
        other.state == SessionState.CLOSED.value,
        other.closed_reason_code == "accounting-stop",
        other.input_octets >= AccessSession.input_octets,
        other.output_octets >= AccessSession.output_octets,
        other.closed_at >= AccessSession.last_seen_at,
        func.abs(
            extract("epoch", other.started_at)
            - extract("epoch", AccessSession.started_at)
        )
        <= near_seconds,
    )


__all__ = ["stopped_elsewhere"]
