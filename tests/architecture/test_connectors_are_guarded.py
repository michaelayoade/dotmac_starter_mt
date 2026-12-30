"""Every connector package stands under the connector import rules (D-1542)."""

from __future__ import annotations

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_CONTRACTS = {
    "Connector plugins are independent of each other": "modules",
    "Modules and connectors must not import money flows": "source_modules",
    "Connector plugins depend only on the integration SPI": "source_modules",
}


def test_every_connector_package_is_in_the_four_lists() -> None:
    packages = {
        path.name.replace("-", "_")
        for path in (ROOT / "packages").glob("dotmac-connector-*")
        if (path / "src").is_dir()
    }
    config = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))
    linter = config["tool"]["importlinter"]
    assert packages <= set(linter["root_packages"])
    for name, key in _CONTRACTS.items():
        (contract,) = (c for c in linter["contracts"] if c["name"] == name)
        assert packages <= set(contract[key]), name
