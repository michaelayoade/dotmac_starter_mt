"""The two programs beside the web one: how they start, how silence shows, and
that the app check asks for them."""

from __future__ import annotations

import os
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from dotmac_durable_timers import installed, signs
from dotmac_kernel.app_health import NOT_WORKING, UNKNOWN, WORKING


def test_addresses_reach_the_runner_as_private_files() -> None:
    environ = {
        "DATABASE_URL": "made-up-app",
        "RELAY_DISPATCHER_DATABASE_URL": "made-up-dispatcher",
        "PLATFORM_DATABASE_URL": "made-up-platform",
    }
    arguments = installed.dsn_arguments(environ)
    assert arguments[::2] == ["--database-dsn-file", "--dispatcher-dsn-file"]
    for path in arguments[1::2]:
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o400
    assert Path(arguments[3]).read_text() == "made-up-dispatcher"
    assert "RELAY_DISPATCHER_DATABASE_URL" not in environ


def test_platform_addresses_go_together() -> None:
    arguments = installed.dsn_arguments(
        {
            "RELAY_PLATFORM_DISPATCHER_DATABASE_URL": "made-up-one",
            "PLATFORM_DATABASE_URL": "made-up-two",
        }
    )
    assert arguments[::2] == [
        "--platform-dispatcher-dsn-file",
        "--platform-database-dsn-file",
    ]


@pytest.mark.parametrize(
    ("age", "state"), [(None, UNKNOWN), (1, WORKING), (60, NOT_WORKING)]
)
def test_silence_longer_than_the_setting_shows(age: int | None, state: str) -> None:
    at = None if age is None else datetime.now(UTC) - timedelta(minutes=age)
    assert signs._line("job runner", at, timedelta(minutes=15)).state == state


def test_the_app_check_asks_for_both(tmp_path: Path) -> None:
    checks = pytest.importorskip("dotmac_app_check.checks")
    from dotmac_app_check.cli import load_rules
    from dotmac_app_check.source import App

    rules = load_rules()
    (tmp_path / "app").mkdir()
    (tmp_path / "app/main.py").write_text("import dotmac_durable_timers\n")
    (tmp_path / "deploy").mkdir()
    description = tmp_path / "deploy/product.toml"

    def missing() -> set[str]:
        return {f.rule for f in checks.background(App(tmp_path, rules), rules)}

    description.write_text('[[roles]]\ncommand = ["python", "-m", "app.runtime"]\n')
    assert missing() == {"no-job-runner", "no-relay"}
    with description.open("a") as file:
        for name in ("app.jobs", "app.relay"):
            file.write(f'[[roles]]\ncommand = ["python", "-m", "{name}"]\n')
    assert missing() == set()


def test_a_program_without_its_key_folder_is_refused(tmp_path: Path) -> None:
    checks = pytest.importorskip("dotmac_app_check.checks")
    from dotmac_app_check.cli import load_rules
    from dotmac_app_check.source import App

    rules = load_rules()
    (tmp_path / "app").mkdir()
    (tmp_path / "app/main.py").write_text("import dotmac_integration\n")
    (tmp_path / "deploy").mkdir()
    description = tmp_path / "deploy/product.toml"
    role = '[[roles]]\ncode = "jobs"\ncommand = ["python", "-m", "app.jobs"]\n'
    mount = (
        '[[roles.security.exceptions]]\nkind = "bind_mount"\n'
        'value = "/made-up/keys/{}"\n'
    )

    def missing() -> set[str]:
        return {f.subject for f in checks.key_folders(App(tmp_path, rules), rules)}

    description.write_text(role)
    assert missing() == {"jobs:web", "jobs:worker"}
    description.write_text(role + mount.format("web"))
    assert missing() == {"jobs:worker"}
    description.write_text(role + mount.format("web") + mount.format("worker"))
    assert missing() == set()


def test_the_signing_folder_is_the_signers_alone(tmp_path: Path) -> None:
    checks = pytest.importorskip("dotmac_app_check.checks")
    from dotmac_app_check.cli import load_rules
    from dotmac_app_check.source import App

    rules = load_rules()
    (tmp_path / "deploy").mkdir()
    role = '[[roles]]\ncode = "jobs"\ncommand = ["python", "-m", "app.jobs"]\n'
    mount = (
        '[[roles.security.exceptions]]\nkind = "bind_mount"\n'
        'value = "/etc/dotmac/app-keys/made-up{}"\n'
    )
    for given in ("/signing", ""):
        (tmp_path / "deploy/product.toml").write_text(
            role + mount.format("/web") + mount.format(given)
        )
        found = checks.key_folders(App(tmp_path, rules), rules)
        assert "signing-folder" in {f.rule for f in found}


def test_a_part_the_program_never_imports_says_nothing(tmp_path: Path) -> None:
    checks = pytest.importorskip("dotmac_app_check.checks")
    from dotmac_app_check.cli import load_rules
    from dotmac_app_check.source import App

    rules = load_rules()
    (tmp_path / "app/other").mkdir(parents=True)
    (tmp_path / "app/jobs.py").write_text("from app import assembly\n")
    (tmp_path / "app/assembly.py").write_text("import made_up_module\n")
    (tmp_path / "app/other/__init__.py").write_text("import dotmac_integration\n")
    command = ["python", "-m", "app.jobs"]
    app = App(tmp_path, rules)
    assert "dotmac_integration" not in checks._reached(app, command)
    (tmp_path / "app/assembly.py").write_text("from app import other\n")
    assert "dotmac_integration" in checks._reached(App(tmp_path, rules), command)
