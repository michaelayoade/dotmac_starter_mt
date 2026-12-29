"""What a change touches among the tests, on small made-up repositories.

The first five are the shapes of real misses of 25 December.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from scripts import test_compare as compare
from scripts import test_impact as impact
from scripts import test_preflight as preflight


def _git(repo: Path, *arguments: str) -> str:
    return subprocess.run(  # noqa: S603 - a made-up repository
        ["git", "-C", str(repo), "-c", "user.name=t",  # noqa: S607 - git from PATH
         "-c", "user.email=t@t",
         *arguments],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()  # fmt: skip


def _commit(repo: Path, files: dict[str, str]) -> str:
    if not (repo / ".git").exists():
        repo.mkdir(parents=True, exist_ok=True)
        _git(repo, "init", "-q")
    for name, body in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(body)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "c", "--allow-empty")
    return _git(repo, "rev-parse", "HEAD")


def _found(tmp_path: Path, before: dict, after: dict) -> list[tuple[str, ...]]:
    base = _commit(tmp_path, before)
    head = _commit(tmp_path, after)
    result = impact.impact(tmp_path, head, base)
    return [(x["section"], x["file"], x["what"], x["why"]) for x in result["findings"]]


def _has(found: list, section: str, path: str, what: str) -> bool:
    return any(f[:2] == (section, path) and what in f[2] for f in found)


def test_an_own_copy_of_a_provider(tmp_path: Path) -> None:
    app = "class _Numbering:\n    def allocate(self, db):\n        return {}\n"
    found = _found(
        tmp_path,
        {"app/issue.py": app.format(1),
         "tests/test_money.py": "class _Numbering:\n    def allocate(self, db):\n"
                                "        return 2\n"},
        {"app/issue.py": app.format(3)},
    )  # fmt: skip

    assert _has(found, "stand-in", "tests/test_money.py", "class _Numbering")


def test_a_new_wording_id_beside_pinned_siblings(tmp_path: Path) -> None:
    words = (
        'WORDS = {{"export_too_large": 1, "empty_title": 2, "empty_message": 3{}}}\n'
    )
    pinned = ('["a.list.export_too_large", "a.list.empty_title",'
              ' "a.list.empty_message"]\n')  # fmt: skip
    found = _found(
        tmp_path,
        {"pkg/words.py": words.format(""), "tests/ids.json": pinned},
        {"pkg/words.py": words.format(', "export_changed": 4')},
    )

    assert _has(found, "pinned", "tests/ids.json", "export_changed")


def test_a_version_still_written_elsewhere(tmp_path: Path) -> None:
    found = _found(
        tmp_path,
        {"pkg/pyproject.toml": 'version = "0.1.0a113+dev"\n',
         "tools/standard.json": '{"kernel": "0.1.0a113+dev"}\n'},
        {"pkg/pyproject.toml": 'version = "0.1.0a114+dev"\n'},
    )  # fmt: skip

    assert _has(found, "pinned", "tools/standard.json", "0.1.0a113+dev")


def test_a_namespace_that_lacks_a_new_method(tmp_path: Path) -> None:
    one = "class Types:\n    def event_types(self):\n        return 1\n"
    found = _found(
        tmp_path,
        {"app/types.py": one,
         "tests/test_relay.py": "from types import SimpleNamespace\n"
                                "d = SimpleNamespace(event_types=frozenset)\n"},
        {"app/types.py": one + "    def claimed_event_types(self):\n"
                               "        return 2\n"},
    )  # fmt: skip

    [row] = [f for f in found if f[0] == "stand-in"]
    assert row[1] == "tests/test_relay.py" and "claimed_event_types" in row[3]


def test_renamed_cases_and_parameters(tmp_path: Path) -> None:
    case = (
        "import pytest\nfrom app.load import load\n"
        '@pytest.mark.parametrize("row", [{}])\n'
        "def test_rows(row):\n    assert load(first=row)\n"
    )
    found = _found(
        tmp_path,
        {"app/load.py": "def load(first):\n    return first\n",
         "tests/test_load.py": case.format('"rows 1 and 2"')},
        {"app/load.py": "def load(start):\n    return start\n",
         "tests/test_load.py": case.format('"rows 2 and 3"')},
    )  # fmt: skip

    assert _has(found, "expectation", "tests/test_load.py", "test_rows [cases]")
    assert _has(found, "parameter", "tests/test_load.py", "load(first=)")


_TESTS = """import pytest
def test_total():
    assert total() == 3
def test_gone():
    assert total()
def test_open():
    assert total() > 0
"""


def test_every_loosened_expectation_is_listed_and_new_ones_are_not(
    tmp_path: Path,
) -> None:
    base = _commit(tmp_path, {"tests/test_t.py": _TESTS, "tests/data.json": "[1]\n"})
    changed = (
        _TESTS.replace("== 3", "== 4")
        .replace("def test_gone():\n    assert total()\n", "")
        .replace("def test_open", '@pytest.mark.xfail(reason="x")\ndef test_open')
        + "def test_new():\n    assert total() == 9\n"
    )
    head = _commit(tmp_path, {"tests/test_t.py": changed, "tests/data.json": "[2]\n"})

    rows = impact.expectations(tmp_path, base, head)

    assert sorted((x["test"], x["kind"]) for x in rows) == [
        ("", "data"),
        ("test_gone", "removed"),
        ("test_open", "skipped"),
        ("test_total", "assert"),
    ]
    # line numbers are not part of the digest
    moved = _commit(tmp_path, {"tests/test_t.py": "# a comment\n" + changed})
    assert impact.list_digest(impact.expectations(tmp_path, base, moved)) == (
        impact.list_digest(rows)
    )


def test_an_empty_section_says_so_and_a_limit_names_what_was_left(
    tmp_path: Path,
) -> None:
    base = _commit(
        tmp_path, {"app/a.py": "def f():\n    return 1\n", "tests/test_a.py": ""}
    )
    head = _commit(tmp_path, {"app/a.py": "def f():\n    return 2\n"})

    said = "\n".join(impact.lines(impact.impact(tmp_path, head, base)))
    assert "## mock: nothing found by these searches" in said
    assert "## no-test: 1" in said and "blind spots:" in said
    cut = "\n".join(impact.lines(impact.impact(tmp_path, head, base, seconds=0)))
    assert "NOT SEARCHED" in cut and "## mock: nothing found" not in cut


def test_a_plan_searches_before_there_is_code(tmp_path: Path) -> None:
    head = _commit(
        tmp_path,
        {"app/a.py": "def post_entry():\n    return 1\n",
         "tests/test_a.py": "from app.a import post_entry\n\n"
                            "def test_a():\n    assert post_entry()\n"},
    )  # fmt: skip

    result = impact.impact(tmp_path, head, plan=["app/a.py::post_entry"])

    assert result["digest"] is None
    assert any(x["what"] == "post_entry" for x in result["findings"])


def test_the_preflight_wants_a_reader_for_exactly_this_list(
    tmp_path: Path,
) -> None:
    base = _commit(tmp_path, {"tests/test_t.py": _TESTS, "app/a.py": "x = 1\n"})
    _git(tmp_path, "branch", "trunk")
    signed = _commit(tmp_path, {"tests/test_t.py": _TESTS.replace("== 3", "== 4")})
    note = tmp_path.parent / f"{tmp_path.name}.md"
    digest = impact.list_digest(impact.expectations(tmp_path, base, signed))

    heard: list[str] = []

    def check(commit: str = signed, **line: str) -> list:
        said = {"base": base, "list": digest, "author": "a", "reader": "b", **line}
        note.write_text(
            f"YES {signed} base:{said['base']} list:{said['list']} "
            f"author:{said['author']} reader:{said['reader']}\n"
        )
        return preflight.check_impact(
            tmp_path, base, commit, note, heard, trunk="trunk"
        )

    assert (
        preflight.check_impact(tmp_path, base, signed, None, heard, trunk="trunk")[0][0]
        == "impact"
    )
    assert check() == []
    assert check(list="0" * 16)
    assert check(base=signed)
    assert check(reader="A ") == [("impact", "the reader is the author")]
    # a later repair in the code does not void it; it is named
    later = _commit(tmp_path, {"app/a.py": "x = 2\n"})
    assert check(later) == []
    assert heard[-1].endswith("app/a.py")
    # another expectation does
    again = _commit(tmp_path, {"tests/test_t.py": _TESTS.replace("== 3", "== 5")})
    assert check(again)
    note.unlink()


def test_a_class_is_named_and_never_makes_a_failure_pass(tmp_path: Path) -> None:
    head = _commit(
        tmp_path,
        {"tests/failure_classes.toml":
            '[[class]]\ntest = "t::a"\ncause = "KeyError"\nclass = "avoidable"\n'
            'reason = "old stand-in"\n'},
    )  # fmt: skip
    result = {
        "new_failures": [
            {"test": "t::a", "cause": "KeyError"},
            {"test": "t::b", "cause": "KeyError"},
        ],
        "wrong_login": [],
    }

    compare.classify(result, compare.read_classes(tmp_path, head))

    assert [x["reason"] for x in result["new_failures"]] == [
        "avoidable: old stand-in",
        "NO CLASS",
    ]
    assert result["new_failure_classes"]["no class"] == 1
    assert len(result["new_failures"]) == 2
    assert compare.main(["--count-classes", str(tmp_path)]) == 0


# --- every change to what stands for an expectation ---------------------------

_BASE = {
    "app/__init__.py": "",
    "app/limits.py": (
        "LIMIT = 3\nOTHER = 1\n\n\n"
        "class State:\n    OPEN = 'open'\n    PAID = 'paid'\n"
    ),
    "tests/test_a.py": (
        "import pytest\nfrom app.limits import LIMIT, State\n"
        "from tests.helpers import total\n\nWANT = 3\n\n\n"
        "def build():\n    return 3\n\n\n"
        "@pytest.fixture\ndef amount():\n    return 3\n\n\n"
        "def test_total(amount):\n    want = 3\n    assert total() == want\n\n\n"
        "def test_two():\n    assert total() == 3\n    assert LIMIT\n\n\n"
        "@pytest.mark.parametrize('n', [1, 2])\ndef test_n(n):\n    assert n\n\n\n"
        "def test_raises():\n    with pytest.raises(ValueError):\n        total()\n\n\n"
        "class TestA:\n    rate = 5\n\n    def setup_method(self):\n"
        "        self.x = 1\n\n    def test_rate(self):\n"
        "        assert self.rate and State.PAID\n"
    ),
    "tests/helpers.py": "def total():\n    return 3\n\n\ndef other():\n    return 1\n",
    "tests/conftest.py": (
        "import pytest\n\n\n@pytest.fixture\ndef db():\n    return 'real'\n"
    ),
    "tests/data.json": '{"total": 3, "rows": [1, 2]}\n',
    "tests/golden.html": "<p>3</p>\n",
    "tests/image.bin": "\x00\x01",
    "tests/coverage_baseline.txt": "# why\na\nb\n",
    "tests/known_results.toml": '[[known]]\ntest = "t::a"\n',
    "scripts/size_baseline.json": '{"limit": 3}\n',
    "packages/k/src/k/testing/proofs.py": "def prove(x):\n    assert x\n    return x\n",
    "packages/k/src/k/testing.py": "def prove(x):\n    assert x\n",
    "docs/profile-golden.json": '{"a": 1}\n',
    "docs/api_snapshot.json": '{"a": 1}\n',
    "app/snapshot.py": "def take():\n    return 1\n",
    "pytest.ini": "[pytest]\naddopts = -q\n",
    "pyproject.toml": (
        '[project]\nname = "x"\n\n[tool.pytest.ini_options]\naddopts = "-q"\n\n'
        "[tool.coverage.report]\nfail_under = 90\n"
    ),
    "setup.cfg": "[tool:pytest]\nxfail_strict = true\n",
    "tox.ini": "[pytest]\nfilterwarnings = error\n",
}


def _a(old: str, new: str) -> dict:
    text = _BASE["tests/test_a.py"]
    assert old in text, old
    return {"tests/test_a.py": text.replace(old, new, 1)}


def _f(name: str, old: str, new: str) -> dict:
    assert old in _BASE[name], old
    return {name: _BASE[name].replace(old, new, 1)}


#: change -> the file the list must name
_LISTED = {
    "local_want": (_a("want = 3", "want = 4"), "tests/test_a.py"),
    "module_constant": (_a("WANT = 3", "WANT = 4"), "tests/test_a.py"),
    "constant_removed": (_a("WANT = 3\n", ""), "tests/test_a.py"),
    "helper_in_file": (_a("    return 3\n\n\n@", "    return 4\n\n\n@"),
                       "tests/test_a.py"),
    "helper_module": (_f("tests/helpers.py", "return 3", "return 4"),
                      "tests/helpers.py"),
    "helper_removed": (_f("tests/helpers.py", "\n\ndef other():\n    return 1\n", ""),
                       "tests/helpers.py"),
    "fixture_value": (_a("def amount():\n    return 3", "def amount():\n    return 4"),
                      "tests/test_a.py"),
    "class_attribute": (_a("rate = 5", "rate = 6"), "tests/test_a.py"),
    "setup_method": (_a("self.x = 1", "self.x = 2"), "tests/test_a.py"),
    "skip_on_class": (_a("class TestA:",
                         "@pytest.mark.skip(reason='x')\nclass TestA:"),
                      "tests/test_a.py"),
    "base_class_added": (_a("class TestA:", "class TestA(object):"),
                         "tests/test_a.py"),
    "early_return": (_a("    want = 3\n", "    return\n    want = 3\n"),
                     "tests/test_a.py"),
    "module_skip": (_a("WANT = 3",
                       "pytest.skip('x', allow_module_level=True)\nWANT = 3"),
                    "tests/test_a.py"),
    "import_swapped": (_a("from tests.helpers import total",
                          "from tests.fakes import total"), "tests/test_a.py"),
    "shadowing_test": (_a("class TestA:",
                          "def test_two():\n    pass\n\n\nclass TestA:"),
                       "tests/test_a.py"),
    "new_autouse_fixture": (_a("class TestA:",
                               "@pytest.fixture(autouse=True)\ndef off():\n"
                               "    return 1\n\n\nclass TestA:"),
                            "tests/test_a.py"),
    "assert_added": (_a("    assert LIMIT\n", "    assert LIMIT\n    assert WANT\n"),
                     "tests/test_a.py"),
    "case_added": (_a("[1, 2]", "[1, 2, 0]"), "tests/test_a.py"),
    "raises_widened": (_a("ValueError", "Exception"), "tests/test_a.py"),
    "new_conftest": ({"tests/unit/conftest.py": "collect_ignore_glob = ['*']\n"},
                     "tests/unit/conftest.py"),
    "conftest_fixture": (_f("tests/conftest.py", "'real'", "'fake'"),
                         "tests/conftest.py"),
    "pytest_ini": (_f("pytest.ini", "-q", "-q -k total"), "pytest.ini"),
    "pyproject_pytest": (_f("pyproject.toml", 'addopts = "-q"',
                            'addopts = "-q --deselect=tests/test_a.py"'),
                         "pyproject.toml"),
    "coverage_floor": (_f("pyproject.toml", "90", "10"), "pyproject.toml"),
    "setup_cfg": (_f("setup.cfg", "true", "false"), "setup.cfg"),
    "tox_ini": (_f("tox.ini", "error", "ignore"), "tox.ini"),
    "baseline_line_added": (_f("tests/coverage_baseline.txt", "b\n", "b\nc\n"),
                            "tests/coverage_baseline.txt"),
    "baseline_json": (_f("scripts/size_baseline.json", "3", "9"),
                      "scripts/size_baseline.json"),
    "new_baseline": ({"tests/new_baseline.txt": "a\n"}, "tests/new_baseline.txt"),
    "known_added": (_f("tests/known_results.toml", '"t::a"\n',
                       '"t::a"\n[[known]]\ntest = "t::b"\n'),
                    "tests/known_results.toml"),
    "data_value": (_f("tests/data.json", "3", "4"), "tests/data.json"),
    "golden_line": (_f("tests/golden.html", "3", "4"), "tests/golden.html"),
    "binary": ({"tests/image.bin": "\x00\x02"}, "tests/image.bin"),
    "unparseable": (_a("def build():", "def build(:"), "tests/test_a.py"),
    "app_constant": (_f("app/limits.py", "LIMIT = 3", "LIMIT = 300"),
                     "app/limits.py"),
    "app_class_value": (_f("app/limits.py", "'paid'", "'settled'"), "app/limits.py"),
    # five of my own
    "test_renamed_to_hide": (_a("def test_two", "def _test_two"), "tests/test_a.py"),
    "class_renamed_to_hide": (_a("class TestA", "class HiddenA"), "tests/test_a.py"),
    "file_removed": ({"tests/helpers.py": None}, "tests/helpers.py"),
    "return_moved": (_a("    assert total() == want\n",
                        "    if not want:\n        return\n"
                        "    assert total() == want\n"), "tests/test_a.py"),
    "kit_assert_removed": (
        {"packages/k/src/k/testing/proofs.py": "def prove(x):\n    return x\n"},
        "packages/k/src/k/testing/proofs.py",
    ),
    "golden_outside_tests": ({"docs/profile-golden.json": '{"a": 2}\n'},
                             "docs/profile-golden.json"),
    "snapshot_data": ({"docs/api_snapshot.json": '{"a": 2}\n'},
                      "docs/api_snapshot.json"),
    "statements_swapped": (_a("import pytest\nfrom app.limits import LIMIT, State\n",
                              "from app.limits import LIMIT, State\nimport pytest\n"),
                           "tests/test_a.py"),
    "kit_in_one_file": (
        {"packages/k/src/k/testing.py": "def prove(x):\n    return x\n"},
        "packages/k/src/k/testing.py",
    ),
    "new_root_conftest": ({"conftest.py": "collect_ignore = ['tests']\n"},
                          "conftest.py"),
}  # fmt: skip

_SILENT = {
    "comment": _a("WANT = 3", "# about\nWANT = 3"),
    "formatting": _a("[1, 2]", "[\n    1,\n    2,\n]"),
    "docstring": _a("def test_two():\n", 'def test_two():\n    """Two."""\n'),
    "new_test": _a("class TestA:", "def test_new():\n    assert 1\n\n\nclass TestA:"),
    "new_method": _a("    def test_rate", "    def test_b(self):\n        assert 1\n\n"
                                          "    def test_rate"),
    "new_class": _a("class TestA:", "class TestNew:\n    def test_x(self):\n"
                                    "        assert 1\n\n\nclass TestA:"),
    "snapshot_module": _f("app/snapshot.py", "return 1", "return 2"),
    "new_test_file": {"tests/test_new.py": "def test_x():\n    assert 1\n"},
    "json_layout": {"tests/data.json": '{\n "rows": [1, 2],\n "total": 3\n}\n'},
    "baseline_comment": _f("tests/coverage_baseline.txt", "# why", "# because"),
    "project_name": _f("pyproject.toml", 'name = "x"', 'name = "y"'),
    "app_code_not_imported": _f("app/limits.py", "OTHER = 1", "OTHER = 2"),
}  # fmt: skip


def _listed(repo: Path, change: dict) -> list[dict]:
    base = _commit(repo, _BASE)
    for name, body in change.items():
        if body is None:
            (repo / name).unlink()
    head = _commit(repo, {k: v for k, v in change.items() if v is not None})
    return impact.expectations(repo, base, head)


@pytest.mark.parametrize("name", sorted(_LISTED))
def test_a_change_to_an_expectation_is_listed(tmp_path: Path, name: str) -> None:
    change, path = _LISTED[name]

    rows = _listed(tmp_path, change)

    assert path in {x["file"] for x in rows}, rows


@pytest.mark.parametrize("name", sorted(_SILENT))
def test_what_changes_no_expectation_is_not(tmp_path: Path, name: str) -> None:
    assert _listed(tmp_path, _SILENT[name]) == []


def test_the_same_lines_in_another_place_are_another_list(tmp_path: Path) -> None:
    text = "def test_a():\n    x = 1\n    y = 2\n    assert x\n"
    base = _commit(tmp_path, {"tests/test_o.py": text})
    one = _commit(tmp_path, {"tests/test_o.py": text.replace(
        "    y = 2\n", "    return\n    y = 2\n")})  # fmt: skip
    two = _commit(tmp_path, {"tests/test_o.py": text.replace(
        "    y = 2\n", "    y = 2\n    return\n")})  # fmt: skip

    assert impact.list_digest(impact.expectations(tmp_path, base, one)) != (
        impact.list_digest(impact.expectations(tmp_path, base, two))
    )


def test_the_base_is_where_the_branch_left_its_trunk(tmp_path: Path) -> None:
    fork = _commit(tmp_path, {"tests/test_t.py": _TESTS})
    _git(tmp_path, "branch", "-M", "trunk")
    _git(tmp_path, "checkout", "-qb", "work")
    head = _commit(tmp_path, {"tests/test_t.py": _TESTS.replace("== 3", "== 4")})
    heard: list[str] = []

    def check(trunk: str = "trunk", base: str | None = None) -> list:
        return preflight.check_impact(tmp_path, base, head, None, heard, trunk=trunk)

    assert "1 changed expectations" in check()[0][1]
    assert "1 changed expectations" in check(base=fork)[0][1]
    # a base after the fork would leave changes out
    assert "after the branch left" in check(base=head)[0][1]
    assert "branch name" in check(trunk=head)[0][1]
    assert "branch name" in check(trunk="HEAD")[0][1]
    assert "branch under test" in check(trunk="work")[0][1]
    assert "branch under test" in check(trunk="work", base=fork)[0][1]
    assert any(line.startswith(f"impact: trunk trunk at {fork[:7]}") for line in heard)
    # a detached checkout with a copy of the branch named as its trunk
    _git(tmp_path, "branch", "copy")
    _git(tmp_path, "checkout", "-q", "--detach")
    assert "nothing beyond work" in check(trunk="work")[0][1]
    assert "nothing beyond copy" in check(trunk="copy", base=head)[0][1]
    assert "1 changed expectations" in check(trunk="copy", base=fork)[0][1]
    _git(tmp_path, "checkout", "-q", "trunk")
    other = _commit(tmp_path, {"app.py": ""})
    assert "not an ancestor" in check(base=other)[0][1]


# --- which look-alikes are printed -------------------------------------------

_FLOW = (
    "class Flow:\n    def get(self):\n        return 1\n\n"
    "    def run(self):\n        return 1\n"
)
_LOOK = "from types import SimpleNamespace\n\nd = SimpleNamespace({})\n"


def _look(tmp_path: Path, test_file: str) -> list[dict]:
    base = _commit(tmp_path, {"app/flow.py": _FLOW, "tests/test_w.py": test_file})
    head = _commit(tmp_path, {"app/flow.py": _FLOW.replace("return 1", "return 2")})
    return [
        x
        for x in impact.impact(tmp_path, head, base)["findings"]
        if x["section"] in ("stand-in", "mock")
    ]


@pytest.mark.parametrize(
    ("test_file", "weak"),
    [
        (_LOOK.format("get=1"), True),
        ("import app.flow\n" + _LOOK.format("get=1"), False),
        ("# see app.flow\n" + _LOOK.format("get=1"), False),
        (_LOOK.format("get=1, run=2"), False),
        ("def test_a(monkeypatch, x):\n    monkeypatch.setattr(x, 'run', 1)\n", True),
        ("from app import flow\n\ndef test_a(monkeypatch):\n"
         "    monkeypatch.setattr(flow.Flow, 'run', 1)\n", False),
        ("def test_a(monkeypatch, x):\n    monkeypatch.setattr(x, 'run', 1)\n"
         "    monkeypatch.setattr(x, 'get', 1)\n", False),
    ],
)  # fmt: skip
def test_a_short_name_alone_is_a_weak_match(
    tmp_path: Path, test_file: str, weak: bool
) -> None:
    found = _look(tmp_path, test_file)

    assert found and all(bool(x.get("weak")) is weak for x in found), found


def test_weak_matches_are_counted_and_shown_on_request(tmp_path: Path, capsys) -> None:
    _look(tmp_path, _LOOK.format("get=1"))
    base, head = (
        _git(tmp_path, "rev-parse", "HEAD~1"),
        _git(tmp_path, "rev-parse", "HEAD"),
    )
    arguments = ["--repo", str(tmp_path), "--base", base, "--head", head]

    assert impact.main(arguments) == 0
    said = capsys.readouterr().out
    assert "## stand-in: 0 (1 weaker matches not shown; --weak shows them)" in said
    assert "SimpleNamespace(get)" not in said
    assert impact.main([*arguments, "--weak"]) == 0
    assert "SimpleNamespace(get)" in capsys.readouterr().out


@pytest.mark.parametrize("read", [impact.changed_paths, impact._raw_changes])
def test_an_odd_number_of_fields_from_git_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, read
) -> None:
    said = ":100644 100644 a b M\0tests/test_a.py\0M\0"
    monkeypatch.setattr(impact, "git", lambda *_: said)

    with pytest.raises(ValueError):
        read(tmp_path, "base", "head")
