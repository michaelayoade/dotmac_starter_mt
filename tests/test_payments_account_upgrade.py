"""pm_0022 on a database WITH companies and reports: it only adds, and the way
down is refused once something was said (D-2061, point 7). Written, never run.

PostgreSQL only; skipped where no database is given.
"""

# ``migrated`` is the fixture of the payments isolation cases, taken by name.
# ruff: noqa: F811

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest

from alembic import command
from tests.test_payments_isolation import (  # noqa: F401  (fixture)
    _payments_config,
    migrated,
)
from tests.test_payments_returns_upgrade import _all, _company, _insert, _report

BEFORE = "pm_0021_provider_returns"
AFTER = "pm_0022_one_merchant_account"
_REPORTS = (
    "SELECT said_key, kind, amount, connection_id, outcome "
    "FROM mod_payments.provider_reports"
)


def _question(app: str, tenant: uuid.UUID, answer: str | None, by: str | None) -> None:
    now = datetime.now(UTC)
    _insert(
        app,
        tenant,
        "provider_accounts",
        {
            "id": uuid.uuid4(),
            "tenant_id": tenant,
            "provider_type": "PAYSTACK",
            "connection_id": uuid.uuid4(),
            "account_mark": "k",
            "seen_at": now,
            "answer": answer,
            "answered_at": None if answer is None else now,
            "answered_by": by,
        },
    )


@pytest.mark.parametrize("migrated", [BEFORE], indirect=True)
def test_the_way_up_only_adds_and_asks_nothing_by_itself(migrated) -> None:
    admin, app = migrated
    companies = (_company(admin, 1), _company(admin, 2))
    for tenant in companies:
        _report(app, tenant, "refund:RF-1")
    before = [_all(app, tenant, _REPORTS) for tenant in companies]
    command.upgrade(_payments_config(), AFTER)
    for tenant, held in zip(companies, before, strict=True):
        assert _all(app, tenant, _REPORTS) == held
        assert not _all(app, tenant, "SELECT 1 FROM mod_payments.provider_accounts")


@pytest.mark.parametrize("answer,by", [(None, None), ("same", "a person")])
def test_the_way_down_is_refused_once_something_is_open_or_said(
    migrated, answer, by
) -> None:
    admin, app = migrated
    tenant = _company(admin, 1)
    _question(app, tenant, answer, by)
    if by is not None:
        ((question,),) = _all(
            app, tenant, "SELECT id FROM mod_payments.provider_accounts"
        )
        _insert(
            app,
            tenant,
            "provider_account_answers",
            {
                "id": uuid.uuid4(),
                "tenant_id": tenant,
                "account_id": question,
                "answer": answer,
                "answered_at": datetime.now(UTC),
                "answered_by": by,
                "why": "case",
            },
        )
    with pytest.raises(RuntimeError, match="recorded here"):
        command.downgrade(_payments_config(), BEFORE)


def test_the_way_down_passes_with_nothing_said(migrated) -> None:
    _, _ = migrated
    command.downgrade(_payments_config(), BEFORE)
