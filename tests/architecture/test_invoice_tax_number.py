"""``tax_number_for_invoice`` asks no right: it is for the module that names a
customer on an invoice, so that one user is named."""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_NAME = "tax_number_for_invoice"


def _uses(path: Path) -> bool:
    for node in ast.walk(ast.parse(path.read_text("utf-8"))):
        if isinstance(node, ast.ImportFrom):
            if _NAME in {a.name for a in node.names}:
                return True
        elif isinstance(node, ast.Attribute) and node.attr == _NAME:
            return True
    return False


def test_only_customers_invoice_details_uses_the_invoice_tax_number() -> None:
    found = {
        str(path.relative_to(ROOT / "packages"))
        for path in ROOT.glob("packages/*/src/**/*.py")
        if _uses(path)
    }
    assert found == {
        "dotmac-customers/src/dotmac_customers/invoice_details.py",
        "dotmac-party/src/dotmac_party/__init__.py",
    }
