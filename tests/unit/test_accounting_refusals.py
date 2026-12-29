"""A closed month is its own kind of refusal, with the code and the words any
ordinary booking has always said. Written new, not run."""

from __future__ import annotations

import pytest
from dotmac_accounting import ledger
from dotmac_accounting.contracts import InvalidPeriod
from dotmac_kernel.booking import LedgerRefusal, MonthRefused


def test_a_closed_month_says_the_same_words() -> None:
    with pytest.raises(LedgerRefusal) as said, ledger._refusals():
        raise InvalidPeriod("the month is closed")
    assert isinstance(said.value, MonthRefused)
    assert (str(said.value), said.value.code) == ("the month is closed", "not_booked")
