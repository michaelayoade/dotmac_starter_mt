"""What approving and paying a supplier payment may say about it (pa_0035): the
table takes the account paid to at approval, and the day and the account paid from
when the money leaves; nothing else, and neither at another moment. Written, never
run."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from tests.test_accounting_payables_isolation import _seed_payment, _seed_tenants
from tests.test_accounting_payables_isolation import migrated_finance as _fixture

migrated_finance = _fixture

_CHANGE = "UPDATE mod_payables.supplier_payments SET {} WHERE id=:id"
_APPROVE = (
    "status='APPROVED',approved_by='user:a',approved_at=now(),approval_reference='r'"
)
_PAID = "status='RECORDED',recorded_by='user:r',recorded_at=now(),bank_reference='b'"
_ACCOUNT = (
    f"supplier_bank_account_id='{uuid.uuid4()}',supplier_bank_number_changed_at=now()"
)
_DAY = "value_date=DATE '2026-09-05',cash_account_ref='account:1011'"


def test_each_step_says_its_own_and_nothing_else(
    migrated_finance: tuple[str, str],
) -> None:
    admin_url, _ = migrated_finance
    tenant, _ = _seed_tenants(admin_url)
    payment, _ = _seed_payment(admin_url, tenant)
    engine = create_engine(admin_url)

    def refused(*parts: str) -> None:
        with (
            engine.connect() as conn,
            pytest.raises(DBAPIError, match="supplier payment facts are immutable"),
        ):
            conn.execute(text(_CHANGE.format(",".join(parts))), {"id": payment})

    def done(*parts: str) -> None:
        with engine.begin() as conn:
            conn.execute(text(_CHANGE.format(",".join(parts))), {"id": payment})

    refused(_ACCOUNT)
    refused(_APPROVE, _DAY)
    refused(_APPROVE, "net_amount=99")
    done(_APPROVE, _ACCOUNT)
    refused(_DAY)
    refused(_PAID, _ACCOUNT.replace("=now()", "=NULL"))
    refused(_PAID, "supplier_ref='party:other'")
    done(_PAID, _DAY)
    with engine.connect() as conn:
        kept = conn.execute(
            text(
                "SELECT status,value_date::text,cash_account_ref,"
                "supplier_bank_account_id IS NOT NULL "
                "FROM mod_payables.supplier_payments WHERE id=:id"
            ),
            {"id": payment},
        ).one()
    assert tuple(kept) == ("RECORDED", "2026-09-05", "account:1011", True)
    refused(
        "status='REVERSED',reversed_by='user:v',reversed_at=now(),"
        "reversal_reason='x',reversal_date=DATE '2026-09-06'",
        "value_date=DATE '2026-09-06'",
    )
    engine.dispose()
