"""The invoice made by hand, on a migrated PostgreSQL: the money it moves.

Made-up data; the figures are worked out by hand, at 7.5% VAT, half going up:

    100.05 -> 7.50375 ->  7.50 -> 107.55
     33.35 -> 2.50125 ->  2.50 ->  35.85
     10.10 -> 0.75750 ->  0.76 ->  10.86
    143.50              10.76    154.26

With 100.00 of the customer's money unused, a postpaid invoice is left owing
54.26. Written, not run (no tests until phase 13).
"""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from dotmac_billing import models, service
from dotmac_billing.account_terms import RecordDefaultTermsV1, record_default_terms
from dotmac_billing.by_hand import (
    ByHandLine,
    IssueByHand,
    as_agreed,
    issue_by_hand,
)
from dotmac_billing.contracts import ServicePeriodEvidenceV1, ServicePeriodStatus
from dotmac_billing.errors import BillingError
from dotmac_billing.service import accept_settlement, create_billing_account
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.planes import ModulePlane
from sqlalchemy import func, select

from tests import test_billing_isolation as billing

D = Decimal
_LINES = (("100.05", "7.50"), ("33.35", "2.50"), ("10.10", "0.76"))


@pytest.fixture(scope="module")
def scratch():
    with billing._scratch_database((ModulePlane.TENANT,)) as urls:
        yield urls


def _account(session, scope, *, contract: str, money: str):
    record_default_terms(
        session,
        command=RecordDefaultTermsV1(
            scope=scope,
            effective_from=billing.NOW - timedelta(days=30),
            contract_type=contract,
            period="monthly",
            postpaid_billing_timing="period_end",
            postpaid_grace=timedelta(days=3),
            actor_ref="billing-test",
            reason="made up",
        ),
    )
    account = create_billing_account(
        session,
        scope=scope,
        external_account_ref=str(uuid4()),
        currency="NGN",
        minor_units=2,
    )
    if D(money):
        accept_settlement(
            session,
            scope=scope,
            command=billing._settlement_command(
                account.id, scope=scope, source_key=str(uuid4()), amount=money
            ),
            accepted_confirmation_evidence=frozenset({"provider_settled"}),
        )
    return account


def _line(account_id, scope, net: str, vat: str, currency: str = "NGN"):
    template = billing._obligation_command(account_id, scope=scope, currency=currency)
    line_id = str(uuid4())
    taxed = replace(
        template.tax_snapshots[0],
        rate=D("0.075000"),
        taxable_basis=billing._money(net, currency),
        tax_amount=billing._money(vat, currency),
    )
    obligation = replace(
        template,
        contract_line_ref=f"billing.by_hand:{line_id}",
        charge_component="other",
        source_system="billing",
        source_kind="by_hand",
        source_fact_id=line_id,
        subject_ref="invoice_draft:made-up",
        service_ref=None,
        service_period=ServicePeriodEvidenceV1(ServicePeriodStatus.NOT_APPLICABLE),
        pre_tax_amount=billing._money(net, currency),
        tax_amount=billing._money(vat, currency),
        total_amount=billing._money(str(D(net) + D(vat)), currency),
        price_version_id="by_hand",
        tax_snapshots=(taxed,),
        fx_snapshot=None,
    )
    return ByHandLine(obligation, "Made up", D("1"), billing._money(net, currency))


def _draft(account_id, lines) -> IssueByHand:
    paper = billing._draft_command(uuid4())
    issue = billing._issue_command(uuid4())
    return IssueByHand(
        billing_account_id=account_id,
        draft_id=uuid4(),
        lines=tuple(lines),
        seller_snapshot=paper.seller_snapshot,
        customer_snapshot=paper.customer_snapshot,
        payment_instructions=paper.payment_instructions,
        timezone="Africa/Lagos",
        series_code=issue.series_code,
        reference_date=issue.reference_date,
        due_at=issue.due_at,
        due_date_basis=issue.due_date_basis,
        actor_ref="billing-test",
        occurred_at=billing.NOW,
    )


def _owing(session, scope, invoice) -> Decimal:
    return service._document_outstanding(session, scope=scope, document=invoice)


def _issued(session) -> int:
    return session.scalar(
        select(func.count()).where(models.BillingDocument.issued_at.is_not(None))
    )


def test_three_rounded_lines_take_the_unused_money_once(scratch):
    admin_url, tenant_url, _ = scratch
    tenant, _other = billing._create_tenants(admin_url)
    scope = TenantScope(tenant)
    with billing._session(tenant_url, scope) as session:
        account = _account(session, scope, contract="postpaid", money="100.00")
        value = _draft(
            account.id,
            [_line(account.id, scope, net, vat) for net, vat in _LINES],
        )
        invoice = issue_by_hand(
            session, scope=scope, value=value, numbering=billing.NUMBERING
        )
        totals = (invoice.subtotal, invoice.tax_total, invoice.grand_total)
        assert totals == (D("143.50"), D("10.76"), D("154.26"))
        assert _owing(session, scope, invoice) == D("54.26")
        again = issue_by_hand(
            session, scope=scope, value=value, numbering=billing.NUMBERING
        )
        assert again.id == invoice.id
        assert _owing(session, scope, again) == D("54.26")
        assert _issued(session) == 1


def test_a_line_in_another_currency_is_refused(scratch):
    admin_url, tenant_url, _ = scratch
    tenant, _other = billing._create_tenants(admin_url)
    scope = TenantScope(tenant)
    with billing._session(tenant_url, scope) as session:
        account = _account(session, scope, contract="postpaid", money="0")
        value = _draft(
            account.id,
            [
                _line(account.id, scope, "100.05", "7.50"),
                _line(account.id, scope, "10.00", "0.75", "USD"),
            ],
        )
        with pytest.raises(BillingError):
            issue_by_hand(
                session, scope=scope, value=value, numbering=billing.NUMBERING
            )


def _prepaid_invoice(session, scope, money: str):
    account = _account(session, scope, contract="prepaid", money=money)
    value = _draft(
        account.id, [_line(account.id, scope, net, vat) for net, vat in _LINES]
    )
    return issue_by_hand(session, scope=scope, value=value, numbering=billing.NUMBERING)


def test_a_prepaid_invoice_short_by_one_kobo_is_refused(scratch):
    admin_url, tenant_url, _ = scratch
    tenant, _other = billing._create_tenants(admin_url)
    scope = TenantScope(tenant)
    with billing._session(tenant_url, scope) as session:
        with pytest.raises(BillingError) as refused:
            _prepaid_invoice(session, scope, "154.25")
        assert refused.value.code == "billing.prepaid_not_covered"
        assert "NGN 0.01 is missing" in refused.value.message
        session.rollback()


def test_a_covered_prepaid_invoice_is_issued_and_paid_at_once(scratch):
    admin_url, tenant_url, _ = scratch
    tenant, _other = billing._create_tenants(admin_url)
    scope = TenantScope(tenant)
    with billing._session(tenant_url, scope) as session:
        invoice = _prepaid_invoice(session, scope, "154.26")
        assert _owing(session, scope, invoice) == D("0")
        session.commit()  # the database asks that it is paid in this save


def test_a_backdated_invoice_leaves_no_debt_on_who_pays_in_advance_now(scratch):
    """Postpaid when dated, prepaid today (the terms start after the invoice's
    moment and before now), nothing unused: refused."""
    admin_url, tenant_url, _ = scratch
    tenant, _other = billing._create_tenants(admin_url)
    scope = TenantScope(tenant)
    with billing._session(tenant_url, scope) as session:
        account = _account(session, scope, contract="postpaid", money="0")
        record_default_terms(
            session,
            command=RecordDefaultTermsV1(
                scope=scope,
                effective_from=billing.NOW + timedelta(days=1),
                contract_type="prepaid",
                period="monthly",
                postpaid_billing_timing="period_end",
                postpaid_grace=timedelta(days=3),
                actor_ref="billing-test",
                reason="made up",
            ),
        )
        value = _draft(account.id, [_line(account.id, scope, "100.05", "7.50")])
        with pytest.raises(BillingError) as refused:
            issue_by_hand(
                session, scope=scope, value=value, numbering=billing.NUMBERING
            )
        assert refused.value.code == "billing.prepaid_not_covered"
        session.rollback()


def test_a_price_prints_as_agreed():
    assert as_agreed(D("0.125000"), 2) == "0.125"
    assert as_agreed(D("1500.000000"), 2) == "1,500.00"
    assert as_agreed(D("7.000000"), 0) == "7"


def test_a_copy_takes_no_dates_or_periods():
    from dotmac_billing.invoice_draft import _COPIED

    assert not {"period_from", "period_to"} & set(_COPIED)
