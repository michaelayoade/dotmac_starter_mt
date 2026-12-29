"""An event's list of listeners is shared: a module adds itself and never
replaces the list, or whoever listened before stops being told."""

from __future__ import annotations

import re
from pathlib import Path

PACKAGES = Path(__file__).resolve().parents[2] / "packages"
_REPLACED = re.compile(r"^\s*(?:\w+\.)*ON_[A-Z_]+\[:\]\s*=", re.MULTILINE)


def test_no_module_replaces_the_list_of_an_events_listeners() -> None:
    found = [
        str(path.relative_to(PACKAGES))
        for path in PACKAGES.glob("*/src/**/*.py")
        if _REPLACED.search(path.read_text(encoding="utf-8"))
    ]
    assert found == []
