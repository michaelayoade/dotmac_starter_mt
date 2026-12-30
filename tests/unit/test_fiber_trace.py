"""A trace runs through splices and a splitter, and stops where the record does."""

from __future__ import annotations

from decimal import Decimal

from dotmac_fiber_plant.trace import End, Join, walk

ENDS = (
    End("home", "drop", "house", "Example customer", None),
    End("out", "leg", "splitter", "leg 3", "port-out"),
    End("in", "feeder", "splitter", "input", "port-in"),
    End("exchange", "trunk", "office", "Exchange frame 1", None),
)
JOINS = (
    Join("drop", "leg", "closure", Decimal("0.1")),
    Join("feeder", "trunk", "cabinet", Decimal("0.2")),
)
PORTS = {"port-out": ("splitter", "output"), "port-in": ("splitter", "input")}
NAMES = {name: name for name in ("drop", "leg", "feeder", "trunk")}


def test_from_the_customer_to_the_exchange():
    found = walk("home", ENDS, JOINS, PORTS, NAMES, {})
    assert found.complete and found.loss == Decimal("0.3")
    assert found.lines[0].startswith("Example customer")
    assert found.lines[-1].startswith("Exchange frame 1")


def test_it_stops_where_the_record_does():
    found = walk("home", ENDS, JOINS[:1], {}, NAMES, {})
    assert found.complete and found.lines[-1].startswith("leg 3")
    assert not walk("home", ENDS[:1], JOINS, PORTS, NAMES, {}).complete
