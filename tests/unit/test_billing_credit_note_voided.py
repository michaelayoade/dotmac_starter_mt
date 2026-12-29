"""Billing says whether the credit note of one source was voided (D-2251)."""

from types import SimpleNamespace
from uuid import UUID

import pytest
from dotmac_billing import credit_note_voided
from dotmac_kernel.cache import TenantScope
from sqlalchemy.dialects import postgresql

COMPANY, INVOICE = UUID(int=1), UUID(int=2)


@pytest.mark.parametrize("voided", [True, False])
def test_the_note_is_found_by_what_its_fact_keeps(voided: bool) -> None:
    """The real question to the database: a stand-in for the answer only."""
    asked = []

    def execute(statement):
        asked.append(statement)
        return SimpleNamespace(first=lambda: (INVOICE,) if voided else None)

    found = credit_note_voided(
        SimpleNamespace(execute=execute),
        scope=TenantScope(COMPANY),
        invoice_id=INVOICE,
        source_ref="usage_credit:7",
    )
    said = asked[0].compile(dialect=postgresql.dialect())
    assert found is voided
    assert "fact_payload ->> " in str(said)
    assert "credits_document_id = " in str(said)
    assert f"usage_credit:7:credit:{INVOICE}" in said.params.values()
    assert COMPANY in said.params.values()
