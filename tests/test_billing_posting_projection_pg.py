"""GAP-7 B1 on migrated PostgreSQL: the consequence is born with its fact.

Same-transaction emission and rollback, replay idempotency, completeness (every
fact has exactly one consequence, none silently skipped), the withholding tax
code key, the cash key of ``AcceptSettlementV2`` and the billing-side timing
behaviour (billing always emits both tax roles and never reads the timing
setting; accounting applies it).
"""

from __future__ import annotations

import pathlib
from dataclasses import replace
from decimal import Decimal
from uuid import uuid4

import dotmac_billing
import pytest
from dotmac_billing import models, service
from dotmac_billing.commands import (
    AllocationCommand,
    DeallocationCommand,
    IssueCreditNote,
    ReversePostingGroupCommand,
    ReverseWithholdingDischarge,
)
from dotmac_billing.contracts import AcceptSettlementV2
from dotmac_billing.errors import BillingRuleViolation
from dotmac_billing.posting_store import (
    OUTBOX_EVENT_TYPE,
    count_posting_consequences,
    unprojected_fact_ids,
)
from dotmac_kernel.cache import PlatformScope, TenantScope
from sqlalchemy import select, text
from sqlalchemy.exc import ProgrammingError

from tests import test_billing_isolation as billing
from tests import test_billing_withholding_frozen as frozen

scratch = billing.scratch
EVIDENCE = frozenset({"provider_settled"})


def _world(urls):
    return TenantScope(billing._create_tenants(urls[0], 1)[0]), urls[1]


def _consequences(db, scope):
    C = models.PostingConsequence
    rows = db.execute(select(C).where(C.tenant_id == scope.tenant_id)).scalars()
    # Created in one transaction, so created_at ties: order by the fact's own instant.
    return sorted(rows, key=lambda r: (r.payload["committed_at"], str(r.id)))


def _outbox(db, scope=None):
    return db.execute(
        text(
            "SELECT payload FROM public.outbox_events WHERE event_type = :t "
            "ORDER BY created_at"
        ),
        {"t": OUTBOX_EVENT_TYPE},
    ).all()


def _roles(wire, role):
    return [
        (dict(line["keys"]), line["amount"])
        for line in wire["lines"]
        if line["role"] == role
    ]


def _accept(db, scope, account, *, source_key=None, amount="120.00", v2=None):
    command = billing._settlement_command(
        account.id, scope=scope, source_key=source_key or str(uuid4()), amount=amount
    )
    if v2 is not None:
        command = AcceptSettlementV2(
            scope=command.scope,
            billing_account_id=command.billing_account_id,
            source_system=command.source_system,
            source_settlement_key=command.source_settlement_key,
            source_version=command.source_version,
            amount=command.amount,
            occurred_at=command.occurred_at,
            observed_at=command.observed_at,
            confirmation_evidence=command.confirmation_evidence,
            funding_lane=command.funding_lane,
            cash_destination_ref=v2,
        )
    return service.accept_settlement(
        db, scope=scope, command=command, accepted_confirmation_evidence=EVIDENCE
    )


def test_each_fact_has_one_consequence_in_its_own_transaction(scratch):
    scope, url = _world(scratch)
    with billing._session(url, scope) as db:
        account, _, invoice = billing._seed_invoice(db, scope, suffix=str(uuid4()))
        facts = (
            db.execute(
                select(models.AccountingFact).where(
                    models.AccountingFact.tenant_id == scope.tenant_id
                )
            )
            .scalars()
            .all()
        )
        rows = _consequences(db, scope)
        assert len(facts) == len(rows) == 1
        wire = rows[0].payload
        assert rows[0].accounting_fact_id == facts[0].id
        assert wire["source"]["document_id"] == str(facts[0].id)
        assert wire["source"]["fingerprint"] == facts[0].fact_digest
        assert (wire["disposition"], wire["exact_negation"]) == ("post", False)
        # 120.00 receivable = 100.00 revenue (recurring_access) + 20.00 standard tax.
        assert _roles(wire, "receivable") == [({}, 12000)]
        assert _roles(wire, "revenue") == [
            ({"revenue_class": "recurring_access"}, -10000)
        ]
        (tax,) = _roles(wire, "output_tax_unsettled")
        assert tax[1] == -2000 and tax[0]["treatment_code"] == "standard"
        assert tax[0]["document_issued_on"] == "2026-08-17"
        assert sum(line["amount"] for line in wire["lines"]) == 0
        # The outbox event is the same message, enqueued with the fact.
        assert any(payload[0]["digest"] == wire["digest"] for payload in _outbox(db))
        assert unprojected_fact_ids(db, scope=scope) == []


def test_a_rolled_back_transaction_leaves_no_fact_and_no_consequence(scratch):
    scope, url = _world(scratch)
    with billing._session(url, scope) as db:
        account, _, _ = billing._seed_invoice(db, scope, suffix=str(uuid4()))
        before = (
            count_posting_consequences(db, scope=scope),
            len(_outbox(db)),
            db.execute(select(models.AccountingFact.id)).all().__len__(),
        )
        _accept(db, scope, account)
        assert count_posting_consequences(db, scope=scope) == before[0] + 1
        db.rollback()
        assert (
            count_posting_consequences(db, scope=scope),
            len(_outbox(db)),
            db.execute(select(models.AccountingFact.id)).all().__len__(),
        ) == before


def test_replay_writes_no_second_consequence(scratch):
    scope, url = _world(scratch)
    with billing._session(url, scope) as db:
        account, _, _ = billing._seed_invoice(db, scope, suffix=str(uuid4()))
        key = str(uuid4())
        first = _accept(db, scope, account, source_key=key)
        db.commit()
        count = count_posting_consequences(db, scope=scope)
        events = len(_outbox(db))
        again = _accept(db, scope, account, source_key=key)
        db.commit()
        assert again.id == first.id
        assert count_posting_consequences(db, scope=scope) == count
        assert len(_outbox(db)) == events


def test_full_lifecycle_is_complete_and_every_consequence_balances(scratch):
    scope, url = _world(scratch)
    with billing._session(url, scope) as db:
        account, _, invoice = billing._seed_invoice(db, scope, suffix=str(uuid4()))
        settlement = _accept(db, scope, account, amount="120.00")
        allocation_cmd = AllocationCommand(
            settlement.id, invoice.id, billing._money("60"), billing.NOW, str(uuid4())
        )
        group = service.allocate_settlement(db, scope=scope, command=allocation_cmd)
        row = db.execute(
            select(models.AllocationEffect).where(
                models.AllocationEffect.posting_group_id == group.id
            )
        ).scalar_one()
        service.deallocate_settlement(
            db,
            scope=scope,
            command=DeallocationCommand(
                row.id, billing._money("60"), billing.NOW, str(uuid4())
            ),
        )
        service.allocate_settlement(
            db,
            scope=scope,
            command=replace(
                allocation_cmd, source_ref=str(uuid4()), amount=billing._money("120")
            ),
        )
        db.commit()
        rows = _consequences(db, scope)
        facts = (
            db.execute(
                select(models.AccountingFact).where(
                    models.AccountingFact.tenant_id == scope.tenant_id
                )
            )
            .scalars()
            .all()
        )
        assert len(rows) == len(facts) == 5
        assert unprojected_fact_ids(db, scope=scope) == []
        for item in rows:
            wire = item.payload
            assert sum(line["amount"] for line in wire["lines"]) == 0
            assert wire["disposition"] != "no_posting" or wire["lines"] == []
        by_kind = {r.effect_kind: r.payload for r in rows}
        # Settlement: customer credit Cr, cash Dr keyed on the settlement source system.
        assert _roles(by_kind["settlement_accepted"], "cash") == [
            ({"source": "integrator"}, 12000)
        ]
        # Billing always states BOTH tax roles on a settling event (design 5.8).
        alloc = [r.payload for r in rows if r.effect_kind == "allocation"]
        partial, final = alloc
        assert _roles(partial, "output_tax_settled")[0][1] == -1000
        assert _roles(final, "output_tax_unsettled")[0][1] > 0
        assert _roles(final, "output_tax_settled")[0][1] < 0
        dealloc = by_kind["deallocation"]
        # The un-release restores exactly what that allocation moved.
        assert _roles(dealloc, "output_tax_settled")[0][1] == 1000


def test_billing_never_reads_the_output_tax_timing_setting():
    root = pathlib.Path(dotmac_billing.__file__).parent
    for path in root.glob("posting_*.py"):
        text_ = path.read_text()
        assert "output_tax_timing" not in text_, path.name
        assert "resolve_value" not in text_ and "get_setting" not in text_, path.name


def test_credit_void_after_deallocation_only_reverses_vat_still_in_force(scratch):
    """ERP R5: deallocation already undid the credit's 4.00 VAT closeout."""
    scope, url = _world(scratch)
    with billing._session(url, scope) as db:
        account, _, invoice = billing._seed_invoice(db, scope, suffix=str(uuid4()))
        settlement = _accept(db, scope, account, amount="200.00")
        group = service.allocate_settlement(
            db,
            scope=scope,
            command=AllocationCommand(
                settlement.id,
                invoice.id,
                billing._money("90"),
                billing.NOW,
                str(uuid4()),
            ),
        )
        allocation = db.execute(
            select(models.AllocationEffect).where(
                models.AllocationEffect.posting_group_id == group.id
            )
        ).scalar_one()
        db.commit()
        tax = replace(
            billing._obligation_command(account.id, scope=scope).tax_snapshots[0],
            rate=Decimal("0.034483"),
            taxable_basis=billing._money("29"),
            tax_amount=billing._money("1"),
        )
        note = service.issue_credit_note(
            db,
            scope=scope,
            command=IssueCreditNote(
                original_document_id=invoice.id,
                pre_tax_amount=billing._money("29"),
                tax_amount=billing._money("1"),
                total_amount=billing._money("30"),
                reason="synthetic VAT closeout regression",
                series_code="credit",
                reference_date=billing.NOW.date(),
                actor_ref="billing-test",
                correlation_id=str(uuid4()),
                occurred_at=billing.NOW,
                document_profile_code="credit.standard",
                document_profile_version="1",
                tax_snapshots=(tax,),
            ),
            numbering=billing.NUMBERING,
        )
        db.commit()
        credit = next(
            r.payload
            for r in _consequences(db, scope)
            if r.effect_kind == "credit_note_issued"
        )
        assert _roles(credit, "output_tax_unsettled")[0][1] == 500
        assert _roles(credit, "output_tax_settled")[0][1] == -400
        position = db.execute(
            select(models.PostingTaxPosition).where(
                models.PostingTaxPosition.document_id == invoice.id
            )
        ).scalar_one()

        def movements():
            return (
                db.execute(
                    select(models.PostingTaxMovement).where(
                        models.PostingTaxMovement.position_id == position.id
                    )
                )
                .scalars()
                .all()
            )

        assert sum(m.deferral_delta for m in movements()) == 0
        service.deallocate_settlement(
            db,
            scope=scope,
            command=DeallocationCommand(
                allocation.id, billing._money("90"), billing.NOW, str(uuid4())
            ),
        )
        db.commit()
        assert sum(m.deferral_delta for m in movements()) == Decimal("19")
        closeout_ref = f"closeout:credit:{note.id}"
        closeout = [m for m in movements() if m.allocation_ref == closeout_ref]
        assert sorted((m.kind, m.deferral_delta) for m in closeout) == [
            ("closeout", Decimal("-4")),
            ("uncloseout", Decimal("4")),
        ]
        void_group = service.void_document(
            db,
            scope=scope,
            document_id=note.id,
            actor_ref="billing-test",
            occurred_at=billing.NOW,
            source_ref=str(uuid4()),
        )
        db.commit()
        wire = next(
            r.payload
            for r in _consequences(db, scope)
            if r.posting_group_id == void_group.id
        )
        assert wire["exact_negation"] is False
        assert wire["reverses"] == credit["source"]
        assert _roles(wire, "output_tax_unsettled")[0][1] == -100
        assert _roles(wire, "output_tax_settled") == []
        rows = movements()
        assert sum(m.deferral_delta for m in rows) == Decimal("20")
        assert {m.id for m in rows if m.allocation_ref == closeout_ref} == {
            m.id for m in closeout
        }
        # The complete projected tax ledger ties to R, as if never paid or credited.
        consequences = _consequences(db, scope)
        for role, expected in (
            ("output_tax_unsettled", -2000),
            ("output_tax_settled", 0),
        ):
            assert (
                sum(
                    amount
                    for row in consequences
                    for _, amount in _roles(row.payload, role)
                )
                == expected
            )
        assert all(
            sum(line["amount"] for line in r.payload["lines"]) == 0
            for r in consequences
        )
        assert unprojected_fact_ids(db, scope=scope) == []


def _deallocated_credit_closeout(db, scope):
    """Real F1/F2/F3 commands: D=20, allocate 90, credit 30/tax 1, deallocate."""
    account, _, invoice = billing._seed_invoice(db, scope, suffix=str(uuid4()))
    settlement = _accept(db, scope, account, amount="200.00")
    group = service.allocate_settlement(
        db,
        scope=scope,
        command=AllocationCommand(
            settlement.id, invoice.id, billing._money("90"), billing.NOW, str(uuid4())
        ),
    )
    allocation = db.execute(
        select(models.AllocationEffect).where(
            models.AllocationEffect.posting_group_id == group.id
        )
    ).scalar_one()
    db.commit()
    tax = replace(
        billing._obligation_command(account.id, scope=scope).tax_snapshots[0],
        rate=Decimal("0.034483"),
        taxable_basis=billing._money("29"),
        tax_amount=billing._money("1"),
    )
    note = service.issue_credit_note(
        db,
        scope=scope,
        command=IssueCreditNote(
            original_document_id=invoice.id,
            pre_tax_amount=billing._money("29"),
            tax_amount=billing._money("1"),
            total_amount=billing._money("30"),
            reason="synthetic reverse-deallocation VAT regression",
            series_code="credit",
            reference_date=billing.NOW.date(),
            actor_ref="billing-test",
            correlation_id=str(uuid4()),
            occurred_at=billing.NOW,
            document_profile_code="credit.standard",
            document_profile_version="1",
            tax_snapshots=(tax,),
        ),
        numbering=billing.NUMBERING,
    )
    db.commit()
    position = db.execute(
        select(models.PostingTaxPosition).where(
            models.PostingTaxPosition.document_id == invoice.id
        )
    ).scalar_one()
    assert position.deferred == Decimal("20")
    assert position.basis == Decimal("120")
    credit = next(
        r.payload
        for r in _consequences(db, scope)
        if r.effect_kind == "credit_note_issued"
    )
    assert _roles(credit, "output_tax_unsettled")[0][1] == 500
    assert _roles(credit, "output_tax_settled")[0][1] == -400
    assert sum(m.deferral_delta for m in _tax_movements(db, position)) == 0
    deallocation = service.deallocate_settlement(
        db,
        scope=scope,
        command=DeallocationCommand(
            allocation.id, billing._money("90"), billing.NOW, str(uuid4())
        ),
    )
    db.commit()
    _assert_tax_position(
        db, position, note, remaining="19", open_amount="90", closeout="0"
    )
    assert sorted(
        (m.kind, m.deferral_delta)
        for m in _tax_movements(db, position)
        if m.allocation_ref == f"closeout:credit:{note.id}"
    ) == [("closeout", Decimal("-4")), ("uncloseout", Decimal("4"))]
    return invoice, settlement, note, deallocation, position


def _tax_movements(db, position):
    return (
        db.execute(
            select(models.PostingTaxMovement).where(
                models.PostingTaxMovement.position_id == position.id
            )
        )
        .scalars()
        .all()
    )


def _wire_for_group(db, scope, group):
    return (
        db.execute(
            select(models.PostingConsequence).where(
                models.PostingConsequence.tenant_id == scope.tenant_id,
                models.PostingConsequence.posting_group_id == group.id,
            )
        )
        .scalar_one()
        .payload
    )


def _assert_tax_position(db, position, note, *, remaining, open_amount, closeout):
    movements = _tax_movements(db, position)
    r = sum(m.deferral_delta for m in movements)
    opened = position.open_initial + sum(m.open_delta for m in movements if m.carrier)
    assert r == Decimal(remaining)
    assert opened == Decimal(open_amount)
    assert -sum(
        m.deferral_delta
        for m in movements
        if m.allocation_ref == f"closeout:credit:{note.id}"
    ) == Decimal(closeout)
    assert 0 <= r <= position.deferred
    assert 0 <= opened <= position.basis
    assert opened != 0 or r == 0


def _assert_tax_ledger(db, scope, *, unsettled, settled):
    consequences = _consequences(db, scope)
    for role, expected in (
        ("output_tax_unsettled", unsettled),
        ("output_tax_settled", settled),
    ):
        assert (
            sum(
                amount
                for row in consequences
                for _, amount in _roles(row.payload, role)
            )
            == expected
        )
    assert all(
        sum(line["amount"] for line in row.payload["lines"]) == 0
        for row in consequences
    )
    assert unprojected_fact_ids(db, scope=scope) == []


def _assert_exact_group_negation(db, position, *, original, reversal):
    """Every persisted predecessor movement is mirrored, including zero carriers."""
    movements = _tax_movements(db, position)
    originals = [m for m in movements if m.posting_group_id == original.id]
    inverses = [m for m in movements if m.posting_group_id == reversal.id]
    assert originals
    assert sorted(
        (
            m.position_id,
            m.kind,
            m.deferral_delta,
            m.current_delta,
            m.open_delta,
            m.carrier,
            m.allocation_ref,
        )
        for m in inverses
    ) == sorted(
        (
            m.position_id,
            "reverse",
            -m.deferral_delta,
            -m.current_delta,
            -m.open_delta,
            m.carrier,
            m.allocation_ref,
        )
        for m in originals
    )


def _posting_evidence(db, scope, position):
    return (
        sorted((r.id, r.consequence_digest) for r in _consequences(db, scope)),
        sorted(
            db.execute(
                select(models.AccountingFact.id).where(
                    models.AccountingFact.tenant_id == scope.tenant_id
                )
            ).scalars()
        ),
        sorted(m.id for m in _tax_movements(db, position)),
        len(_outbox(db)),
    )


def _assert_reverse_retry(db, scope, position, command, reversal):
    before = _posting_evidence(db, scope, position)
    replay = service.reverse_posting_group(db, scope=scope, command=command)
    db.commit()
    assert replay.id == reversal.id
    assert _posting_evidence(db, scope, position) == before


@pytest.mark.parametrize(
    "void_credit", [False, True], ids=["live-credit", "voided-credit"]
)
def test_reversing_deallocation_respects_credit_closeout_liveness(scratch, void_credit):
    """F1: a voided credit cannot regain its closeout; a live credit must regain it."""
    scope, url = _world(scratch)
    with billing._session(url, scope) as db:
        _, _, note, deallocation, position = _deallocated_credit_closeout(db, scope)
        predecessor = _wire_for_group(db, scope, deallocation)
        if void_credit:
            service.void_document(
                db,
                scope=scope,
                document_id=note.id,
                actor_ref="billing-test",
                occurred_at=billing.NOW,
                source_ref=str(uuid4()),
            )
            db.commit()
            _assert_tax_position(
                db, position, note, remaining="20", open_amount="120", closeout="0"
            )
        closeout_before = {
            m.id
            for m in _tax_movements(db, position)
            if m.allocation_ref == f"closeout:credit:{note.id}"
        }
        command = ReversePostingGroupCommand(deallocation.id, billing.NOW, str(uuid4()))
        reversal = service.reverse_posting_group(db, scope=scope, command=command)
        db.commit()
        wire = _wire_for_group(db, scope, reversal)
        assert reversal.reverses_group_id == deallocation.id
        assert wire["reverses"] == predecessor["source"]
        assert wire["exact_negation"] is (not void_credit)
        if void_credit:
            _assert_tax_position(
                db, position, note, remaining="5", open_amount="30", closeout="0"
            )
            assert {
                m.id
                for m in _tax_movements(db, position)
                if m.allocation_ref == f"closeout:credit:{note.id}"
            } == closeout_before
            assert _roles(wire, "output_tax_unsettled")[0][1] == 1500
            assert _roles(wire, "output_tax_settled")[0][1] == -1500
            _assert_tax_ledger(db, scope, unsettled=-500, settled=-1500)
        else:
            _assert_tax_position(
                db, position, note, remaining="0", open_amount="0", closeout="4"
            )
            assert [
                (ln["role"], ln["keys"], -ln["amount"]) for ln in wire["lines"]
            ] == [(ln["role"], ln["keys"], ln["amount"]) for ln in predecessor["lines"]]
            _assert_exact_group_negation(
                db, position, original=deallocation, reversal=reversal
            )
            _assert_tax_ledger(db, scope, unsettled=0, settled=-1900)
        _assert_reverse_retry(db, scope, position, command, reversal)


def test_reallocation_then_credit_void_keeps_the_r5_early_vat_limit(scratch):
    """F2 characterization: valid R=1 rather than formula R=5 (4 settled early)."""
    scope, url = _world(scratch)
    with billing._session(url, scope) as db:
        invoice, settlement, note, _, position = _deallocated_credit_closeout(db, scope)
        service.allocate_settlement(
            db,
            scope=scope,
            command=AllocationCommand(
                settlement.id,
                invoice.id,
                billing._money("90"),
                billing.NOW,
                str(uuid4()),
            ),
        )
        db.commit()
        _assert_tax_position(
            db, position, note, remaining="0", open_amount="0", closeout="0"
        )
        credit = next(
            r.payload
            for r in _consequences(db, scope)
            if r.effect_kind == "credit_note_issued"
        )
        source_ref = str(uuid4())
        void = service.void_document(
            db,
            scope=scope,
            document_id=note.id,
            actor_ref="billing-test",
            occurred_at=billing.NOW,
            source_ref=source_ref,
        )
        db.commit()
        _assert_tax_position(
            db, position, note, remaining="1", open_amount="30", closeout="0"
        )
        formula = position.deferred * Decimal("30") / position.basis
        assert formula == Decimal("5")
        assert formula - sum(
            m.deferral_delta for m in _tax_movements(db, position)
        ) == Decimal("4")
        wire = _wire_for_group(db, scope, void)
        assert wire["reverses"] == credit["source"]
        assert wire["exact_negation"] is False
        assert _roles(wire, "output_tax_unsettled")[0][1] == -100
        assert _roles(wire, "output_tax_settled") == []
        _assert_tax_ledger(db, scope, unsettled=-100, settled=-1900)
        before = _posting_evidence(db, scope, position)
        replay = service.void_document(
            db,
            scope=scope,
            document_id=note.id,
            actor_ref="billing-test",
            occurred_at=billing.NOW,
            source_ref=source_ref,
        )
        db.commit()
        assert replay.id == void.id
        assert _posting_evidence(db, scope, position) == before


def test_reversing_a_corrected_credit_void_is_exact_and_replay_safe(scratch):
    """F3: undo the netted void itself, preserving its exact lines and movements."""
    scope, url = _world(scratch)
    with billing._session(url, scope) as db:
        _, _, note, _, position = _deallocated_credit_closeout(db, scope)
        void = service.void_document(
            db,
            scope=scope,
            document_id=note.id,
            actor_ref="billing-test",
            occurred_at=billing.NOW,
            source_ref=str(uuid4()),
        )
        db.commit()
        predecessor = _wire_for_group(db, scope, void)
        assert predecessor["exact_negation"] is False
        _assert_tax_position(
            db, position, note, remaining="20", open_amount="120", closeout="0"
        )
        command = ReversePostingGroupCommand(void.id, billing.NOW, str(uuid4()))
        reversal = service.reverse_posting_group(db, scope=scope, command=command)
        db.commit()
        wire = _wire_for_group(db, scope, reversal)
        assert reversal.reverses_group_id == void.id
        assert wire["reverses"] == predecessor["source"]
        assert wire["exact_negation"] is True
        assert [(ln["role"], ln["keys"], -ln["amount"]) for ln in wire["lines"]] == [
            (ln["role"], ln["keys"], ln["amount"]) for ln in predecessor["lines"]
        ]
        _assert_exact_group_negation(db, position, original=void, reversal=reversal)
        _assert_tax_position(
            db, position, note, remaining="19", open_amount="90", closeout="0"
        )
        _assert_tax_ledger(db, scope, unsettled=-1900, settled=0)
        _assert_reverse_retry(db, scope, position, command, reversal)


def test_settlement_v2_carries_the_cash_destination(scratch):
    scope, url = _world(scratch)
    with billing._session(url, scope) as db:
        account, _, _ = billing._seed_invoice(db, scope, suffix=str(uuid4()))
        _accept(db, scope, account, v2="bank:operating-1")
        _accept(db, scope, account, v2=None)
        _accept(db, scope, account)
        db.commit()
        cash = [
            _roles(r.payload, "cash")[0][0]
            for r in _consequences(db, scope)
            if r.effect_kind == "settlement_accepted"
        ]
        assert sorted(cash, key=repr) == [
            {"destination": "bank:operating-1"},
            {"source": "integrator"},
            {"source": "integrator"},
        ]
    with pytest.raises(ValueError):
        AcceptSettlementV2(
            scope,
            uuid4(),
            "s",
            "k",
            "1",
            billing._money("1"),
            billing.NOW,
            billing.NOW,
            "provider_settled",
            billing._settlement_command(uuid4(), scope=scope).funding_lane,
            cash_destination_ref=" ",
        )


def test_withholding_discharge_is_keyed_on_the_frozen_tax_code_id(scratch):
    scope, url = _world(scratch)
    with billing._session(url, scope) as db:
        account, invoice_id, evidence = frozen._invoice(db, scope, elected=True)
        frozen._fund_credit(db, scope, account, "100.00")
        discharge = service.accept_withholding_discharge(
            db,
            scope=scope,
            command=frozen._discharge(account, invoice_id, scope, evidence),
        )
        db.commit()
        code = db.execute(
            text(
                "SELECT tax_code_id FROM mod_billing.document_withholding_components "
                "WHERE document_id = :d"
            ),
            {"d": invoice_id},
        ).scalar_one()
        by_kind = {r.effect_kind: r.payload for r in _consequences(db, scope)}
        wire = by_kind["withholding_accepted"]
        assert _roles(wire, "withholding_receivable") == [
            ({"tax_code_id": str(code)}, 500)
        ]
        assert sum(line["amount"] for line in wire["lines"]) == 0
        reversal = service.reverse_withholding_discharge(
            db,
            scope=scope,
            command=ReverseWithholdingDischarge(
                scope,
                discharge.id,
                str(uuid4()),
                str(uuid4()),
                "actor",
                "evidence",
                billing.NOW,
            ),
        )
        db.commit()
        undone = {r.effect_kind: r.payload for r in _consequences(db, scope)}[
            "withholding_reversed"
        ]
        assert undone["exact_negation"] is True
        assert undone["reverses"]["document_id"] == wire["source"]["document_id"]
        assert [(ln["role"], ln["keys"], -ln["amount"]) for ln in undone["lines"]] == [
            (ln["role"], ln["keys"], ln["amount"]) for ln in wire["lines"]
        ]
        assert reversal is not None


def test_platform_plane_has_no_intake_binding(scratch):
    from dotmac_billing.posting_store import PLATFORM_PLANE_PROJECTED

    assert PLATFORM_PLANE_PROJECTED is False
    scope = PlatformScope()
    with billing._session(scratch[2], scope) as db:
        account, _, _ = billing._seed_invoice(db, scope, suffix=str(uuid4()))
        assert _accept(db, scope, account) is not None


def test_consequence_rows_are_append_only(scratch):
    scope, url = _world(scratch)
    with billing._session(url, scope) as db:
        billing._seed_invoice(db, scope, suffix=str(uuid4()))
        for statement in (
            "UPDATE mod_billing.posting_consequences SET reason_code = 'x'",
            "DELETE FROM mod_billing.posting_consequences",
            "UPDATE mod_billing.posting_tax_movements SET kind = 'defer'",
        ):
            # trigger or missing grant
            with pytest.raises(ProgrammingError, match="permission denied"):
                db.execute(text(statement))
            db.rollback()


def test_platform_plane_refuses_a_cash_destination_it_cannot_carry(scratch):
    scope = PlatformScope()
    with billing._session(scratch[2], scope) as db:
        account, _, _ = billing._seed_invoice(db, scope, suffix=str(uuid4()))
        with pytest.raises(BillingRuleViolation) as refused:
            _accept(db, scope, account, v2="bank:operating-1")
        assert refused.value.code == "billing.cash_destination_unsupported"
        db.rollback()
