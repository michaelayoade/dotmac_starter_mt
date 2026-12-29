"""Calls, names and modules that fail when reached (``scripts/broken_calls.py``).

Planted files, so the cases say what is reported; the repository itself is
compared with its base by the start check, not held to none here.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts import broken_calls

GOOD = """
class Reader:
    def read(self, name: str, *, limit: int = 1) -> str:
        return name * limit

    def run(self):
        return self.read("a", limit=2)
"""


def _plant(root: Path, **files: str) -> Path:
    package = root / "packages" / "dotmac-planted" / "src" / "dotmac_planted"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    for name, text in files.items():
        (package / f"{name}.py").write_text(text)
    return root


def _found(tmp_path: Path, **files: str) -> list[str]:
    return broken_calls.check(_plant(tmp_path, **files), tmp_path / "cache")


def test_sound_code_has_nothing(tmp_path: Path) -> None:
    assert _found(tmp_path, reader=GOOD) == []


@pytest.mark.parametrize(
    ("body", "code", "words"),
    [
        ("self._elsewhere('a')", "attr-defined", "_elsewhere"),
        ("unwritten('a')", "name-defined", "unwritten"),
        ("self.read('a', wrong=1)", "call-arg", "wrong"),
        ("self.read()", "call-arg", "name"),
        ("self.read('a', 2)", "call-arg", "Too many"),
    ],
)
def test_a_call_that_fails_is_named(
    tmp_path: Path, body: str, code: str, words: str
) -> None:
    source = f"{GOOD}\n    def other(self):\n        return {body}\n"
    [line] = _found(tmp_path, reader=source)
    assert line.startswith("packages/dotmac-planted/src/dotmac_planted/reader.py [")
    assert f"[{code}]" in line
    assert words in line


def test_a_module_that_is_not_there_is_named(tmp_path: Path) -> None:
    [line] = _found(tmp_path, reader="import dotmac_planted.gone\n")
    assert "[import-not-found]" in line


def test_an_override_with_other_parameters_is_named(tmp_path: Path) -> None:
    other = "class Other(Reader):\n    def read(self) -> str:\n        return ''\n"
    source = f"{GOOD}\n{other}"
    [line] = _found(tmp_path, reader=source)
    assert "[override] Signature of" in line


def test_a_wrong_value_type_is_not_reported(tmp_path: Path) -> None:
    source = f"{GOOD}\n    def other(self):\n        return self.read(1)\n"
    assert _found(tmp_path, reader=source) == []


def test_what_the_checker_cannot_see_is_not_named(tmp_path: Path) -> None:
    source = """
from dataclasses import dataclass


@dataclass
class Total:
    a: int
    b: int


class Model:
    pass


Model.lines = []


def seen(row: tuple[int, ...], thing: object) -> object:
    import a_library_nobody_has

    Total(*row, 0)
    thing.anything()
    return Model.lines, a_library_nobody_has
"""
    assert _found(tmp_path, reader=source) == []


def test_an_ignore_comment_hides_nothing(tmp_path: Path) -> None:
    body = "self._elsewhere('a')  # type: ignore[attr-defined]"
    source = f"{GOOD}\n    def other(self):\n        return {body}\n"
    [line] = _found(tmp_path, reader=source)
    assert "_elsewhere" in line


def test_an_entry_has_the_type_its_point_declares(tmp_path: Path) -> None:
    kernel = tmp_path / "packages" / "dotmac-kernel" / "src" / "dotmac_kernel"
    kernel.mkdir(parents=True)
    (kernel / "__init__.py").write_text("")
    (kernel / "contributions.py").write_text(
        "class ExtensionPoint:\n"
        "    def __init__(self, name: str, entry_type: type) -> None: ...\n"
        "\n\n"
        "def active_contributions(point: str) -> tuple[object, ...]:\n"
        "    return ()\n"
    )
    point = """
from dotmac_kernel.contributions import ExtensionPoint, active_contributions

POINT = "planted.entries"


class Entry:
    code: str


DECLARED = ExtensionPoint(POINT, Entry)


def read():
    return [(e.code, e.gone) for e in active_contributions(POINT)]
"""
    [line] = _found(tmp_path, reader=point)
    assert '"Entry" has no attribute "gone"' in line


def test_lines_are_normalised_without_their_numbers() -> None:
    output = (
        'a/b.py:3: error: Name "x" already defined on line 1  [attr-defined]\n'
        "a/b.py:9: note: not a finding\n"
        "a/b.py:9: error: Incompatible types  [assignment]\n"
    )
    assert broken_calls.normalise(output) == [
        'a/b.py [attr-defined] Name "x" already defined on another line'
    ]


def test_only_what_the_base_lacks_is_new() -> None:
    assert broken_calls.new_against(["a", "a", "b"], ["a", "c"]) == ["a", "b"]


def test_a_check_that_did_not_finish_is_not_a_pass(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _plant(tmp_path, reader="def (\n")
    kept = tmp_path / "kept.txt"
    assert broken_calls.main([str(root), "--out", str(kept)]) == 2
    assert "NOT checked" in capsys.readouterr().out
    assert not kept.exists()


def test_a_missing_base_file_is_not_a_pass(tmp_path: Path) -> None:
    root = _plant(tmp_path, reader=GOOD)
    assert broken_calls.main([str(root), "--base", str(tmp_path / "none")]) == 2


def _cases(tmp_path: Path, case: str, **more: str) -> list[str]:
    root = _plant(tmp_path, reader=GOOD)
    (root / "tests").mkdir()
    (root / "tests" / "__init__.py").write_text("")
    (root / "tests" / "test_case.py").write_text(case)
    package = root / "packages" / "dotmac-planted" / "tests"
    package.mkdir()
    for name, text in more.items():
        (package / f"{name}.py").write_text(text)
    return broken_calls.check(root, tmp_path / "cache", tests=True)


@pytest.mark.parametrize(
    ("body", "code", "words"),
    [
        ("Reader().read('a', wrong=1)", "call-arg", "wrong"),
        ("Reader().gone()", "attr-defined", "gone"),
        ("unwritten()", "name-defined", "unwritten"),
    ],
)
def test_a_case_that_would_stop_is_named(
    tmp_path: Path, body: str, code: str, words: str
) -> None:
    case = f"from dotmac_planted.reader import Reader\n\ndef test_it():\n    {body}\n"
    [line] = _cases(tmp_path, case)
    assert line.startswith(f"tests/test_case.py [{code}]")
    assert words in line


def test_a_package_case_and_its_neighbour_are_read(tmp_path: Path) -> None:
    [line] = _cases(
        tmp_path,
        "",
        planted_support="def make(a): return a\n",
        test_own="from planted_support import make\n\ndef test_it():\n    make()\n",
    )
    assert line.startswith("packages/dotmac-planted/tests/test_own.py [call-arg]")


def test_what_is_usual_in_a_case_is_not_named(tmp_path: Path) -> None:
    case = """
import pytest
from dotmac_planted.reader import Reader


def wrapped(call):
    return lambda *a, **k: call("a")


read = Reader().read
read = wrapped(read)


class _Fake:
    pass


def test_it(monkeypatch):
    with pytest.raises(TypeError):
        Reader().read("a", wrong=1)
    with pytest.raises(AttributeError):
        Reader().gone
    fake = _Fake()
    fake.seen = []
    fake.seen.append(1)
    wrapped.calls = 1
    assert wrapped.calls
    Reader.marked = True
"""
    assert _cases(tmp_path, case) == []
