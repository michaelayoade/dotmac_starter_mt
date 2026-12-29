"""H1: one failing money question holds back only the one it was about."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_network_control import sending


def test_the_others_are_still_decided(monkeypatch: pytest.MonkeyPatch) -> None:
    def asked(db, tenant_id, connection):
        if connection == "down":
            raise sending.ChargingUnknown(sending.UNASKED)
        return True

    monkeypatch.setattr(sending, "unpaid_allowed", asked)
    monkeypatch.setattr(sending, "_entries", lambda point: [])
    held = [
        (
            SimpleNamespace(wanted="{}", difference=None, held_at=1),
            SimpleNamespace(connection=name, device_ref=f"login:{uuid4()}"),
        )
        for name in ("down", "up")
    ]
    db = SimpleNamespace(
        execute=lambda query: SimpleNamespace(all=lambda: held),
        flush=lambda: None,
    )
    assert sending.work_out_again(db, uuid4()) == 1  # type: ignore[arg-type]
    assert [section.held_at for section, _access in held] == [1, None]
