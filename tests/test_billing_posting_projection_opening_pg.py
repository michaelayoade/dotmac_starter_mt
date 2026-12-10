"""GAP-7 B1 on the opening paths (PostgreSQL): held admissions and pre-a17 history."""

from __future__ import annotations

from unittest import mock
from uuid import uuid4

from dotmac_billing import models
from dotmac_billing import service as s
from dotmac_billing.commands import DeallocationCommand
from dotmac_billing.posting_store import UNSEALED_HORIZON
from sqlalchemy import select

from tests import test_billing_isolation as b
from tests import test_billing_opening_cash_import as cash
from tests import test_billing_opening_hold_admission as hold
from tests import test_billing_opening_late_items_pg as li
from tests import test_billing_opening_receivable_import as ar

scratch = li.scratch
NOW = li.NOW


def _consequences(db, scope, account_id=None, kind=None):
    C = models.PostingConsequence
    stmt = select(C).where(C.tenant_id == scope.tenant_id)
    if account_id is not None:
        stmt = stmt.where(C.billing_account_id == account_id)
    if kind is not None:
        stmt = stmt.where(C.effect_kind == kind)
    return list(db.execute(stmt).scalars())


def test_a_held_partition_admitted_after_the_seal_is_covered_by_the_seal(scratch):
    """R B1 H1: its balance is in the signed opening TB, so the consequence says
    ``committed_before_seal`` true and the intake can never refuse it."""
    w, admitted, held = li._held_world(scratch)
    held_id = hold._held_id(held)
    with cash._session(scratch, w.url, w.scope) as db:
        hold._admit(db, w.scope, held, approval_request_id=None)
        db.commit()
    with b._session(w.url, w.scope) as db:
        (imported,) = _consequences(db, w.scope, held_id, "opening_account_imported")
        opening = imported.payload["opening"]
        assert imported.disposition == "opening"
        assert opening["committed_before_seal"] is True
        # The window was sealed, so the real seal instant is stated (not the sentinel)
        # and the fact committed AFTER it: coverage comes from the held list alone.
        assert imported.payload["committed_at"] > opening["sealed_at"]
        # An import before the seal exists is covered and carries the horizon.
        (first,) = (
            c
            for c in _consequences(db, w.scope, kind="opening_account_imported")
            if c.billing_account_id != held_id
        )
        assert first.payload["opening"]["committed_before_seal"] is True
        assert UNSEALED_HORIZON.year == 9999


def test_pre_projection_history_takes_no_position_and_deallocation_is_accepted(
    scratch,
):
    """R B1 H2: an imported item paid before a17 has history billing never
    projected. Its later deallocation must not be refused for it."""
    w = li._world(scratch)
    with b._session(w.url, w.scope) as db:
        first, _ = ar._bases(db, w.scope, w.receipt)
        settlement = li._fund(db, w, w.account, "40.00")
        # a16-style history: the allocation is written with no projection at all.
        with mock.patch.object(s, "emit_posting_consequence", return_value=None):
            group = li._allocate(db, w, settlement, first.document_id, "30.00")
        db.commit()
        row = db.execute(
            select(models.AllocationEffect).where(
                models.AllocationEffect.posting_group_id == group.id
            )
        ).scalar_one()
        s.deallocate_settlement(
            db,
            scope=w.scope,
            command=DeallocationCommand(row.id, b._money("30.00"), NOW, str(uuid4())),
        )
        db.commit()
        (undone,) = _consequences(db, w.scope, w.account, "deallocation")
        assert not [
            line
            for line in undone.payload["lines"]
            if line["role"].startswith("output_tax")
        ]
        positions = db.execute(
            select(models.PostingTaxPosition).where(
                models.PostingTaxPosition.document_id == first.document_id
            )
        ).all()
        assert positions == []
