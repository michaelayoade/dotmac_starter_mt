"""One session limit per device, with a made-up lock store."""

from __future__ import annotations

from uuid import UUID

import pytest
from dotmac_integration import device_sessions

_DEVICE = UUID(int=1)


class _Locks:
    held: set[int] = set()

    def __init__(self) -> None:
        self.mine: set[int] = set()

    def try_lock(self, key: int) -> bool:
        if key in self.held:
            return False
        self.held.add(key)
        self.mine.add(key)
        return True

    def close(self) -> None:
        self.held.difference_update(self.mine)


class _Router:
    device_sessions = {"change": 1}


@pytest.fixture(autouse=True)
def locks(monkeypatch: pytest.MonkeyPatch) -> None:
    _Locks.held = set()
    monkeypatch.setattr(device_sessions, "lock_store", _Locks)


def test_a_second_change_waits_until_the_first_is_done() -> None:
    with device_sessions.session_slot(_Router(), _DEVICE, "change"):
        with pytest.raises(device_sessions.DeviceBusy):
            with device_sessions.session_slot(_Router(), _DEVICE, "change"):
                pass

    with device_sessions.session_slot(_Router(), _DEVICE, "change"):
        pass


def test_a_connector_without_a_limit_takes_no_lock() -> None:
    with device_sessions.session_slot(object(), _DEVICE, "change"):
        assert not _Locks.held
