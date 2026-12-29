"""``staff_access`` asks no right for close, suspend and invite, so who uses it
is named: the piece that asks People's own right first."""

from __future__ import annotations

from pathlib import Path

from tests.architecture.test_payroll_facts_one_user import uses

ROOT = Path(__file__).resolve().parents[2]


def test_only_the_leaver_piece_uses_staff_access() -> None:
    found = {
        str(path.relative_to(ROOT / "packages"))
        for path in ROOT.glob("packages/*/src/**/*.py")
        if uses(path, "staff_access", "staff_access_calls")
    }
    assert found == {
        "dotmac-people/src/dotmac_people/people_leaver.py",
        "dotmac-staff-workspace/src/dotmac_staff_workspace/__init__.py",
    }
