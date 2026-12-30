"""Two billing accounts never read the same. Written with the code; not run."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID, uuid4

from dotmac_billing.account_holder import _words


def _account(
    customer: UUID | None = None,
    holder: str | None = None,
    ref: str = "",
    day: int = 1,
    last: str = "",
) -> SimpleNamespace:
    made = str(uuid4())
    return SimpleNamespace(
        id=UUID(made[:-4] + last) if last else UUID(made),
        customer_id=customer,
        holder_name=holder,
        currency="NGN",
        external_account_ref=ref or f"own:{made}",
        created_at=datetime(2026, 12, day, 12, tzinfo=UTC),
    )


def test_an_own_and_a_given_account_and_two_holders_of_one_name() -> None:
    customer = uuid4()
    own = _account(customer, ref=f"customer:{customer}", day=2)
    given = _account(customer, day=3)  # it keeps its "own:" reference
    first = _account(holder="Ada", last="aaaa")
    other = _account(holder="Ada", last="bbbb")
    rows = [own, given, first, other]
    said = _words(rows, rows, {customer: ("Ada", "C-12")}, UTC)
    assert said[own.id] == "C-12 Ada (NGN, account 1)"
    assert said[given.id] == "C-12 Ada (NGN, account 2)"
    assert said[first.id] == "Ada (NGN, opened 2026-12-01, aaaa)"
    assert said[other.id] == "Ada (NGN, opened 2026-12-01, bbbb)"
    # asked alone, it says the same
    assert _words([first], rows, {}, UTC) == {first.id: said[first.id]}


def test_no_code_is_shown_without_need() -> None:
    customer = uuid4()
    only = _account(customer)
    ada = _account(holder="Ada", day=1)
    later = _account(holder="Ada", day=2)
    rows = [only, ada, later]
    said = _words(rows, rows, {customer: ("Obi", "C-7")}, UTC)
    assert said[only.id] == "C-7 Obi (NGN)"
    assert said[ada.id] == "Ada (NGN, opened 2026-12-01)"
    assert said[later.id] == "Ada (NGN, opened 2026-12-02)"


def test_without_the_holder_only_the_currency_and_billings_own_number() -> None:
    customer = uuid4()
    one, two = _account(customer, day=2), _account(customer, day=3)
    rows = [one, two]
    said = _words([two], rows, {customer: ("Obi", "C-7")}, UTC, holder=False)
    assert said == {two.id: "NGN, account 2"}
