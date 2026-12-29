"""A fibre point is counted, and a PON port's cable end is a real one."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_fiber_plant import service
from dotmac_kernel.lists import ActionRefused
from dotmac_pon_access import fibre_end


@pytest.mark.parametrize(("held", "refused"), [(1, False), (2, True)])
def test_a_full_point_takes_no_further_cable_end(held, refused) -> None:
    point = SimpleNamespace(id=uuid4(), capacity=2, kind="cabinet")
    db = SimpleNamespace(scalar=lambda query: held)
    if refused:
        with pytest.raises(service.FiberPlantConflict, match="no room"):
            service._room_at(db, uuid4(), point, None)
    else:
        service._room_at(db, uuid4(), point, None)


def test_a_splitter_end_names_one_of_its_ports() -> None:
    point = SimpleNamespace(id=uuid4(), capacity=None, kind="splitter")
    db = SimpleNamespace(scalar=lambda query: 0, scalars=lambda query: [uuid4()])
    with pytest.raises(service.FiberPlantError, match="ports"):
        service._room_at(db, uuid4(), point, "typed text")


def test_an_end_that_is_not_there_is_refused(monkeypatch) -> None:
    ends = SimpleNamespace(end_of=lambda db, tenant, end: None)
    monkeypatch.setattr(fibre_end, "_ends", lambda: ends)
    with pytest.raises(ActionRefused):
        fibre_end.set_fibre_end(None, uuid4(), uuid4(), uuid4())
