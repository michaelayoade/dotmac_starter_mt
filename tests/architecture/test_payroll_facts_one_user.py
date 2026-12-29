"""What People hands to payroll asks no right, so who uses each is named."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
_DAYS = "dotmac-payroll/src/dotmac_payroll/payroll_days.py"
_MAIL = "dotmac-payroll/src/dotmac_payroll/payslip_mail.py"
_PAPERS = "dotmac-payroll/src/dotmac_payroll/payroll_final_papers.py"
#: The files behind the objects, and the package each belongs to.
_FILES = {
    "payroll_fact_calls": "dotmac-people",
    "payslip_address_calls": "dotmac-people",
    "staff_access_calls": "dotmac-staff-workspace",
}


def uses(path: Path, *names: str) -> bool:
    """Imports from, imports by name or does ``import`` of one of them, or reads
    it off another name."""
    wanted = set(names)
    for node in ast.walk(ast.parse(path.read_text("utf-8"))):
        if isinstance(node, ast.ImportFrom):
            if wanted & {a.name for a in node.names}:
                return True
            if (node.module or "").split(".")[-1] in wanted:
                return True
        elif isinstance(node, ast.Import):
            if any(wanted & set(a.name.split(".")) for a in node.names):
                return True
        elif isinstance(node, ast.Attribute) and node.attr in wanted:
            return True
    return False


def users(owner: str, *names: str) -> set[str]:
    """Files outside the owning package that use one of them."""
    return {
        str(path.relative_to(ROOT / "packages"))
        for path in ROOT.glob("packages/*/src/**/*.py")
        if path.relative_to(ROOT / "packages").parts[0] != owner and uses(path, *names)
    }


@pytest.mark.parametrize(
    ("names", "user", "owner"),
    [
        (("payroll_facts", "payroll_fact_calls"), _DAYS, "dotmac-people"),
        (("private_address_of",), _DAYS, "dotmac-people"),
        (("final_papers_address_of",), _PAPERS, "dotmac-people"),
        (("payslip_address", "payslip_address_calls"), _MAIL, "dotmac-people"),
        (("addresses_by_employer",), _MAIL, "dotmac-party"),
        (("held_by_another_since",), _MAIL, "dotmac-party"),
    ],
)
def test_only_one_other_file_uses_it(
    names: tuple[str, ...], user: str, owner: str
) -> None:
    assert users(owner, *names) == {user}


@pytest.mark.parametrize(("name", "owner"), sorted(_FILES.items()))
def test_nobody_outside_names_the_file(name: str, owner: str) -> None:
    assert users(owner, name) == set()
