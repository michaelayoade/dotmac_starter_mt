"""Who asks, when, and the context of an ask: what the billing database cases
share. It imports no test, so that no case stands in a circle (D-1636)."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from dotmac_kernel.audit_record import set_audit_actor
from dotmac_kernel.lists import STAFF, ListContext

ACTOR = str(uuid4())
#: The day of `test_billing_isolation.NOW`.
NOW = datetime(2026, 8, 17, 10, tzinfo=UTC)


def _ctx(db, scope, key="one"):
    set_audit_actor(db, actor_type="user", actor_id=ACTOR)
    return ListContext(
        db=db,
        tenant_id=scope.tenant_id,
        actor=None,
        actor_id=ACTOR,
        now=NOW,
        audience=STAFF,
        key=key,
    )
