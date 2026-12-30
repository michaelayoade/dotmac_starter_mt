""" "Waiting for money": one list for the account's page and the portal, in the
same words, with a total, and never called a debt.

Not run: testing is off."""

from __future__ import annotations

from dotmac_money_flows.with_accounts import (
    WAITING_FOR_MONEY,
    module_with_accounts,
)

_SPEC = WAITING_FOR_MONEY.kind.declared.spec


def test_it_hangs_on_the_billing_account() -> None:
    (relation,) = [
        r for r in module_with_accounts.relations if r.key == "waiting_for_money"
    ]
    assert relation.of == "billing_account"
    assert relation.list_code == _SPEC.code


def test_it_shows_a_total_of_the_amounts() -> None:
    assert [card.total for card in _SPEC.cards] == ["amount"]


def test_the_customer_is_shown_what_staff_are() -> None:
    (said,) = WAITING_FOR_MONEY.model.__kind__.shown
    assert said.account == "customer_id"
    assert set(said.fields) == {
        "description",
        "from_day",
        "to_day",
        "amount",
        "currency",
        "since",
    }
    assert said.actions == ()


def test_only_the_accounts_own_sign_in_sees_it() -> None:
    """A need would open the list to whoever helps on another's account."""
    (said,) = WAITING_FOR_MONEY.model.__kind__.shown
    assert said.own_only and not said.needs


def test_it_is_never_called_a_debt_or_overdue() -> None:
    words = " ".join(
        [
            _SPEC.title.default,
            *(card.label.default for card in _SPEC.cards),
            *(
                column.label.default
                for column in WAITING_FOR_MONEY.data.columns
                if hasattr(column.label, "default")
            ),
        ]
    ).lower()
    assert "waiting for money" in words
    assert not {"debt", "overdue", "owed", "arrears"} & set(words.split())
