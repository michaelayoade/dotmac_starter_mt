"""One connector has one named extra import; the rule still catches all others.

The real contract's ignore list and name are read from ``pyproject.toml`` and
applied to a planted tree, so a widened exemption fails here.
"""

from __future__ import annotations

import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
NAME = "Connector plugins depend only on the integration SPI"
EDGE = "dotmac_connector_olt_cli.** -> dotmac_device_cli"


def _contract() -> dict[str, object]:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    (found,) = (
        c for c in project["tool"]["importlinter"]["contracts"] if c["name"] == NAME
    )
    return found


def test_the_exemption_is_exactly_one_named_edge() -> None:
    contract = _contract()
    assert contract["ignore_imports"] == [EDGE]
    assert "dotmac_device_cli" in contract["forbidden_modules"]


@pytest.mark.parametrize(
    ("plant", "kept"),
    [
        ({}, True),
        ({"dotmac_connector_smtp": "import dotmac_device_cli\n"}, False),
        ({"dotmac_connector_olt_cli": "import dotmac_device_cli.core.ops\n"}, False),
    ],
)
def test_the_contract_still_catches_a_planted_import(
    tmp_path: Path, plant: dict[str, str], kept: bool
) -> None:
    sources = ["dotmac_connector_olt_cli", "dotmac_connector_smtp"]
    for package in [*sources, "dotmac_device_cli/core"]:
        (tmp_path / package).mkdir(parents=True)
        (tmp_path / package / "__init__.py").write_text("")
    (tmp_path / "dotmac_device_cli/core/ops.py").write_text("")
    # The named edge itself, present in every case.
    (tmp_path / "dotmac_connector_olt_cli/plugin.py").write_text(
        "import dotmac_device_cli\n"
    )
    for package, body in plant.items():
        (tmp_path / package / "planted.py").write_text(body)
    roots = ", ".join(f'"{n}"' for n in [*sources, "dotmac_device_cli"])
    indirect = str(_contract()["allow_indirect_imports"]).lower()
    (tmp_path / "lint.toml").write_text(
        f"[tool.importlinter]\nroot_packages = [{roots}]\n"
        "[[tool.importlinter.contracts]]\n"
        f'name = "{NAME}"\ntype = "forbidden"\n'
        f"allow_indirect_imports = {indirect}\n"
        f"source_modules = {sources!r}\n"
        'forbidden_modules = ["dotmac_device_cli"]\n'
        f"ignore_imports = {_contract()['ignore_imports']!r}\n"
    )
    run = subprocess.run(  # noqa: S603 - this interpreter, fixed arguments
        [
            sys.executable,
            "-c",
            "from importlinter.cli import lint_imports_command as c; c()",
            "--config",
            "lint.toml",
            "--no-cache",
        ],
        cwd=tmp_path,
        env={"PYTHONPATH": str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert (run.returncode == 0) is kept, run.stdout + run.stderr
    assert ("BROKEN" in run.stdout) is not kept
