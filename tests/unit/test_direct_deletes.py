"""The list of deletes that go around `crud.delete` names every one."""

from __future__ import annotations

from pathlib import Path

from scripts.direct_deletes import found, listed


def test_every_direct_delete_has_a_verdict() -> None:
    said = listed()
    assert sorted(found() - set(said)) == []
    assert set(said.values()) <= {"may", "close"}


def test_a_new_delete_is_seen(tmp_path: Path) -> None:
    source = tmp_path / "app" / "thing.py"
    source.parent.mkdir()
    source.write_text(
        "def gone(db, row):\n    db.delete(row)\n    db.execute(sa.delete(Model))\n"
        "    router.delete('/x')\n"
    )
    assert found(tmp_path) == {
        "app/thing.py::gone::row",
        "app/thing.py::gone::Model",
    }
