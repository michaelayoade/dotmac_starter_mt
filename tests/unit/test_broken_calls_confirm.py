"""A command of an action that shows its answer first confirms it (D-2332)."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.broken_calls import unconfirmed

_SOURCE = """
def _row(db, record_id):
    return db.get(record_id)


def save(ctx, record_id, values):
    _row(ctx.db, record_id)
    {confirm}


ACTION = action("save", "Save", "right", save, works_out=shown)
"""


@pytest.mark.parametrize(
    ("confirm", "found"),
    [
        ("pass", 1),
        ("confirm_worked()", 0),
        # handed to what can't be followed: not judged
        ("PORT[0](ctx, record_id)", 0),
    ],
)
def test_a_command_that_never_confirms_is_named(
    tmp_path: Path, confirm: str, found: int
) -> None:
    folder = tmp_path / "packages/dotmac-x/src/dotmac_x"
    folder.mkdir(parents=True)
    (folder / "screens.py").write_text(_SOURCE.format(confirm=confirm), "utf-8")
    said = unconfirmed(tmp_path)
    assert len(said) == found
    assert not said or "screens.py save:" in said[0]
