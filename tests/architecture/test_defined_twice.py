"""No function or class is defined twice (``scripts/defined_twice.py``)."""

from __future__ import annotations

import ast
import subprocess

from scripts.defined_twice import findings, in_body, main, mixed_words


def test_nothing_is_defined_twice() -> None:
    assert findings() == []


def test_the_check_sees_a_second_definition_and_allows_a_property() -> None:
    source = """
def a(): pass
a()
def a(): pass
class B:
    @property
    def c(self): pass
    @c.setter
    def c(self, value): pass
    def d(self): pass
    def d(self): pass
"""
    assert [name for _, name, _ in in_body(ast.parse(source).body)] == ["a", "B.d"]


def test_a_class_that_is_str_and_enum_is_seen() -> None:
    source = """
class A(str, Enum): pass
class B(str, enum.Enum): pass
class C(StrEnum): pass
class D(enum.StrEnum): pass
class E(Enum): pass
"""
    assert [name for _, name in mixed_words(ast.parse(source))] == ["A", "B"]


def test_only_a_class_the_base_had_not_is_refused(tmp_path, capsys) -> None:
    def git(*words: str) -> None:
        who = ("-c", "user.name=t", "-c", "user.email=t@example.test")
        # a fixed program, and this file's own words
        subprocess.run(  # noqa: S603
            ["git", "-C", str(tmp_path), *who, *words],  # noqa: S607
            check=True,
        )

    file = tmp_path / "packages/one.py"
    file.parent.mkdir()
    file.write_text("class Old(str, Enum):\n    A = 'a'\n")
    git("init", "-q")
    git("add", ".")
    git("commit", "-qm", "base")
    assert main(["--base", "HEAD", str(tmp_path)]) == 0
    file.write_text("\n" + file.read_text() + "class New(str, Enum):\n    A = 'a'\n")
    assert main(["--base", "HEAD", str(tmp_path)]) == 1
    said = capsys.readouterr().out
    assert "New is str and Enum" in said and "Old is str and Enum" not in said
