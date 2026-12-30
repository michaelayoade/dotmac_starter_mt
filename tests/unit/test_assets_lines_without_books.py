"""Without books a kept line says what it is for. Written, not run."""

from __future__ import annotations

from decimal import Decimal
from uuid import uuid4

import pytest
from dotmac_accounting.posting_catalogue import RoleCatalogue
from dotmac_assets import actions, books


def test_without_books_the_purpose_is_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(actions, "has_books", lambda: False)
    category = uuid4()
    line = actions.booked_line(uuid4(), "written_off", category, Decimal("-5"))
    assert (line.account_id, line.role, line.credit) == (
        None,
        "written_off",
        Decimal("5"),
    )
    assert line.keys == (("asset_category", str(category)),)


def test_with_books_the_account_is_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(actions, "has_books", lambda: True)
    account = uuid4()
    line = actions.booked_line(account, "cost", uuid4(), Decimal("5"))
    assert (line.account_id, line.role, line.debit) == (account, "", Decimal("5"))


def test_every_kept_purpose_is_a_role_the_books_can_be_given() -> None:
    """D-614: a total of Assets has its list of roles."""
    catalogue = RoleCatalogue.from_data(books.catalogue_data())
    assert catalogue.owner == "assets"
    assert {"cost", "written_off", "write_off_expense"} <= set(catalogue.roles)
