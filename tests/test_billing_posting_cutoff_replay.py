"""GAP-7 B2: cutoff and replay, SOURCE-PROJECTION layer only (dotmac-billing).

Synthetic scenario (adoption-2026-12-14/60.md): invoice INV-S1, gross 100.00 NGN,
VAT 7.5% inclusive, issued before the cutoff. 40.00 was paid on legacy before the
cutoff and is NOT re-posted; the open 60.00 is imported as a V5 opening
receivable inside window W, pre-seal. W is sealed. The 60.00 is then settled
post-seal on Starter. Tenant tax timing is ``on_settlement`` (billing never reads
it; accounting applies it, see ``test_billing_posting_projection_pg``).

Layers. This file proves the SRC layer only: the fact, its ``posting_consequences``
row, its outbox event and the pure ``project()`` result. It does NOT implement
C6b, C6c, C7b, C7c, C11 or C12, which are Accounting intake (ACC) or Integrator
delivery (INT) behaviour: dedup by source identity at intake, hold and release,
redelivery, reordering, intake states and the intake side of reconciliation. A
result here is a source projection, never "posted". The producer side of
reconciliation (D4) is billing's own ``(count, chain digest)`` for window W; it is
never combined with any intake state count.

Styles. ``unit`` = pure ``project()`` with a fake ``ProjectionSource`` (no
database). ``PG`` = migrated PostgreSQL through the same fixtures the existing
projection tests use. The PG tests use the opening fixture manifest (its imported
open items), so they assert structure and derive amounts from the data; the exact
INV-S1 amounts are carried by the unit tests.

PENDING M5/H2: the opening deferral D for INV-S1 (pro-rata or otherwise) and the
tax position the legacy-paid 40.00 carries are undecided. No test here asserts a
numeric D or the settled/unsettled split. Unit tests run over several arbitrary D
values to show the structure does not depend on D.

Case map: C1 C2 C3 C3a C4 C4a C5 C6 C7 C8 C9 C9a C10 and D1-D5 (see the test
names; each docstring names its case).
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from types import SimpleNamespace
from unittest import mock
from uuid import uuid4

import pytest
from dotmac_billing import models, posting_store, summarize_opening_seal
from dotmac_billing import posting_catalogue as cat
from dotmac_billing import posting_vat as vat
from dotmac_billing import service as s
from dotmac_billing.commands import AllocationCommand
from dotmac_billing.errors import BillingConflict, BillingRuleViolation
from dotmac_billing.posting_contract import (
    digest_of,
    sequence_ordered,
    sequence_parts,
)
from dotmac_billing.posting_projection import (
    AllocRow,
    DocPlan,
    ProjectionRefused,
    project,
)
from dotmac_kernel.idempotency import IdempotencyConflict
from dotmac_kernel.planes import ModulePlane
from sqlalchemy import select

from tests import test_billing_isolation as b
from tests import test_billing_opening_cash_import as cash
from tests import test_billing_opening_late_items_pg as li
from tests import test_billing_opening_receivable_import as ar
from tests import test_billing_posting_projection_opening_pg as op
from tests import test_billing_posting_projection_pg as pg
from tests import test_billing_posting_projection_unit as unit

scratch = li.scratch  # opening world: provisioned / sealed windows, ordinary role

# PENDING M5/H2: arbitrary candidate deferrals (not a ruling, not 4.19).
DEFERRALS = ("1.00", "3.33", "5.50")

ALLOWED_OPENING_ROLES = {"receivable", "customer_credit", "opening_clearing"}


@pytest.fixture(scope="module")
def plain():
    with b._scratch_database((ModulePlane.TENANT, ModulePlane.PLATFORM)) as urls:
        yield urls


# ------------------------------------------------------------------ unit helpers


class _Dest(unit.Fake):
    def cash_key(self, settlement_id):
        return (cat.DESTINATION, "bank:operating-1")


def _opened(fake, deferral):
    """INV-S1 as an imported part-paid item: total 100.00, open (= basis) 60.00."""
    doc_id = uuid4()
    doc, _ = vat.issue(
        doc_id,
        D("100.00"),
        D("60.00"),
        D("60.00"),
        {unit.VAT: (D(deferral), unit.VAT.value)},
        kind="opening",
    )
    doc.issued_on = unit.ISSUED
    fake.docs[doc_id] = doc
    fake.plans[doc_id] = DocPlan(
        doc_id,
        "invoice",
        unit.ISSUED,
        D("100.00"),
        None,
        (),
        {unit.VAT: (D(deferral), None)},
    )
    return doc_id, doc


def _sum(proj, role):
    return sum(line.amount for line in proj.lines if line.role == role)


def _roles(proj):
    return {line.role for line in proj.lines}


def _pay(fake, doc_id, amount=D("60.00")):
    """A payment: the receipt fact, then its application (two facts in billing)."""
    settlement = uuid4()
    receipt = project(
        unit._view(
            "settlement_accepted",
            effects=[("available_credit", amount)],
            settlement_id=settlement,
        ),
        fake,
    )
    applied = project(
        unit._view(
            "allocation",
            effects=[("receivable", -amount), ("available_credit", -amount)],
            allocs=(AllocRow(uuid4(), settlement, doc_id, amount, None, "allocation"),),
        ),
        fake,
    )
    return receipt, applied


def _assert_release_structure(proj, deferral):
    """Tax lines move output_tax_unsettled -> output_tax_settled only."""
    unsettled = _sum(proj, "output_tax_unsettled")
    settled = _sum(proj, "output_tax_settled")
    assert unsettled + settled == 0
    assert unsettled > 0  # PENDING M5/H2: amount not asserted
    # Unsettled + settled moved equals the deferral imported for the doc.
    assert unsettled == int(vat.quantize(D(deferral)).scaleb(2))  # derived, minor units
    assert "revenue" not in _roles(proj)
    assert sum(line.amount for line in proj.lines) == 0


# ---------------------------------------------------------------------- C1 unit


def test_c1_opening_import_of_the_open_60_is_clearing_form_unit():
    """C1: V5 import of the open 60.00 only (the legacy-paid 40.00 is absent)."""
    proj = project(
        unit._view("opening_account_imported", 5, [("receivable", D("60.00"))]),
        unit.Fake(),
    )
    assert proj.disposition == "opening"
    assert [(ln.role, dict(ln.keys), ln.amount) for ln in proj.lines] == [
        ("opening_clearing", {"lane": "receivable"}, -6000),
        ("receivable", {}, 6000),
    ]
    assert sum(ln.amount for ln in proj.lines) == 0
    assert not _roles(proj) & {
        "revenue",
        "cash",
        "output_tax_unsettled",
        "output_tax_settled",
    }
    assert {abs(ln.amount) for ln in proj.lines} == {6000}  # not 4000, not 10000


# ------------------------------------------------------------------- C3/C3a/C9


@pytest.mark.parametrize("deferral", DEFERRALS)
def test_c3_settlement_after_seal_unit(deferral):
    """C3 + C3a: cash +6000 / receivable -6000, tax moves unsettled->settled."""
    fake = _Dest()
    doc_id, doc = _opened(fake, deferral)
    receipt, applied = _pay(fake, doc_id)
    assert receipt.disposition == applied.disposition == "post"
    assert [
        (dict(ln.keys), ln.amount) for ln in receipt.lines if ln.role == "cash"
    ] == [({"destination": "bank:operating-1"}, 6000)]
    net: dict[str, int] = {}
    for proj in (receipt, applied):
        for ln in proj.lines:
            net[ln.role] = net.get(ln.role, 0) + ln.amount
    assert net["cash"] == 6000 and net["receivable"] == -6000
    assert net.get("customer_credit", 0) == 0
    assert "revenue" not in net
    _assert_release_structure(applied, deferral)
    # C3a: zero due; the remaining unsettled share R is 0.
    assert doc.open == 0
    assert all(p.remaining == 0 for p in doc.positions.values())


@pytest.mark.parametrize("deferral", DEFERRALS)
def test_c9_unapplied_cash_then_applied_later_unit(deferral):
    """C9: receipt is cash/customer_credit; the later application has no cash line."""
    fake = _Dest()
    doc_id, _doc = _opened(fake, deferral)
    receipt, applied = _pay(fake, doc_id)
    assert sorted((ln.role, ln.amount) for ln in receipt.lines) == [
        ("cash", 6000),
        ("customer_credit", -6000),
    ]
    assert sorted(
        (ln.role, ln.amount)
        for ln in applied.lines
        if ln.role in ("customer_credit", "receivable")
    ) == [
        ("customer_credit", 6000),
        ("receivable", -6000),
    ]
    assert "cash" not in _roles(applied)
    _assert_release_structure(applied, deferral)


@pytest.mark.parametrize("deferral", DEFERRALS)
def test_c9a_opening_unapplied_credit_applied_after_seal_unit(deferral):
    """C9a: V4 import of an unapplied 60.00 credit, applied after the seal."""
    fake = unit.Fake()
    doc_id, doc = _opened(fake, deferral)
    imported = project(
        unit._view("opening_cash_imported", 4, [("available_credit", D("60.00"))]),
        fake,
    )
    assert imported.disposition == "opening"
    assert sorted((ln.role, dict(ln.keys), ln.amount) for ln in imported.lines) == [
        ("customer_credit", {}, -6000),
        ("opening_clearing", {"lane": "available_credit"}, 6000),
    ]
    applied = project(
        unit._view(
            "opening_cash_applied",
            4,
            effects=[("receivable", D("-60.00")), ("available_credit", D("-60.00"))],
            allocs=(
                AllocRow(
                    uuid4(), None, doc_id, D("60.00"), None, "opening_cash_applied"
                ),
            ),
        ),
        fake,
    )
    assert applied.disposition == "post"
    assert "cash" not in _roles(applied)
    assert _sum(applied, "receivable") == -6000
    assert _sum(applied, "customer_credit") == 6000
    _assert_release_structure(applied, deferral)
    assert doc.open == 0


# --------------------------------------------------------------------- C8 unit


@pytest.mark.parametrize(
    "deferral,credit_tax",
    [("3.00", "3.00"), ("3.00", "1.00"), ("3.00", "0.00"), ("3.00", "4.00")],
)
def test_c8_credit_note_instead_of_payment_unit(deferral, credit_tax):
    """C8: a 60.00 credit note on INV-S1; R basis PENDING M5/H2."""
    fake = unit.Fake()
    doc_id, doc = _opened(fake, deferral)
    credit_id = uuid4()
    fake.plans[credit_id] = DocPlan(
        credit_id,
        "credit_note",
        unit.ISSUED + timedelta(days=4),
        D("60.00"),
        doc_id,
        (),
        {unit.VAT: (D(credit_tax), None)},
    )
    proj = project(
        unit._view(
            "credit_note_issued",
            effects=[("receivable", D("-60.00"))],
            document_id=credit_id,
        ),
        fake,
    )
    assert proj.disposition == "post"
    assert _sum(proj, "receivable") == -6000
    assert _sum(proj, "revenue") > 0
    assert sum(ln.amount for ln in proj.lines) == 0
    # PENDING M5/H2: amount not asserted. The unsettled share is fully reduced.
    assert _sum(proj, "output_tax_unsettled") == int(
        vat.quantize(D(deferral)).scaleb(2)
    )
    assert doc.open == 0 and all(p.remaining == 0 for p in doc.positions.values())
    assert "cash" not in _roles(proj)


# -------------------------------------------------------------------- C10 unit


def test_c10_reversal_of_a_never_projected_predecessor_unit():
    """C10: no consequence for the predecessor -> post, exact negation, no lines."""
    fake = unit.Fake()
    missing = uuid4()
    proj = project(unit._view("reversal", reverses_fact_id=missing), fake)
    assert (proj.disposition, proj.lines, proj.exact_negation) == ("post", (), True)
    assert proj.reverses.document_id == str(missing)


# ------------------------------------------------------------ C7 source ordering


def test_c7_source_order_is_the_sequence_not_a_prev_link_unit():
    """C7: chain order is by ``sequence`` (instant first); billing never reorders."""
    t1 = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    t3 = t1 + timedelta(days=3)
    account = str(uuid4())
    c1 = sequence_parts(t1, account, 1, 5, "f1")
    c3 = sequence_parts(t3, account, 1, 1, "f3")
    assert list(c1) < list(c3)
    rows = [(c3, "f3", "1", "b" * 64), (c1, "f1", "5", "a" * 64)]
    assert [i[0] for i in sequence_ordered(rows)] == ["f1", "f3"]
    assert [i[0] for i in sequence_ordered(rows[::-1])] == ["f1", "f3"]


@pytest.mark.xfail(
    strict=True,
    reason=(
        "60.md C7 says C3's `prev`/sequence references C1; the wire message has no "
        "`prev` field (posting_contract.PostingConsequence.document): order is "
        "carried by `sequence` only."
    ),
)
def test_c7_consequence_carries_a_prev_reference_unit():
    assert "prev" in unit._message().to_wire()


# ------------------------------------------------------------ opening world (PG)


def _import(scratch, w, command=None):
    with cash._session(scratch, w.url, w.scope) as db:
        receipt = cash._import_command(
            db,
            scope=w.scope,
            command=command or w.cmd,
            verifier=ar.evidence.TrustedVerifier(),
            version=2,
        )
        db.commit()
    return receipt


def _refused_import(scratch, w, command):
    with cash._session(scratch, w.url, w.scope) as db:
        with pytest.raises((BillingRuleViolation, BillingConflict)) as refused:
            cash._import_command(
                db,
                scope=w.scope,
                command=command,
                verifier=ar.evidence.TrustedVerifier(),
                version=2,
            )
        db.rollback()
    return refused.value


def _seal(scratch, w):
    with cash._session(scratch, w.url, w.scope) as db:
        cash._seal_window(db, w.scope)
        db.commit()


def _fresh_key(w):
    return replace(w.cmd, idempotency_key=str(uuid4()))


def _window_ref(db):
    return str(db.execute(select(models.OpeningWindow)).scalar_one().id)


def _imports(db, w):
    return op._consequences(db, w.scope, w.account, "opening_account_imported")


def _total(db, w):
    return len(op._consequences(db, w.scope))


def _wire_roles(wire):
    return {line["role"] for line in wire["lines"]}


def test_c1_opening_import_is_one_fact_one_consequence_pg(scratch):
    """C1 (PG): pre-seal V5 import inside W; clearing form, no revenue/tax/cash."""
    w = li._world(scratch, stage="provisioned")
    _import(scratch, w)
    with b._session(w.url, w.scope) as db:
        (row,) = _imports(db, w)
        wire = row.payload
        assert row.disposition == "opening"
        assert wire["opening"] == {
            "window_ref": _window_ref(db),
            "admission": "pre_seal",
        }
        assert sum(line["amount"] for line in wire["lines"]) == 0
        assert _wire_roles(wire) <= ALLOWED_OPENING_ROLES
        receivable = sum(
            ln["amount"] for ln in wire["lines"] if ln["role"] == "receivable"
        )
        clearing = [
            ln
            for ln in wire["lines"]
            if ln["role"] == "opening_clearing"
            and dict(ln["keys"]) == {"lane": "receivable"}
        ]
        assert receivable > 0 and [ln["amount"] for ln in clearing] == [-receivable]
        facts = db.execute(
            select(models.AccountingFact).where(
                models.AccountingFact.id == row.accounting_fact_id
            )
        ).scalars()
        assert len(list(facts)) == 1


def test_c2_seal_summary_includes_c1_and_refuses_later_writes_pg(scratch):
    """C2 (PG): summary count + chain; no held partitions; later V5 refused."""
    w = li._world(scratch, stage="provisioned")
    _import(scratch, w)
    _seal(scratch, w)
    with b._session(w.url, w.scope) as db:
        ref = _window_ref(db)
        summary = summarize_opening_seal(db, w.scope, window_ref=ref)
        (row,) = _imports(db, w)
        assert row.payload["opening"]["admission"] == "pre_seal"
        count, chained = op._independent_chain(db, w.scope, ref)
        assert (summary.pre_seal_count, summary.chained_digest) == (count, chained)
        assert summary.pre_seal_count >= 1
        assert summary.held_partition_keys == ()
        before = _total(db, w)
    refused = _refused_import(scratch, w, _fresh_key(w))
    assert refused.code == "billing.opening_window_sealed"
    with b._session(w.url, w.scope) as db:
        assert _total(db, w) == before


def test_c4_duplicate_opening_after_the_seal_pg(scratch):
    """C4 (PG): a new-key re-import is refused; the same-key retry is a replay.

    60.md says "the same V5 import ... refused". The real code answers an exact
    replay (same idempotency key) with the original receipt before admission
    (kernel lookup), and refuses a re-import under a new key.
    """
    w = li._world(scratch)  # imported + sealed
    with b._session(w.url, w.scope) as db:
        before = _total(db, w)
    assert _import(scratch, w) == w.receipt
    refused = _refused_import(scratch, w, _fresh_key(w))
    assert refused.code == "billing.opening_window_sealed"
    with b._session(w.url, w.scope) as db:
        assert _total(db, w) == before


def test_c4a_duplicate_opening_before_the_seal_is_a_noop_pg(scratch):
    """C4a (PG): the same import twice inside W pre-seal is one fact, one row."""
    w = li._world(scratch, stage="provisioned")
    first = _import(scratch, w)
    with b._session(w.url, w.scope) as db:
        before = _total(db, w)
        assert len(_imports(db, w)) == 1
    assert _import(scratch, w) == first
    with b._session(w.url, w.scope) as db:
        assert len(_imports(db, w)) == 1
        assert _total(db, w) == before
    # A new key is not a replay: the pristine-target and source-claim rules refuse.
    _refused_import(scratch, w, _fresh_key(w))
    with b._session(w.url, w.scope) as db:
        assert _total(db, w) == before


def _settle_first_open_item(w):
    """Fund and fully allocate the first imported open item, post-seal."""
    with b._session(w.url, w.scope) as db:
        first, _ = ar._bases(db, w.scope, w.receipt)
        remaining = ar._remaining(db, w.scope, first)
        settlement = li._fund(db, w, w.account, str(remaining))
        li._allocate(db, w, settlement, first.document_id, str(remaining))
        db.commit()
    return first.document_id, remaining


def test_c3_and_c3a_settlement_after_the_seal_pg(scratch):
    """C3 + C3a (PG): receipt and application post; R = 0 after full settlement."""
    w = li._world(scratch)
    document_id, remaining = _settle_first_open_item(w)
    minor = int(remaining.scaleb(2))
    with b._session(w.url, w.scope) as db:
        (receipt,) = op._consequences(db, w.scope, w.account, "settlement_accepted")
        (applied,) = op._consequences(db, w.scope, w.account, "allocation")
        assert receipt.disposition == applied.disposition == "post"
        assert receipt.payload["opening"] is None
        cash_lines = [ln for ln in receipt.payload["lines"] if ln["role"] == "cash"]
        assert [ln["amount"] for ln in cash_lines] == [minor]
        wire = applied.payload
        assert sum(ln["amount"] for ln in wire["lines"]) == 0
        assert "revenue" not in _wire_roles(wire) and "cash" not in _wire_roles(wire)
        unsettled = sum(
            ln["amount"] for ln in wire["lines"] if ln["role"] == "output_tax_unsettled"
        )
        settled = sum(
            ln["amount"] for ln in wire["lines"] if ln["role"] == "output_tax_settled"
        )
        # PENDING M5/H2: amount not asserted (the fixture item may carry no tax).
        assert unsettled + settled == 0 and unsettled >= 0
        # C3a: the item is closed.
        assert ar._remaining(db, w.scope, ar._bases(db, w.scope, w.receipt)[0]) == 0
        # R = 0 and unsettled+settled moved equals the deferral imported.
        P, M = models.PostingTaxPosition, models.PostingTaxMovement
        for position in db.execute(
            select(P).where(P.document_id == document_id)
        ).scalars():
            moves = list(
                db.execute(select(M).where(M.position_id == position.id)).scalars()
            )
            assert sum(m.deferral_delta for m in moves) == 0
            assert sum(m.current_delta for m in moves) == position.deferred
            assert {m.kind for m in moves} <= {"opening", "release"}


def test_d2_seal_twice_and_v5_after_the_seal_are_refused_pg(scratch):
    """D2 (PG): a second seal and a V5 write after the seal are refused."""
    w = li._world(scratch, stage="provisioned")
    _import(scratch, w)
    _seal(scratch, w)
    with b._session(w.url, w.scope) as db:
        ref = _window_ref(db)
        before = summarize_opening_seal(db, w.scope, window_ref=ref)
    with cash._session(scratch, w.url, w.scope) as db:
        with pytest.raises(BillingRuleViolation) as twice:
            cash._seal_window(db, w.scope)
        db.rollback()
    assert twice.value.code == "billing.opening_window_sealed"
    assert _refused_import(scratch, w, _fresh_key(w)).code == (
        "billing.opening_window_sealed"
    )
    with b._session(w.url, w.scope) as db:
        assert summarize_opening_seal(db, w.scope, window_ref=ref) == before


def test_d2_a_duplicate_sequence_in_a_seal_summary_is_refused_unit():
    """D2 (unit): ``opening_seal_sequence_duplicate`` fails closed."""
    from dotmac_billing import opening_window_queries as owq

    def payload(doc):
        return {
            "opening": {"window_ref": "w1", "admission": "pre_seal"},
            "sequence": ["same", "seq"],
            "source": {"document_id": doc, "version": "5", "fingerprint": "d" * 64},
        }

    db = mock.Mock()
    db.execute.return_value.scalars.return_value = [payload("a"), payload("b")]
    seal = SimpleNamespace(
        recorded_at=datetime(2026, 12, 1, tzinfo=UTC),
        command=SimpleNamespace(held_account_ids=()),
    )
    scope = SimpleNamespace(tenant_id=uuid4())
    with (
        mock.patch.object(
            owq, "get_opening_window", return_value=SimpleNamespace(window_id="w1")
        ),
        mock.patch.object(owq, "get_opening_window_seal", return_value=seal),
    ):
        with pytest.raises(BillingRuleViolation) as refused:
            summarize_opening_seal(db, scope, window_ref="w1")
    assert refused.value.code == "billing.opening_seal_sequence_duplicate"


def test_d4_producer_side_window_digest_is_stable_across_retries_pg(scratch):
    """D4 (PG): producer (count, chain) for W does not move on dup/conflicting retries.

    Producer side only. Intake states belong to accounting and are not combined.
    """
    w = li._world(scratch)  # imported + sealed
    with b._session(w.url, w.scope) as db:
        ref = _window_ref(db)
        before = summarize_opening_seal(db, w.scope, window_ref=ref)
        independent = op._independent_chain(db, w.scope, ref)
    assert (before.pre_seal_count, before.chained_digest) == independent
    assert _import(scratch, w) == w.receipt  # duplicate retry: replay
    _refused_import(scratch, w, _fresh_key(w))  # conflicting retry: refused
    _settle_first_open_item(w)  # post-seal rows are not pre_seal items
    with b._session(w.url, w.scope) as db:
        after = summarize_opening_seal(db, w.scope, window_ref=ref)
        assert (after.pre_seal_count, after.chained_digest) == (
            before.pre_seal_count,
            before.chained_digest,
        )
        assert op._independent_chain(db, w.scope, ref) == independent


def test_d1_c1_wire_identity_and_outbox_are_stable_pg(scratch):
    """D1 (C1): source identity and digest are stable on re-read; outbox matches."""
    w = li._world(scratch, stage="provisioned")
    _import(scratch, w)
    with b._session(w.url, w.scope) as db:
        (row,) = _imports(db, w)
        _assert_stable_identity(db, row)


# ------------------------------------------------------------- plain world (PG)


def _assert_stable_identity(db, row):
    wire = dict(row.payload)
    assert wire["digest"] == row.consequence_digest == digest_of(wire)
    fact = db.execute(
        select(models.AccountingFact).where(
            models.AccountingFact.id == row.accounting_fact_id
        )
    ).scalar_one()
    assert wire["source"] == {
        "owner": "billing",
        "document_kind": "accounting_fact",
        "document_id": str(fact.id),
        "version": str(fact.fact_version),
        "fingerprint": fact.fact_digest,
    }
    reread = db.execute(
        select(models.PostingConsequence)
        .where(models.PostingConsequence.id == row.id)
        .execution_options(populate_existing=True)
    ).scalar_one()
    assert reread.payload == wire and reread.consequence_digest == wire["digest"]
    events = [
        p[0]
        for p in pg._outbox(db)
        if p[0]["source"]["document_id"] == wire["source"]["document_id"]
    ]
    assert len(events) == 1  # billing enqueues one event per consequence
    assert events[0] == wire  # a relay re-send of this row is the same bytes
    assert events[0]["source"] == wire["source"]
    assert events[0]["digest"] == wire["digest"]


def test_c3_d1_c6_wire_identity_and_outbox_resend_pg(plain):
    """C3 / D1 / C6 (billing level): the outbox row is the stored consequence."""
    scope, url = pg._world(plain)
    with b._session(url, scope) as db:
        account, _, _ = b._seed_invoice(db, scope, suffix=str(uuid4()))
        key = str(uuid4())
        pg._accept(db, scope, account, source_key=key, v2="bank:operating-1")
        db.commit()
        rows = [
            r
            for r in pg._consequences(db, scope)
            if r.effect_kind == "settlement_accepted"
        ]
        assert len(rows) == 1
        _assert_stable_identity(db, rows[0])
        digest = rows[0].consequence_digest
        events = len(pg._outbox(db))
        # C6: a lost ack makes the relay publish the same row again. Billing writes
        # nothing: reading the outbox twice is identical, and a replay of the command
        # adds no event and no consequence.
        assert [p[0] for p in pg._outbox(db)] == [p[0] for p in pg._outbox(db)]
        pg._accept(db, scope, account, source_key=key, v2="bank:operating-1")
        db.commit()
        assert len(pg._outbox(db)) == events
        again = [
            r
            for r in pg._consequences(db, scope)
            if r.effect_kind == "settlement_accepted"
        ]
        assert [r.consequence_digest for r in again] == [digest]


def test_c5_duplicate_payment_command_is_idempotent_pg(plain):
    """C5: same settlement identity and same allocation command, twice."""
    scope, url = pg._world(plain)
    with b._session(url, scope) as db:
        account, _, invoice = b._seed_invoice(db, scope, suffix=str(uuid4()))
        key = str(uuid4())
        first = pg._accept(db, scope, account, source_key=key, v2="bank:operating-1")
        command = AllocationCommand(
            first.id, invoice.id, b._money("60"), b.NOW, str(uuid4())
        )
        group = s.allocate_settlement(db, scope=scope, command=command)
        db.commit()
        count = posting_store.count_posting_consequences(db, scope=scope)
        events = len(pg._outbox(db))
        again = pg._accept(db, scope, account, source_key=key, v2="bank:operating-1")
        same = s.allocate_settlement(db, scope=scope, command=command)
        db.commit()
        assert again.id == first.id and same.id == group.id
        assert posting_store.count_posting_consequences(db, scope=scope) == count
        assert len(pg._outbox(db)) == events
        receipts = [
            r
            for r in pg._consequences(db, scope)
            if r.effect_kind == "settlement_accepted"
        ]
        assert len(receipts) == 1
        assert (
            sum(1 for ln in receipts[0].payload["lines"] if ln["role"] == "cash") == 1
        )
    unique = {c.name for c in models.PostingConsequence.__table__.constraints}
    assert "uq_posting_consequences_fact" in unique  # one row per fact, by constraint


def test_c7_pg_sequences_are_distinct_and_carry_the_fact_identity(plain):
    """C7 (PG): each consequence's sequence is the fixed-width tuple of its fact."""
    scope, url = pg._world(plain)
    with b._session(url, scope) as db:
        account, _, _ = b._seed_invoice(db, scope, suffix=str(uuid4()))
        pg._accept(db, scope, account)
        db.commit()
        rows = pg._consequences(db, scope)
        assert len(rows) >= 2
        sequences = [tuple(r.payload["sequence"]) for r in rows]
        assert len(set(sequences)) == len(sequences)
        for r in rows:
            seq = r.payload["sequence"]
            assert len(seq) == 5
            assert seq[1] == str(r.billing_account_id).lower()
            assert seq[4] == str(r.accounting_fact_id).lower()


def test_d3_refused_projection_rolls_back_and_retry_yields_one_pair_pg(plain):
    """D3: ProjectionRefused fails the money command whole; the retry commits once."""
    scope, url = pg._world(plain)
    with b._session(url, scope) as db:
        account, _, _ = b._seed_invoice(db, scope, suffix=str(uuid4()))
        db.commit()
        key = str(uuid4())

        def counts():
            return (
                len(db.execute(select(models.AccountingFact.id)).all()),
                posting_store.count_posting_consequences(db, scope=scope),
                len(pg._outbox(db)),
            )

        before = counts()
        with mock.patch.object(
            posting_store,
            "project",
            side_effect=ProjectionRefused("settlement_unresolved"),
        ):
            with pytest.raises(BillingRuleViolation) as refused:
                pg._accept(db, scope, account, source_key=key)
        assert refused.value.code == "billing.settlement_unresolved"
        db.rollback()
        assert counts() == before
        pg._accept(db, scope, account, source_key=key)
        db.commit()
        facts, consequences, events = counts()
        assert (facts, consequences, events) == (
            before[0] + 1,
            before[1] + 1,
            before[2] + 1,
        )
        assert posting_store.unprojected_fact_ids(db, scope=scope) == []


def test_d5_conflicting_retry_never_mutates_the_original_consequence_pg(plain):
    """D5: same payment identity, different amount: refused; original untouched."""
    scope, url = pg._world(plain)
    with b._session(url, scope) as db:
        account, _, _ = b._seed_invoice(db, scope, suffix=str(uuid4()))
        key = str(uuid4())
        pg._accept(db, scope, account, source_key=key, amount="120.00")
        db.commit()
        (original,) = (
            r
            for r in pg._consequences(db, scope)
            if r.effect_kind == "settlement_accepted"
        )
        digest, payload, count = (
            original.consequence_digest,
            dict(original.payload),
            posting_store.count_posting_consequences(db, scope=scope),
        )
        with pytest.raises(IdempotencyConflict, match="different request"):
            pg._accept(db, scope, account, source_key=key, amount="130.00")
        db.rollback()
        (after,) = (
            r
            for r in pg._consequences(db, scope)
            if r.effect_kind == "settlement_accepted"
        )
        assert after.id == original.id
        assert after.consequence_digest == digest and dict(after.payload) == payload
        assert posting_store.count_posting_consequences(db, scope=scope) == count


def _settlement_state(db, scope):
    """Durable state relevant to the payment (the world holds only this one):
    its settlement_accepted consequences, their cash lines, the billing outbox
    payloads and the consequence total."""
    rows = [
        r for r in pg._consequences(db, scope) if r.effect_kind == "settlement_accepted"
    ]
    return {
        "consequences": sorted(
            (str(r.id), r.consequence_digest, repr(sorted(r.payload.items())))
            for r in rows
        ),
        "cash": sorted(
            ln["amount"]
            for r in rows
            for ln in r.payload["lines"]
            if ln["role"] == "cash"
        ),
        "outbox": [repr(row.payload) for row in pg._outbox(db)],
        "total": posting_store.count_posting_consequences(db, scope=scope),
    }


def test_d6_original_retry_after_a_refused_conflict_in_a_fresh_session_pg(plain):
    """D6 (PM14-CHECK2): original 120.00 accepted; the same key with 130.00 is
    refused and rolled back; the ORIGINAL request replayed in a fresh session
    returns the original settlement and adds no consequence, cash line or outbox
    event. Durable state is compared after commit, from a further fresh session."""
    scope, url = pg._world(plain)
    key = str(uuid4())
    with b._session(url, scope) as db:
        account, _, _ = b._seed_invoice(db, scope, suffix=str(uuid4()))
        original = pg._accept(db, scope, account, source_key=key, amount="120.00")
        db.commit()
        account_id, original_id = account.id, original.id
    with b._session(url, scope) as db:  # independent snapshot before the conflict
        before = _settlement_state(db, scope)
    assert len(before["consequences"]) == 1 and before["cash"] == [
        12000
    ]  # 120.00 in minor units
    with b._session(url, scope) as db:
        account = db.get(models.BillingAccount, account_id)
        with pytest.raises(IdempotencyConflict, match="different request"):
            pg._accept(db, scope, account, source_key=key, amount="130.00")
        db.rollback()
    with b._session(url, scope) as db:  # fresh session: replay the original
        account = db.get(models.BillingAccount, account_id)
        replayed = pg._accept(db, scope, account, source_key=key, amount="120.00")
        db.commit()
        assert replayed.id == original_id
    with b._session(url, scope) as db:  # durable state after commit
        after = _settlement_state(db, scope)
    assert after == before
