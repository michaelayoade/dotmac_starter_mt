"""A role whose account a module keeps on a record of its own, by the line's key:
the cost of an expense category. Made-up data; written, not yet run."""

# ruff: noqa: F811 - the imported fixture is the argument
from __future__ import annotations

import uuid
from collections.abc import Mapping
from decimal import Decimal
from typing import Any

import pytest
from dotmac_accounting import roles
from dotmac_accounting.posting_catalogue import RoleCatalogue, RoleCatalogueRegistry
from dotmac_kernel import booking
from dotmac_kernel.booking import LedgerRefusal, Line, declare_role_account
from dotmac_kernel.testing.stand_ins import stand_in

from tests.unit.test_accounting_service import (  # noqa: F401
    TENANT,
    _chart_and_period,
    db,
)

OWNER = "case_expenses"


def _role(role: str, *keys: str) -> dict[str, object]:
    return {
        "role": role,
        "mapping_keys": list(keys),
        "required_keys": [],
        "allowed_classes": ["ASSET"],
        "wildcard_allowed": False,
        "meaning": role,
        "tax_phase": None,
    }


CATALOGUE = RoleCatalogue.from_data(
    {
        "owner": OWNER,
        "version": "1",
        "roles": [_role("cost", "expense_category"), _role("owed")],
    }
)


@pytest.fixture
def catalogues(monkeypatch: pytest.MonkeyPatch) -> RoleCatalogueRegistry:
    """The owner's roles; no rule is set for any of them."""
    monkeypatch.setattr(roles, "_rules", stand_in(roles._rules, lambda *a: {}))
    found = RoleCatalogueRegistry()
    found.register(CATALOGUE)
    return found


def _said(category: str) -> tuple[Line, ...]:
    keys = (("expense_category", category),) if category else ()
    return (
        Line(role="cost", keys=keys, debit=Decimal(10)),
        Line(role="owed", credit=Decimal(10)),
    )


def test_each_category_answers_with_its_own_account(
    db: Any, catalogues: RoleCatalogueRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, cash, capital, _ = _chart_and_period(db)
    held = {"T-12": cash.id, "T-13": capital.id}
    asked: list[Mapping[str, str]] = []

    def cost(db: Any, tenant_id: uuid.UUID, keys: Mapping[str, str]) -> Any:
        asked.append(keys)
        return held.get(keys.get("expense_category", ""))

    monkeypatch.setattr(booking, "_role_accounts", {})
    declare_role_account(OWNER, "cost", cost)
    declare_role_account(OWNER, "owed", lambda db, tenant_id, keys: cash.id)

    found = roles.with_accounts(db, TENANT, OWNER, catalogues, _said("T-12"))
    assert [line.account_id for line in found] == [cash.id, cash.id]
    assert asked == [{"expense_category": "T-12"}]

    # no answer, or no category said: refused in words, never booked elsewhere
    for category, words in (
        ("T-99", "No account is set for cost for T-99. .*case_expenses"),
        ("", "No account is set for cost. "),
    ):
        with pytest.raises(LedgerRefusal, match=words):
            roles.with_accounts(db, TENANT, OWNER, catalogues, _said(category))
    # its class counts here as for any other role
    with pytest.raises(LedgerRefusal, match="can't be used"):
        roles.with_accounts(db, TENANT, OWNER, catalogues, _said("T-13"))


def test_a_role_with_an_account_for_each_value_is_not_said_to_have_none(
    db: Any, catalogues: RoleCatalogueRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(booking, "_role_accounts", {})
    declare_role_account(OWNER, "cost", lambda db, tenant_id, keys: None)
    declare_role_account(OWNER, "owed", lambda db, tenant_id, keys: None)
    assert roles.roles_never_set(db, TENANT, CATALOGUE) == [f"{OWNER}: owed"]
    assert roles.accounts_of_roles(db, TENANT, OWNER, {"cost", "owed"}) == set()
