"""pm_0021 on a database WITH companies, money and reports: the way up and the
way down (job P, C1, C6 and C7). Written, never run.

PostgreSQL only; skipped where no database is given.
"""

# ``migrated`` is the fixture of the payments isolation cases, taken by name.
# ruff: noqa: F811

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.money import Money, currency
from dotmac_payments.contracts import (
    CashOutcomeKind,
    ConfirmationSource,
    ObserveCashOutcome,
    OpenPaymentIntent,
    PaymentPurpose,
    RecordConfirmation,
)
from dotmac_payments.refunds import observe_cash_outcome
from dotmac_payments.service import open_payment_intent, record_confirmation
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from alembic import command
from tests.test_payments_isolation import (  # noqa: F401  (fixture)
    _payments_config,
    _tenant_session,
    migrated,
)

BEFORE = "pm_0020_slip_says"
AFTER = "pm_0021_provider_returns"
CONNECTION = uuid.UUID("5f0c1d5e-0000-4000-8000-00000000000a")
PAID = Money.of(Decimal("10000.00"), currency("NGN"))
PART = Money.of(Decimal("4000.00"), currency("NGN"))


def _company(admin_url: str, number: int) -> uuid.UUID:
    tenant = uuid.uuid4()
    engine = create_engine(admin_url)
    with engine.begin() as connection:
        connection.execute(
            text("INSERT INTO public.tenants (id,slug,name) VALUES (:id,:s,:s)"),
            {"id": tenant, "s": f"returns-{number}"},
        )
    engine.dispose()
    return tenant


def _word(app_url: str, tenant: uuid.UUID, name: str, failed: bool = False) -> None:
    """A payment and one word about money given back of it, under ``name``."""
    scope = TenantScope(tenant)
    reference = f"p-{uuid.uuid4().hex[:10]}"
    with _tenant_session(app_url, tenant) as db:
        intent = open_payment_intent(
            db,
            scope=scope,
            command=OpenPaymentIntent(
                payer_reference="account:1",
                purpose=PaymentPurpose.ACCOUNT_CREDIT_DEPOSIT,
                requested=PAID,
                reference=reference,
                provider_type="PAYSTACK",
                channel="CARD",
            ),
        )
        paid = record_confirmation(
            db,
            scope=scope,
            command=RecordConfirmation(
                intent_id=intent.id,
                source=ConfirmationSource.PROVIDER_RECONCILIATION,
                external_reference=reference,
                confirmed=PAID,
            ),
        )
        observe_cash_outcome(
            db,
            scope=scope,
            command=ObserveCashOutcome(
                confirmation_id=paid.id,
                kind=(
                    CashOutcomeKind.REFUND_FAILED
                    if failed
                    else CashOutcomeKind.REFUND_COMPLETED
                ),
                amount=PART,
                provider_type="PAYSTACK",
                outcome_reference=name,
                refund_reference=name[:64],
            ),
        )
        db.commit()


def _report(
    app_url: str,
    tenant: uuid.UUID,
    key: str,
    *,
    connection_id: uuid.UUID | None = CONNECTION,
    closed: bool = False,
) -> None:
    kind = key.split(":", 1)[0]
    now = datetime.now(UTC)
    with _tenant_session(app_url, tenant) as db:
        db.execute(
            text(
                "INSERT INTO mod_payments.provider_reports "
                "(id, tenant_id, said_key, kind, provider_type, "
                "external_reference, amount, currency_code, seen_at, "
                "connection_id, closed_at, outcome) VALUES (:id, :t, :key, :kind, "
                "'PAYSTACK', 'ref', 4000, 'NGN', :now, :connection, :closed, "
                ":outcome)"
            ),
            {
                "id": uuid.uuid4(),
                "t": tenant,
                "key": key,
                "kind": kind,
                "now": now,
                "connection": connection_id,
                "closed": now if closed else None,
                "outcome": "done" if closed else None,
            },
        )
        db.commit()


def _payout(app_url: str, tenant: uuid.UUID, reference: str, **more: object) -> None:
    columns = {
        "id": uuid.uuid4(),
        "tenant_id": tenant,
        "provider_type": "PAYSTACK",
        "payout_reference": reference,
        "currency_code": "NGN",
        "net_amount": Decimal("9850"),
        "paid_on": date(2026, 6, 30),
        "recorded_at": datetime.now(UTC),
        **more,
    }
    with _tenant_session(app_url, tenant) as db:
        db.execute(
            text(
                f"INSERT INTO mod_payments.provider_payouts ({', '.join(columns)}) "  # noqa: S608
                f"VALUES ({', '.join(f':{name}' for name in columns)})"
            ),
            columns,
        )
        db.commit()


def _all(app_url: str, tenant: uuid.UUID, query: str) -> list[tuple]:
    with _tenant_session(app_url, tenant) as db:
        return [tuple(row) for row in db.execute(text(query))]


_FILLED = (
    "SELECT r.said_key, o.outcome_reference, r.provider_ref "
    "FROM mod_payments.provider_reports r "
    "LEFT JOIN mod_payments.payment_cash_outcomes o ON o.id = r.outcome_id"
)


def _filled(app_url: str, tenant: uuid.UUID) -> dict[str, tuple]:
    return {row[0]: row[1:] for row in _all(app_url, tenant, _FILLED)}


@pytest.mark.parametrize("migrated", [BEFORE], indirect=True)
def test_the_way_up_in_two_companies_that_hold_the_same_ids(migrated) -> None:
    admin, app = migrated
    companies = (_company(admin, 1), _company(admin, 2))
    for tenant in companies:
        _word(app, tenant, "RF-1")
        _word(app, tenant, "RF-1:failed", failed=True)
        _report(app, tenant, "refund:RF-1")
        _report(app, tenant, "refund_failed:RF-1")
    command.upgrade(_payments_config(), AFTER)
    for tenant in companies:
        assert _filled(app, tenant) == {
            "refund:RF-1": ("RF-1", f"refund:{CONNECTION}:RF-1"),
            "refund_failed:RF-1": ("RF-1:failed", f"refund:{CONNECTION}:RF-1"),
        }
        # each company only its own: its own row is the one pointed at
        assert not _all(
            app,
            tenant,
            "SELECT 1 FROM mod_payments.provider_reports r WHERE NOT EXISTS "
            "(SELECT 1 FROM mod_payments.payment_cash_outcomes o "
            "WHERE o.id = r.outcome_id AND o.tenant_id = r.tenant_id)",
        )


@pytest.mark.parametrize("migrated", [BEFORE], indirect=True)
def test_the_way_up_fills_only_where_one_word_is_named(migrated) -> None:
    admin, app = migrated
    tenant = _company(admin, 1)
    _word(app, tenant, "MSG-1:alone")
    _word(app, tenant, "X")
    _word(app, tenant, "X:alone")
    _word(app, tenant, "RF-9")
    _word(app, tenant, "RF-C")
    _report(app, tenant, "refund:MSG-1")
    _report(app, tenant, "refund:X")
    _report(app, tenant, "refund:listed:REF")
    _report(app, tenant, "refund:NO-WORD")
    _report(app, tenant, "refund:RF-9", connection_id=None)
    _report(app, tenant, "refund:RF-C", closed=True)
    _payout(app, tenant, "june")
    command.upgrade(_payments_config(), AFTER)
    assert _filled(app, tenant) == {
        "refund:MSG-1": ("MSG-1:alone", None),
        "refund:X": (None, None),
        "refund:listed:REF": (None, None),
        "refund:NO-WORD": (None, None),
        "refund:RF-9": ("RF-9", "refund:RF-9"),
        "refund:RF-C": ("RF-C", f"refund:{CONNECTION}:RF-C"),
    }
    assert _all(
        app,
        tenant,
        "SELECT outcome, closed_at IS NOT NULL FROM mod_payments.provider_reports "
        "WHERE said_key = 'refund:RF-C'",
    ) == [("done", True)]
    for table in ("provider_returns", "provider_report_answers"):
        assert not _all(app, tenant, f"SELECT 1 FROM mod_payments.{table}")  # noqa: S608
    assert _all(
        app, tenant, "SELECT brought_back FROM mod_payments.provider_payouts"
    ) == [(Decimal(0),)]
    # why an old payout is not in the books can be written; its sum can not
    with _tenant_session(app, tenant) as db:
        db.execute(
            text("UPDATE mod_payments.provider_payouts SET not_booked_why = 'x'")
        )
        db.commit()
    with pytest.raises(DBAPIError), _tenant_session(app, tenant) as db:
        db.execute(text("UPDATE mod_payments.provider_payouts SET net_amount = 1"))


def _insert(app_url: str, tenant: uuid.UUID, table: str, columns: dict) -> None:
    with _tenant_session(app_url, tenant) as db:
        db.execute(
            text(
                f"INSERT INTO mod_payments.{table} ({', '.join(columns)}) "  # noqa: S608
                f"VALUES ({', '.join(f':{name}' for name in columns)})"
            ),
            columns,
        )
        db.commit()


def _recorded(app_url: str, tenant: uuid.UUID, what: str) -> None:
    now = datetime.now(UTC)
    if what == "return":
        # money given back that is the company's loss: no payment to name
        _insert(
            app_url,
            tenant,
            "provider_returns",
            {
                "id": uuid.uuid4(),
                "tenant_id": tenant,
                "provider_type": "PAYSTACK",
                "currency_code": "NGN",
                "minor_units": 2,
                "how": "bank_took",
                "amount": 0,
                "loss": 4000,
                "said_at": now,
                "said_by": "case",
                "why": "case",
            },
        )
    elif what == "answer":
        _report(app_url, tenant, "refund:listed:r")
        ((report,),) = _all(
            app_url, tenant, "SELECT id FROM mod_payments.provider_reports"
        )
        _insert(
            app_url,
            tenant,
            "provider_report_answers",
            {
                "id": uuid.uuid4(),
                "tenant_id": tenant,
                "report_id": report,
                "answer": "return:nothing_taken",
                "answered_at": now,
                "answered_by": "case",
                "why": "case",
            },
        )
    else:
        _payout(app_url, tenant, "brought", brought_back=Decimal(1))


@pytest.mark.parametrize("what", ["return", "answer", "brought back"])
def test_the_way_down_is_refused_once_something_is_recorded(migrated, what) -> None:
    admin, app = migrated
    tenant = _company(admin, 1)
    _recorded(app, tenant, what)
    with pytest.raises(RuntimeError, match="recorded here"):
        command.downgrade(_payments_config(), BEFORE)


def test_the_way_down_passes_with_nothing_recorded(migrated) -> None:
    admin, app = migrated
    tenant = _company(admin, 1)
    _report(app, tenant, "refund:RF-1", closed=True)
    reports = (
        "SELECT said_key, kind, amount, outcome, closed_at IS NOT NULL "
        "FROM mod_payments.provider_reports"
    )
    before = _all(app, tenant, reports)
    command.downgrade(_payments_config(), BEFORE)
    assert _all(app, tenant, reports) == before
