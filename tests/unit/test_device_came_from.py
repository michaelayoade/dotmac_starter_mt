"""A serial number still in the store is not given to a customer."""

from __future__ import annotations

from uuid import uuid4

import pytest
from dotmac_pon_access import service


class _Check:
    def ask(self, db, *, tenant_id, serial_number) -> str:
        return "issue it from stock first" if serial_number == "MADEUP1" else ""


@pytest.fixture
def checked(monkeypatch) -> None:
    monkeypatch.setattr(service, "active_contributions", lambda point: (_Check(),))


def test_a_device_in_the_store_is_refused(checked) -> None:
    assert service._refused_hand_out(None, uuid4(), "MADEUP1") == (
        "issue it from stock first"
    )
    assert service._refused_hand_out(None, uuid4(), "MADEUP2") == ""
