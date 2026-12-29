# ruff: noqa: F811 - pytest fixtures imported from the sibling modules
"""What an app login may still not do to an organisation's receipts and
deliveries: change what they say, or make one disappear and arrive again."""

from __future__ import annotations

import threading
import time
import uuid

import pytest
from dotmac_integration import retention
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
    app,
    keys,
    organisations,
)
from tests.test_integration_organisation_retention_pg import _age, _finished

_R = "mod_intg.tenant_inbox_receipts"
_D = "mod_intg.tenant_delivery_attempts"
_MARK = "__dotmac_redacted__"
_BLANK = (
    "payload_json = jsonb_build_object('__dotmac_redacted__',"
    " jsonb_build_object('payload_digest', payload_digest))"
)


def _rows(db, statement: str, row_id: uuid.UUID) -> int:
    """How many rows changed; 0 also when the database refused."""
    try:
        with db.begin_nested():
            return db.execute(text(statement), {"i": row_id}).rowcount
    except DBAPIError as exc:
        message = str(exc.orig)
        assert "integration_" in message or "legal_hold" in message, message
        return 0


def _waiting(app, tenant_id) -> tuple[uuid.UUID, uuid.UUID]:
    installation, binding = _bound(app, tenant_id)
    with app(tenant_id) as db:
        receipt, _ = _receive(db, tenant_id, installation, binding)
        delivery, _ = _enqueue(db, tenant_id, installation)
        ids = receipt.id, delivery.id
        db.commit()
    return ids


def _hold(db, tenant_id, receipt_id) -> None:
    db.add(
        retention.TenantReceiptLegalHold(
            tenant_id=tenant_id,
            receipt_id=receipt_id,
            reason="made up",
            policy_owner="made up",
            placed_by="made up",
        )
    )
    db.flush()


@pytest.mark.parametrize("age", [0, 99])
def test_a_finished_row_says_what_it_said(app, organisations, migrated_scratch, age):
    mine, _ = organisations
    receipt, delivery = _finished(app, mine)
    _age(migrated_scratch[0], age, receipt, delivery)
    attempts = [
        (receipt, f"UPDATE {_R} SET payload_json = '{{\"amount\": 1}}'"),
        (receipt, f"UPDATE {_R} SET payload_json = NULL"),
        (receipt, f"UPDATE {_R} SET headers_json = NULL"),
        (receipt, f"UPDATE {_R} SET consequence_json = '{{\"x\": 1}}'"),
        (receipt, f"UPDATE {_R} SET state = 'verified'"),
        (receipt, f"UPDATE {_R} SET {_BLANK}, state = 'verified'"),
        (receipt, f"UPDATE {_R} SET {_BLANK}, consequence_json = '{{\"x\": 1}}'"),
        (
            receipt,
            f"UPDATE {_R} SET payload_json = jsonb_build_object('{_MARK}',"
            " jsonb_build_object('payload_digest', payload_digest, 'amount', 1))",
        ),
        (delivery, f"UPDATE {_D} SET payload_json = '{{\"amount\": 9}}'"),
        (delivery, f"UPDATE {_D} SET result_json = '{{\"ok\": 1}}'"),
        (delivery, f"UPDATE {_D} SET provider_reference = 'forged'"),
        (delivery, f"UPDATE {_D} SET state = 'pending', delivered_at = NULL"),
        (receipt, f"DELETE FROM {_R}"),
    ]
    if not age:
        attempts.append((receipt, f"UPDATE {_R} SET {_BLANK}"))
        attempts.append((delivery, f"UPDATE {_D} SET {_BLANK}, result_json = NULL"))
    with app(mine) as db:
        done = [s for row, s in attempts if _rows(db, f"{s} WHERE id = :i", row)]
        assert done == []


def test_waiting_content_cannot_be_changed_or_blanked(
    app, organisations, migrated_scratch
):
    mine, _ = organisations
    receipt, delivery = _waiting(app, mine)
    _age(migrated_scratch[0], 99, receipt, delivery)
    with app(mine) as db:
        for row, table in ((receipt, _R), (delivery, _D)):
            for change in ("payload_json = '{\"amount\": 999}'", _BLANK):
                assert not _rows(db, f"UPDATE {table} SET {change} WHERE id = :i", row)


def test_marked_done_it_still_cannot_leave_and_come_again(app, organisations):
    mine, _ = organisations
    installation, binding = _bound(app, mine)
    with app(mine) as db:
        receipt, _ = _receive(db, mine, installation, binding, event="once")
        where = f"UPDATE {_R} SET state = 'processed' WHERE id = :i"
        assert _rows(db, where, receipt.id) == 1
        assert not _rows(db, f"DELETE FROM {_R} WHERE id = :i", receipt.id)
        again, new = _receive(db, mine, installation, binding, event="once")
        assert (again.id, new) == (receipt.id, False)


def test_a_hold_keeps_the_content_and_release_does_not_free_the_row(
    app, organisations, migrated_scratch
):
    mine, _ = organisations
    receipt, _delivery = _finished(app, mine)
    _age(migrated_scratch[0], 99, receipt)
    with app(mine) as db:
        _hold(db, mine, receipt)
        assert not _rows(db, f"UPDATE {_R} SET {_BLANK} WHERE id = :i", receipt)
    young, _ = _finished(app, mine)
    _age(migrated_scratch[0], 2, young)
    with app(mine) as db:
        assert _rows(db, f"UPDATE {_R} SET {_BLANK} WHERE id = :i", young) == 1
        assert not _rows(db, f"DELETE FROM {_R} WHERE id = :i", young)


@pytest.mark.parametrize("table", ["receipt", "delivery"])
def test_a_hold_being_placed_wins_against_a_change_at_the_same_time(
    app, organisations, migrated_scratch, table
):
    mine, _ = organisations
    receipt, delivery = _finished(app, mine)
    _age(migrated_scratch[0], 99, receipt, delivery)
    holder = app(mine)
    if table == "receipt":
        admin = create_engine(migrated_scratch[0], poolclass=NullPool)
        with admin.begin() as db:
            db.execute(text(f"ALTER TABLE {_R} DISABLE TRIGGER USER"))
            db.execute(text(f"UPDATE {_R} SET {_BLANK} WHERE id = :i"), {"i": receipt})
            db.execute(text(f"ALTER TABLE {_R} ENABLE TRIGGER USER"))
        _hold(holder, mine, receipt)
        statement, row = f"DELETE FROM {_R} WHERE id = :i", receipt
    else:
        holder.add(
            retention.TenantDeliveryLegalHold(
                tenant_id=mine,
                delivery_id=delivery,
                reason="made up",
                policy_owner="made up",
                placed_by="made up",
            )
        )
        holder.flush()
        statement = f"UPDATE {_D} SET {_BLANK}, result_json = NULL WHERE id = :i"
        row = delivery
    done: list[int] = []

    def other() -> None:
        with app(mine) as db:
            done.append(_rows(db, statement, row))
            db.commit()

    thread = threading.Thread(target=other)
    thread.start()
    time.sleep(1)
    holder.commit()
    holder.close()
    thread.join(20)
    assert done == [0]


def test_a_keeping_time_below_the_database_s_bound_is_refused_with_a_message():
    with pytest.raises(ValueError, match="at least 30"):
        retention.RetentionPolicy(
            payload_retention_days=1,
            replay_evidence_retention_days=29,
            legal_policy_owner="made up",
        )
