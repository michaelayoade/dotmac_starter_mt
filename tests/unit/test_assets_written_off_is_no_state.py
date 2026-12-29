"""Written off in full is a fact about the money, never a state of the thing."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

from dotmac_assets.contracts import AssetState
from dotmac_assets.used_up import written_off_in_full


def _book(written_off: str) -> SimpleNamespace:
    return SimpleNamespace(
        cost=Decimal("100"),
        residual_value=Decimal("10"),
        written_off=Decimal(written_off),
    )


def test_it_is_said_by_the_book_alone() -> None:
    assert written_off_in_full(_book("90"))
    assert not written_off_in_full(_book("89.99"))
    assert not written_off_in_full(_book("0"))


def test_no_state_of_an_asset_means_written_off() -> None:
    assert "fully_written_off" not in {state.value for state in AssetState}
