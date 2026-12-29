"""A reminder day is taken out only by the reminder code, which made it: any
other delete could let a customer be told twice, or withdraw a warning."""

from __future__ import annotations

import re
from pathlib import Path

PACKAGES = Path(__file__).resolve().parents[2] / "packages"


def test_only_the_reminder_code_names_the_table() -> None:
    table = re.compile(r"\bReminderDay\b|mod_coll\.reminder_days")
    named = {
        path.relative_to(PACKAGES).as_posix()
        for path in PACKAGES.glob("*/src/**/*.py")
        if table.search(path.read_text())
    }
    home = "dotmac-collections/src/dotmac_collections/"
    assert named == {f"{home}chasing.py", f"{home}chasing_models.py"}
    assert (PACKAGES / home / "chasing.py").read_text().count("db.delete(") == 1
