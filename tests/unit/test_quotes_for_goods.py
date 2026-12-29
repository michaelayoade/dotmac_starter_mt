"""A quote request that names a purchase request. Not run."""

from __future__ import annotations

import uuid
from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotmac_procurement import sources, vendor_work
from dotmac_procurement.contracts import ContractError, RequisitionStatus


def _request_line(**said):
    return SimpleNamespace(
        id=uuid.uuid4(),
        line_number=1,
        description="Router",
        quantity=Decimal(4),
        unit="each",
        estimated_unit_cost=Decimal(100),
        item_id=uuid.uuid4(),
        item_ref="Router",
        requested_delivery_date=None,
        **said,
    )


def _session(status, line, added):
    request = SimpleNamespace(
        id=uuid.uuid4(), tenant_id=None, status=status, currency_code="NGN"
    )
    return SimpleNamespace(
        get=lambda model, found: request,
        scalars=lambda said: SimpleNamespace(all=lambda: [line]),
        add_all=added.extend,
    )


def _row():
    return SimpleNamespace(
        id=uuid.uuid4(),
        tenant_id=None,
        currency_code="NGN",
        source_requisition_id=uuid.uuid4(),
    )


def test_the_requests_lines_are_asked_for() -> None:
    line, added, row = _request_line(), [], _row()
    session = _session(RequisitionStatus.APPROVED, line, added)

    sources._from_request_for_quotes(session, row)

    assert [(x.source_requisition_line_id, x.quantity) for x in added] == [
        (line.id, Decimal(4))
    ]
    assert added[0].item_id == line.item_id
    assert row.estimated_amount == Decimal(400)


def test_only_an_approved_request_is_asked_about() -> None:
    session = _session(RequisitionStatus.DRAFT, _request_line(), [])

    with pytest.raises(ContractError, match="not approved"):
        sources._from_request_for_quotes(session, _row())


def test_publishing_asks_for_every_line_as_it_stands(monkeypatch) -> None:
    line = _request_line()
    request = SimpleNamespace(id=uuid.uuid4(), currency_code="NGN")
    db = SimpleNamespace(get=lambda model, found: request, scalars=lambda said: [line])
    changed = SimpleNamespace(
        source_requisition_line_id=line.id,
        quantity=Decimal(5),
        unit="each",
        item_ref="Router",
    )
    monkeypatch.setattr(
        vendor_work.service, "_sourcing_lines", lambda db, tenant, event: [changed]
    )
    row = SimpleNamespace(
        id=uuid.uuid4(),
        tenant_id=None,
        currency_code="NGN",
        source_requisition_id=request.id,
    )

    with pytest.raises(vendor_work.Refused, match="as they stand"):
        vendor_work._asks_the_whole_request(db, row)


def test_a_line_in_another_unit_is_refused(monkeypatch) -> None:
    line = _request_line()
    request = SimpleNamespace(id=uuid.uuid4(), currency_code="NGN")
    db = SimpleNamespace(get=lambda model, found: request, scalars=lambda said: [line])
    changed = SimpleNamespace(
        source_requisition_line_id=line.id,
        quantity=line.quantity,
        unit="box",
        item_ref=line.item_ref,
    )
    monkeypatch.setattr(
        vendor_work.service, "_sourcing_lines", lambda db, tenant, event: [changed]
    )
    row = SimpleNamespace(
        id=uuid.uuid4(),
        tenant_id=None,
        currency_code="NGN",
        source_requisition_id=request.id,
    )

    with pytest.raises(vendor_work.Refused, match="as they stand"):
        vendor_work._asks_the_whole_request(db, row)
