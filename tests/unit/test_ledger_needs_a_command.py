"""The ledger writes only while a command runs, whatever ledger is bound."""

from pathlib import Path

import pytest
from dotmac_kernel import booking
from dotmac_kernel.audit_record import StatusByAction


class _Ledger:
    def book(self) -> str:
        return "booked"

    def booked(self) -> None:
        return None


@pytest.fixture
def bound(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(booking, "_ledger", _Ledger())


def test_outside_a_command_it_only_reads(bound: None) -> None:
    assert booking.bound_ledger().booked() is None
    with pytest.raises(StatusByAction):
        booking.bound_ledger().book()


def test_inside_a_command_it_writes(bound: None) -> None:
    with booking.command_running():
        assert booking.bound_ledger().book() == "booked"


def test_only_the_command_road_says_that_a_command_runs() -> None:
    """``command_running`` lifts the ledger's guard: the kernel's commands only."""
    root = Path(__file__).resolve().parents[2]
    found = {
        str(path.relative_to(root))
        for base in ("packages", "app")
        for path in (root / base).rglob("*.py")
        if "command_running" in path.read_text(encoding="utf-8")
    }
    assert found == {
        "packages/dotmac-kernel/src/dotmac_kernel/booking.py",
        "packages/dotmac-kernel/src/dotmac_kernel/commands.py",
    }
