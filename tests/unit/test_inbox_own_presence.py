"""D-1870: who may not see everyone's availability sees their own."""

from __future__ import annotations

from uuid import uuid4

from dotmac_inbox_operations.screens.manifest import AVAILABILITY
from dotmac_kernel.datasets import Viewer


def test_their_own_availability_is_picked_by_the_person() -> None:
    reader = AVAILABILITY.kind.declared.spec.reader._data.reader
    person = uuid4()
    said = reader.own(Viewer(person, lambda _right: False, "staff"))
    assert said.right.value == str(person)
