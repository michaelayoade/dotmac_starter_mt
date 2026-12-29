"""A withdrawn warning is forgotten for every invoice it named, paid or not."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from uuid import uuid4

from dotmac_collections import chasing


def test_every_named_invoice_is_unwarned_and_only_those(monkeypatch) -> None:
    account = uuid4()
    case = SimpleNamespace(
        warned={"paid": "2027-03-01", "open": "2027-03-01", "earlier": "2027-02-01"}
    )
    opened: list[object] = []
    monkeypatch.setattr(chasing, "open_case", lambda db, t, a: opened.append(a) or case)
    invoices = [
        {"id": str(uuid4()), "account": str(account), "ref": ref, "warned": True}
        for ref in ("paid", "open", "earlier")
    ]
    chasing._unwarn(None, uuid4(), invoices, date(2027, 3, 1))
    assert case.warned == {"earlier": "2027-02-01"}
    assert opened == [account]
