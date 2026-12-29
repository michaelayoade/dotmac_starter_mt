"""A1: the account a sold asset's invoice books to is held by the asset
settings, so the ledger can't move or retire it. Written, not run."""

from types import SimpleNamespace
from uuid import uuid4

from dotmac_assets import held_accounts
from dotmac_assets.settings import DISPOSAL_SALE_ACCOUNT


def test_the_sale_account_is_held(monkeypatch) -> None:
    account = str(uuid4())
    monkeypatch.setattr(
        held_accounts,
        "resolve",
        lambda db, spec, **more: account if spec is DISPOSAL_SALE_ACCOUNT else "",
    )
    nothing = SimpleNamespace(
        scalars=lambda query: [], execute=lambda query: [], scalar=lambda query: None
    )

    assert list(held_accounts.held(nothing, uuid4())) == [account]
