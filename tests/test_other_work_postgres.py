"""PostgreSQL proof (D-1361, D-1435): the columns of a submitted claim line that
name a job stand still."""

from __future__ import annotations

import os
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from tests.test_expenses_approval_postgres import (
    _audit_actions,
    _session,
    _submitted,
    admin,
    company,
)

pytestmark = pytest.mark.skipif(
    not os.getenv("TEST_MIGRATION_DATABASE_URL", "").startswith("postgresql"),
    reason="requires TEST_MIGRATION_DATABASE_URL (the owner) pointing at Postgres",
)

__all__ = ["_audit_actions", "admin", "company"]  # the fixtures, used by name


@pytest.mark.parametrize(
    "column, value",
    [
        ("visit_id", uuid.uuid4()),
        ("project_id", uuid.uuid4()),
        ("vehicle_id", uuid.uuid4()),
        ("tax_amount", 1),
        ("other_work_name", "another"),
        ("other_work_state", "confirmed"),
        ("other_work_connection", uuid.uuid4()),
        ("other_work_kind", "ticket"),
        ("other_work_id", "abc"),
        ("other_work_number", "TKT-1"),
    ],
)
def test_a_submitted_line_keeps_what_it_names(admin, company, column, value) -> None:
    tenant, org = company
    claim_id = _submitted(admin, tenant, org)
    with _session(admin, tenant) as db, pytest.raises(DBAPIError, match="immutable"):
        db.execute(
            text(
                f"UPDATE mod_expenses.expense_claim_lines SET {column} = :v "  # noqa: S608
                "WHERE claim_id = :c"
            ),
            {"v": value, "c": claim_id},
        )
