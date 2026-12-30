"""On a move "taken along" says the device goes on at the new address: nothing
is passed on about it (D-810). Written new, not run."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_work_orders.customer_devices import _Visits


@pytest.mark.parametrize(
    ("moving", "said", "passed_on"),
    [
        (True, "taken_along", False),
        (True, "left", True),
        (True, "lost", True),
        (True, "kept", True),
        (False, "taken_along", True),  # a collection
    ],
)
def test_the_old_device_of_a_move(moving: bool, said: str, passed_on: bool) -> None:
    tenant, service = uuid4(), uuid4()
    visit = SimpleNamespace(
        tenant_id=tenant, service_id=service, old_device=said, moving=moving
    )
    db = SimpleNamespace(get=lambda model, key: visit)
    found = _Visits().old_one(db, tenant, uuid4())
    assert found == ((said, str(service)) if passed_on else None)
