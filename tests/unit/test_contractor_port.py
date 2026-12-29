"""The visit files without the link to the integrator. Not run."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_payables import contractor_port, received, supplier_offers, supplier_port

TENANT = uuid.uuid4()


@pytest.fixture
def alone(monkeypatch) -> None:
    monkeypatch.setattr(contractor_port, "_INTEGRATOR", [])
    monkeypatch.setattr(supplier_port, "_INTEGRATOR", [])


def test_without_the_link_nothing_is_matched(alone) -> None:
    assert received._theirs(None, TENANT, "fin") == []
    assert received.project_of(None, TENANT, "fin", "p1") == (
        None,
        "project_not_here",
    )
    assert received._sender(None, TENANT, "fin") is None


def test_without_the_link_a_restore_cannot_be_ruled_out(alone) -> None:
    assert received._database_mark(None, TENANT) == (
        contractor_port.NO_LINK_MARK,
        True,
    )


def test_without_the_link_the_comparison_says_so(alone, monkeypatch) -> None:
    row = SimpleNamespace(bank_mark="d1")
    monkeypatch.setattr(
        received, "_money_row", stand_in(received._money_row, lambda *a, **k: row)
    )
    ctx = SimpleNamespace(db=None, tenant_id=TENANT)
    with pytest.raises(ActionRefused) as refused:
        received.compared(ctx, uuid.uuid4(), {})
    assert refused.value.word == received._NO_LINK


def test_without_the_link_no_earlier_match_is_looked_for(alone) -> None:
    ctx = SimpleNamespace(db=None, tenant_id=TENANT)
    with pytest.raises(ActionRefused) as refused:
        supplier_offers._siblings(ctx, SimpleNamespace())
    assert refused.value.word == supplier_offers._NO_CONNECTION
