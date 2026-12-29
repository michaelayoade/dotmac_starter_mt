"""Which roles have no account yet, and what the refusal says."""

from __future__ import annotations

from uuid import uuid4

from dotmac_accounting import roles
from dotmac_accounting.posting_catalogue import RoleCatalogue, RoleCatalogueRegistry
from dotmac_tax import books


def test_the_roles_without_an_account_are_named(monkeypatch) -> None:
    account = str(uuid4())
    rules = {books.TAX_OUTPUT: {books.RETURN_KEY: {"VAT": account}}}
    monkeypatch.setattr(roles, "resolve_strict", lambda *a, **k: rules)
    registry = RoleCatalogueRegistry()
    registry.register(RoleCatalogue.from_data(books.catalogue_data()))
    found = roles.unset_roles(
        None, uuid4(), books.OWNER, registry, {books.RETURN_KEY: "VAT"}
    )
    assert "tax: tax output by return code" not in found
    assert "tax: tax input by return code" in found
    assert "tax: tax penalty" in found
