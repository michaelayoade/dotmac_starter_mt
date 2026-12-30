"""A customer downloads their own statement: only while switched on."""

from __future__ import annotations

from types import SimpleNamespace

from dotmac_billing import paper_buttons
from dotmac_billing.account_pages import ACCOUNT


def test_the_statement_is_offered_only_while_switched_on(monkeypatch) -> None:
    paper = next(one for one in ACCOUNT.papers if one.code == "statement_copy")
    assert paper.audiences == ("customer",)
    ctx = SimpleNamespace(db=None, tenant_id=None)
    monkeypatch.setitem(paper_buttons.COPIES, "statement", lambda *a: None)
    monkeypatch.setattr(paper_buttons, "resolve_value", lambda *a, **k: False)
    assert paper.when is not None and not paper.when(ctx)
    monkeypatch.setattr(paper_buttons, "resolve_value", lambda *a, **k: True)
    assert paper.when(ctx)
