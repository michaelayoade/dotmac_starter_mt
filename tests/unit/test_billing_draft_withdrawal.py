"""An invoice draft can be given up: from draft only, with a reason, for whoever
may write drafts. Not run yet."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

from dotmac_billing import (
    account_pages,  # noqa: F401
    invoice_draft,
)
from dotmac_billing.invoice_draft import DraftStatus, InvoiceDraft
from dotmac_kernel.audit_record import _steps_by_action
from dotmac_kernel.doctype import kind_of
from dotmac_kernel.testing.stand_ins import stand_in


def test_withdraw_is_from_draft_only_with_a_reason_by_the_makers_right() -> None:
    declared = kind_of(InvoiceDraft.__table__)
    assert declared is not None
    withdraw = {a.code: a for a in declared.record_actions}["withdraw"]
    assert withdraw.right == "billing.invoice.draft"
    assert tuple(withdraw.from_states) == ("draft",)
    assert withdraw.to == DraftStatus.WITHDRAWN.value
    assert withdraw.reason


def test_a_withdrawn_draft_offers_no_copy() -> None:
    """D-763: what stood on it may be billed again since."""
    assert not invoice_draft._copyable({"status": "withdrawn"})
    assert invoice_draft._copyable({"status": "draft"})
    assert invoice_draft._copyable({"status": "issued"})


def test_withdrawing_ends_the_requests_about_it(monkeypatch) -> None:
    """D-764: with the reason, whoever had asked."""
    ended = []
    monkeypatch.setattr(
        invoice_draft.approval,
        "end_asks",
        stand_in(
            invoice_draft.approval.end_asks, lambda ctx, *said: ended.append(said)
        ),
    )
    draft = SimpleNamespace(status=DraftStatus.DRAFT)
    ctx = SimpleNamespace(db=SimpleNamespace(get=lambda *a: draft, flush=lambda: None))
    record_id = uuid4()
    with _steps_by_action([InvoiceDraft.__table__]):
        invoice_draft._withdraw(ctx, record_id, reason="typed twice")
    assert draft.status == DraftStatus.WITHDRAWN
    assert ended == [("invoice", str(record_id), "typed twice")]
