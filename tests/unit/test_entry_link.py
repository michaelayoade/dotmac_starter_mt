"""A history line leads to a record or a named route, never to a typed address."""

from __future__ import annotations

import pytest
from dotmac_kernel.records import EntryLink, RecordSpecError


def test_a_link_names_a_record_or_a_route_with_its_right() -> None:
    assert EntryLink(kind="ticket", id="1").kind == "ticket"
    assert EntryLink(route="files:staff:download", read="x.read").route
    for bad in (
        {},
        {"kind": "ticket"},
        {"route": "files:staff:download"},
        {"route": "/files/of/x", "read": "x.read"},
        {"kind": "ticket", "id": "1", "route": "a:b:c", "read": "x.read"},
    ):
        with pytest.raises(RecordSpecError):
            EntryLink(**bad)
