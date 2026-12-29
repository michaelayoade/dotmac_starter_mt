"""``scripts/step_text.py`` finds a step's text the database would not get as
written, and leaves the escaped one alone (D-2085, D-2090)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "step_text.py"

_STEP = """from alembic import op

revision = "{revision}"
down_revision = {down}


def upgrade() -> None:
    {body}


def downgrade() -> None:
    pass
"""

_PLAIN = """op.execute("SELECT 'document:' || id || ':issue' FROM documents")"""
_ESCAPED = """op.execute("SELECT 'document:' || id || '\\\\:issue' FROM documents")"""
_CLASS = """op.execute("SELECT 1 WHERE 'a' ~ '[^[:space:]]' AND 'b' LIKE 'b%'")"""
_EATEN = """op.get_bind().exec_driver_sql("SELECT format('%%I', 'a')")"""


def _checked(root: Path, *bodies: str) -> subprocess.CompletedProcess[str]:
    steps = root / "packages/dotmac-case/src/dotmac_step_case/migrations/versions"
    steps.mkdir(parents=True)
    for number, body in enumerate(bodies):
        down = f'"s{number - 1}"' if number else "None"
        (steps / f"s{number}.py").write_text(
            _STEP.format(revision=f"s{number}", down=down, body=body), "utf-8"
        )
    return subprocess.run(  # noqa: S603
        [sys.executable, "-I", str(SCRIPT), str(root)],
        capture_output=True,
        text=True,
        check=False,
    )


def test_a_parameter_nobody_gives_is_found_at_its_line(tmp_path: Path) -> None:
    done = _checked(tmp_path, _PLAIN)
    assert done.returncode == 1, done.stdout + done.stderr
    assert "versions/s0.py:8: parameter :issue" in done.stdout


def test_the_escaped_text_and_a_character_class_are_not(tmp_path: Path) -> None:
    done = _checked(tmp_path, _ESCAPED, _CLASS)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "FOUND" not in done.stdout


def test_a_percent_the_driver_eats_is_found(tmp_path: Path) -> None:
    done = _checked(tmp_path, _EATEN)
    assert done.returncode == 1, done.stdout + done.stderr
    assert "the database gets another text" in done.stdout


_STOPS = """raise RuntimeError("needs a row")"""
_NEEDS = """if op.get_bind().exec_driver_sql("SELECT kind").scalar() != "made":
        raise RuntimeError("needs a row")"""


def test_a_step_that_never_runs_through_is_found(tmp_path: Path) -> None:
    done = _checked(tmp_path, _STOPS)
    assert done.returncode == 1, done.stdout + done.stderr
    assert "ran through in no run" in done.stdout


def test_a_step_that_says_what_it_needs_runs_through(tmp_path: Path) -> None:
    done = _checked(tmp_path, _NEEDS + '\n\nOFFLINE_ANSWERS = {"kind": ["made"]}')
    assert done.returncode == 0, done.stdout + done.stderr


def test_an_answer_nobody_asks_for_is_found(tmp_path: Path) -> None:
    done = _checked(tmp_path, 'pass\n\nOFFLINE_ANSWERS = {"kind": ["made"]}')
    assert done.returncode == 1, done.stdout + done.stderr
    assert "nobody asks" in done.stdout
