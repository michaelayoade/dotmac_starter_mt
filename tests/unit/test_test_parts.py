"""Parts are whole files, each once, the same every time."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from scripts import test_parts as parts


def _git(repo: Path, *arguments: str) -> str:
    return subprocess.run(  # noqa: S603 - a made-up repository
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t",  # noqa: S607 - git from PATH
         *arguments],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()  # fmt: skip


def _repo(tmp_path: Path, *files: str, known: str = "") -> tuple[Path, str]:
    repo = tmp_path / "repo"
    for name in files:
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text("def test_x():\n    pass\n")
    if known:
        (repo / "tests" / "known_results.toml").write_text(known)
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "files")
    return repo, _git(repo, "rev-parse", "HEAD")


def _junit(path: Path, *cases: tuple[str, str, float]) -> Path:
    body = "".join(
        f'<testcase classname="{c}" name="{n}" time="{t}"/>' for c, n, t in cases
    )
    path.write_text(f"<testsuites><testsuite>{body}</testsuite></testsuites>")
    return path


def test_times_are_summed_per_file_and_a_repeat_counts_once(tmp_path: Path) -> None:
    files = ["tests/test_a.py", "tests/test_b.py"]
    one = _junit(
        tmp_path / "1.xml",
        ("tests.test_a", "one", 5.0),
        ("tests.test_a.TestX", "two", 2.0),
        ("", "tests.test_b", 0.5),
    )
    two = _junit(tmp_path / "2.xml", ("tests.test_a", "one", 4.0))

    assert parts.file_times([one, two], files) == {
        "tests/test_a.py": 7.0,
        "tests/test_b.py": 0.5,
    }


def test_whole_files_each_once_and_the_same_every_time() -> None:
    files = [f"tests/test_{i}.py" for i in range(9)]
    times = {path: float(i) for i, path in enumerate(files[:-1])}

    first = parts.split(files, times, 3)

    assert first == parts.split(list(reversed(files)), times, 3)
    assert sorted([p for part in first for p in part]) == sorted(files)
    # the unmeasured file weighs the average (3.5) of the measured ones
    loads = [sum(times.get(p, 3.5) for p in part) for part in first]
    assert max(loads) - min(loads) <= 3.5


def _run(repo: Path, commit: str, junit: Path, *more: str) -> int:
    return parts.main(
        ["--repo", str(repo), "--commit", commit, "--junit", str(junit), *more]
    )


def test_every_test_file_is_in_a_part(tmp_path: Path, capsys) -> None:
    names = ("tests/integration/test_db.py", "tests/migrations/test_m.py",
             "tests/test_unit.py")  # fmt: skip
    repo, head = _repo(tmp_path, *names)
    junit = _junit(tmp_path / "r.xml", ("tests.test_unit", "x", 60.0))

    assert _run(repo, head, junit, "--group", "db:1=tests/integration/") == 1
    out = capsys.readouterr().out
    assert "IN NO PART: 2\n  tests/migrations/test_m.py\n  tests/test_unit.py" in out

    groups = ("--group", "db:2=tests/integration/,tests/migrations/",
              "--group", "unit:1=tests/", "--out", str(tmp_path / "out"))  # fmt: skip
    assert _run(repo, head, junit, *groups) == 0
    listed = [p.read_text().split() for p in sorted((tmp_path / "out").iterdir())]
    assert sorted([p for part in listed for p in part]) == sorted(names)
    assert "unit-01: 1 files, expected 1.0 min" in capsys.readouterr().out


def test_a_file_the_list_excuses_is_named_and_a_long_part_is_a_finding(
    tmp_path: Path, capsys
) -> None:
    known = '[[not_run]]\ntest = "tests/e2e/"\ncause = "OPEN"\nreason = "no browser"\n'
    repo, head = _repo(tmp_path, "tests/e2e/test_b.py", "tests/test_a.py", known=known)
    junit = _junit(tmp_path / "r.xml", ("tests.test_a", "x", 1800.0))

    assert _run(repo, head, junit, "--group", "unit:1=tests/") == 0
    assert "left out, listed: 1\n  tests/e2e/test_b.py" in capsys.readouterr().out
    limit = ("--group", "unit:1=tests/", "--limit-minutes", "25")
    assert _run(repo, head, junit, *limit) == 1
    assert "over 25 min: unit-01" in capsys.readouterr().out


@pytest.mark.parametrize("group", ["db=tests/", "db:0=tests/", "db:2"])
def test_a_malformed_group_is_refused(tmp_path: Path, group: str) -> None:
    repo, head = _repo(tmp_path, "tests/test_a.py")
    junit = _junit(tmp_path / "r.xml")

    assert _run(repo, head, junit, "--group", group) == 2
