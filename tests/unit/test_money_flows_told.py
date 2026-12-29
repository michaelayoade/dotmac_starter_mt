"""The one place where another module's command lets money flows write: a hold
billing let go. Not run: testing is off."""

from __future__ import annotations

from pathlib import Path

from dotmac_money_flows.manifest import module

PACKAGES = Path(__file__).resolve().parents[2] / "packages"


def test_told_is_used_by_the_let_go_only_and_with_its_own_module() -> None:
    used = [
        (path.name, line.strip())
        for path in PACKAGES.glob("*/src/**/*.py")
        if path.name != "command_guard.py"
        for line in path.read_text().splitlines()
        if "command_guard.told(" in line
    ]
    assert used == [
        (
            "funded_charge.py",
            'with command_guard.told(db, "money_flows", "hold_let_go"):',
        )
    ]


def test_only_the_two_tables_the_let_go_writes_name_it() -> None:
    named = {t.table for t in module.money_tables if "hold_let_go" in t.writers}
    assert named == {"funded_charge_instances", "waiting_charges"}
