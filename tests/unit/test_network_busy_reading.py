"""A busy device is its own answer: no reading is kept and nothing is called
unreached."""

from __future__ import annotations

from dotmac_integration.spi import QueryStatus
from dotmac_network_control import readings


def test_busy_is_not_unreached() -> None:
    assert QueryStatus.BUSY.value not in readings.NOT_REACHED
    assert readings._unreached(LookupError(QueryStatus.BUSY.value)) is None
