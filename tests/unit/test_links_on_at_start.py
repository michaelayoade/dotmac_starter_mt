"""The links whose switch starts on: each takes over something that worked
before. A new one is a change somebody reviews."""

from __future__ import annotations

import ast
from pathlib import Path

PACKAGES = Path(__file__).resolve().parents[2] / "packages"
ON_AT_THE_START = {
    "dotmac-party/src/dotmac_party/capabilities.py": (
        "party asked identity checks where a connection offered one"
    ),
    "dotmac-money-flows/src/dotmac_money_flows/service_stops_link.py": (
        "money_flows told Service Access Policy of unpaid prepaid charges"
    ),
}


def test_only_the_reviewed_links_start_on() -> None:
    said = {}
    for path in PACKAGES.glob("*/src/**/*.py"):
        text = path.read_text()
        if "replaces=" not in text:
            continue
        for node in ast.walk(ast.parse(text)):
            if not isinstance(node, ast.Call):
                continue
            if getattr(node.func, "id", "") != "ModuleManifest":
                continue
            for keyword in node.keywords:
                if keyword.arg == "replaces":
                    said[str(path.relative_to(PACKAGES))] = ast.literal_eval(
                        keyword.value
                    )
    assert said == ON_AT_THE_START
