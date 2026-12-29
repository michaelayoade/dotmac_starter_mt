"""A new column that may name a person or company says what a merge does with
it: ``dotmac_kernel.party_held``. Silent ones are named here."""

from __future__ import annotations

from dotmac_kernel import party_held

import app.example.main  # noqa: F401  composes every module's tables


def test_no_column_is_silent() -> None:
    assert (
        party_held.silent() == []
    ), "say moves, holds or ignored for these, next to their model"
