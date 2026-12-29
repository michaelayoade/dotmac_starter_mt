"""A credit note that can't be written while nothing keeps the register waits."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_billing import credit_waits, tax_back
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.testing.stand_ins import stand_in


@pytest.mark.parametrize(("missing", "rows"), [(True, 1), (False, 0)])
def test_kept_only_where_the_note_cannot_be_written(
    monkeypatch: pytest.MonkeyPatch, missing: bool, rows: int
) -> None:
    monkeypatch.setattr(tax_back, "register_missing", lambda db, scope, inv: missing)
    added: list = []
    db = SimpleNamespace(add=added.append, flush=lambda: None)
    invoice = SimpleNamespace(
        id=uuid4(), billing_account_id=uuid4(), currency="NGN", minor_units=2
    )
    said = credit_waits.kept(
        db,
        scope=TenantScope(uuid4()),
        invoice=invoice,
        amount=Decimal("3000"),
        reason="Bounced",
        source_ref="bounce:1",
        at=datetime(2026, 4, 10, tzinfo=UTC),
    )
    assert said is missing
    assert len(added) == rows
    assert not added or added[0].held_because == credit_waits.WAITS


def test_a_voided_invoice_ends_its_wait_without_a_note(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dotmac_billing import service

    tenant, at = uuid4(), datetime(2026, 4, 10, tzinfo=UTC)
    wait = SimpleNamespace(
        tenant_id=tenant,
        document_id=uuid4(),
        ended_at=None,
        credit_note_id=None,
    )
    monkeypatch.setattr(
        service,
        "_one",
        stand_in(service._one, lambda db, **kw: SimpleNamespace(id=wait.document_id)),
    )
    db = SimpleNamespace(
        get=lambda *a: wait, scalar=lambda *a: uuid4(), flush=lambda: None
    )
    credit_waits._write(db, tenant, uuid4(), "job", at)
    assert (wait.ended_at, wait.credit_note_id) == (at, None)
