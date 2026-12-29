"""A person or company is built in one place each, so a rule put there reaches
every one of them (D-1419). By reading the source."""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_only_the_two_doors_build_a_party() -> None:
    found = set()
    for path in [*ROOT.glob("packages/*/src/**/*.py"), *ROOT.glob("app/**/*.py")]:
        if {"migrations", "testing", "tests"} & set(path.parts):
            continue
        for outer in ast.parse(path.read_text("utf-8")).body:
            for node in ast.walk(outer):
                if (
                    isinstance(node, ast.Call)
                    and getattr(node.func, "id", getattr(node.func, "attr", ""))
                    == "Party"
                ):
                    name = getattr(outer, "name", "")
                    found.add((path.relative_to(ROOT).as_posix(), name))
    assert found == {
        (
            "packages/dotmac-kernel/src/dotmac_kernel/identity_storage.py",
            "create_person",
        ),
        ("packages/dotmac-party/src/dotmac_party/directory.py", "insert_company"),
    }
