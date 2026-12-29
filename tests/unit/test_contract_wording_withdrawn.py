"""Withdrawing a wording stops new contracts, never a new version of one that
already has it."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_commercial_agreements import contracts
from dotmac_kernel.lists import ActionRefused


def _context(status: str) -> SimpleNamespace:
    tenant = uuid4()
    wording = SimpleNamespace(tenant_id=tenant, status=status, body="Terms")
    return SimpleNamespace(
        tenant_id=tenant, db=SimpleNamespace(get=lambda model, key: wording)
    )


def test_a_withdrawn_wording_is_for_no_further_contract() -> None:
    with pytest.raises(ActionRefused):
        contracts._published(_context("withdrawn"), uuid4())


def test_a_contract_that_has_it_still_makes_versions_from_it() -> None:
    ctx = _context("withdrawn")
    assert contracts._published(ctx, uuid4(), held=True).body == "Terms"


def test_a_draft_serves_neither() -> None:
    for held in (False, True):
        with pytest.raises(ActionRefused):
            contracts._published(_context("draft"), uuid4(), held=held)


def test_a_wording_keeps_its_names_until_it_is_pressed(monkeypatch) -> None:
    """No old end date or list of services is carried into the question."""
    words = "Until {end_date}:\n{services}"
    monkeypatch.setattr(contracts, "_last_version", lambda ctx, row: None)
    wording = SimpleNamespace(tenant_id=uuid4(), body=words)
    ctx = SimpleNamespace(
        tenant_id=wording.tenant_id,
        db=SimpleNamespace(get=lambda model, key: wording),
    )
    assert contracts._offered(ctx, SimpleNamespace(wording_id=uuid4())) == words
