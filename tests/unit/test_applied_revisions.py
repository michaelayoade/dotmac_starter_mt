"""Applied means reached from the recorded rows, and nothing else."""

from __future__ import annotations

from pathlib import Path

from alembic.script import ScriptDirectory
from tests.applied_revisions import recorded_and_applied


class _Recorded:
    def __init__(self, *rows: str) -> None:
        self.rows = rows

    def scalars(self, _statement):
        return iter(self.rows)


def _graph(path: Path) -> ScriptDirectory:
    """``a`` then ``b``; another branch ``m`` that depends on ``b``."""
    versions = path / "versions"
    versions.mkdir()
    for revision, down, depends in (
        ("a", None, None),
        ("b", "a", None),
        ("m", None, "b"),
    ):
        (versions / f"{revision}.py").write_text(
            f"revision={revision!r}\ndown_revision={down!r}\n"
            f"depends_on={depends!r}\n"
        )
    return ScriptDirectory(str(path), version_locations=[str(versions)])


def test_a_head_another_revision_depends_on_is_applied(tmp_path: Path) -> None:
    recorded, applied = recorded_and_applied(_Recorded("m"), _graph(tmp_path))
    assert recorded == {"m"}
    assert applied == {"a", "b", "m"}


def test_a_database_that_stops_before_the_head_does_not_reach_it(
    tmp_path: Path,
) -> None:
    _, applied = recorded_and_applied(_Recorded("a"), _graph(tmp_path))
    assert "b" not in applied
