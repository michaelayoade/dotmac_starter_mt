"""A road table is told by the doors it names, and by no other."""

from __future__ import annotations

from contextlib import nullcontext
from typing import Any

import pytest
from dotmac_kernel import command_guard

_DOOR = ("mod_x", "held_sums")


class _Db:
    """Enough of a session: no database, so no trigger to open."""

    def flush(self) -> None: ...

    def begin_nested(self) -> Any:
        return nullcontext()

    def get_bind(self) -> Any:
        return type("Bind", (), {"dialect": type("D", (), {"name": "sqlite"})})()


@pytest.fixture
def door(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(command_guard._money, _DOOR, "road")
    monkeypatch.setitem(command_guard._writers, _DOOR, ("x", frozenset({"y:held"})))


def _opened(writer: str, module: str = "y") -> bool:
    outer = command_guard._running.set(command_guard._Run(frozenset(), module))
    try:
        with command_guard.told(_Db(), "x", writer):  # type: ignore[arg-type]
            return command_guard.command_declares(*_DOOR)
    finally:
        command_guard._running.reset(outer)


def test_a_named_door_opens_the_road_table(door: None) -> None:
    assert _opened("held")


def test_another_door_does_not(door: None) -> None:
    assert not _opened("let_go")


def test_another_modules_command_is_refused(door: None) -> None:
    with pytest.raises(command_guard.UnguardedWriteError):
        _opened("held", module="z")


def test_outside_a_command_nothing_opens(door: None) -> None:
    with command_guard.told(_Db(), "x", "held"):  # type: ignore[arg-type]
        assert not command_guard.command_declares(*_DOOR)
