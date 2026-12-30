"""Every connector package's entry point is one the integrator can find."""

from __future__ import annotations

import tomllib
from pathlib import Path

from dotmac_integration.discovery import ENTRY_POINT_GROUP

PACKAGES = Path(__file__).resolve().parents[2] / "packages"


def test_every_connector_entry_point_names_a_module_in_the_right_group() -> None:
    wrong = []
    for package in sorted(PACKAGES.glob("dotmac-connector-*")):
        project = tomllib.loads((package / "pyproject.toml").read_text())
        groups = project["tool"]["poetry"].get("plugins", {})
        points = groups.get(ENTRY_POINT_GROUP, {})
        if not points:
            wrong.append(f"{package.name}: no entry point")
        for name, target in points.items():
            module, _, attribute = target.partition(":")
            path = package / "src" / Path(*module.split("."))
            found = path.with_suffix(".py")
            if not found.exists():
                found = path / "__init__.py"
            if not found.exists() or attribute not in found.read_text():
                wrong.append(f"{package.name}: {name} = {target}")

    assert not wrong, wrong
