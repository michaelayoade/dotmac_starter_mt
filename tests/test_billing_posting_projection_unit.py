"""GAP-7 B1: the pure posting projection, share arithmetic, contract and catalogue.

No database. The projection is exercised through a fake ``ProjectionSource`` so
every row of design section 4 is checked as role lines in integer minor units.
"""

from __future__ import annotations

import dataclasses
import re
import typing
from datetime import date
from decimal import Decimal as D
from uuid import UUID, uuid4

import pytest
from dotmac_billing import posting_vat as vat
from dotmac_billing import service
from dotmac_billing.posting_contract import (
    PostingConsequence,
    PostingContractError,
    SourceIdentity,
    canonical_json_bytes,
    digest_of,
)
from dotmac_billing.posting_projection import (
    DISPATCH,
    AllocRow,
    DocPlan,
    FactView,
    LateItemView,
    NonCashView,
    Predecessor,
    ProjectionRefused,
    VarianceView,
    VatState,
    WithholdingView,
    carried_before,
    project,
)
from dotmac_posting_contracts import billing as cat

VAT = vat.TaxKey(cat.TREATMENT_CODE, "VAT7.5")
ISSUED = date(2026, 12, 1)


class Fake:
    def __init__(self) -> None:
        self.plans: dict[UUID, DocPlan] = {}
        self.docs: dict[UUID, vat.DocVat] = {}
        self.preds: dict[UUID, Predecessor] = {}
        self.tax_code: str | None = "11111111-1111-1111-1111-111111111111"

    def document_plan(self, document_id, *, strict=True):
        return self.plans[document_id]

    def vat_state(self, document_id, *, open_amount=None, settling=D(0)):
        return VatState(self.docs.get(document_id))

    def passed_on(self, settlement_id):
        return False

    def cash_key(self, settlement_id):
        return (cat.SOURCE, "paystack")

    def predecessor(self, fact_id):
        # A fact with no consequence is "unprojected", never absent.
        return self.preds.get(fact_id) or Predecessor(
            SourceIdentity(str(fact_id), "1", "d" * 64), "unprojected", (), ()
        )

    def withholding_tax_code(self, view):
        return self.tax_code

    def non_cash_category(self, grant_id):
        return "promo"


def _invoice(fake: Fake, *, net="100.00", tax="7.50", disc="0.00") -> UUID:
    doc_id = uuid4()
    total = D(net) + D(tax)
    fake.plans[doc_id] = DocPlan(
        doc_id,
        "invoice",
        ISSUED,
        total,
        None,
        (("internet", D(net), D(disc)),),
        {VAT: (D(tax), None)},
    )
    return doc_id


def _view(kind, version=1, effects=(), **kw) -> FactView:
    return FactView(version, kind, uuid4(), 2, tuple(effects), **kw)


def _issue_state(fake: Fake, doc_id: UUID) -> vat.DocVat:
    plan = fake.plans[doc_id]
    doc, _ = vat.issue(
        doc_id,
        plan.total,
        plan.total,
        plan.total,
        dict(plan.taxes),
        kind="defer",
    )
    doc.issued_on = plan.issued_on
    fake.docs[doc_id] = doc
    return doc


def _by_role(proj, role):
    return [(dict(line.keys), line.amount) for line in proj.lines if line.role == role]


def test_invoice_issue_lines_balance_and_defer_tax():
    fake = Fake()
    doc_id = _invoice(fake)
    proj = project(
        _view(
            "invoice_issued", effects=[("receivable", D("107.50"))], document_id=doc_id
        ),
        fake,
    )
    assert proj.disposition == "post" and sum(ln.amount for ln in proj.lines) == 0
    assert _by_role(proj, "receivable") == [({}, 10750)]
    assert _by_role(proj, "revenue") == [({"revenue_class": "internet"}, -10000)]
    assert _by_role(proj, "output_tax_unsettled") == [
        ({"document_issued_on": "2026-12-01", "treatment_code": "VAT7.5"}, -750)
    ]
    assert [m.kind for _, m in proj.movements] == ["defer"]
    assert len(proj.new_positions) == 1 and proj.new_positions[0].deferred == D("7.50")


def test_invoice_discount_is_gross_revenue_plus_sales_discount():
    fake = Fake()
    doc_id = _invoice(fake, net="90.00", tax="6.75", disc="10.00")
    proj = project(
        _view(
            "invoice_issued", effects=[("receivable", D("96.75"))], document_id=doc_id
        ),
        fake,
    )
    assert _by_role(proj, "revenue") == [({"revenue_class": "internet"}, -10000)]
    assert _by_role(proj, "sales_discount") == [({"revenue_class": "internet"}, 1000)]


def test_invoice_total_mismatch_is_refused_not_absorbed():
    fake = Fake()
    doc_id = _invoice(fake)
    with pytest.raises(ProjectionRefused) as refused:
        project(
            _view(
                "invoice_issued",
                effects=[("receivable", D("107.51"))],
                document_id=doc_id,
            ),
            fake,
        )
    assert refused.value.code == "posting_document_total_mismatch"


def test_full_allocation_takes_all_unsettled_tax():
    fake = Fake()
    doc_id = _invoice(fake)
    _issue_state(fake, doc_id)
    view = _view(
        "allocation",
        effects=[("receivable", D("-107.50")), ("available_credit", D("-107.50"))],
        allocs=(AllocRow(uuid4(), uuid4(), doc_id, D("107.50"), None, "allocation"),),
    )
    proj = project(view, fake)
    assert _by_role(proj, "receivable") == [({}, -10750)]
    assert _by_role(proj, "customer_credit") == [({}, 10750)]
    keys = {"document_issued_on": "2026-12-01", "treatment_code": "VAT7.5"}
    assert _by_role(proj, "output_tax_unsettled") == [(keys, 750)]
    assert _by_role(proj, "output_tax_settled") == [(keys, -750)]


def test_partial_allocation_is_half_even_and_last_takes_all():
    fake = Fake()
    doc_id = _invoice(fake, net="100.00", tax="7.50")
    doc = _issue_state(fake, doc_id)
    first = project(
        _view(
            "allocation",
            effects=[("receivable", D("-10.00")), ("available_credit", D("-10.00"))],
            allocs=(
                AllocRow(uuid4(), uuid4(), doc_id, D("10.00"), None, "allocation"),
            ),
        ),
        fake,
    )
    # 10 x 7.50 / 107.50 = 0.6976... -> 0.70
    assert _by_role(first, "output_tax_settled")[0][1] == -70
    last = project(
        _view(
            "allocation",
            effects=[("receivable", D("-97.50")), ("available_credit", D("-97.50"))],
            allocs=(
                AllocRow(uuid4(), uuid4(), doc_id, D("97.50"), None, "allocation"),
            ),
        ),
        fake,
    )
    assert _by_role(last, "output_tax_settled")[0][1] == -680  # the rest: 7.50 - 0.70
    assert doc.open == 0 and all(p.remaining == 0 for p in doc.positions.values())


def test_credit_note_debits_unsettled_tax_and_closes_out():
    fake = Fake()
    doc_id = _invoice(fake)
    _issue_state(fake, doc_id)
    credit_id = uuid4()
    fake.plans[credit_id] = DocPlan(
        credit_id,
        "credit_note",
        date(2026, 12, 5),
        D("107.50"),
        doc_id,
        (),
        {VAT: (D("7.50"), None)},
    )
    proj = project(
        _view(
            "credit_note_issued",
            effects=[("receivable", D("-107.50"))],
            document_id=credit_id,
        ),
        fake,
    )
    assert _by_role(proj, "receivable") == [({}, -10750)]
    assert _by_role(proj, "revenue") == [({"revenue_class": "internet"}, 10000)]
    keys = {
        "document_issued_on": "2026-12-01",
        "treatment_code": "VAT7.5",
    }  # the INVOICE's date
    assert _by_role(proj, "output_tax_unsettled") == [(keys, 750)]
    assert sum(ln.amount for ln in proj.lines) == 0


def test_an_asset_sale_and_its_credit_note_are_never_revenue():
    fake = Fake()
    doc_id, credit_id = uuid4(), uuid4()
    sold = ((cat.ASSET_SALE, D("90.00"), D("10.00")),)
    fake.plans[doc_id] = DocPlan(
        doc_id, "invoice", ISSUED, D("97.50"), None, sold, {VAT: (D("7.50"), None)}
    )
    proj = project(
        _view(
            "invoice_issued", effects=[("receivable", D("97.50"))], document_id=doc_id
        ),
        fake,
    )
    # the discount is off the one line: nothing on revenue or sales_discount
    assert _by_role(proj, cat.ASSET_SALE) == [({}, -9000)]
    assert not _by_role(proj, "revenue") and not _by_role(proj, "sales_discount")
    _issue_state(fake, doc_id)
    fake.plans[credit_id] = DocPlan(
        credit_id,
        "credit_note",
        ISSUED,
        D("97.50"),
        doc_id,
        (),
        {VAT: (D("7.50"), None)},
    )
    proj = project(
        _view(
            "credit_note_issued",
            effects=[("receivable", D("-97.50"))],
            document_id=credit_id,
        ),
        fake,
    )
    assert _by_role(proj, cat.ASSET_SALE) == [({}, 9000)]
    assert not _by_role(proj, "revenue")


def test_credit_against_a_document_with_no_revenue_class_is_unclassified():
    fake = Fake()
    imported = uuid4()
    fake.plans[imported] = DocPlan(
        imported, "invoice", ISSUED, D("107.50"), None, (), {VAT: (D("7.50"), None)}
    )
    doc, _ = vat.issue(
        imported,
        D("107.50"),
        D("107.50"),
        D("107.50"),
        {VAT: (D("7.50"), None)},
        kind="opening",
    )
    doc.issued_on = ISSUED
    fake.docs[imported] = doc
    credit_id = uuid4()
    fake.plans[credit_id] = DocPlan(
        credit_id,
        "credit_note",
        date(2026, 12, 5),
        D("10.75"),
        imported,
        (),
        {VAT: (D("0.75"), None)},
    )
    proj = project(
        _view(
            "credit_note_issued",
            effects=[("receivable", D("-10.75"))],
            document_id=credit_id,
        ),
        fake,
    )
    # Its own key NAME, so a revenue_class wildcard can never absorb it (R B1 M6).
    assert _by_role(proj, "revenue") == [({"unkeyed_reason": "no_revenue_class"}, 1000)]
    (line,) = (ln for ln in proj.lines if ln.role == "revenue")
    assert line.memo_code == "no_revenue_class"
    assert sum(ln.amount for ln in proj.lines) == 0


def test_settlement_cash_residual_uses_the_cash_key():
    fake = Fake()
    proj = project(
        _view(
            "settlement_accepted",
            effects=[("available_credit", D("50.00"))],
            settlement_id=uuid4(),
        ),
        fake,
    )
    assert _by_role(proj, "customer_credit") == [({}, -5000)]
    assert _by_role(proj, "cash") == [({"source": "paystack"}, 5000)]
    refund = project(
        _view(
            "refund",
            effects=[("available_credit", D("-50.00"))],
            allocs=(AllocRow(uuid4(), uuid4(), None, D("50.00"), None, "refund"),),
        ),
        fake,
    )
    assert _by_role(refund, "cash") == [({"source": "paystack"}, -5000)]


def test_lane_neutral_fact_is_no_posting_with_no_lines():
    fake = Fake()
    proj = project(_view("reallocation"), fake)
    assert (
        proj.disposition == "no_posting"
        and proj.reason == "lane_neutral"
        and proj.lines == ()
    )


def test_withholding_keys_on_tax_code_id_and_refuses_unresolved():
    fake = Fake()
    doc_id = _invoice(fake)
    _issue_state(fake, doc_id)
    wht = WithholdingView(uuid4(), doc_id, D("5.00"), "tax", "det", "comp")
    proj = project(
        _view("withholding_accepted", 2, [("receivable", D("-5.00"))], withholding=wht),
        fake,
    )
    assert _by_role(proj, "withholding_receivable") == [
        ({"tax_code_id": fake.tax_code}, 500)
    ]
    assert sum(ln.amount for ln in proj.lines) == 0
    fake.tax_code = None
    with pytest.raises(ProjectionRefused) as refused:
        project(
            _view(
                "withholding_accepted", 2, [("receivable", D("-5.00"))], withholding=wht
            ),
            fake,
        )
    assert refused.value.code == "wht_tax_code_unresolved"


def test_reversal_is_the_exact_negation_of_the_predecessor():
    fake = Fake()
    doc_id = _invoice(fake)
    issue_view = _view(
        "invoice_issued", effects=[("receivable", D("107.50"))], document_id=doc_id
    )
    issued = project(issue_view, fake)
    pred = Predecessor(
        SourceIdentity(str(issue_view.fact_id), "1", "a" * 64),
        "post",
        issued.lines,
        tuple(issued.movements),
    )
    fake.preds[issue_view.fact_id] = pred
    proj = project(
        _view(
            "reversal",
            effects=[("receivable", D("-107.50"))],
            reverses_fact_id=issue_view.fact_id,
        ),
        fake,
    )
    assert proj.exact_negation and proj.reverses == pred.identity
    assert [(ln.role, ln.keys, ln.amount) for ln in proj.lines] == [
        (ln.role, ln.keys, -ln.amount) for ln in issued.lines
    ]
    assert [m.deferral_delta for _, m in proj.movements] == [-D("7.50")]
    # A predecessor billing never projected: reverse its posting exactly, no lines.
    missing = uuid4()
    gone = project(_view("reversal", reverses_fact_id=missing), fake)
    assert (gone.disposition, gone.lines, gone.exact_negation) == ("post", (), True)
    assert gone.reverses.document_id == str(missing) and gone.reason is None


def test_non_cash_grant_apply_and_reduction():
    fake = Fake()
    doc_id = _invoice(fake)
    _issue_state(fake, doc_id)
    grant, apply_ = uuid4(), uuid4()
    effects = (
        NonCashView(uuid4(), grant, "grant", None, D("20.00"), None),
        NonCashView(apply_, grant, "application", doc_id, D("-20.00"), None),
    )
    proj = project(
        _view(
            "non_cash_credit_granted",
            3,
            [("receivable", D("-20.00"))],
            non_cash=effects,
        ),
        fake,
    )
    assert _by_role(proj, "non_cash_credit_cost") == [({"category": "promo"}, 2000)]
    assert _by_role(proj, "customer_credit") == []  # the grant and the application net
    assert sum(ln.amount for ln in proj.lines) == 0
    reduction = project(
        _view(
            "non_cash_credit_reduced",
            3,
            non_cash=(
                NonCashView(uuid4(), grant, "unused_reduction", None, D("-5.00"), None),
            ),
        ),
        fake,
    )
    assert _by_role(reduction, "non_cash_credit_cost") == [
        ({"category": "promo"}, -500)
    ]
    assert _by_role(reduction, "customer_credit") == [({}, 500)]


def test_opening_imports_are_clearing_form_and_refund_is_a_post():
    fake = Fake()
    proj = project(
        _view(
            "opening_account_imported",
            5,
            [("receivable", D("30.00")), ("available_credit", D("10.00"))],
        ),
        fake,
    )
    assert proj.disposition == "opening"
    assert _by_role(proj, "opening_clearing") == [
        ({"lane": "available_credit"}, 1000),
        ({"lane": "receivable"}, -3000),
    ]
    refund = project(
        _view("opening_cash_refunded", 4, [("available_credit", D("-5.00"))]), fake
    )
    assert refund.disposition == "post"
    assert _by_role(refund, "cash") == [({"source": "opening_refund"}, -500)]


def test_variance_and_late_items():
    fake = Fake()
    rec = project(
        _view(
            "opening_variance_recorded",
            6,
            variance=VarianceView("receivable", D("4.00"), None),
        ),
        fake,
    )
    assert rec.disposition == "opening" and sum(ln.amount for ln in rec.lines) == 0
    fixed = project(
        _view(
            "opening_variance_position_corrected",
            6,
            variance=VarianceView("receivable", D("4.00"), None),
        ),
        fake,
    )
    assert fixed.disposition == "no_posting"
    won = project(
        _view(
            "opening_variance_recognised",
            6,
            variance=VarianceView("receivable", D("4.00"), "bad_debt"),
        ),
        fake,
    )
    assert _by_role(won, "receivable") == []  # posts to suspense{lane} instead
    assert _by_role(won, "opening_variance_suspense") == [
        ({"lane": "receivable"}, -400)
    ]
    assert _by_role(won, "opening_variance_target") == [
        ({"gl_target_class": "bad_debt"}, 400)
    ]
    debit = project(
        _view(
            "opening_late_debit_recorded",
            7,
            [("receivable", D("12.00"))],
            late=LateItemView("debit", uuid4()),
        ),
        fake,
    )
    assert _by_role(debit, "opening_clearing") == [({"lane": "late"}, -1200)]


def test_every_fact_kind_has_a_handler_and_unknown_is_refused():
    kinds = set(typing.get_args(service._AccountingEffectKind))
    covered = {kind for _, kind in DISPATCH}
    assert covered == kinds, (kinds - covered, covered - kinds)
    with pytest.raises(ProjectionRefused) as refused:
        project(_view("invented_kind", 9), Fake())
    assert refused.value.code == "posting_unknown_fact_kind"


# ------------------------------------------------------------------ shares


def test_unrelease_restores_exactly_and_invariants_refuse():
    doc, _ = vat.issue(
        "d",
        D("107.50"),
        D("107.50"),
        D("107.50"),
        {VAT: (D("7.50"), None)},
        kind="defer",
    )
    take = vat.release(doc, D("40.00"), "a1")
    vat.apply(doc, take)
    back = vat.unrelease(doc, D("40.00"), "a1", "a2")
    vat.apply(doc, back)
    assert doc.positions[VAT].remaining == D("7.50") and doc.open == D("107.50")
    with pytest.raises(vat.ShareRefused):
        vat.release(doc, D("200.00"), "x")


def test_negate_is_the_mirror():
    doc, moves = vat.issue(
        "d", D("10"), D("10"), D("10"), {VAT: (D("1.00"), None)}, kind="defer"
    )
    mirrored = vat.negate(moves)
    assert [m.deferral_delta for m in mirrored] == [-m.deferral_delta for m in moves]
    assert all(m.kind == "reverse" for m in mirrored)


def test_apportion_is_exact():
    parts = vat.apportion(
        D("10.00"),
        {
            vat.TaxKey("c", "a"): D(1),
            vat.TaxKey("c", "b"): D(1),
            vat.TaxKey("c", "c"): D(1),
        },
    )
    assert sum(parts.values()) == D("10.00")


# ---------------------------------------------------------------- contract


def _message(**over) -> PostingConsequence:
    from datetime import UTC, datetime

    at = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    fields = {
        "source": SourceIdentity("f1", "1", "a" * 64),
        "partition_key": "acct",
        "sequence": ("x",),
        "occurred_at": at,
        "committed_at": at,
        "currency": "NGN",
        "minor_units": 2,
        "disposition": "post",
        "reason_code": None,
        "lines": (),
    }
    from dotmac_billing.posting_contract import ConsequenceLine

    fields["lines"] = (
        ConsequenceLine("receivable", (), 100),
        ConsequenceLine("revenue", (("revenue_class", "x"),), -100),
    )
    fields.update(over)
    return PostingConsequence(**fields)


def test_digest_is_sha256_of_canonical_json_and_key_order_independent():
    wire = _message().to_wire()
    assert wire["digest"] == digest_of(wire)
    body = {k: v for k, v in wire.items() if k != "digest"}
    import hashlib

    assert wire["digest"] == hashlib.sha256(canonical_json_bytes(body)).hexdigest()
    assert re.fullmatch(r"[0-9a-f]{64}", wire["digest"])
    assert wire["occurred_at"] == "2026-12-01T10:00:00.000000Z"


def test_contract_refuses_the_shapes_the_intake_refuses():
    from dotmac_billing.posting_contract import ConsequenceLine

    for amount in (0, 2**53, True, 1.5):
        with pytest.raises(PostingContractError):
            ConsequenceLine("receivable", (), amount)  # type: ignore[arg-type]
    with pytest.raises(PostingContractError):  # no_posting carries no lines (R1 D2)
        _message(disposition="no_posting", reason_code="lane_neutral")
    with pytest.raises(PostingContractError):  # opening needs its object (R1 D3)
        _message(disposition="opening")
    with pytest.raises(PostingContractError):
        dataclasses.replace(_message(), lines=_message().lines[:1]).to_wire()


# ---------------------------------------------------------------- catalogue


def test_catalogue_obeys_the_published_rules():
    data = cat.catalogue_data()
    roles = {r["role"]: r for r in data["roles"]}
    name = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
    for role in roles.values():
        assert name.fullmatch(role["role"])
        assert all(
            name.fullmatch(k) for k in (*role["mapping_keys"], *role["required_keys"])
        )
        if role["tax_phase"]:
            assert (
                cat.ISSUE_DATE_KEY in role["required_keys"]
                and not role["wildcard_allowed"]
            )
    phased = [r for r in roles.values() if r["tax_phase"]]
    assert sorted(r["tax_phase"] for r in phased) == ["deferred", "due"]
    assert len({tuple(sorted(r["mapping_keys"])) for r in phased}) == 1
    wht = roles["withholding_receivable"]
    assert wht["allowed_classes"] == ["ASSET"] and not wht["wildcard_allowed"]
    assert wht["mapping_keys"] == ["tax_code_id"]


def test_every_role_the_projection_emits_is_declared():
    declared = {role["role"] for role in cat.catalogue_data()["roles"]}
    fake = Fake()
    doc_id = _invoice(fake)
    emitted = set()
    for view in (
        _view(
            "invoice_issued", effects=[("receivable", D("107.50"))], document_id=doc_id
        ),
        _view(
            "settlement_accepted",
            effects=[("prepaid_funding", D("1.00"))],
            settlement_id=uuid4(),
        ),
        _view("opening_account_imported", 5, [("receivable", D("3.00"))]),
    ):
        emitted |= {line.role for line in project(view, fake).lines}
    assert emitted <= declared and {"prepaid_funding", "opening_clearing"} <= emitted


def test_serialised_amounts_are_integer_literals_never_floats():
    import json
    from decimal import Decimal as Dec

    fake = Fake()
    doc_id = _invoice(fake, net="100.00", tax="7.50")
    proj = project(
        _view(
            "invoice_issued",
            effects=[("receivable", Dec("107.50"))],
            document_id=doc_id,
        ),
        fake,
    )
    message = PostingConsequence(
        SourceIdentity("f1", "1", "a" * 64),
        "acct",
        ("s",),
        __import__("datetime").datetime(2026, 12, 1, tzinfo=__import__("datetime").UTC),
        __import__("datetime").datetime(2026, 12, 1, tzinfo=__import__("datetime").UTC),
        "NGN",
        2,
        proj.disposition,
        proj.reason,
        proj.lines,
    )
    wire = message.to_wire()
    assert all(type(line["amount"]) is int for line in wire["lines"])
    text = canonical_json_bytes(dict(wire)).decode()
    assert '"amount":10750' in text and '"amount":10750.' not in text

    def refuse_float(literal: str) -> float:
        raise AssertionError(f"float literal in wire form: {literal}")

    json.loads(text, parse_float=refuse_float)  # any 1075.0 / 1e3 would raise


@pytest.mark.parametrize("lane", ["receivable", "customer_credit", "prepaid_funding"])
@pytest.mark.parametrize("variance", [D("4.00"), D("-4.00")])
def test_recorded_then_recognised_variance_nets_the_suspense_to_zero(lane, variance):
    """``recognised`` posts against ``opening_variance_suspense{lane}`` (R2c), the
    negation of what ``recorded`` put there, so the suspense nets to 0 on every
    lane whatever the sign of V; no lane-role line is emitted by a V6 fact."""
    fake = Fake()
    recorded = project(
        _view(
            "opening_variance_recorded", 6, variance=VarianceView(lane, variance, None)
        ),
        fake,
    )
    won = project(
        _view(
            "opening_variance_recognised",
            6,
            variance=VarianceView(lane, variance, "bad_debt"),
        ),
        fake,
    )

    def suspense(proj):
        return sum(
            ln.amount for ln in proj.lines if ln.role == "opening_variance_suspense"
        )

    assert suspense(recorded) + suspense(won) == 0
    assert all(
        ln.keys == (("lane", lane),)
        for ln in won.lines
        if ln.role == "opening_variance_suspense"
    )
    for proj in (recorded, won):
        assert not {"receivable", "customer_credit", "prepaid_funding"} & {
            ln.role for ln in proj.lines
        }
        assert sum(ln.amount for ln in proj.lines) == 0
    voided = project(
        _view(
            "opening_variance_voided", 6, variance=VarianceView(lane, variance, None)
        ),
        fake,
    )
    assert [ln.amount for ln in voided.lines] == [-ln.amount for ln in recorded.lines]


def test_summary_chain_is_the_documented_rule_and_pre_seal_items_are_selected():
    import hashlib
    import json

    from dotmac_billing.posting_contract import sequence_ordered, summary_chain_digest
    from dotmac_billing.posting_seal import pre_seal_items

    items = [("f1", "1", "a" * 64), ("f2", "5", "b" * 64), ("f|3", "1", "c" * 64)]
    expected = "0" * 64
    for item in items:  # independent restatement of the rule
        expected = hashlib.sha256(
            json.dumps(
                [expected, *item], separators=(",", ":"), ensure_ascii=False
            ).encode()
        ).hexdigest()
    assert summary_chain_digest(items) == expected
    assert summary_chain_digest([]) == "0" * 64
    # The chain function is order-SENSITIVE: it never sorts.
    assert summary_chain_digest(items[::-1]) != expected

    def payload(doc, sequence, admission, window="w1"):
        opening = (
            None
            if admission is None
            else {"window_ref": window, "admission": admission}
        )
        return {
            "opening": opening,
            "sequence": sequence,
            "source": {"document_id": doc, "version": "5", "fingerprint": "d" * 64},
        }

    rows = pre_seal_items(
        [
            payload("late", ["b", "9"], "pre_seal"),
            payload("early", ["b", "10"], "pre_seal"),
            payload("post", ["a"], "post_seal"),
            payload("held", ["a"], "held_release"),
            payload("other", ["a"], "pre_seal", window="w2"),
            payload("plain", ["a"], None),
        ],
        "w1",
    )
    assert sorted(r[1] for r in rows) == ["early", "late"]
    # End to end, ``sequence_ordered`` makes the result independent of input order,
    # and code point order puts "10" before "9".
    forward = summary_chain_digest(sequence_ordered(rows))
    assert summary_chain_digest(sequence_ordered(list(reversed(rows)))) == forward
    assert [i[0] for i in sequence_ordered(rows)] == ["early", "late"]


def test_duplicate_sequences_in_a_seal_summary_fail_closed():
    from datetime import UTC, datetime
    from types import SimpleNamespace
    from unittest import mock

    from dotmac_billing import opening_window_queries as owq
    from dotmac_billing.errors import BillingRuleViolation
    from dotmac_billing.posting_seal import summarize_opening_seal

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


@pytest.mark.parametrize("deallocated", [False, True])
def test_credit_void_mirrors_only_live_closeout_and_preserves_unpositioned_tax(
    deallocated,
):
    fake = Fake()
    invoice_id = _invoice(fake, tax="20.00")
    doc = _issue_state(fake, invoice_id)
    vat.apply(doc, vat.release(doc, D("90"), "payment"))
    assert doc.positions[VAT].remaining == D("5")
    other = vat.TaxKey(cat.TREATMENT_CODE, "other")
    note = uuid4()
    fake.plans[note] = DocPlan(
        note,
        "credit_note",
        date(2026, 12, 5),
        D("30"),
        invoice_id,
        (),
        {VAT: (D("1"), None), other: (D("2"), None)},
    )
    credit = _view(
        "credit_note_issued", effects=[("receivable", D("-30"))], document_id=note
    )
    original = project(credit, fake)
    pred = Predecessor(
        SourceIdentity(str(credit.fact_id), "1", "a" * 64),
        "post",
        original.lines,
        tuple(original.movements),
    )
    fake.preds[credit.fact_id] = pred
    tag = vat.CLOSEOUT_PREFIX + f"credit:{note}"
    assert doc.closeouts[tag][VAT] == D("4")
    if deallocated:
        vat.apply(doc, vat.unrelease(doc, D("90"), "payment", "payment"))
        assert doc.closeouts[tag][VAT] == 0
    # Another closeout with a different tag must never be used for this note.
    doc.closeouts[vat.CLOSEOUT_PREFIX + "other"][VAT] = D("3")
    reversal = project(
        _view(
            "reversal",
            effects=[("receivable", D("30"))],
            reverses_fact_id=credit.fact_id,
        ),
        fake,
    )
    assert reversal.reverses == pred.identity
    assert reversal.exact_negation is (not deallocated)
    assert sum(line.amount for line in reversal.lines) == 0
    assert _by_role(reversal, cat.RECEIVABLE) == [({}, 3000)]
    assert _by_role(reversal, cat.REVENUE) == [({"revenue_class": "internet"}, -2700)]
    keys = {"document_issued_on": str(ISSUED), "treatment_code": VAT.value}
    assert _by_role(reversal, cat.OUTPUT_TAX_UNSETTLED) == [
        (keys, -100 if deallocated else -500)
    ]
    settled = [(dict(keys, treatment_code=other.value), -200)]
    if not deallocated:
        settled.insert(0, (keys, 400))
    assert _by_role(reversal, cat.OUTPUT_TAX_SETTLED) == settled
    moves = tuple(m for d, m in reversal.movements if d == invoice_id)
    assert [m.deferral_delta for m in moves if m.allocation_ref == tag] == (
        [] if deallocated else [D("4")]
    )
    vat.apply(doc, moves)
    assert (doc.open, doc.positions[VAT].remaining) == (
        (D("120"), D("20")) if deallocated else (D("30"), D("5"))
    )
    assert doc.closeouts[tag][VAT] == 0


@pytest.mark.parametrize(
    "damage", ["missing_doc", "wrong_key", "absent_tag", "negative", "excess"]
)
def test_closeout_reversal_refuses_missing_or_inconsistent_state(damage):
    fake = Fake()
    invoice_id = _invoice(fake)
    doc = _issue_state(fake, invoice_id)
    fact_id = uuid4()
    tag = vat.CLOSEOUT_PREFIX + "credit:test"
    move = vat.Move(VAT, "closeout", D("-4"), D("4"), allocation_ref=tag)
    fake.preds[fact_id] = Predecessor(
        SourceIdentity(str(fact_id), "1", "a" * 64),
        "post",
        (),
        ((invoice_id, move),),
    )
    if damage == "missing_doc":
        del fake.docs[invoice_id]
    elif damage == "wrong_key":
        doc.closeouts[tag][vat.TaxKey(cat.TREATMENT_CODE, "other")] = D("4")
    elif damage != "absent_tag":
        doc.closeouts[tag][VAT] = D("-1") if damage == "negative" else D("5")
    with pytest.raises(ProjectionRefused) as refused:
        project(_view("reversal", reverses_fact_id=fact_id), fake)
    assert refused.value.code == (
        "vat_position_unresolved" if damage == "missing_doc" else "vat_invariant"
    )


@pytest.mark.parametrize("void_count", [0, 1, 2])
def test_reversing_deallocation_reads_the_credit_carrier_even_with_zero_credit_tax(
    void_count,
):
    fake = Fake()
    invoice_id = _invoice(fake, tax="20")
    doc = _issue_state(fake, invoice_id)
    payment = uuid4()
    vat.apply(doc, vat.release(doc, D("90"), str(payment)))
    ref = f"credit:{uuid4()}"
    credit = vat.credit(doc, {}, D("30"), ref)
    vat.apply(doc, credit)
    assert doc.positions[VAT].remaining == 0
    deallocation = _view(
        "deallocation",
        effects=[("receivable", D("90")), ("available_credit", D("90"))],
        allocs=(
            AllocRow(uuid4(), uuid4(), invoice_id, D("-90"), payment, "deallocation"),
        ),
    )
    posted = project(deallocation, fake)
    pred = Predecessor(
        SourceIdentity(str(deallocation.fact_id), "1", "f" * 64),
        "post",
        posted.lines,
        tuple(posted.movements),
    )
    fake.preds[deallocation.fact_id] = pred
    # The uncloseout has already netted the closeout. Only the carrier
    # records the remaining effect of this zero-tax credit on open.
    carrier = tuple(move for move in credit if move.carrier)
    assert len(carrier) == 1 and carrier[0].deferral_delta == 0
    for _ in range(void_count):
        carrier = vat.negate(carrier)
        vat.apply(doc, carrier)
    before = doc.open
    reversal = project(_view("reversal", reverses_fact_id=deallocation.fact_id), fake)
    assert doc.open == before  # validation never mutates the loaded state
    assert reversal.reverses == pred.identity
    assert reversal.exact_negation is (void_count != 1)
    moves = tuple(m for _, m in reversal.movements)
    vat.apply(doc, moves)
    expected = D("5") if void_count == 1 else D(0)
    assert doc.positions[VAT].remaining == expected
    assert doc.closeouts[vat.CLOSEOUT_PREFIX + ref][VAT] == D("5") - expected
    assert doc.open == (D("30") if void_count == 1 else D(0))
    amount = 1500 if void_count == 1 else 2000
    assert [v for _, v in _by_role(reversal, cat.OUTPUT_TAX_UNSETTLED)] == [amount]
    assert [v for _, v in _by_role(reversal, cat.OUTPUT_TAX_SETTLED)] == [-amount]
    assert sum(line.amount for line in reversal.lines) == 0


@pytest.mark.parametrize("damage", ["absent_credit", "invalid_open", "already_active"])
def test_reverse_uncloseout_refuses_unproven_or_inconsistent_credit(damage):
    fake = Fake()
    invoice_id = _invoice(fake, tax="20")
    doc = _issue_state(fake, invoice_id)
    ref = f"credit:{uuid4()}"
    tag = vat.CLOSEOUT_PREFIX + ref
    doc.closeouts[tag][VAT] = D("1") if damage == "already_active" else D(0)
    if damage != "absent_credit":
        doc.credit_reductions[ref] = D("30")
    if damage == "invalid_open":
        doc.open = D(0)  # restoring the closeout would leave R > 0 at open = 0
    fact_id = uuid4()
    move = vat.Move(VAT, "uncloseout", D("4"), D("-4"), allocation_ref=tag)
    fake.preds[fact_id] = Predecessor(
        SourceIdentity(str(fact_id), "1", "d" * 64), "post", (), ((invoice_id, move),)
    )
    with pytest.raises(ProjectionRefused) as refused:
        project(_view("reversal", reverses_fact_id=fact_id), fake)
    assert refused.value.code == "vat_invariant"


def _credited(fake, *, sold, total, **corrects):
    """An invoice of ``sold`` (class, net, discount) and a credit note of
    ``total`` against it, without tax; what the note books."""
    invoice, note = uuid4(), uuid4()
    owed = sum((net for _, net, _d in sold), D("0"))
    fake.plans[invoice] = DocPlan(invoice, "invoice", ISSUED, owed, None, sold, {})
    fake.plans[note] = DocPlan(
        note, "credit_note", ISSUED, total, invoice, (), {}, **corrects
    )
    return project(
        _view(
            "credit_note_issued",
            effects=[("receivable", -total)],
            document_id=note,
        ),
        fake,
    )


def test_a_credit_of_one_line_books_to_that_lines_class_only():
    sold = (("internet", D("100.00"), D("0")), (cat.ASSET_SALE, D("900.00"), D("0")))
    proj = _credited(
        Fake(),
        sold=sold,
        total=D("100.00"),
        credits_line=True,
        credited_class="internet",
    )
    # before: 10.00 off internet and 90.00 off the sale account
    assert _by_role(proj, "revenue") == [({"revenue_class": "internet"}, 10000)]
    assert not _by_role(proj, cat.ASSET_SALE)


def test_a_whole_credit_of_a_discounted_line_is_weighed_by_net():
    sold = (("internet", D("100.00"), D("0")), (cat.ASSET_SALE, D("90.00"), D("10")))
    proj = _credited(Fake(), sold=sold, total=D("190.00"))
    # before: 95.00 and 95.00
    assert _by_role(proj, "revenue") == [({"revenue_class": "internet"}, 10000)]
    assert _by_role(proj, cat.ASSET_SALE) == [({}, 9000)]


def test_the_rest_after_a_line_credit_is_what_still_stands():
    sold = (("internet", D("100.00"), D("0")), (cat.ASSET_SALE, D("90.00"), D("10")))
    proj = _credited(
        Fake(),
        sold=sold,
        total=D("90.00"),
        carried=(("internet", D("0")), (cat.ASSET_SALE, D("90.00"))),
    )
    assert not _by_role(proj, "revenue")
    assert _by_role(proj, cat.ASSET_SALE) == [({}, 9000)]


def _held():
    return {"internet": D("100.00"), cat.ASSET_SALE: D("900.00")}


def test_a_line_credit_after_a_whole_one_takes_only_what_the_line_has() -> None:
    held = carried_before(_held(), [("a", False, D("500.00"), set())], 2)
    assert held == {"internet": D("50.00"), cat.ASSET_SALE: D("450.00")}
    held = carried_before(held, [("b", False, D("100.00"), {"internet"})], 2)
    assert held == {"internet": D("0.00"), cat.ASSET_SALE: D("400.00")}
    held = carried_before(held, [("c", False, D("400.00"), set())], 2)
    assert set(held.values()) == {D("0.00")}


def test_a_voided_note_gives_back_what_it_took_when_it_was_made() -> None:
    held = carried_before(
        _held(),
        [
            ("a", False, D("100.00"), {"internet"}),
            ("b", False, D("900.00"), set()),
            ("a", True, D("100.00"), {"internet"}),
            ("c", False, D("100.00"), set()),
        ],
        2,
    )
    assert set(held.values()) == {D("0.00")}
