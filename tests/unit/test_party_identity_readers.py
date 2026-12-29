"""A personal detail is not read around the identity right of the record that
opens the person."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

from dotmac_party import identity_record, openers


def test_a_supplier_tax_number_asks_the_suppliers_right(monkeypatch) -> None:
    mine, theirs = uuid4(), uuid4()
    rows = [("a", mine, "T-1"), ("b", theirs, "T-2")]
    db = SimpleNamespace(execute=lambda _: SimpleNamespace(all=lambda: rows))
    monkeypatch.setattr(openers, "identity_visible", lambda *_: {mine})
    read = identity_record._shown("tax_reference", "Tax number", "tax_number")
    scope = SimpleNamespace(tenant_id=uuid4())
    viewer = SimpleNamespace(holds=lambda _: True)
    reader = read.read
    assert reader(db, scope, ["a", "b"], viewer) == {"a": "T-1"}
