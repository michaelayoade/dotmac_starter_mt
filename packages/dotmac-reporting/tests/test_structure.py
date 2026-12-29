"""Neutrality and the one way in."""

from __future__ import annotations

import ast
import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "dotmac_reporting"
ALL = sorted(p for p in SRC.rglob("*.py"))


def test_no_regulator_country_or_product_words():
    insensitive = re.compile(
        r"\b(ncc|nigeria\w*|lagos|abuja|nerc|ofcom|fcc)\b|dotmac_sub|ng-", re.I
    )
    product = re.compile(r"\bSub\b(?!-)")  # the product, not the "sub-category"
    for path in ALL:
        text = path.read_text()
        assert not insensitive.search(text), (
            path.name,
            insensitive.search(text).group(0),
        )
        assert not product.search(text), (path.name, product.search(text).group(0))
    for name in ("README.md", "CHANGELOG.md"):
        text = (SRC.parents[1] / name).read_text()
        assert not insensitive.search(text) and not product.search(text), name


def test_reads_records_only_through_the_port():
    """No other module's code or tables: only the kernel and this package are imported,
    and the only schema named is this module's own."""
    for path in ALL:
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            names = (
                [a.name for a in node.names]
                if isinstance(node, ast.Import)
                else ([node.module or ""] if isinstance(node, ast.ImportFrom) else [])
            )
            for name in names:
                root = name.split(".")[0]
                assert (
                    root
                    in {
                        "dotmac_kernel",
                        "dotmac_reporting",
                        # One named module below: exports are kept through files.
                        "dotmac_files",
                        # and large exports are queued as tasks.
                        "dotmac_durable_timers",
                        "pydantic",
                        # The screens.
                        "fastapi",
                        "sqlalchemy",
                        "alembic",
                        "__future__",
                    }
                    or root in _STD
                ), (path.name, name)
        schemas = set(re.findall(r"mod_[a-z]+", path.read_text()))
        assert schemas <= {"mod_reporting"}, (path.name, schemas)


_STD = {
    "hashlib",
    "json",
    "re",
    "csv",
    "io",
    "calendar",
    "collections",
    "decimal",
    "string",
    "dataclasses",
    "datetime",
    "enum",
    "typing",
    "uuid",
    "zoneinfo",
    "pathlib",
    "sys",
    "xml",
    "zipfile",
    "urllib",
}


def _imports(path: Path) -> set[str]:
    out: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            out |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            out.add(node.module or "")
    return out
