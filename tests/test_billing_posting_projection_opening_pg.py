"""GAP-7 B1 on the opening paths (PostgreSQL): held admissions and pre-a17 history."""

from __future__ import annotations

from unittest import mock
from uuid import uuid4

import pytest
from dotmac_billing import models, summarize_opening_seal
from dotmac_billing import service as s
from dotmac_billing.commands import DeallocationCommand
from dotmac_billing.errors import BillingRuleViolation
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


def test_a_held_partition_admitted_after_the_seal_is_a_held_release(scratch):
    """The hold-admission command (V5 import and its V6 variances) is
    ``held_release``; every other opening fact is ``pre_seal`` or ``post_seal``."""
    w, admitted, held = li._held_world(scratch)
    held_id = hold._held_id(held)
    with cash._session(scratch, w.url, w.scope) as db:
        hold._admit(db, w.scope, held, approval_request_id=None)
        db.commit()
    with b._session(w.url, w.scope) as db:
        window = db.execute(select(models.OpeningWindow)).scalar_one()
        (imported,) = _consequences(db, w.scope, held_id, "opening_account_imported")
        assert imported.disposition == "opening"
        assert imported.payload["opening"] == {
            "window_ref": str(window.id),
            "admission": "held_release",
        }
        assert imported.payload["partition_key"] == str(held_id)
        for variance in _consequences(db, w.scope, held_id):
            if variance.disposition == "opening":
                assert variance.payload["opening"]["admission"] == "held_release"
        # The admitted partition's import, before the seal, carries no instant.
        (first,) = (
            c
            for c in _consequences(db, w.scope, kind="opening_account_imported")
            if c.billing_account_id != held_id
        )
        assert first.payload["opening"]["admission"] == "pre_seal"
        assert "sealed_at" not in first.payload["opening"]


def test_a_held_release_for_an_account_the_seal_does_not_list_is_refused(scratch):
    w, admitted, held = li._held_world(scratch)
    with cash._session(scratch, w.url, w.scope) as db:
        with mock.patch.object(s, "_sealed_hold_list", return_value=()):
            with pytest.raises(BillingRuleViolation) as refused:
                hold._admit(db, w.scope, held, approval_request_id=None)
        assert refused.value.code == "billing.opening_held_partition_mismatch"
        db.rollback()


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


def _independent_chain(db, scope, window_ref):
    """Recompute the chain from the stored consequences with hashlib only."""
    import hashlib
    import json

    rows = [
        c.payload
        for c in _consequences(db, scope)
        if c.payload["opening"]
        and c.payload["opening"]["window_ref"] == window_ref
        and c.payload["opening"]["admission"] == "pre_seal"
    ]
    rows.sort(key=lambda p: tuple(p["sequence"]))
    chained = "0" * 64
    for p in rows:
        src = p["source"]
        chained = hashlib.sha256(
            json.dumps(
                [chained, src["document_id"], src["version"], src["fingerprint"]],
                separators=(",", ":"),
                ensure_ascii=False,
            ).encode()
        ).hexdigest()
    return len(rows), chained


def test_the_seal_summary_is_none_until_sealed(scratch):
    w = li._world(scratch, stage="provisioned")
    with b._session(w.url, w.scope) as db:
        window = db.execute(select(models.OpeningWindow)).scalar_one()
        assert summarize_opening_seal(db, w.scope, window_ref=str(window.id)) is None


def test_the_seal_summary_counts_pre_seal_rows_and_lists_held_partitions(scratch):
    w, admitted, held = li._held_world(scratch)
    held_id = hold._held_id(held)
    with b._session(w.url, w.scope) as db:
        window = db.execute(select(models.OpeningWindow)).scalar_one()
        ref = str(window.id)
        before = summarize_opening_seal(db, w.scope, window_ref=ref)
        assert before == summarize_opening_seal(db, w.scope, window_ref=ref)
        # Not billing's window: None, never someone else's summary.
        assert summarize_opening_seal(db, w.scope, window_ref=str(uuid4())) is None
        assert before.window_ref == str(window.id)
        assert before.held_partition_keys == (str(held_id),)
        assert before.pre_seal_count >= 1
        count, chained = _independent_chain(db, w.scope, before.window_ref)
        assert (before.pre_seal_count, before.chained_digest) == (count, chained)
        assert before.sealed_at is not None
    with cash._session(scratch, w.url, w.scope) as db:
        hold._admit(db, w.scope, held, approval_request_id=None)
        db.commit()
    with b._session(w.url, w.scope) as db:
        window = db.execute(select(models.OpeningWindow)).scalar_one()
        after = summarize_opening_seal(db, w.scope, window_ref=str(window.id))
        # held_release rows are admitted after the seal and are not in the item set.
        assert after == before
        admissions = {
            c.payload["opening"]["admission"]
            for c in _consequences(db, w.scope)
            if c.payload["opening"]
        }
        assert admissions == {"pre_seal", "held_release"}


def test_an_opening_fact_with_no_provisioned_window_is_refused(scratch):
    """R B1 N1: a window_ref no seal summary could match would wait forever."""
    from dotmac_billing import opening_window_queries as owq

    w = li._world(scratch, stage="provisioned")
    with cash._session(scratch, w.url, w.scope) as db:
        # Only the projection's own lazy lookup is blinded; the import still sees
        # its window.
        with mock.patch.object(owq, "get_opening_window", return_value=None):
            with pytest.raises(BillingRuleViolation) as refused:
                cash._import_command(
                    db,
                    scope=w.scope,
                    command=w.cmd,
                    verifier=ar.evidence.TrustedVerifier(),
                    version=2,
                )
        assert refused.value.code == "billing.opening_window_unprovisioned"
        db.rollback()
