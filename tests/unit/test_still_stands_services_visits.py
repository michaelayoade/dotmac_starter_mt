"""What services and visits say still stands before a customer is closed."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_services import standing as services_standing
from dotmac_services.settings import CLOSE_DEVICES_OUT, CLOSE_RUNNING_SERVICES
from dotmac_work_orders import standing as visits_standing
from dotmac_work_orders.settings import CLOSE_OPEN_VISITS


def test_the_levels_start_as_the_contract_asks() -> None:
    assert CLOSE_RUNNING_SERVICES.default == "block"
    assert CLOSE_DEVICES_OUT.default == CLOSE_OPEN_VISITS.default == "warn"


def test_a_kept_or_fetched_device_is_not_out(monkeypatch) -> None:
    held = SimpleNamespace(
        id=uuid4(), label="Home", device_ref=None, end_device_ref="TEST-1"
    )
    db = SimpleNamespace(scalars=lambda statement: [held])
    said = {"keep": "brings", "fetched": False}
    monkeypatch.setattr(
        services_standing, "device_return", lambda db, row: said["keep"]
    )
    monkeypatch.setattr(
        services_standing.ports, "device_fetched", lambda db, row: said["fetched"]
    )
    ask = services_standing.DEVICES_OUT.open_in
    assert ask(db, uuid4(), uuid4()) == [("Home: TEST-1", "service", str(held.id))]
    said["fetched"] = True
    assert ask(db, uuid4(), uuid4()) == []
    said.update(keep="keep", fetched=False)
    assert ask(db, uuid4(), uuid4()) == []


def test_visits_stop_the_close_where_nobody_says_whose_they_are() -> None:
    visits_standing.bind_visits_of(None)
    with pytest.raises(RuntimeError):
        visits_standing.OPEN_VISITS.open_in(None, uuid4(), uuid4())
