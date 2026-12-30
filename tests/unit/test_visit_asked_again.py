"""A customer asked to choose a time a second time is told a second time."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_work_orders import notices


def test_each_time_it_is_asked_is_a_message_of_its_own(monkeypatch) -> None:
    keys: list[str] = []
    monkeypatch.setattr(notices, "object_session", lambda row: object())
    monkeypatch.setattr(
        notices,
        "raise_notice",
        stand_in(notices.raise_notice, lambda *a, **k: keys.append(k["key"])),
    )
    row = SimpleNamespace(
        id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        customer_id=uuid.uuid4(),
        public_id="V-1",
    )
    notices._ask_time(row)
    notices._ask_time(row)
    assert len(set(keys)) == 2
