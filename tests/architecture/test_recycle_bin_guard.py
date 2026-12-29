"""Only the bin opens the row policy that hides deleted rows. The tenant setter
names the setting too, to close it."""

from __future__ import annotations

from pathlib import Path

import pytest
from dotmac_records.manifest import module as records_module

ROOT = Path(__file__).resolve().parents[2]
CONTRACT = "packages/dotmac-kernel/src/dotmac_kernel/recycle_bin.py"
BIN = "packages/dotmac-records/src/dotmac_records/bin.py"
RUNTIME = "packages/dotmac-kernel/src/dotmac_kernel/session_runtime.py"
#: word -> the only source files that may contain it
ALLOWED = {
    "app.show_deleted": {CONTRACT},
    "SHOW_DELETED": {CONTRACT, RUNTIME},
    "deleted_visible": {CONTRACT, BIN},
}


def _users(word: str, roots: list[Path]) -> set[str]:
    return {
        path.relative_to(ROOT).as_posix() if path.is_relative_to(ROOT) else path.name
        for root in roots
        for path in root.rglob("*.py")
        if word in path.read_text(encoding="utf-8")
    }


def _sources() -> list[Path]:
    return [ROOT / "app", ROOT / "alembic", *ROOT.glob("packages/*/src")]


@pytest.mark.parametrize("word", sorted(ALLOWED))
def test_only_the_bin_can_show_deleted_rows(word: str) -> None:
    assert _users(word, _sources()) == ALLOWED[word]


def test_the_guard_sees_an_intruder(tmp_path: Path) -> None:
    (tmp_path / "sneaky.py").write_text("set_config('app.show_deleted', 'on')")
    assert _users("app.show_deleted", [tmp_path]) == {"sneaky.py"}


def test_remove_now_is_marked_sensitive_where_the_kernel_can_say_so() -> None:
    spec = {item.code: item for item in records_module.permissions}[
        "records.bin.remove_now"
    ]
    if not hasattr(spec, "sensitive"):
        pytest.skip("PermissionSpec.sensitive is not on this branch yet")
    assert spec.sensitive
