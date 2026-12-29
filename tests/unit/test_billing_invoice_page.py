"""The write-off on the invoice: its own rights, and the amount confirmed."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_billing import account_pages, invoice_page
from dotmac_billing.manifest import COMMANDS
from dotmac_kernel.doctype import field_of
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.testing.stand_ins import stand_in


def test_nobody_has_the_write_off_rights_until_given() -> None:
    held = {p.code: p.default_roles for p in account_pages.module.permissions}
    for name in ("billing.invoice.write_off", "billing.write_off.take_back"):
        assert COMMANDS[name][2] == ()
        assert held[name] == (name,)


def test_the_page_starts_beside_ticketing_without_its_pages() -> None:
    """Ticketing's plain module declares no ticket record; without the word the
    start refuses the two together (D-2498)."""
    said = field_of(invoice_page.INVOICE.model.__table__.c.ticket_id)
    assert said is not None and said.of == "ticketing.ticket"
    assert said.of_variant


def test_only_a_posted_invoice_offers_the_write_off() -> None:
    posted = {"document_kind": "invoice", "lifecycle": "posted"}
    assert invoice_page._posted_invoice(posted)
    assert not invoice_page._posted_invoice({**posted, "lifecycle": "draft"})
    assert not invoice_page._posted_invoice({**posted, "document_kind": "credit_note"})


def test_an_amount_that_changed_writes_nothing_off(monkeypatch) -> None:
    ran = []
    monkeypatch.setattr(
        invoice_page,
        "_open_amount",
        stand_in(invoice_page._open_amount, lambda *a: Decimal("50")),
    )
    monkeypatch.setattr(
        invoice_page, "_run", stand_in(invoice_page._run, lambda *a: ran.append(a))
    )
    ctx = SimpleNamespace(now=None, key="k", actor_id=uuid4())
    with pytest.raises(ActionRefused):
        invoice_page._write_off(ctx, uuid4(), {"amount_open": "60", "why": "x"})
    assert ran == []
