"""The money checks that ask their owners give what their old text gave, on a
real database with made-up money. The old text stays here until it is read.
Written new, not run.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
import sqlalchemy as sa
from dotmac_billing import tax_link  # noqa: F401  (declares)
from dotmac_billing.models import (
    BillingAccount,
    BillingAccountTermsVersion,
    BillingTermsDefaultsVersion,
    DocumentEvent,
    DocumentWithholdingComponent,
)
from dotmac_kernel.money_checks import money_checks as all_checks
from dotmac_money_flows import money_checks  # noqa: F401  (declares)
from dotmac_money_flows.invoice_setup import WaitingCharge
from dotmac_tax.models import TaxRule, TaxSubjectClassification

from tests import test_billing_isolation as b
from tests.money_flows_fixtures import (
    PaymentPurpose,
    RecordingTargets,
    SettlementTargetV1,
    SettleState,
    assembly_settle,
    deposit,
    make_ports,
    new_scope,
    scratch_database,
    seed_account,
    seed_invoice,
    seed_payment,
    session,
)

_OLD = {
    "money_flows.confirmed_not_on_account": """
        SELECT c.id AS record, c.observed_at AS since,
               c.confirmed_amount AS amount
        FROM mod_payments.payment_confirmations c
        WHERE c.tenant_id = :tenant_id
          AND c.created_at < now() - interval '1 hour'
          AND NOT EXISTS (
              SELECT 1 FROM mod_billing.confirmed_settlements s
              WHERE s.tenant_id = c.tenant_id
                AND s.source_system = 'payments:' || c.provider_type
                AND s.source_settlement_key = c.external_reference)
          AND NOT EXISTS (
              SELECT 1 FROM mod_payments.payment_intents i
              JOIN mod_payments.provider_reports r
                ON r.tenant_id = i.tenant_id AND r.external_reference = i.reference
              WHERE i.tenant_id = c.tenant_id AND i.id = c.intent_id
                AND r.outcome IN ('same_payment', 'sent_back'))
        """,
    "money_flows.charge_on_closed_account": """
        SELECT a.id AS record, min(w.since) AS since,
               sum(coalesce(w.held, 0)) AS amount
        FROM mod_mflows.waiting_charges w
        JOIN mod_billing.billing_accounts a
          ON a.tenant_id = w.tenant_id AND a.id = w.billing_account_id
        WHERE w.tenant_id = :tenant_id AND a.closed_on IS NOT NULL
          AND w.status IN ('waiting', 'never')
        GROUP BY a.id
        """,
    "billing.withholding_not_noted": """
        SELECT d.id AS record, d.issued_at AS since, d.grand_total AS amount
        FROM mod_billing.documents d
        JOIN mod_billing.billing_accounts a
          ON a.tenant_id = d.tenant_id AND a.id = d.billing_account_id
        WHERE d.tenant_id = :tenant_id
          AND d.document_kind = 'invoice' AND d.issued_at IS NOT NULL
          AND EXISTS (
              SELECT 1 FROM mod_tax.tax_subject_classifications c
              JOIN mod_tax.tax_rules r
                ON r.tenant_id = c.tenant_id AND r.tax_code_id = c.tax_code_id
              WHERE c.tenant_id = d.tenant_id AND c.subject_kind = 'party'
                AND c.subject_ref = CAST(coalesce(a.customer_id, a.id) AS text)
                AND r.transaction_side = 'withheld_from_us' AND r.is_published
                AND c.effective_from <= CAST(d.issued_at AS date)
                AND (c.effective_to IS NULL
                     OR c.effective_to >= CAST(d.issued_at AS date)))
          AND NOT EXISTS (
              SELECT 1 FROM mod_billing.document_withholding_components w
              WHERE w.tenant_id = d.tenant_id AND w.document_id = d.id)
          AND NOT EXISTS (
              SELECT 1 FROM mod_billing.document_events e
              WHERE e.tenant_id = d.tenant_id AND e.document_id = d.id
                AND e.event_kind = 'voided')
          -- a prepaid customer is not asked
          AND coalesce(
              (SELECT v.contract_type
               FROM mod_billing.billing_account_terms_versions v
               WHERE v.tenant_id = d.tenant_id
                 AND v.billing_account_id = d.billing_account_id
                 AND v.effective_from <= d.issued_at
               ORDER BY v.effective_from DESC LIMIT 1),
              (SELECT t.contract_type
               FROM mod_billing.billing_terms_defaults_versions t
               WHERE t.tenant_id = d.tenant_id
                 AND t.effective_from <= d.issued_at
               ORDER BY t.effective_from DESC LIMIT 1),
              'postpaid') <> 'prepaid'
        """,
}


@pytest.fixture(scope="module")
def scratch():
    with scratch_database(with_tax=True) as urls:
        yield urls


def _both(db, scope, code: str) -> list[tuple[str, object, object]]:
    """The check's rows and the old text's rows, asserted to be the same."""
    check = next(c for c in all_checks() if c.code == code)
    new = sorted((r.record, r.since, r.amount) for r in check.find(db, scope.tenant_id))
    old = sorted(
        (str(r.record), r.since, r.amount)
        for r in db.execute(sa.text(_OLD[code]), {"tenant_id": scope.tenant_id})
    )
    assert new == old
    return new


def _superuser(scratch) -> sa.Engine:
    return sa.create_engine(
        b._url_for(b._superuser_url(), scratch[0].rsplit("/", 1)[1])
    )


def _recorded(scratch, confirmation_id, ago: timedelta) -> None:
    """As if it had been recorded so long ago; only the superuser can say so."""
    server = sa.create_engine(
        b._url_for(b._superuser_url(), scratch[0].rsplit("/", 1)[1])
    )
    with server.begin() as connection:
        connection.execute(sa.text("SET session_replication_role = replica"))
        connection.execute(
            sa.text(
                "UPDATE mod_payments.payment_confirmations "
                "SET created_at = now() - :ago WHERE id = :id"
            ),
            {"ago": ago, "id": confirmation_id},
        )
    server.dispose()


def test_paid_and_on_no_account(scratch) -> None:
    mine, other = new_scope(scratch), new_scope(scratch)
    now = datetime.now(UTC)
    made = []
    for scope in (mine, other):
        with session(scratch, scope) as db:
            payments = [
                seed_payment(
                    db,
                    scope,
                    purpose=PaymentPurpose.ACCOUNT_CREDIT_DEPOSIT,
                    amount="50.00",
                    target_reference="acct:none",
                    observed_at=now - timedelta(days=3),
                )
                for _ in range(3)
            ]
            account = seed_account(db, scope).id
            db.commit()
        made.append([p.confirmation_id for p in payments])
        deposit(scratch, scope, account, "70.00")  # settled: on an account
    late, just, on_the_hour = made[0]
    _recorded(scratch, late, timedelta(hours=2))
    _recorded(scratch, just, timedelta(minutes=5))  # paid three days ago
    _recorded(scratch, on_the_hour, timedelta(hours=1, seconds=-30))
    _recorded(scratch, made[1][0], timedelta(hours=2))
    with session(scratch, mine) as db:
        rows = _both(db, mine, "money_flows.confirmed_not_on_account")
        assert [record for record, _, _ in rows] == [str(late)]


def test_a_charge_on_a_closed_account(scratch) -> None:
    """Two waiting charges make one row; an open account and another company's
    make none."""
    mine, other = new_scope(scratch), new_scope(scratch)
    server = sa.create_engine(
        b._url_for(b._superuser_url(), scratch[0].rsplit("/", 1)[1])
    )
    closed = []
    for scope in (mine, other):
        with session(scratch, scope) as db:
            shut, still_open = (seed_account(db, scope).id for _ in range(2))
            db.commit()
        closed.append(shut)
        with server.begin() as connection:
            connection.execute(sa.text("SET session_replication_role = replica"))
            connection.execute(
                sa.text(
                    "UPDATE mod_billing.billing_accounts "
                    "SET closed_on = current_date WHERE id = :id"
                ),
                {"id": shut},
            )
            for account, held in ((shut, "10.00"), (shut, None), (still_open, "7")):
                connection.execute(
                    sa.insert(WaitingCharge.__table__).values(
                        id=uuid4(),
                        tenant_id=scope.tenant_id,
                        billing_account_id=account,
                        status="waiting",
                        reason="made-up",
                        since=datetime.now(UTC),
                        held=None if held is None else Decimal(held),
                        held_currency=None if held is None else "NGN",
                        source_system="made-up",
                        source_kind="made-up",
                        source_fact_id=str(uuid4()),
                        source_fact_version="1",
                    )
                )
    server.dispose()
    with session(scratch, mine) as db:
        rows = _both(db, mine, "money_flows.charge_on_closed_account")
        assert [(record, amount) for record, _, amount in rows] == [
            (str(closed[0]), Decimal("10.00"))
        ]


def test_two_providers_that_use_one_reference(scratch) -> None:
    """One is settled: the other's money is still on no account."""
    scope = new_scope(scratch)
    with session(scratch, scope) as db:
        account = seed_account(db, scope).id
        target = f"acct:{account}"
        first, second = (
            seed_payment(
                db,
                scope,
                purpose=PaymentPurpose.ACCOUNT_CREDIT_DEPOSIT,
                amount="50.00",
                target_reference=target,
                external_reference=reference,
            )
            for reference in ("REF-1", "REF-2")
        )
        db.commit()
    targets = RecordingTargets({target: SettlementTargetV1(account)})
    outcome = assembly_settle(scratch, scope, first.command(), make_ports(targets))
    assert outcome.state is SettleState.SETTLED, outcome
    server = _superuser(scratch)
    with server.begin() as connection:
        connection.execute(sa.text("SET session_replication_role = replica"))
        connection.execute(
            sa.text(
                "UPDATE mod_payments.payment_confirmations "
                "SET provider_type = 'otherpay', external_reference = 'REF-1' "
                "WHERE id = :id"
            ),
            {"id": second.confirmation_id},
        )
    server.dispose()
    for payment in (first, second):
        _recorded(scratch, payment.confirmation_id, timedelta(hours=2))
    with session(scratch, scope) as db:
        rows = _both(db, scope, "money_flows.confirmed_not_on_account")
        assert [record for record, _, _ in rows] == [str(second.confirmation_id)]


def _rule(connection, scope, code, *, version=1, side="withheld_from_us", out=True):
    connection.execute(
        sa.insert(TaxRule.__table__).values(
            id=uuid4(),
            tenant_id=scope.tenant_id,
            is_published=out,
            tax_code_id=code,
            version=version,
            effective_from=b.NOW.date() - timedelta(days=60),
            priority=1,
            fact_kind="made-up",
            recognition_basis_code="made-up",
            transaction_side=side,
            calculation_method="percentage",
            rate=Decimal("0.05"),
            inclusive=False,
            recoverable_rate=Decimal("0"),
            treatment_code="standard_rated",
            calculation_sequence=1,
            calculation_base_code="source_amount",
            published_at=b.NOW,
        )
    )


def _classify(connection, scope, code, subject, *, since=-30, until=None, kind="party"):
    """``since`` and ``until`` in days from the day of issue."""
    day = b.NOW.date()
    connection.execute(
        sa.insert(TaxSubjectClassification.__table__).values(
            id=uuid4(),
            tenant_id=scope.tenant_id,
            tax_code_id=code,
            subject_kind=kind,
            subject_ref=str(subject),
            category_code="made-up",
            version=1,
            effective_from=day + timedelta(days=since),
            effective_to=None if until is None else day + timedelta(days=until),
            basis_code="made-up",
            evidence_ref="made-up",
            published_by_ref="made-up",
            source_ref=str(uuid4()),
            source_version="1",
            source_fingerprint="0" * 64,
            published_at=b.NOW,
        )
    )


def _terms(connection, scope, account, kind, days):
    connection.execute(
        sa.insert(BillingAccountTermsVersion.__table__).values(
            id=uuid4(),
            tenant_id=scope.tenant_id,
            billing_account_id=account,
            effective_from=b.NOW + timedelta(days=days),
            contract_type=kind,
            actor_ref="made-up",
            reason="made-up",
        )
    )


def _company_terms(connection, scope, kind, days):
    connection.execute(
        sa.insert(BillingTermsDefaultsVersion.__table__).values(
            id=uuid4(),
            tenant_id=scope.tenant_id,
            effective_from=b.NOW + timedelta(days=days),
            contract_type=kind,
            period="monthly",
            postpaid_billing_timing="period_end",
            postpaid_grace=timedelta(0),
            actor_ref="made-up",
            reason="made-up",
        )
    )


def _invoices(scratch, scope, names):
    """One made-up invoice of 120.00 each, on an account of its own."""
    made = {}
    with session(scratch, scope) as db:
        for name in names:
            account = seed_account(db, scope)
            document = seed_invoice(db, scope, account, issued_at=b.NOW)
            made[name] = (account.id, document.id)
        db.commit()
    return made


_LISTED = (
    "open",
    "ended on the day of issue",
    "prepaid only after the issue",
    "postpaid since a later version",
    "two rules",
    "merged away",
)
_NOT_LISTED = (
    "ended before the issue",
    "begins after the issue",
    "voided",
    "noted",
    "prepaid",
    "rule not published",
    "rule of another side",
    "not a party",
    "classified by another company",
    "classified on the kept record only",
    "classified on the account of a customer's",
)


def test_withholding_not_noted(scratch) -> None:
    """Neither text reads merges: an account still naming a record merged away is
    looked up under that record, not under the one kept."""
    mine, other, prepaid = (new_scope(scratch) for _ in range(3))
    made = _invoices(scratch, mine, (*_LISTED, *_NOT_LISTED))
    theirs = _invoices(scratch, other, ("open",))
    paid_first = _invoices(
        scratch, prepaid, ("no own terms", "own postpaid", "own terms name no kind")
    )
    gone, gone_too, kept, somebody = (uuid4() for _ in range(4))
    account = {name: ids[0] for name, ids in made.items()}
    document = {name: ids[1] for name, ids in made.items()}
    server = _superuser(scratch)
    with server.begin() as connection:
        connection.execute(sa.text("SET session_replication_role = replica"))
        codes = {}
        for scope in (mine, other, prepaid):
            codes[scope.tenant_id] = uuid4()
            _rule(connection, scope, codes[scope.tenant_id])
        code = codes[mine.tenant_id]
        for name in (
            "open",
            "voided",
            "noted",
            "prepaid",
            "prepaid only after the issue",
            "postpaid since a later version",
        ):
            _classify(connection, mine, code, account[name])
        _classify(connection, mine, code, account["ended on the day of issue"], until=0)
        _classify(connection, mine, code, account["ended before the issue"], until=-1)
        _classify(connection, mine, code, account["begins after the issue"], since=1)
        _classify(connection, mine, code, account["not a party"], kind="place")
        twice, unpublished, another_side = uuid4(), uuid4(), uuid4()
        _rule(connection, mine, twice)
        _rule(connection, mine, twice, version=2)
        _rule(connection, mine, unpublished, out=False)
        _rule(connection, mine, another_side, side="withholding")
        _classify(connection, mine, twice, account["two rules"])
        _classify(connection, mine, unpublished, account["rule not published"])
        _classify(connection, mine, another_side, account["rule of another side"])
        _classify(
            connection,
            other,
            codes[other.tenant_id],
            account["classified by another company"],
        )
        _classify(connection, other, codes[other.tenant_id], theirs["open"][0])
        for name, customer in (
            ("merged away", gone),
            ("classified on the kept record only", gone_too),
            ("classified on the account of a customer's", somebody),
        ):
            connection.execute(
                sa.update(BillingAccount.__table__)
                .where(BillingAccount.__table__.c.id == account[name])
                .values(customer_id=customer)
            )
        _classify(connection, mine, code, gone)
        _classify(connection, mine, code, kept)
        _classify(
            connection,
            mine,
            code,
            account["classified on the account of a customer's"],
        )
        connection.execute(
            sa.insert(DocumentEvent.__table__).values(
                id=uuid4(),
                tenant_id=mine.tenant_id,
                document_id=document["voided"],
                event_kind="voided",
                actor_ref="made-up",
                occurred_at=b.NOW,
            )
        )
        connection.execute(
            sa.insert(DocumentWithholdingComponent.__table__).values(
                id=uuid4(),
                tenant_id=mine.tenant_id,
                billing_account_id=account["noted"],
                document_id=document["noted"],
                origin="late_freeze",
                command_id="made-up",
                actor_ref="made-up",
                reason="made-up",
                tax_source_owner="dotmac-tax",
                determination_ref="made-up",
                component_ref="made-up",
                tax_code_id=code,
                rule_id=uuid4(),
                rule_version=1,
                treatment_code="standard_rated",
                party_classification_id=uuid4(),
                base_amount=Decimal("100.00"),
                tax_amount=Decimal("5.00"),
                currency="NGN",
                minor_units=2,
                source_fingerprint="0" * 64,
                result_fingerprint="0" * 64,
                determined_at=b.NOW,
            )
        )
        _terms(connection, mine, account["prepaid"], "prepaid", -1)
        _terms(connection, mine, account["prepaid only after the issue"], "prepaid", 1)
        later = account["postpaid since a later version"]
        _terms(connection, mine, later, "prepaid", -2)
        _terms(connection, mine, later, "postpaid", -1)
        _company_terms(connection, mine, "prepaid", 1)  # after the issue
        _company_terms(connection, prepaid, "prepaid", -1)
        for held, _ in paid_first.values():
            _classify(connection, prepaid, codes[prepaid.tenant_id], held)
        _terms(connection, prepaid, paid_first["own postpaid"][0], "postpaid", -1)
        _terms(connection, prepaid, paid_first["own terms name no kind"][0], None, -1)
    server.dispose()
    for scope, expected in (
        (mine, [document[name] for name in _LISTED]),
        (other, [theirs["open"][1]]),
        (prepaid, [paid_first["own postpaid"][1]]),
    ):
        with session(scratch, scope) as db:
            rows = _both(db, scope, "billing.withholding_not_noted")
        assert [record for record, _, _ in rows] == sorted(map(str, expected))
        assert {(since, amount) for _, since, amount in rows} == {
            (b.NOW, Decimal("120.00"))
        }
