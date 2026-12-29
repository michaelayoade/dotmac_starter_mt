# ruff: noqa: F811 - pytest fixtures imported from the sibling modules
"""An organisation's retention and legal holds, as app_user."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from dotmac_integration import retention
from dotmac_integration.models import TenantDeliveryAttempt, TenantInboxReceipt
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.pool import NullPool

from tests.test_integration_isolation import migrated_scratch  # noqa: F401
from tests.test_integration_organisation_execution_pg import (
    _bound,
    _enqueue,
    _receive,
)
from tests.test_integration_organisation_pg import (  # noqa: F401
    _audit_wiring,
    _count,
    app,
    keys,
    organisations,
)

POLICY = retention.RetentionPolicy(
    payload_retention_days=1,
    replay_evidence_retention_days=30,
    legal_policy_owner="made up",
)


def _age(admin_url: str, days: int, *ids: uuid.UUID) -> None:
    """Make rows old. Only the owner of the tables can: the rule is switched
    off around it, and what the app login asks afterwards is judged by it."""
    engine = create_engine(admin_url, poolclass=NullPool)
    with engine.begin() as db:
        for table, columns in (
            ("tenant_inbox_receipts", ("received_at",)),
            ("tenant_delivery_attempts", ("created_at", "terminal_at")),
        ):
            table = f"mod_intg.{table}"
            db.execute(text(f"ALTER TABLE {table} DISABLE TRIGGER USER"))
            for column in columns:
                db.execute(
                    text(
                        f"UPDATE {table} SET {column} = {column}"
                        " - make_interval(days => :d) WHERE id = ANY(:ids)"
                    ),
                    {"d": days, "ids": list(ids)},
                )
            db.execute(text(f"ALTER TABLE {table} ENABLE TRIGGER USER"))
    engine.dispose()


def _finished(app, tenant_id) -> tuple[uuid.UUID, uuid.UUID]:
    """A processed receipt and a delivered delivery."""
    installation, binding = _bound(app, tenant_id)
    with app(tenant_id) as db:
        receipt, _ = _receive(db, tenant_id, installation, binding)
        delivery, _ = _enqueue(db, tenant_id, installation)
        receipt.state = "processed"
        delivery.state = "delivered"
        delivery.terminal_at = datetime.now(UTC)
        ids = receipt.id, delivery.id
        db.commit()
    return ids


def _sweep(app, tenant_id, run):
    with app(tenant_id) as db:
        done = run(db, policy=POLICY, tenant_id=tenant_id)
        db.commit()
    return done


def _trail(app, tenant_id, action: str) -> int:
    with app(tenant_id) as db:
        return db.execute(
            text("SELECT count(*) FROM audit_events WHERE action = :a"),
            {"a": f"integration.{action}"},
        ).scalar_one()


def test_old_content_is_removed_in_the_organisation_that_owns_it(
    app, organisations, migrated_scratch
):
    mine, other = organisations
    receipt_id, delivery_id = _finished(app, mine)
    theirs, _ = _finished(app, other)
    _age(migrated_scratch[0], 99, receipt_id, delivery_id, theirs)
    assert _sweep(app, mine, retention.purge_expired_payloads).redacted >= 1
    assert _sweep(app, mine, retention.purge_expired_delivery_payloads).redacted >= 1
    with app(mine) as db:
        assert retention.is_redacted(db.get(TenantInboxReceipt, receipt_id))
        row = db.get(TenantDeliveryAttempt, delivery_id)
        assert retention.is_delivery_redacted(row)
        backlog = retention.retention_backlog(db, policy=POLICY, tenant_id=mine)
        assert backlog.expired_with_payload == 0
    with app(other) as db:
        assert not retention.is_redacted(db.get(TenantInboxReceipt, theirs))
    assert (
        receipt_id
        in _sweep(app, mine, retention.purge_expired_replay_evidence).purged_ids
    )
    with app(mine) as db:
        assert db.get(TenantInboxReceipt, receipt_id) is None
    assert _trail(app, mine, "retention.payloads.redacted") >= 2
    assert _trail(app, mine, "retention.evidence.purged") >= 1


def test_a_hold_keeps_both_until_released_and_only_in_its_organisation(
    app, organisations, migrated_scratch
):
    mine, other = organisations
    receipt_id, delivery_id = _finished(app, mine)
    _age(migrated_scratch[0], 99, receipt_id, delivery_id)
    with app(mine) as db:
        kept = retention.place_legal_hold(
            db,
            db.get(TenantInboxReceipt, receipt_id),
            policy=POLICY,
            reason="made up",
            placed_by="somebody",
        )
        sent = retention.place_delivery_legal_hold(
            db,
            db.get(TenantDeliveryAttempt, delivery_id),
            policy=POLICY,
            reason="made up",
            placed_by="somebody",
        )
        holds = type(kept), kept.id, type(sent), sent.id
        db.commit()
    with app(other) as db:
        assert retention.active_hold_for(db, receipt_id, tenant_id=other) is None
    assert (
        receipt_id
        not in _sweep(app, mine, retention.purge_expired_payloads).redacted_ids
    )
    assert (
        delivery_id
        not in _sweep(app, mine, retention.purge_expired_delivery_payloads).redacted_ids
    )
    # Held and not yet blanked: the database's rule does not even offer the row.
    remove = text("DELETE FROM mod_intg.tenant_inbox_receipts WHERE id = :id")
    with app(mine) as db:
        assert db.execute(remove, {"id": receipt_id}).rowcount == 0
    # Old and blanked, so that only the hold stands in the way: it says so.
    other_id, _ = _finished(app, mine)
    _age(migrated_scratch[0], 99, other_id)
    with app(mine) as db:
        db.execute(
            text(
                "UPDATE mod_intg.tenant_inbox_receipts SET payload_json ="
                " jsonb_build_object('__dotmac_redacted__', jsonb_build_object("
                "'payload_digest', payload_digest)) WHERE id = :id"
            ),
            {"id": other_id},
        )
        retention.place_legal_hold(
            db,
            db.get(TenantInboxReceipt, other_id),
            policy=POLICY,
            reason="made up",
            placed_by="somebody",
        )
        db.commit()
    with app(mine) as db, pytest.raises(DBAPIError, match="active_legal_hold"):
        db.execute(remove, {"id": other_id})
    with app(mine) as db:
        for table, hold_id, release in (
            (holds[0], holds[1], retention.release_legal_hold),
            (holds[2], holds[3], retention.release_delivery_legal_hold),
        ):
            release(db, db.get(table, hold_id), released_by="somebody", reason="done")
        db.commit()
    assert (
        receipt_id in _sweep(app, mine, retention.purge_expired_payloads).redacted_ids
    )
    assert _trail(app, mine, "retention.hold.released") >= 2


def test_a_hold_names_only_the_organisations_own_receipt(app, organisations):
    mine, other = organisations
    theirs, _ = _finished(app, other)
    for receipt_id in (theirs, uuid.uuid4()):
        with app(mine) as db, pytest.raises(DBAPIError, match="live_receipt"):
            db.add(
                retention.TenantReceiptLegalHold(
                    tenant_id=mine,
                    receipt_id=receipt_id,
                    reason="made up",
                    policy_owner="made up",
                    placed_by="made up",
                )
            )
            db.flush()


def test_a_receipt_that_still_waits_cannot_be_removed(app, organisations):
    mine, _ = organisations
    installation, binding = _bound(app, mine)
    with app(mine) as db:
        receipt, _ = _receive(db, mine, installation, binding)
        waiting = receipt.id
        db.commit()
    with app(mine) as db:
        gone = db.execute(
            text("DELETE FROM mod_intg.tenant_inbox_receipts WHERE id = :id"),
            {"id": waiting},
        ).rowcount
        assert gone == 0


def test_a_clock_running_ahead_is_refused_per_row_and_not_the_whole_batch(
    app, organisations, migrated_scratch
):
    mine, _ = organisations
    old, old_sent = _finished(app, mine)
    young, young_sent = _finished(app, mine)
    _age(migrated_scratch[0], 99, old, old_sent)
    ahead = datetime.now(UTC) + timedelta(days=40)
    with app(mine) as db:
        swept = retention.purge_expired_payloads(
            db, policy=POLICY, now=ahead, tenant_id=mine
        )
        sent = retention.purge_expired_delivery_payloads(
            db, policy=POLICY, now=ahead, tenant_id=mine
        )
        assert old in swept.redacted_ids and young not in swept.redacted_ids
        assert old_sent in sent.redacted_ids and young_sent not in sent.redacted_ids
        # Earlier tests' young rows are refused along with ours.
        assert young in {r.receipt_id for r in swept.refusals}
        assert young_sent in {r.delivery_id for r in sent.refusals}
        assert {r.reason for r in (*swept.refusals, *sent.refusals)} == {"not_expired"}
        db.commit()
