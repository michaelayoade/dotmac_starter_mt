"""Three repaired faults on migrated PostgreSQL: a credit on one line is booked
to that line's class (D-533), the VAT of a credit after it is what the other
line still carries (D-546), and money that came in pays the oldest open invoice
by itself (D-564). Made-up figures. Not run yet."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from uuid import uuid4

import pytest
from dotmac_billing import get_document_exposure, models, money_back, service
from dotmac_billing.posting_store import unprojected_fact_ids
from dotmac_money_flows import settle as flows
from sqlalchemy import select

from tests import test_billing_isolation as billing
from tests.money_flows_fixtures import (
    BASE,
    RecordingTargets,
    make_ports,
    new_scope,
    scratch_database,
    seed_account,
    seed_default_terms,
    seed_invoice,
    session,
)

NOW = billing.NOW
money = billing._money


@pytest.fixture(scope="module")
def scratch():
    with scratch_database() as urls:
        yield urls


def _scope(scratch):
    scope = new_scope(scratch)
    with session(scratch, scope) as db:
        seed_default_terms(db, scope, contract_type="postpaid")
        db.commit()
    return scope


def _charge(db, scope, account, component: str, treatment: str, vat: str):
    """An accepted charge of 100.00 and ``vat``."""
    command = billing._obligation_command(
        account.id, scope=scope, source_fact_id=f"occurrence-{uuid4()}"
    )
    (snapshot,) = command.tax_snapshots
    tax = money(vat)
    total = money(str(Decimal("100.00") + Decimal(vat)))
    command = replace(
        command,
        charge_component=component,
        tax_amount=tax,
        total_amount=total,
        tax_snapshots=(
            replace(
                snapshot,
                treatment_code=treatment,
                rate=Decimal(vat) / 100,
                tax_amount=tax,
            ),
        ),
    )
    return service.accept_rated_obligation(
        db,
        scope=scope,
        command=command,
        accepted_source_kinds=frozenset({"recurring_charge_occurrence"}),
    )


def _two_line_invoice(db, scope):
    """Access 100.00 + 7.50 VAT and installation 100.00 without VAT."""
    account = seed_account(db, scope)
    charges = [
        _charge(db, scope, account, "recurring_access", "standard", "7.50"),
        _charge(db, scope, account, "installation", "exempt", "0.00"),
    ]
    draft = service.create_draft_document(
        db, scope=scope, command=billing._multiline_command(account.id, charges)
    )
    invoice = service.issue_document(
        db,
        scope=scope,
        command=billing._issue_command(draft.id),
        numbering=billing.NUMBERING,
    )
    lines = db.scalars(
        select(models.DocumentLine)
        .where(
            models.DocumentLine.tenant_id == scope.tenant_id,
            models.DocumentLine.document_id == invoice.id,
        )
        .order_by(models.DocumentLine.line_number)
    ).all()
    return invoice, lines


def _credit(db, scope, invoice_id, total: str, line_id=None):
    return money_back.credit_invoice(
        db,
        scope=scope,
        invoice_id=invoice_id,
        total=money(total),
        occurred_at=NOW,
        source_ref=str(uuid4()),
        reason="made up",
        actor_ref="test",
        numbering=billing.NUMBERING,
        line_id=line_id,
    )


def _revenue_of_credits(db, scope) -> list[tuple[str, int]]:
    """(revenue class, minor units) of the newest credit note's booking."""
    consequence = models.PostingConsequence
    rows = db.scalars(
        select(consequence).where(consequence.tenant_id == scope.tenant_id)
    ).all()
    credits = [
        row.payload
        for row in rows
        if any(
            line["role"] == "receivable" and line["amount"] < 0
            for line in row.payload["lines"]
        )
    ]
    newest = max(credits, key=lambda wire: wire["committed_at"])
    return [
        (line["keys"].get("revenue_class", ""), line["amount"])
        for line in newest["lines"]
        if line["role"] == "revenue"
    ]


def test_a_credit_of_one_line_is_booked_to_that_lines_class(scratch) -> None:
    scope = _scope(scratch)
    with session(scratch, scope) as db:
        invoice, (_, installation) = _two_line_invoice(db, scope)
        _credit(db, scope, invoice.id, "100.00", installation.id)
        db.commit()
        assert _revenue_of_credits(db, scope) == [("installation", 10000)]
        assert unprojected_fact_ids(db, scope=scope) == []


def test_the_vat_of_a_credit_after_a_line_credit(scratch) -> None:
    scope = _scope(scratch)
    with session(scratch, scope) as db:
        invoice, (_, installation) = _two_line_invoice(db, scope)
        first = _credit(db, scope, invoice.id, "100.00", installation.id)
        half = _credit(db, scope, invoice.id, "53.75")
        rest = _credit(db, scope, invoice.id, "53.75")
        db.commit()
        taxes = [
            db.get(models.BillingDocument, note).tax_total
            for note in (first, half, rest)
        ]
        assert taxes == [Decimal("0.00"), Decimal("3.75"), Decimal("3.75")]


@pytest.mark.parametrize("on", [True, False])
def test_money_that_came_in_pays_the_oldest_invoice(scratch, monkeypatch, on) -> None:
    scope = _scope(scratch)
    real = flows.resolve
    monkeypatch.setattr(
        flows,
        "resolve",
        lambda db, spec, **k: (
            on if spec is flows.RECEIVED_MONEY_PAYS else real(db, spec, **k)
        ),
    )
    with session(scratch, scope) as db:
        account = seed_account(db, scope)
        older = seed_invoice(db, scope, account, issued_at=BASE)
        newer = seed_invoice(db, scope, account, issued_at=BASE)
        settlement = service.accept_settlement(
            db,
            scope=scope,
            command=billing._settlement_command(
                account.id, scope=scope, source_key=str(uuid4()), amount="120.00"
            ),
            accepted_confirmation_evidence=frozenset({"provider_settled"}),
        )
        flows.apply_balance_on_money_received(
            db,
            scope=scope,
            billing_account_id=account.id,
            settlement_id=settlement.id,
            ports=make_ports(RecordingTargets()),
        )
        db.commit()
        owed = sorted(
            get_document_exposure(
                db, scope=scope, document_id=one.id
            ).collectible_receivable.amount
            for one in (older, newer)
        )
        assert owed == (
            [Decimal("0.00"), Decimal("120.00")]
            if on
            else [Decimal("120.00"), Decimal("120.00")]
        )
