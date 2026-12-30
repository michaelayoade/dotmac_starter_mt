"""One process, one assembly: another assembly's carrier never takes its place."""

from __future__ import annotations

import pytest
from dotmac_ai_operations import carrier


class First:
    pass


class Second:
    pass


def test_another_kind_of_carrier_is_refused() -> None:
    carrier.reset_carrier_for_tests()
    try:
        carrier.install_carrier(First())
        again = First()
        carrier.install_carrier(again)
        assert carrier.installed_carrier() is again
        with pytest.raises(RuntimeError):
            carrier.install_carrier(Second())
        assert carrier.installed_carrier() is again
    finally:
        carrier.reset_carrier_for_tests()
