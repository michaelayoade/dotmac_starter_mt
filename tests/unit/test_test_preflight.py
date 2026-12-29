"""The preflight names each fault of a copy; it never passes a broken check."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import test_preflight as preflight


@pytest.fixture(autouse=True)
def _no_address_of_this_machine(monkeypatch) -> None:
    for name in list(os.environ):
        if name.endswith("DATABASE_URL"):
            monkeypatch.delenv(name)


def _repo(path: Path) -> str:
    def git(*args: str) -> str:
        return subprocess.run(  # noqa: S603 - fixed git calls in tmp_path
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.test", *args],  # noqa: S607
            cwd=path,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    git("init", "-q")
    (path / "a.txt").write_text("a")
    git("add", "a.txt")
    git("commit", "-qm", "a")
    return git("rev-parse", "HEAD")


def test_wrong_commit_and_unclean_tree_are_named(tmp_path: Path) -> None:
    head = _repo(tmp_path)
    assert preflight.check_commit(tmp_path, head[:9]) == []
    (tmp_path / "b.txt").write_text("b")
    kinds = preflight.check_commit(tmp_path, "0" * 40)
    assert [kind for kind, _ in kinds] == ["commit", "tree"]
    assert "b.txt" in kinds[1][1]


def test_missing_tags_and_named_commits_are_faults(tmp_path: Path) -> None:
    _repo(tmp_path)
    assert preflight.check_tags(tmp_path, ["dotmac-kernel-v*"], None)
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "x.py").write_text(f'OLD_COMMIT = "{"1" * 40}"\n')
    assert preflight.check_objects(tmp_path, ["tests/x.py"])[0][0] == "objects"
    assert preflight.check_objects(tmp_path, []) == []


def test_packages_are_compared_with_the_lock() -> None:
    faults = preflight.compare_packages(
        {"dotmac-kernel": {"0.2"}, "pytest": {"8"}, "other": {"1"}},
        {"dotmac_kernel": "0.1"},
        {"pytest"},
    )
    assert [message for _, message in faults] == [
        "dotmac-kernel is 0.1, the lock pins 0.2",
        "pytest is not installed",
    ]


def test_a_database_not_named_disposable_is_never_contacted(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("TEST_DATABASE_URL", "postgresql://u:secret@192.0.2.1/live")
    faults = preflight.check_database(
        tmp_path, "no-such-python", "TEST_DATABASE_URL", preflight.PROFILES["erp"]
    )
    assert faults == [
        ("database", "TEST_DATABASE_URL does not name a disposable database")
    ]


def test_database_faults_carry_no_address_or_login() -> None:
    faults = preflight.database_faults(
        {"unreachable": 'connection to "192.0.2.1" user "u": refused'}
    )
    assert faults == [("database", "not reachable (refused)")]
    faults = preflight.database_faults(
        {
            "superuser": False,
            "createdb": False,
            "create": True,
            "createrole": False,
            "missing_roles": ["app_user"],
            "missing_extensions": ["postgis"],
        }
    )
    assert len(faults) == 3


def test_the_exit_code_and_one_line_per_fault(tmp_path: Path, capsys) -> None:
    head = _repo(tmp_path)
    # one commit beyond the trunk, so there is something to compare
    for said in (["branch", "trunk"], ["commit", "-qm", "next", "--allow-empty"]):
        subprocess.run(  # noqa: S603 - a made-up repository
            ["git", "-C", str(tmp_path), "-c", "user.name=t",  # noqa: S607
             "-c", "user.email=t@t", *said],
            check=True,
        )  # fmt: skip
    head = subprocess.run(  # noqa: S603
        ["git", "-C", str(tmp_path), "rev-parse", "HEAD"],  # noqa: S607
        check=True, capture_output=True, text=True,
    ).stdout.strip()  # fmt: skip
    code = preflight.main(
        ["--repo", str(tmp_path), "--python", sys.executable, "--commit", head,
         "--trunk", "trunk", "--no-database"]
    )  # fmt: skip
    lines = capsys.readouterr().out.splitlines()
    assert code == 1
    assert all(line.startswith("ENVIRONMENT ") for line in lines[:-1])
    assert any("poetry.lock" in line for line in lines)
    assert not any(line.startswith("ENVIRONMENT impact") for line in lines)


@pytest.mark.parametrize(
    "query", ["dbname=live", "host=db.example.test", "hostaddr=x", "service=live"]
)
def test_a_query_that_renames_the_target_is_never_contacted(
    tmp_path: Path, monkeypatch, query: str
) -> None:
    monkeypatch.setenv("TEST_DATABASE_URL", f"postgresql://u@192.0.2.1/x_test?{query}")
    faults = preflight.check_database(
        tmp_path, "no-such-python", "TEST_DATABASE_URL", preflight.PROFILES["erp"]
    )
    assert faults == [
        ("database", "TEST_DATABASE_URL does not name a disposable database")
    ]


def test_the_other_test_database_variables_are_checked_too(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("TEST_DATABASE_URL", "postgresql://u@192.0.2.1/x_test")
    monkeypatch.setenv("APP_USER_DATABASE_URL", "postgresql://u@192.0.2.1/live")
    faults = preflight.check_database(
        tmp_path, "no-such-python", "TEST_DATABASE_URL", preflight.PROFILES["erp"]
    )
    assert faults == [
        ("database", "APP_USER_DATABASE_URL does not name a disposable database")
    ]


def test_a_malformed_address_prints_only_the_error_type(
    tmp_path: Path, monkeypatch
) -> None:
    pytest.importorskip("sqlalchemy")
    monkeypatch.delenv("APP_USER_DATABASE_URL", raising=False)
    monkeypatch.delenv("MIGRATION_DATABASE_URL", raising=False)
    monkeypatch.delenv("TEST_MIGRATION_DATABASE_URL", raising=False)
    monkeypatch.setenv(
        "TEST_DATABASE_URL", "postgresql://made_login:made-pw@h:not-a-port/x_test"
    )
    faults = preflight.check_database(
        tmp_path, sys.executable, "TEST_DATABASE_URL", preflight.PROFILES["erp"]
    )
    assert faults[0] == (
        "database",
        "the probe of TEST_DATABASE_URL failed (ValueError)",
    )
    assert "made" not in str(faults)


def test_no_test_and_a_skipped_module_are_faults(tmp_path: Path) -> None:
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_ok.py").write_text("def test_a():\n    pass\n")
    assert preflight.check_collect(tmp_path, sys.executable, ["tests"]) == []
    (tests / "test_off.py").write_text(
        "import pytest\npytest.skip('off', allow_module_level=True)\n"
    )
    (tests / "test_none.py").write_text("x = 1\n")
    faults = preflight.check_collect(tmp_path, sys.executable, ["tests"])
    assert [message for _, message in faults] == [
        "tests/test_none.py collects no test",
        "tests/test_off.py collects no test",
    ]
    (tests / "test_ok.py").unlink()
    (tests / "test_off.py").unlink()
    assert preflight.check_collect(tmp_path, sys.executable, ["tests"])


@pytest.mark.parametrize(
    "name",
    [
        "DATABASE_URL",
        "TEST_DATABASE_URL",
        "TEST_MIGRATION_DATABASE_URL",
        "MIGRATION_DATABASE_URL",
    ],
)
def test_any_address_that_is_not_disposable_is_refused_without_a_database_too(
    tmp_path: Path, monkeypatch, name: str
) -> None:
    monkeypatch.setenv(name, "postgresql://u:secret@192.0.2.1/live")
    faults = preflight.check_database(
        tmp_path, "no-such-python", "TEST_DATABASE_URL",
        preflight.PROFILES["erp"], connect=False,
    )  # fmt: skip
    assert faults == [("database", f"{name} does not name a disposable database")]


@pytest.mark.parametrize(
    ("given", "superuser", "said"),
    [
        (False, True, "TEST_MIGRATION_DATABASE_URL is not set"),
        (True, False, "TEST_MIGRATION_DATABASE_URL: the login is not a superuser"),
        (True, True, ""),
    ],
)
def test_erp_needs_a_superuser_for_its_migrations(
    tmp_path: Path, monkeypatch, given: bool, superuser: bool, said: str
) -> None:
    monkeypatch.setenv("TEST_DATABASE_URL", "postgresql://u@192.0.2.1/x_test")
    if given:
        monkeypatch.setenv(
            "TEST_MIGRATION_DATABASE_URL", "postgresql://s@192.0.2.1/x_test"
        )

    def run(command: list[str], cwd: Path, timeout: float) -> tuple[int, str]:
        owner = command[-2] == "TEST_MIGRATION_DATABASE_URL"
        state = {
            "superuser": superuser if owner else True,
            "createdb": True,
            "createrole": True,
            "create": True,
            "missing_roles": [],
            "missing_extensions": [],
        }
        return 0, json.dumps(state)

    monkeypatch.setattr(preflight, "_run", run)
    faults = preflight.check_database(
        tmp_path, "python", "TEST_DATABASE_URL", preflight.PROFILES["erp"]
    )
    if not said:
        assert faults == []
    else:
        assert len(faults) == 1 and faults[0][1].startswith(said)


def test_a_file_that_does_not_collect_is_named(tmp_path: Path) -> None:
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_broken.py").write_text("import no_such_module_here\n")
    faults = preflight.check_collect(tmp_path, sys.executable, ["tests"])
    assert ("collect", "tests/test_broken.py does not collect") in faults


@pytest.mark.parametrize("folder", [".", ".."])
def test_a_dotenv_the_app_would_load_is_refused_by_name_only(
    tmp_path: Path, folder: str
) -> None:
    repo = tmp_path / "copy"
    repo.mkdir()
    assert preflight.check_dotenv(repo) == []
    path = (repo / folder / ".env").resolve()
    path.write_text("DATABASE_URL=made-up-secret\n")
    path.chmod(0o000)  # by name only: it is never opened
    faults = preflight.check_dotenv(repo)
    assert faults == [("dotenv", f"{path} would be loaded; move it away")]
