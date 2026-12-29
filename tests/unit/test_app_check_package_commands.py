# ruff: noqa: S608 - SQL text is what these planted files hold; none is run
"""A command passes as its package's own only on facts read from the source."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools" / "app_check"))

from dotmac_app_check import cli, scripts  # noqa: E402

RULES = cli.load_rules()
PACKAGE = "packages/dotmac-thing"
MODULE = f"{PACKAGE}/src/dotmac_thing/tool.py"
COMMAND = "def main() -> int:\n    return 0\n\nif __name__ == '__main__':\n    main()\n"
PROJECT = '[tool.poetry.scripts]\ndotmac-thing = "dotmac_thing.tool:main"\n'
TEST = "from dotmac_thing import tool\n\ntool.main()\n"


def _classified(tmp_path: Path, **files: str | None) -> scripts.Script:
    tree = {
        f"{PACKAGE}/pyproject.toml": PROJECT,
        MODULE: COMMAND,
        "tests/unit/test_tool.py": TEST,
        **files,
    }
    for name, text in tree.items():
        if text is None:
            continue
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    (found,) = (s for s in scripts.classify(tmp_path, RULES) if s.path == MODULE)
    return found


def _passes(script: scripts.Script) -> bool:
    return scripts.problem(script, RULES, None) is None


def test_a_declared_tested_command_passes(tmp_path: Path) -> None:
    script = _classified(tmp_path)

    assert script.kind == "package-command"
    assert _passes(script)


def test_its_own_tables_may_be_written(tmp_path: Path) -> None:
    body = COMMAND + (
        'A = "DELETE FROM mod_thing.rows"\n'
        'B = "SELECT 1 FROM mod_other.rows FOR UPDATE"\n'
        'C = ("INSERT INTO mod_thing.rows VALUES (1) "\n'
        '     "ON CONFLICT (id) DO UPDATE SET a = 1")\n'
    )

    assert _passes(_classified(tmp_path, **{MODULE: body}))


@pytest.mark.parametrize(
    "files",
    [
        pytest.param({f"{PACKAGE}/pyproject.toml": ""}, id="not declared"),
        pytest.param({"tests/unit/test_tool.py": None}, id="not tested"),
        pytest.param(
            {"tests/unit/test_tool.py": "NAME = 'dotmac_thing.tool'\n"},
            id="only mentioned by a test",
        ),
        pytest.param(
            {"tests/unit/test_tool.py": "from dotmac_thing import tool\n"},
            id="imported and never used",
        ),
        pytest.param(
            {"tests/unit/test_tool.py": None, "tests/unit/support.py": TEST},
            id="used by a file that is not a test",
        ),
        pytest.param({MODULE: "import app.services\n" + COMMAND}, id="app code"),
        pytest.param({MODULE: 'APP = "dotmac_sub"\n' + COMMAND}, id="app name"),
        pytest.param(
            {MODULE: 'Q = "UPDATE mod_other.rows SET a = 1"\n' + COMMAND},
            id="another schema",
        ),
        pytest.param(
            {MODULE: 'Q = "delete from invoices"\n' + COMMAND},
            id="unnamed schema",
        ),
        pytest.param(
            {MODULE: 't = "x"\nQ = f"DELETE FROM {t}"\n' + COMMAND},
            id="table named at run time",
        ),
        pytest.param(
            {MODULE: "from dotmac_other.models import Row\n" + COMMAND},
            id="another module's models",
        ),
        pytest.param(
            {
                MODULE: "from dotmac_thing import work\n" + COMMAND,
                f"{PACKAGE}/src/dotmac_thing/work.py": (
                    'Q = "TRUNCATE mod_other.rows"\n'
                ),
            },
            id="carried in from next door",
        ),
    ],
)
def test_a_command_that_misses_one_fact_stays_outside(
    tmp_path: Path, files: dict[str, str | None]
) -> None:
    script = _classified(tmp_path, **files)

    assert script.kind != "package-command"
    assert not _passes(script)


def test_a_script_that_only_claims_to_be_one_is_refused(tmp_path: Path) -> None:
    planted = "# script-kind: package-command\n" + COMMAND
    script = _classified(tmp_path, **{f"{PACKAGE}/pyproject.toml": "", MODULE: planted})

    assert script.kind == "unclassified"
    assert not _passes(script)
    assert "claims to be a package command" in script.evidence[0]


def test_the_apps_own_project_cannot_declare_one(tmp_path: Path) -> None:
    script = _classified(
        tmp_path, **{f"{PACKAGE}/pyproject.toml": "", "pyproject.toml": PROJECT}
    )

    assert not _passes(script)


def test_a_scheduled_command_is_still_repeated_work(tmp_path: Path) -> None:
    script = _classified(tmp_path, **{"ops/crontab": f"0 1 * * * python3 {MODULE}\n"})

    assert not _passes(script)


@pytest.mark.parametrize(
    "files",
    [
        {"ops/crontab": "0 1 * * * dotmac-thing run\n"},
        {"ops/crontab": "0 1 * * * /opt/venv/bin/dotmac-thing run\n"},
        {"ops/crontab": "0 1 * * * python3 -m dotmac_thing.tool\n"},
        {"README.md": "    */5 * * * * dotmac-thing\n"},
        {
            "ops/thing.timer": "[Timer]\nOnCalendar=daily\n",
            "ops/thing.service": "[Service]\nExecStart=python -m dotmac_thing.tool\n",
        },
    ],
)
def test_a_schedule_naming_only_the_command_is_seen(
    tmp_path: Path, files: dict[str, str]
) -> None:
    assert not _passes(_classified(tmp_path, **files))


def test_an_unscheduled_mention_of_the_command_is_no_schedule(tmp_path: Path) -> None:
    script = _classified(tmp_path, **{"README.md": "Run dotmac-thing by hand.\n"})

    assert _passes(script)
