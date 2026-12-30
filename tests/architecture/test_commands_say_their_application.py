"""Every program that writes history says which application it is
(``scripts/command_application.py``, D-2540).

A planted tree says what is judged; the last case judges this one.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts import command_application

ROOT = Path(__file__).resolve().parents[2]
_KERNEL = {
    "audit.py": "def resolve_event_attribution(name):\n    return name\n\n\n"
    "def write(db):\n    resolve_event_attribution(None)\n",
    "audit_record.py": "def set_audit_actor(db):\n    pass\n\n\n"
    "def _migration_lines(db):\n    pass\n",
    "source_applications.py": "def install_host_application(code):\n    pass\n",
    "start.py": "from dotmac_kernel import source_applications as named\n\n\n"
    "def prepare(name):\n    named.install_host_application(name)\n",
    "__init__.py": "",
}
_COMMAND = """
from dotmac_planted.work import save


class Never:
    def __init__(self):
        save(None)


def main() -> int:
    {before}
    kind: Never = None
    {after}
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
"""
_WORK = "from dotmac_kernel.audit import write\n\n\ndef save(db):\n    write(db)\n"


def _planted(root: Path, before: str, after: str, *, script: bool = False) -> Path:
    kernel = root / "packages/dotmac-kernel/src/dotmac_kernel"
    package = root / "packages/dotmac-planted/src/dotmac_planted"
    kernel.mkdir(parents=True)
    package.mkdir(parents=True)
    for name, text in _KERNEL.items():
        (kernel / name).write_text(text)
    (package / "__init__.py").write_text("")
    (package / "work.py").write_text(_WORK)
    text = _COMMAND.format(before=before, after=after)
    if script:
        text = text[: text.index("if __name__")]
        (root / "packages/dotmac-planted/pyproject.toml").write_text(
            '[tool.poetry.scripts]\nplanted = "dotmac_planted.command:main"\n'
        )
    (package / "command.py").write_text(text)
    return root


@pytest.mark.parametrize("script", [False, True])
def test_a_command_that_only_writes_is_found(tmp_path: Path, script: bool) -> None:
    root = _planted(tmp_path, "pass", "save(None)", script=script)
    (program,) = command_application.programs(root)
    assert program.wrong
    assert "dotmac_planted.work.save > dotmac_kernel.audit.write" in str(program)
    assert command_application.main([str(root)]) == 1


def test_a_command_that_says_its_name_is_not(tmp_path: Path) -> None:
    root = _planted(
        tmp_path,
        "from dotmac_kernel.start import prepare as ready; ready('planted')",
        "save(None)",
    )
    (program,) = command_application.programs(root)
    assert program.way and program.says
    assert command_application.main([str(root)]) == 0


def test_what_is_only_an_annotation_is_not_used(tmp_path: Path) -> None:
    (program,) = command_application.programs(_planted(tmp_path, "pass", "pass"))
    assert program.way == () and not program.wrong


def test_making_an_object_runs_its_making(tmp_path: Path) -> None:
    (program,) = command_application.programs(_planted(tmp_path, "pass", "Never()"))
    assert program.wrong


def test_the_upgrade_is_a_program_too(tmp_path: Path) -> None:
    root = _planted(tmp_path, "pass", "pass")
    (root / "alembic").mkdir()
    (root / "alembic/env.py").write_text(
        "from dotmac_kernel import audit_record\n\n"
        "def run():\n    audit_record._migration_lines(None)\n\nrun()\n"
    )
    wrong = [one for one in command_application.programs(root) if one.wrong]
    assert [one.start[0] for one in wrong] == ["alembic.env"]


def test_a_tree_without_the_rule_is_not_judged(tmp_path: Path) -> None:
    root = _planted(tmp_path, "pass", "save(None)")
    (root / "packages/dotmac-kernel/src/dotmac_kernel/audit.py").write_text("")
    assert command_application.main([str(root)]) == 2


def test_every_program_of_this_tree() -> None:
    found = command_application.programs(ROOT)
    assert [str(program) for program in found if program.wrong] == []
    writing = {program.start[0] for program in found if program.way}
    # read, not guessed: a check that follows nothing would find nothing
    assert {
        "dotmac_staff_workspace.signin.first_administrator",
        "dotmac_staff_workspace.signin.server_commands",
        "dotmac_kernel.app_keys",
        "dotmac_kernel.messaging.relay_process",
        "app.jobs",
        "alembic.env",
    } <= writing
