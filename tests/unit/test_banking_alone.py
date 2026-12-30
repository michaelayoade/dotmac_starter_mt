"""Banking runs with neither the integrator nor reporting."""

import ast
from pathlib import Path

import dotmac_banking
import pytest
from dotmac_banking import bankfile, outside
from dotmac_banking.manifest import module
from dotmac_kernel.exceptions import ConflictError

SOURCE = Path(dotmac_banking.__file__).parent


def _importers(package: str) -> set[str]:
    return {
        path.name
        for path in SOURCE.rglob("*.py")
        for node in ast.walk(ast.parse(path.read_text()))
        if isinstance(node, ast.ImportFrom)
        and (node.module or "").split(".")[0] == package
    }


def test_banking_requires_neither_and_imports_them_in_one_file_each():
    assert module.dependencies == ()
    assert _importers("dotmac_integration") == {"statement_feed.py"}
    assert _importers("dotmac_reporting") == {"reports_link.py"}


def test_with_nobody_to_ask_a_name_is_not_checked_and_no_file_is_made(monkeypatch):
    monkeypatch.setattr(outside, "partner", lambda point: None)
    check = outside.check_of(
        None, tenant_id=None, subject=("a", "b", "c"), number="0", bank_code="0"
    )
    assert check is None
    assert bankfile.name_refusal(check, needed=True)
    assert outside.connection_options(None) == []
    with pytest.raises(ConflictError):
        outside.maker()
