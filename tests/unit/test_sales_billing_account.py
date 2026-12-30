"""A sale opens the billing account where there is none (not run)."""

from __future__ import annotations

from uuid import uuid4

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_sales import billed


def test_a_sale_writes_prepaid_and_has_no_setting_for_it() -> None:
    from dotmac_sales import settings

    assert billed._SALE_WRITES == "prepaid"
    assert "new_account_type" not in {spec.key for spec in settings.SPECS}


@pytest.mark.parametrize("held,state", [(1, "used"), (2, "several")])
def test_an_account_that_is_there_is_used_or_left_to_staff(
    monkeypatch: pytest.MonkeyPatch, held: int, state: str
) -> None:
    monkeypatch.setattr(billed, "_accounts_held", lambda *a: held)
    monkeypatch.setattr(billed, "_closed", lambda *a: [])
    assert billed._account_says(None, uuid4(), uuid4(), "NGN") == state


def test_nothing_is_opened_where_one_is_there(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    monkeypatch.setattr(billed, "_accounts_held", lambda *a: 1)
    monkeypatch.setattr(billed, "_closed", lambda *a: [])
    monkeypatch.setattr(
        billed,
        "create_billing_account",
        stand_in(
            billed.create_billing_account,
            lambda *a, **k: pytest.fail("opened a second"),
        ),
    )
    ctx = SimpleNamespace(db=None, tenant_id=uuid4())
    billed._open_account(ctx, uuid4(), "NGN")


@pytest.mark.parametrize(
    ("left", "may", "runs", "why"),
    [
        ((), True, 1, ""),
        (("unused money of 1.00",), True, 0, "unused money of 1.00"),
        ((), False, 0, "whoever accepted may not reopen an account"),
    ],
)
def test_a_closed_account_is_reopened_only_by_billings_command(
    monkeypatch: pytest.MonkeyPatch,
    left: tuple[str, ...],
    may: bool,
    runs: int,
    why: str,
) -> None:
    from types import SimpleNamespace

    ran: list[object] = []
    account = SimpleNamespace(id=uuid4(), closed_on="2026-03-01")
    monkeypatch.setattr(
        billed, "obstacles", stand_in(billed.obstacles, lambda *a: left)
    )
    monkeypatch.setattr(billed, "run_command", lambda *a: ran.append(a))
    monkeypatch.setattr(billed, "billing_commands", lambda _p: {billed._REOPEN: 1})
    ctx = SimpleNamespace(
        db=SimpleNamespace(get=lambda *a: account),
        tenant_id=uuid4(),
        audience=billed.STAFF,
        can=lambda _right: may,
        key=None,
    )
    assert billed._come_back(ctx, [account.id]) == why
    assert len(ran) == runs


def test_reopen_is_offered_only_with_billings_right() -> None:
    from dotmac_sales import definitions

    action = definitions.QUOTE.kind.declared.spec.action("reopen_account")
    assert action.applies_to({"account": "Closed"})
    assert not action.applies_to({})


def test_sales_stands_without_billing() -> None:
    from dotmac_sales import definitions

    assert hasattr(definitions, "ACCOUNT_SAYS")
    assert hasattr(definitions, "OPEN_ACCOUNT")
