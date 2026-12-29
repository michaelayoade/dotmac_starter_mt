# ruff: noqa: F811 - pytest fixtures imported from the sibling modules
"""An organisation's health, metrics and repairs, as app_user."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from dotmac_integration import operations
from dotmac_integration.models import TenantDeliveryAttempt, TenantInboxReceipt
from sqlalchemy import text

from tests.test_integration_isolation import migrated_scratch  # noqa: F401
from tests.test_integration_organisation_execution_pg import (
    _bound,
    _enqueue,
    _receive,
)
from tests.test_integration_organisation_pg import (  # noqa: F401
    _audit_wiring,
    app,
    keys,
    organisations,
)


def _stuck(app, tenant_id) -> tuple[uuid.UUID, uuid.UUID]:
    installation, binding = _bound(app, tenant_id)
    with app(tenant_id) as db:
        receipt, _ = _receive(db, tenant_id, installation, binding)
        delivery, _ = _enqueue(db, tenant_id, installation)
        receipt.state = "dead_letter"
        delivery.state = "dead_letter"
        delivery.terminal_at = datetime.now(UTC)
        ids = receipt.id, delivery.id
        db.commit()
    return ids


def test_reports_count_one_organisation_and_repairs_are_noted_there(app, organisations):
    mine, other = organisations
    with app(mine) as db:
        before = operations.health_report(db, tenant_id=mine).dead_letter
    receipt_id, delivery_id = _stuck(app, mine)
    with app(other) as db:
        theirs = operations.health_report(db, tenant_id=other).dead_letter
        numbers = operations.dispatch_metrics(db, tenant_id=other)
    _stuck(app, mine)
    with app(other) as db:
        assert operations.health_report(db, tenant_id=other).dead_letter == theirs
        assert operations.dispatch_metrics(db, tenant_id=other) == numbers
    with app(mine) as db:
        assert operations.health_report(db, tenant_id=mine).dead_letter == before + 2
        assert operations.dispatch_metrics(db, tenant_id=mine).failed_total >= 2
    somebody = uuid.uuid4()
    with app(mine) as db:
        operations.replay_delivery(
            db,
            db.get(TenantDeliveryAttempt, delivery_id),
            reason="made up",
            actor_admin_id=somebody,
        )
        operations.replay_receipt(
            db,
            db.get(TenantInboxReceipt, receipt_id),
            reason="made up",
            actor_admin_id=somebody,
        )
        db.commit()
    with app(mine) as db:
        assert db.get(TenantDeliveryAttempt, delivery_id).state == "pending"
        assert db.get(TenantInboxReceipt, receipt_id).state == "verified"
        noted = db.execute(
            text("SELECT count(*) FROM audit_events WHERE actor_id = :a"),
            {"a": str(somebody)},
        ).scalar_one()
    assert noted == 2
    with app(other) as db:
        assert operations.release_expired_leases(db, tenant_id=other) == 0
