"""A module with its screens keeps every link of the module without them.

A variant built as a new manifest carries only the links written into it: a link
left out is composed nowhere, and what it refuses or answers is silently gone.
"""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCREENS = sorted(
    ".".join(path.relative_to(source).with_suffix("").parts)
    for source in ROOT.glob("packages/*/src")
    for pattern in ("dotmac_*/screens.py", "dotmac_*/screens/manifest.py")
    for path in source.glob(pattern)
)


@pytest.mark.parametrize("name", SCREENS)
def test_screens_keep_the_links_of_their_module(name: str) -> None:
    screens = getattr(importlib.import_module(name), "module", None)
    if screens is None:  # pages only, no manifest of its own
        return
    package = name.split(".")[0]
    core = importlib.import_module(f"{package}.manifest").module
    assert {link.target for link in core.links} <= {
        link.target for link in screens.links
    }


def test_a_queues_team_is_guarded_in_the_inbox_with_screens() -> None:
    from dotmac_inbox_operations.screens.manifest import module

    assert ("inbox_operations", "workforce") in [link.joins for link in module.links]
