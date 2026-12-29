"""A new credit note: its paper is always made, mailed only where the company
sends invoices. Written, not run."""

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_billing import papers
from dotmac_kernel.testing.stand_ins import stand_in


@pytest.mark.parametrize("send", [False, True])
def test_the_paper_is_made_and_mailed_only_where_sending_is_on(
    monkeypatch, send
) -> None:
    done: list[str] = []
    monkeypatch.setattr(papers, "_installed", [True])
    monkeypatch.setattr(
        papers, "resolve", stand_in(papers.resolve, lambda *a, **k: send)
    )
    monkeypatch.setattr(
        papers,
        "_invoice_paper",
        stand_in(papers._invoice_paper, lambda *a: "paper"),
    )
    monkeypatch.setattr(
        papers, "_issue", stand_in(papers._issue, lambda *a: done.append("made"))
    )
    monkeypatch.setattr(
        papers, "_send", stand_in(papers._send, lambda *a: done.append("sent"))
    )
    papers._after_credit(SimpleNamespace(db=None, tenant_id=uuid4()), uuid4(), {})
    assert done == (["made", "sent"] if send else ["made"])
