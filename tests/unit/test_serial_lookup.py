"""A serial number is found as it is written first; differing only in capitals
otherwise; never guessed between two. Written new, not run.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from dotmac_inventory import posting


def _rows(*numbers: str) -> SimpleNamespace:
    return SimpleNamespace(serials={(1, number): number for number in numbers})


def test_exact_first_then_one_and_never_a_guess() -> None:
    find = posting._Rows.piece
    assert find(_rows("abc", "ABC"), 1, "abc") == "abc"
    assert find(_rows("abc"), 1, " ABC ") == "abc"
    assert find(_rows("abc"), 1, "abd") is None
    with pytest.raises(posting.SerialUnavailable):
        find(_rows("abc", "ABC"), 1, "Abc")
