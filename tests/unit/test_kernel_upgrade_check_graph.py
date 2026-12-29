"""Which revisions count as applied."""

from __future__ import annotations

from pathlib import Path

import pytest
from dotmac_kernel.migrations.upgrade_check import (
    Question,
    applied_revisions,
    autocommit_revisions,
    coverage_gaps,
    refusal_marks,
)

from alembic.script import ScriptDirectory
from alembic.script.revision import ResolutionError


def _graph(path: Path) -> ScriptDirectory:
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


def test_the_recorded_rows_reach_what_is_applied(tmp_path: Path) -> None:
    scripts = _graph(tmp_path)
    assert applied_revisions(scripts, ["m"]) == {"a", "b", "m"}
    assert applied_revisions(scripts, ["a"]) == {"a"}
    assert applied_revisions(scripts, []) == frozenset()
    with pytest.raises(ResolutionError):
        applied_revisions(scripts, ["unknown"])


_REVISION = """
revision = {revision!r}
down_revision = {down!r}


def upgrade():
    {body}


def downgrade():
    raise RuntimeError("forward only")
"""


def _write(path: Path, body: str, revision: str = "a", down: str | None = None) -> Path:
    file = path / f"{revision}.py"
    file.write_text(_REVISION.format(revision=revision, down=down, body=body))
    return file


@pytest.mark.parametrize(
    "body",
    [
        "raise RuntimeError('no')",
        "op.create_unique_constraint('u', 't', ['a'])",
        "op.create_index('u', 't', ['a'], unique=True)",
        "op.alter_column('t', 'a', nullable=False)",
        "op.alter_column('t', 'a', type_=sa.Text())",
        "op.execute('ALTER TABLE t ADD CONSTRAINT c CHECK (a > 0)')",
        "op.execute('ALTER TABLE t ALTER COLUMN a SET NOT NULL')",
    ],
)
def test_what_could_refuse_is_marked(tmp_path: Path, body: str) -> None:
    assert refusal_marks(_write(tmp_path, body))


@pytest.mark.parametrize(
    "body",
    [
        "op.create_table('t', sa.UniqueConstraint('a'))",
        "op.create_index('i', 't', ['a'])",
        "op.alter_column('t', 'a', nullable=True)",
        "'raise nothing: ADD CONSTRAINT in a docstring'",
    ],
)
def test_what_cannot_refuse_and_the_way_down_are_not(tmp_path: Path, body: str) -> None:
    assert not refusal_marks(_write(tmp_path, body))


def test_every_new_revision_that_could_refuse_is_asked_or_explained(
    tmp_path: Path,
) -> None:
    versions = tmp_path / "versions"
    versions.mkdir()
    _write(versions, "raise RuntimeError('old')", "a")
    _write(versions, "raise RuntimeError('new')", "b", "a")
    _write(versions, "pass", "c", "b")
    scripts = ScriptDirectory(str(tmp_path), version_locations=[str(versions)])
    asked = [Question("Q", "b", "?", "SELECT 1")]

    assert coverage_gaps(scripts, ["a"], asked, {}) == []
    assert coverage_gaps(scripts, ["a"], [], {"b": "its table is new"}) == []
    assert (
        "neither asked about nor explained" in coverage_gaps(scripts, ["a"], [], {})[0]
    )
    assert coverage_gaps(scripts, ["b"], asked, {}) == ["b: asked about but not new"]
    assert coverage_gaps(scripts, ["a"], asked, {"c": " "}) == [
        "c: explained but not new with a refusal mark",
        "c: explained with no reason",
    ]
    assert coverage_gaps(scripts, ["a"], asked, {"b": "why"}) == [
        "b: both asked about and explained away"
    ]


@pytest.mark.parametrize(
    "body",
    [
        "with op.get_context().autocommit_block():\n        pass",
        "op.execute('CREATE INDEX CONCURRENTLY i ON t (a)')",
        "op.create_index('i', 't', ['a'], postgresql_concurrently=True)",
    ],
)
def test_a_new_revision_that_needs_autocommit_is_named(
    tmp_path: Path, body: str
) -> None:
    versions = tmp_path / "versions"
    versions.mkdir()
    _write(versions, body, "a")
    _write(versions, "op.create_index('i', 't', ['a'])", "b", "a")
    _write(versions, body, "c", "b")
    scripts = ScriptDirectory(str(tmp_path), version_locations=[str(versions)])

    old = applied_revisions(scripts, ["a"])
    assert autocommit_revisions(scripts, old) == ["c"]
    everything = applied_revisions(scripts, ["c"])
    assert autocommit_revisions(scripts, everything) == []
