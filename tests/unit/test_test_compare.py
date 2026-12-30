"""Two runs are compared by test name and by cause."""

from __future__ import annotations

import os
import subprocess
import sys
import tomllib
from pathlib import Path
from xml.sax.saxutils import quoteattr

import pytest

from scripts import test_compare as compare

_KERNEL_SRC = Path(__file__).resolve().parents[2] / "packages/dotmac-kernel/src"


def _suite(path: Path, body: str, **header: int) -> Path:
    attributes = " ".join(f'{key}="{value}"' for key, value in header.items())
    path.write_text(
        f'<testsuites><testsuite time="1.5" hostname="h" {attributes}>{body}'
        "</testsuite></testsuites>"
    )
    return path


def _junit(path: Path, **cases: str) -> Path:
    body = []
    for name, outcome in cases.items():
        inner = ""
        if outcome == "skip":
            inner = '<skipped message="off"/>'
        elif outcome != "pass":
            inner = f"<failure message={quoteattr(outcome)}>E   {outcome}</failure>"
        body.append(f'<testcase classname="t.m" name="{name}">{inner}</testcase>')
    skipped = sum(o == "skip" for o in cases.values())
    return _suite(
        path,
        "".join(body),
        tests=len(cases),
        failures=len(cases) - skipped - sum(o == "pass" for o in cases.values()),
        errors=0,
        skipped=skipped,
    )


def _git(repo: Path, *arguments: str) -> str:
    return subprocess.run(  # noqa: S603 - fixed git calls in tmp_path
        ["git", "-C", str(repo), "-c", "user.name=t", "-c",  # noqa: S607
         "user.email=t@example.test", *arguments],
        check=True, capture_output=True, text=True,
    ).stdout.strip()  # fmt: skip


def _commit(repo: Path, *paths: str) -> str:
    for path in paths:
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(f"# {path}\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "c", "--allow-empty")
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture(autouse=True)
def history(tmp_path_factory, monkeypatch) -> dict[str, str]:
    """A trunk with one commit, and a branch of two on top of it."""
    repo = tmp_path_factory.mktemp("repo")
    _git(repo, "init", "-q", "-b", "main")
    base = _commit(repo, "tests/test_m.py", "scripts/test_tool.py")
    _git(repo, "switch", "-qc", "work")
    earlier = _commit(repo, "a.txt")
    new = _commit(repo, "b.txt")
    facts = {"repo": str(repo), "base": base, "earlier": earlier, "new": new}
    monkeypatch.setattr(sys.modules[__name__], "HISTORY", facts)
    return facts


HISTORY: dict[str, str] = {}


def _marked(path: Path, side: str) -> Path:
    """A copy carrying the commit of its side, as dotmac_commit_mark writes it."""
    text = path.read_text()
    start = text.find("<testsuite ")
    if start < 0 or 'name="commit"' in text:
        return path
    at = text.index(">", start) + 1
    mark = f'<property name="commit" value="{HISTORY[side]}"/>'
    copy = path.with_name(f"{path.stem}.{side}.xml")
    copy.write_text(f"{text[:at]}<properties>{mark}</properties>{text[at:]}")
    return copy


def _commits(base: str = "base", new: str = "new") -> list[str]:
    return ["--repo", HISTORY["repo"], "--trunk", "main", "--base-commit",
            HISTORY[base], "--new-commit", HISTORY[new]]  # fmt: skip


def _main(base: Path, new: Path, *more: str) -> int:
    return compare.main(
        ["--base", str(_marked(base, "base")), "--new", str(_marked(new, "new")),
         "--base-shards", "1",
         "--new-shards", "1", "--profile", "erp", *_commits(), *more]
    )  # fmt: skip


def test_every_way_two_runs_can_differ(tmp_path: Path) -> None:
    base = _junit(
        tmp_path / "base.xml",
        new="pass",
        solved="ValueError: x",
        other="ValueError: x",
        same="KeyError: 'a' id 5f0c1a9e-1111-2222-3333-444455556666 at 0x1f",
        gone="pass",
        skipped="pass",
    )
    new = _junit(
        tmp_path / "new.xml",
        new="ModuleNotFoundError: No module named 'm'",
        solved="pass",
        other="TypeError: y",
        same="KeyError: 'a' id 9e8d7c6b-9999-8888-7777-666655554444 at 0x2a",
        skipped="skip",
    )
    result = compare.compare(
        compare.read_run([base], 1)[0], compare.read_run([new], 1)[0]
    )
    assert [e["test"] for e in result["new_failures"]] == ["t.m::new"]
    assert result["solved"] == ["t.m::solved"]
    assert [e["test"] for e in result["other_cause"]] == ["t.m::other"]
    assert result["same_failures"] == 1
    assert result["disappeared"] == ["t.m::gone"]
    assert result["now_skipped"] == ["t.m::skipped"]
    assert [e["kind"] for e in result["environment"]] == ["missing module"]
    assert _main(base, new) == 1
    assert _main(base, base) == 0


def test_a_checkout_path_is_not_a_cause_and_a_value_is() -> None:
    one = compare.normalise("no file /tmp/a1/repo/tests/x.json port 55611")
    two = compare.normalise("no file /srv/b/other/tests/x.json port 40000")
    assert one == two
    assert compare.normalise("assert 90 == 89") != compare.normalise("assert 90 == 88")
    assert compare.normalise("at 2026-01-02T03:04:05.6+01:00") == "at <time>"


def test_the_traceback_style_is_not_a_cause() -> None:
    said = "a.ManifestError: no file"
    long = f"E   {said}\nsrc/a.py:3: ManifestError"
    assert (
        compare.cause_of("", long)
        == compare.cause_of("", f"E   {said}")
        == compare.cause_of(said, "")
        == "ManifestError: no file"
    )
    bare = "E   assert 1 == 0"
    assert (
        compare.cause_of("", bare)
        == compare.cause_of("", f"{bare}\nt.py:9: AssertionError")
        == "AssertionError: assert 1 == 0"
    )
    assert compare.cause_of("", "E   KeyError: 'a'") != compare.cause_of(
        "", "E   ValueError: 'a'"
    )


def test_an_empty_or_unreadable_report_is_not_a_pass(tmp_path: Path) -> None:
    empty = tmp_path / "e.xml"
    empty.write_text("<testsuites/>")
    assert _main(empty, empty) == 2


def test_what_was_not_all_there_is_not_compared(tmp_path: Path) -> None:
    good = _junit(tmp_path / "good.xml", a="pass", b="pass")
    one = '<testcase classname="t.m" name="a"/>'
    counts = {"failures": 0, "errors": 0, "skipped": 0}
    nameless = _suite(
        tmp_path / "n.xml", '<testcase classname="t.m"/>', tests=1, **counts
    )
    short = _suite(tmp_path / "s.xml", one, tests=2, **counts)
    hidden = _suite(tmp_path / "h.xml", one, tests=1, failures=1, errors=0, skipped=0)
    silent = _suite(tmp_path / "q.xml", one)
    for bad in (nameless, short, hidden, silent):
        assert _main(good, bad) == 2, bad.name
    assert _main(good, good) == 0
    two = ["--base-shards", "1", "--new-shards", "2", "--profile", "erp", *_commits()]
    old, young = str(_marked(good, "base")), str(_marked(good, "new"))
    assert compare.main(["--base", old, "--new", young, *two]) == 2
    assert compare.main(["--base", old, "--new", young, young, *two]) == 2
    with pytest.raises(SystemExit) as refused:
        compare.main(["--base", str(good), "--new", str(good)])
    assert refused.value.code == 2


def test_a_failing_test_with_a_failing_teardown_counts_once(tmp_path: Path) -> None:
    body = (
        '<testcase classname="t.m" name="a"><failure message="x">E   x</failure>'
        '</testcase><testcase classname="t.m" name="a">'
        '<error message="y">E   y</error></testcase>'
    )
    run = _suite(tmp_path / "d.xml", body, tests=1, failures=1, errors=1, skipped=0)
    assert _main(run, run) == 0


def test_an_environment_fault_on_both_sides_is_not_a_pass(tmp_path: Path) -> None:
    run = _junit(tmp_path / "r.xml", a="ModuleNotFoundError: No module named 'm'")
    assert _main(run, run) == 1


@pytest.mark.parametrize(
    ("one", "two"),
    [
        ("123456.78", "123457.78"),
        ("12,345,678", "12,345,679"),
        ("-12345678.00", "-12345679.00"),
        ("Decimal('100000.5')", "Decimal('200000.5')"),
        ("1.234.567,00", "1.234.568,00"),
        ("100000", "200000"),
    ],
)
def test_another_wrong_amount_is_another_cause(one: str, two: str) -> None:
    for text in ("E   assert total == {}", "E   AssertionError: totals\nE   got {}"):
        assert compare.cause_of("", text.format(one)) != compare.cause_of(
            "", text.format(two)
        )


@pytest.mark.parametrize(
    "said",
    [
        "cannot open postgresql://made_login:made@pw@db.example.test/x_test",
        'password authentication failed for user "made_login"',
        "refused: user=made_login password=made@pw",
        "bad settings {'password': 'made@pw', 'user': 'made_login'}",
    ],
)
def test_no_login_or_password_is_repeated(tmp_path: Path, capsys, said: str) -> None:
    good = _junit(tmp_path / "good.xml", a="pass")
    bad = _junit(tmp_path / "bad.xml", a="RuntimeError: " + said)
    _main(good, bad, "--json", str(tmp_path / "out.json"))
    shown = capsys.readouterr().out + (tmp_path / "out.json").read_text()
    assert "made@pw" not in shown and "made_login" not in shown


def test_names_made_of_bytes_keep_their_number(tmp_path: Path) -> None:
    base = _junit(tmp_path / "b.xml", **{"a[\\x01z]": "pass", "a[\\x02]": "pass"})
    new = _junit(tmp_path / "n.xml", **{"a[\\x9fq]": "pass", "a[\\x8e]": "pass"})
    assert _main(base, new) == 0
    fewer = _junit(tmp_path / "f.xml", **{"a[\\x7a]": "pass"})
    assert _main(base, fewer) == 1


@pytest.mark.parametrize(
    ("base", "new"),
    [("earlier", "new"), ("new", "base"), ("new", "new")],
    ids=["own-earlier-commit", "not-an-ancestor", "itself"],
)
def test_only_a_base_is_taken_as_the_base(
    tmp_path: Path, capsys, base: str, new: str
) -> None:
    run = _junit(tmp_path / "r.xml", a="pass")
    assert _main(run, run, *_commits(base, new)) == 2
    assert HISTORY[base] in capsys.readouterr().err


def test_a_partial_run_says_so_and_both_hashes(tmp_path: Path, capsys) -> None:
    run = _junit(tmp_path / "r.xml", a="pass")
    assert _main(run, run) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[-1] == "partial run: not proof for joining"
    assert HISTORY["base"] in out and HISTORY["new"] in out


def test_a_full_run_needs_every_file_of_the_commit(tmp_path: Path, capsys) -> None:
    def result(name: str, module: str, commit: str = "", inner: str = "") -> Path:
        mark = f'<property name="commit" value="{commit}"/>' if commit else ""
        return _suite(
            tmp_path / name,
            f"<properties>{mark}</properties>"
            f'<testcase classname="{module}" name="a">{inner}</testcase>',
            tests=1, failures=0, errors=0, skipped=int(bool(inner)),
        )  # fmt: skip

    other = result("o.xml", "tests.test_other")
    assert _main(other, other, "--full") == 1
    assert "tests/test_m.py" in capsys.readouterr().out
    skipped = result("s.xml", "tests.test_m", inner='<skipped message="off"/>')
    assert _main(skipped, skipped, "--full") == 1
    both = result("m.xml", "tests.test_m")
    assert _main(both, both, "--full") == 0


def test_a_report_without_the_commit_of_its_side_is_refused(
    tmp_path: Path, capsys
) -> None:
    good = _junit(tmp_path / "r.xml", a="pass")
    old, young = str(_marked(good, "base")), str(_marked(good, "new"))
    one = ["--base-shards", "1", "--new-shards", "1", "--profile", "erp", *_commits()]
    assert compare.main(["--base", old, "--new", young, *one]) == 0
    stale = tmp_path / "stale.xml"
    stale.write_text(
        Path(young).read_text().replace(HISTORY["new"], HISTORY["earlier"])
    )
    for base, new in ((old, str(good)), (old, str(stale)), (str(good), young)):
        assert compare.main(["--base", base, "--new", new, *one]) == 2, (base, new)
    assert "does not carry the commit" in capsys.readouterr().err


def test_a_skip_the_base_did_not_have_is_a_finding(tmp_path: Path, capsys) -> None:
    base = _junit(tmp_path / "b.xml", a="pass", old="skip")
    assert _main(base, base) == 0
    assert "skips: 1\n  t.m::old: off" in capsys.readouterr().out
    more = {f"s{number}": "skip" for number in range(30)}
    new = _junit(tmp_path / "n.xml", a="pass", old="skip", **more)
    assert _main(base, new) == 1
    out = capsys.readouterr().out
    assert "new skips: 30" in out and "t.m::s29: off" in out


@pytest.mark.parametrize("trunk", ["work", "HEAD"])
def test_only_a_named_trunk_is_a_trunk(tmp_path: Path, capsys, trunk: str) -> None:
    run = _junit(tmp_path / "r.xml", a="pass")
    # the branch's own earlier commit, with the branch itself called the trunk
    assert _main(run, run, *_commits("earlier"), "--trunk", trunk) == 2
    assert "is not a trunk" in capsys.readouterr().err


def test_the_outcome_names_the_trunk_and_its_commit(tmp_path: Path, capsys) -> None:
    run = _junit(tmp_path / "r.xml", a="pass")
    assert _main(run, run) == 0
    assert f"trunk: main {HISTORY['base']}" in capsys.readouterr().out


_DOCKER = """#!/bin/sh
case "$1" in port) echo 127.0.0.1:1 ;; esac
"""
_POETRY = """#!/bin/sh
case " $* " in *" pytest "*) ;; *) exit 0 ;; esac
echo '<testsuites><testsuite tests="0"/></testsuites>' > .identity-result.xml
case "$DURING" in
commit) git -c user.name=t -c user.email=t@example.test commit -qm x --allow-empty ;;
edit) echo changed >> tests/test_identity_storage.py ;;
own) echo {} > identity-membership-cleanup.json
     echo {} > identity-reference-catalog.json ;;
beside) echo {} > identity-membership-cleanup.json.bak ;;
below) echo {} > tests/identity-membership-cleanup.json ;;
esac
"""


def _runner(
    tmp_path: Path, *arguments: str, **env: str
) -> tuple[subprocess.CompletedProcess, str, Path]:
    """Run the runner with stub programs over a made-up one-commit checkout."""
    repo, tools = tmp_path / "repo", tmp_path / "bin"
    tools.mkdir()
    for name, text in (("docker", _DOCKER), ("poetry", _POETRY)):
        (tools / name).write_text(text)
        (tools / name).chmod(0o755)
    runner = Path(compare.__file__).with_name("identity_local_tests.sh")
    names = [
        f"tests/test_{name}.py"
        for name in (
            "credential_tenant_key",
            "identity_history",
            "identity_history_composed_graph",
            "identity_history_verification",
            "identity_provisioning",
            "identity_storage",
            "platform_session_provenance",
        )
    ] + ["tests/test_document_issue_files_e2e.py"]
    for path in names:
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text("# made up\n")
    (repo / "scripts").mkdir()
    (repo / "scripts" / runner.name).write_text(runner.read_text())
    (repo / "packages" / "p" / "src").mkdir(parents=True)
    _git(repo, "init", "-q")
    tested = _commit(repo)
    result = tmp_path / "result.xml"
    result.write_text("an older result")
    done = subprocess.run(  # noqa: S603 - the script under test, stub programs
        ["bash", str(repo / "scripts" / runner.name), "--result",  # noqa: S607
         str(result), *arguments],
        cwd=repo,
        env={"PATH": f"{tools}:/usr/bin:/bin", **env},
        capture_output=True,
        text=True,
        check=False,
    )  # fmt: skip
    return done, tested, result


@pytest.mark.parametrize(
    ("during", "code"),
    [("", 0), ("own", 0), ("commit", 2), ("edit", 2), ("beside", 2), ("below", 2)],
)
def test_the_runner_marks_only_what_it_tested(
    tmp_path: Path, during: str, code: int
) -> None:
    done, tested, result = _runner(tmp_path, DURING=during)
    assert done.returncode == code, done.stdout + done.stderr
    if code:
        assert not result.exists() and "refused" in done.stderr
    else:
        assert tested in result.read_text()


@pytest.mark.parametrize(
    ("arguments", "env"),
    [(("-k", "one"), {}), ((), {"PYTEST_ADDOPTS": "-k one"})],
    ids=["argument", "environment"],
)
def test_a_result_is_never_a_selection(
    tmp_path: Path, arguments: tuple[str, ...], env: dict[str, str]
) -> None:
    done, _, result = _runner(tmp_path, *arguments, DURING="", **env)
    assert done.returncode == 2, done.stdout + done.stderr
    assert not result.exists() and "takes no pytest argument" in done.stderr


@pytest.mark.parametrize(
    ("layout", "marked"),
    [("plain", True), ("ignored", True), ("untracked", False), ("copy", False)],
)
def test_the_commit_mark_covers_every_file_that_ran(
    tmp_path: Path, layout: str, marked: bool
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / ".gitignore").write_text("scratch/\n")
    (repo / "test_a.py").write_text("def test_a():\n    pass\n")
    head = _commit(repo)
    root = repo
    if layout == "ignored":
        (repo / "scratch").mkdir()
        (repo / "scratch" / "note").write_text("x")
    if layout == "untracked":
        (repo / "conftest.py").write_text("# not in the commit\n")
    if layout == "copy":
        root = repo / "scratch" / "copy"
        root.mkdir(parents=True)
        (root / "test_a.py").write_text("def test_a():\n    assert True\n")
    assert (head in _marked_run(tmp_path, root)) is marked


def _marked_run(tmp_path: Path, root: Path, *arguments: str) -> str:
    report = tmp_path / "r.xml"
    subprocess.run(  # noqa: S603 - this interpreter on a made-up test
        [sys.executable, "-m", "pytest", "-q", "-p", "dotmac_commit_mark", "-o",
         f"cache_dir={tmp_path / 'cache'}",
         "-c", "/dev/null", "--rootdir", str(root),
         f"--junitxml={report}", *(arguments or ["."])],
        cwd=root,
        env={"PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1",
             "PYTHONPATH": os.pathsep.join(
                 filter(None, [str(_KERNEL_SRC),
                               os.environ.get("PYTHONPATH")]))},
        check=False,
        capture_output=True,
    )  # fmt: skip
    return report.read_text()


@pytest.mark.parametrize("touched", [False, True])
def test_the_commit_mark_needs_one_unchanged_commit(
    tmp_path: Path, touched: bool
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    body = "def test_a():\n    pass\n"
    if touched:
        body = "def test_a():\n    open(__file__, 'a').write('# x\\n')\n"
    (repo / "test_a.py").write_text(body)
    head = _commit(repo)
    assert (head in _marked_run(tmp_path, repo)) is not touched


_DROPPING = """def pytest_collection_modifyitems(config, items):
    del items[1:]
"""


@pytest.mark.parametrize(
    ("arguments", "conftest", "marked"),
    [
        ((), "", True),
        (("test_a.py", "test_b.py"), "", True),
        (("-k", "one"), "", False),
        (("-m", "not slow"), "", False),
        (("--deselect", "test_a.py::test_two"), "", False),
        (("test_a.py::test_one",), "", False),
        (("--lf",), "", False),
        (("--sw",), "", False),
        (("--ignore", "test_b.py"), "", False),
        (("--ignore-glob", "*_b.py"), "", False),
        ((), _DROPPING, False),
        (("-x",), "def pytest_runtest_setup(item):\n    assert 0\n", False),
    ],
)
def test_a_partial_run_is_not_marked(
    tmp_path: Path, arguments: tuple[str, ...], conftest: str, marked: bool
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "test_a.py").write_text(
        "import pytest\n\ndef test_one():\n    pass\n\n"
        "@pytest.mark.slow\ndef test_two():\n    pass\n"
    )
    (repo / "test_b.py").write_text("def test_three():\n    pass\n")
    if conftest:
        (repo / "conftest.py").write_text(conftest)
    head = _commit(repo)
    assert (head in _marked_run(tmp_path, repo, *arguments)) is marked


@pytest.mark.parametrize(
    ("arguments", "marked"), [(("-n", "2"), True), (("-n", "2", "-k", "one"), False)]
)
def test_the_mark_over_workers(
    tmp_path: Path, arguments: tuple[str, ...], marked: bool
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "test_a.py").write_text(
        "def test_one():\n    pass\n\ndef test_two():\n    pass\n"
    )
    head = _commit(repo)
    assert (head in _marked_run(tmp_path, repo, *arguments)) is marked


#: The shapes of the two applications' standard configurations.
_SUB = ("[pytest]\naddopts = -q\n", "collect_ignore_glob = ['test_b.py']\n")
_ERP = ('[pytest]\naddopts = -q -m "not integration"\n', "")
_BODY = (
    "import pytest\n\ndef test_one():\n    pass\n\n"
    "@pytest.mark.integration\ndef test_two():\n    pass\n"
)


def _configured_run(
    tmp_path: Path, ini: str, conftest: str, *arguments: str
) -> tuple[str, str]:
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    _git(repo, "init", "-q")
    (repo / "pytest.ini").write_text(ini)
    (repo / "conftest.py").write_text(conftest)
    (repo / "test_a.py").write_text(_BODY)
    (repo / "test_b.py").write_text("def test_three():\n    pass\n")
    head = _commit(repo)
    report = tmp_path / "r.xml"
    subprocess.run(  # noqa: S603 - this interpreter on a made-up test
        [sys.executable, "-m", "pytest", "-p", "dotmac_commit_mark", "-o",
         f"cache_dir={tmp_path / 'cache'}", f"--junitxml={report}", *arguments],
        cwd=repo,
        env={"PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1",
             "PYTHONPATH": str(_KERNEL_SRC)},
        check=False,
        capture_output=True,
    )  # fmt: skip
    return head, report.read_text()


@pytest.mark.parametrize(
    ("config", "name"),
    [
        (_SUB, "test_b.py"),
        (_ERP, "test_a.py::test_two [-m not integration]"),
        (("[pytest]\n", "collect_ignore = ['test_b.py']\n"), "test_b.py"),
        (("[pytest]\naddopts = --ignore=test_b.py\n", ""), "test_b.py"),
    ],
)
def test_what_the_committed_configuration_leaves_out_is_named(
    tmp_path: Path, config: tuple[str, str], name: str
) -> None:
    head, report = _configured_run(tmp_path, *config)

    assert head in report
    assert f'name="left_out" value="{name}"' in report


@pytest.mark.parametrize(
    ("config", "arguments"),
    [
        (_ERP, ("-m", "integration")),
        (_ERP, ("-k", "one")),
        (_SUB, ("--ignore", "test_a.py")),
        ((_ERP[0], _DROPPING), ()),
    ],
)
def test_a_selection_on_top_of_the_configuration_is_still_partial(
    tmp_path: Path, config: tuple[str, str], arguments: tuple[str, ...]
) -> None:
    head, report = _configured_run(tmp_path, *config, *arguments)

    assert head not in report


def test_a_left_out_test_the_base_did_not_leave_out_is_a_finding(
    tmp_path: Path, capsys
) -> None:
    def result(side: str, *names: str) -> Path:
        marks = "".join(f'<property name="left_out" value="{n}"/>' for n in names)
        return _suite(
            tmp_path / f"{side}.xml",
            f'<properties><property name="commit" value="{HISTORY[side]}"/>{marks}'
            '</properties><testcase classname="tests.test_m" name="a"/>',
            tests=1, failures=0, errors=0, skipped=0,
        )  # fmt: skip

    old = "tests/test_x.py"
    assert _main(result("base", old), result("new", old)) == 0
    assert "tests/test_x.py" in capsys.readouterr().out
    assert _main(result("base", old), result("new", old, "tests/test_y.py")) == 1
    assert "new left out: 1\n  tests/test_y.py" in capsys.readouterr().out


def test_a_left_out_file_is_named_until_the_list_gives_its_reason(
    tmp_path: Path, capsys
) -> None:
    repo = Path(HISTORY["repo"])
    (repo / "tests" / "test_x.py").write_text("def test_one():\n    pass\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "x")
    HISTORY["new"] = _git(repo, "rev-parse", "HEAD")

    def run() -> int:
        def result(side: str) -> Path:
            return _suite(
                tmp_path / f"{side}.xml",
                f'<properties><property name="commit" value="{HISTORY[side]}"/>'
                '<property name="left_out" value="tests/test_x.py"/></properties>'
                '<testcase classname="tests.test_m" name="a"/>',
                tests=1, failures=0, errors=0, skipped=0,
            )  # fmt: skip

        return _main(result("base"), result("new"), "--full")

    assert run() == 1
    assert "files not run: 1\n  tests/test_x.py" in capsys.readouterr().out
    _listed(repo, _entry("not_run", "tests/test_x.py", "OPEN", "runs nowhere"))
    assert run() == 0
    assert "tests/test_x.py: OPEN: runs nowhere" in capsys.readouterr().out


def _folders(tmp_path: Path, *arguments: str) -> tuple[str, str]:
    repo = tmp_path / "repo"
    (repo / "tests" / "unit").mkdir(parents=True)
    (repo / "tests" / "integration").mkdir()
    _git(repo, "init", "-q")
    (repo / "pytest.ini").write_text("[pytest]\naddopts = -q\n")
    (repo / "tests" / "unit" / "test_a.py").write_text("def test_a():\n    pass\n")
    (repo / "tests" / "integration" / "test_b.py").write_text(
        "def test_b():\n    pass\n"
    )
    head = _commit(repo)
    return head, _marked_run(tmp_path, repo, *arguments)


def test_a_folder_left_out_by_hand_is_marked_and_named(tmp_path: Path) -> None:
    head, report = _folders(tmp_path, "tests", "--ignore=tests/integration")

    assert head in report
    assert 'name="folder_not_run" value="tests/integration"' in report


@pytest.mark.parametrize(
    ("arguments", "marked"),
    [
        (("-o", "addopts="), True),
        (("-o", "addopts=--ignore=tests/integration"), False),
        (("-o", "norecursedirs=integration"), False),
    ],
)
def test_a_typed_override_that_leaves_tests_out_is_not_marked(
    tmp_path: Path, arguments: tuple[str, ...], marked: bool
) -> None:
    head, report = _folders(tmp_path, "tests", *arguments)

    assert (head in report) is marked


def test_a_folder_one_run_left_out_must_have_run_in_another(
    tmp_path: Path, capsys
) -> None:
    mark = f'<property name="commit" value="{HISTORY["new"]}"/>'
    folder = '<property name="folder_not_run" value="tests/integration"/>'
    new = _suite(
        tmp_path / "new.xml",
        f"<properties>{mark}{folder}</properties>"
        '<testcase classname="tests.test_m" name="a"/>',
        tests=1, failures=0, errors=0, skipped=0,
    )  # fmt: skip
    base = _suite(
        tmp_path / "base.xml",
        f'<properties><property name="commit" value="{HISTORY["base"]}"/></properties>'
        '<testcase classname="tests.test_m" name="a"/>',
        tests=1, failures=0, errors=0, skipped=0,
    )  # fmt: skip

    _main(base, new)

    assert "folders not run: 1\n  tests/integration" in capsys.readouterr().out


def test_the_statement_that_failed_is_part_of_the_cause() -> None:
    def long(statement: str) -> str:
        return (
            f"    def test_a():\n>       {statement}\nE       assert False\n\n"
            "tests/test_a.py:7: AssertionError"
        )

    def short(statement: str) -> str:
        return f"tests/test_a.py:7: in test_a\n    {statement}\nE   assert False\n"

    ok, other = "assert ok()", "assert other()"
    assert compare.cause_of("", long(ok)) != compare.cause_of("", long(other))
    assert compare.cause_of("", long(ok)) == compare.cause_of("", short(ok))
    library = "/usr/lib/x/base.py:1: in run\n    go(1)\n"
    assert compare.cause_of("", library + short(ok)) == compare.cause_of("", short(ok))


def test_a_wrong_login_is_named_and_is_no_new_failure(tmp_path: Path, capsys) -> None:
    base = _junit(tmp_path / "b.xml", a="pass")
    said = 'permission denied to set parameter "session_replication_role"'
    new = _junit(tmp_path / "n.xml", a=said)
    assert _main(base, new) == 1
    out = capsys.readouterr().out
    assert "new failures: 0" in out and "wrong login: 1\n  t.m::a" in out


def _listed(repo: Path, text: str) -> None:
    (repo / "tests" / "known_results.toml").write_text(text)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "list")
    HISTORY["new"] = _git(repo, "rev-parse", "HEAD")


def _entry(kind: str, test: str, cause: str, reason: str = "why") -> str:
    return f'[[{kind}]]\ntest = "{test}"\ncause = "{cause}"\nreason = "{reason}"\n'


def _full(path: Path, side: str, *bad: tuple[str, str]) -> Path:
    cases = ['<testcase classname="tests.test_m" name="ok"/>']
    for name, inner in bad:
        cases.append(
            f'<testcase classname="tests.test_m" name="{name}">{inner}</testcase>'
        )
    return _suite(
        path,
        f'<properties><property name="commit" value="{HISTORY[side]}"/></properties>'
        + "".join(cases),
        tests=len(cases),
        failures=sum("<failure" in c for c in cases),
        errors=0,
        skipped=sum("<skipped" in c for c in cases),
    )


_BOOM = '<failure message="x">E   KeyError: 1</failure>'
_OFF = '<skipped message="off"/>'
_NAME = "tests.test_m::old"


def _run_full(tmp_path: Path, *new: tuple[str, str]) -> int:
    old = _full(tmp_path / "b.xml", "base", ("old", _BOOM))
    young = _full(tmp_path / "n.xml", "new", *new)
    return compare.main(
        ["--base", str(old), "--new", str(young), "--base-shards", "1",
         "--new-shards", "1", "--profile", "erp", "--full", *_commits()]
    )  # fmt: skip


def test_a_shared_failure_needs_its_written_reason(tmp_path: Path, capsys) -> None:
    assert _run_full(tmp_path, ("old", _BOOM)) == 1
    out = capsys.readouterr().out
    assert f"{_NAME}: KeyError: 1 (NOT IN THE LIST)" in out
    _listed(Path(HISTORY["repo"]), _entry("failure", _NAME, "KeyError: 1", "pins"))
    assert _run_full(tmp_path, ("old", _BOOM)) == 0
    assert f"{_NAME}: KeyError: 1 (pins)" in capsys.readouterr().out


@pytest.mark.parametrize(
    "inner",
    ['<failure message="x">E   KeyError: 2222</failure>', ""],
    ids=["another-cause", "passes"],
)
def test_an_entry_that_no_longer_matches_is_a_finding(
    tmp_path: Path, capsys, inner: str
) -> None:
    _listed(Path(HISTORY["repo"]), _entry("failure", _NAME, "KeyError: 1"))
    assert _run_full(tmp_path, ("old", inner)) == 1
    out = capsys.readouterr().out
    assert f"stale entries: 1\n  failure {_NAME}" in out


def test_the_list_never_excuses_a_new_failure(tmp_path: Path, capsys) -> None:
    listed = _entry("failure", _NAME, "KeyError: 1")
    listed += _entry("failure", "tests.test_m::fresh", "KeyError: 1")
    _listed(Path(HISTORY["repo"]), listed)
    assert _run_full(tmp_path, ("old", _BOOM), ("fresh", _BOOM)) == 1
    assert "new failures: 1\n  tests.test_m::fresh" in capsys.readouterr().out


def test_a_skip_passes_only_by_its_entry(tmp_path: Path, capsys) -> None:
    listed = _entry("failure", _NAME, "KeyError: 1")
    repo = Path(HISTORY["repo"])
    _listed(repo, listed)
    assert _run_full(tmp_path, ("old", _BOOM), ("s", _OFF)) == 1
    capsys.readouterr()
    _listed(repo, listed + _entry("skip", "tests.test_m::s", "off"))
    both = [("old", _BOOM), ("s", _OFF)]
    old, new = (
        _full(tmp_path / "b.xml", "base", *both),
        _full(tmp_path / "n.xml", "new", *both),
    )
    assert compare.main(
        ["--base", str(old), "--new", str(new), "--base-shards", "1",
         "--new-shards", "1", "--profile", "erp", "--full", *_commits()]
    ) == 0  # fmt: skip


def test_files_of_another_job_are_listed_and_counted(tmp_path: Path, capsys) -> None:
    repo = Path(HISTORY["repo"])
    (repo / "tests" / "e2e").mkdir()
    for name in ("test_one.py", "test_two.py"):
        (repo / "tests" / "e2e" / name).write_text("# browser\n")
    listed = _entry("failure", _NAME, "KeyError: 1")
    _listed(repo, listed)
    assert _run_full(tmp_path, ("old", _BOOM)) == 1
    capsys.readouterr()
    _listed(repo, listed + _entry("not_run", "tests/e2e/", "not run, own job"))
    assert _run_full(tmp_path, ("old", _BOOM)) == 0
    assert "not run, listed: 2 test files" in capsys.readouterr().out
    _listed(
        repo,
        listed
        + _entry("not_run", "tests/e2e/", "x")
        + _entry("not_run", "tests/gone/", "x"),
    )
    assert _run_full(tmp_path, ("old", _BOOM)) == 1
    assert "not_run tests/gone/" in capsys.readouterr().out


@pytest.mark.parametrize(
    "text",
    [
        '[[failure]]\ntest = "a"\ncause = "b"\n',
        _entry("skip", "a", "b") * 2,
        _entry("excuse", "a", "b"),
    ],
    ids=["no-reason", "twice", "unknown-kind"],
)
def test_a_list_that_cannot_be_trusted_stops_the_comparison(
    tmp_path: Path, text: str
) -> None:
    _listed(Path(HISTORY["repo"]), text)
    assert _run_full(tmp_path) == 2


@pytest.mark.parametrize("name", ["passed_before", "new_test"])
def test_the_list_excuses_no_skip_the_base_did_not_have(
    tmp_path: Path, capsys, name: str
) -> None:
    listed = _entry("skip", f"tests.test_m::{name}", "off")
    _listed(Path(HISTORY["repo"]), listed)
    before = [("passed_before", "")] if name == "passed_before" else []
    old = _full(tmp_path / "b.xml", "base", *before)
    new = _full(tmp_path / "n.xml", "new", (name, _OFF))
    assert compare.main(
        ["--base", str(old), "--new", str(new), "--base-shards", "1",
         "--new-shards", "1", "--profile", "erp", "--full", *_commits()]
    ) == 1  # fmt: skip
    out = capsys.readouterr().out
    assert f"new skips: 1\n  tests.test_m::{name}" in out


def test_a_file_that_ran_in_the_base_is_never_excused(tmp_path: Path, capsys) -> None:
    listed = _entry("not_run", "tests/test_m.py", "own job")
    _listed(Path(HISTORY["repo"]), listed)
    old = _full(tmp_path / "b.xml", "base")
    other = _suite(
        tmp_path / "n.xml",
        f'<properties><property name="commit" value="{HISTORY["new"]}"/></properties>'
        '<testcase classname="tests.test_other" name="a"/>',
        tests=1, failures=0, errors=0, skipped=0,
    )  # fmt: skip
    assert compare.main(
        ["--base", str(old), "--new", str(other), "--base-shards", "1",
         "--new-shards", "1", "--profile", "erp", "--full", *_commits()]
    ) == 1  # fmt: skip
    assert "files not run: 1\n  tests/test_m.py" in capsys.readouterr().out


def test_entries_added_or_changed_since_the_base_are_printed(
    tmp_path: Path, capsys
) -> None:
    repo = Path(HISTORY["repo"])
    _git(repo, "switch", "-q", "main")
    kept = _entry("failure", _NAME, "KeyError: 1")
    changed = _entry("skip", "tests.test_m::s", "off", "old reason")
    (repo / "tests" / "known_results.toml").write_text(kept + changed)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base list")
    HISTORY["base"] = _git(repo, "rev-parse", "HEAD")
    _git(repo, "switch", "-qc", "after")
    added = _entry("not_run", "tests/e2e/", "own job")
    _listed(repo, kept + changed.replace("old reason", "new reason") + added)
    _run_full(tmp_path, ("old", _BOOM))
    out = capsys.readouterr().out
    said = out.split("list entries added or changed: 2\n")[1].splitlines()[:2]
    assert said == [
        "  not_run tests/e2e/: own job (why)",
        "  skip tests.test_m::s: off (new reason)",
    ]


@pytest.mark.parametrize(
    ("parts", "status"),
    [
        (("skip", "pass"), "passed"),
        (("pass", "skip"), "passed"),
        (("skip", "fail"), "failed"),
        (("pass", "fail"), "failed"),
    ],
)
def test_of_several_parts_failure_beats_pass_and_pass_beats_skip(
    tmp_path: Path, parts: tuple[str, str], status: str
) -> None:
    inner = {"pass": "", "skip": _OFF, "fail": _BOOM}
    body = "".join(
        f'<testcase classname="t.m" name="a">{inner[part]}</testcase>' for part in parts
    )
    run = _suite(
        tmp_path / "r.xml", body, tests=2,
        failures=parts.count("fail"), errors=0, skipped=parts.count("skip"),
    )  # fmt: skip
    assert compare.read_run([run], 1)[0]["t.m::a"]["status"] == status


@pytest.mark.parametrize(
    "text",
    ['failure = "x"\n', "failure = [1]\n", "[failure]\ntest = 1\n", "[[failure\n"],
)
def test_a_malformed_list_is_refused_by_name(tmp_path: Path, capsys, text: str) -> None:
    _listed(Path(HISTORY["repo"]), text)
    assert _run_full(tmp_path) == 2
    assert "cannot compare: tests/known_results.toml" in capsys.readouterr().err


def test_a_cause_is_printed_whole(tmp_path: Path, capsys) -> None:
    said = "ValueError: " + "word " * 60 + "end-of-cause"
    base = _junit(tmp_path / "b.xml", a="pass")
    new = _junit(tmp_path / "n.xml", a=said)
    assert _main(base, new) == 1
    assert "end-of-cause" in capsys.readouterr().out


def test_the_commit_mark_loads_before_nothing_of_the_kernel(tmp_path: Path) -> None:
    """ERP's conftest patches column types before any model is imported."""
    (tmp_path / "conftest.py").write_text(
        "import sys\n"
        "LOADED = sorted(m for m in sys.modules if m.startswith('dotmac_kernel'))\n"
        "assert 'dotmac_commit_mark' in sys.modules\n"
        "assert LOADED == [], LOADED\n"
    )
    (tmp_path / "test_a.py").write_text("def test_one():\n    pass\n")
    done = subprocess.run(  # noqa: S603 - this interpreter on a made-up test
        [sys.executable, "-m", "pytest", "-q", "-p", "dotmac_commit_mark",
         "-p", "no:cacheprovider"],
        cwd=tmp_path,
        env={"PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1",
             "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
             "PYTHONPATH": str(_KERNEL_SRC)},
        check=False,
        capture_output=True,
        text=True,
    )  # fmt: skip

    assert done.returncode == 0, done.stdout + done.stderr


def test_an_ordinary_run_does_not_load_the_commit_mark() -> None:
    said = tomllib.loads((_KERNEL_SRC.parent / "pyproject.toml").read_text())

    assert "pytest11" not in said["tool"]["poetry"].get("plugins", {})


def test_a_listed_failure_whose_pinned_file_changed_is_new(
    tmp_path: Path, capsys
) -> None:
    repo = Path(HISTORY["repo"])
    failing = _junit(tmp_path / "base.xml", a="ValueError: x")

    def run(pinned: str) -> int:
        (repo / "tests" / "known_results.toml").write_text(
            '[[failure]]\ntest = "t.m::a"\ncause = "ValueError: x"\n'
            f'reason = "r"\nfiles = {{ "a.txt" = "{pinned}" }}\n'
        )
        _git(repo, "add", "-A")
        _git(repo, "commit", "-qm", "list", "--allow-empty")
        HISTORY["new"] = _git(repo, "rev-parse", "HEAD")
        new = _junit(tmp_path / "new.xml", a="ValueError: x")
        (tmp_path / "new.new.xml").unlink(missing_ok=True)
        return _main(failing, new)

    assert run(_git(repo, "rev-parse", "HEAD:a.txt")) == 0
    capsys.readouterr()
    (repo / "a.txt").write_text("a second fault\n")
    assert run(_git(repo, "rev-parse", "HEAD:a.txt")) == 1
    out = capsys.readouterr().out
    assert "new failures: 1" in out and "listed files changed: a.txt" in out


def test_the_order_pytest_writes_differing_items_in_is_not_a_cause() -> None:
    a, b = (
        "E     {'a': 'x111'} != {'a': 'y222'}",
        "E     {'b': 'x333'} != {'b': 'y444'}",
    )
    head = "E   AssertionError: changed\n"
    one = compare.cause_of("", f"{head}{a}\n{b}\n")
    assert one == compare.cause_of("", f"{head}{b}\n{a}\n")
    other = a.replace("y222", "y999")
    assert one != compare.cause_of("", f"{head}{other}\n{b}\n")
