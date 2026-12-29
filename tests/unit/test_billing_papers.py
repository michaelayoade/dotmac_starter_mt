"""Billing's papers: the buttons exist with them, and each text has its field."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_billing import papers
from dotmac_billing.paper_buttons import BEFORE_GIVEN, PAPERS
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.testing.stand_ins import stand_in


def test_each_paper_can_be_made_and_sent() -> None:
    assert {
        f"{record}.{button}"
        for record in ("invoice", "receipt", "statement")
        for button in ("pdf", "send")
    } | {"invoice.credited"} == set(PAPERS)


def test_every_message_has_a_starting_text_with_its_number_only() -> None:
    assert {text.code for text in papers._TEXTS} == {
        notice.code for notice in papers._NOTICES.values()
    }
    assert all(text.fields <= {"number"} for text in papers._TEXTS)


def test_the_plain_page_escapes_what_it_is_given() -> None:
    from uuid import uuid4

    paper = papers._Paper(
        "billing.receipt",
        "receipt",
        "billing.billing_payment",
        uuid4(),
        "key",
        "R<1>",
        uuid4(),
        {
            "title": "Receipt",
            "number": "R<1>",
            "date": "2026-01-01",
            "customer": "<b>Name</b>",
            "currency": "NGN",
            "amount": "10.00",
        },
    )
    page = papers._plain(paper)
    assert "<b>" not in page and "R&lt;1&gt;" in page


def test_an_invoice_is_not_sent_on_issue_unless_switched_on() -> None:
    assert papers.SEND_WHEN_ISSUED.default is False
    handled = {h.event_type for h in papers.module_with_papers.event_handlers}
    assert "billing.invoice.document.fact.v3" in handled


def test_the_closing_statement_is_shown_first_and_has_its_own_words() -> None:
    assert {"closing.send"} <= set(papers.PAPERS) & set(papers.WORKS)
    assert "billing.closing_statement_sent" in {t.code for t in papers._TEXTS}


def _given_after(
    monkeypatch: pytest.MonkeyPatch,
    *,
    saved: int,
    paid: int,
    name: str | None = "Made-up holder",
) -> SimpleNamespace:
    """A payment saved and paid so many days from the gift, box off."""
    given = datetime(2026, 12, 10, 12, tzinfo=UTC)
    payment = SimpleNamespace(
        id=uuid4(),
        billing_account_id=uuid4(),
        created_at=given + timedelta(days=saved),
        occurred_at=given + timedelta(days=paid),
        source_settlement_key="R-1",
        currency="NGN",
        amount=Decimal("30000"),
        minor_units=2,
    )
    monkeypatch.setattr(papers, "_row", stand_in(papers._row, lambda *_: payment))
    monkeypatch.setattr(
        papers, "_refuse_bounced", stand_in(papers._refuse_bounced, lambda *_: None)
    )
    monkeypatch.setattr(papers.passing, "is_part", lambda _: False)
    monkeypatch.setattr(
        papers,
        "open_gift",
        stand_in(
            papers.open_gift,
            lambda *_: SimpleNamespace(
                sees_earlier=False, given_at=given, holder_name=name
            ),
        ),
    )
    monkeypatch.setattr(papers, "company_zone", lambda *_: UTC)
    return payment


@pytest.mark.parametrize(("saved", "paid"), [(-1, -1), (1, -1)])
def test_a_payment_from_before_the_account_was_given_is_never_sent(
    monkeypatch: pytest.MonkeyPatch, saved: int, paid: int
) -> None:
    # D-1028, D-1060: it would go to the new customer
    payment = _given_after(monkeypatch, saved=saved, paid=paid)
    ctx = SimpleNamespace(db=None, tenant_id=uuid4())
    for road in (
        lambda: PAPERS["receipt.send"](ctx, payment.id, {}),
        lambda: papers.COPIES["receipt"](ctx, payment.id),
    ):
        with pytest.raises(ActionRefused) as refused:
            road()
        assert refused.value.word == BEFORE_GIVEN


def test_its_receipt_is_made_in_the_name_of_then_for_nobody(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # D-1059: handed over by staff
    payment = _given_after(monkeypatch, saved=-1, paid=-1)
    made: list = []
    monkeypatch.setattr(papers, "_issue", lambda _ctx, paper: made.append(paper))
    ctx = SimpleNamespace(db=None, tenant_id=uuid4())

    PAPERS["receipt.pdf"](ctx, payment.id, {})

    assert made[0].values["customer"] == "Made-up holder"
    assert made[0].customer_id is None
    assert made[0].request_key.endswith(":holder")


def test_without_a_kept_name_none_is_made(monkeypatch: pytest.MonkeyPatch) -> None:
    payment = _given_after(monkeypatch, saved=-1, paid=-1, name=None)
    ctx = SimpleNamespace(db=None, tenant_id=uuid4())
    with pytest.raises(ActionRefused) as refused:
        PAPERS["receipt.pdf"](ctx, payment.id, {})
    assert refused.value.word == BEFORE_GIVEN


def test_paid_on_the_day_of_the_gift_and_saved_after_is_the_customers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payment = _given_after(monkeypatch, saved=1, paid=0)
    ctx = SimpleNamespace(db=None, tenant_id=uuid4())

    assert papers._paid_before_the_gift(ctx, payment) is None
